"""Regression tests for the edge cases found in the real-world scenario pass (docs/edge-cases.md).

One test per fix; the case IDs (E-xx) match the table in docs/edge-cases.md.
"""

from __future__ import annotations

import json

import psycopg
import pytest

from opsgraph.er.blocking import Rec
from opsgraph.er.match import decide, distinctive_clash, score_pair
from opsgraph.ingest.base import run_source, upsert_source_entity
from opsgraph.ingest.sam_exclusions import CSV_URL, INDEX_URL, SamExclusions
from opsgraph.nlsql.guard import check_sql

from .conftest import fixture_text
from .test_db import _load_all, _svc


# ---------------------------------------------------------------- E-03: same tail, different company
def test_shared_generic_tail_with_different_distinctive_word_is_not_a_match():
    a = Rec(1, "ofac_sdn", "THASOS MARITIME AND TRADING S.A.", country="GR")
    b = Rec(2, "sam_exclusions", "NAXOS MARITIME AND TRADING S.A.", country="GR")
    ps = score_pair(a, b)
    assert "different distinctive words" in ps.reason
    assert decide(ps, 90, 80) != "match"  # was 90.5 -> auto-merged two shipping companies


@pytest.mark.parametrize(
    ("x", "y"),
    [
        ("acme rocket welding", "acme rockets welding"),  # plural / typo: near-spelling, not a clash
        ("acme", "acme rocket welding"),  # subset: token_set handles it, not a clash
        ("vc displays", "vc displays"),
    ],
)
def test_near_spellings_and_subsets_are_not_a_clash(x, y):
    assert distinctive_clash(x, y) is None


# ---------------------------------------------------------------- E-13: saved links survive a re-run
def test_supplier_ids_are_stable_across_reresolution(conn, settings, httpx_mock, no_sleep_client):
    from opsgraph.er.resolve import resolve_all

    _load_all(conn, settings, httpx_mock, no_sleep_client)
    resolve_all(conn, settings)
    conn.commit()
    before = dict(
        (r["source_entity_id"], r["supplier_id"])
        for r in conn.execute("SELECT source_entity_id, supplier_id FROM core.source_entity")
    )
    # A new record arrives that sorts FIRST by name and would have shifted every serial ID before the fix.
    upsert_source_entity(
        conn, source="ofac_sdn", source_key="999001", entity_kind="sanctioned_party", name="AAA FIRST NEW ENTITY"
    )
    resolve_all(conn, settings)
    conn.commit()
    after = dict(
        (r["source_entity_id"], r["supplier_id"])
        for r in conn.execute("SELECT source_entity_id, supplier_id FROM core.source_entity")
    )
    assert all(after[k] == v for k, v in before.items())


# ---------------------------------------------------------------- E-19/E-20: expensive queries
def test_timeout_is_explained_in_plain_english_and_not_sent_for_repair(settings, db):
    with psycopg.connect(db["owner"]) as c:
        c.execute("INSERT INTO core.agency (toptier_code, name) VALUES ('001', 'Agency')")
    settings.nlsql_statement_timeout_ms = 300
    runaway = "WITH RECURSIVE r(n) AS (SELECT 1 FROM agencies UNION ALL SELECT n + 1 FROM r) SELECT count(*) FROM r"
    svc, llm = _svc(settings, db, json.dumps({"sql": runaway}))
    res = svc.ask("count forever")
    assert res.refused and res.refused_by == "database"
    assert "0.3-second limit" in res.refusal_reason and "narrower question" in res.refusal_reason
    assert len(llm.calls) == 1  # no pointless repair round-trip (it doubled the wait)


# ---------------------------------------------------------------- E-24: malformed SQL gets one repair
def test_unparseable_sql_gets_one_repair_attempt(settings, db):
    svc, llm = _svc(
        settings, db, ['{"sql": "SELEC name FROM suppliers WHERE"}', '{"sql": "SELECT count(*) FROM suppliers"}']
    )
    res = svc.ask("how many suppliers?")
    assert res.repaired and not res.refused and len(llm.calls) == 2
    assert "could not parse" in llm.calls[1][1]


def test_unparseable_sql_twice_is_refused_by_the_guard(settings, db):
    svc, llm = _svc(settings, db, '{"sql": "SELECT name FROM suppliers WHERE ("}')
    res = svc.ask("q")
    assert res.refused and res.refused_by == "guard" and len(llm.calls) == 2


