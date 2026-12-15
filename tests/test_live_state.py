"""실시간 통합 관제 시제품 합성 시험 (운영 연결 없음, 비용 0)."""
import http.client
import itertools
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import live_sim  # noqa: E402
import live_sources  # noqa: E402
import live_state as L  # noqa: E402
from live_server import LiveServer  # noqa: E402

UNITS = ["securities", "pta", "hq"]


def script(src="s1"):
    """한 출처가 내는 일감 하나의 전체 일생 (사건 순서 고정)."""
    s = live_sim.Source(src, "pta")
    s.emit("task_start", 1000, task="render", actor="claude")
    s.emit("task_progress", 2000, task="render", actor="claude", pct=40)
    s.emit("approval_request", 3000, task="render", actor="claude", ref="ap1", expires=0, detail="업로드 승인")
    s.emit("approval_resolve", 4000, task="render", ref="ap1", decision="approved")
    s.emit("task_progress", 5000, task="render", pct=80)
    s.emit("task_end", 6000, task="render", result="ok", detail="끝")
    return s


def fill(events, **kw):
    st = L.LiveState(UNITS, **kw)
    for e in events:
        st.ingest(e)
    return st


def row(view, unit, task):
    return next(t for t in view["tasks"] if t["unit"] == unit and t["task"] == task)


class Reducer(unittest.TestCase):
    def test_lifecycle_states(self):
        log = script().log
        expect = ["RUNNING", "RUNNING", "APPROVAL_REQUIRED", "RUNNING", "RUNNING", "PASS"]
        for n, want in enumerate(expect, 1):
            v = fill(log[:n]).view(6500)
            self.assertEqual(row(v, "pta", "render")["state"], want, n)

    def test_reject_expire_fail_cancel(self):
        s = live_sim.Source("s", "pta")
        s.emit("task_start", 1, task="a"); s.emit("approval_request", 2, task="a", ref="x", expires=0)
        s.emit("approval_resolve", 3, task="a", ref="x", decision="rejected")
        s.emit("task_start", 1, task="b"); s.emit("task_end", 2, task="b", result="fail", detail="x")
        s.emit("task_start", 1, task="c"); s.emit("task_end", 2, task="c", result="cancelled")
        v = fill(s.log).view(10)
        self.assertEqual([row(v, "pta", k)["state"] for k in "abc"], ["HOLD", "FAIL", "NOT_RUN"])

    def test_approval_deadline_passes_view_time_only(self):
        s = live_sim.Source("s", "pta")
        s.emit("task_start", 1, task="a"); s.emit("approval_request", 2, task="a", ref="x", expires=5000)
        st = fill(s.log)
        self.assertEqual(row(st.view(4000), "pta", "a")["state"], "APPROVAL_REQUIRED")
        self.assertEqual(row(st.view(6000), "pta", "a")["state"], "HOLD")
        self.assertEqual(st.view(4000)["approvals"], 1)

    def test_unit_priority_and_empty_unit(self):
        s = live_sim.Source("s", "pta")
        s.emit("task_start", 1, task="a"); s.emit("task_start", 1, task="b")
        s.emit("task_end", 2, task="b", result="fail")
        s.emit("fault", 3, unit="hq", detail="디스크 가득")
        v = fill(s.log).view(5)
        u = {x["unit"]: x for x in v["units"]}
        self.assertEqual(u["pta"]["state"], "FAIL")
        self.assertEqual(u["hq"]["state"], "FAIL"); self.assertEqual(u["hq"]["faults"], ["디스크 가득"])
        self.assertEqual(u["securities"]["state"], "NOT_RUN")
        s.emit("fault_clear", 6, unit="hq", detail="디스크 가득")
        self.assertEqual({x["unit"]: x["state"] for x in fill(s.log).view(7)["units"]}["hq"], "NOT_RUN")

    def test_rerun_after_end_starts_fresh(self):
        s = live_sim.Source("s", "pta")
        s.emit("task_start", 1, task="a"); s.emit("task_end", 2, task="a", result="fail")
        s.emit("task_start", 3, task="a")
        self.assertEqual(row(fill(s.log).view(4), "pta", "a")["state"], "RUNNING")

    def test_text_is_data_and_bounded(self):
        s = live_sim.Source("s", "pta")
        s.emit("task_start", 1, task="a", detail="<script>alert(1)</script>" + "x" * 500)
        v = fill(s.log).view(2)
        self.assertLessEqual(len(row(v, "pta", "a")["detail"]), L.MAX_TEXT)

    def test_rejects_bad_events(self):
        st = L.LiveState(UNITS)
        bad = [None, {}, {"kind": "nope", "seq": 0, "at": 0, "src": "a", "unit": "u"},
               {"kind": "task_start", "seq": -1, "at": 0, "src": "a", "unit": "u", "task": "t"},
               {"kind": "task_start", "seq": True, "at": 0, "src": "a", "unit": "u", "task": "t"},
               {"kind": "task_start", "seq": 0, "at": 0, "src": "a", "unit": "u"},
               {"kind": "task_end", "seq": 0, "at": 0, "src": "a", "unit": "u", "task": "t", "result": "?"},
               {"kind": "approval_resolve", "seq": 0, "at": 0, "src": "a", "unit": "u", "task": "t", "ref": "r", "decision": "yes"},
               {"kind": "task_progress", "seq": 0, "at": 0, "src": "a", "unit": "u", "task": "t", "pct": 101}]
        for b in bad:
            with self.assertRaises(L.Rejected, msg=b):
                st.ingest(b)
        self.assertEqual(st.rev, 0)


