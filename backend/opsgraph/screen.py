"""Screen a prospective supplier against the exclusion and sanctions lists, before it is in any data.

A buyer onboarding a vendor types the name as the vendor wrote it ("V.C. Displays Incorporated"). A plain
text search misses that ("VC DISPLAYS, INC." is the listed form), so screening uses the same normalisation
and scoring as entity resolution:

  1. a UEI, if given, is an exact identifier match (and a DIFFERENT UEI on a list record rules it out);
  2. otherwise list records that share a distinctive word with the name are scored with `score_pair`;
  3. score >= match threshold -> "match"; review floor..threshold -> "possible match" for a human to check.

The verdict counts only ACTIVE listings. Every hit carries the score and the reason, and the result carries
the date each list was last synced, so "clear" always means "clear as of <date>".
"""

from __future__ import annotations

import re

import psycopg

from .config import Settings
from .er.blocking import Rec
from .er.match import _FILLER, GENERIC_TOKENS, decide, score_pair
from .er.normalize import country_to_iso2, looks_like_uei, tokens

LIST_SOURCES = ("sam_exclusions", "ofac_sdn")
MAX_CANDIDATES = 5000
MAX_HITS = 25


def search_words(name_norm: str) -> tuple[list[str], bool]:
    """Words used to fetch candidates, and whether the name had any distinctive word at all."""
    toks = [t for t in tokens(name_norm) if len(t) > 1 and t not in _FILLER]
    distinctive = [t for t in toks if t not in GENERIC_TOKENS]
    return (distinctive or toks), bool(distinctive)


def screen(
    conn: psycopg.Connection,
    settings: Settings,
    name: str,
    uei: str | None = None,
    country: str | None = None,
    state: str | None = None,
) -> dict:
    uei = (uei or "").strip().upper() or None
    warnings: list[str] = []
    if uei and not looks_like_uei(uei):
        warnings.append(f"'{uei}' does not look like a SAM UEI (12 letters/digits, no I or O); it was ignored.")
        uei = None
    iso = country_to_iso2(country) if country else None
    if country and not iso:
        warnings.append(f"Country '{country}' was not recognised; it was ignored.")
    cand = Rec(id=-1, source="candidate", name=name.strip(), uei=uei, country=iso, state=(state or "").upper() or None)
    if not cand.names_norm:
        return {"verdict": "invalid", "hits": [], "warnings": ["The name has no letters or digits."]}
    words, distinctive = search_words(cand.names_norm[0])
    if not distinctive:
        warnings.append(
            "The name has only generic words (like 'global services'), so many unrelated companies look "
            "similar. Add a UEI or the country to narrow it."
        )
    pattern = r"\m(" + "|".join(re.escape(w) for w in words[:6]) + r")\M" if words else r"^$"
    rows = conn.execute(
        """SELECT se.source_entity_id, se.source, se.source_key, se.name, se.aliases, se.uei, se.country_code,
                  se.state_code, se.supplier_id
           FROM core.source_entity se
           WHERE se.source = ANY(%(src)s)
             AND (se.uei = %(uei)s OR se.name_norm ~ %(pat)s
                  OR EXISTS (SELECT 1 FROM unnest(se.aliases) a WHERE lower(a) ~ %(pat)s))
           LIMIT %(cap)s""",
        {"src": list(LIST_SOURCES), "uei": uei, "pat": pattern, "cap": MAX_CANDIDATES},
    ).fetchall()
    if len(rows) == MAX_CANDIDATES:
        warnings.append(
            f"More than {MAX_CANDIDATES} list records share a word with this name; only the first were compared."
        )

    hits = []
    for r in rows:
        rec = Rec(r["source_entity_id"], r["source"], r["name"], list(r["aliases"] or []), r["uei"],
                  r["country_code"], r["state_code"])  # fmt: skip
        ps = score_pair(cand, rec)
        verdict = decide(ps, settings.er_match_threshold, settings.er_review_floor)
        if verdict == "no_match":
            continue
        hits.append(
            {
                "source_entity_id": r["source_entity_id"],
                "source": r["source"],
                "source_key": r["source_key"],
                "listed_name": r["name"],
                "uei": r["uei"],
                "country_code": r["country_code"],
                "supplier_id": r["supplier_id"],
                "score": round(ps.score, 1),
                "decision": "match" if verdict == "match" else "possible match",
                "reason": ps.reason,
            }
        )
    hits.sort(key=lambda h: -h["score"])
    hits = hits[:MAX_HITS]
    if hits:
        sigs = conn.execute(
            """SELECT source_entity_id, signal_type, severity, is_active, program, detail, listed_on
               FROM core.risk_signal WHERE source_entity_id = ANY(%s) ORDER BY is_active DESC""",
            ([h["source_entity_id"] for h in hits],),
        ).fetchall()
        for h in hits:
            h["signals"] = [{k: v for k, v in s.items() if k != "source_entity_id"} for s in sigs
                            if s["source_entity_id"] == h["source_entity_id"]]  # fmt: skip
            h["active"] = any(s["is_active"] for s in h["signals"])

    live = [h for h in hits if h.get("active")]
    if any(h["decision"] == "match" for h in live):
        verdict = "match"
    elif live:
        verdict = "possible match"
    else:
        verdict = "clear"
    return {
        "verdict": verdict,
        "query": {"name": cand.name, "name_normalised": cand.names_norm[0], "uei": uei, "country": iso},
        "records_compared": len(rows),
        "hits": hits,
        "warnings": warnings,
    }
