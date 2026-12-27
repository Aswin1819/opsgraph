"""Screen a prospective supplier against the exclusion and sanctions lists, before it is in any data.

A buyer onboarding a vendor types the name as the vendor wrote it ("V.C. Displays Incorporated"). A plain
text search misses that ("VC DISPLAYS, INC." is the listed form), so screening uses the same normalisation
and scoring as entity resolution:

  1. a UEI, if given, is an exact identifier match (and a DIFFERENT UEI on a list record rules it out);
  2. otherwise list records that share a distinctive word with the name are scored with `score_pair`;
  3. score >= match threshold -> "match"; review floor..threshold -> "possible match" for a human to check.

Narrowing (for names made of common words): a country limits the comparison to list records in that
country or with no country; a CAGE code, like a UEI, is an exact identifier match on the list record.
At most MAX_CANDIDATES records are compared. When a name shares words with more records than that, the
result says so and the verdict is "incomplete", never "clear" (DECISIONS.md D29).

SAM.gov registration status needs the user's own SAM_API_KEY. Without it the result says "registration
status not checked"; screening itself never fails because of it.

The verdict counts only ACTIVE listings. Every hit carries the score and the reason, and the result carries
the date each list was last synced, so "clear" always means "clear as of <date>".
"""

from __future__ import annotations

import re

import httpx
import psycopg

from .config import Settings
from .er.blocking import Rec
from .er.match import _FILLER, GENERIC_TOKENS, PairScore, decide, score_pair
from .er.normalize import country_to_iso2, looks_like_uei, tokens

LIST_SOURCES = ("sam_exclusions", "ofac_sdn")
CAGE_RE = re.compile(r"^[0-9A-Z]{5}$")
SAM_ENTITY_URL = "https://api.sam.gov/entity-information/v3/entities"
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
    cage: str | None = None,
    http: httpx.Client | None = None,
) -> dict:
    uei = (uei or "").strip().upper() or None
    cage = (cage or "").strip().upper() or None
    warnings: list[str] = []
    if uei and not looks_like_uei(uei):
        warnings.append(f"'{uei}' does not look like a SAM UEI (12 letters/digits, no I or O); it was ignored.")
        uei = None
    if cage and not CAGE_RE.match(cage):
        warnings.append(f"'{cage}' does not look like a CAGE code (5 letters/digits); it was ignored.")
        cage = None
    iso = country_to_iso2(country) if country else None
    if country and not iso:
        warnings.append(f"Country '{country}' was not recognised; it was ignored.")
    cand = Rec(id=-1, source="candidate", name=name.strip(), uei=uei, country=iso, state=(state or "").upper() or None)
    if not cand.names_norm:
        return {"verdict": "invalid", "hits": [], "warnings": ["The name has no letters or digits."]}
    words, distinctive = search_words(cand.names_norm[0])
    cage_ids = cage_record_ids(conn, cage) if cage else []
    if not distinctive:
        warnings.append(
            "The name has only generic words (like 'global services'), so many unrelated companies look "
            "similar. Add a UEI, a CAGE code or the country to narrow it."
        )
    pattern = r"\m(" + "|".join(re.escape(w) for w in words[:6]) + r")\M" if words else r"^$"
    rows = conn.execute(
        """SELECT se.source_entity_id, se.source, se.source_key, se.name, se.aliases, se.uei, se.country_code,
                  se.state_code, se.supplier_id
           FROM core.source_entity se
           WHERE se.source = ANY(%(src)s)
             AND (se.uei = %(uei)s OR se.source_entity_id = ANY(%(cage_ids)s)
                  OR ((se.name_norm ~ %(pat)s
                       OR EXISTS (SELECT 1 FROM unnest(se.aliases) a WHERE lower(a) ~ %(pat)s))
                      AND (%(iso)s::text IS NULL OR se.country_code IS NULL OR se.country_code = %(iso)s)))
           ORDER BY (se.uei = %(uei)s OR se.source_entity_id = ANY(%(cage_ids)s)) DESC NULLS LAST,
                    se.source_entity_id
           LIMIT %(cap)s""",
        {"src": list(LIST_SOURCES), "uei": uei, "pat": pattern, "cap": MAX_CANDIDATES + 1, "iso": iso,
         "cage_ids": cage_ids},
    ).fetchall()  # fmt: skip
    complete = len(rows) <= MAX_CANDIDATES
    rows = rows[:MAX_CANDIDATES]
    if not complete:
        narrow = [w for w, have in (("the country", iso), ("a UEI", uei), ("a CAGE code", cage)) if not have]
        warnings.append(
            f"More than {MAX_CANDIDATES:,} list records share a word with this name, so only the first "
            f"{MAX_CANDIDATES:,} were compared and the result is incomplete."
            + (f" Add {' or '.join(narrow)} to narrow it." if narrow else " Try the full legal name.")
        )

    hits = []
    for r in rows:
        rec = Rec(r["source_entity_id"], r["source"], r["name"], list(r["aliases"] or []), r["uei"],
                  r["country_code"], r["state_code"])  # fmt: skip
        ps = score_pair(cand, rec)
        if r["source_entity_id"] in cage_ids and not ps.hard_no:
            ps = PairScore(100.0, ps.name_score, "same CAGE code")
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
    elif complete:
        verdict = "clear"
    else:
        verdict = "incomplete"
    return {
        "verdict": verdict,
        "complete": complete,
        "query": {"name": cand.name, "name_normalised": cand.names_norm[0], "uei": uei, "country": iso, "cage": cage},
        "records_compared": len(rows),
        "hits": hits,
        "warnings": warnings,
        "registration": registration_status(settings, uei, http),
    }


