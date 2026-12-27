"""Entity resolution over every core.source_entity -> core.supplier golden records.

Steps
  1. load all source entities
  2. exact pass: same UEI -> same supplier
  3. blocking -> candidate pairs (cross-source only)
  4. score each pair; decide match / review / no_match
  5. review band: LLM tie-breaker if enabled, else left unmerged and kept in the review queue
  6. cluster with union-find, refusing any merge that would put two UEIs in one cluster
  7. give each cluster a supplier ID that survives re-runs (assign_ids), record merges and splits
  8. rebuild core.supplier and point each source_entity at its supplier

The clusters are rebuilt from scratch every run (simple and always consistent). The IDs are not:
core.supplier_registry keeps every ID ever used, and a cluster keeps the old ID that holds most of
its records. When a later run merges or splits suppliers, the retired ID points at its successor
(DECISIONS.md D23, D28).
"""

from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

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


@dataclass
class IdPlan:
    """The supplier ID for each cluster, and what happened to the IDs that are no longer used."""

    ids: dict[int, int]  # cluster root -> supplier_id
    retired: dict[int, tuple[str, int | None]] = field(default_factory=dict)  # old id -> (status, redirect)
    events: list[tuple[str, int, int | None, int]] = field(default_factory=list)  # (event, id, other, n)


def assign_ids(clusters: dict[int, list[int]], previous: dict[int, int], registry: set[int]) -> IdPlan:
    """Give each cluster a stable supplier ID. Pure function (unit-tested).

    clusters: cluster root -> member source_entity_ids; previous: source_entity_id -> supplier_id from the
    last run; registry: every supplier ID ever handed out.

    A cluster keeps the old ID that holds the most of its records (ties: the lower ID). Each old ID goes
    to at most one cluster. A cluster with no old ID gets its oldest record's ID if that number was never
    used, otherwise the next free number. Old IDs are never reused for anything else.
    """
    overlap: Counter[tuple[int, int]] = Counter()
    for root, members in clusters.items():
        for m in members:
            if m in previous:
                overlap[(previous[m], root)] += 1
    ids: dict[int, int] = {}
    used: set[int] = set()
    for (old, root), _n in sorted(overlap.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1])):
        if old not in used and root not in ids:
            ids[root] = old
            used.add(old)
    taken = registry | set(previous.values()) | used
    next_free = max(taken | {m for ms in clusters.values() for m in ms}, default=0) + 1
    for root, members in sorted(clusters.items()):
        if root in ids:
            continue
        oldest = min(members)
        if oldest in taken:
            ids[root], next_free = next_free, next_free + 1
        else:
            ids[root] = oldest
        taken.add(ids[root])

    plan = IdPlan(ids)
    new_of = {m: ids[root] for root, ms in clusters.items() for m in ms}
    went: dict[int, Counter[int]] = defaultdict(Counter)  # old id -> new id -> records
    for rec, old in previous.items():
        if rec in new_of:
            went[old][new_of[rec]] += 1
    for old in sorted(set(previous.values())):
        dests = went.get(old, Counter())
        if old in used:  # kept: other suppliers may have taken some of its records
            for new, n in sorted(dests.items()):
                if new != old:
                    plan.events.append(("split_from", new, old, n))
            continue
        if not dests:
            plan.retired[old] = ("retired", None)
            plan.events.append(("retired", old, None, 0))
            continue
        main = sorted(dests.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        if len(dests) == 1:
            plan.retired[old] = ("merged", main)
            plan.events.append(("merged_into", old, main, dests[main]))
        else:
            plan.retired[old] = ("split", main)
            for new, n in sorted(dests.items()):
                plan.events.append(("split_into", old, new, n))
                plan.events.append(("split_from", new, old, n))
    return plan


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

    previous = {
        r["source_entity_id"]: r["supplier_id"]
        for r in conn.execute(
            "SELECT source_entity_id, supplier_id FROM core.source_entity WHERE supplier_id IS NOT NULL"
        )
    }
    registry = {r["supplier_id"] for r in conn.execute("SELECT supplier_id FROM core.supplier_registry")}
    plan = assign_ids({root: [m.id for m in ms] for root, ms in clusters.items()}, previous, registry)

    # ---- rewrite the golden layer in one transaction
    conn.execute("UPDATE core.source_entity SET supplier_id = NULL, match_method = NULL, match_score = NULL")
    conn.execute("DELETE FROM core.er_decision")
    conn.execute("DELETE FROM core.supplier")
    with conn.cursor() as cur:
        active: list[tuple[int, str]] = []
        for root, members in clusters.items():
            sid = plan.ids[root]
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
            active.append((sid, head.name))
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
            """INSERT INTO core.supplier_registry (supplier_id, canonical_name) VALUES (%s, %s)
               ON CONFLICT (supplier_id) DO UPDATE SET status = 'active', redirect_to = NULL,
                   canonical_name = EXCLUDED.canonical_name, last_seen_at = now(),
                   changed_at = CASE WHEN core.supplier_registry.status <> 'active' THEN now()
                                     ELSE core.supplier_registry.changed_at END""",
            active,
        )
        for old, (status, to) in plan.retired.items():
            cur.execute(
                """INSERT INTO core.supplier_registry (supplier_id, status, redirect_to, changed_at)
                   VALUES (%s, %s, %s, now())
                   ON CONFLICT (supplier_id) DO UPDATE SET status = EXCLUDED.status,
                       redirect_to = EXCLUDED.redirect_to, changed_at = now()""",
                (old, status, to),
            )
        cur.executemany(
            "INSERT INTO core.supplier_lineage (event, supplier_id, other_id, n_records) VALUES (%s, %s, %s, %s)",
            plan.events,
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
            "supplier_ids_merged": sum(s == "merged" for s, _ in plan.retired.values()),
            "supplier_ids_split": sum(s == "split" for s, _ in plan.retired.values()),
            "supplier_ids_retired": sum(s == "retired" for s, _ in plan.retired.values()),
        }
    )
    log.info("ER done: %s", stats)
    return stats