# ---------------------------------------------------------------- E-21: LIMIT ALL
@pytest.mark.parametrize("limit", ["ALL", "NULL"])
def test_limit_all_is_clamped_not_refused(limit):
    g = check_sql(f"SELECT name FROM suppliers LIMIT {limit}", max_rows=10)
    assert g.ok and g.sql.endswith("LIMIT 11")


# ---------------------------------------------------------------- API-level scenarios
@pytest.fixture
def api_client(conn, settings, httpx_mock, no_sleep_client):
    from fastapi.testclient import TestClient
    from tokens import who

    from opsgraph import api
    from opsgraph.er.resolve import resolve_all

    _load_all(conn, settings, httpx_mock, no_sleep_client)
    resolve_all(conn, settings)
    conn.commit()
    api._service = None
    return TestClient(api.app, headers=who("admin"))


# E-01: onboarding a vendor whose name is written differently from the list
def test_screen_finds_a_listed_company_written_differently(api_client):
    r = api_client.post("/api/screen", json={"name": "Edina Security Consultants, Incorporated"}).json()
    assert r["verdict"] == "match"
    assert r["hits"][0]["listed_name"] == "EDINA SECURITY CONSULTANTS" and r["hits"][0]["active"]
    assert {f["source"] for f in r["lists_as_of"]} == {"sam_exclusions", "ofac_sdn"}
    # the plain supplier search misses the same input: that is why screening exists
    s = api_client.get("/api/suppliers", params={"search": "Edina Security Consultants, Incorporated"}).json()
    assert s["total"] == 0


# E-02: same name, different company (different UEI) is ruled out; same UEI is certain
def test_screen_uses_the_uei_both_ways(api_client):
    other = api_client.post("/api/screen", json={"name": "Edina Security Consultants", "uei": "ABCDEFGHJK12"}).json()
    assert all(h["listed_name"] != "EDINA SECURITY CONSULTANTS" for h in other["hits"])
    same = api_client.post("/api/screen", json={"name": "Totally Different Name", "uei": "VD84ABUQ71E8"}).json()
    assert same["verdict"] == "match" and "same UEI" in same["hits"][0]["reason"]


# E-04: a name made only of generic words gets a warning instead of false confidence
def test_screen_warns_on_generic_names(api_client):
    r = api_client.post("/api/screen", json={"name": "Global Services LLC"}).json()
    assert any("generic" in w for w in r["warnings"])
    assert api_client.post("/api/screen", json={"name": "x"}).status_code == 422


# E-28: an auditor asks "why is this supplier flagged?"
def test_every_flag_is_explained_with_its_evidence(api_client, conn):
    sid = conn.execute(
        """SELECT supplier_id FROM analytics.suppliers WHERE n_active_risk_signals > 0
           ORDER BY array_length(string_to_array(sources, ','), 1) DESC, supplier_id LIMIT 1"""
    ).fetchone()["supplier_id"]
    d = api_client.get(f"/api/suppliers/{sid}").json()
    assert d["signals"]
    for g in d["signals"]:
        assert g["source_key"] in g["why"]  # the exact list record, so it can be looked up at the source
        assert ("linked" in g["why"]) or ("itself" in g["why"]) or ("first record" in g["why"])
    assert d["freshness"] and all("last_success_at" in f for f in d["freshness"])


# E-26/E-27: stale or failed sources are shown next to every answer
def test_stale_and_failed_sources_are_flagged(api_client, conn):
    conn.execute("UPDATE ops.sync_state SET last_success_at = now() - interval '10 days' WHERE source = 'usaspending'")
    conn.execute("INSERT INTO ops.pipeline_run (source, status, finished_at) VALUES ('ofac_sdn', 'failed', now())")
    conn.commit()
    f = {x["source"]: x for x in api_client.get("/api/overview").json()["freshness"]}
    assert f["usaspending"]["stale"] and "10 days" in f["usaspending"]["stale_reason"]
    assert f["ofac_sdn"]["stale"] and "failed" in f["ofac_sdn"]["stale_reason"]
    assert not f["sam_exclusions"]["stale"]
    ask = api_client.post("/api/ask", json={"question": "Delete all suppliers"}).json()
    assert {x["source"] for x in ask["data_as_of"]} == set(f)


