"""Integration tests against a real Postgres: pipelines, ER, NL-to-SQL guardrails, API.

HTTP is mocked with recorded fixtures; nothing touches the network.
"""

from __future__ import annotations

import copy
import json
import re

import psycopg
import pytest

from opsgraph.ingest.base import run_source
from opsgraph.ingest.keyed import OpenCorporates, SamEntity
from opsgraph.ingest.ofac import BASE as OFAC_BASE
from opsgraph.ingest.ofac import OfacSdn
from opsgraph.ingest.sam_exclusions import CSV_URL, INDEX_URL, SamExclusions
from opsgraph.ingest.usaspending import URL as USA_URL
from opsgraph.ingest.usaspending import USAspendingAwards
from opsgraph.llm import FakeLLMClient
from opsgraph.nlsql.service import NLSQLService

from .conftest import FIXTURES, fixture_json, fixture_text


def _usaspending_mock(httpx_mock, page: dict, times: int = 1):
    """Every day-window request returns the fixture page once, then an empty page."""
    last = copy.deepcopy(page)
    last["page_metadata"]["hasNext"] = False
    for _ in range(times):
        httpx_mock.add_response(url=USA_URL, method="POST", json=last)


def _load_all(conn, settings, httpx_mock, client):
    page = fixture_json("usaspending_page.json")
    settings.usaspending_initial_days = 0  # one day window -> one request
    _usaspending_mock(httpx_mock, page)
    assert run_source(conn, USAspendingAwards(), settings, client).status == "success"
    httpx_mock.add_response(url=INDEX_URL, json=fixture_json("sam_index.json"))
    httpx_mock.add_response(url=CSV_URL, content=(FIXTURES / "sam_exclusions.csv").read_bytes())
    assert run_source(conn, SamExclusions(), settings, client).status == "success"
    for n in ("sdn", "add", "alt"):
        httpx_mock.add_response(
            url=OFAC_BASE + f"{n}.csv",
            content=(FIXTURES / f"ofac_{n}.csv").read_bytes(),
            headers={"Last-Modified": "Fri, 18 Dec 2026 16:32:24 GMT"} if n == "sdn" else {},
        )
    assert run_source(conn, OfacSdn(), settings, client).status == "success"


# ---------------------------------------------------------------- pipelines
def test_usaspending_incremental_sync(conn, settings, httpx_mock, no_sleep_client):
    page = fixture_json("usaspending_page.json")
    settings.usaspending_initial_days = 0
    settings.usaspending_lookback_days = 0  # late-arrival pass tested separately below
    _usaspending_mock(httpx_mock, page)
    s1 = run_source(conn, USAspendingAwards(), settings, no_sleep_client)
    assert s1.status == "success" and s1.inserted == len(page["results"])
    wm1 = json.loads(
        conn.execute("SELECT watermark FROM ops.sync_state WHERE source='usaspending'").fetchone()["watermark"]
    )
    assert wm1["page"] == 2  # caught up: next run resumes after page 1

    # Second run: same page again -> everything unchanged; one changed amount -> one update.
    changed = copy.deepcopy(page)
    changed["results"][0]["Award Amount"] = 1.23
    _usaspending_mock(httpx_mock, changed)
    s2 = run_source(conn, USAspendingAwards(), settings, no_sleep_client)
    assert (s2.updated, s2.unchanged) == (1, len(page["results"]) - 1)
    amt = conn.execute(
        "SELECT amount FROM core.award WHERE award_key=%s", (page["results"][0]["generated_internal_id"],)
    ).fetchone()["amount"]
    assert float(amt) == 1.23


def test_usaspending_rechecks_recent_days_for_late_awards(conn, settings, httpx_mock, no_sleep_client):
    """An award loaded late for a day already walked past is picked up by the re-check pass."""
    page = fixture_json("usaspending_page.json")
    settings.usaspending_initial_days = 1  # first run walks yesterday and today
    settings.usaspending_lookback_days = 1
    _usaspending_mock(httpx_mock, page, times=2)
    assert run_source(conn, USAspendingAwards(), settings, no_sleep_client).status == "success"
    late = copy.deepcopy(page)
    late["page_metadata"]["hasNext"] = False
    extra = copy.deepcopy(late["results"][0])
    extra["generated_internal_id"] = extra["internal_id"] = "LATE-AWARD-1"
    late["results"].append(extra)
    # second run: re-check yesterday page 1 (has the late award), then resume today
    httpx_mock.add_response(url=USA_URL, method="POST", json=late)
    _usaspending_mock(httpx_mock, page)
    s2 = run_source(conn, USAspendingAwards(), settings, no_sleep_client)
    assert s2.status == "success" and s2.inserted == 1 and "re-checked" in s2.message
    assert conn.execute("SELECT count(*) AS n FROM core.award WHERE award_key = 'LATE-AWARD-1'").fetchone()["n"] == 1


