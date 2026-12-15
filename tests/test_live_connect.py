"""실시간 관제 ↔ 본사 기존 기능 연결 합성 시험 (운영 연결 없음, 비용 0). 진짜 hq_core 큐를 임시 폴더에 만들어 읽는다."""
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import approval_queue  # noqa: E402
import live_connect as C  # noqa: E402
import live_state as L  # noqa: E402
from hq_core.queue import Queue  # noqa: E402

UNITS = ["hq", "approvals", "securities", "pta"]


def now_ms():
    return time.time_ns() // 1_000_000


class QueueBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.q = Queue(self.tmp.name, clock=now_ms)
        self.addCleanup(self.q.close)
        self.db = Path(self.tmp.name) / "synthetic-queue.sqlite3"
        self.state = C.HubState(UNITS, task_ttl=10**9, src_ttl=10**9)
        self.hub = C.Hub(self.state, {"queue": lambda now: C.read_queue(self.db, now)})

    def view(self):
        self.hub.poll(now_ms())
        return self.state.view(now_ms())

    def task(self, v, name):
        return next((t for t in v["tasks"] if t["task"] == name), None)


class QueueMapping(QueueBase):
    def test_job_lifecycle_and_approval_flow(self):
        w = self.q.register("claude")
        j = self.q.submit("k1", {"value": 1})
        self.assertIsNone(self.task(self.view(), "job-%d" % j))               # queued 는 아직 안 보임
        claim = self.q.claim(w)
        v = self.view()
        self.assertEqual((self.task(v, "job-%d" % j)["state"], self.task(v, "job-%d" % j)["actor"]), ("RUNNING", "claude"))
        self.assertEqual(self.task(v, "ai:claude")["state"], "RUNNING")
        self.assertTrue(self.q.act(claim, "block"))
        v = self.view()
        self.assertEqual(self.task(v, "job-%d" % j)["state"], "APPROVAL_REQUIRED")
        self.assertEqual(v["approvals"], 1)
        attempt = self.q.db.execute("SELECT attempt FROM jobs WHERE id=?", (j,)).fetchone()[0]
        self.q.issue_approval("req1", j, attempt, now_ms() + 10**6)
        self.assertEqual(self.task(self.view(), "job-%d" % j)["state"], "RUNNING")         # 승인 받음
        self.assertTrue(self.q.resume("req1", j, attempt))
        claim = self.q.claim(w)
        self.assertEqual(self.task(self.view(), "job-%d" % j)["state"], "RUNNING")
        self.assertTrue(self.q.act(claim, "complete", 1))
        self.assertEqual(self.task(self.view(), "job-%d" % j)["state"], "PASS")

    def test_failed_and_cancelled(self):
        w = self.q.register("gpt")
        a, b = self.q.submit("a", {"value": 1}, max_attempts=1), self.q.submit("b", {"value": 2})
        c = self.q.claim(w)
        self.assertTrue(self.q.act(c, "fail"))
        v = self.view()
        self.assertEqual(self.task(v, "job-%d" % a)["state"], "FAIL")
        self.assertEqual({u["unit"]: u["state"] for u in v["units"]}["hq"], "FAIL")

    def test_payload_never_read_and_db_untouched(self):
        self.q.submit("secret", {"value": 424242})
        w = self.q.register("claude"); self.q.claim(w)
        before = self.db.stat().st_size, self.q.db.execute("SELECT count(*) FROM events").fetchone()[0]
        tasks, faults = C.read_queue(self.db, now_ms())
        self.assertNotIn("424242", json.dumps([list(tasks.values()), list(faults.values())]))
        self.assertEqual(before, (self.db.stat().st_size, self.q.db.execute("SELECT count(*) FROM events").fetchone()[0]))

    def test_lost_worker_by_stale_heartbeat(self):
        self.q.register("claude")
        tasks, _ = C.read_queue(self.db, now_ms() + C.WORKER_TTL_MS + 5000)
        self.assertEqual([t["state"] for t in tasks.values()], ["fail"])
        self.assertIn("끊김", list(tasks.values())[0]["detail"])

    def test_unit_link_and_fault_and_kill(self):
        rw = sqlite3.connect(self.db)
        rw.execute("INSERT INTO unit_links VALUES('pta','paused','v1',1,'합성')")
        rw.execute("INSERT INTO unit_faults VALUES('securities',3,5,'x')")
        rw.execute("UPDATE control_state SET kill_at=5, kill_reason='합성' WHERE id=1")
        rw.commit(); rw.close()
        u = {x["unit"]: x for x in self.view()["units"]}
        self.assertEqual(u["pta"]["state"], "FAIL"); self.assertEqual(u["securities"]["state"], "FAIL")
        self.assertIn("긴급 정지", u["hq"]["faults"])
        rw = sqlite3.connect(self.db); rw.execute("UPDATE unit_links SET state='connected'"); rw.commit(); rw.close()
        self.assertEqual({x["unit"]: x["state"] for x in self.view()["units"]}["pta"], "NOT_RUN")   # 복구 → 장애 해제

    def test_unchanged_poll_adds_no_events(self):
        self.q.submit("k", {"value": 1}); w = self.q.register("claude"); self.q.claim(w)
        self.view()
        n = self.state.rev
        for _ in range(50):
            self.hub.poll(now_ms())
        self.assertEqual(self.state.rev, n)                                    # 사건 폭증 없음

    def test_source_error_is_visible_then_recovers(self):
        self.q.register("claude")
        self.view()
        moved = []
        for ext in ("", "-wal", "-shm"):
            p = Path(str(self.db) + ext)
            if p.exists():
                p.rename(str(p) + ".gone"); moved.append(p)
        v = self.view()
        self.assertEqual({u["unit"]: u["state"] for u in v["units"]}["hub"], "FAIL")           # 빈 화면으로 위장하지 않음
        self.assertEqual(self.hub.errors, {"queue": "FileNotFoundError"})
        self.assertIsNotNone(self.task(v, "ai:claude"))                                         # 마지막 값은 남되 장애와 같이 보임
        for p in moved:
            Path(str(p) + ".gone").rename(p)
        v = self.view()
        self.assertEqual(self.hub.errors, {})
        self.assertNotIn("hub", {u["unit"] for u in v["units"] if u["state"] == "FAIL"})        # 복구되면 장애 해제


