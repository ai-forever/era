"""Run one command against a disposable, local-only PostgreSQL 16 cluster.

    python tools/release/with_postgres.py <command...>

Requires PostgreSQL 16 server and client tools (initdb, pg_ctl, pg_isready, createdb, psql)
on PATH. Starts a fresh cluster in a temporary directory, bound to loopback on a free port,
with trust authentication (nothing here is reachable off this machine). Exports ERA_PG_HOST,
ERA_PG_PORT, ERA_PG_USER, ERA_PG_PASSWORD, ERA_PG_DBNAME and ERA_PG_SSLMODE to the command's
environment, runs it, then stops and removes the cluster regardless of the outcome. The
command's own exit status becomes this script's exit status.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile

USER = "era"
PASSWORD = "disposable-local-cluster"
DBNAME = "era"


def free_port() -> int:
    """A loopback TCP port that is not in use right now. A small race is acceptable here:

    this is a throwaway, single-use cluster started immediately after the check.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def require(tool: str) -> None:
    if not shutil.which(tool):
        raise SystemExit(f"{tool} not found on PATH; install PostgreSQL 16 server and client tools")


def start(data: Path, port: int) -> None:
    """initdb a fresh cluster and start it, waiting for readiness."""
    subprocess.run(
        ["initdb", "--pgdata", str(data), "--username", USER, "--auth", "trust", "--encoding", "UTF8", "--no-sync"],
        check=True,
        capture_output=True,
        text=True,
    )
    options = f'-c listen_addresses=127.0.0.1 -c unix_socket_directories="" -p {port}'
    # A Windows server can inherit pipes and keep communicate() waiting after pg_ctl exits.
    try:
        subprocess.run(
            ["pg_ctl", "start", "-D", str(data), "-w", "-t", "30", "-l", str(data / "server.log"), "-o", options],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=40,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        log = data / "server.log"
        raise SystemExit("postgres did not start:\n" + (log.read_text(encoding="utf-8", errors="replace") if log.is_file() else str(exc))) from exc


def stop(data: Path) -> None:
    """Best-effort fast shutdown; the caller removes the temporary directory either way."""
    subprocess.run(["pg_ctl", "stop", "-D", str(data), "-m", "fast", "-w", "-t", "15"], check=False, capture_output=True)


def main() -> int:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    for tool in ("initdb", "pg_ctl", "pg_isready", "createdb", "psql"):
        require(tool)
    port = free_port()
    with tempfile.TemporaryDirectory(prefix="era-pg-") as scratch:
        data = Path(scratch) / "data"
        try:
            start(data, port)
            subprocess.run(["createdb", "-h", "127.0.0.1", "-p", str(port), "-U", USER, DBNAME], check=True)
            env = {
                **os.environ,
                "ERA_PG_HOST": "127.0.0.1",
                "ERA_PG_PORT": str(port),
                "ERA_PG_USER": USER,
                "ERA_PG_PASSWORD": PASSWORD,
                "ERA_PG_DBNAME": DBNAME,
                "ERA_PG_SSLMODE": "disable",
            }
            return subprocess.run(sys.argv[1:], env=env).returncode
        finally:
            if (data / "postmaster.pid").exists():
                stop(data)


if __name__ == "__main__":
    raise SystemExit(main())
