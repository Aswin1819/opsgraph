"""Pure-function tests: no database, no network."""

from __future__ import annotations

import httpx
import pytest

from opsgraph.dq import check_duplicates, check_nulls, check_schema_drift, check_volume
from opsgraph.er.blocking import Rec, candidate_pairs
from opsgraph.er.match import decide, name_similarity, score_pair
from opsgraph.er.normalize import country_to_iso2, looks_like_uei, normalize_name
from opsgraph.er.resolve import UnionFind
from opsgraph.http import RetryingClient, SourceUnavailable
from opsgraph.ingest.keyed import flatten_sam_entity, sam_registration_signals
from opsgraph.ingest.ofac import build_records
from opsgraph.ingest.sam_exclusions import parse_record

from .conftest import fixture_json, fixture_text


# ---------------------------------------------------------------- normalisation
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("ACME, Inc.", "acme"),
        ("Acme Incorporated", "acme"),
        ("THE ACME CORP.", "acme"),
        ("Acme Rocket L.L.C.", "acme rocket"),
        ("Smith & Sons Mfg Co", "smith and sons manufacturing"),
        ("Société Générale S.A.", "societe generale"),
        ("BIG LLC d/b/a Tiny Shop", "big"),
        ("LLC", "llc"),  # never normalise to empty
    ],
)
def test_normalize_name(raw, expected):
    assert normalize_name(raw) == expected


def test_country_codes():
    assert country_to_iso2("USA") == "US"
    assert country_to_iso2("us") == "US"
    assert country_to_iso2("United Kingdom") == "GB"
    assert country_to_iso2("Iran") == "IR"
    assert country_to_iso2("-0-") is None


def test_uei_shape():
    assert looks_like_uei("GQBPAV1TFF41")
    assert not looks_like_uei("123456789012")  # all digits: an NPI-like number, not a UEI
    assert not looks_like_uei("GQBPAV1TFF4")  # 11 chars
    assert not looks_like_uei("OQBPAV1TFF41")  # UEIs never contain O or I


# ---------------------------------------------------------------- matching
def R(i, src, name, **kw):
    return Rec(i, src, name, **kw)


def test_identical_names_match():
    assert score_pair(R(1, "a", "ACME ROCKET LLC"), R(2, "b", "Acme Rocket, Inc.")).score >= 95


def test_generic_words_do_not_carry_a_match():
    # The v1 bug: 'titan industries' ~ 'triman industries' scored 91.
    s = score_pair(
        R(1, "sam_exclusions", "Titan Industries, Inc.", country="US"),
        R(2, "usaspending", "TRIMAN INDUSTRIES INC", country="US", state="NJ"),
    )
    assert s.score < 90
    assert name_similarity("healthcare services", "amg healthcare services") < 70


def test_different_ueis_never_match():
    s = score_pair(R(1, "a", "ACME", uei="AAAAAAAAAAA1"), R(2, "b", "ACME", uei="AAAAAAAAAAA2"))
    assert s.hard_no and decide(s, 90, 80) == "no_match"


def test_same_uei_is_a_match_whatever_the_name():
    s = score_pair(R(1, "a", "ACME", uei="AAAAAAAAAAA1"), R(2, "b", "Totally Different", uei="AAAAAAAAAAA1"))
    assert decide(s, 90, 80) == "match"


def test_usaspending_country_mismatch_is_strong_evidence():
    s = score_pair(
        R(1, "ofac_sdn", "INTELLEKT LLC", country="RU"),
        R(2, "usaspending", "THE INTELLEKT GROUP, LLC", country="US", state="TX"),
    )
    assert decide(s, 90, 80) != "match"


def test_aliases_are_compared():
    a = R(1, "ofac_sdn", "BANCO NACIONAL DE CUBA", aliases=["BNC"])
    b = R(2, "sam_exclusions", "Banco Nacional de Cuba")
    assert score_pair(a, b).score >= 95


