import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import keeper as k
import test_keeper as fixture

MODEL = "claude-opus-5-5"
UID = "00000000-0000-0000-0000-000000000001"
M = 60000
W = 4 * 86400000
E = W + 7 * 86400000
P = W + M


def message(read=9000, mid="reply", model=MODEL):
    return dict(id=mid, model=model, usage=dict(
        input_tokens=10, cache_creation_input_tokens=9,
        cache_creation=dict(ephemeral_5m_input_tokens=4, ephemeral_1h_input_tokens=5),
        cache_read_input_tokens=read, output_tokens=2))


class Prices(unittest.TestCase):
    def test_prices(self):
        for model, expected in [(MODEL, 194000), ("claude-sonnet-5-5", 97000),
                                ("claude-sonnet-4-6", 280500)] + [
                ("claude-opus-" + v, 467500) for v in ("5", "4-8", "4-7", "4-6")]:
            self.assertEqual(k.cost_request(1, message(model=model)).price, expected)

    def test_invalid(self):
        for value in (True, -1, 1.0, float("inf"), None):
            msg = message(value)
            with self.assertRaises(ValueError):
                k.cost_request(1, msg)
        msg = message()
        msg["usage"]["cache_creation_input_tokens"] = 0
        with self.assertRaises(ValueError):
            k.cost_request(1, msg)
        del msg["usage"]["cache_creation"]
        self.assertEqual(k.cost_request(1, msg).price, 188000)

    def test_chain(self):
        def req(ms, read=9000, model=MODEL):
            return k.cost_request(ms * 10**6, message(read, model=model))

        for d in (-1, 0, 1):
            hour = 60*M+d
            self.assertEqual(k.benefit([req(0), req(53*M), req(hour, 8000)]),
                             (0, 0) if d < 0 else (8000, 3040000))
            for i in range(3):
                times = [0]
                for j in range(3):
                    times.append(times[-1] + (hour if i == j else 53*M))
                self.assertEqual(k.benefit(list(map(req, times))),
                                 (9000, 3420000) if d < 0 else (0, 0))
        for q in (req(53*M, 0), req(53*M, model="claude-opus-5")):
            self.assertEqual(k.benefit([req(0), q, req(70*M)]), (0, 0))
        self.assertEqual(k.benefit([req(0, 1), req(53*M), req(70*M)]), (10, 3800))