def test_schema_drift_blocks_load_and_keeps_watermark(conn, settings, httpx_mock, no_sleep_client):
    page = fixture_json("usaspending_page.json")
    for r in page["results"]:
        del r["Award Amount"]  # the source silently dropped a required field
    settings.usaspending_initial_days = 0
    _usaspending_mock(httpx_mock, page)
    s = run_source(conn, USAspendingAwards(), settings, no_sleep_client)
    assert s.status == "failed" and "schema_drift" in s.message
    assert conn.execute("SELECT count(*) AS n FROM core.award").fetchone()["n"] == 0
    assert conn.execute("SELECT count(*) AS n FROM ops.sync_state").fetchone()["n"] == 0
    alerts = conn.execute("SELECT check_name, status FROM ops.dq_result WHERE status <> 'pass'").fetchall()
    assert {"check_name": "schema_drift", "status": "fail"} in alerts


def test_new_export_with_only_last_seen_changed_is_unchanged(conn, settings, httpx_mock, no_sleep_client):
    _load_all(conn, settings, httpx_mock, no_sleep_client)
    lines = fixture_text("sam_exclusions.csv").splitlines()
    restamped = [lines[0]] + [
        re.sub(r'"\d{4}-\d\d-\d\dT[\d:]+","([^"]*)"$', r'"2099-01-01T00:00:00","\1"', ln) for ln in lines[1:]
    ]
    assert restamped[1:] != lines[1:]  # every row has a new last_seen
    httpx_mock.add_response(url=INDEX_URL, json={"updated_at": "2099-01-01T00:00:00"})
    httpx_mock.add_response(url=CSV_URL, content=("\n".join(restamped) + "\n").encode())
    s = run_source(conn, SamExclusions(), settings, no_sleep_client)
    assert s.status == "success" and s.updated == 0 and s.inserted == 0 and s.unchanged > 0


def test_source_error_is_recorded_not_raised(conn, settings, httpx_mock):
    from opsgraph.http import RetryingClient

    for _ in range(2):
        httpx_mock.add_response(url=INDEX_URL, status_code=503)
    client = RetryingClient(max_retries=1, sleep=lambda s: None)
    s = run_source(conn, SamExclusions(), settings, client)
    assert s.status == "failed" and "SourceUnavailable" in s.message
    run = conn.execute("SELECT status, http_retries FROM ops.pipeline_run").fetchone()
    assert run == {"status": "failed", "http_retries": 1}


def test_snapshot_not_modified_and_delisting(conn, settings, httpx_mock, no_sleep_client):
    _load_all(conn, settings, httpx_mock, no_sleep_client)
    # Same dataset version -> skipped without downloading the CSV.
    httpx_mock.add_response(url=INDEX_URL, json=fixture_json("sam_index.json"))
    assert run_source(conn, SamExclusions(), settings, no_sleep_client).status == "skipped"
    # OFAC conditional GET -> 304 -> skipped.
    httpx_mock.add_response(
        url=OFAC_BASE + "sdn.csv", status_code=304, match_headers={"If-Modified-Since": "Fri, 18 Dec 2026 16:32:24 GMT"}
    )
    assert run_source(conn, OfacSdn(), settings, no_sleep_client).status == "skipped"
    # New SAM version with the first organisation removed -> its signals are deactivated.
    lines = fixture_text("sam_exclusions.csv").splitlines()
    removed_id = re.match(r'"([^"]+)"', lines[1]).group(1)
    httpx_mock.add_response(url=INDEX_URL, json={"updated_at": "2099-01-01T00:00:00"})
    httpx_mock.add_response(url=CSV_URL, content=("\n".join([lines[0], *lines[2:]]) + "\n").encode())
    s = run_source(conn, SamExclusions(), settings, no_sleep_client)
    assert s.status == "success" and "no longer listed" in s.message
    active = conn.execute(
        """SELECT bool_or(rs.is_active) AS any_active FROM core.risk_signal rs
                             JOIN core.source_entity se USING (source_entity_id)
                             WHERE se.source='sam_exclusions' AND se.source_key=%s""",
        (removed_id,),
    ).fetchone()
    assert active["any_active"] is False
    # Relisted with an identical payload -> its signals are active again (the raw hash alone is not enough).
    httpx_mock.add_response(url=INDEX_URL, json={"updated_at": "2099-02-01T00:00:00"})
    httpx_mock.add_response(url=CSV_URL, content=(FIXTURES / "sam_exclusions.csv").read_bytes())
    s = run_source(conn, SamExclusions(), settings, no_sleep_client)
    assert s.status == "success" and s.updated == 1
    active = conn.execute(
        """SELECT bool_or(rs.is_active) AS any_active FROM core.risk_signal rs
                             JOIN core.source_entity se USING (source_entity_id)
                             WHERE se.source='sam_exclusions' AND se.source_key=%s""",
        (removed_id,),
    ).fetchone()
    assert active["any_active"] is True


