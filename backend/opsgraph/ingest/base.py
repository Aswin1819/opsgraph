"""The pipeline runner shared by every source.

    fetch (adapter) -> DQ checks -> upsert raw.record (hash diff) -> map to core (adapter)
                    -> advance watermark

An adapter only knows how to talk to its source and how to map one payload into
the unified model. Watermarks, run logging, DQ and change detection live here.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import psycopg

from ..config import Settings
from ..dq import DQResult, run_checks
from ..er.normalize import normalize_name
from ..http import RetryingClient, redact

log = logging.getLogger("opsgraph.ingest")


@dataclass
class FetchResult:
    records: list[dict]
    new_watermark: str | None
    not_modified: bool = False  # source said nothing changed (HTTP 304 / same version)
    full_snapshot: bool = False  # True when records are the source's complete current set
    note: str = ""


class Source(Protocol):
    name: str
    required_fields: list[str]
    expected_fields: set[str]

    def available(self, settings: Settings) -> tuple[bool, str]: ...
    def key(self, record: dict) -> str: ...
    def fetch(self, client: RetryingClient, watermark: str | None, settings: Settings) -> FetchResult: ...
    def to_core(self, conn: psycopg.Connection, records: list[dict]) -> None: ...


@dataclass
class RunSummary:
    source: str
    status: str
    run_id: int | None = None
    fetched: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    dq: list[DQResult] = field(default_factory=list)
    message: str = ""


def content_hash(payload: dict, ignore: frozenset[str] = frozenset()) -> str:
    """Hash of the payload, minus fields that change on every export without the record changing."""
    kept = {k: v for k, v in payload.items() if k not in ignore}
    return hashlib.sha256(json.dumps(kept, sort_keys=True, default=str).encode()).hexdigest()


def run_source(
    conn: psycopg.Connection, source: Source, settings: Settings, client: RetryingClient | None = None
) -> RunSummary:
    ok, reason = source.available(settings)
    if not ok:
        return RunSummary(source.name, "unavailable", message=reason)

    own_client = client is None
    client = client or RetryingClient(max_retries=settings.http_max_retries)
    try:
        return _run(conn, source, settings, client)
    finally:
        if own_client:
            client.close()


def _run(conn: psycopg.Connection, source: Source, settings: Settings, client: RetryingClient) -> RunSummary:
    # A process killed mid-run leaves a 'running' row behind forever; close those out.
    conn.execute(
        """UPDATE ops.pipeline_run SET status = 'failed', finished_at = now(),
                        message = 'abandoned: process stopped before finishing'
                    WHERE source = %s AND status = 'running' AND started_at < now() - interval '2 hours'""",
        (source.name,),
    )
    state = conn.execute("SELECT watermark FROM ops.sync_state WHERE source = %s", (source.name,)).fetchone()
    watermark = state["watermark"] if state else None
    run_id = conn.execute(
        "INSERT INTO ops.pipeline_run (source, watermark_before) VALUES (%s, %s) RETURNING run_id",
        (source.name, watermark),
    ).fetchone()["run_id"]
    conn.commit()  # make the 'running' row visible to the dashboard immediately
    summary = RunSummary(source.name, "running", run_id)
    retries_before = client.retries_used

    try:
        result = source.fetch(client, watermark, settings)
        summary.fetched = len(result.records)

        if result.not_modified:
            summary.status, summary.message = "skipped", result.note or "source not modified since last sync"
            # "Not modified" is a successful check: our copy is confirmed current as of now. Without this, a
            # list that publishes nothing for a week (OFAC often doesn't) would be shown as stale.
            conn.execute(
                "UPDATE ops.sync_state SET last_success_at = now(), last_run_id = %s WHERE source = %s",
                (run_id, source.name),
            )
            _finish(conn, summary, watermark, client.retries_used - retries_before)
            return summary

        prev = conn.execute(
            """SELECT rows_fetched FROM ops.pipeline_run
               WHERE source = %s AND status = 'success' AND rows_fetched > 0
               ORDER BY run_id DESC LIMIT 1""",
            (source.name,),
        ).fetchone()
        summary.dq = run_checks(
            result.records,
            required=source.required_fields,
            expected=source.expected_fields,
            key=source.key,
            prev_count=prev["rows_fetched"] if prev else None,
            volume_check=result.full_snapshot,
        )
        for r in summary.dq:
            conn.execute(
                """INSERT INTO ops.dq_result (run_id, source, check_name, status, metric, threshold, details)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (run_id, source.name, r.check_name, r.status, r.metric, r.threshold, json.dumps(r.details)),
            )

        blocking = [r for r in summary.dq if r.status == "fail" and r.blocking]
        if blocking:
            summary.status = "failed"
            summary.message = "load blocked by DQ: " + ", ".join(r.check_name for r in blocking)
            _finish(conn, summary, watermark, client.retries_used - retries_before)
            return summary

        changed = _upsert_raw(conn, source, result.records, run_id, summary)
        source.to_core(conn, changed)
        if result.full_snapshot:
            removed = _mark_removed(conn, source, result.records)
            if removed:
                result.note = (result.note + f" {removed} records no longer listed (signals deactivated).").strip()
        new_wm = result.new_watermark or watermark
        conn.execute(
            """INSERT INTO ops.sync_state (source, watermark, last_success_at, last_run_id)
               VALUES (%s, %s, now(), %s)
               ON CONFLICT (source) DO UPDATE SET watermark = EXCLUDED.watermark,
                   last_success_at = now(), last_run_id = EXCLUDED.last_run_id""",
            (source.name, new_wm, run_id),
        )
        summary.status = "success"
        summary.message = result.note
        _finish(conn, summary, new_wm, client.retries_used - retries_before)
        return summary
    except Exception as exc:
        conn.rollback()
        message = redact(f"{type(exc).__name__}: {exc}")[:2000]  # error text can carry API keys in URLs
        log.error("source %s failed: %s", source.name, message)
        summary.status, summary.message = "failed", message
        _finish(conn, summary, watermark, client.retries_used - retries_before)
        return summary


