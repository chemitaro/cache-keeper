import io
import json
import os
import sqlite3
import subprocess
import sys
from unittest.mock import patch

import keeper as k
from test_keeper import ENABLED, EPOCH, NOW, SID, UPDATED, TickFixture


class Fixture(TickFixture):
    def use(self, context):
        self.addCleanup(context.stop)
        return context.start()


class Budget(Fixture):
    def setUp(self):
        super().setUp()
        self.ns = 0
        self.use(patch("time.monotonic_ns", lambda: self.ns))
        self.run_cli = self.use(patch("subprocess.run"))
        self.use(patch.dict(os.environ, HOME=str(self.root)))

    def test_read_timeout_retry_only_once(self):
        for command in (("orchestration", "worker-list"), ("bot", "list"),
                        ("bot", "chats"), ("agent", "list"), ("agent", "read"),
                        ("agent", "wait")):
            cli = k.Cli()
            timeout = subprocess.TimeoutExpired(command, 15)
            self.run_cli.side_effect = [timeout, self.response({}), timeout, timeout]
            self.assertEqual(cli(*command), {})
            with self.assertRaises(TimeoutError):
                cli(*command)
            self.assertEqual((cli.calls, cli.retries), (4, 2))
            self.assertEqual(self.run_cli.call_args_list[-1], self.run_cli.call_args_list[-2])

    @staticmethod
    def response(result):
        return subprocess.CompletedProcess([], 0, json.dumps(dict(ok=True, result=result)))

    def test_limits_include_failed_calls_and_retry(self):
        cli = k.Cli()
        self.run_cli.return_value = self.response({})
        for _ in range(255):
            cli("bot", "list")
        self.run_cli.side_effect = subprocess.TimeoutExpired([], 15)
        with self.assertRaises(k.BudgetExhausted):
            cli("bot", "list")
        self.assertEqual((self.run_cli.call_count, cli.retries), (256, 0))

        def slow(*args, timeout, **kwargs):
            self.ns += 14_000_000_000
            return self.response({})

        self.run_cli.side_effect = slow
        cli = k.Cli()
        for _ in range(13):
            cli("agent", "read")
        self.assertEqual(self.run_cli.call_args.kwargs["timeout"], 12)
        with self.assertRaises(k.BudgetExhausted):
            cli("agent", "list")
        self.assertEqual((cli.calls, cli.elapsed_ns), (13, 182_000_000_000))

    def test_send_preflight_and_wait_recovery(self):
        pages = 253

        def run(argv, **kwargs):
            nonlocal pages
            args = tuple(argv[1:-3])
            if args[1] == "worker-list":
                pages -= 1
                return self.response(dict(workers=[], scope=dict(source="all"),
                                          nextCursor=str(pages) if pages else None))
            if args[1] == "send":
                self.calls.append(args)
                self.assertEqual(self.rows("attempts")[0]["result"], "unknown")
                self.db.execute("insert into journal_submission_attempts values (?,?,?,?,?,0)",
                                (SID, EPOCH, "op", "item", NOW))
                self.db.execute("""insert into journal_items values
                    (?,?,'item','message','user',1,0,null,'{}',1)""", (SID, EPOCH))
                self.turn("reply", NOW, user="item")
                return self.response(dict(receipt=dict(
                    kind="chat", orcaSessionId=SID, requestId="req", delivery="admitted_submitted",
                    chat=dict(sessionId=SID, epoch=EPOCH, operationId="op"))))
            if args[1] == "wait":
                self.calls.append(args)
                return self.response(dict(requestId="req", orcaSessionId=SID,
                                          status="done", turn="own", outcome="success"))
            return self.response(self.cli(*args))

        self.run_cli.side_effect = run
        for pages in (253, 252):
            with self.assertRaises(k.BudgetExhausted):
                k.tick(self.root, self.state, ENABLED, k.Cli(), lambda: NOW)
            if not self.rows("sends"):
                self.assertEqual(self.rows("attempts"), [])
        self.assertEqual(self.rows("attempts")[0]["result"], "pending")
        self.assertEqual(len(self.rows("sends")), 1)
        pages = 1
        self.assertEqual(k.tick(self.root, self.state, ENABLED, k.Cli(), lambda: NOW), 0)
        self.assertEqual(self.rows("attempts")[0]["result"], "sent")
        self.assertEqual([a[1] for a in self.calls if a[1] in ("send", "wait")], ["send", "wait"])

    def test_no_retry_on_bad_data_pending_or_send(self):
        cli = k.Cli()
        self.run_cli.side_effect = [
            subprocess.CompletedProcess([], 0, "{"),
            subprocess.CompletedProcess([], 1, '{"ok":false}'),
            self.response({"status": "pending"}),
            subprocess.TimeoutExpired([], 15),
        ]
        with self.assertRaises(ValueError):
            cli("bot", "list")
        with self.assertRaises(OSError):
            cli("agent", "list")
        self.assertEqual(cli("agent", "wait"), {"status": "pending"})
        with self.assertRaises(TimeoutError):
            cli("agent", "send")
        self.assertEqual(self.run_cli.call_count, 4)

    def test_shared_time_includes_timeout_pages_bots_and_hint(self):
        self.bots = [dict(name="sample", paused=False)]
        commands = []

        def run(argv, **kwargs):
            args = tuple(argv[1:-3])
            commands.append(args[1])
            self.ns += 30_000_000_000
            if len(commands) == 1:
                raise subprocess.TimeoutExpired(argv, 15)
            result = self.cli(*args)
            if len(commands) == 2:
                result["nextCursor"] = "more"
            return self.response(result)

        self.run_cli.side_effect = run
        with self.assertRaises(k.BudgetExhausted):
            k.tick(self.root, self.state, {}, k.Cli(), lambda: NOW)
        self.assertEqual(commands, ["worker-list"] * 3 + ["list", "chats", "list"])
        self.assertEqual(self.observations(), [])

    def test_worker_recheck_uses_same_budget(self):
        self.tick()
        self.db.execute("delete from journal_items")
        self.turn("job", NOW - 1500 * 60000)
        with sqlite3.connect(self.state / "keeper.sqlite3") as log:
            for i in range(26):
                self.turn(str(i), UPDATED - i * 3000000)
                log.execute("insert into attempts values(?,?,?,'sent',null,null,null,?)",
                            (SID, EPOCH, i, "turn:" + str(i)))

        def run(argv, **kwargs):
            self.ns += 60_000_000_000
            return self.response(self.cli(*argv[1:-3]))

        self.run_cli.side_effect = run
        with self.assertRaises(k.BudgetExhausted):
            k.tick(self.root, self.state, ENABLED, k.Cli(), lambda: NOW)
        self.assertEqual(self.run_cli.call_count, 3)