class Records:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "projects/sample" / (UID + ".jsonl")
        self.path.parent.mkdir(parents=True)
        self.db = sqlite3.connect(self.root / "agent-session-domain.db")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            create table journal_items(session_id,epoch,item_id,kind,message_role,root,
                hidden,turn_completed_at,payload_json,sequence);
            create table journal_submission_attempts(session_id,epoch,message_id,item_id,submitted_at,queued);
            create table journal_send_receipts(session_id,epoch,message_id,payload_json);
        """)
        self.rows = []
        self.attempts = []
        self.last = None
        self.seq = 0

    def event(self, kind, ms, **data):
        stamp = datetime.fromtimestamp(ms/1000, timezone.utc).isoformat()
        self.rows.append(dict(type=kind, timestamp=stamp, sessionId=UID, **data))

    def turn(self, ms, wake=False, read=9000, result="sent", queued=0, delivered=True):
        self.seq += 2
        name = str(self.seq)
        tid = "legacy:claude:" + UID + ":" + name
        self.db.execute("insert into journal_items values('s','g',?,'message','user',1,0,null,'{}',?)",
                        (name, self.seq))
        if wake:
            self.db.execute("insert into journal_submission_attempts values('s','g',?,?,?,?)",
                            (name, name, ms-2, queued))
            self.attempts.append(dict(session_id="s", epoch="g", updated_ms=ms-4,
                result=result, request=name, op=name, delivery="admitted_submitted",
                turn_id=tid if result == "sent" else None, cost_ms=ms-3,
                cost_anchor=self.last, cost_done_ms=ms+20))
        if not delivered:
            return
        self.db.execute("insert into journal_items values('s','g',?,'turn',null,1,0,?,?,?)",
                        (tid, ms+10, json.dumps(dict(body=dict(userItemId=name))), self.seq+1))
        self.event("user", ms-1)
        self.event("api-request", ms)
        self.event("assistant", ms+1, message=message(read, name))
        self.last = tid

    def save(self):
        self.db.commit()
        self.path.write_text("".join(json.dumps(row)+"\n" for row in self.rows))

    def measure(self, now=E+86400000, end=E):
        self.save()
        return k.measure_cost(self.attempts, self.db, self.root, end, now)


class Measurement(Records, unittest.TestCase):
    def test_example(self):
        self.turn(P, read=9991)
        self.turn(P+53*M, True)
        self.turn(P+106*M, True)
        self.turn(P+120*M, read=8000)
        self.turn(P+122*M)
        with patch.object(k, "regular_reader", wraps=k.regular_reader) as reader:
            r = self.measure()
        self.assertEqual(reader.call_count, 1)
        self.assertEqual((r["wake"], r["saved"], r["chains"]), (388000, 3040000, 1))

    def test_requests(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.rows.extend([self.rows[-1], dict(self.rows[-1], isSidechain=True, message={})])
        self.event("user", P+53*M+2, sourceToolAssistantUUID="tool")
        self.event("api-request", P+53*M+3)
        self.event("assistant", P+53*M+4, message=message(7000, "second"))
        self.turn(P+70*M, read=8000)
        r = self.measure()
        self.assertEqual((r["wake"], r["saved"]), (348000, 2660000))
        for bad in (message(7000, "4"), message(7000, ""), message(model="unsupported")):
            self.rows[-4]["message"] = bad
            self.assertIsNone(self.measure()["wake"])

    def test_delivery(self):
        self.turn(P)
        self.turn(P+53*M, True, result="race", delivered=False)
        self.turn(P+54*M, True, result="failed", delivered=False)
        self.turn(P+55*M, True, result="race", queued=1)
        self.turn(P+56*M, True, result="failed")
        self.turn(P+70*M, read=8000)
        r = self.measure()
        self.assertEqual((r["wake"], r["saved"], r["undelivered"]), (388000, 3040000, 2))
        self.db.execute("update journal_submission_attempts set queued=1 where item_id='4'")
        self.assertIsNone(self.measure()["wake"])
        self.db.execute("update journal_submission_attempts set queued=0 where item_id='4'")
        for key in ("cost_done_ms", "cost_anchor", "op"):
            old = self.attempts[0][key]
            self.attempts[0][key] = None
            self.assertIsNone(self.measure()["wake"])
            self.attempts[0][key] = old
        self.db.execute("update journal_items set hidden=1 where item_id='8'")
        self.assertIsNone(self.measure()["wake"])

    def test_deadline(self):
        self.turn(E-53*M)
        self.turn(E-1, True)
        for state, request in (("pending", "req"), ("unknown", None), ("unknown", "req")):
            self.attempts[0].update(result=state, request=request)
            for d in (-1, 0, 1):
                r = self.measure(E+86400000+d)
                self.assertEqual(r["waiting"], d < 0)
                self.assertIsNone(r["wake"])
        self.attempts[0].update(result="sent")
        self.assertTrue(self.measure(E+60*M-2)["waiting"])
        self.assertEqual(self.measure(E+60*M-1)["saved"], 0)
        self.event("user", E+M)
        self.assertTrue(self.measure(E+65*M)["waiting"])
        self.assertIsNone(self.measure()["wake"])

    def test_cross_week(self):
        self.turn(E-60*M)
        self.turn(E-7*M, True)
        self.turn(E+46*M, True)
        self.turn(E+60*M, read=8000)
        for end, saved in ((E, 0), (E+k.WEEK, 3040000)):
            r = self.measure(end+86400000, end)
            self.assertEqual((r["wake"], r["saved"]), (194000, saved))
        self.attempts.pop()
        self.assertEqual(self.measure()["saved"], 3420000)

    def test_compaction(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.turn(P+70*M)
        self.db.execute("update journal_items set payload_json=? where item_id='6'",
                        (json.dumps(dict(body=dict(command=dict(name="compact")))),))
        self.assertEqual(self.measure()["saved"], 0)

    def test_ambiguous(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.turn(P+70*M)
        self.db.execute("insert into journal_items values('s','g','extra','message','user',1,0,null,'{}',4)")
        self.assertIsNone(self.measure()["wake"])
        self.db.execute("delete from journal_items where item_id='extra'")
        self.db.execute("insert into journal_send_receipts values('s','g','4','{\"providerItemId\":\"provider\"}')")
        self.db.execute("update journal_items set payload_json=? where item_id=?",
                        (json.dumps(dict(body=dict(userItemId="provider"))), self.attempts[0]["turn_id"]))
        self.assertEqual(self.measure()["wake"], 194000)
        self.db.execute("insert into journal_items select * from journal_items where item_id=?",
                        (self.attempts[0]["turn_id"],))
        self.assertIsNone(self.measure()["wake"])

    def test_files(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.turn(P+70*M)
        self.save()
        for tail in ('{', '{"x":1,"x":2}', '{"x":NaN}', '{"x":1e999}'):
            self.save()
            with self.path.open("a") as f:
                f.write(tail)
            self.assertIsNone(k.measure_cost(self.attempts, self.db, self.root, E, E+86400000)["wake"])
        original = k.regular_reader

        def replace(path):
            stream = original(path)
            path.unlink()
            self.save()
            return stream

        with patch.object(k, "regular_reader", replace):
            self.assertIsNone(self.measure()["wake"])

    def test_grouped_reads(self):
        self.turn(P)
        for j in range(1, 21):
            self.turn(P+j*53*M, True)
        self.turn(P+21*53*M)
        self.save()
        for i, (sid, epoch) in enumerate((("s", "other"), ("other", "g")), 2):
            uid = UID[:-1]+str(i)
            self.path.with_name(uid+".jsonl").write_text(self.path.read_text().replace(UID, uid))
            self.db.execute("""insert into journal_items select ?,?,replace(item_id,?,?),kind,
                message_role,root,hidden,turn_completed_at,payload_json,sequence
                from journal_items where session_id='s' and epoch='g'""", (sid, epoch, UID, uid))
            self.db.execute("""insert into journal_submission_attempts select ?,?,message_id,
                item_id,submitted_at,queued from journal_submission_attempts
                where session_id='s' and epoch='g'""", (sid, epoch))
            self.attempts.extend([dict(a, session_id=sid, epoch=epoch,
                cost_anchor=a["cost_anchor"].replace(UID, uid), turn_id=a["turn_id"].replace(UID, uid))
                for a in self.attempts[:20]])
        with patch.object(k, "regular_reader", wraps=k.regular_reader) as reader, \
                patch.object(Path, "iterdir", autospec=True, side_effect=Path.iterdir) as scan:
            r = self.measure()
        self.assertEqual(r["wake"], 60*194000)
        self.assertEqual(reader.call_count, 3)
        self.assertEqual(sum(c.args[0] == self.root/"projects" for c in scan.call_args_list), 1)

    def test_transient_and_duplicate(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.db.execute("delete from journal_items where item_id=?", (self.last,))
        self.assertTrue(self.measure(E+65*M)["waiting"])
        self.assertIsNone(self.measure()["wake"])

    def test_old_and_late(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.attempts[0]["cost_ms"] = None
        self.turn(P+106*M, True)
        self.turn(P+110*M)
        self.rows[0]["message"] = {}
        self.rows[2]["message"] = {}
        self.assertEqual(self.measure()["saved"], 0)
        self.turn(E+2*86400000, True, result="pending")
        self.assertEqual(self.measure()["wake"], 194000)




    def test_orphan_input(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.db.execute("insert into journal_items values('s','g','x','message','user',1,0,null,'{}',6)")
        self.assertIsNone(self.measure()["wake"])

    def test_receipt_collision(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.db.execute("insert into journal_submission_attempts values('s','g','other','4',?,0)",
                        (P+53*M-1,))
        self.assertIsNone(self.measure()["wake"])

    def test_unrelated_invalid_history(self):
        self.turn(P)
        self.turn(P+70*M)
        self.turn(P+123*M, True)
        self.turn(P+140*M)
        self.db.execute("update journal_items set payload_json='{' where item_id='2'")
        self.assertEqual(self.measure()["wake"], 194000)

    def test_late_dedicated_turn(self):
        self.turn(P)
        anchor = self.last
        self.turn(P+54*M)
        self.turn(P+55*M, True, queued=1, result="race")
        self.attempts[0].update(cost_anchor=anchor, cost_ms=P+53*M)
        self.turn(P+120*M)
        self.assertEqual(self.measure()["wake"], 194000)

    def test_anchor_order(self):
        self.turn(P)
        self.turn(P+53*M, True, result="failed", delivered=False)
        self.attempts[0]["cost_ms"] = P-1
        self.assertIsNone(self.measure()["wake"])

    def test_expired_before_later_use(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.turn(P+130*M)
        self.rows[-1]["message"] = {}
        self.assertEqual(self.measure()["saved"], 0)

    def test_compact_breaks_chain(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.turn(P+106*M, True)
        self.turn(P+120*M)
        self.db.execute("""insert into journal_items values('s','g','c','status',null,1,0,null,
                         '{"body":{"compaction":true}}',3.5)""")
        self.assertEqual(self.measure()["saved"], 0)


class Patrol(fixture.TickFixture):
    def setUp(self):
        super().setUp()
        self.path = self.state / "keeper.sqlite3"
        self.tick()

    def seed(self, week, status="open", stop=None, provider="claude"):
        with sqlite3.connect(self.path) as db:
            db.execute("insert into cost_weeks(provider,week,reservations,status,stop) values(?,?,1,?,?)",
                       (provider, week, status, stop))

    def test_stop(self):
        self.seed(W, "over", "cost_over")
        self.tick(**fixture.ENABLED, always=[fixture.SID])
        self.assertFalse(self.rows("attempts"))
        for row in (self.rows()[-1], self.observations()[-1]):
            self.assertEqual((row["reason"], row["action"], row["result"]),
                             ("cost_over", "none", "observe"))
        self.assertEqual(self.observations()[-1]["effective"], "none")
        self.tick(send=False)
        self.assertNotEqual(self.rows()[-1]["reason"], "cost_over")

    def test_late(self):
        self.seed(W)
        self.seed(E, "over", "cost_over", "other")
        self.seed(E+k.WEEK, "unknown")
        with patch("sys.stderr") as err, patch.object(k, "measure_cost", side_effect=AssertionError):
            self.now = E+86400000-1
            self.tick()
            self.assertIsNone(self.rows("cost_weeks")[0]["cost_late"])
            self.now += 1
            self.tick()
            self.now = fixture.NOW
            self.tick()
            self.assertEqual(self.rows("cost_weeks")[0]["cost_late"], E+86400000)
            self.assertEqual(str(err.write.call_args_list).count("cost_late"), 1)
        def fake(*args):
            if args[:2] == ("agent", "send"):
                return {}
            return self.cli(*args)
        k.tick(self.root, self.state, fixture.ENABLED, fake, lambda: self.now)
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_stop_during_check(self):
        def cli(*args):
            if args == ("agent", "list") and args in self.calls:
                self.seed(W, "unknown", "cost_unknown_streak")
            return self.cli(*args)
        self.calls.clear()
        k.tick(self.root, self.state, fixture.ENABLED, cli, lambda: self.now)
        self.assertFalse(self.rows("attempts"))
        self.assertEqual(self.rows()[-1]["reason"], "cost_unknown_streak")

    def test_boundary(self):
        monday = 2000073600000
        monday += (4 - monday//86400000) % 7 * 86400000
        for offset in (-1, 0, 1):
            self.now = monday+offset
            self.agent["updatedAt"] = self.now-55*M
            self.turn(str(offset), self.agent["updatedAt"])
            def fake(*args):
                if args[:2] == ("agent", "send"):
                    return {}
                return self.cli(*args)
            k.tick(self.root, self.state, fixture.ENABLED, fake, lambda: self.now)
            with sqlite3.connect(self.path) as db:
                db.execute("update attempts set result='failed'")
        self.assertEqual([(r["week"], r["reservations"]) for r in self.rows("cost_weeks")],
                         [(monday-k.WEEK, 1), (monday, 2)])

    def test_indices_rollback(self):
        with sqlite3.connect(self.path) as db:
            for query, name in ((k.OPEN_WEEK, "cost_open"), (k.STOP_WEEK, "cost_stopped")):
                self.assertIn(name, str(db.execute("explain query plan "+query).fetchall()))
            db.execute("""create trigger fail before insert on cost_weeks
                begin select raise(abort,'fail'); end""")
        self.assertEqual(self.tick(**fixture.ENABLED), 2)
        for table in ("attempts", "window_attempts", "cost_weeks"):
            self.assertFalse(self.rows(table))

    def test_week_changes_in_transaction(self):
        self.calls.clear()
        monday = k.week_start(fixture.NOW) + k.WEEK
        self.agent["updatedAt"] = monday-55*M
        self.turn("boundary", self.agent["updatedAt"])
        checks = []
        def fake(*args):
            if args[:2] == ("agent", "send"):
                return {}
            if args == ("agent", "list"):
                checks.append(args)
            return self.cli(*args)
        def clock():
            if len(checks) == 2:
                checks.append("checked")  # prefix inspection
            elif len(checks) == 3:
                checks.append("day")
            elif len(checks) >= 4:
                return monday
            return monday-1
        k.tick(self.root, self.state, fixture.ENABLED, fake, clock)
        self.assertEqual(checks.count(("agent", "list")), 3)
        self.assertEqual(sum(c[1] == "worker-list" for c in self.calls), 3)
        self.assertEqual(self.rows("attempts")[0]["cost_ms"], monday)
        self.assertEqual(self.rows("cost_weeks")[0]["week"], monday)

    def test_streak(self):
        with sqlite3.connect(self.path) as db:
            for previous, provider, gap, expect in (
                ("unknown", "claude", 1, "cost_unknown_streak"),
                ("unknown", "claude", 2, None), ("under", "claude", 1, None),
                ("unknown", "other", 1, None)):
                db.execute("delete from cost_weeks")
                db.execute("insert into cost_weeks(provider,week,status,reservations) values(?,?,?,1)",
                           (provider, E-gap*k.WEEK, previous))
                self.assertEqual(k.stop_reason(db, E, "unknown"), expect)
                self.assertEqual(k.stop_reason(db, E, "over"), "cost_over")
                self.assertIsNone(k.stop_reason(db, E, "equal"))


class Migration(unittest.TestCase):
    def test_nine_columns_and_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"old.db"
            db = sqlite3.connect(path)
            db.executescript("""
                pragma user_version=1;
                create table attempts(session_id text,epoch text,updated_ms integer,result text,
                    request text,op text,delivery text,turn_id text,quota_day integer,
                    primary key(session_id,epoch,updated_ms));
                insert into attempts values('s','g',1,'sent',null,null,null,'old',4);
            """)
            db.close()
            db = k.ledger(path)
            with db:
                db.execute("""insert into attempts(session_id,epoch,updated_ms,result,quota_day)
                    values('s','g',2,'unknown',4)""")
                db.execute("update attempts set result='failed' where updated_ms=2")
            self.assertEqual(db.execute("select result,quota_day,cost_ms from attempts").fetchall(),
                             [("sent", 4, None), ("failed", 4, None)])
            self.assertEqual(db.execute("pragma user_version").fetchone(), (1,))
            self.assertFalse(db.execute("select * from cost_weeks").fetchall())
            db.close()


class Weekly(Records, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.log = k.ledger(self.state / "keeper.sqlite3")
        self.addCleanup(self.log.close)
        self.config = self.root / "config.json"
        self.config.write_text('{"send":false}')
        self.now = E+65*M

    def prepare(self):
        self.save()
        with self.log:
            for a in self.attempts:
                names = ",".join(a)
                self.log.execute(f"insert into attempts({names}) values({','.join(':'+n for n in a)})", a)
                self.log.execute("""insert into cost_weeks(provider,week,status,reservations)
                    values('claude',?,'open',1) on conflict(provider,week)
                    do update set reservations=reservations+1""", (k.week_start(a["cost_ms"]),))

    def command(self, *args):
        import io
        argv = ["keeper.py", "--state-dir", str(self.state), "--orca-dir", str(self.root),
                "--claude-dir", str(self.root), "--config", str(self.config), *(args or ["--weekly-cost"])]
        with patch("sys.argv", argv), patch.object(k, "wall_ms", return_value=self.now), \
                patch("sys.stdout", new_callable=io.StringIO) as out, \
                patch("sys.stderr", new_callable=io.StringIO) as err, \
                patch("subprocess.run", side_effect=AssertionError):
            code = k.main()
        for secret in (UID, str(self.root), "private-text"):
            self.assertNotIn(secret, out.getvalue()+err.getvalue())
        return code, json.loads(out.getvalue() or "null")

    def test_weekly(self):
        self.assertEqual(self.command()[1]["status"], "empty")
        self.turn(P)
        self.turn(P+53*M, True)
        self.turn(P+70*M, read=8000)
        self.prepare()
        self.now -= 1
        self.assertEqual(self.command(), (75, None))
        self.now += 1
        code, data = self.command()
        self.assertEqual((code, data["status"], data["wake"], data["saved"], data["partial"]),
                         (0, "under", 194000, 3040000, True))
        self.path.unlink()
        self.assertEqual(self.command(), (code, data))

    def test_over_resume(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.prepare()
        code, data = self.command()
        self.assertEqual((code, data["stop"]), (2, "cost_over"))
        args = ("--resume-cost", "1970-01-05")
        for invalid in ("{}", "null", '{"send":true}', '{"send":0}', "{"):
            self.config.write_text(invalid)
            self.assertEqual(self.command(*args), (1, None))
        self.config.write_text('{"send":false}')
        self.assertEqual(self.command("--resume-cost", "1970-01-12"), (1, None))
        with (self.state / "tick.lock").open("a") as held:
            k.fcntl.flock(held, k.fcntl.LOCK_EX)
            self.assertEqual(self.command(*args), (75, None))
        self.assertEqual(self.command(), (code, data))
        self.now += 1
        self.assertEqual(self.command(*args)[0], 0)
        self.assertEqual(self.command(*args), (1, None))
        self.assertEqual(self.command(), (2, dict(data, resumed_ms=self.now)))
        self.assertIsNone(self.log.execute(k.STOP_WEEK).fetchone())

    def test_unknown_backlog(self):
        for i in range(3):
            self.turn(P+i*k.WEEK)
            self.turn(P+i*k.WEEK+53*M, True, result="unknown", delivered=False)
            self.attempts[-1]["request"] = None
        self.prepare()
        self.assertEqual(self.command(), (75, None))
        self.now += 2*k.WEEK+86400000
        for i in range(3):
            code, r = self.command()
            self.assertEqual((code, r["status"], r["week"], r["wake"], r["saved"]),
                             (2, "unknown", W+i*k.WEEK, None, None))
            self.assertEqual(r["unknown"], 1)
            self.assertEqual(r["stop"], "cost_unknown_streak" if i else None)
            if i == 1:
                self.assertEqual(self.command("--resume-cost", "1970-01-12")[0], 0)
        self.assertEqual(self.command(), (code, r))
        self.assertEqual(self.log.execute(k.STOP_WEEK).fetchone()[0], E+k.WEEK)
        self.assertEqual(self.command("--resume-cost", "1970-01-19")[0], 0)
        self.assertEqual(self.log.execute("select count(*) from attempts where result='unknown'").fetchone(), (3,))

    def test_equal(self):
        self.turn(P)
        self.turn(P+53*M, True, result="failed", delivered=False)
        self.prepare()
        code, r = self.command()
        self.assertEqual((code, r["status"], r["wake"], r["saved"], r["manual"]),
                         (0, "equal", 0, 0, True))

    def test_competing_reads(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.prepare()
        reader = k.regular_reader
        def change(path):
            with self.log:
                self.log.execute("update attempts set result='unknown'")
            return reader(path)
        with patch.object(k, "regular_reader", change):
            self.assertEqual(self.command(), (75, None))
        with self.log:
            self.log.execute("update attempts set result='sent'")
        with (self.state / "cost.lock").open("a") as lock:
            k.fcntl.flock(lock, k.fcntl.LOCK_EX)
            self.assertEqual(self.command(), (75, None))
        self.log.execute("begin immediate")
        self.assertEqual(self.command(), (75, None))
        self.log.rollback()
        self.assertEqual(self.log.execute("select status from cost_weeks").fetchone(), ("open",))
        with patch("builtins.print", side_effect=[OSError("private-text"), None]):
            self.assertEqual(self.command(), (1, None))
        self.assertEqual(self.command()[1]["status"], "over")

    def test_orca_changed(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.prepare()
        original = k.regular_reader
        def change(path):
            with self.db:
                self.db.execute("update journal_items set hidden=1 where item_id='4'")
            return original(path)
        with patch.object(k, "regular_reader", change):
            self.assertEqual(self.command(), (75, None))

    def test_following_week(self):
        self.turn(E-60*M)
        self.turn(E-7*M, True)
        self.turn(E+46*M, True, queued=1, result="race")
        self.turn(E+60*M, read=8000)
        self.prepare()
        first = self.command()[1]
        self.now += k.WEEK
        second = self.command()[1]
        self.assertEqual([(r["wake"], r["saved"]) for r in (first, second)],
                         [(194000, 0), (194000, 3040000)])
        self.assertEqual(self.log.execute(k.STOP_WEEK).fetchone(), (W, "cost_over"))


    def test_outside_scope(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.turn(P+70*M)
        self.turn(E+5*M, True, result="unknown", delivered=False)
        self.prepare()
        self.assertEqual(self.command()[1]["status"], "under")

    def test_unknown_old_week(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.attempts[0]["cost_anchor"] = "old"
        self.turn(E+M)
        self.turn(E+54*M, True)
        self.turn(E+70*M)
        self.prepare()
        self.now = E+k.WEEK+86400000
        self.assertEqual(self.command()[1]["status"], "unknown")
        self.assertEqual(self.command()[1]["status"], "under")

    def test_parallel_patrol(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.prepare()
        patrol = fixture.TickFixture()
        patrol.setUp()
        self.addCleanup(patrol.doCleanups)
        patrol.state = self.state
        reader = k.regular_reader

        def send(*args):
            if args[:2] == ("agent", "send"):
                return {}
            return fixture.TickFixture.cli(patrol, *args)

        def concurrent(path):
            self.assertEqual(k.tick(patrol.root, self.state, fixture.ENABLED,
                                    send, lambda: patrol.now), 2)
            return reader(path)

        with patch.object(k, "regular_reader", concurrent):
            self.assertEqual(self.command()[1]["status"], "over")
        with self.log:
            self.log.execute("update attempts set result='failed' where result='unknown'")
            self.log.execute("""insert into attempts(session_id,epoch,updated_ms,result)
                              values('blocked','g',1,'unknown')""")
        patrol.agent["updatedAt"] += M
        patrol.turn("again", patrol.agent["updatedAt"])
        for scheduled in (None, patrol.now):
            k.tick(patrol.root, self.state, fixture.ENABLED, send,
                   lambda: patrol.now, scheduled_ms=scheduled)
            self.assertEqual(patrol.observations()[-1]["reason"], "cost_over")
        self.assertEqual(self.command("--resume-cost", "1970-01-05")[0], 0)
        k.tick(patrol.root, self.state, fixture.ENABLED, send, lambda: patrol.now)
        self.assertEqual(len(patrol.rows("attempts")), 4)
        self.assertEqual(self.log.execute("select result from attempts where session_id='blocked'").fetchone(),
                         ("unknown",))

    def test_no_argument_echo(self):
        import io
        with patch("sys.argv", ["keeper.py", "--weekly-cost", "private-text"]), \
                patch("sys.stderr", new_callable=io.StringIO) as err, self.assertRaises(SystemExit):
            k.main()
        self.assertNotIn("private-text", err.getvalue())

    def test_unrelated_journal_change(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.prepare()
        reader = k.regular_reader
        def change(path):
            with self.db:
                self.db.execute("insert into journal_items values('s','g','other','notice',null,0,0,null,'{}',9)")
            return reader(path)
        with patch.object(k, "regular_reader", change):
            self.assertEqual(self.command()[0], 2)

    def test_paused_and_late_delivery(self):
        self.turn(E-55*M)
        self.turn(E+20*M, True, queued=1, result="pending")
        self.attempts[0].update(cost_ms=E-1, cost_done_ms=None, turn_id=None)
        self.prepare()
        self.assertEqual(self.command(), (75, None))
        with self.log:
            self.log.execute("update attempts set result='race',cost_done_ms=?", (E+21*M,))
        self.assertEqual(self.command(), (75, None))
        self.now = E+80*M
        self.assertEqual(self.command()[1]["wake"], 194000)

    def test_corrupt_journal(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.db.execute("update journal_items set payload_json='{' where item_id='4'")
        self.prepare()
        self.now = E+86400000
        self.assertEqual(self.command()[0], 2)

    def test_missing_source(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.prepare()
        self.db.close()
        (self.root / "agent-session-domain.db").unlink()
        self.assertEqual(self.command(), (75, None))
        self.now = E+86400000
        self.assertEqual(self.command()[1]["status"], "unknown")

    def test_new_attempt_after_use(self):
        self.turn(E-60*M)
        self.turn(E-7*M, True)
        self.turn(E+10*M)
        self.prepare()
        reader = k.regular_reader
        def send(path):
            with self.log:
                self.log.execute("""insert into attempts(session_id,epoch,updated_ms,result,cost_ms,cost_anchor)
                                 values('s','g',0,'pending',?,?)""", (E+50*M, self.last))
            return reader(path)
        with patch.object(k, "regular_reader", send):
            self.assertEqual(self.command()[0], 0)

    def test_new_attempt_before_use(self):
        self.turn(E-60*M)
        self.turn(E-7*M, True)
        self.prepare()
        reader = k.regular_reader
        def send(path):
            with self.log:
                self.log.execute("""insert into attempts(session_id,epoch,updated_ms,result,cost_ms,cost_anchor)
                                 values('s','g',0,'pending',?,?)""", (E+50*M, self.last))
            return reader(path)
        with patch.object(k, "regular_reader", send):
            self.assertEqual(self.command(), (75, None))

    def test_later_turn_during_read(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.turn(P+70*M)
        self.prepare()
        reader = k.regular_reader
        def change(path):
            self.turn(E+5*M)
            self.db.commit()
            return reader(path)
        with patch.object(k, "regular_reader", change):
            self.assertEqual(self.command()[0], 0)

    def test_interruption(self):
        self.turn(P)
        self.turn(P+53*M, True)
        self.prepare()
        with patch.object(k, "regular_reader", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.command()
        self.assertEqual(self.log.execute("select status,report from cost_weeks").fetchone(), ("open", None))
        self.assertEqual(self.command()[1]["status"], "over")

    def test_real_use_next_week(self):
        self.turn(E-60*M)
        self.turn(E-7*M, True)
        self.turn(E+10*M, read=8000)
        self.prepare()
        r = self.command()[1]
        self.assertEqual((r["wake"], r["saved"], r["crossing"]), (194000, 3040000, 1))
        self.now += k.WEEK
        self.assertEqual(self.command()[1]["status"], "empty")

    def test_args(self):
        with self.assertRaises(SystemExit) as failure:
            self.command("--weekly-cost", "--resume-cost", "private-text")
        self.assertEqual(failure.exception.code, 2)


class Installation(unittest.TestCase):
    def test_job(self):
        import os
        import plistlib
        import subprocess
        import sys

        label = "com.chemitaro.cache-keeper.cost"
        template = Path(label+".plist.template")
        self.assertTrue(template.is_file())
        job = plistlib.loads(template.read_bytes())
        self.assertEqual(job["Label"], label)
        self.assertNotIn("KeepAlive", job)
        self.assertIs(job["RunAtLoad"], True)
        self.assertEqual(job["StartInterval"], 3600)
        daemon = plistlib.loads(Path("com.chemitaro.cache-keeper.plist.template").read_bytes())
        self.assertEqual(job["ProgramArguments"], daemon["ProgramArguments"][:-1]+["--weekly-cost"])
        readme = Path("README.md").read_text()
        register = readme.split("<!-- cost-install -->\n```sh\n")[1].split("\n```")[0]
        remove = readme.split("<!-- cost-remove -->\n```sh\n")[1].split("\n```")[0]
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home/".config/cache-keeper"
            cfg.mkdir(parents=True)
            (cfg/"config.json").write_text('{"send":false}')
            (home/"python3").symlink_to(sys.executable)
            for name in ("mkdir", "id", "install", "mv", "mktemp"):
                import shutil
                (home/name).symlink_to(shutil.which(name))
            for name, script in [
                ("plutil", 'test "$1" = -lint && test -s "$2"'),
                ("launchctl", '''case "$1" in
                    bootstrap) > "$HOME/${3##*/}.active" ;;
                    print) test -f "$HOME/${2##*/}.plist.active" ;;
                    bootout) /bin/rm "$HOME/${2##*/}.plist.active" ;;
                    *) exit 1 ;;
                esac''')]:
                tool = home/name
                tool.write_text("#!/bin/sh\n"+script)
                tool.chmod(0o700)
            def run(script):
                return subprocess.run(["/bin/sh", "-c", script], env=dict(HOME=tmp, PATH=tmp),
                                      capture_output=True, text=True)
            done = run(register)
            self.assertEqual(done.returncode, 0, done.stderr)
            installed = home/"Library/LaunchAgents"/(label+".plist")
            self.assertEqual(plistlib.loads(installed.read_bytes())["ProgramArguments"][2],
                             str(Path("keeper.py").resolve()))
            self.assertNotEqual(run(register).returncode, 0)
            for file in (cfg/"com.chemitaro.cache-keeper.plist",
                         installed.with_name("com.chemitaro.cache-keeper.plist"),
                         home/"com.chemitaro.cache-keeper.plist.active"):
                file.touch()
            done = run(remove)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertFalse(installed.exists())
            self.assertFalse((home/(label+".plist.active")).exists())
