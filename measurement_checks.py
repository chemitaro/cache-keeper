"""Shared checks for the two manual measurements against synthetic SQLite files."""

from contextlib import contextmanager
import io
import os
import sqlite3
import sys
from unittest.mock import patch


@contextmanager
def checked_reader(case, allowed, selects):
    connect = sqlite3.connect
    connections = []
    trace = []
    reads = set()

    def authorize(action, table, column, *_):
        if action == sqlite3.SQLITE_READ:
            reads.add((table, column))
            if table != "journal_items" or column not in allowed:
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def guarded(database, **kwargs):
        case.assertEqual(database, case.db.resolve().as_uri() + "?mode=ro")
        case.assertIs(kwargs["uri"], True)
        conn = connect(database, **kwargs)
        connections.append(conn)
        conn.set_authorizer(authorize)
        conn.set_trace_callback(lambda sql: trace.append(sql.strip()))
        return conn

    def snapshot():
        return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in case.home.rglob("*")
                if p.is_file() and p != case.db.with_name(case.db.name + "-shm")}

    config = case.home / ".config/cache-keeper/config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("{}")
    (case.stage.parent / "keeper.sqlite3").write_bytes(b"ledger")
    before = snapshot()
    with patch("sqlite3.connect", guarded):
        yield
    case.assertEqual(snapshot(), before)
    case.assertEqual(len(connections), 1)
    with case.assertRaises(sqlite3.ProgrammingError):
        connections[0].execute("SELECT 1")
    case.assertTrue(reads)
    case.assertEqual(trace[:3], ["PRAGMA query_only=ON", "PRAGMA temp_store=MEMORY", "BEGIN"])
    case.assertEqual([sql.split()[0] for sql in trace[3:]], ["SELECT"] * selects + ["ROLLBACK"])


def check_failures(case, main, error):
    connect = sqlite3.connect

    class BrokenReader(sqlite3.Connection):
        def execute(self, sql, *args):
            cursor = super().execute(sql, *args)
            if sql.strip().startswith("SELECT"):
                raise sqlite3.DatabaseError("private detail")
            return cursor

    for failure in ("open", "read", "lock"):
        def attempt(*args, **kwargs):
            if failure == "open":
                raise sqlite3.OperationalError("private detail")
            if failure == "read":
                kwargs["factory"] = BrokenReader
            return connect(*args, timeout=0, **kwargs)

        with case.subTest(failure=failure), patch.dict(os.environ, HOME=str(case.home)), \
                patch.object(sys, "argv", ["measure"]), patch("sqlite3.connect", side_effect=attempt) as calls, \
                patch("sys.stdout", io.StringIO()) as out, patch("sys.stderr", io.StringIO()) as err:
            if failure == "lock":
                case.conn.execute("BEGIN EXCLUSIVE")
            try:
                case.assertEqual(main(), 1)
                calls.assert_called_once()
                case.assertEqual(out.getvalue(), "")
                case.assertEqual(err.getvalue(), error + "\n")
            finally:
                case.conn.rollback()
