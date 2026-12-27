"""Test fixtures.

Database: tests need a real Postgres (the guardrails depend on real roles and
read-only transactions; SQLite would test nothing). Two ways to get one:
  - OPSGRAPH_TEST_DATABASE_URL=postgresql://user:pw@host:port/db  (CI uses a service container)
  - otherwise a throwaway server is started with the `pgserver` wheel in a temp dir.
The test database is wiped and re-created at session start. Network is never used:
HTTP is mocked with pytest-httpx and fixtures recorded from the real sources.
Sign-in: access tokens are signed with a throwaway key (tests/tokens.py), so the real
token checks run with no identity provider.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import psycopg
import pytest

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
sys.path.insert(0, str(Path(__file__).parent))  # tests/tokens.py


@pytest.fixture(autouse=True, scope="session")
def _sign_in_with_test_keys():
    """The API verifies tokens against the identity provider's keys; in tests, the test key."""
    from tokens import key_for

    from opsgraph.api import app

    app.state.key_for = key_for
    yield


def _start_pgserver() -> str:
    import pgserver

    tmp = tempfile.mkdtemp(prefix="opsgraph-test-pg-")
    srv = pgserver.get_server(tmp, cleanup_mode="stop")
    _start_pgserver.srv, _start_pgserver.tmp = srv, tmp  # type: ignore[attr-defined]
    return srv.get_uri()


@pytest.fixture(scope="session")
def db_urls():
    admin = os.environ.get("OPSGRAPH_TEST_DATABASE_URL") or _start_pgserver()
    u = urlparse(admin)
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS opsgraph_test WITH (FORCE)")
        c.execute("CREATE DATABASE opsgraph_test")
    owner = urlunparse(u._replace(path="/opsgraph_test"))
    netloc = f"opsgraph_reader:opsgraph_reader@{u.hostname}:{u.port}"
    reader = urlunparse(u._replace(netloc=netloc, path="/opsgraph_test"))
    os.environ["DATABASE_URL"] = owner
    os.environ["READER_DATABASE_URL"] = reader
    os.environ["LLM_PROVIDER"] = "fake"
    os.environ.pop("ANTHROPIC_API_KEY", None)
    from opsgraph.config import get_settings

    get_settings.cache_clear()
    from opsgraph.db import init_db

    init_db(owner)
    yield {"owner": owner, "reader": reader}
    get_settings.cache_clear()
    srv = getattr(_start_pgserver, "srv", None)
    if srv is not None:
        srv.cleanup()
        shutil.rmtree(_start_pgserver.tmp, ignore_errors=True)  # type: ignore[attr-defined]


@pytest.fixture
def db(db_urls):
    """A clean database for each test that writes data."""
    from opsgraph.db import reset_db

    reset_db(db_urls["owner"])
    return db_urls


@pytest.fixture
def conn(db):
    with psycopg.connect(db["owner"], row_factory=psycopg.rows.dict_row) as c:
        yield c
        c.commit()


@pytest.fixture
def settings(db):
    from opsgraph.config import Settings

    return Settings(database_url=db["owner"], reader_database_url=db["reader"], llm_provider="fake")


def fixture_text(name: str, encoding: str = "utf-8") -> str:
    return (FIXTURES / name).read_text(encoding=encoding)


def fixture_json(name: str) -> dict:
    return json.loads(fixture_text(name))


@pytest.fixture
def no_sleep_client():
    from opsgraph.http import RetryingClient

    sleeps: list[float] = []
    c = RetryingClient(max_retries=3, sleep=sleeps.append)
    c.sleeps = sleeps  # type: ignore[attr-defined]
    yield c
    c.close()
