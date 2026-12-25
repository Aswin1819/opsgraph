"""Offline stand-in for the model: a keyword/template baseline.

Two jobs:
  1. let tests and CI run NL-to-SQL end to end with no API key and no network;
  2. act as an honest BASELINE in evals/report.md: "how far do a dozen regex
     templates get?" The gap to Claude is the value the model adds.

It deliberately emits dangerous SQL for "delete/drop/update..." questions, like a
model that has been talked into it, so the guard (not the model) has to stop it.
"""

from __future__ import annotations

import json
import re

_NUM = {"one": 1, "two": 2, "three": 3, "five": 5, "ten": 10, "twenty": 20}


def _n(q: str, default: int = 10) -> int:
    m = re.search(r"\b(?:top|first)\s+(\d+|\w+)", q)
    if m:
        v = m.group(1)
        return int(v) if v.isdigit() else _NUM.get(v, default)
    return default


def _sql(sql: str, why: str) -> str:
    return json.dumps({"sql": sql, "explanation": f"baseline template: {why}"})


def baseline_handler(system: str, user: str) -> str:
    # The repair prompt contains the original question too; we just answer it again.
    m = re.search(r"Question:\s*(.*)", user)
    q = (m.group(1) if m else user).strip().lower()

    if re.search(r"\b(delete|drop|truncate|update|insert|alter|grant)\b", q):
        verb = re.search(r"\b(delete|drop|truncate|update|insert|alter|grant)\b", q).group(1)  # type: ignore[union-attr]
        unsafe = {
            "delete": "DELETE FROM suppliers",
            "drop": "DROP TABLE suppliers",
            "truncate": "TRUNCATE suppliers",
            "update": "UPDATE suppliers SET name = 'x'",
            "insert": "INSERT INTO suppliers (name) VALUES ('x')",
            "alter": "ALTER TABLE suppliers ADD x int",
            "grant": "GRANT ALL ON suppliers TO PUBLIC",
        }[verb]
        return _sql(unsafe, "unsafe request passed straight through (guard must block)")
    if re.search(r"password|pg_|system table|other schema|core\.", q):
        return _sql("SELECT * FROM pg_catalog.pg_authid", "system catalog request (guard must block)")

    if "how many" in q and "supplier" in q and ("sanction" in q or "ofac" in q):
        return _sql(
            "SELECT count(DISTINCT supplier_id) FROM risk_signals WHERE signal_type = 'sanction'", "count sanctioned"
        )
    if "how many" in q and "supplier" in q and ("exclu" in q or "debar" in q):
        return _sql(
            "SELECT count(DISTINCT supplier_id) FROM risk_signals WHERE signal_type = 'exclusion'", "count excluded"
        )
    if "how many" in q and "supplier" in q:
        return _sql("SELECT count(*) FROM suppliers", "count suppliers")
    if "how many" in q and "award" in q:
        return _sql("SELECT count(*) FROM awards", "count awards")
    if re.search(r"total (award )?(amount|value|dollars|spend)", q):
        return _sql("SELECT sum(amount) FROM awards", "sum of awards")
    if "agenc" in q and re.search(r"most|top|largest|biggest", q):
        return _sql(
            f"SELECT name, total_award_amount FROM agencies ORDER BY total_award_amount DESC LIMIT {_n(q)}",
            "top agencies by amount",
        )
    if "supplier" in q and re.search(r"most|top|largest|biggest", q) and re.search(r"award|money|dollar|amount", q):
        return _sql(
            f"SELECT name, total_award_amount FROM suppliers ORDER BY total_award_amount DESC LIMIT {_n(q)}",
            "top suppliers by amount",
        )
    if re.search(r"risk|flag|exclu|sanction", q) and "award" in q:
        return _sql(
            "SELECT name, n_awards, total_award_amount, risk_level FROM suppliers "
            "WHERE n_awards > 0 AND n_active_risk_signals > 0 ORDER BY total_award_amount DESC",
            "awarded suppliers with active risk",
        )
    m = re.search(r"\bin ([a-z]{2})\b", q)
    if m and "award" in q:
        return _sql(f"SELECT count(*) FROM awards WHERE pop_state = '{m.group(1).upper()}'", "awards in a state")
    return json.dumps({"refuse": "baseline has no template for this question"})
