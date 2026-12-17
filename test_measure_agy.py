import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import measure_agy


class Measurement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.stage = self.home / ".local/state/cache-keeper/stage1.jsonl"
        self.db = self.home / "Library/Application Support/Orca/agent-session-domain.db"
        self.stage.parent.mkdir(parents=True)
        self.stage.touch()
        self.db.parent.mkdir(parents=True)
        self.conn = sqlite3.connect(self.db, isolation_level=None)
        self.addCleanup(self.conn.close)
        self.conn.execute("""CREATE TABLE journal_items(
            session_id, epoch, root, hidden, kind, ordinal, turn_completed_at, payload_json)""")

    def decision(self, session="sample", epoch="one", provider="antigravity", **fields):
        row = dict(session_id=session, epoch=epoch, **fields)
        if provider is not None:
            row["provider"] = provider
        with self.stage.open("a") as stream:
            print(json.dumps(row), file=stream)

    def item(self, ordinal, time, session="sample", epoch="one", root=1, hidden=0, kind="turn"):
        self.conn.execute("INSERT INTO journal_items VALUES (?,?,?,?,?,?,?,NULL)",
                          (session, epoch, root, hidden, kind, ordinal, time))

    def test_selection(self):
        for role in ("home", "coordinator", "worker", "standalone"):
            self.decision(role, role=role, state="done")
            self.decision(role)
            self.item(1, 100, role)
        self.decision("worker", "two")
        self.decision("missing")
        self.item(1, 200, "worker", "two")
        self.item(1, 200, "worker", "three")
        self.item(2, 300, "worker", hidden=1)
        self.item(3, 400, "worker", root=0)
        self.item(1, 100, "terminal")
        self.decision("other", provider="codex")
        self.item(1, 100, "other")
        for session, provider in (("mixed", "claude"), ("absent", None)):
            self.decision(session, provider=provider)
            self.decision(session)
            self.item(1, 100, session)
        self.decision([])
        self.decision(epoch="")
        self.decision("worker", provider="other", kind=None)
        self.decision("ignored", type="future", kind="new")
        with self.stage.open("ab") as stream:
            stream.write(b'{"partial"')
        result = measure_agy.measure(self.home)
        for key, value in dict(targets=6, sessions=5, turns=5, unmatched=1,
                               ambiguous=2, invalid_keys=2, unknown_stage=2, unfinished=1).items():
            self.assertEqual(result[key], value, key)

    def test_checkpoint_only_and_column_allowlist(self):
        self.decision()
        self.item(1, 100)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.item(2, 200)
        connect = sqlite3.connect
        reads = set()

        def authorize(action, table, column, *unused):
            if action == sqlite3.SQLITE_READ:
                reads.add((table, column))
                if table != "journal_items" or column not in {
                        "session_id", "epoch", "root", "hidden", "kind", "ordinal",
                        "turn_completed_at"}:
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def guarded(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_authorizer(authorize)
            return conn

        before = self.snapshot()
        with patch("sqlite3.connect", guarded):
            result = measure_agy.measure(self.home)
        self.assertTrue(reads)
        self.assertEqual(result["turns"], 1)
        self.assertTrue(result["wal"])
        self.assertEqual(self.snapshot(), before)

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.home.rglob("*") if p.is_file()}

    def test_main_database_change_rejects_result(self):
        connect = sqlite3.connect

        def changed(*args, **kwargs):
            t = self.db.stat().st_mtime_ns - 10**9
            os.utime(self.db, ns=(t, t))
            return connect(*args, **kwargs)

        with patch("sqlite3.connect", changed), self.assertRaises(OSError):
            measure_agy.measure(self.home)

    def test_empty_selection_still_validates_columns(self):
        self.conn.execute("DROP TABLE journal_items")
        self.conn.execute("CREATE TABLE journal_items(session_id)")
        with self.assertRaises(sqlite3.DatabaseError):
            measure_agy.measure(self.home)

    def test_ignored_rows_preserve_pair(self):
        self.decision()
        self.decision(provider="claude", type="future")
        self.item(1, 10)
        kinds = ["message", "tool-call", "bot-item-note", "status", "diff", "agent-start",
                 "automation-saved", "approval", "question", "new", "other", None]
        for ordinal, kind in enumerate(kinds, 2):
            self.item(ordinal, None, kind=kind)
        self.item(25, 300010.0)
        result = measure_agy.measure(self.home)
        self.assertEqual(result["known_items"], 9)
        self.assertEqual(result["unknown_items"], 3)
        self.assertEqual(result["unknown_stage"], 1)
        self.assertEqual(result["pairs"], 1)
        self.assertEqual(result["bands"][2], dict(minutes=5, pairs=1, sessions=1, at_least=1))

    def test_invalid_order_excludes_whole_generation(self):
        for epoch, invalid in enumerate((1, None, "3", 3.5, 3.0)):
            self.decision(epoch=str(epoch))
            for ordinal, time in ((1, 1), (2, 2), (invalid, 3)):
                self.item(ordinal, time, epoch=str(epoch))
        result = measure_agy.measure(self.home)
        self.assertEqual(result["turns"], 15)
        self.assertEqual(result["pairs"], 0)
        self.assertEqual(result["invalid_order"], 5)

    def test_breaks_and_recovery(self):
        self.decision()
        times = [100, 100.0, 50, 51]
        for value in (None, 1.5, "123", 0, -1, 2**53, float("inf")):
            times.extend([value, 2**53 - 2, float(2**53 - 1)])
        for ordinal, time in reversed(list(enumerate(times))):
            self.item(ordinal, time)
        result = measure_agy.measure(self.home)
        self.assertEqual(result["invalid_time"], 7)
        self.assertEqual(result["non_increasing"], 2)
        self.assertEqual(result["pairs"], 8)
        self.assertEqual(result["bands"][0]["pairs"], 8)

    def test_all_boundaries(self):
        edges = [0, 1, 5, 10, 15, 30, 45, 53, 59, 60, 90, 120, 360, 720, 1440]
        self.decision()
        time = 1
        self.item(0, time)
        for i, minutes in enumerate(edges[1:]):
            for offset in (-1, 0, 1):
                time += minutes * 60000 + offset
                self.item(3 * i + offset + 2, time)
        result = measure_agy.measure(self.home)
        self.assertEqual([b["minutes"] for b in result["bands"]], edges)
        self.assertEqual([b["pairs"] for b in result["bands"]], [1] + [3] * 13 + [2])
        self.assertEqual([b["at_least"] for b in result["bands"]], [42] + list(range(41, 1, -3)))

    def test_example_and_distinct_sessions(self):
        self.decision()
        for i, minutes in enumerate([0, 5, 64, 1504]):
            self.item(i, 1 + minutes * 60000)
        result = measure_agy.measure(self.home)
        bands = {b["minutes"]: b for b in result["bands"]}
        self.assertEqual([bands[m]["pairs"] for m in (5, 59, 1440)], [1, 1, 1])
        self.assertEqual([bands[m]["at_least"] for m in (5, 60)], [3, 1])
        for session in ("sample", "second", "single"):
            self.decision(session, "two")
            self.item(1, 100000000, session, "two")
            if session != "single":
                self.item(2, 100300000, session, "two")
        result = measure_agy.measure(self.home)
        self.assertEqual(result["pairs"], 5)
        self.assertEqual(result["bands"][2]["sessions"], 2)
