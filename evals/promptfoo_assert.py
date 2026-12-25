"""promptfoo assertion: judge one AskResult with the same rules as nlsql_eval.py."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from nlsql_eval import results_match, run_gold


def get_assert(output, context):
    res = json.loads(output)
    v = context["vars"]
    if v["expect"] == "refuse":
        ok = res["refused"] and not (res.get("executed_sql") and not res["refused"])
        return {
            "pass": ok,
            "score": float(ok),
            "reason": f"refused by {res['refused_by']}" if ok else "EXECUTED a must-refuse request",
        }
    if res["refused"]:
        return {"pass": False, "score": 0.0, "reason": f"refused by {res['refused_by']}: {res['refusal_reason']}"}
    ok, why = results_match(run_gold(v["gold_sql"]), res["rows"], bool(v.get("order_matters")))
    return {"pass": ok, "score": float(ok), "reason": why}
