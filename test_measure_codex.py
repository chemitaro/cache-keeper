import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import measure_codex as measure


def thread(i):
    return f"00000000-0000-4000-8000-{i:012x}"


class Inputs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.stage = self.home / ".local/state/cache-keeper/stage1.jsonl"
        self.db = self.home / "Library/Application Support/Orca/agent-session-domain.db"
        self.sessions = self.home / ".codex/sessions"
        for path in (self.stage.parent, self.db.parent, self.sessions):
            path.mkdir(parents=True)
        self.stage.touch()
        self.conn = sqlite3.connect(self.db)
        self.addCleanup(self.conn.close)
        self.conn.execute("""CREATE TABLE journal_items(
            session_id, epoch, codex_thread_id, kind, root, hidden, body)""")
        self.conn.commit()

    def record(self, session="alpha", epoch="one", provider="codex", role="worker"):
        with self.stage.open("a") as f:
            print(json.dumps(dict(session_id=session, epoch=epoch, provider=provider,
                                  role=role)), file=f)

    def link(self, i, session="alpha", epoch="one", kind="message", root=1, hidden=0):
        with self.conn:
            self.conn.execute("INSERT INTO journal_items VALUES (?,?,?,?,?,?,NULL)",
                              (session, epoch, thread(i) if isinstance(i, int) else i,
                               kind, root, hidden))

    def rollout(self, i, day="01"):
        path = self.sessions / "2026/01" / day / (
            f"rollout-2026-01-{day}T00-00-00-{thread(i)}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def test_membership(self):
        for i, role in enumerate(("home", "coordinator", "worker", "standalone")):
            self.record(epoch=str(i), role=role)
            self.record(epoch=str(i), role=role)
            self.link(i, epoch=str(i))
            self.rollout(i)
        self.link(4, epoch="0")
        self.link(4, epoch="0")
        self.rollout(4)
        self.record("missing")
        self.record(epoch=None)
        self.record("other", provider="claude")
        self.link(5, "other")
        self.link(6, "terminal")
        self.link(7, epoch="0", root=0)
        self.link(8, epoch="0", hidden=1)
        self.link(9, epoch="0", kind="turn")
        for i in range(5, 10):
            self.rollout(i)
        connect = sqlite3.connect

        def guarded(*args, **kwargs):
            db = connect(*args, **kwargs)
            allowed = {"session_id", "epoch", "codex_thread_id", "kind", "root", "hidden"}
            db.set_authorizer(lambda op, table, column, *_:
                              sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_READ
                              and column not in allowed else sqlite3.SQLITE_OK)
            return db

        with patch.object(sqlite3, "connect", guarded):
            files, counts = measure.select_inputs(self.home)
        self.assertEqual({p.name[-42:-6] for p in files}, {thread(i) for i in range(5)})
        self.assertEqual(set(files.values()), {"alpha"})
        self.assertEqual(counts["targets"], 5)
        self.assertEqual(counts["unmapped"], 1)
        self.assertEqual(counts["unknown_epoch"], 1)

    def test_exclusions(self):
        self.record()
        self.record("mixed")
        self.record("mixed", provider="claude")
        self.link(1, "mixed")
        self.rollout(1)
        self.link(2)
        self.link(2, epoch="elsewhere")
        self.link(thread(10).upper())
        self.link("../invalid")
        for i in range(3, 8):
            self.link(i)
        self.rollout(3)
        self.rollout(3, "02")
        os.link(self.rollout(4), self.home / "alias")
        link = self.rollout(5)
        link.unlink()
        link.symlink_to(self.stage)
        (self.sessions / "2027").symlink_to(self.sessions / "2026")
        self.rollout(6)
        files, counts = measure.select_inputs(self.home)
        self.assertEqual(list(files), [self.rollout(6)])
        for name, value in dict(ambiguous_pairs=1, ambiguous_threads=1, invalid_threads=2,
                                missing_files=2, duplicate_files=2, files=1).items():
            self.assertEqual(counts[name], value)

    def test_checkpoint_only(self):
        self.record()
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.link(1)
        self.rollout(1)
        files, counts = measure.select_inputs(self.home)
        self.assertFalse(files)
        self.assertTrue(counts["wal"])
        connect = sqlite3.connect

        def changed(*args, **kwargs):
            os.utime(self.db, (1, 1))
            return connect(*args, **kwargs)

        with patch.object(sqlite3, "connect", changed), self.assertRaises(OSError):
            measure.select_inputs(self.home)