def _upsert_raw(
    conn: psycopg.Connection, source: Source, records: list[dict], run_id: int, summary: RunSummary
) -> list[dict]:
    """Insert new records, update changed ones, skip identical ones. Returns new+changed payloads."""
    # A row that was marked deleted counts as changed when it re-appears, even with an identical payload:
    # it must go back through to_core so its risk signals are re-activated.
    existing = {
        row["source_key"]: (None if row["deleted_at"] else row["content_hash"])
        for row in conn.execute(
            "SELECT source_key, content_hash, deleted_at FROM raw.record WHERE source = %s", (source.name,)
        )
    }
    known = set(existing)
    volatile = getattr(source, "volatile_fields", frozenset())
    changed: list[dict] = []
    seen: set[str] = set()
    with conn.cursor() as cur:
        for rec in records:
            key = source.key(rec)
            if key in seen:  # in-batch duplicate (already reported by DQ): keep the first
                continue
            seen.add(key)
            h = content_hash(rec, volatile)
            old = existing.get(key)
            if old == h:
                summary.unchanged += 1
                continue
            cur.execute(
                """INSERT INTO raw.record (source, source_key, payload, content_hash, first_run_id, last_run_id)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (source, source_key) DO UPDATE SET payload = EXCLUDED.payload,
                       content_hash = EXCLUDED.content_hash, last_run_id = EXCLUDED.last_run_id,
                       updated_at = now()""",
                (source.name, key, json.dumps(rec, default=str), h, run_id, run_id),
            )
            if key not in known:
                summary.inserted += 1
            else:
                summary.updated += 1
            changed.append(rec)
    return changed


