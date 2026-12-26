"""Replays for two real-world events you cannot wait for: a supplier being listed, and a source going down.

Both run through the real pipeline code (run_source -> DQ -> raw -> core -> entity resolution) against the
local database. Neither touches the network. Back the database up first if you want to undo them.

    python scripts/scenario_replays.py replay-listing --uei TJXMKJX9NLN5
        Remove one supplier's SAM-exclusion entry (the state the week before it was listed), re-resolve,
        then sync the stored SAM snapshot again: the entry comes back as a NEW insert, exactly like a
        weekly refresh after a real listing. Prints the supplier's risk before and after.

    python scripts/scenario_replays.py source-down --source ofac_sdn
        Sync one source with its host unreachable. The run is recorded as failed, the last good data stays,
        and the API marks the source as stale.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from opsgraph.config import get_settings
from opsgraph.db import connect
from opsgraph.er.resolve import resolve_all
from opsgraph.http import RetryingClient
from opsgraph.ingest import all_sources
from opsgraph.ingest.base import FetchResult, run_source


def supplier_state(conn, uei: str) -> dict:
    row = conn.execute(
        "SELECT supplier_id, name, sources, risk_level, n_active_risk_signals FROM analytics.suppliers WHERE uei = %s",
        (uei,),
    ).fetchone()
    return dict(row) if row else {}


def replay_listing(uei: str) -> None:
    settings = get_settings()
    sam = next(s for s in all_sources() if s.name == "sam_exclusions")
    with connect() as conn:
        key = conn.execute(
            "SELECT source_key FROM core.source_entity WHERE source = 'sam_exclusions' AND uei = %s", (uei,)
        ).fetchone()
        if not key:
            sys.exit(f"no SAM exclusion entry with UEI {uei}")
        key = key["source_key"]
        snapshot = [
            r["payload"]
            for r in conn.execute(
                "SELECT payload FROM raw.record WHERE source = 'sam_exclusions' AND deleted_at IS NULL"
            )
        ]
        print("1. today:", json.dumps(supplier_state(conn, uei), default=str))

        # The week before the listing: the entry does not exist anywhere yet.
        conn.execute("DELETE FROM core.source_entity WHERE source = 'sam_exclusions' AND source_key = %s", (key,))
        conn.execute("DELETE FROM raw.record WHERE source = 'sam_exclusions' AND source_key = %s", (key,))
        conn.commit()
        resolve_all(conn, settings)
        conn.commit()
        print("2. the week before it was listed:", json.dumps(supplier_state(conn, uei), default=str))

        # The weekly refresh: the publisher's snapshot now contains the entry.
        class Snapshot(type(sam)):  # same adapter, same DQ and mapping; only the download is replaced
            def fetch(self, client, watermark, settings):
                return FetchResult(snapshot, "replay", full_snapshot=True, note=f"replayed {len(snapshot)} rows")

        s = run_source(conn, Snapshot(), settings, RetryingClient(max_retries=0))
        print(f"3. weekly refresh: status={s.status} inserted={s.inserted} updated={s.updated} unchanged={s.unchanged}")
        resolve_all(conn, settings)
        conn.commit()
        print("4. after entity resolution:", json.dumps(supplier_state(conn, uei), default=str))


def source_down(name: str) -> None:
    settings = get_settings()
    src = next(s for s in all_sources() if s.name == name)
    unreachable = RetryingClient(max_retries=1, sleep=lambda s: None)

    class Down(type(src)):
        def fetch(self, client, watermark, settings):
            client.get("http://127.0.0.1:9/unreachable")  # nothing listens on port 9: fails like a dead host
            raise AssertionError("unreachable host answered")

    with connect() as conn:
        before = conn.execute("SELECT count(*) AS n FROM core.source_entity WHERE source = %s", (name,)).fetchone()["n"]
        s = run_source(conn, Down(), settings, unreachable)
        after = conn.execute("SELECT count(*) AS n FROM core.source_entity WHERE source = %s", (name,)).fetchone()["n"]
    print(f"{name}: status={s.status} retries recorded; records before={before} after={after}")
    print(f"message: {s.message[:200]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("replay-listing")
    a.add_argument("--uei", required=True)
    b = sub.add_parser("source-down")
    b.add_argument("--source", required=True)
    args = ap.parse_args()
    if args.cmd == "replay-listing":
        replay_listing(args.uei)
    else:
        source_down(args.source)
    return 0


if __name__ == "__main__":
    sys.exit(main())