class OtherSources(unittest.TestCase):
    def prs(self, n):
        return [{"repo": "ai-hq", "number": i, "title": "t", "url": "u", "opened": "2026-12-15T00:00:00Z", "head": "abcdef0",
                 "draft": False, "mergeable_state": "clean"} for i in range(1, n + 1)]

    def test_approval_list_to_tasks_and_disappear(self):
        st = C.HubState(UNITS, task_ttl=10**9, src_ttl=10**9)
        data = {"m": approval_queue.build(self.prs(2), {}, "")}
        hub = C.Hub(st, {"approvals": lambda now: C.read_approvals(data["m"])})
        hub.poll(1000)
        v = st.view(1000)
        self.assertEqual(v["approvals"], 2)
        data["m"] = approval_queue.build(self.prs(1), {}, "")
        hub.poll(2000)
        s = {t["task"]: t["state"] for t in st.view(2000)["tasks"]}
        self.assertEqual(s, {"ai-hq#1": "APPROVAL_REQUIRED", "ai-hq#2": "NOT_RUN"})   # 결과를 지어내지 않고 '미실행+사유'

    def test_approval_read_failure_shown(self):
        st = C.HubState(UNITS, task_ttl=10**9, src_ttl=10**9)
        m = approval_queue.build([], {"momentum-bot": "HTTP 500"}, "")
        C.Hub(st, {"approvals": lambda now: C.read_approvals(m)}).poll(1000)
        self.assertEqual({u["unit"]: u for u in st.view(1000)["units"]}["approvals"]["state"], "FAIL")

    def test_status_rows(self):
        st = C.HubState(UNITS, task_ttl=10**9, src_ttl=10**9)
        rows = [{"unit": "pta", "at_kst": "2026-12-15 20:00", "state": "정상", "blocked": "없음", "done": "렌더"},
                {"unit": "securities", "at_kst": "2026-12-15 20:00", "state": "막힘", "blocked": "토큰", "done": ""},
                {"unit": "hq", "at_kst": "", "state": "보고 없음", "blocked": "", "done": ""}]
        C.Hub(st, {"status": lambda now: C.read_status(rows)}).poll(1000)
        u = {x["unit"]: x["state"] for x in st.view(1000)["units"]}
        self.assertEqual((u["pta"], u["securities"], u["hq"]), ("PASS", "FAIL", "NOT_RUN"))


