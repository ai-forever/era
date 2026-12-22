"""Durable admission, connection loss and transaction failure in a disposable database."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import subprocess
import sys
from pathlib import Path
import time

import psycopg
import pytest

from era.experience import operations
from era.storage import database as db, pg
from era.storage.operation_records import OperationRecords
from . import test_postgres_storage

cluster = test_postgres_storage.cluster


def test_crossed_id_and_key_do_not_replay_another_operation(cluster):
    for key in ("a", "b"):
        operations.begin("submit", key, {}, "id-" + key)
        operations.complete("id-" + key, {"key": key})
    _, admitted, receipt = operations.begin("submit", "a", {}, "id-b")
    assert not admitted
    assert receipt["error"] == "operation_payload_conflict"
    assert operations.begin("submit", "a", {}, "alternate")[2]["key"] == "a"


@pytest.mark.parametrize("same_id", [True, False])
def test_independent_postgres_writers_have_one_winner(cluster, same_id):
    ready = Barrier(2)

    def claim(index):
        connection = pg.PgConnection(pg.checkout(), schema=cluster.schema)
        try:
            records = OperationRecords(connection)
            oid = "id" if same_id else str(index)
            key = str(index) if same_id else "logical"
            with connection:
                assert records.original(oid, key) is None
                ready.wait(timeout=10)
                return records.insert(oid, "submit", key, "hash", "{}", records.owner(), 1, 1)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(claim, range(2))) == [False, True]


@pytest.mark.parametrize("kind", ["report", "submit"])
def test_live_owner_then_disconnected_owner(cluster, kind):
    def retry():
        try:
            return operations.begin(kind, "key", {"value": 1}, "id")
        finally:
            db.close()

    assert operations.begin(kind, "key", {"value": 1}, "id")[1]
    operations.checkpoint("id", "saved", {"step": 1})
    with ThreadPoolExecutor(1) as pool:
        _, admitted, receipt = pool.submit(retry).result(timeout=10)
        assert not admitted and receipt["operation_state"] == "pending"
    db.close()
    _, admitted, receipt = operations.begin(kind, "key", {"value": 1}, "id")
    assert operations.data("id") == {"step": 1}
    if kind == "report":
        assert admitted and receipt is None
        operations.complete("id", {"result": "done"})
        assert operations.begin(kind, "key", {"value": 1}, "id")[2]["already_reported"]
    else:
        assert not admitted and receipt["operation_state"] == "unknown"


def test_caught_statement_failure_cannot_be_reported_as_a_commit(cluster):
    with pytest.raises(RuntimeError, match="postgres_transaction_rolled_back"):
        with db.atomic() as connection:
            operations.begin("submit", "rolled-back", {})
            with pytest.raises(psycopg.errors.DivisionByZero):
                connection.execute("SELECT 1/0")
    assert not cluster.in_transaction and not cluster.atomic_depth
    assert operations.inspect("rolled-back")["error"] == "operation_not_found"
    assert operations.begin("submit", "rolled-back", {})[1]


def test_abrupt_exit_releases_owner_and_preserves_only_committed_checkpoint(cluster, tmp_path):
    # Exit without context unwinding while the next checkpoint is uncommitted.
    script = """
import os
import sys
from pathlib import Path
from era.foundation import config
from era.storage import database as db
from era.experience import operations
config.configure_process(os.environ, data_dir=Path(sys.argv[1]))
assert db.connect().schema == sys.argv[2]
assert operations.begin("report", "crash", {})[1]
operations.checkpoint("crash", "saved", {"step": 1})
with db.atomic():
    operations.checkpoint("crash", "partial", {"step": 2})
    os._exit(31)
"""
    child = subprocess.run([sys.executable, "-c", script, str(tmp_path), cluster.schema], cwd=Path(__file__).resolve().parents[1] / "src", timeout=30)
    assert child.returncode == 31
    assert operations.data("crash") == {"step": 1}
    deadline = time.monotonic() + 5
    while not operations.begin("report", "crash", {})[1]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert operations.data("crash") == {"step": 1}
    expected = operations.complete("crash", {"accepted": True})
    assert operations.complete("crash", {"accepted": True}) == expected
    with pytest.raises(RuntimeError, match="operation_already_terminal"):
        operations.complete("crash", {"accepted": False})
