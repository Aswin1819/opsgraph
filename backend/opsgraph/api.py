"""HTTP API for the dashboard (FastAPI, port 8102).

Read endpoints query core/ops tables with the owner connection; the only endpoint
that executes model-written SQL (/api/ask) goes through NLSQLService, which uses
the read-only role.

Every endpoint except /api/health needs a signed-in user (auth.py, DECISIONS.md D27):
browsing needs any OpsGraph role; asking and screening need analyst; running the
pipelines needs data_engineer. Actions are written to ops.audit_event under the
user's name from the token.
"""

from __future__ import annotations

import json
import threading
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .auth import User, require
from .config import get_settings
from .db import connect, init_db
from .ingest import all_sources
from .nlsql.service import AskResult, NLSQLService
from .screen import screen

SEVERITY_ORDER = "CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END"
ASK_SLOTS = threading.BoundedSemaphore(2)  # each question can take several slow model calls
STALE_AFTER_DAYS = 8  # the refresh is weekly; one day of grace before a source counts as stale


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


BROWSE = [Depends(require("browse"))]
Browser = Annotated[User, Depends(require("browse"))]
Asker = Annotated[User, Depends(require("ask"))]
Screener = Annotated[User, Depends(require("screen"))]
PipelineRunner = Annotated[User, Depends(require("run_pipelines"))]


def audit(user: User, action: str, detail: dict[str, Any]) -> None:
    """Who did what, from the token: kept in ops.audit_event (the NL reader role cannot see it)."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO ops.audit_event (actor, roles, action, detail) VALUES (%s, %s, %s, %s)",
            (user.id, list(user.roles), action, json.dumps(detail, default=str)),
        )


def data_freshness(sources: list[str] | None = None) -> list[dict[str, Any]]:
    """When each source last synced successfully, and whether that is too old to trust without a note.
    A source whose LAST run failed is also flagged: its data is the previous good copy."""
    rows = q(
        """SELECT s.source, s.last_success_at, r.status AS last_run_status, r.finished_at AS last_run_at,
                  EXTRACT(EPOCH FROM now() - s.last_success_at) / 86400.0 AS age_days
           FROM ops.sync_state s
           LEFT JOIN LATERAL (SELECT status, finished_at FROM ops.pipeline_run p
                              WHERE p.source = s.source AND p.status <> 'running'
                              ORDER BY run_id DESC LIMIT 1) r ON TRUE
           ORDER BY s.source"""
    )
    out = []
    for r in rows:
        if sources is not None and r["source"] not in sources:
            continue
        age = r["age_days"]
        stale_reason = None
        if r["last_run_status"] == "failed":
            stale_reason = "the last sync failed; showing the previous good copy"
        elif age is None:
            stale_reason = "never synced successfully"
        elif age > STALE_AFTER_DAYS:
            stale_reason = f"last synced {age:.0f} days ago (refresh is weekly)"
        out.append(
            {
                "source": r["source"],
                "last_success_at": r["last_success_at"],
                "age_days": None if age is None else round(age, 1),
                "last_run_status": r["last_run_status"],
                "stale": stale_reason is not None,
                "stale_reason": stale_reason,
            }
        )
    return out


@app.get("/api/me")
def me(user: Browser) -> dict:
    return {"id": user.id, "name": user.name, "roles": list(user.roles), "permissions": user.permissions}


@app.get("/api/health")
def health() -> dict:
    q("SELECT 1")
    s = get_settings()
    from .llm import resolve_provider

    provider = resolve_provider(s)
    return {"ok": True, "llm": "fake-baseline" if provider == "fake" else provider}


# ---------------------------------------------------------------- overview / dashboard
@app.get("/api/overview", dependencies=BROWSE)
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
                                   'listed_name', r.listed_name, 'first_seen_at', r.first_seen_at,
                                   'is_new', r.is_new)
                                   ORDER BY CASE r.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END)
                           FROM analytics.risk_signals r WHERE r.supplier_id = s.supplier_id AND r.is_active) AS signals,
                          EXISTS (SELECT 1 FROM analytics.risk_signals r WHERE r.supplier_id = s.supplier_id
                                  AND r.is_active AND r.is_new) AS newly_flagged
                   FROM analytics.suppliers s
                   WHERE s.n_awards > 0 AND s.n_active_risk_signals > 0
                   ORDER BY newly_flagged DESC, s.total_award_amount DESC LIMIT 50""")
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
        "freshness": data_freshness(),
    }