def test_blocking_only_pairs_across_sources():
    recs = [R(1, "a", "ACME ROCKET"), R(2, "a", "ACME ROCKET CO"), R(3, "b", "ACME ROCKETS")]
    pairs, stats = candidate_pairs(recs)
    assert (1, 2) not in pairs and (1, 3) in pairs and (2, 3) in pairs
    assert stats["candidate_pairs"] < stats["all_pairs"]


def test_union_find_refuses_to_join_two_ueis():
    uf = UnionFind({1: "X" * 12, 2: None, 3: "Y" * 12})
    assert uf.union(1, 2)
    assert not uf.union(2, 3)  # would put X and Y in one cluster
    assert uf.find(3) != uf.find(1)


# ---------------------------------------------------------------- data quality
def test_dq_checks():
    recs = [{"id": "1", "name": "a"}, {"id": "1", "name": None}, {"id": "2", "name": "b", "surprise": 1}]
    nulls = {r.check_name: r for r in check_nulls(recs, ["name"])}
    assert nulls["null_rate:name"].status == "fail"  # 1/3 missing > 20%
    assert check_duplicates(recs, key=lambda r: r["id"]).status == "warn"
    drift = check_schema_drift(recs, expected={"id", "name"}, required=["id", "name"])
    assert drift.status == "warn" and drift.details["new_fields"] == ["surprise"]
    gone = check_schema_drift([{"id": "1"}], expected={"id", "name"}, required=["id", "name"])
    assert gone.status == "fail" and gone.blocking
    assert check_volume(70, 100).status == "warn" and check_volume(90, 100).status == "pass"
    big_drop = check_volume(40, 100)  # truncated download: blocks the load
    assert big_drop.status == "fail" and big_drop.blocking
    assert check_volume(0, None).blocking  # an empty snapshot never loads


# ---------------------------------------------------------------- parsers (real recorded fixtures)
def test_sam_exclusion_parser_on_real_rows():
    import csv
    import io

    rows = list(csv.DictReader(io.StringIO(fixture_text("sam_exclusions.csv"))))
    parsed = [parse_record(r) for r in rows if r["schema"] != "Person"]
    assert all(p["signals"] for p in parsed)
    us = [p for p in parsed if p["entity"]["country"] == "US" and p["entity"]["state"]]
    assert us, "US addresses should yield a state"
    assert any(p["entity"]["uei"] for p in parsed)


def test_sam_sanction_formats():
    r = parse_record(
        {
            "id": "x",
            "name": "N",
            "countries": "us",
            "identifiers": "",
            "addresses": "1 MAIN ST, BLOOMER, WI 54724",
            "sanctions": "Reciprocal - Active - 2013-09-19 - 2034-03-18;NonProcurement - Inactive",
        }
    )
    assert r["entity"]["state"] == "WI" and r["entity"]["postal"] == "54724"
    assert [(s["program"], s["is_active"], s["severity"]) for s in r["signals"]] == [
        ("Reciprocal", True, "high"),
        ("NonProcurement", False, "low"),
    ]


def test_ofac_join_keeps_entities_only():
    recs = build_records(
        fixture_text("ofac_sdn.csv", "latin-1"),
        fixture_text("ofac_add.csv", "latin-1"),
        fixture_text("ofac_alt.csv", "latin-1"),
    )
    assert recs and all(r["sdn_type"] == "entity" for r in recs)
    assert any(r["aliases"] for r in recs) and any(r["countries"] for r in recs)


def test_sam_entity_flatten_and_signals():
    data = fixture_json("sam_entity.json")
    flat = [flatten_sam_entity(e) for e in data["entityData"]]
    from datetime import date

    assert sam_registration_signals(flat[0], today=date(2026, 12, 1)) == []
    sig = sam_registration_signals(flat[1], today=date(2026, 12, 1))
    assert sig and sig[0]["signal_type"] == "registration_inactive"


# ---------------------------------------------------------------- HTTP retries
def test_retry_after_is_honoured(httpx_mock, no_sleep_client):
    httpx_mock.add_response(url="https://x.test/a", status_code=429, headers={"Retry-After": "7"})
    httpx_mock.add_response(url="https://x.test/a", status_code=200, json={"ok": True})
    r = no_sleep_client.get("https://x.test/a")
    assert r.json() == {"ok": True}
    assert no_sleep_client.sleeps == [7.0] and no_sleep_client.retries_used == 1