def _mark_removed(conn: psycopg.Connection, source: Source, records: list[dict]) -> int:
    """For full-snapshot sources: a record that vanished was delisted. Keep the history,
    flag the raw row, and deactivate its risk signals (a delisted party is no longer a live risk)."""
    keys = [source.key(r) for r in records]
    gone = conn.execute(
        """UPDATE raw.record SET deleted_at = now()
           WHERE source = %s AND deleted_at IS NULL AND NOT (source_key = ANY(%s))
           RETURNING source_key""",
        (source.name, keys),
    ).fetchall()
    gone_keys = [g["source_key"] for g in gone]
    if gone_keys:
        conn.execute(
            """UPDATE core.risk_signal rs SET is_active = false,
                   detail = coalesce(rs.detail, '') || ' [no longer listed at source]'
               FROM core.source_entity se
               WHERE se.source_entity_id = rs.source_entity_id AND se.source = %s
                 AND se.source_key = ANY(%s) AND rs.is_active""",
            (source.name, gone_keys),
        )
    # A record that re-appears is live again.
    conn.execute(
        "UPDATE raw.record SET deleted_at = NULL WHERE source = %s AND source_key = ANY(%s) AND deleted_at IS NOT NULL",
        (source.name, keys),
    )
    return len(gone_keys)


def _finish(conn: psycopg.Connection, s: RunSummary, watermark_after: str | None, retries: int) -> None:
    conn.execute(
        """UPDATE ops.pipeline_run SET finished_at = now(), status = %s, watermark_after = %s,
               rows_fetched = %s, rows_inserted = %s, rows_updated = %s, rows_unchanged = %s,
               http_retries = %s, message = %s
           WHERE run_id = %s""",
        (s.status, watermark_after, s.fetched, s.inserted, s.updated, s.unchanged, retries, s.message, s.run_id),
    )
    conn.commit()


# ---------------------------------------------------------------- mapping helpers used by adapters


def upsert_location(
    conn: psycopg.Connection, country: str | None, state: str | None, city: str | None, postal: str | None
) -> int | None:
    if not any([country, state, city, postal]):
        return None
    city = city.strip().upper() if city else None
    row = conn.execute(
        """INSERT INTO core.location (country_code, state_code, city, postal_code) VALUES (%s,%s,%s,%s)
           ON CONFLICT (country_code, state_code, city, postal_code) DO UPDATE SET city = EXCLUDED.city
           RETURNING location_id""",
        (country, state, city, postal),
    ).fetchone()
    return row["location_id"]


def upsert_source_entity(
    conn: psycopg.Connection,
    *,
    source: str,
    source_key: str,
    entity_kind: str,
    name: str,
    aliases: list[str] | None = None,
    uei: str | None = None,
    country: str | None = None,
    state: str | None = None,
    city: str | None = None,
    postal: str | None = None,
) -> int:
    loc = upsert_location(conn, country, state, city, postal)
    row = conn.execute(
        """INSERT INTO core.source_entity (source, source_key, entity_kind, name, name_norm, aliases, uei,
                                           country_code, state_code, city, postal_code, location_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (source, source_key) DO UPDATE SET
               name = EXCLUDED.name, name_norm = EXCLUDED.name_norm, aliases = EXCLUDED.aliases,
               uei = EXCLUDED.uei, country_code = EXCLUDED.country_code, state_code = EXCLUDED.state_code,
               city = EXCLUDED.city, postal_code = EXCLUDED.postal_code, location_id = EXCLUDED.location_id
           RETURNING source_entity_id""",
        (
            source,
            source_key,
            entity_kind,
            name.strip(),
            normalize_name(name),
            aliases or [],
            uei,
            country,
            state,
            city,
            postal,
            loc,
        ),
    ).fetchone()
    return row["source_entity_id"]


def replace_risk_signals(conn: psycopg.Connection, source_entity_id: int, signals: list[dict[str, Any]]) -> None:
    """A record's signals are fully described by its latest payload, so replace them wholesale."""
    conn.execute("DELETE FROM core.risk_signal WHERE source_entity_id = %s", (source_entity_id,))
    for s in signals:
        conn.execute(
            """INSERT INTO core.risk_signal (source_entity_id, signal_type, source, severity, is_active,
                                             program, detail, listed_on)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (source_entity_id, signal_type, program) DO NOTHING""",
            (
                source_entity_id,
                s["signal_type"],
                s["source"],
                s["severity"],
                s["is_active"],
                s.get("program", ""),
                s.get("detail"),
                s.get("listed_on"),
            ),
        )