def cage_record_ids(conn: psycopg.Connection, cage: str) -> list[int]:
    """List records whose published identifiers include this CAGE code (SAM exclusions carry some)."""
    rows = conn.execute(
        """SELECT se.source_entity_id FROM core.source_entity se
           JOIN raw.record rr ON rr.source = se.source AND rr.source_key = se.source_key
           WHERE se.source = ANY(%s)
             AND %s = ANY(string_to_array(regexp_replace(coalesce(rr.payload->>'identifiers', ''), '\\s', '', 'g'), ';'))""",
        (list(LIST_SOURCES), cage),
    ).fetchall()
    return [r["source_entity_id"] for r in rows]


def registration_status(settings: Settings, uei: str | None, http: httpx.Client | None = None) -> dict:
    """SAM.gov registration of the vendor, looked up live. Needs the user's own SAM_API_KEY; without it,
    or without a UEI, the status is reported as not checked and screening carries on."""
    if not settings.sam_api_key:
        return {"checked": False, "message": "Registration status not checked: no SAM_API_KEY is set."}
    if not uei:
        return {"checked": False, "message": "Registration status not checked: add the vendor's UEI."}
    client = http or httpx.Client(timeout=10)
    try:
        resp = client.get(SAM_ENTITY_URL, params={"ueiSAM": uei, "api_key": settings.sam_api_key})
        resp.raise_for_status()
        data = resp.json().get("entityData") or []
    except (httpx.HTTPError, ValueError) as e:
        code = getattr(getattr(e, "response", None), "status_code", None)
        why = f"SAM.gov answered {code}" if code else "SAM.gov could not be reached"
        return {"checked": False, "message": f"Registration status not checked: {why}."}
    finally:
        if http is None:
            client.close()
    if not data:
        return {"checked": True, "status": "not registered", "message": f"No SAM.gov registration for UEI {uei}."}
    reg = data[0].get("entityRegistration") or {}
    status, expires = reg.get("registrationStatus"), reg.get("registrationExpirationDate")
    return {
        "checked": True,
        "status": status,
        "expires": expires,
        "legal_name": reg.get("legalBusinessName"),
        "cage": reg.get("cageCode"),
        "message": f"SAM.gov registration: {status}" + (f", expires {expires}" if expires else "") + ".",
    }
