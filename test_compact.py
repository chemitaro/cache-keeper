import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, redirect_stderr
from io import StringIO
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import keeper as k
import test_keeper as fixture


def request(plain=0, short=0, long=0, read=0, output=0, model="claude-opus-5-5"):
    return dict(model=model, usage=dict(
        input_tokens=plain, cache_creation_input_tokens=short + long,
        cache_creation=dict(ephemeral_5m_input_tokens=short, ephemeral_1h_input_tokens=long),
        cache_read_input_tokens=read, output_tokens=output))


class Costs(unittest.TestCase):
    def test_strict_savings(self):
        for tokens, reason in [(7, None), (6, "not_cheaper"), (5, "not_cheaper")]:
            self.assertEqual(k.compact_costs([request(output=1)], [request(read=20)],
                                            [request(plain=tokens)]),
                             (2000, 400, tokens * 400, reason))
        mixed = [request(1, 2, 3, 4, 5), request(output=2, model="claude-sonnet-5-5")]
        self.assertEqual(k.compact_costs(mixed, [request()], [request()]),
                         (15880, 0, 0, "not_cheaper"))

    def test_invalid_group_discards_all_prices(self):
        mismatch = request(short=1)
        mismatch["usage"]["cache_creation_input_tokens"] = 0
        for bad in (None, [], {}, [None], [{}], [request(model="other")],
                    [request(model=[])], [request(output=-1)], [request(read=True)],
                    [request(), mismatch], [dict(model="bad", usage=[])]):
            for index in range(3):
                groups = [[request(1)], [request(2)], [request(4)]]
                groups[index] = bad
                self.assertEqual(k.compact_costs(*groups), (None, None, None, "cost_unknown"))


HOLDS = ("prefix_changed prefix_unknown api_expired api_unknown daily_limit cost_over "
         "cost_unknown_streak cost_clock role_changed role_unknown worker_unknown "
         "dispatch_unknown recent_input input_unknown work_unknown").split()


class Triggers(unittest.TestCase):
    def test_final_record(self):
        def trigger(action, reason="", effective="none", result="observe"):
            return k.compact_trigger(dict(action=action, reason=reason,
                                          effective=effective, result=result))

        self.assertEqual(trigger("miss", effective="wake", result="expired"), "miss")
        for reason in HOLDS:
            self.assertEqual(trigger("none", reason), reason)
            self.assertIsNone(trigger("none", reason, result="unknown"))
        for result in ("limit", "expired", "unsafe_c"):
            self.assertEqual(trigger("wake", effective="wake", result=result), result)
            self.assertIsNone(trigger("wake", result=result))
        self.assertEqual(trigger("sleep", "idle", "sleep"), "idle")
        self.assertIsNone(trigger("sleep", "idle", "none"))
        for result in ("observe", "sent", "pending", "unknown", "unmatched", "race",
                       "failed", "changed", "duplicate"):
            self.assertIsNone(trigger("wake", effective="wake", result=result))
        for action, reason in [("cold", "outside_window"), ("none", "early"),
                               ("none", "receipt_unknown"), ("sleep", "finished")]:
            self.assertIsNone(trigger(action, reason))


class InputAge(fixture.TickFixture):
    def put(self, source, observed, sid=fixture.SID, epoch=fixture.EPOCH):
        payload = dict(body=dict(typedBy=source), observedAt=observed)
        self.db.execute("insert into journal_items values (?,?,'x','message','user',0,1,null,?,0)",
                        (sid, epoch, json.dumps(payload)))

    def age(self, epoch=fixture.EPOCH):
        return k.compact_input_age(self.db, fixture.SID, epoch, self.now)

    def test_latest_human(self):
        self.put(None, self.now)
        self.put({"by": "agent"}, self.now)
        self.put({"by": "device"}, self.now, sid="other")
        self.put({"by": "host"}, self.now, epoch="old")
        self.assertIsNone(self.age())
        for source, age in product(("host", "device"), (899999, 900000, 900001)):
            self.put({"by": source}, self.now - age)
            self.put({"by": "host"}, self.now - 999999)
            self.assertEqual(self.age(), age)
            self.db.rollback()

    def test_any_invalid_is_unknown(self):
        self.put({"by": "host"}, self.now - 900000)
        self.db.commit()
        for value in (None, True, "1", 0, -1, self.now + 1, float("inf")):
            self.put({"by": "device"}, value)
            self.assertIsNone(self.age())
            self.db.rollback()
        for source in ({}, {"by": " "}, False):
            self.put(source, self.now)
            self.assertIsNone(self.age())
            self.db.rollback()
        self.db.execute("update journal_items set payload_json='{' where kind='message'")
        self.assertIsNone(self.age())
        self.db.close()
        self.assertIsNone(self.age())
        self.assertIsNone(self.age(None))


