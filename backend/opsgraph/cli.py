"""Command line: `python -m opsgraph.cli <command>`.

init                 create schemas/tables/views/roles
reset                drop everything and re-init
sync [source ...]    run ingestion pipelines (default: all)
resolve              run entity resolution over all source entities
run                  sync + resolve (what the "Run pipeline" button does)
ask "question"       NL-to-SQL from the terminal
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import get_settings
from .db import connect, init_db, reset_db


def cmd_sync(names: list[str]) -> list[dict]:
    from .ingest import all_sources
    from .ingest.base import run_source

    out = []
    with connect() as conn:
        for src in all_sources(conn):
            if names and src.name not in names:
                continue
            s = run_source(conn, src, get_settings())
            row = {
                "source": s.source,
                "status": s.status,
                "fetched": s.fetched,
                "inserted": s.inserted,
                "updated": s.updated,
                "unchanged": s.unchanged,
                "dq_alerts": [f"{r.check_name}={r.status}" for r in s.dq if r.status != "pass"],
                "message": s.message,
            }
            print(json.dumps(row), flush=True)
            out.append(row)
    return out


def cmd_resolve() -> dict:
    from .er.resolve import resolve_all

    with connect() as conn:
        stats = resolve_all(conn, get_settings())
    print(json.dumps(stats, indent=2))
    return stats


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines print full URLs, incl. api keys
    p = argparse.ArgumentParser(prog="opsgraph")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("reset")
    sp = sub.add_parser("sync")
    sp.add_argument("sources", nargs="*")
    sub.add_parser("resolve")
    sub.add_parser("run")
    ap = sub.add_parser("ask")
    ap.add_argument("question")
    a = p.parse_args(argv)

    if a.cmd == "init":
        init_db()
    elif a.cmd == "reset":
        reset_db()
    elif a.cmd == "sync":
        init_db()
        cmd_sync(a.sources)
    elif a.cmd == "resolve":
        cmd_resolve()
    elif a.cmd == "run":
        init_db()
        cmd_sync([])
        cmd_resolve()
    elif a.cmd == "ask":
        from .nlsql.service import NLSQLService

        res = NLSQLService.from_settings(get_settings()).ask(a.question)
        print(json.dumps(res.model_dump(), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