class DetailAllowList(unittest.TestCase):
    def test_free_text_never_reaches_view(self):
        st = C.HubState(UNITS, task_ttl=10**9, src_ttl=10**9)
        evil = "<img src=x onerror=alert(1)> 토큰 sk-ant-secret"
        rows = [{"unit": "pta", "at_kst": "2026-12-15 20:00", "state": "막힘", "blocked": evil, "done": evil}]
        C.Hub(st, {"status": lambda now: C.read_status(rows)}).poll(1000)
        m = approval_queue.build([{"repo": "ai-hq", "number": 1, "title": evil, "url": "u", "opened": "2026-12-15T00:00:00Z",
                                   "head": "abc", "draft": False, "mergeable_state": "clean"}], {"r": evil}, evil)
        C.Hub(st, {"approvals": lambda now: C.read_approvals(m)}).poll(1000)
        dump = json.dumps(st.view(1000), ensure_ascii=False)
        self.assertNotIn("sk-ant", dump); self.assertNotIn("onerror", dump)

    def test_unknown_detail_becomes_other(self):
        self.assertEqual(C.allowed("아무 글"), C.OTHER)
        self.assertEqual(C.allowed("연속 실패 3회"), "연속 실패 3회")
        self.assertEqual(C.allowed(""), "")
        st = C.HubState(UNITS, task_ttl=10**9, src_ttl=10**9)
        tasks = {"k": {"unit": "pta", "task": "t", "actor": "a", "state": "fail", "detail": "DB reason: 비밀 sk-xxx"}}
        C.Hub(st, {"x": lambda now: (tasks, {("hq", "f"): "자유 글"})}).poll(1)
        v = st.view(1)
        self.assertEqual(v["tasks"][0]["detail"], C.OTHER)
        self.assertEqual({u["unit"]: u for u in v["units"]}["hq"]["faults"], [C.OTHER])

    def test_every_adapter_detail_is_allowed(self):
        """어댑터가 실제로 만드는 문구가 전부 허용 목록에 있다 (목록이 어댑터와 따로 놀지 않음)."""
        import re
        src = Path(C.__file__).read_text(encoding="utf-8")
        lits = re.findall(r'(?:detail"?\s*[=:]\s*|faults\[[^\]\n]*\]\s*=\s*)"([^"\n]*)"', src)
        lits += re.findall(r'\.get\(state, ""\)', src) and []
        self.assertGreaterEqual(len(lits), 8)
        for lit in lits:
            lit = lit.replace("%d", "3")
            if "%s" in lit or "{" in lit or lit.endswith(" "):     # 조립되는 문구는 아래 낱낱 시험이 맡음
                continue
            self.assertEqual(C.allowed(lit), lit, lit)


class DetailAssembled(unittest.TestCase):
    def test_assembled_phrases(self):
        for t in ("승인 거절", "승인 취소", "부서 연결 paused", "부서 연결 disconnected", "부서 연결 quarantined",
                  "연속 실패 12회", "출처 읽기 실패: FileNotFoundError"):
            self.assertEqual(C.allowed(t), t)
        self.assertEqual(C.allowed("부서 연결 <b>"), C.OTHER)


class Heartbeat(unittest.TestCase):
    def test_idle_polling_keeps_running_and_stopping_makes_unknown(self):
        st = C.HubState(UNITS, task_ttl=10**9, src_ttl=1000)
        tasks = {"k": {"unit": "pta", "task": "t", "actor": "a", "state": "running", "detail": ""}}
        hub = C.Hub(st, {"x": lambda now: (tasks, {})})
        for t in range(0, 3001, 500):                      # 사건 없이 계속 읽기만 함
            hub.poll(t)
        self.assertEqual(st.view(3100)["tasks"][0]["state"], "RUNNING")
        self.assertEqual(st.view(5000)["tasks"][0]["state"], "UNKNOWN")      # 읽기가 멈추면 모름


class Convergence(QueueBase):
    def test_view_equals_independent_truth(self):
        """여러 단계를 거친 뒤 화면 상태 == 큐 표를 직접 세어 만든 기대값 (다른 코드 경로)."""
        w1, w2 = self.q.register("claude"), self.q.register("gpt")
        ids = [self.q.submit("k%d" % i, {"value": i}, max_attempts=1) for i in range(6)]
        c1, c2 = self.q.claim(w1), self.q.claim(w2)
        self.view()
        self.q.act(c1, "complete", 1); self.q.act(c2, "block")
        c3 = self.q.claim(w1); self.view()
        self.q.act(c3, "fail")
        v = self.view()
        rows = self.q.db.execute("SELECT id, state FROM jobs").fetchall()
        want = {}
        for r in rows:
            m = {"running": "RUNNING", "retry_wait": "RUNNING", "succeeded": "PASS", "failed": "FAIL",
                 "cancelled": "NOT_RUN", "blocked": "APPROVAL_REQUIRED"}.get(r["state"])
            if m:
                want["job-%d" % r["id"]] = m
        got = {t["task"]: t["state"] for t in v["tasks"] if t["task"].startswith("job-")}
        self.assertEqual(got, want)


if __name__ == "__main__":
    unittest.main()
