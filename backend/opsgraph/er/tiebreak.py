"""Optional LLM tie-breaker for pairs in the ambiguous score band.

Only pairs scoring in [ER_REVIEW_FLOOR, ER_MATCH_THRESHOLD) reach this, which
keeps cost bounded (tens to hundreds of calls, not millions). The model sees
both records side by side and must answer with one JSON object. Anything that
doesn't parse counts as "no match": when unsure, don't merge.
"""

from __future__ import annotations

import json
import re

from ..llm import LLMClient, LLMError, complete_json
from .blocking import Rec

SYSTEM = """You decide whether two records from different government lists refer to the SAME legal organisation.
Different subsidiaries, branches in other countries, or companies that merely share a common word are NOT the same.
Transliteration differences, legal-suffix differences (LLC vs Limited Liability Company), and word order differences
CAN be the same. Reply with only a JSON object: {"same": true|false, "reason": "<one short sentence>"}"""


def _fmt(r: Rec) -> str:
    return json.dumps(
        {
            "source": r.source,
            "name": r.name,
            "aliases": r.aliases[:5],
            "uei": r.uei,
            "country": r.country,
            "state": r.state,
        }
    )


def llm_same_entity(llm: LLMClient, a: Rec, b: Rec) -> tuple[bool | None, str]:
    """True/False when the model decided; None when it could not (call failed, unparseable reply).
    None keeps the pair in the human review queue instead of silently recording "not a match"."""
    try:
        data = complete_json(llm, SYSTEM, f"Record A: {_fmt(a)}\nRecord B: {_fmt(b)}", _validate, max_tokens=200)
    except ValueError:
        return None, "unparseable LLM reply (after one retry)"
    except LLMError as e:
        return None, f"LLM call failed: {e}"[:300]
    return data["same"], str(data.get("reason", ""))[:300]


def _validate(data: dict) -> dict:
    if not isinstance(data.get("same"), bool):
        raise ValueError('expected {"same": true|false, "reason": "..."}')
    return data


def fake_tiebreak_handler(system: str, user: str) -> str:
    """Offline stand-in: says 'same' when the two names share all long tokens."""
    names = re.findall(r'"name": "([^"]*)"', user)
    if len(names) == 2:
        ta = {t for t in re.findall(r"[a-z0-9]{4,}", names[0].lower())}
        tb = {t for t in re.findall(r"[a-z0-9]{4,}", names[1].lower())}
        same = bool(ta) and (ta <= tb or tb <= ta)
        return json.dumps({"same": same, "reason": "fake: long-token containment"})
    return '{"same": false, "reason": "fake: could not parse"}'
