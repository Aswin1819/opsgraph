"""Regression tests for the items deferred in the real-world pass (docs/edge-cases.md E-38 to E-49):
sign-in on the API, supplier IDs that survive merges and splits, and narrowing a screen."""

from __future__ import annotations

import json
import time

import httpx
import jwt
import pytest
from tokens import OTHER_KEY, bearer, token, who

from opsgraph.config import Settings
from opsgraph.ingest.base import replace_risk_signals, upsert_source_entity


@pytest.fixture
def client(db):
    from fastapi.testclient import TestClient

    from opsgraph import api

    api._service = None
    return TestClient(api.app)


# ---------------------------------------------------------------- sign-in (E-38 to E-43)
BROWSE = ["/api/overview", "/api/suppliers", "/api/pipelines", "/api/er", "/api/ask/examples", "/api/me"]


# E-38: nothing but the health check answers without a token
def test_every_endpoint_but_health_needs_a_token(client):
    assert client.get("/api/health").status_code == 200
    for path in BROWSE:
        r = client.get(path)
        assert r.status_code == 401 and "sign in" in r.json()["detail"], path
    assert client.get("/api/suppliers/1").status_code == 401
    assert client.post("/api/ask", json={"question": "x"}).status_code == 401
    assert client.post("/api/screen", json={"name": "Acme"}).status_code == 401
    assert client.post("/api/pipelines/run", json={}).status_code == 401


# E-39: roles decide the actions; any role can browse
def test_roles_decide_who_can_ask_screen_and_run(client, monkeypatch):
    from opsgraph import api

    monkeypatch.setattr(api, "_run_job", lambda req: api._job.update(running=False))
    analyst, engineer, admin = who("analyst"), who("data_engineer"), who("admin")
    for h in (analyst, engineer, admin):
        assert all(client.get(p, headers=h).status_code == 200 for p in BROWSE)
    q = {"question": "Delete all suppliers"}
    assert client.post("/api/ask", json=q, headers=analyst).status_code == 200
    assert client.post("/api/screen", json={"name": "Acme Widgets"}, headers=analyst).status_code == 200
    r = client.post("/api/pipelines/run", json={}, headers=analyst)
    assert r.status_code == 403 and "data_engineer" in r.json()["detail"]
    assert client.post("/api/ask", json=q, headers=engineer).status_code == 403
    assert client.post("/api/screen", json={"name": "Acme Widgets"}, headers=engineer).status_code == 403
    assert client.post("/api/pipelines/run", json={}, headers=engineer).status_code == 200
    assert client.post("/api/ask", json=q, headers=admin).status_code == 200
    me = client.get("/api/me", headers=who("analyst", "data_engineer", name="sam")).json()
    assert me["id"] == "sam" and set(me["permissions"]) == {"browse", "ask", "screen", "run_pipelines"}


# E-40: forged, expired, or meant for another app: all refused
@pytest.mark.parametrize(
    "make",
    [
        lambda: token("eve", ["admin"], key=OTHER_KEY),  # signed by someone else
        lambda: token("eve", ["admin"], aud="another-api"),
        lambda: token("eve", ["admin"], iss="http://evil.test/realms/opsgraph"),
        lambda: token("eve", ["admin"], exp=int(time.time()) - 120),
        lambda: jwt.encode({"preferred_username": "eve", "realm_access": {"roles": ["admin"]}}, None, "none"),
        lambda: jwt.encode(
            {"sub": "eve", "realm_access": {"roles": ["admin"]}}, "a-shared-secret-that-anyone-could-guess", "HS256"
        ),
        lambda: "not-a-token",
    ],
)
def test_bad_tokens_are_refused(client, make):
    r = client.get("/api/me", headers=bearer(make()))
    assert r.status_code == 401


def test_expired_token_says_sign_in_again(client):
    r = client.get("/api/me", headers=bearer(token("ana", ["analyst"], exp=int(time.time()) - 120)))
    assert r.status_code == 401 and "expired" in r.json()["detail"]


# E-41: a valid token without an OpsGraph role gets a clear 403, not data
def test_account_without_an_opsgraph_role_is_refused(client):
    r = client.get("/api/overview", headers=who())
    assert r.status_code == 403 and "no OpsGraph role" in r.json()["detail"]


# E-42: the user comes from the token only; the audit log records them
def test_identity_comes_from_the_token_and_is_audited(client, conn):
    h = {**who("analyst", name="ana"), "X-User": "admin", "X-Roles": "admin"}
    assert client.post("/api/pipelines/run", json={}, headers=h).status_code == 403
    assert client.post("/api/screen", json={"name": "Acme Widgets"}, headers=h).status_code == 200
    assert client.post("/api/ask", json={"question": "Delete all suppliers"}, headers=h).status_code == 200
    rows = conn.execute("SELECT actor, roles, action, detail FROM ops.audit_event ORDER BY event_id").fetchall()
    assert [(r["actor"], r["roles"], r["action"]) for r in rows] == [
        ("ana", ["analyst"], "screen"),
        ("ana", ["analyst"], "ask"),
    ]
    assert rows[1]["detail"]["refused"] is True


