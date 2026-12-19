import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import keeper
import measure_agy
from measurement_checks import checked_reader, check_failures
from test_keeper import EPOCH, NOW, SID, TickFixture


class Measurement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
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

    def test_wal_turns(self):
        self.decision()
        self.item(1, 100)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA wal_autocheckpoint=0")
        self.item(2, 200)
        allowed = {"session_id", "epoch", "root", "hidden", "kind", "ordinal",
                   "turn_completed_at"}
        with checked_reader(self, allowed, 2):
            result = measure_agy.measure(self.home)
        self.assertEqual((result["turns"], result["pairs"]), (2, 1))
        self.assertTrue(result["wal"])
        self.conn.execute("BEGIN")
        self.conn.execute("UPDATE journal_items SET hidden=1 WHERE ordinal=2")
        self.assertEqual(measure_agy.measure(self.home)["turns"], 2)
        self.conn.commit()
        self.assertEqual(measure_agy.measure(self.home)["turns"], 1)
        self.conn.execute("DELETE FROM journal_items WHERE ordinal=1")
        self.assertEqual(measure_agy.measure(self.home)["turns"], 0)

    def test_one_snapshot_across_queries_and_sessions(self):
        sessions = ("alpha", "beta")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA wal_autocheckpoint=0")
        for session in sessions:
            self.decision(session)
            self.item(1, 100, session)
        connect = sqlite3.connect
        committed = False

        class Cursor(sqlite3.Cursor):
            def fetchone(cursor):
                nonlocal committed
                row = super().fetchone()
                if not committed:
                    self.conn.execute("BEGIN")
                    for session in sessions:
                        self.item(2, None, session, kind="message")
                        self.item(3, 300100, session)
                    self.conn.commit()
                    committed = True
                return row

        class Reader(sqlite3.Connection):
            def execute(reader, sql, *args):
                if sql == measure_agy.OTHER_ITEMS:
                    return reader.cursor(Cursor).execute(sql, *args)
                return super().execute(sql, *args)

        def read(*args, **kwargs):
            return connect(*args, factory=Reader, **kwargs)

        with patch("sqlite3.connect", read):
            first = measure_agy.measure(self.home)
        self.assertTrue(committed)
        second = measure_agy.measure(self.home)
        for result, expected in ((first, (0, 2, 0, 0)), (second, (2, 4, 2, 2))):
            five = next(b for b in result["bands"] if b["minutes"] == 5)
            self.assertEqual((result["known_items"], result["turns"], result["pairs"],
                              five["pairs"]), expected)

    def test_db_failures(self):
        self.decision()
        self.item(1, 100)
        check_failures(self, measure_agy.main, "measure_agy: input unavailable")

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.home.rglob("*") if p.is_file()}

    def test_mtime_change_is_harmless(self):
        connect = sqlite3.connect

        def changed(*args, **kwargs):
            t = self.db.stat().st_mtime_ns - 10**9
            os.utime(self.db, ns=(t, t))
            return connect(*args, **kwargs)

        with patch("sqlite3.connect", changed):
            self.assertFalse(measure_agy.measure(self.home)["wal"])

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

    def cli(self, *args, runner=("-B", "measure_agy.py")):
        before = self.snapshot()
        done = subprocess.run([sys.executable, *runner, *args], capture_output=True,
                              env=dict(HOME=str(self.home), PATH=""), text=True, timeout=10)
        self.assertEqual(self.snapshot(), before)
        return done

    def test_cli_empty_and_repeat(self):
        empty = self.cli()
        self.assertEqual((empty.returncode, empty.stderr), (0, ""))
        self.assertTrue(empty.stdout)
        result = json.loads(empty.stdout)
        self.assertEqual(result["clock"], "turn_completed_at")
        self.assertEqual(result["usage_status"], "unavailable")
        self.assertIs(result["send_enabled"], False)
        self.assertIs(result["wal"], False)
        for key in ("api_gap", "input_tokens", "cached_tokens", "lifetime", "wake_cost",
                    "reread_cost", "savings", "benefit", "recommended_window"):
            self.assertIsNone(result[key])
        self.assertEqual(result["pairs"], 0)
        self.assertEqual(len(result["bands"]), 15)
        for band in result["bands"]:
            self.assertEqual((band["pairs"], band["sessions"], band["at_least"]), (0, 0, 0))
        self.decision()
        self.item(1, 123456789)
        self.item(2, 123456790)
        first = self.cli()
        self.assertEqual((first.returncode, first.stderr), (0, ""))
        self.assertEqual(json.loads(first.stdout)["pairs"], 1)
        self.assertEqual(first.stdout, self.cli().stdout)
        for secret in ("sample", "one", "123456789", str(self.home)):
            self.assertNotIn(secret, first.stdout)

    def test_non_numeric_sqlite_text_does_not_leak_or_abort(self):
        self.decision()
        self.item(1, 1)
        self.conn.execute("UPDATE journal_items SET turn_completed_at=CAST(x'ff' AS TEXT)")
        self.item(2, 2)
        self.item(3, 3)
        done = self.cli()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        result = json.loads(done.stdout)
        self.assertEqual((result["invalid_time"], result["pairs"]), (1, 1))

    def test_cli_errors_are_fixed(self):
        usage = self.cli("private")
        self.assertEqual((usage.returncode, usage.stdout, usage.stderr),
                         (2, "", "usage: python3 -B measure_agy.py\n"))
        failure = (1, "", "measure_agy: input unavailable\n")

        def check():
            done = self.cli()
            self.assertEqual((done.returncode, done.stdout, done.stderr), failure)

        self.stage.unlink()
        check()
        for data in (b'{"private":\n{}\n', b'[]\n', b'{"x":NaN}\n', b'\xff\n'):
            self.stage.write_bytes(data)
            check()
        self.stage.write_bytes(b"")
        self.conn.close()
        self.db.unlink()
        check()
        self.db.write_bytes(b"private invalid database")
        check()

    def test_cli_audit_and_permission_failure(self):
        self.decision()
        for name in (".config/cache-keeper/config.json", ".local/state/cache-keeper/keeper.sqlite3",
                     ".gemini/antigravity-cli/conversations/example.db"):
            path = self.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        script = """
import os, runpy, sys
def audit(event, args):
    if event.startswith(('socket.', 'subprocess.', 'os.exec', 'os.spawn', 'os.posix_spawn',
                         'os.system', 'os.fork')):
        os._exit(91)
    if event in ('open', 'sqlite3.connect', 'os.listdir', 'os.scandir'):
        name = str(args[0])
        if any(part in name for part in ('.gemini', 'keeper.sqlite3', 'config.json')):
            os._exit(92)
        if deny and name.endswith('stage1.jsonl'):
            raise PermissionError('private')
deny = sys.argv.pop() == 'deny'
sys.addaudithook(audit)
runpy.run_path('measure_agy.py', run_name='__main__')
"""
        for mode in ("allow", "deny"):
            done = self.cli(mode, runner=("-B", "-c", script))
            if mode == "allow":
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertEqual(json.loads(done.stdout)["unmatched"], 1)
            else:
                self.assertEqual((done.returncode, done.stdout, done.stderr),
                                 (1, "", "measure_agy: input unavailable\n"))


