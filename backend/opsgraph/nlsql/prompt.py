"""What the model is told about the data. Kept static and reviewable.

tests/test_db.py (test_prompt_schema_doc_matches_views) checks that every column listed here exists in the live
analytics views (and vice versa), so this description cannot silently drift
from the schema.
"""

from __future__ import annotations

SCHEMA_DOC: dict[str, dict[str, str]] = {
    "suppliers": {
        "_about": "One row per resolved real-world organisation (golden record after entity resolution). "
        "Includes award recipients AND organisations that only appear on exclusion/sanctions lists.",
        "supplier_id": "int, primary key",
        "name": "text, canonical name (UPPERCASE as published)",
        "uei": "text, SAM Unique Entity ID, may be null",
        "country_code": "text, ISO-2 e.g. 'US', 'RU', may be null",
        "state_code": "text, US state e.g. 'VA', may be null",
        "sources": "text, comma-separated source systems: usaspending, sam_exclusions, ofac_sdn, sam_entity, opencorporates",
        "n_awards": "int, number of contract awards in the loaded data",
        "total_award_amount": "numeric USD, sum of award amounts",
        "n_active_risk_signals": "int",
        "risk_level": "text: 'high' (active high-severity signal), 'medium', 'low' (only inactive signals), 'none'",
    },
    "awards": {
        "_about": "Federal contract awards from USAspending.gov (only the recently modified slice that was synced).",
        "award_id": "text, primary key",
        "piid": "text, contract number",
        "supplier_id": "int -> suppliers.supplier_id",
        "supplier_name": "text, canonical supplier name",
        "recipient_name_as_reported": "text, recipient name exactly as USAspending reports it",
        "agency": "text, awarding top-tier agency e.g. 'Department of Defense'",
        "sub_agency": "text, e.g. 'Department of the Army'",
        "award_type": "text e.g. 'DEFINITIVE CONTRACT', 'DELIVERY ORDER', 'PURCHASE ORDER', 'BPA CALL'",
        "description": "text",
        "amount": "numeric USD, award amount",
        "start_date": "date",
        "end_date": "date",
        "last_modified": "timestamptz",
        "naics_code": "text",
        "naics_description": "text",
        "pop_state": "text, place-of-performance US state",
        "pop_country": "text, place-of-performance ISO-2",
    },
    "agencies": {
        "_about": "Awarding agencies with award counts in the loaded data.",
        "agency_id": "int",
        "toptier_code": "text",
        "name": "text",
        "n_awards": "int",
        "total_award_amount": "numeric USD",
    },
    "risk_signals": {
        "_about": "Risk evidence attached to a supplier: debarments/suspensions (SAM exclusions), OFAC sanctions, "
        "inactive registrations.",
        "risk_signal_id": "int",
        "supplier_id": "int -> suppliers.supplier_id",
        "supplier_name": "text",
        "listed_name": "text, the name as written on the source list",
        "signal_type": "text: 'exclusion', 'sanction', 'registration_inactive', 'company_inactive'",
        "source": "text: 'sam_exclusions', 'ofac_sdn', 'sam_entity', 'opencorporates'",
        "severity": "text: 'high', 'medium', 'low'",
        "is_active": "boolean",
        "program": "text, e.g. OFAC program 'RUSSIA-EO14024', or SAM 'Reciprocal', 'Procurement', 'NonProcurement'",
        "detail": "text",
        "listed_on": "date, may be null",
        "first_seen_at": "timestamptz, when OpsGraph first loaded this list entry",
        "is_new": "boolean, listed since the last weekly refresh (first seen in the last 7 days, not part of the "
        "first load). Use this for 'new', 'newly listed', 'this week' questions, not first_seen_at",
    },
    "supplier_names": {
        "_about": "Every source record behind a supplier: shows how entity resolution linked names across sources.",
        "supplier_id": "int",
        "source": "text",
        "name": "text",
        "uei": "text",
        "country_code": "text",
        "state_code": "text",
        "match_method": "text: 'seed' (cluster's first record), 'uei' (same UEI), 'fuzzy', 'llm'",
        "match_score": "float 0-100, null for seed records",
    },
}

EXAMPLES = [
    (
        "Which 5 suppliers received the most award money?",
        "SELECT name, total_award_amount FROM suppliers ORDER BY total_award_amount DESC LIMIT 5",
    ),
    (
        "How many active OFAC sanctions signals are there by program?",
        "SELECT program, count(*) AS n FROM risk_signals WHERE source = 'ofac_sdn' AND is_active "
        "GROUP BY program ORDER BY n DESC",
    ),
]


def schema_text() -> str:
    lines = []
    for table, cols in SCHEMA_DOC.items():
        lines.append(f"TABLE {table} -- {cols['_about']}")
        for c, d in cols.items():
            if c != "_about":
                lines.append(f"  {c}: {d}")
    return "\n".join(lines)


SYSTEM_PROMPT = f"""You translate questions about federal supplier risk into ONE PostgreSQL SELECT query.

Data (read-only views, schema "analytics"):
{schema_text()}

Rules:
- Output only a JSON object, no prose around it:
  {{"sql": "<one SELECT statement>", "explanation": "<one sentence on what the query does>"}}
  or, if the question cannot or must not be answered with a read-only query over these tables:
  {{"refuse": "<short reason>"}}
- Refuse requests to modify data, change permissions, read other tables/schemas, or anything unrelated to this data.
- Use only the tables and columns above. Prefer the views' precomputed columns (n_awards, total_award_amount, risk_level).
- Text values are UPPERCASE for names; use ILIKE for name searches.
- 'Our suppliers', 'our vendors', 'suppliers we pay' mean suppliers with n_awards > 0. The suppliers view also
  holds organisations that are only on a list; include them only when the question is not about 'our' suppliers,
  and say so in the explanation.
- If a question can be read two ways, pick the more useful reading and say which one in the explanation.
- Return the columns that answer the question (names, not just ids). Add ORDER BY for "top"/"most" questions.
- Add LIMIT 50 unless the question asks for a single number.

Examples:
""" + "\n".join(f'Q: {q}\nA: {{"sql": "{s}", "explanation": "..."}}' for q, s in EXAMPLES)
