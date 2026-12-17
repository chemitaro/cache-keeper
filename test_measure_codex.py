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


FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
          "output_tokens", "reasoning_output_tokens", "total_tokens")
USE = (2000, 1500, 400, 10, 5, 2010)


def event(second, total, last=USE, ordinal=None):
    row = {"timestamp": f"2026-01-01T00:00:{second:02d}.000Z"}
    if ordinal is not None:
        row["ordinal"] = ordinal
    row.update(type="event_msg", payload=dict(type="token_count", info=dict(
        total_token_usage=dict(zip(FIELDS, total)), last_token_usage=dict(zip(FIELDS, last)))))
    return json.dumps(row, separators=(",", ":")).encode() + b"\n"


def multiple(n):
    return tuple(n * x for x in USE)


class Notifications(unittest.TestCase):
    def test_adjacency(self):
        first = event(0, USE)
        prefix = first.split(b'"event_msg"')[0]
        noise = [prefix + b'"' + kind + b'","data":"\xff' + first for kind in
                 (b"response_item", b"turn_context", b"session_meta", b"compacted")]
        noise.append(prefix + b'"event_msg","payload":{"type":"other","data":"\xff' + first)
        counts = {}
        rows = [first, *noise, event(1, USE), event(2, multiple(2), ordinal=9),
                event(2, multiple(3)), event(1, multiple(4)), event(3, multiple(6)),
                event(4, USE), event(7, multiple(2))]
        self.assertEqual(list(measure.pairs(rows, counts)), [(2000, 2000, USE), (3000, 2000, USE)])
        self.assertEqual(counts, dict(repeated=1, breaks=4))

    def test_missing_splits_series(self):
        row = event(1, multiple(2))
        bad = [b"?" + row, row.replace(b"01-01T", b"02-30T"),
               row.replace(b"event_msg", b"unknown"), row.replace(b'"info"', b'"extra"'),
               row.replace(b'"output_tokens":10,', b'')]
        for values in [(0, 0, 0, 0, 0, 0), (1, 1, 1, 0, 0, 1), (1, 0, 0, 1, 2, 2),
                       (1, 0, 0, 0, 0, 2), (2**63, 0, 0, 0, 0, 2**63)]:
            bad.extend([event(1, values), event(1, multiple(2), values)])
        for value in (None, True, -1, 2**80, 1.5):
            bad.append(event(1, multiple(2), (value, *USE[1:])))
        for broken in bad:
            counts = {}
            rows = [event(0, USE), broken, event(2, multiple(2)), event(3, multiple(3))]
            self.assertEqual(list(measure.pairs(rows, counts)), [(1000, 2000, USE)])
            self.assertEqual(counts, {"missing": 1})


class Distribution(unittest.TestCase):
    def test_boundaries(self):
        edges = [0, 1, 5, 10, 15, 20, 25, 28, 29, 30, 31, 32, 35, 40, 45,
                 50, 53, 59, 60, 65, 90, 120, 360, 720, 1440]
        observations = [("a", m * 60000 + offset, 1024, USE)
                        for m in edges[1:] for offset in (-1, 0, 1)]
        tables, markers = measure.summarize(observations)
        rows = tables["at_least_1024"]
        self.assertEqual([r["minutes"] for r in rows], edges)
        self.assertEqual([r["n"] for r in rows], [1] + [3] * 23 + [2])
        self.assertEqual(markers, dict(first_zero=None, half_zero=None,
                                      last_read=dict(minutes=1440, n=2, sessions=1)))
        self.assertTrue(all(r["zero_rate"] is None and r["read_share"] is None
                            for r in tables["below_1024"]))

    def test_recovery_and_denominators(self):
        cold = (1024, 0, 1024, 0, 0, 1024)
        full = (1024, 1024, 0, 0, 0, 1024)
        small = (1023, 0, 0, 0, 0, 1023)
        tables, markers = measure.summarize([
            ("a", 1, 1023, USE), ("b", 1, 1024, small),
            ("a", 1, 1024, cold), ("a", 2, 1024, full), ("b", 3, 1024, USE),
            ("a", 60000, 2000, cold), ("a", 60001, 2000, USE),
            ("b", 300000, 2000, full)])
        self.assertEqual(tables["below_1024"][0]["n"], 2)
        row = tables["at_least_1024"][0]
        self.assertEqual([row[k] for k in ("zero", "partial", "full", "written")],
                         [1, 1, 1, 1424])
        self.assertEqual(row["zero_rate"], [1, 3])
        self.assertEqual(row["read_share"], [2524, 4048])
        self.assertEqual(markers, dict(first_zero=dict(minutes=0, n=3, sessions=2),
                                      half_zero=dict(minutes=1, n=2, sessions=1),
                                      last_read=dict(minutes=5, n=1, sessions=1)))


class Prices(unittest.TestCase):
    def test_example(self):
        self.assertEqual(measure.costs(2000, 2000, 1500, 400, "30m"),
                         dict(natural=54000, wake=72000, failed=216000, reread=200000,
                              hit=8000, difference=192000, additional=48000))
        self.assertEqual(measure.costs(2000, 2000, 1500, 400, "12h"),
                         dict(natural=94000, wake=125200, failed=419200, reread=400000,
                              hit=8000, difference=392000, additional=98000))

    def test_independent_price_rows(self):
        for duration, write in (("30m", 100), ("12h", 200)):
            for size, factor, output in [(271999, 1, 400), (272000, 1, 400), (272001, 2, 600)]:
                after = measure.costs(2000, size, 1, 0, duration)
                self.assertEqual(after["natural"], ((size - 1) * 80 + 4) * factor)
                self.assertEqual(after["reread"], 2000 * write * factor)
                self.assertEqual(after["wake"], 2032 * write + 12800)
                before = measure.costs(size - 32, 2000, 2000, 0, duration)
                self.assertEqual(before["wake"],
                                 ((size - 32) * 4 + 32 * write) * factor + 32 * output)
                self.assertEqual(before["failed"], size * write * factor + 32 * output)
                self.assertEqual(before["hit"], 8000)
                self.assertEqual(before["additional"], 0)
        self.assertEqual(measure.costs(2001, 2000, 1500, 0, "30m")["wake"], 72100)

    def test_mixed_totals(self):
        long = (272001, 0, 0, 0, 0, 272001)
        tables, _ = measure.summarize([("a", 1, 2000, USE), ("a", 2, 2000, long)])
        row, empty = tables["at_least_1024"][:2]
        for key, expected in (("30m", 43574160), ("12h", 43614160)):
            amount = row["costs"][key]["natural"]
            self.assertEqual(amount, dict(total=expected, average=[expected, 2]))
            for value in empty["costs"][key].values():
                self.assertEqual(value, dict(total=0, average=None))
