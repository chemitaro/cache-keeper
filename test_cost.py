import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import keeper as k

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