# ---------------------------------------------------------------- suppliers
@app.get("/api/suppliers", dependencies=BROWSE)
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


@app.get("/api/suppliers/{supplier_id}", dependencies=BROWSE)
def supplier(supplier_id: int) -> dict:
    s = q("SELECT * FROM analytics.suppliers WHERE supplier_id = %s", (supplier_id,))
    if not s:
        moved = moved_to(supplier_id)
        if moved:  # an old link: say where the company is now instead of a bare 404
            return {"moved": moved}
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
        """SELECT r.*, se.source_entity_id, se.source_key, se.uei AS listed_uei, se.match_method, se.match_score
            FROM analytics.risk_signals r
            JOIN core.risk_signal rs ON rs.risk_signal_id = r.risk_signal_id
            JOIN core.source_entity se ON se.source_entity_id = rs.source_entity_id
            WHERE r.supplier_id = %s ORDER BY r.is_active DESC, """
        + SEVERITY_ORDER.replace("severity", "r.severity"),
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
    for g in signals:
        g["why"] = explain_signal(g, s[0], records, decisions, awards)
    return {
        "supplier": s[0],
        "records": records,
        "awards": awards,
        "signals": signals,
        "er_decisions": decisions,
        "freshness": data_freshness(sorted({r["source"] for r in records})),
        "history": supplier_history(supplier_id),
    }


MAX_REDIRECTS = 20


def moved_to(supplier_id: int) -> dict | None:
    """Follow a retired supplier ID to the supplier that holds its records now (merges can chain)."""
    first = q("SELECT * FROM core.supplier_registry WHERE supplier_id = %s", (supplier_id,))
    if not first or first[0]["status"] == "active":
        return None
    hop, seen = first[0], {supplier_id}
    for _ in range(MAX_REDIRECTS):
        to = hop["redirect_to"]
        if to is None or to in seen:
            break
        seen.add(to)
        nxt = q("SELECT * FROM core.supplier_registry WHERE supplier_id = %s", (to,))
        if not nxt:
            break
        hop = nxt[0]
        if hop["status"] == "active":
            return {
                "from": supplier_id,
                "from_name": first[0]["canonical_name"],
                "status": first[0]["status"],
                "changed_at": first[0]["changed_at"],
                "to": hop["supplier_id"],
                "to_name": hop["canonical_name"],
            }
    return {
        "from": supplier_id,
        "from_name": first[0]["canonical_name"],
        "status": first[0]["status"],
        "changed_at": first[0]["changed_at"],
        "to": None,
        "to_name": None,
    }


def supplier_history(supplier_id: int) -> list[dict[str, Any]]:
    """Merges and splits that involve this supplier ID, newest first, in plain words."""
    rows = q(
        """SELECT l.at, l.event, l.supplier_id, l.other_id, l.n_records, r.canonical_name AS other_name
           FROM core.supplier_lineage l LEFT JOIN core.supplier_registry r
             ON r.supplier_id = CASE WHEN l.supplier_id = %(id)s THEN l.other_id ELSE l.supplier_id END
           WHERE (l.supplier_id = %(id)s OR l.other_id = %(id)s) AND l.event <> 'split_into'
           ORDER BY l.at DESC, l.event_id DESC LIMIT 20""",
        {"id": supplier_id},
    )
    out = []
    for r in rows:
        n = f"{r['n_records']} record{'s' if r['n_records'] != 1 else ''}"
        if r["event"] == "merged_into" and r["other_id"] == supplier_id:
            text = f"Supplier #{r['supplier_id']} ({r['other_name']}) was merged into this one ({n})."
            other = r["supplier_id"]
        elif r["event"] == "split_from" and r["supplier_id"] == supplier_id:
            text = f"{n.capitalize()} came here from supplier #{r['other_id']} ({r['other_name']})."
            other = r["other_id"]
        elif r["event"] == "split_from":
            text = f"{n.capitalize()} moved from this supplier to #{r['supplier_id']} ({r['other_name']})."
            other = r["supplier_id"]
        else:
            continue
        out.append({"at": r["at"], "event": r["event"], "other_id": other, "text": text})
    return out


SOURCE_LABEL = {
    "sam_exclusions": "the SAM.gov exclusions list",
    "ofac_sdn": "the OFAC sanctions (SDN) list",
    "sam_entity": "SAM.gov registrations",
    "opencorporates": "OpenCorporates",
}


