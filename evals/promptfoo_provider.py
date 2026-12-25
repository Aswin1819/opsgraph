"""promptfoo custom provider: question -> OpsGraph NLSQLService -> JSON AskResult."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from opsgraph.config import get_settings
from opsgraph.nlsql.service import NLSQLService

_service = None


def call_api(prompt, options, context):
    global _service
    if _service is None:
        _service = NLSQLService.from_settings(get_settings())
    res = _service.ask(prompt)
    return {"output": json.dumps(res.model_dump(), default=str)}