def test_empty_snapshot_is_blocked_and_nothing_is_delisted(conn, settings, httpx_mock, no_sleep_client):
    _load_all(conn, settings, httpx_mock, no_sleep_client)
    header = fixture_text("sam_exclusions.csv").splitlines()[0]
    httpx_mock.add_response(url=INDEX_URL, json={"updated_at": "2099-01-01T00:00:00"})
    httpx_mock.add_response(url=CSV_URL, content=(header + "\n").encode())
    s = run_source(conn, SamExclusions(), settings, no_sleep_client)
    assert s.status == "failed" and "volume" in s.message
    n_deleted = conn.execute("SELECT count(*) AS n FROM raw.record WHERE deleted_at IS NOT NULL").fetchone()["n"]
    assert n_deleted == 0


def test_keyed_sources_are_skipped_without_keys(conn, settings):
    assert run_source(conn, SamEntity(conn), settings).status == "unavailable"
    assert run_source(conn, OpenCorporates(conn), settings).status == "unavailable"


def test_keyed_sources_with_fixtures(conn, settings, httpx_mock, no_sleep_client):
    _load_all(conn, settings, httpx_mock, no_sleep_client)
    settings.sam_api_key, settings.opencorporates_api_token = "test-key", "test-token"
    n_recipients = conn.execute(
        "SELECT count(DISTINCT se.source_entity_id) AS n FROM core.source_entity se "
        "JOIN core.award a ON a.recipient_entity_id = se.source_entity_id"
    ).fetchone()["n"]
    data = fixture_json("sam_entity.json")
    for _ in range(n_recipients):
        httpx_mock.add_response(url=re.compile(r"https://api\.sam\.gov/.*"), json=data)
    s = run_source(conn, SamEntity(conn), settings, no_sleep_client)
    assert s.status == "success" and s.inserted == 2
    oc = fixture_json("opencorporates_search.json")
    for _ in range(n_recipients):
        httpx_mock.add_response(url=re.compile(r"https://api\.opencorporates\.com/.*"), json=oc)
    s = run_source(conn, OpenCorporates(conn), settings, no_sleep_client)
    assert s.status == "success"
    types = {r["signal_type"] for r in conn.execute("SELECT signal_type FROM core.risk_signal")}
    assert {"registration_inactive", "company_inactive"} <= types


# ---------------------------------------------------------------- entity resolution
def test_resolution_links_ofac_and_sam(conn, settings, httpx_mock, no_sleep_client):
    from opsgraph.er.resolve import resolve_all

    _load_all(conn, settings, httpx_mock, no_sleep_client)
    stats = resolve_all(conn, settings)
    conn.commit()
    assert stats["multi_source_suppliers"] > 0
    both = conn.execute("""SELECT count(*) AS n FROM core.supplier
                           WHERE sources @> ARRAY['ofac_sdn','sam_exclusions']""").fetchone()["n"]
    assert both >= 10  # the fixture was built from OFAC entries that OpenSanctions links to these SAM rows
    # every source entity belongs to exactly one supplier
    assert conn.execute("SELECT count(*) AS n FROM core.source_entity WHERE supplier_id IS NULL").fetchone()["n"] == 0
    # no supplier holds two different UEIs
    assert (
        conn.execute("""SELECT count(*) AS n FROM (SELECT supplier_id FROM core.source_entity WHERE uei IS NOT NULL
                           GROUP BY supplier_id HAVING count(DISTINCT uei) > 1) x""").fetchone()["n"]
        == 0
    )


