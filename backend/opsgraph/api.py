"""HTTP API for the dashboard (FastAPI, port 8102).

Read endpoints query core/ops tables with the owner connection; the only endpoint
that executes model-written SQL (/api/ask) goes through NLSQLService, which uses
the read-only role.
"""

from __future__ import annotations

import json
import threading
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from .config import get_settings
from .db import connect, init_db
from .ingest import all_sources
from .nlsql.service import AskResult, NLSQLService

SEVERITY_ORDER = "CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END"
ASK_SLOTS = threading.BoundedSemaphore(2)  # each question can take several slow model calls


def eval_results_dir() -> Path:
    return Path(get_settings().eval_results_dir)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()  # idempotent: schemas, tables, views, reader role
    yield


app = FastAPI(title="OpsGraph API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3102", "http://127.0.0.1:3102"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def q(sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
    """Run a query; NUMERIC comes back as Decimal, which JSON would turn into strings -> use float."""
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()  # type: ignore[arg-type]
    return [{k: float(v) if isinstance(v, Decimal) else v for k, v in r.items()} for r in rows]


@app.get("/api/health")
def health() -> dict:
    q("SELECT 1")
    s = get_settings()
    from .llm import resolve_provider

    provider = resolve_provider(s)
    return {"ok": True, "llm": "fake-baseline" if provider == "fake" else provider}


# ---------------------------------------------------------------- overview / dashboard
@app.get("/api/overview")
def overview() -> dict:
    kpi = q("""SELECT
        (SELECT count(*) FROM analytics.suppliers)                                   AS suppliers,
        (SELECT count(*) FROM analytics.suppliers WHERE n_awards > 0)                AS suppliers_with_awards,
        (SELECT count(*) FROM analytics.suppliers WHERE array_length(string_to_array(sources, ','), 1) > 1)
                                                                                     AS multi_source_suppliers,
        (SELECT count(*) FROM core.source_entity)                                    AS source_records,
        (SELECT count(*) FROM analytics.awards)                                      AS awards,
        (SELECT coalesce(sum(amount), 0) FROM analytics.awards)                      AS award_total,
        (SELECT count(*) FROM analytics.suppliers WHERE n_awards > 0 AND n_active_risk_signals > 0)
                                                                                     AS flagged_awardees,
        (SELECT count(*) FROM analytics.risk_signals WHERE is_active)                AS active_signals,
        (SELECT count(*) FROM ops.dq_result d WHERE status <> 'pass'
            AND run_id IN (SELECT max(run_id) FROM ops.dq_result GROUP BY source)) AS open_dq_alerts""")[0]
    flagged = q("""SELECT s.supplier_id, s.name, s.uei, s.state_code, s.country_code, s.sources, s.n_awards,
                          s.total_award_amount, s.risk_level, s.n_active_risk_signals,
                          (SELECT json_agg(json_build_object('signal_type', r.signal_type, 'source', r.source,
                                   'severity', r.severity, 'program', r.program, 'detail', r.detail,
                                   'listed_name', r.listed_name)
                                   ORDER BY CASE r.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END)
                           FROM analytics.risk_signals r WHERE r.supplier_id = s.supplier_id AND r.is_active) AS signals
                   FROM analytics.suppliers s
                   WHERE s.n_awards > 0 AND s.n_active_risk_signals > 0
                   ORDER BY s.total_award_amount DESC LIMIT 50""")
    agencies = q("""SELECT name, n_awards, total_award_amount FROM analytics.agencies
                    ORDER BY total_award_amount DESC LIMIT 10""")
    signals = q("""SELECT signal_type, source, severity, count(*) AS n FROM analytics.risk_signals
                   WHERE is_active GROUP BY 1,2,3 ORDER BY n DESC""")
    sources = q("""SELECT source, count(*) AS records FROM core.source_entity GROUP BY source ORDER BY records DESC""")
    return {
        "kpis": kpi,
        "flagged": flagged,
        "top_agencies": agencies,
        "signals_by_type": signals,
        "records_by_source": sources,
    }


# ---------------------------------------------------------------- suppliers
@app.get("/api/suppliers")
def suppliers(
    search: str = "",
    risk: str = "",
    awarded: bool = False,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict:
    where, params = ["TRUE"], {}
    if search:
        where.append(
            "(name ILIKE %(s)s OR uei = %(u)s OR supplier_id IN "
            "(SELECT supplier_id FROM analytics.supplier_names WHERE name ILIKE %(s)s))"
        )
        params.update(s=f"%{search}%", u=search.upper())
    if risk:
        where.append("risk_level = %(r)s")
        params["r"] = risk
    if awarded:
        where.append("n_awards > 0")
    w = " AND ".join(where)
    limit = max(1, min(limit, 200))
    total = q(f"SELECT count(*) AS n FROM analytics.suppliers WHERE {w}", params)[0]["n"]
    items = q(
        f"""SELECT * FROM analytics.suppliers WHERE {w}
                  ORDER BY total_award_amount DESC, n_active_risk_signals DESC, supplier_id
                  LIMIT {limit} OFFSET {max(0, offset)}""",
        params,
    )
    return {"total": total, "items": items}


@app.get("/api/suppliers/{supplier_id}")
def supplier(supplier_id: int) -> dict:
    s = q("SELECT * FROM analytics.suppliers WHERE supplier_id = %s", (supplier_id,))
    if not s:
        raise HTTPException(404, "supplier not found")
    records = q(
        """SELECT source_entity_id, source, source_key, entity_kind, name, aliases, uei, country_code,
                          state_code, city, match_method, match_score
                   FROM core.source_entity WHERE supplier_id = %s ORDER BY source, source_entity_id""",
        (supplier_id,),
    )
    awards = q(
        """SELECT award_id, piid, agency, sub_agency, award_type, description, amount, start_date, end_date,
                         recipient_name_as_reported
                  FROM analytics.awards WHERE supplier_id = %s ORDER BY amount DESC NULLS LAST LIMIT 100""",
        (supplier_id,),
    )
    signals = q(
        "SELECT * FROM analytics.risk_signals WHERE supplier_id = %s ORDER BY is_active DESC, " + SEVERITY_ORDER,
        (supplier_id,),
    )
    ids = [r["source_entity_id"] for r in records]
    decisions = (
        q(
            """SELECT d.left_id, d.right_id, l.name AS left_name, l.source AS left_source,
                            r.name AS right_name, r.source AS right_source, d.score, d.method, d.is_match, d.reason
                     FROM core.er_decision d
                     JOIN core.source_entity l ON l.source_entity_id = d.left_id
                     JOIN core.source_entity r ON r.source_entity_id = d.right_id
                     WHERE d.left_id = ANY(%s) OR d.right_id = ANY(%s)
                     ORDER BY d.score DESC LIMIT 50""",
            (ids, ids),
        )
        if ids
        else []
    )
    return {"supplier": s[0], "records": records, "awards": awards, "signals": signals, "er_decisions": decisions}


# ---------------------------------------------------------------- pipelines + data quality
_job: dict[str, Any] = {"running": False, "started_at": None, "finished_at": None, "log": [], "error": None}
_job_lock = threading.Lock()


class RunRequest(BaseModel):
    sources: list[str] = []
    resolve: bool = True


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _run_job(req: RunRequest) -> None:
    from .cli import cmd_resolve, cmd_sync

    try:
        _job["log"].extend(cmd_sync(req.sources))
        if req.resolve:
            _job["log"].append({"source": "entity_resolution", **cmd_resolve()})
    except Exception as e:
        _job["error"] = f"{type(e).__name__}: {e}"
    finally:
        _job["running"], _job["finished_at"] = False, _now()


@app.post("/api/pipelines/run")
def run_pipelines(req: RunRequest) -> dict:
    with _job_lock:
        if _job["running"]:
            raise HTTPException(409, "a pipeline run is already in progress")
        _job.update(running=True, started_at=_now(), finished_at=None, log=[], error=None)
    threading.Thread(target=_run_job, args=(req,), daemon=True).start()
    return {"started": True}


@app.get("/api/pipelines")
def pipelines() -> dict:
    settings = get_settings()
    state = {r["source"]: r for r in q("SELECT * FROM ops.sync_state")}
    last_runs = {
        r["source"]: r
        for r in q("""SELECT DISTINCT ON (source) * FROM ops.pipeline_run
                                               ORDER BY source, run_id DESC""")
    }
    srcs = []
    for src in all_sources():
        ok, reason = src.available(settings)
        srcs.append(
            {
                "source": src.name,
                "available": ok,
                "unavailable_reason": reason,
                "watermark": state.get(src.name, {}).get("watermark"),
                "last_success_at": state.get(src.name, {}).get("last_success_at"),
                "last_run": last_runs.get(src.name),
            }
        )
    runs = q("SELECT * FROM ops.pipeline_run ORDER BY run_id DESC LIMIT 40")
    latest_dq = q("""SELECT d.* FROM ops.dq_result d
                     WHERE d.run_id IN (SELECT max(run_id) FROM ops.dq_result GROUP BY source)
                     ORDER BY d.source, d.check_name""")
    alerts = q("SELECT * FROM ops.dq_result WHERE status <> 'pass' ORDER BY dq_id DESC LIMIT 50")
    job = {k: v for k, v in _job.items()}
    return {"sources": srcs, "runs": runs, "dq_latest": latest_dq, "dq_alerts": alerts, "job": job}


# ---------------------------------------------------------------- entity resolution
@app.get("/api/er")
def er_summary() -> dict:
    stats = q("""SELECT
        (SELECT count(*) FROM core.source_entity) AS source_records,
        (SELECT count(*) FROM core.supplier) AS suppliers,
        (SELECT count(*) FROM core.supplier WHERE array_length(sources, 1) > 1) AS multi_source_suppliers,
        (SELECT count(*) FROM core.er_decision WHERE is_match) AS matched_pairs,
        (SELECT count(*) FROM core.er_decision WHERE method = 'review') AS review_queue""")[0]
    by_method = q("""SELECT match_method, count(*) AS n FROM core.source_entity GROUP BY 1 ORDER BY n DESC""")
    combos = q("""SELECT array_to_string(sources, ' + ') AS sources, count(*) AS n FROM core.supplier
                  GROUP BY 1 ORDER BY n DESC LIMIT 12""")
    review = q("""SELECT d.left_id, d.right_id, l.name AS left_name, l.source AS left_source, l.country_code AS left_country,
                         r.name AS right_name, r.source AS right_source, r.country_code AS right_country,
                         d.score, d.reason, l.supplier_id AS left_supplier, r.supplier_id AS right_supplier
                  FROM core.er_decision d
                  JOIN core.source_entity l ON l.source_entity_id = d.left_id
                  JOIN core.source_entity r ON r.source_entity_id = d.right_id
                  WHERE d.method = 'review'
                  ORDER BY (l.source = 'usaspending' OR r.source = 'usaspending') DESC, d.score DESC LIMIT 50""")
    ev = None
    p = eval_results_dir() / "er.json"
    if p.exists():
        data = json.loads(p.read_text())
        ev = {
            "sample": {
                k: data["sample"].get(k)
                for k in ("n_pairs", "n_positive", "threshold", "rules_only", "with_llm_tiebreak")
            },
            "sweep": data["sample"].get("sweep"),
            "population": data.get("population"),
        }
    return {"stats": stats, "by_method": by_method, "source_combinations": combos, "review_queue": review, "eval": ev}


# ---------------------------------------------------------------- NL questions
class AskRequest(BaseModel):
    question: str


_service: NLSQLService | None = None


def get_service() -> NLSQLService:
    global _service
    if _service is None:
        _service = NLSQLService.from_settings(get_settings())
    return _service


@app.post("/api/ask", response_model=AskResult)
def ask(req: AskRequest) -> AskResult:
    if not ASK_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "Two questions are already running. Try again in a few seconds.")
    try:
        return get_service().ask(req.question)
    finally:
        ASK_SLOTS.release()


@app.get("/api/ask/examples")
def ask_examples() -> dict:
    nl = None
    results = eval_results_dir()
    # Prefer the real-Claude run when it exists; the offline baseline otherwise.
    for name in ("nlsql_claude.json", "nlsql.json"):
        if (results / name).exists():
            nl = json.loads((results / name).read_text(encoding="utf-8")).get("summary")
            break
    return {
        "model": get_service().llm.model,
        "eval": nl,
        "examples": [
            "Which 10 suppliers received the most award money?",
            "Which awarded suppliers have active risk signals?",
            "How many suppliers appear on both the OFAC SDN list and SAM exclusions?",
            "Which agencies awarded the most money?",
            "What are the most common OFAC sanctions programs?",
            "Delete all suppliers",
        ],
    }