class Convergence(unittest.TestCase):
    def test_any_order_and_duplicates_same_view(self):
        log = script("a").log + [dict(e, src="b", unit="hq") for e in script("b").log]
        want = fill(log).view(7000)
        want = {k: v for k, v in want.items() if k != "rev"}
        for seed in range(200):
            r = random.Random(seed)
            ev = log + r.sample(log, r.randint(0, len(log)))
            r.shuffle(ev)
            got = fill(ev).view(7000)
            self.assertEqual({k: v for k, v in got.items() if k != "rev"} | {"epoch": want["epoch"]}, want | {"epoch": want["epoch"]}, seed)

    def test_duplicate_returns_false_and_rev_stable(self):
        st = L.LiveState(UNITS)
        e = script().log[0]
        self.assertTrue(st.ingest(e)); self.assertFalse(st.ingest(dict(e)))
        self.assertEqual(st.rev, 1)


class Staleness(unittest.TestCase):
    def test_running_goes_unknown_without_signal(self):
        s = live_sim.Source("s", "pta"); s.emit("task_start", 0, task="a")
        st = fill(s.log, task_ttl=1000, src_ttl=10**9)
        self.assertEqual(row(st.view(900), "pta", "a")["state"], "RUNNING")
        r = row(st.view(1500), "pta", "a")
        self.assertEqual((r["state"], r["detail"]), ("UNKNOWN", "신호 없음"))

    def test_heartbeat_keeps_running(self):
        s = live_sim.Source("s", "pta"); s.emit("task_start", 0, task="a"); s.emit("heartbeat", 1400)
        st = fill(s.log, task_ttl=1000, src_ttl=10**9)
        self.assertEqual(row(st.view(2000), "pta", "a")["state"], "RUNNING")

    def test_lost_source_marks_running_unknown_but_keeps_finished(self):
        s = live_sim.Source("s", "pta"); s.emit("task_start", 0, task="a"); s.emit("task_start", 0, task="b")
        s.emit("task_end", 1, task="b", result="ok")
        st = fill(s.log, task_ttl=10**9, src_ttl=1000)
        v = st.view(5000)
        self.assertEqual(v["sources"][0]["state"], "LOST")
        self.assertEqual(row(v, "pta", "a")["state"], "UNKNOWN")
        self.assertEqual(row(v, "pta", "b")["state"], "PASS")
        self.assertTrue({u["unit"]: u for u in v["units"]}["pta"]["stale"])

    def test_lost_source_never_looks_healthy(self):
        s = live_sim.Source("s", "pta"); s.emit("task_start", 0, task="a"); s.emit("task_end", 1, task="a", result="ok")
        s.emit("task_start", 0, task="b", unit="hq"); s.emit("task_end", 1, task="b", unit="hq", result="fail")
        st = fill(s.log, task_ttl=10**9, src_ttl=1000)
        for now, want in ((500, "PASS"), (5000, "UNKNOWN")):
            u = {x["unit"]: x["state"] for x in st.view(now)["units"]}
            self.assertEqual(u["pta"], want, now)
        self.assertEqual({x["unit"]: x["state"] for x in st.view(5000)["units"]}["hq"], "FAIL")   # 나쁜 소식은 가리지 않음
        self.assertEqual({x["unit"]: x["state"] for x in st.view(5000)["units"]}["securities"], "NOT_RUN")  # 출처 없는 부서는 정상 아님(미실행)

    def test_view_is_pure_in_now(self):
        st = fill(script().log)
        self.assertEqual(st.view(9000), st.view(9000))


