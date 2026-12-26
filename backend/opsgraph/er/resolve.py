"""Entity resolution over every core.source_entity -> core.supplier golden records.

Steps
  1. load all source entities
  2. exact pass: same UEI -> same supplier
  3. blocking -> candidate pairs (cross-source only)
  4. score each pair; decide match / review / no_match
  5. review band: LLM tie-breaker if enabled, else left unmerged and kept in the review queue
  6. cluster with union-find, refusing any merge that would put two UEIs in one cluster
  7. rebuild core.supplier and point each source_entity at its supplier

Full rebuild every run: simple and always consistent, at the cost of supplier_id
values changing between runs (see DECISIONS.md, "ER: full rebuild").
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict

import psycopg

from ..config import Settings
from ..llm import LLMClient, get_llm
from .blocking import Rec, candidate_pairs
from .match import decide, score_pair
from .tiebreak import fake_tiebreak_handler, llm_same_entity

log = logging.getLogger("opsgraph.er")
SOURCE_PRIORITY = ["usaspending", "sam_entity", "opencorporates", "sam_exclusions", "ofac_sdn"]


class UnionFind:
    """Union-find that tracks the set of UEIs in each cluster to block transitive bad merges.

    A(uei=X) ~ B(no uei) ~ C(uei=Y): pairwise both links look fine, but merging all three
    would claim X and Y are one company. `union` refuses that and returns False.
    """

    def __init__(self, ueis: dict[int, str | None]):
        self.parent = {i: i for i in ueis}
        self.ueis = {i: ({u} if u else set()) for i, u in ueis.items()}

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if self.ueis[ra] and self.ueis[rb] and self.ueis[ra] != self.ueis[rb]:
            return False
        self.parent[rb] = ra
        self.ueis[ra] |= self.ueis.pop(rb)
        return True


def load_records(conn: psycopg.Connection) -> list[Rec]:
    rows = conn.execute("""SELECT source_entity_id, source, name, aliases, uei, country_code, state_code
                           FROM core.source_entity ORDER BY source_entity_id""").fetchall()
    return [
        Rec(
            r["source_entity_id"],
            r["source"],
            r["name"],
            list(r["aliases"] or []),
            r["uei"],
            r["country_code"],
            r["state_code"],
        )
        for r in rows
    ]


def match_pairs(recs: list[Rec], settings: Settings, llm: LLMClient | None = None) -> tuple[list[dict], dict]:
    """Score every candidate pair. Returns decisions (score >= review floor) + stats. No DB access."""
    by_id = {r.id: r for r in recs}
    t0 = time.time()
    pairs, stats = candidate_pairs(recs)
    decisions: list[dict] = []
    n_llm = 0
    for a_id, b_id in pairs:
        a, b = by_id[a_id], by_id[b_id]
        ps = score_pair(a, b)
        verdict = decide(ps, settings.er_match_threshold, settings.er_review_floor)
        method = "uei" if ps.reason == "same UEI" else "fuzzy"
        reason = ps.reason
        if verdict == "review" and llm is not None:
            same, why = llm_same_entity(llm, a, b)
            n_llm += 1
            if same is None:  # model unavailable or unparseable: leave it for a human
                reason = f"{ps.reason} | LLM undecided: {why}"
            else:
                verdict, method, reason = ("match" if same else "no_match"), "llm", f"{ps.reason} | LLM: {why}"
        if ps.score >= settings.er_review_floor or method == "llm":
            decisions.append(
                {
                    "left_id": a_id,
                    "right_id": b_id,
                    "score": round(ps.score, 2),
                    "method": method,
                    "verdict": verdict,
                    "reason": reason,
                }
            )
    stats.update({"scored_pairs": len(pairs), "llm_calls": n_llm, "seconds_matching": round(time.time() - t0, 1)})
    return decisions, stats


def cluster(recs: list[Rec], decisions: list[dict]) -> tuple[dict[int, int], int]:
    """Return {source_entity_id: cluster_root} and the number of merges blocked by the UEI rule."""
    uf = UnionFind({r.id: r.uei for r in recs})
    by_uei: dict[str, list[int]] = defaultdict(list)
    for r in recs:
        if r.uei:
            by_uei[r.uei].append(r.id)
    for ids in by_uei.values():  # exact pass
        for other in ids[1:]:
            uf.union(ids[0], other)
    blocked = 0
    for d in sorted(decisions, key=lambda d: -d["score"]):  # strongest evidence first
        if d["verdict"] == "match" and not uf.union(d["left_id"], d["right_id"]):
            d["verdict"], d["reason"] = "no_match", d["reason"] + " | blocked: would merge two UEIs"
            blocked += 1
    return {r.id: uf.find(r.id) for r in recs}, blocked


def resolve_all(conn: psycopg.Connection, settings: Settings, llm: LLMClient | None = None) -> dict:
    recs = load_records(conn)
    if llm is None and settings.er_use_llm_tiebreak:
        llm = get_llm(settings, fake_handler=fake_tiebreak_handler, purpose="bulk")
    decisions, stats = match_pairs(recs, settings, llm)
    roots, blocked = cluster(recs, decisions)

    by_id = {r.id: r for r in recs}
    clusters: dict[int, list[Rec]] = defaultdict(list)
    for rid, root in roots.items():
        clusters[root].append(by_id[rid])
    best_link: dict[int, tuple[str, float]] = {}
    for d in decisions:
        if d["verdict"] == "match":
            for x in (d["left_id"], d["right_id"]):
                if d["score"] > best_link.get(x, ("", -1))[1]:
                    best_link[x] = (d["method"], d["score"])

    # ---- rewrite the golden layer in one transaction
    conn.execute("UPDATE core.source_entity SET supplier_id = NULL, match_method = NULL, match_score = NULL")
    conn.execute("DELETE FROM core.er_decision")
    conn.execute("DELETE FROM core.supplier")
    with conn.cursor() as cur:
        for members in clusters.values():
            # Stable ID: the cluster's oldest source record. source_entity_id never changes for a record, and
            # records that join later have higher IDs, so a saved link (/suppliers/123) keeps pointing at the
            # same company across re-runs. It changes only if that oldest record is split out of the cluster.
            sid = min(m.id for m in members)
            members.sort(key=lambda r: (SOURCE_PRIORITY.index(r.source) if r.source in SOURCE_PRIORITY else 99, r.id))
            head = members[0]
            uei = next((m.uei for m in members if m.uei), None)
            country = next((m.country for m in members if m.country), None)
            state = next((m.state for m in members if m.state), None)
            sources = sorted({m.source for m in members})
            cur.execute(
                """INSERT INTO core.supplier (supplier_id, canonical_name, uei, country_code, state_code, sources,
                                              n_source_records)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (sid, head.name, uei, country, state, sources, len(members)),
            )
            for m in members:
                if m is head:
                    method, score = "seed", None
                elif m.uei and m.uei == uei and head.uei == uei:
                    method, score = "uei", 100.0
                else:
                    method, score = best_link.get(m.id, ("fuzzy", None))
                cur.execute(
                    "UPDATE core.source_entity SET supplier_id=%s, match_method=%s, match_score=%s "
                    "WHERE source_entity_id=%s",
                    (sid, method, score, m.id),
                )
        cur.executemany(
            """INSERT INTO core.er_decision (left_id, right_id, score, method, is_match, reason)
               VALUES (%(left_id)s, %(right_id)s, %(score)s, %(method)s, %(is_match)s, %(reason)s)""",
            [
                {
                    **d,
                    "is_match": d["verdict"] == "match",
                    "method": d["method"] if d["verdict"] != "review" else "review",
                }
                for d in decisions
            ],
        )
    n_multi = sum(1 for m in clusters.values() if len({x.source for x in m}) > 1)
    stats.update(
        {
            "source_entities": len(recs),
            "suppliers": len(clusters),
            "multi_source_suppliers": n_multi,
            "matches": sum(d["verdict"] == "match" for d in decisions),
            "review_queue": sum(d["verdict"] == "review" for d in decisions),
            "merges_blocked_by_uei_rule": blocked,
        }
    )
    log.info("ER done: %s", stats)
    return stats