# E-09: a party newly added to a list since the last sync is marked as new
def test_newly_listed_party_is_marked_new(api_client, conn, settings, httpx_mock, no_sleep_client):
    first = api_client.get("/api/overview").json()
    assert not any(s.get("is_new") for f in first["flagged"] for s in (f["signals"] or []))  # first load is not news
    lines = fixture_text("sam_exclusions.csv").splitlines()
    edina = next(ln for ln in lines if "EDINA SECURITY CONSULTANTS" in ln)
    added = edina.replace("EDINA SECURITY CONSULTANTS", "NEWLY LISTED WIDGETS").replace("VD84ABUQ71E8", "NWL1STD2WDG3")
    added = added.replace(edina.split(",")[0], '"NK-newlylisted0001"')
    httpx_mock.add_response(url=INDEX_URL, json={"updated_at": "2099-01-01T00:00:00"})
    httpx_mock.add_response(url=CSV_URL, content=("\n".join([*lines, added]) + "\n").encode())
    s = run_source(conn, SamExclusions(), settings, no_sleep_client)
    assert s.status == "success" and s.inserted == 1
    from opsgraph.er.resolve import resolve_all

    resolve_all(conn, settings)
    conn.commit()
    new_id = conn.execute(
        "SELECT supplier_id FROM core.source_entity WHERE source_key = 'NK-newlylisted0001'"
    ).fetchone()["supplier_id"]
    sig = api_client.get(f"/api/suppliers/{new_id}").json()["signals"]
    assert sig and all(g["is_new"] for g in sig)
    old_id = conn.execute(
        "SELECT supplier_id FROM core.source_entity WHERE name = 'EDINA SECURITY CONSULTANTS'"
    ).fetchone()["supplier_id"]
    assert not any(g["is_new"] for g in api_client.get(f"/api/suppliers/{old_id}").json()["signals"])


# E-11: "not modified" is a successful check, so a quiet list is not shown as stale
def test_not_modified_check_counts_as_fresh(api_client, conn, settings, httpx_mock, no_sleep_client):
    from opsgraph.ingest.ofac import BASE as OFAC_BASE
    from opsgraph.ingest.ofac import OfacSdn

    conn.execute("UPDATE ops.sync_state SET last_success_at = now() - interval '10 days' WHERE source = 'ofac_sdn'")
    conn.commit()
    httpx_mock.add_response(url=OFAC_BASE + "sdn.csv", status_code=304)
    s = run_source(conn, OfacSdn(), settings, no_sleep_client)
    assert s.status == "skipped"
    f = {x["source"]: x for x in api_client.get("/api/overview").json()["freshness"]}
    assert not f["ofac_sdn"]["stale"] and f["ofac_sdn"]["age_days"] < 1


# E-10: "new this week" through plain English uses the same definition as the dashboard
def test_reader_can_ask_for_new_listings_through_the_view(settings, db):
    svc, _ = _svc(settings, db, '{"sql": "SELECT count(*) AS n FROM risk_signals WHERE is_new"}')
    res = svc.ask("which suppliers were newly listed this week?")
    assert not res.refused and res.rows == [[0]]  # the view reads ops/raw as its owner; the reader never does


# E-16: "our suppliers" means suppliers we pay, and ambiguous readings are stated
def test_prompt_defines_our_suppliers_and_new_listings():
    from opsgraph.nlsql.prompt import SYSTEM_PROMPT

    assert "'Our suppliers'" in SYSTEM_PROMPT and "n_awards > 0" in SYSTEM_PROMPT
    assert "is_new" in SYSTEM_PROMPT and "say which one in the explanation" in SYSTEM_PROMPT


# E-37: an award that started after the listing date is called out in the explanation
def test_explanation_calls_out_awards_after_the_listing_date():
    import datetime as dt

    from opsgraph.api import explain_signal

    g = {
        "source": "sam_exclusions", "listed_name": "VC Displays, Inc.", "source_key": "usgsa-x", "program": "Reciprocal",
        "signal_type": "exclusion", "listed_on": dt.date(2026, 9, 23), "is_active": True, "match_method": "uei",
        "listed_uei": "TJXMKJX9NLN5", "source_entity_id": 2,
    }  # fmt: skip
    awards = [
        {"start_date": dt.date(2026, 8, 19), "amount": 29422.5},
        {"start_date": dt.date(2026, 9, 24), "amount": 1426.8},
    ]
    why = explain_signal(g, {}, [{"source": "usaspending"}, {"source": "sam_exclusions"}], [], awards)
    assert "same UEI (TJXMKJX9NLN5)" in why and "1 award ($1,426.80) started on or after the listing date" in why
    assert "started on or after" not in explain_signal(g, {}, [{}, {}], [], awards[:1])