class GapsAndBackfill(unittest.TestCase):
    def test_gap_visible_then_filled(self):
        src = script()
        st = fill([src.log[0], src.log[2], src.log[5]])
        self.assertEqual(st.missing(), {"s1": [1, 3, 4]})
        self.assertEqual(st.view(7000)["missing"], 3)
        col = live_sim.Collector(st, [src])
        self.assertEqual(col.backfill(), 3)
        self.assertEqual(st.missing(), {})
        self.assertEqual(row(st.view(7000), "pta", "render")["state"], "PASS")

    def test_tail_loss_found_by_next_heartbeat(self):
        src = script(); src.emit("heartbeat", 9000)
        st = fill([src.log[0], src.log[1], src.log[6]])          # 3~5 번이 끝 쪽에서 사라짐
        self.assertEqual(st.missing(), {"s1": [2, 3, 4, 5]})
        live_sim.Collector(st, [src]).backfill()
        self.assertEqual(st.missing(), {})

    def test_unrecoverable_gap_stays_visible(self):
        src = script()
        st = fill([src.log[0], src.log[2]])
        src.log[1] = None                                          # 원본에서도 사라짐
        class S(live_sim.Source):
            def read(self, seqs): return [dict(self.log[s]) for s in seqs if self.log[s]]
            def read_after(self, seq): return [dict(e) for e in self.log if e and e["seq"] > seq]
        s2 = S("s1", "pta"); s2.log = src.log
        live_sim.Collector(st, [s2]).backfill()
        self.assertEqual(st.missing(), {"s1": [1]})


class LossyChannelEndToEnd(unittest.TestCase):
    """나쁜 길(유실·중복·뒤섞임·지연) 뒤에도 화면 지문 == 정답 지문, 그리고 도중에는 틀림을 숨기지 않는다."""

    def run_case(self, seed):
        srcs = [live_sim.Source("queue", "hq"), live_sim.Source("actions", "pta")]
        ch = live_sim.Channel(seed, drop=0.3, dup=0.2, shuffle=True, delay=50)
        st = L.LiveState(UNITS, task_ttl=10**9, src_ttl=10**9)
        col = live_sim.Collector(st, srcs)
        truth = L.LiveState(UNITS, task_ttl=10**9, src_ttl=10**9)
        r = random.Random(seed)
        diverged = False
        for step in range(60):
            now = 1000 + step * 100
            s = r.choice(srcs)
            kind = r.choice(["task_start", "task_progress", "task_end", "heartbeat", "approval_request"])
            kw = {"task": "t%d" % r.randint(0, 3), "actor": "claude"}
            if kind == "task_progress": kw["pct"] = r.randint(0, 100)
            if kind == "task_end": kw["result"] = r.choice(["ok", "fail"])
            if kind == "approval_request": kw.update(ref="ap%d" % step, expires=0)
            if kind == "heartbeat": kw = {}
            ev = s.emit(kind, now, **kw)
            truth.ingest(ev); ch.send(ev, now)
            col.receive(ch.deliver(now))
            if L.digest(st.view(now)) != L.digest(truth.view(now)):
                diverged = True
                tail = any(st._max.get(x.src, -1) < len(x.log) - 1 for x in srcs)  # 끝 쪽 유실은 다음 박동 전까진 못 봄(한계)
                self.assertTrue(st.view(now)["missing"] > 0 or ch.pending or tail,   # 어긋나면 누락·지연·끝 유실로 설명돼야 함
                                "설명 없는 불일치 seed=%d step=%d" % (seed, step))
        col.receive(ch.deliver(10**9)); col.backfill()
        end = 10**6
        self.assertEqual(L.digest(st.view(end)), L.digest(truth.view(end)), seed)
        return diverged

    def test_converges_and_divergence_is_flagged(self):
        flags = [self.run_case(s) for s in range(40)]
        self.assertTrue(any(flags), "시험이 아무 어긋남도 못 만듦 — 시험이 약함")

    def test_disconnect_then_recover(self):
        srcs = [live_sim.Source("queue", "hq")]
        ch = live_sim.Channel(1); st = L.LiveState(UNITS, task_ttl=10**9, src_ttl=500)
        col = live_sim.Collector(st, srcs)
        ev = srcs[0].emit("task_start", 0, task="j"); ch.send(ev, 0); col.receive(ch.deliver(0))
        ch.up = False
        for t in (100, 200, 300):
            ch.send(srcs[0].emit("heartbeat", t), t)             # 끊긴 동안 유실
        self.assertEqual(row(st.view(2000), "hq", "j")["state"], "UNKNOWN")      # 끊김을 RUNNING 으로 두지 않음
        ch.up = True
        ch.send(srcs[0].emit("task_end", 2100, task="j", result="ok"), 2100); col.receive(ch.deliver(2100)); col.backfill()
        self.assertEqual(row(st.view(2200), "hq", "j")["state"], "PASS")
        self.assertEqual(st.missing(), {})