def test_backoff_on_5xx_then_success(httpx_mock, no_sleep_client):
    for _ in range(2):
        httpx_mock.add_response(url="https://x.test/b", status_code=503)
    httpx_mock.add_response(url="https://x.test/b", status_code=200)
    assert no_sleep_client.get("https://x.test/b").status_code == 200
    assert len(no_sleep_client.sleeps) == 2


def test_gives_up_after_budget(httpx_mock, no_sleep_client):
    for _ in range(4):
        httpx_mock.add_response(url="https://x.test/c", status_code=502)
    with pytest.raises(SourceUnavailable):
        no_sleep_client.get("https://x.test/c")


def test_transport_errors_are_retried(httpx_mock, no_sleep_client):
    httpx_mock.add_exception(httpx.ConnectTimeout("slow"), url="https://x.test/d")
    httpx_mock.add_response(url="https://x.test/d", status_code=200)
    assert no_sleep_client.get("https://x.test/d").status_code == 200


def test_4xx_is_not_retried(httpx_mock, no_sleep_client):
    httpx_mock.add_response(url="https://x.test/e", status_code=404)
    assert no_sleep_client.get("https://x.test/e").status_code == 404
    assert no_sleep_client.retries_used == 0


def test_backoff_grows_and_is_capped():
    c = RetryingClient(base_delay=1, max_delay=10)
    assert all(0 <= c.backoff(a, None) <= min(10, 2**a) for a in range(8))


# ---------------------------------------------------------------- SQL guard (no database needed)
@pytest.mark.parametrize(
    "sql",
    [
        # functions that run SQL given as a string, or read any table by name
        "SELECT ts_stat('SELECT to_tsvector(rolname) FROM pg_roles') FROM suppliers",
        "SELECT ts_rewrite(to_tsquery('a'), 'SELECT 1') FROM suppliers",
        "SELECT table_to_xml('pg_settings', true, false, '') FROM suppliers",
        "SELECT schema_to_xml('pg_catalog', true, false, '') FROM suppliers",
        "SELECT query_to_xml('SELECT 1', true, false, '') FROM suppliers",
        # catalog access around the table allowlist
        "SELECT * FROM suppliers, LATERAL pg_stat_activity",
        "SELECT * FROM suppliers, LATERAL (SELECT * FROM pg_roles) r",
        "WITH x AS (SELECT 1) SELECT version(), current_database() FROM x",
        "SELECT user FROM suppliers",
        "SELECT current_user FROM suppliers",
        # resource exhaustion
        "SELECT repeat('x', 500000000) FROM suppliers",
        "SELECT lpad('x', 500000000) FROM suppliers",
        "SELECT * FROM suppliers, generate_series(1, 1000000000)",
        # settings and side effects
        "SELECT set_config('statement_timeout', '0', false) FROM suppliers",
        "SELECT nextval('s') FROM suppliers",
        "SELECT loread(0, 1) FROM suppliers",
        # tokenizer errors are refusals, not crashes
        "SELECT 'abc FROM suppliers",
    ],
)
def test_guard_blocks_bypass_attempts(sql):
    from opsgraph.nlsql.guard import check_sql

    assert not check_sql(sql).ok


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT state_code, count(*) FROM suppliers GROUP BY state_code ORDER BY 2 DESC",
        "SELECT date_trunc('month', start_date) AS m, round(sum(amount), 2) FROM awards GROUP BY 1",
        "SELECT name, rank() OVER (ORDER BY total_awarded DESC) FROM suppliers",
        "SELECT s.name FROM suppliers s, LATERAL (SELECT count(*) FROM awards a WHERE a.supplier_id = s.supplier_id) x",
        "SELECT coalesce(nullif(state_code, ''), '?'), lower(name) FROM suppliers WHERE name ILIKE '%acme%'",
    ],
)
def test_guard_allows_normal_analytics_sql(sql):
    from opsgraph.nlsql.guard import check_sql

    res = check_sql(sql)
    assert res.ok, res.reason