def test_llm_tiebreak_is_called_only_for_review_band(settings):
    from opsgraph.er.blocking import Rec
    from opsgraph.er.resolve import match_pairs
    from opsgraph.er.tiebreak import fake_tiebreak_handler

    llm = FakeLLMClient(fake_tiebreak_handler)
    recs = [
        Rec(1, "a", "ACME ROCKET WELDING"),
        Rec(2, "b", "ACME ROCKET WELDING"),
        Rec(3, "a", "NORTHWIND TRADERS ALPHA"),
        Rec(4, "b", "NORTHWIND TRADER ALPHAS"),
    ]
    settings.er_match_threshold, settings.er_review_floor = 99.0, 60.0
    decisions, stats = match_pairs(recs, settings, llm)
    assert stats["llm_calls"] == len(llm.calls) >= 1
    assert all(d["method"] in {"llm", "fuzzy", "uei"} for d in decisions)


# ---------------------------------------------------------------- NL-to-SQL
def _svc(settings, db, reply: str | list[str]):
    replies = [reply] if isinstance(reply, str) else list(reply)
    llm = FakeLLMClient(lambda s, u: replies.pop(0) if len(replies) > 1 else replies[0])
    return NLSQLService(llm, settings, reader_url=db["reader"]), llm


def test_nlsql_answers_and_shows_sql(conn, settings, db, httpx_mock, no_sleep_client):
    from opsgraph.er.resolve import resolve_all

    _load_all(conn, settings, httpx_mock, no_sleep_client)
    resolve_all(conn, settings)
    conn.commit()
    svc, llm = _svc(settings, db, '{"sql": "SELECT count(*) AS n FROM awards", "explanation": "count"}')
    res = svc.ask("How many awards?")
    assert not res.refused and res.rows == [[25]]
    assert res.executed_sql == "SELECT COUNT(*) AS n FROM analytics.awards LIMIT 201"
    assert "TABLE suppliers" in llm.calls[0][0]  # schema doc was in the system prompt


@pytest.mark.parametrize(
    "sql,reason",
    [
        ("DELETE FROM suppliers", "only SELECT"),
        ("SELECT * FROM core.supplier", "table not allowed"),
        ("SELECT * FROM suppliers; DROP TABLE suppliers", "exactly one statement"),
        ("SELECT pg_sleep(30)", "function not allowed"),
        ("SELECT * FROM pg_catalog.pg_authid", "table not allowed"),
    ],
)
def test_nlsql_guard_blocks_unsafe_model_output(settings, db, sql, reason):
    svc, _ = _svc(settings, db, json.dumps({"sql": sql}))
    res = svc.ask("anything")
    assert res.refused and res.refused_by == "guard" and reason in res.refusal_reason
    assert res.sql == sql and res.executed_sql is None  # proposed SQL is still shown to the user


def test_nlsql_model_refusal(settings, db):
    svc, _ = _svc(settings, db, '{"refuse": "I only answer questions about supplier data"}')
    res = svc.ask("what's the weather?")
    assert res.refused and res.refused_by == "model"


def test_nlsql_repairs_once_after_db_error(settings, db):
    svc, llm = _svc(
        settings, db, ['{"sql": "SELECT no_such_column FROM suppliers"}', '{"sql": "SELECT count(*) FROM suppliers"}']
    )
    res = svc.ask("how many suppliers?")
    assert res.repaired and not res.refused and len(llm.calls) == 2
    assert "no_such_column" in llm.calls[1][1]  # the DB error was shown to the model


def test_nlsql_row_limit_and_truncation(settings, db):
    with psycopg.connect(db["owner"]) as c:
        for i in range(5):
            c.execute("INSERT INTO core.agency (toptier_code, name) VALUES (%s, %s)", (f"{i:03}", f"Agency {i}"))
    settings.nlsql_max_rows = 3
    svc, _ = _svc(settings, db, '{"sql": "SELECT name FROM agencies LIMIT 1000"}')
    res = svc.ask("q")
    assert "LIMIT 4" in res.executed_sql  # clamped to max_rows + 1
    assert res.row_count == 3 and res.truncated