class Adapters(unittest.TestCase):
    def test_queue_events_from_real_queue_read_only(self):
        from hq_core.queue import Queue
        with tempfile.TemporaryDirectory() as d:
            now = [10]
            q = Queue(d, clock=lambda: now[0], allow_unregistered=True)
            try:
                j1 = q.submit("k1", {"value": 1}); j2 = q.submit("k2", {"value": 2})
                now[0] = 20
                c = q.claim("w")
                q.act(c, "complete", 1)
                src = Path(d) / "synthetic-queue.sqlite3"
                self.assertIsNotNone(src, list(Path(d).iterdir()))
                evs = live_sources.queue_events(src, "queue", "hq")
            finally:
                q.close()
            self.assertTrue(evs)
            st = fill(evs)
            self.assertEqual(st.missing(), {})
            states = {t["task"]: t["state"] for t in st.view(10**6)["tasks"]}
            self.assertTrue(states, evs)
            self.assertTrue(set(states.values()) <= set(L.STATES))
            # payload 는 읽지 않는다
            self.assertNotIn("value", json.dumps(evs))
            # 읽기 전용: 같은 파일에 쓰려 하면 실패
            import sqlite3
            ro = sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("DELETE FROM events")
            ro.close()

    def test_missing_db_is_empty_not_invented(self):
        self.assertEqual(live_sources.queue_events("/nonexistent/x.db", "q", "hq"), [])

    def test_status_rows_to_events(self):
        rows = [{"unit": "pta", "at_kst": "2026-12-15 20:00", "state": "정상", "blocked": "없음", "done": "렌더"},
                {"unit": "hq", "at_kst": "2026-12-15 20:05", "state": "막힘", "blocked": "토큰", "done": "x"},
                {"unit": "swing", "at_kst": "", "state": "보고 없음", "blocked": "", "done": ""}]
        st = fill(live_sources.status_events(rows), src_ttl=10**13)
        u = {x["unit"]: x["state"] for x in st.view(2 * 10**12)["units"]}
        self.assertEqual((u["pta"], u["hq"]), ("PASS", "FAIL"))
        old = {x["unit"]: x["state"] for x in fill(live_sources.status_events(rows)).view(2 * 10**12)["units"]}
        self.assertEqual((old["pta"], old["hq"]), ("UNKNOWN", "FAIL"))      # 출처가 조용하면 완료여도 '정상'으로 두지 않음(장애는 그대로)
        self.assertNotIn("swing", u)


class Server(unittest.TestCase):
    def setUp(self):
        self.src = script()
        self.st = fill(self.src.log, task_ttl=10**9, src_ttl=10**9)
        self.srv = LiveServer(self.st, [self.src], clock=lambda: 7000, tick=0.1).start()
        self.addCleanup(self.srv.close)

    def get(self, path, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        c.request(method, path); r = c.getresponse(); b = r.read(); c.close()
        return r, b

    def test_view_digest_matches_truth(self):
        _, b = self.get("/api/view"); view = json.loads(b)
        _, t = self.get("/api/truth")
        self.assertEqual(view["digest"], json.loads(t)["digest"])
        self.assertEqual(view["digest"], L.digest(view))

    def test_read_only_and_local(self):
        for m in ("POST", "PUT", "DELETE", "PATCH"):
            self.assertEqual(self.get("/api/view", m)[0].status, 405)
        self.assertEqual(self.get("/nope")[0].status, 404)
        self.assertEqual(self.srv.httpd.server_address[0], "127.0.0.1")
        r, _ = self.get("/")
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))

    def test_truth_hidden_without_truth_sources(self):
        srv = LiveServer(self.st, None, clock=lambda: 7000).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", srv.port); c.request("GET", "/api/truth")
            self.assertEqual(c.getresponse().status, 404)
        finally:
            srv.close()

    def test_stream_pushes_changes_without_reconnect(self):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        c.request("GET", "/api/stream"); r = c.getresponse()
        def next_view():
            data = None
            while True:
                line = r.fp.readline().decode()
                if line.startswith("data: "): data = json.loads(line[6:])
                if line == "\n" and data: return data
        first = next_view()
        self.st.ingest(self.src.emit("task_start", 7100, task="new", actor="gpt"))
        for _ in range(5):
            v = next_view()
            if any(t["task"] == "new" for t in v["tasks"]): break
        else:
            self.fail("새 사건이 같은 연결로 안 옴")
        self.assertGreater(v["rev"], first["rev"])
        c.close()

    def test_no_external_urls_in_page(self):
        import re
        html = (Path(__file__).resolve().parent.parent / "dashboard" / "live_proto.html").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"(?:src|href)=[\"']https?://|url\(https?://|@import", html), [])


if __name__ == "__main__":
    unittest.main()
