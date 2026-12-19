import json
import os
import signal
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import measure_codex as measure
import keeper
from measurement_checks import checked_reader, check_failures
from test_keeper import EPOCH, NOW, SID, TickFixture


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

    def test_wal_ownership(self):
        self.record()
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA wal_autocheckpoint=0")
        self.link(1)
        path = self.rollout(1)
        allowed = {"session_id", "epoch", "codex_thread_id", "kind", "root", "hidden"}
        with checked_reader(self, allowed, 1):
            files, counts = measure.select_inputs(self.home)
        self.assertEqual(files, {path: "alpha"})
        self.assertTrue(counts["wal"])
        with self.conn:
            self.conn.execute("UPDATE journal_items SET hidden=1")
            self.assertIn(path, measure.select_inputs(self.home)[0])
        self.assertFalse(measure.select_inputs(self.home)[0])
        with self.conn:
            self.conn.execute("UPDATE journal_items SET hidden=0")
        self.assertIn(path, measure.select_inputs(self.home)[0])
        with self.conn:
            self.conn.execute("DELETE FROM journal_items")
        self.assertFalse(measure.select_inputs(self.home)[0])

    def test_db_failures(self):
        self.record()
        self.link(1)
        check_failures(self, measure.main, "measurement failed")

    def test_mtime_change_is_harmless(self):
        connect = sqlite3.connect

        def changed(*args, **kwargs):
            os.utime(self.db, (1, 1))
            return connect(*args, **kwargs)

        with patch.object(sqlite3, "connect", changed):
            result = measure.report(self.home)
        self.assertFalse(result["counts"]["wal"])
        self.assertIs(result["assumptions"]["checkpoint_only"], False)

    def command(self, *args):
        return subprocess.run([sys.executable, "-B", "measure_codex.py", *args],
                              env={"HOME": str(self.home), "PATH": ""}, capture_output=True,
                              cwd=Path(__file__).parent, text=True)

    def test_command(self):
        self.record()
        self.link(1)
        self.link(2)
        noise = b'{"timestamp":"2026-01-01T00:00:00.100Z","type":"response_item","body":"private"}\n'
        self.rollout(1).write_bytes(event(0, USE) + noise + event(1, multiple(2)) + b"private")
        self.rollout(2).write_bytes(event(2, multiple(3)))
        self.stage.write_bytes(self.stage.read_bytes() + b"{")
        (self.stage.parent / "keeper.sqlite3").write_bytes(b"private")
        (self.home / ".config/cache-keeper").mkdir(parents=True)
        (self.home / ".config/cache-keeper/config.json").write_bytes(b"private")

        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.home.rglob("*")
                    if p.is_file()}

        before = snapshot()
        result = self.command()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        data = json.loads(result.stdout)
        self.assertEqual(set(data), {"counts", "assumptions", "tables", "markers", "insufficient"})
        self.assertEqual(data["counts"]["pairs"], 1)
        self.assertEqual(data["counts"]["skipped_types"], 0)
        self.assertEqual(data["counts"]["unfinished"], 2)
        self.assertFalse(data["assumptions"]["send"])
        self.assertEqual(data["tables"]["at_least_1024"][0]["costs"]["30m"]["wake"]["total"],
                         72000)
        for secret in ("alpha", "private", thread(1), str(self.home), "2026-01-01", "rollout-"):
            self.assertNotIn(secret, result.stdout)
        self.assertEqual(self.command().stdout, result.stdout)
        self.assertEqual(before, snapshot())

        skip = noise.replace(b"response_item", b"future_kind")
        self.rollout(1).write_bytes(event(0, USE) + skip + noise + event(1, multiple(2)) + b"private")
        self.rollout(2).write_bytes(skip * 2 + event(2, multiple(3)))
        before = snapshot()
        result = self.command()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertNotIn("future_kind", result.stdout)
        self.assertNotIn("private", result.stdout)
        data["counts"]["skipped_types"] = 3
        self.assertEqual(json.loads(result.stdout), data)
        self.assertEqual(before, snapshot())

    def test_only_unknown_types(self):
        self.record()
        self.link(1)
        skip = b'{"timestamp":"2026-01-01T00:00:01.000Z","type":"world_state"}\n'
        self.rollout(1).write_bytes(skip * 2 + skip.rstrip())
        result = self.command()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        data = json.loads(result.stdout)
        self.assertEqual(data["insufficient"], "no_pairs")
        counts = data["counts"]
        self.assertEqual(counts["skipped_types"], 2)
        self.assertEqual(counts["unfinished"], 1)
        self.assertEqual(counts["missing"], 0)

    def test_empty_and_errors(self):
        for reason in ("no_targets", "no_files", "no_pairs"):
            result = self.command()
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            data = json.loads(result.stdout)
            self.assertEqual(data["insufficient"], reason)
            self.assertEqual(data["counts"]["skipped_types"], 0)
            self.assertFalse(any(data["markers"].values()))
            if reason == "no_targets":
                self.record()
            elif reason == "no_files":
                self.link(1)
                self.rollout(1)

        def failure(code, message, *args):
            result = self.command(*args)
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (code, "", message + "\n"))

        failure(2, "usage: python3 -B measure_codex.py", "private")
        for row in (b"private", b'{"provider":"codex","session_id":null}', b'{"x":NaN}'):
            self.stage.write_bytes(row + b"\n{}\n")
            failure(1, "measurement failed")
        self.stage.unlink()
        failure(1, "measurement failed")
        self.stage.touch()
        self.conn.close()
        self.db.write_bytes(b"private")
        failure(1, "measurement failed")

    def test_isolation_and_access_denied(self):
        self.record()
        self.link(1)
        self.rollout(1).write_bytes(event(0, USE) + event(1, multiple(2)))
        script = """
import os, runpy, sys
deny = sys.argv.pop()
violations = []
def audit(name, args):
    if name == 'open' and deny == 'yes' and str(args[0]).endswith('stage1.jsonl'):
        raise PermissionError('private')
    if (name.startswith(('socket.', 'subprocess.', 'os.exec', 'os.spawn', 'os.posix_spawn'))
            or name in ('os.system', 'os.fork', 'tempfile.mkstemp')
            or (name == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))):
        violations.append(name)
        raise RuntimeError
sys.addaudithook(audit)
try:
    runpy.run_path('measure_codex.py', run_name='__main__')
finally:
    assert not violations and 'keeper' not in sys.modules
"""
        for deny in ("yes", "no"):
            result = subprocess.run([sys.executable, "-B", "-c", script, deny],
                                    env={"HOME": str(self.home), "PATH": ""},
                                    cwd=Path(__file__).parent, capture_output=True, text=True)
            if deny == "yes":
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (1, "", "measurement failed\n"))
            else:
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual(json.loads(result.stdout)["counts"]["pairs"], 1)

    def test_snapshot(self):
        self.stage.write_bytes(b"{}\n{}\n")
        rows = measure.lines(self.stage, {})
        self.assertEqual(next(rows), b"{}\n")
        with self.stage.open("ab") as f:
            f.write(b"{}\n")
        self.assertEqual(list(rows), [b"{}\n"])
        rows = measure.lines(self.stage, {})
        next(rows)
        self.stage.write_bytes(b"")
        with self.assertRaises(OSError):
            list(rows)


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

    def test_unknown_types_preserve_interval(self):
        row = event(1, multiple(2))
        for kind in (b"unknown", b"event_msg_extra", b"Response_item", b"new-kind"):
            with self.subTest(kind=kind):
                counts = {}
                rows = [event(0, USE), row.replace(b"event_msg", b"token_usage_record"),
                        event(1, USE, ordinal=0).replace(b"event_msg", b"world_state"),
                        row.replace(b"event_msg", kind), event(2, multiple(2))]
                self.assertEqual(list(measure.pairs(rows, counts)), [(2000, 2000, USE)])
                self.assertEqual(counts, {"skipped_types": 3})

    def test_skips_do_not_reset_or_restore_the_baseline(self):
        prefix = b'{"timestamp":"2026-01-01T00:00:59.000Z","type":"future"'
        skip = prefix + b',"\xff":' + event(1, multiple(2))
        counts = {}
        rows = [prefix + b'}\n', event(0, USE), skip, event(1, USE), skip,
                event(2, multiple(2)), skip, event(3, multiple(4)), b'?\n', skip,
                event(4, multiple(5)), event(5, multiple(6)), skip]
        self.assertEqual(list(measure.pairs(rows, counts)), [(2000, 2000, USE), (1000, 2000, USE)])
        self.assertEqual(counts, dict(skipped_types=6, repeated=1, breaks=1, missing=1))

    def test_missing_splits_series(self):
        row = event(1, multiple(2))
        prefix = b'{"timestamp":"2026-01-01T00:00:01.000Z",'
        bad = [b"?" + row, row.replace(b"01-01T", b"02-30T"),
               row.replace(b'"info"', b'"extra"'),
               row.replace(b'"output_tokens":10,', b''),
               b'{"type":"other","timestamp":"2026-01-01T00:00:01.000Z"}\n']
        bad.extend(prefix + tail + b'\n' for tail in (
            b'"other":1}', b'"type":""}', b'"type":1}', b'"type":"other}',
            b'"type":"other":1}', b'"type":"a\\tb"}', b'"type":"a\tb"}',
            b'"ordinal":01,"type":"other"}', b'"type":"event_msg"}',
            b'"type":"event_msg","payload":{}', b'"type":"event_msg","payload":{"type":""}',
            b'"type":"event_msg","payload":{"type":"other"!}',
            b'"type":"event_msg","payload":{"type":"token_count"}}'))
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