class Evaluation(unittest.TestCase):
    def evaluate(self, trigger="miss", epoch="known", problem=None, control=None,
                 age_ms=900000, typing=False, queued=False, lower=7, **changes):
        fields = dict(state="done", age=59, completed=61, compacted=False,
                      role="chat", work=0)
        chat = k.Chat("x", **(fields | changes))
        return k.compact_evaluation(trigger, chat, epoch, problem, control, {"idle": 30},
                                    age_ms, typing, queued, [request(output=1)],
                                    [request(read=20)], [request(lower)] if lower else None)

    def test_reasons_and_candidate(self):
        self.assertEqual(self.evaluate(), dict(
            trigger="miss", input_age_ms=900000, typing=False, queued=False,
            compact_cost=2000, next_upper=400, plain_lower=2800, reasons=[], candidate=True))
        for typing, queued in product((None, True, False), repeat=2):
            reasons = []
            if typing is not False:
                reasons.append("typing" if typing else "typing_unknown")
            if queued is not False:
                reasons.append("queued" if queued else "queue_unknown")
            result = self.evaluate(typing=typing, queued=queued)
            self.assertEqual(result["reasons"], reasons)
            self.assertEqual(result["candidate"], not reasons)
        self.assertEqual(self.evaluate(age_ms=899999)["reasons"], ["input_recent"])
        self.assertTrue(self.evaluate(age_ms=900001)["candidate"])
        self.assertEqual(self.evaluate(lower=6)["reasons"], ["not_cheaper"])
        self.assertEqual(self.evaluate(age_ms=None, typing=None, queued=True, lower=None,
                                       paused=True)["reasons"],
                         ["ineligible", "input_unknown", "typing_unknown", "queued", "cost_unknown"])

    def test_eligibility(self):
        for role in ("chat", "bot", "former", "open"):
            self.assertTrue(self.evaluate(role=role, work=29.99)["candidate"])
            self.assertFalse(self.evaluate(role=role, work=30)["candidate"])
        for fields in (dict(home=True), dict(parent=True), dict(home=True, parent=True)):
            self.assertTrue(self.evaluate(**fields, finished=True, work=None)["candidate"])
        for fields in (dict(finished=True), dict(work=None), dict(work=-1), dict(role="unknown"),
                       dict(epoch=None), dict(age=None), dict(age=-1), dict(completed=None),
                       dict(completed=-1), dict(exclude=True), dict(pulse=True), dict(paused=True),
                       dict(state="working"), dict(state="unknown"), dict(compacted=True),
                       dict(compacted=None), dict(problem="worker_unknown"), dict(work=30)):
            with self.subTest(fields=fields):
                self.assertEqual(self.evaluate(always=True, control="always", **fields)["reasons"],
                                 ["ineligible"])
        for trigger in HOLDS + ["unsafe_c", "limit", "expired"]:
            allowed = trigger in ("prefix_changed", "prefix_unknown", "api_expired", "api_unknown",
                                  "daily_limit", "cost_over", "cost_unknown_streak", "limit", "expired")
            self.assertEqual(self.evaluate(trigger, home=True)["candidate"], allowed, trigger)


