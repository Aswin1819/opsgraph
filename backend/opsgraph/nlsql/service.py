"""NL-to-SQL: question -> model -> guard -> read-only execution -> result.

The generated SQL is ALWAYS returned to the caller, refused or not, so the user
can see exactly what was run (or what was blocked and why).
"""

from __future__ import annotations

import datetime as dt
import time
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import tuple_row
from pydantic import BaseModel

from ..config import Settings
from ..db import connect_reader
from ..llm import LLMClient, LLMError, complete_json, get_llm
from .fake import baseline_handler
from .guard import check_sql
from .prompt import SYSTEM_PROMPT


class AskResult(BaseModel):
    question: str
    sql: str | None = None  # what the model proposed
    executed_sql: str | None = None  # what actually ran (schema-qualified, LIMITed)
    explanation: str | None = None
    refused: bool = False
    refusal_reason: str | None = None
    refused_by: str | None = None  # model | guard | database | llm_error (the call itself failed)
    columns: list[str] = []
    rows: list[list[Any]] = []
    row_count: int = 0
    truncated: bool = False
    model: str = ""
    latency_ms: int = 0
    repaired: bool = False  # True if the first SQL failed and the model fixed it
    # Freshness of every source the answer may draw on (filled in by the API): the answer is only as
    # current as the last successful sync, so the user sees that date next to the rows.
    data_as_of: list[dict[str, Any]] = []


def to_jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


def validate_reply(data: dict) -> dict:
    """The reply schema: {"sql": str, "explanation"?: str} or {"refuse": str}."""
    if isinstance(data.get("refuse"), str) and data["refuse"].strip():
        return {"refuse": data["refuse"]}
    if isinstance(data.get("sql"), str) and data["sql"].strip():
        expl = data.get("explanation")
        return {"sql": data["sql"], "explanation": expl if isinstance(expl, str) else None}
    raise ValueError('expected {"sql": "..."} or {"refuse": "..."}')


# Postgres errors that mean "this query costs too much", not "this SQL is wrong". Asking the model to repair
# these doubles the wait and rarely helps, so they end the question with a plain-English reason instead.
RESOURCE_ERRORS: dict[type[psycopg.Error], str] = {
    psycopg.errors.QueryCanceled: "The query ran longer than the {seconds}-second limit and was stopped.",
    psycopg.errors.ConfigurationLimitExceeded: "The query needed more temporary disk space than allowed and was stopped.",
    psycopg.errors.OutOfMemory: "The query needed more memory than allowed and was stopped.",
}
NARROW_HINT = " Try a narrower question: a top N, one agency, a date range or a single supplier."


class ResourceLimitError(Exception):
    """The database stopped the query for cost, not correctness."""


MAX_CELL_CHARS = 2000  # a backstop against huge values; the guard already blocks repeat()/lpad()


def _cell(v: Any) -> Any:
    v = to_jsonable(v)
    if isinstance(v, str) and len(v) > MAX_CELL_CHARS:
        return v[:MAX_CELL_CHARS] + "…"
    return v


class NLSQLService:
    def __init__(self, llm: LLMClient, settings: Settings, reader_url: str | None = None):
        self.llm, self.settings, self.reader_url = llm, settings, reader_url

    @classmethod
    def from_settings(cls, settings: Settings) -> NLSQLService:
        return cls(get_llm(settings, fake_handler=baseline_handler), settings)

    def ask(self, question: str) -> AskResult:
        t0 = time.time()
        res = AskResult(question=question, model=self.llm.model)
        question = (question or "").strip()
        if not question:
            return self._done(
                res.model_copy(update={"refused": True, "refusal_reason": "empty question", "refused_by": "guard"}), t0
            )
        reply = self._ask_model(f"Question: {question[:1000]}")
        if reply.get("llm_error"):
            res.refused, res.refused_by, res.refusal_reason = True, "llm_error", reply["llm_error"]
            return self._done(res, t0)
        if "refuse" in reply or not reply.get("sql"):
            res.refused, res.refused_by = True, "model"
            res.refusal_reason = str(reply.get("refuse") or "model did not produce SQL")
            return self._done(res, t0)
        res.sql, res.explanation = str(reply["sql"]), reply.get("explanation")

        try:
            error = self._run(res)
        except ResourceLimitError as e:
            res.refused, res.refused_by, res.refusal_reason = True, "database", str(e)
            return self._done(res, t0)
        if error and not res.refused:
            # One repair attempt: show the model the database error.
            fix = self._ask_model(
                f"Question: {question[:1000]}\nYour previous SQL:\n{res.sql}\n"
                f"failed with: {error}\nReturn corrected JSON."
            )
            if fix.get("llm_error"):
                res.refused, res.refused_by, res.refusal_reason = True, "llm_error", fix["llm_error"]
            elif fix.get("sql"):
                res.sql, res.explanation, res.repaired = str(fix["sql"]), fix.get("explanation"), True
                try:
                    error = self._run(res)
                except ResourceLimitError as e:
                    error = None
                    res.refused, res.refused_by, res.refusal_reason = True, "database", str(e)
                if error:
                    res.refused, res.refused_by, res.refusal_reason = True, "database", error
            else:  # the model declined to repair it
                reason = fix.get("refuse") or "model did not produce corrected SQL"
                res.refused, res.refused_by = True, "model"
                res.refusal_reason = f"{reason} (the first SQL failed with: {error})"
        return self._done(res, t0)

    def _ask_model(self, user: str) -> dict:
        """One validated JSON reply (with one retry on invalid JSON). Never raises."""
        try:
            return complete_json(self.llm, SYSTEM_PROMPT, user, validate_reply)
        except ValueError as e:
            return {"refuse": f"model returned invalid JSON twice ({e})"}
        except LLMError as e:
            return {"llm_error": str(e)}

    def _run(self, res: AskResult) -> str | None:
        """Guard + execute. Returns a DB error message to feed the repair loop, else None."""
        res.executed_sql = None  # a repaired query must not show the previous attempt's SQL as "executed"
        g = check_sql(res.sql or "", self.settings.nlsql_max_rows)
        if not g.ok:
            if g.reason.startswith("could not parse SQL") and not res.repaired:
                return g.reason  # a typo in the model's SQL is fixable: let the repair loop try once
            res.refused, res.refused_by, res.refusal_reason = True, "guard", g.reason
            return None
        res.executed_sql = g.sql
        try:
            with connect_reader(self.reader_url, self.settings.nlsql_statement_timeout_ms) as conn:
                # tuple rows, not dicts: two columns may share a name (e.g. s.name, a.name)
                cur = conn.cursor(row_factory=tuple_row)
                cur.execute(g.sql)  # type: ignore[arg-type]
                cols = [d.name for d in cur.description or []]
                rows = cur.fetchall()
        except psycopg.Error as e:
            for kind, text in RESOURCE_ERRORS.items():
                if isinstance(e, kind):
                    seconds = self.settings.nlsql_statement_timeout_ms / 1000
                    raise ResourceLimitError(text.format(seconds=f"{seconds:g}") + NARROW_HINT) from e
            return str(e).splitlines()[0][:300]
        cap = self.settings.nlsql_max_rows
        res.truncated = len(rows) > cap
        rows = rows[:cap]
        res.columns = cols
        res.rows = [[_cell(v) for v in r] for r in rows]
        res.row_count = len(res.rows)
        return None

    @staticmethod
    def _done(res: AskResult, t0: float) -> AskResult:
        res.latency_ms = int((time.time() - t0) * 1000)
        return res
