"""No-Docker Postgres for Windows/macOS/Linux.

Uses the Postgres 16 binaries bundled in the `pgserver` pip wheel to run a real
server on port 5502 with the same credentials as docker-compose.yml.

    python scripts/local_pg.py start     # initdb (first time) + start
    python scripts/local_pg.py stop
    python scripts/local_pg.py status
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pgserver

BIN = Path(pgserver.__file__).parent / "pginstall" / "bin"
EXE = ".exe" if sys.platform == "win32" else ""
DATA = Path(__file__).resolve().parents[2] / ".pgdata"
PORT = 5502
USER, PASSWORD, DB = "opsgraph", "opsgraph", "opsgraph"


def run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run([str(BIN / (args[0] + EXE)), *args[1:]], check=check, capture_output=True, text=True)


def initdb() -> None:
    if (DATA / "PG_VERSION").exists():
        return
    DATA.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".pw") as pw:
        pw.write(PASSWORD)
    run("initdb", "-D", str(DATA), "-U", USER, f"--pwfile={pw.name}", "--auth=scram-sha-256", "-E", "UTF8")
    Path(pw.name).unlink()
    print(f"initialised cluster in {DATA}")


def start() -> None:
    initdb()
    if status(quiet=True):
        print(f"already running on {PORT}")
    else:
        _start_server()
    _ensure_database()
    print(f"postgres running: postgresql://{USER}:{PASSWORD}@127.0.0.1:{PORT}/{DB}")


def _start_server() -> None:
    log = DATA / "server.log"
    # pg_ctl -w waits until the server accepts connections.
    # Output goes to DEVNULL, not a pipe: the detached postgres process inherits
    # the handles, and a captured pipe would never close (the call would hang).
    subprocess.run(
        [
            str(BIN / ("pg_ctl" + EXE)),
            "-D",
            str(DATA),
            "-l",
            str(log),
            "-o",
            f"-p {PORT} -c listen_addresses=127.0.0.1",
            "-w",
            "start",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )


def _ensure_database() -> None:
    """Create the application database on first start."""
    env_pw = {"PGPASSWORD": PASSWORD}
    res = subprocess.run(
        [
            str(BIN / ("psql" + EXE)),
            "-h",
            "127.0.0.1",
            "-p",
            str(PORT),
            "-U",
            USER,
            "-d",
            "postgres",
            "-tAc",
            f"SELECT 1 FROM pg_database WHERE datname='{DB}'",
        ],
        capture_output=True,
        text=True,
        env={**os.environ, **env_pw},
    )
    if res.stdout.strip() != "1":
        subprocess.run(
            [str(BIN / ("createdb" + EXE)), "-h", "127.0.0.1", "-p", str(PORT), "-U", USER, DB],
            check=True,
            env={**os.environ, **env_pw},
        )


def stop() -> None:
    run("pg_ctl", "-D", str(DATA), "-m", "fast", "stop", check=False)
    print("stopped")


def status(quiet: bool = False) -> bool:
    res = run("pg_ctl", "-D", str(DATA), "status", check=False)
    if not quiet:
        print(res.stdout.strip() or res.stderr.strip())
    return res.returncode == 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "start"
    {"start": start, "stop": stop, "status": status}[cmd]()