class Patrol(TickFixture):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o077))
        home = patch.dict(os.environ, HOME=str(self.root))
        home.start()
        self.addCleanup(home.stop)
        self.options = dict(send=True, owner_log_ready=True, verified=["claude", "codex"],
                            always=[SID])
        self.agent["agent"] = "antigravity"

    def assert_empty(self):
        for table in ("attempts", "window_attempts", "sends", "cost_weeks"):
            self.assertEqual(self.rows(table), [], table)
        self.assertFalse(any(call[:2] == ("agent", "send") for call in self.calls))

    def test_once_and_daemon(self):
        config = self.root / "config.json"
        argv = ["keeper.py", "--orca-cli", str(self.root / "fake-cli"),
                "--state-dir", str(self.state), "--orca-dir", str(self.root),
                "--config", str(config)]
        due = NOW - NOW % 300000
        self.agent["updatedAt"] = due - 60000
        with self.db:
            self.db.execute("UPDATE journal_items SET turn_completed_at=?", (due - 55 * 60000,))

        def command(args, **kwargs):
            self.assertEqual(args[0], str(self.root / "fake-cli"))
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
                                 ("antigravity", "wake", "unknown" if enabled else "observe"))
                if enabled:
                    self.assertEqual(len(self.rows("attempts")), 1)
                else:
                    self.assert_empty()
                self.assertEqual(sum(c[:2] == ("agent", "send") for c in self.calls), int(enabled))

    def test_provider_changes_at_recheck(self):
        self.agent["agent"] = "claude"

        def changed(*args):
            if args == ("agent", "list") and args in self.calls:
                return dict(agents=[dict(self.agent, agent="antigravity")], truncated=False)
            return self.cli(*args)

        self.assertEqual(keeper.tick(self.root, self.state, self.options, changed, lambda: NOW), 0)
        self.assertEqual(self.rows()[-1]["result"], "changed")
        self.assert_empty()

    def test_mixed_and_pending(self):
        self.agent["agent"] = "claude"
        other = "00000000-0000-4000-8000-000000000077"
        self.agents.append(dict(self.agent, agent="antigravity", orcaSessionId=other))
        with self.db:
            self.db.execute("INSERT INTO journal_chat_state VALUES (?,?)", (other, EPOCH))
            self.db.execute("""INSERT INTO journal_items SELECT ?,epoch,item_id,kind,message_role,
                root,hidden,turn_completed_at,NULL,sequence FROM journal_items""", (other,))
        self.options["exclude"] = [other]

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

    def test_legacy_verified_still_loads(self):
        config = self.root / "config.json"
        config.write_text(json.dumps(dict(self.options, verified=["claude", "antigravity"])))
        self.assertNotIn("verified", keeper.load_config(config))