class Patrol(TickFixture):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o077))
        home = patch.dict(os.environ, HOME=str(self.root))
        home.start()
        self.addCleanup(home.stop)
        self.options = dict(send=True, owner_log_ready=True, verified=["claude", "codex"],
                            always=[SID])
        self.agent["agent"] = "codex"

    def assert_empty(self):
        for table in ("attempts", "window_attempts", "sends", "cost_weeks"):
            self.assertEqual(self.rows(table), [], table)
        self.assertFalse(any(call[:2] == ("agent", "send") for call in self.calls))

    def test_once_and_daemon(self):
        config = self.root / "config.json"
        argv = ["keeper.py", "--state-dir", str(self.state), "--orca-dir", str(self.root),
                "--config", str(config)]
        due = NOW - NOW % 300000
        self.agent["updatedAt"] = due - 55 * 60000
        self.turn("codex-window", due - 20 * 60000)

        def command(args, **kwargs):
            if args[1:3] == ["agent", "send"]:
                self.calls.append(tuple(args[1:-3]))
                raise subprocess.TimeoutExpired(args, 1)
            data = self.cli(*args[1:-3])
            return subprocess.CompletedProcess(args, 0, json.dumps(dict(ok=True, result=data)))

        def wait(seconds):
            if self.now < due:
                self.now = due
            else:
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        for enabled in (True, False):
            config.write_text(json.dumps(dict(self.options, send=enabled, owner_log_ready=False)))
            for mode in ([], ["--daemon"]):
                self.calls.clear()
                self.state = self.root / f"state-{enabled}-{len(mode)}"
                argv[argv.index("--state-dir") + 1] = str(self.state)
                self.now = due - 1
                with patch.object(sys, "argv", argv + mode), patch("time.sleep", wait), \
                        patch("time.time_ns", lambda: self.now * 1000000), \
                        patch("subprocess.run", command):
                    self.assertEqual(keeper.main(), 2 if enabled and not mode else 0)
                row, = self.observations()
                self.assertEqual((row["provider"], row["action"], row["result"]),
                                 ("codex", "wake", "unknown" if enabled else "observe"))
                if enabled:
                    self.assertEqual(len(self.rows("attempts")), 1)
                else:
                    self.assert_empty()
                self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), int(enabled))

    def test_provider_changes_at_recheck(self):
        self.agent["agent"] = "claude"

        def changed(*args):
            if args == ("agent", "list") and args in self.calls:
                return dict(agents=[dict(self.agent, agent="codex")], truncated=False)
            return self.cli(*args)

        self.assertEqual(keeper.tick(self.root, self.state, self.options, changed, lambda: NOW), 0)
        self.assertEqual(self.rows()[-1]["result"], "changed")
        self.assert_empty()

    def test_mixed_and_pending(self):
        self.agent["agent"] = "claude"
        other = thread(77)
        self.agents.append(dict(self.agent, agent="codex", orcaSessionId=other))
        with self.db:
            self.db.execute("INSERT INTO journal_chat_state VALUES (?,?)", (other, EPOCH))
            self.db.execute("""INSERT INTO journal_items SELECT ?,epoch,item_id,kind,message_role,
                root,hidden,turn_completed_at,payload_json,sequence FROM journal_items""", (other,))
        self.options["always"].append(other)

        def fake(*args):
            if args[:2] in (("agent", "send"), ("agent", "wait")):
                self.calls.append(args)
                raise TimeoutError
            return self.cli(*args)

        self.assertEqual(keeper.tick(self.root, self.state, self.options, fake, lambda: NOW), 2)
        for table in ("attempts", "window_attempts"):
            self.assertEqual([r["session_id"] for r in self.rows(table)], [SID])
        self.assertEqual([r["result"] for r in self.observations()], ["unknown", "observe"])
        with sqlite3.connect(self.state / "keeper.sqlite3") as db:
            db.execute("UPDATE attempts SET request='pending'")
        self.options["send"] = False
        self.assertEqual(keeper.tick(self.root, self.state, self.options, fake, lambda: NOW), 2)
        self.assertEqual([c[2] for c in self.calls if c[1] == "send"], ["orca_session_id:" + SID])
        self.assertEqual([c[1] for c in self.calls if c[1] in ("send", "wait")], ["send", "wait"])
        self.assertEqual(len(self.rows("attempts")), 1)
        self.assertFalse(self.rows("sends"))
        self.assertFalse(self.rows("cost_weeks"))