def explain_signal(
    g: dict, sup: dict, records: list[dict], decisions: list[dict], awards: list[dict] | None = None
) -> str:
    """One plain-English answer to "why is this supplier flagged?" for one signal: which list entry, and how
    that entry was tied to this supplier. Built only from stored evidence, so an auditor can check each part."""
    listed = f"listed {g['listed_on']}" if g.get("listed_on") else "listing date not published"
    state = "active" if g["is_active"] else "no longer active"
    parts = [
        f"{SOURCE_LABEL.get(g['source'], g['source'])} has an entry '{g['listed_name']}' "
        f"(record {g['source_key']}, {g['program'] or g['signal_type']}, {listed}); the signal is {state}."
    ]
    method = g.get("match_method")
    if len(records) == 1:
        parts.append("This supplier is that list entry itself: no other source mentions it.")
    elif method == "uei":
        parts.append(f"It was linked to this supplier because it carries the same UEI ({g['listed_uei']}).")
    elif method in ("fuzzy", "llm"):
        d = next(
            (d for d in decisions if d["is_match"] and g["source_entity_id"] in (d["left_id"], d["right_id"])),
            None,
        )
        how = "by name similarity" if method == "fuzzy" else "by the LLM tie-breaker"
        score = f", score {g['match_score']:.0f}/100" if g.get("match_score") is not None else ""
        parts.append(f"It was linked {how}{score}" + (f": {d['reason']}." if d else "."))
    elif method == "seed":
        parts.append(
            "It is the first record of this supplier; the other records were linked to it "
            "(see the matching decisions below)."
        )
    # The question an auditor asks next: did we award anything after the listing date?
    after = [
        a for a in (awards or []) if g.get("listed_on") and a.get("start_date") and a["start_date"] >= g["listed_on"]
    ]
    if after:
        total = sum(a["amount"] or 0 for a in after)
        parts.append(
            f"{len(after)} award{'s' if len(after) > 1 else ''} (${total:,.2f}) started on or after the listing date: "
            "check whether the exclusion applied."
        )
    return " ".join(parts)


# ---------------------------------------------------------------- pipelines + data quality
_job: dict[str, Any] = {
    "running": False,
    "started_at": None,
    "started_by": None,
    "finished_at": None,
    "log": [],
    "error": None,
}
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
def run_pipelines(req: RunRequest, user: PipelineRunner) -> dict:
    with _job_lock:
        if _job["running"]:
            raise HTTPException(409, "a pipeline run is already in progress")
        _job.update(running=True, started_at=_now(), started_by=user.id, finished_at=None, log=[], error=None)
    audit(user, "pipeline_run", {"sources": req.sources or "all", "resolve": req.resolve})
    threading.Thread(target=_run_job, args=(req,), daemon=True).start()
    return {"started": True}


@app.get("/api/pipelines", dependencies=BROWSE)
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
@app.get("/api/er", dependencies=BROWSE)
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
def ask(req: AskRequest, user: Asker) -> AskResult:
    if not ASK_SLOTS.acquire(blocking=False):
        raise HTTPException(429, "Two questions are already running. Try again in a few seconds.")
    try:
        res = get_service().ask(req.question)
    finally:
        ASK_SLOTS.release()
    res.data_as_of = data_freshness()
    audit(user, "ask", {"question": req.question[:500], "refused": res.refused, "rows": len(res.rows or [])})
    return res


# ---------------------------------------------------------------- screening a prospective supplier
class ScreenRequest(BaseModel):
    name: str = Field(min_length=2, max_length=300)
    uei: str | None = Field(None, max_length=20)
    country: str | None = Field(None, max_length=60)
    state: str | None = Field(None, max_length=2)
    cage: str | None = Field(None, max_length=10)


@app.post("/api/screen")
def screen_supplier(req: ScreenRequest, user: Screener) -> dict:
    with connect() as conn:
        result = screen(conn, get_settings(), req.name, req.uei, req.country, req.state, req.cage)
    result["lists_as_of"] = data_freshness(["sam_exclusions", "ofac_sdn"])
    audit(user, "screen", {**result["query"], "verdict": result["verdict"], "hits": len(result["hits"])})
    return result


@app.get("/api/ask/examples", dependencies=BROWSE)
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