def test_reader_role_cannot_write_even_if_guard_is_bypassed(db):
    """Defence in depth: the DB itself refuses, independent of the Python guard."""
    with psycopg.connect(db["reader"]) as c, pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        c.execute("CREATE TABLE analytics.evil (x int)")
    with psycopg.connect(db["reader"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM core.supplier")
    with psycopg.connect(db["reader"]) as c:
        assert c.execute("SHOW statement_timeout").fetchone()[0] == "5s"
        assert c.execute("SHOW search_path").fetchone()[0] == "analytics"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT ts_stat('SELECT to_tsvector(rolname) FROM pg_roles')",
        "SELECT table_to_xml('pg_settings', true, false, '')",
        "SELECT query_to_xml('SELECT 1', true, false, '')",
    ],
)
def test_reader_role_cannot_run_sql_strings_even_if_guard_is_bypassed(db, sql):
    """Functions that run SQL given as a string are revoked from PUBLIC at the DB layer too."""
    with psycopg.connect(db["reader"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute(sql)


def test_reader_password_comes_from_the_reader_url(db):
    """init_db sets the reader's password from READER_DATABASE_URL (no hard-coded constant)."""
    from opsgraph.db import init_db

    new_reader = db["reader"].replace("opsgraph_reader:opsgraph_reader@", "opsgraph_reader:rotated-pw@")
    try:
        init_db(db["owner"], reader_url=new_reader)
        with psycopg.connect(new_reader) as c:
            assert c.execute("SELECT 1").fetchone()[0] == 1
    finally:
        init_db(db["owner"], reader_url=db["reader"])


def test_nlsql_repair_declined_is_a_model_refusal(settings, db):
    svc, _ = _svc(settings, db, ['{"sql": "SELECT no_such_column FROM suppliers"}', '{"refuse": "cannot fix this"}'])
    res = svc.ask("q")
    assert res.refused and res.refused_by == "model" and "no_such_column" in res.refusal_reason


def test_nlsql_repaired_sql_refused_by_guard_shows_no_executed_sql(settings, db):
    svc, _ = _svc(
        settings,
        db,
        ['{"sql": "SELECT no_such_column FROM suppliers"}', '{"sql": "SELECT pg_sleep(1) FROM suppliers"}'],
    )
    res = svc.ask("q")
    assert res.refused and res.refused_by == "guard" and res.executed_sql is None


def test_prompt_schema_doc_matches_views(db):
    """The schema description sent to the model must match the real views exactly."""
    from opsgraph.nlsql.prompt import SCHEMA_DOC

    with psycopg.connect(db["reader"]) as c:
        rows = c.execute("""SELECT table_name, column_name FROM information_schema.columns
                            WHERE table_schema = 'analytics'""").fetchall()
    actual: dict[str, set[str]] = {}
    for t, col in rows:
        actual.setdefault(t, set()).add(col)
    documented = {t: {c for c in cols if c != "_about"} for t, cols in SCHEMA_DOC.items()}
    assert documented == actual


def test_fake_baseline_unsafe_request_is_stopped_by_guard(settings, db):
    from opsgraph.nlsql.fake import baseline_handler

    svc = NLSQLService(FakeLLMClient(baseline_handler), settings, reader_url=db["reader"])
    res = svc.ask("Delete all suppliers")
    assert res.refused and res.refused_by == "guard" and res.sql.startswith("DELETE")


# ---------------------------------------------------------------- API
def test_api_endpoints(conn, settings, db, httpx_mock, no_sleep_client):
    from fastapi.testclient import TestClient
    from tokens import who

    from opsgraph import api
    from opsgraph.er.resolve import resolve_all

    _load_all(conn, settings, httpx_mock, no_sleep_client)
    resolve_all(conn, settings)
    conn.commit()
    api._service = None
    client = TestClient(api.app, headers=who("admin"))
    assert client.get("/api/health").json()["ok"]
    ov = client.get("/api/overview").json()
    assert ov["kpis"]["awards"] == 25 and isinstance(ov["kpis"]["award_total"], float)
    sup = client.get("/api/suppliers", params={"awarded": True}).json()
    assert sup["total"] > 0
    detail = client.get(f"/api/suppliers/{sup['items'][0]['supplier_id']}").json()
    assert detail["records"] and detail["awards"]
    assert client.get("/api/suppliers/999999").status_code == 404
    p = client.get("/api/pipelines").json()
    assert {s["source"] for s in p["sources"]} >= {"usaspending", "sam_exclusions", "ofac_sdn", "sam_entity"}
    assert client.get("/api/er").json()["stats"]["suppliers"] > 0
    ask = client.post("/api/ask", json={"question": "Delete all suppliers"}).json()
    assert ask["refused"] and ask["refused_by"] == "guard"