class Observation(fixture.TickFixture):
    def setUp(self):
        super().setUp()
        home = patch.object(Path, "home", return_value=self.root)
        home.start()
        self.addCleanup(home.stop)

    def test_switch(self):
        args = SimpleNamespace(config=self.root / "config.json", orca_dir=self.root,
                               claude_dir=self.root, claude_json=self.root / "settings")
        for value in (None, 1, "true", [], {}):
            args.config.write_text(json.dumps(dict(compact_observe=value)))
            with redirect_stderr(StringIO()):
                self.assertEqual(k.run_once(args, self.state, self.cli, lambda: self.now), 64)
        self.assertFalse(self.calls)
        for config in ({}, {"compact_observe": False}, {"compact_observe": True},
                       {"compact_observe": False}, {"compact_observe": True}, {}):
            args.config.write_text(json.dumps(dict(config, idle=55, send=False)))
            self.assertEqual(k.run_once(args, self.state, self.cli, lambda: self.now,
                                        scheduled_ms=self.now), 0)
            self.assertEqual("compact" in self.observations()[-1], config.get("compact_observe", False))
        self.assertEqual(sum("compact" in row for row in self.observations()), 2)

    def compare(self, scenario, offsets=(0,), **config):
        for scheduled in (None, self.now):
            snapshots = []
            for enabled in (False, True):
                self.calls.clear()
                self.state = self.root / f"{scenario}-{scheduled}-{enabled}"
                self.state.mkdir(mode=0o700)
                with closing(k.ledger(self.state / "keeper.sqlite3")) as log, log:
                    if scenario == "daily_limit":
                        log.executemany("""insert into attempts
                            (session_id,epoch,updated_ms,result,quota_day) values (?,'old',?,'sent',?)""",
                                        [(fixture.SID, i, self.now // k.DAY_MS) for i in range(24)])
                    if scenario == "cost_over":
                        log.execute("""insert into cost_weeks(provider,week,reservations,status,stop)
                                       values ('claude',0,1,'over','cost_over')""")
                    if scenario == "pending":
                        log.execute("""insert into attempts(session_id,epoch,updated_ms,result,request)
                                       values (?,?,1,'pending','old')""", (fixture.SID, fixture.EPOCH))
                opts = dict(fixture.ENABLED, **config, compact_observe=enabled)
                codes = [k.tick(self.root, self.state, opts, self.cli, lambda: self.now + offset,
                                scheduled_ms=scheduled)
                         for offset in offsets]
                rows = self.observations()
                extras = [r.pop("compact", None) for r in rows]
                if not enabled:
                    self.assertFalse(any(extras))
                tables = [self.rows(name) for name in
                          ("attempts", "window_attempts", "sends", "cost_weeks", "decisions")]
                snapshots.append((codes, rows, self.calls.copy(), tables))
            self.assertEqual(*snapshots)
            self.assertFalse(any("/compact" in call for call in self.calls))
            yield codes, rows, extras

    def cli(self, *args):
        if args[:2] == ("agent", "send"):
            self.calls.append(args)
            self.assertEqual(args[3], k.DEFAULT_MESSAGE)
            sid = args[2].split(":")[1]
            return dict(receipt=dict(kind="chat", orcaSessionId=sid, requestId="req",
                                     delivery="admitted_submitted",
                                     chat=dict(sessionId=sid, epoch=fixture.EPOCH, operationId="op")))
        if args[:2] == ("agent", "wait"):
            self.calls.append(args)
            return dict(orcaSessionId=fixture.SID, requestId=args[2], status="done",
                        turn="own", outcome="success")
        return super().cli(*args)

    def test_miss_only(self):
        self.db.execute("insert into journal_items values (?,?,'x','message','user',0,1,null,?,0)",
                        (fixture.SID, fixture.EPOCH, json.dumps(dict(
                            observedAt=self.now - 600000, body=dict(typedBy=dict(by="host"))))))
        self.db.commit()
        for codes, rows, extras in self.compare("miss", (-180000, 300000, 360000), send=False):
            self.assertEqual(codes, [0, 0, 0])
            self.assertEqual([r["action"] for r in rows], ["none", "miss", "cold"])
            self.assertEqual(extras, [None, dict(
                trigger="miss", input_age_ms=900000, typing=None, queued=None,
                compact_cost=None, next_upper=None, plain_lower=None, candidate=False,
                reasons=["typing_unknown", "queue_unknown", "cost_unknown"]), None])

    def test_holds_and_pending(self):
        for scenario in ("daily_limit", "cost_over", "pending"):
            for codes, rows, extras in self.compare(scenario):
                if scenario == "pending":
                    self.assertEqual((codes, extras), ([2], [None]))
                    self.assertIn(("agent", "wait", "old", "--timeout", "1"), self.calls)
                else:
                    self.assertEqual(codes, [0])
                    self.assertEqual(extras[0]["trigger"], scenario)
        self.db.execute("insert into journal_items values (?,?,'x','message','user',1,0,null,?,0)",
                        (fixture.SID, fixture.EPOCH, json.dumps(dict(
                            observedAt=self.now, body=dict(typedBy=dict(by="device"))))))
        self.db.commit()
        for codes, rows, extras in self.compare("recent_input"):
            self.assertEqual(codes, [0])
            self.assertEqual(extras[0]["trigger"], "recent_input")
            self.assertEqual(extras[0]["reasons"][:2], ["ineligible", "input_recent"])

    def test_wake_and_other_providers(self):
        self.db.execute("insert into journal_submission_attempts values (?,?,'op','initial',?,0)",
                        (fixture.SID, fixture.EPOCH, self.now))
        self.db.execute("""insert into journal_items values
                        (?,?,'initial','message','user',1,0,null,'{}',0)""", (fixture.SID, fixture.EPOCH))
        self.db.commit()
        for codes, rows, extras in self.compare("sent"):
            self.assertEqual((codes, rows[0]["result"], extras), ([0], "sent", [None]))
            self.assertEqual(len(self.rows("sends")), 1)
        self.agents += [dict(self.agent, agent=provider) for provider in ("codex", "antigravity")]
        self.agents.append(dict(self.agent, kind="terminal"))
        for codes, rows, extras in self.compare("disabled", send=False):
            self.assertEqual((codes, extras), ([0], [None] * 3))
        for codes, rows, extras in self.compare("idle", idle=55):
            self.assertEqual(extras[0]["trigger"], "idle")
            self.assertIsNone(extras[1])
            self.assertEqual(extras[2]["trigger"], "idle")

    def test_budget(self):
        for i in range(10):
            sid = f"synthetic-{i}"
            self.agents.append(dict(self.agent, orcaSessionId=sid))
            self.db.execute("insert into journal_chat_state values (?,?)", (sid, fixture.EPOCH))
            self.db.execute("""insert into journal_items select ?, epoch, item_id, kind, message_role,
                            root, hidden, turn_completed_at, payload_json, sequence from journal_items
                            where session_id=?""", (sid, fixture.SID))
        self.db.commit()
        for codes, rows, extras in self.compare("limit"):
            self.assertEqual(codes, [2])
            self.assertEqual(extras[:10], [None] * 10)
            self.assertEqual(extras[-1]["trigger"], "limit")
            self.assertEqual(len(self.rows("attempts")), 10)

    def test_candidate_never_sends(self):
        with patch.object(k, "compact_evaluation", return_value=dict(candidate=True)):
            for codes, rows, extras in self.compare("candidate", idle=55):
                self.assertEqual(extras, [dict(candidate=True)])
                self.assertFalse(any(call[:2] == ("agent", "send") for call in self.calls))

    def test_read_failure_only_on_target(self):
        original = k.readonly
        denied = []

        def authorize(action, name, function, database, source):
            if action == sqlite3.SQLITE_FUNCTION and function == "trim":
                denied.append(function)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def restricted(path):
            db = original(path)
            db.set_authorizer(authorize)
            return db

        with patch.object(k, "readonly", restricted):
            self.assertEqual(self.tick(idle=55), 0)
            self.assertEqual(self.tick(compact_observe=False, idle=55), 0)
            self.assertEqual(self.tick(compact_observe=True), 0)
            self.assertFalse(denied)
            self.assertEqual(self.tick(compact_observe=True, idle=55), 0)
            self.assertTrue(denied)
            self.assertIn("input_unknown", self.observations()[-1]["compact"]["reasons"])

    def test_guide(self):
        self.tick(idle=55, compact_observe=True)
        self.tick(idle=55, compact_observe=True)
        self.tick(idle=55, compact_observe=False)
        guide = Path(__file__).with_name("docs") / "evaluation.md"
        script = guide.read_text().split("<<'COMPACT'\n")[1].split("\nCOMPACT")[0]
        output = subprocess.check_output(
            [sys.executable, "-IB", "-", str(self.state / "stage1.jsonl")],
            input=script, text=True)
        self.assertEqual(json.loads(output), dict(
            evaluated=2, candidates=0, triggers={"idle": 2},
            reasons=dict(ineligible=2, input_unknown=2, typing_unknown=2,
                         queue_unknown=2, cost_unknown=2)))