# E-43: the NL reader role cannot read the audit log
def test_reader_role_cannot_read_the_audit_log(db):
    import psycopg

    with psycopg.connect(db["reader"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM ops.audit_event")


# ---------------------------------------------------------------- supplier IDs (E-36, E-44 to E-46)
def test_assign_ids_first_run_uses_the_oldest_record():
    from opsgraph.er.resolve import assign_ids

    plan = assign_ids({5: [5, 9], 7: [7]}, {}, set())
    assert plan.ids == {5: 5, 7: 7} and not plan.events


def test_assign_ids_split_keeps_the_id_with_the_bigger_part():
    from opsgraph.er.resolve import assign_ids

    # supplier 1 held records 1, 2, 3; record 1 (the oldest) is now split out on its own
    plan = assign_ids({1: [1], 2: [2, 3]}, {1: 1, 2: 1, 3: 1}, {1})
    assert plan.ids[2] == 1  # the part with most records keeps the saved link
    assert plan.ids[1] not in (1, 2, 3)  # a new, never-used number: 1 is taken, 2 and 3 are record IDs
    assert ("split_from", plan.ids[1], 1, 1) in plan.events


def test_assign_ids_merge_retires_one_id_and_never_reuses_it():
    from opsgraph.er.resolve import assign_ids

    plan = assign_ids({1: [1, 2, 4]}, {1: 1, 2: 1, 4: 4}, {1, 4})
    assert plan.ids == {1: 1} and plan.retired == {4: ("merged", 1)}
    assert ("merged_into", 4, 1, 1) in plan.events
    # the record splits out again later: it gets a fresh ID, because 4 is retired and never reused
    again = assign_ids({1: [1, 2], 4: [4]}, {1: 1, 2: 1, 4: 1}, {1, 4})
    assert again.ids[1] == 1 and again.ids[4] not in {1, 4}


def test_assign_ids_records_gone_retire_the_id():
    from opsgraph.er.resolve import assign_ids

    plan = assign_ids({1: [1]}, {1: 1, 8: 8}, {1, 8})
    assert plan.retired == {8: ("retired", None)}


def _entity(conn, source, key, name, uei=None, country="US", active=True):
    eid = upsert_source_entity(
        conn, source=source, source_key=key, entity_kind="recipient", name=name, uei=uei, country=country
    )
    if source != "usaspending":
        sig = {"signal_type": "exclusion", "source": source, "severity": "high", "is_active": active,
               "program": "Reciprocal", "listed_on": "2026-09-23", "detail": "SAM exclusion (Reciprocal, Active)"}  # fmt: skip
        replace_risk_signals(conn, eid, [sig])
    return eid


# E-36 / E-44: a saved link survives the oldest record being split out, and tells the user what moved
def test_saved_link_survives_a_split_and_a_merge(client, conn, settings):
    from opsgraph.er.resolve import resolve_all

    a = _entity(conn, "usaspending", "r-a", "Northwind Widgets Inc", uei="NWWIDGETS001")
    b = _entity(conn, "sam_exclusions", "x-b", "Northwind Widgets, Inc.", uei="NWWIDGETS001")
    c = _entity(conn, "ofac_sdn", "o-c", "Northwind Widgets Incorporated")
    resolve_all(conn, settings)
    conn.commit()
    sid = conn.execute("SELECT supplier_id FROM core.source_entity WHERE source_entity_id=%s", (a,)).fetchone()
    sid = sid["supplier_id"]
    assert sid == a  # first run: the oldest record's ID

    # The award record's UEI is corrected: it is a different company and leaves the cluster.
    conn.execute("UPDATE core.source_entity SET uei = 'NWOTHERCO002' WHERE source_entity_id = %s", (a,))
    stats = resolve_all(conn, settings)
    conn.commit()
    assert stats["supplier_ids_split"] == 0  # the ID stays with the bigger part, so nothing to redirect
    h = who("analyst")
    kept = client.get(f"/api/suppliers/{sid}", headers=h).json()
    assert {r["source_entity_id"] for r in kept["records"]} == {b, c}  # same company as the saved link
    new_id = conn.execute("SELECT supplier_id FROM core.source_entity WHERE source_entity_id=%s", (a,)).fetchone()
    new_id = new_id["supplier_id"]
    assert new_id not in (sid, b, c)
    assert any(f"moved from this supplier to #{new_id}" in e["text"] for e in kept["history"])

    # Corrected back: the two suppliers merge; the newer ID is retired and redirects.
    conn.execute("UPDATE core.source_entity SET uei = 'NWWIDGETS001' WHERE source_entity_id = %s", (a,))
    stats = resolve_all(conn, settings)
    conn.commit()
    assert stats["supplier_ids_merged"] == 1
    moved = client.get(f"/api/suppliers/{new_id}", headers=h).json()["moved"]
    assert moved["to"] == sid and moved["status"] == "merged"
    hist = client.get(f"/api/suppliers/{sid}", headers=h).json()["history"]
    assert any(f"#{new_id}" in e["text"] and "merged into this one" in e["text"] for e in hist)
    assert client.get("/api/suppliers/999999", headers=h).status_code == 404


# E-45: merges chain (A -> B -> C); an old link still lands on the current supplier
def test_redirects_follow_a_chain_and_stop_on_a_loop(client, conn):
    conn.execute("""INSERT INTO core.supplier (supplier_id, canonical_name, sources, n_source_records)
                    VALUES (30, 'Gamma Co', '{usaspending}', 1)""")
    conn.execute("""INSERT INTO core.supplier_registry (supplier_id, status, redirect_to, canonical_name) VALUES
                    (10, 'merged', 20, 'Alpha Co'), (20, 'merged', 30, 'Beta Co'), (30, 'active', NULL, 'Gamma Co'),
                    (40, 'merged', 41, 'Loop A'), (41, 'merged', 40, 'Loop B')""")
    conn.commit()
    h = who("analyst")
    assert client.get("/api/suppliers/10", headers=h).json()["moved"]["to"] == 30
    loop = client.get("/api/suppliers/40", headers=h).json()["moved"]
    assert loop["to"] is None and loop["status"] == "merged"


# ---------------------------------------------------------------- screen narrowing (E-47 to E-49)
def _listed(conn, key, name, country, identifiers=""):
    conn.execute(
        "INSERT INTO raw.record (source, source_key, payload, content_hash) VALUES ('sam_exclusions', %s, %s, 'h')",
        (key, json.dumps({"id": key, "name": name, "identifiers": identifiers})),
    )
    return _entity(conn, "sam_exclusions", key, name, country=country)


# E-47: a generic name that hits the cap says "incomplete", never "clear", and says how to narrow
def test_generic_name_over_the_cap_is_incomplete_and_country_narrows_it(client, conn, monkeypatch):
    from opsgraph import screen

    for i, cc in enumerate(["FR", "FR", "DE", "DE", "IR"]):
        _listed(conn, f"g{i}", f"Atlas Copco Mining Equipment Group {i}", cc)
    conn.commit()
    monkeypatch.setattr(screen, "MAX_CANDIDATES", 3)
    h = who("analyst")
    r = client.post("/api/screen", json={"name": "Atlas Trading"}, headers=h).json()
    assert r["verdict"] == "incomplete" and not r["complete"] and r["records_compared"] == 3
    assert any("Add the country or a UEI or a CAGE code" in w for w in r["warnings"])
    r = client.post("/api/screen", json={"name": "Atlas Trading", "country": "Iran"}, headers=h).json()
    assert r["complete"] and r["records_compared"] == 1 and r["query"]["country"] == "IR"


# E-48: a CAGE code is an exact identifier match on the list record
def test_cage_code_finds_the_listed_record_even_under_another_name(client, conn):
    eid = _listed(conn, "c1", "Blue Harbor Logistics LLC", "US", identifiers="BHLUEI000001;7JGS9")
    _listed(conn, "c2", "Harbor Freight Partners", "US", identifiers="4QU74")
    conn.commit()
    h = who("analyst")
    r = client.post("/api/screen", json={"name": "BH Logistics Group", "cage": "7jgs9"}, headers=h).json()
    assert r["verdict"] == "match" and r["hits"][0]["source_entity_id"] == eid
    assert r["hits"][0]["reason"] == "same CAGE code" and r["query"]["cage"] == "7JGS9"
    bad = client.post("/api/screen", json={"name": "BH Logistics Group", "cage": "12"}, headers=h).json()
    assert any("does not look like a CAGE code" in w for w in bad["warnings"])


# E-49: SAM registration status needs the user's own key; without it screening still works
def test_registration_status_is_not_checked_without_a_key(client):
    r = client.post("/api/screen", json={"name": "Acme Widgets", "uei": "TJXMKJX9NLN5"}, headers=who("analyst"))
    assert r.status_code == 200
    assert r.json()["registration"] == {
        "checked": False,
        "message": "Registration status not checked: no SAM_API_KEY is set.",
    }


def test_registration_status_with_a_key(httpx_mock):
    from opsgraph.screen import SAM_ENTITY_URL, registration_status

    s = Settings(sam_api_key="test-key-not-real")
    assert registration_status(s, None)["checked"] is False
    reg = {"entityRegistration": {"registrationStatus": "Active", "registrationExpirationDate": "2027-05-01",
                                  "legalBusinessName": "VC DISPLAYS, INC.", "cageCode": "1ABC2"}}  # fmt: skip
    httpx_mock.add_response(url=httpx.URL(SAM_ENTITY_URL, params={"ueiSAM": "TJXMKJX9NLN5", "api_key": "test-key-not-real"}),
                            json={"entityData": [reg]})  # fmt: skip
    with httpx.Client() as c:
        ok = registration_status(s, "TJXMKJX9NLN5", c)
        assert ok["checked"] and ok["status"] == "Active" and "expires 2027-05-01" in ok["message"]
    httpx_mock.add_response(status_code=503)
    with httpx.Client() as c:
        down = registration_status(s, "TJXMKJX9NLN5", c)
        assert down == {"checked": False, "message": "Registration status not checked: SAM.gov answered 503."}
