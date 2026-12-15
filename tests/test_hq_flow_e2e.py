"""천축 흐름 E2E 합성·격리 통합 시험 (flow/v1): python -m unittest tests.test_hq_flow_e2e
지시 → 분해(workplan) → 중앙 실행 엔진(Router) 제출·배정 → 합성 실행 → 독립 검토·승인 → 관제(live_state) → 기억(memory_index) → 보고.
네트워크·실제 모델·비밀값·비용 0. 실행 자원은 합성 함수(실제 GPT·Claude 호출 아님). level = INTEGRATION(격리 통합 시험)."""
import random
import sys
import threading
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ))
from hq_flow import adapters as A  # noqa: E402

try:  # 분해 #320·관제 #321·기억 #315 가 main 에 들어오기 전에는 흐름 시험을 건너뛴다 (고정 HEAD 합친 격리 트리에서 실행)
    from hq_flow.pipeline import Flow, memory_index  # noqa: E402
    import live_state  # noqa: E402  (pipeline 이 dashboard 경로를 넣음)
    DEPS = None
except ImportError as e:  # pragma: no cover
    Flow = memory_index = live_state = None
    DEPS = str(e)
NO_MEM = memory_index is None

ORDER = """천축 통합 시험 지시

1. 알림 묶음
- 알림 중복 묶기 규칙 조사
- 묶음 자동 생성 구현
- 결과 보고

2. 비용 요약
- 기존 비용 집계 분석
- 운영 배포

공통 실행 원칙
- 추가 비용 $0, 유료 API 호출 금지.
"""


class Contract(unittest.TestCase):
    def test_idem_key_is_engine_identifier(self):
        t = {"id": "g1.t2", "kind": "build", "unit": "securities.chart", "actions": [], "writes": ["x"], "text": "a", "grade": "B"}
        k = A.idem_key("o-2026.12.15:01", t)
        self.assertRegex(k, r"^[A-Za-z0-9_-]{1,64}$")
        self.assertEqual(k, A.idem_key("o-2026.12.15:01", dict(t)))
        self.assertNotEqual(k, A.idem_key("o-2026.12.15:01", dict(t, text="b")))

    def test_engine_unit_roundtrip(self):
        for u in ("hq", "securities.chart", "idea.12-selves"):
            self.assertEqual(A.unit_of_engine(A.engine_id(u)), u)
        self.assertEqual(A.engine_id("securities.chart"), "securities_chart")   # 기존 connect.unit_key 와 같은 규칙
        for bad in ("a:b", "A", "a_b", ""):
            with self.assertRaises(A.ContractError):
                A.engine_id(bad)

    def test_unknown_cost_refused(self):
        with self.assertRaises(A.ContractError):
            A.max_cost_micro("UNKNOWN")

    def test_route_task_table(self):
        t = {"kind": "build", "grade": "C", "actions": ["deploy"]}
        self.assertEqual(A.route_task(t), {"kind": "build", "difficulty": 4, "risk": 2, "quality": 2, "sensitivity": 1})
        with self.assertRaises(A.ContractError):
            A.route_task({"kind": "hack", "grade": "C"})


@unittest.skipIf(DEPS, f"선행 PR 미머지: {DEPS}")
class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.f = Flow()

    def tearDown(self):
        self.f.close()

    def run_order(self, text=ORDER, oid="o1"):
        self.f.order(oid, text)
        self.f.run()
        return self.f.report(oid)

    def test_normal_flow_all_stages(self):
        r = self.run_order()
        self.assertEqual(r["counts"], {"DONE": 4, "APPROVAL_REQUIRED": 1})
        res = {t["task"]: t["resource"] for t in r["tasks"]}
        self.assertEqual(res["g1.t3"], "code")           # 보고 = 정형 코드(AI 미호출)
        self.assertEqual(res["g1.t2"], "claude-sub")     # 구현 = 구독 경로
        self.assertNotIn("api-model", res.values())      # 유료 자원 0
        self.assertEqual(r["cost_micro"], 0)
        self.assertTrue(r["audit_ok"])
        self.assertEqual(r["live_missing"], {})
        self.assertEqual(r["live_view"]["approvals"], 2)  # S 업무 + 그 검토
        if NO_MEM:
            self.assertIsNone(r["memory_rows"])            # NOT_RUN 은 0건으로 위장하지 않음
        else:
            self.assertEqual(len(r["memory_rows"]), 5)
            self.assertTrue(all(m["authority"] == "none" for m in r["memory_rows"]))
        self.assertGreater(r["schedule"]["speedup"], 1.0)

    def test_approval_required_never_runs_without_human(self):
        r = self.run_order()
        job = next(t["job"] for t in r["tasks"] if t["task"] == "g2.t2")
        self.assertNotIn(job, [j for j, _ in self.f.executions])

    def test_approve_then_independent_review(self):
        self.run_order()
        self.f.approve("o1", "g2.t2")
        rv = self.f.orders["o1"]["tasks"]["g2.t2"]["review_job"]
        self.f.approve_job(rv)
        self.f.run()
        r = self.f.report("o1")
        row = next(t for t in r["tasks"] if t["task"] == "g2.t2")
        self.assertEqual(row["state"], "DONE", row)
        self.assertNotEqual(self.f.q.explain(row["job"])["resource"], self.f.q.explain(rv)["resource"])
        self.assertEqual(r["live_view"]["approvals"], 0)

    def test_chief_cannot_approve(self):
        self.run_order()
        with self.assertRaises(PermissionError):
            self.f.approve("o1", "g2.t2", signer="chief")

    def test_rejection_cancels_and_is_remembered(self):
        self.run_order()
        self.f.reject("o1", "g2.t2")
        self.f.run()
        r = self.f.report("o1")
        row = next(t for t in r["tasks"] if t["task"] == "g2.t2")
        self.assertEqual(row["state"], "REJECTED")
        live = {(t["task"]): t["state"] for t in r["live_view"]["tasks"]}
        self.assertNotEqual(live["g2.t2"], "APPROVAL_REQUIRED")
        if not NO_MEM:
            self.assertTrue(any(m["task"] == "g2.t2" and "REJECTED" in m["ruling"] for m in r["memory_rows"]))

    def test_partial_failure_stops_dependents_only(self):
        self.f.fail = {"g1.t1": 99}
        r = self.run_order()
        st = {t["task"]: t["state"] for t in r["tasks"]}
        self.assertEqual(st["g1.t1"], "FAILED")
        self.assertNotEqual(st["g1.t2"], "DONE")          # 선행 실패 → 뒤 업무 실행 안 됨
        self.assertEqual(st["g2.t1"], "DONE")             # 다른 목표는 계속
        failed_job = next(t["job"] for t in r["tasks"] if t["task"] == "g1.t1")
        self.assertEqual(sum(1 for j, _ in self.f.executions if j == failed_job), 3)  # 재시도 상한 3

    def test_transient_failure_retries_then_succeeds(self):
        self.f.fail = {"g2.t1": 1}
        r = self.run_order()
        self.assertEqual({t["task"]: t["state"] for t in r["tasks"]}["g2.t1"], "DONE")

    def test_duplicate_order_no_double_execution(self):
        self.run_order()
        jobs = self.f.q.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        execs = len(self.f.executions)
        self.f.order("o1", ORDER)
        self.f.run()
        self.assertEqual(self.f.q.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], jobs)
        self.assertEqual(len(self.f.executions), execs)

    def test_concurrent_workers_no_double_claim(self):
        text = "병렬\n\n" + "\n\n".join(f"{i}. 목표{i}\n- 자료{i} 조사\n- 기능{i} 구현" for i in range(1, 9)) + "\n\n원칙\n- 유료 API 호출 금지.\n"
        self.f.order("oc", text)
        self.f.q.close()
        lock = threading.Lock()
        tick = self.f.tick
        self.f.tick = lambda ms=10: (lock.acquire(), tick(ms), lock.release())
        errors = []

        def work(i):  # 실행기마다 자기 엔진 연결 (SQLite 연결은 스레드 사이 공유 X)
            try:
                q = self.f._open()
                with lock:
                    w = self.f.worker(f"w{i}", q=q)
                self.f.run(q=q, worker=w)
                q.close()
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e))

        ths = [threading.Thread(target=work, args=(i,)) for i in range(3)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertEqual(errors, [])
        self.f.q = self.f._open()
        jobs = [j for j, _ in self.f.executions]
        self.assertEqual(len(jobs), len(set(jobs)))
        r = self.f.report("oc")
        self.assertEqual(r["counts"].get("DONE"), 16, r["counts"])

    def test_restart_mid_execution_fails_closed(self):
        self.f.order("o1", ORDER)
        claim = self.f.q.claim(self.f.worker())          # 한 건 잡은 채 엔진이 죽음
        crashed = claim[0]
        self.f.recover()
        self.f.tick(10 ** 6)                              # 임대 만료
        self.f.recover()
        self.f.run()
        r = self.f.report("o1")
        st = {t["job"]: t["state"] for t in r["tasks"]}
        self.assertEqual(st[crashed], "HOLD_UNCERTAIN")   # 자동 재실행 X
        self.assertIn("HOLD_BUDGET", st.values())         # 불확실 비용 → 부서 예산 동결 (fail closed)
        self.assertEqual(self.f.uncertain(), [crashed])
        self.f.reconcile(crashed)                         # 사람 정산
        self.f.run()
        r = self.f.report("o1")
        st = {t["job"]: t["state"] for t in r["tasks"]}
        self.assertEqual(st[crashed], "HOLD_UNCERTAIN")
        self.assertNotIn("HOLD_BUDGET", st.values())
        children = {j for (j,) in self.f.q.db.execute("SELECT job FROM dependencies WHERE parent=?", (crashed,))}
        self.assertTrue(children)
        for t in r["tasks"]:  # 끊긴 일의 뒤 업무는 QUEUED 가 아니라 선행 보류로 보임 (트윈 G2)
            if t["job"] in children:
                self.assertEqual(t["state"], "HOLD_DEPENDENCY")
        self.assertEqual([j for j, _ in self.f.executions].count(crashed), 0)
        jobs = [j for j, _ in self.f.executions]
        self.assertEqual(len(jobs), len(set(jobs)))

    def test_inactive_unit_refused(self):
        self.f.status["pta"] = "quarantined"
        p = self.f.order("oq", "격리 부서\n\n1. PTA 영상 개선\n- PTA 영상 자막 조사\n\n원칙\n- 유료 API 호출 금지.\n")
        r = self.f.report("oq")
        rows = [t for t in r["tasks"] if t["unit"] == "pta"]
        if rows:  # 배정이 pta 로 갔다면 제출 거부
            self.assertTrue(all(t["job"] is None for t in rows))
        self.assertTrue(p["tasks"])

    def test_unknown_cost_not_submitted(self):
        r = self.f.order("ou", "비용 모름\n\n1. 조사\n- 자료 조사\n")
        rep = self.f.report("ou")
        self.assertTrue(all(t["job"] is None for t in rep["tasks"]))

    def test_paid_only_resource_blocks(self):
        self.f.admin("resource", id="claude-sub", kind="subscription", provider="synthetic", model="claude-sub",
                     capabilities=["analysis", "writing", "coding", "summary"], quality=5, max_risk=3, data_max=2,
                     cost_per_call=0, window_ms=60_000, calls_per_window=10_000, needs_approval=False, approved=False)
        r = self.run_order()
        build = next(t for t in r["tasks"] if t["task"] == "g1.t2")
        self.assertIsNone(build["job"])
        self.assertIn("엔진 거부", build["reason"])

    def test_live_view_converges_under_shuffle_and_dupes(self):
        r = self.run_order()
        _, evs = self.f.live()
        rnd = random.Random(7)
        mixed = evs + rnd.sample(evs, len(evs) // 2)
        rnd.shuffle(mixed)
        ls = live_state.LiveState(units=r["live_view"]["units"][0:0])
        for e in mixed:
            ls.ingest(e)
        v = ls.view(self.f.clock["wall"])
        self.assertEqual(live_state.digest(v), r["live_digest"])

    @unittest.skipIf(NO_MEM, "장기 기억 #315 미머지")
    def test_new_session_handoff_from_memory(self):
        r = self.run_order()
        rows = r["memory_rows"]
        h = memory_index.handoff(rows, ["hq"])
        self.assertEqual(h["authority"], "none")
        self.assertEqual(len(h["current"]), len(rows))
        idx = memory_index.Index({m["id"]: m["subject"] + " " + m["ruling"] for m in rows})
        hit = idx.query("알림 묶음 구현 어떻게 됐어", k=1)
        self.assertEqual(rows[[m["id"] for m in rows].index(hit[0][1])]["task"], "g1.t2")

    @unittest.skipIf(NO_MEM, "장기 기억 #315 미머지")
    def test_secret_in_result_not_written_to_memory(self):
        self.f.order("os", ORDER)
        orig = self.f.execute
        self.f.execute = lambda res, job, p: dict(orig(res, job, p), summary="token ghp_" + "A" * 30)
        self.f.run()
        r = self.f.report("os")
        self.assertTrue(r["memory_refused"])
        self.assertFalse(any("ghp_" in m["ruling"] for m in r["memory_rows"]))

    def test_report_level_cannot_claim_ops(self):
        self.run_order()
        with self.assertRaises(A.ContractError):
            self.f.report("o1", level="OPS_VERIFIED")


@unittest.skipIf(DEPS, f"선행 PR 미머지: {DEPS}")
class IdIntegrity(unittest.TestCase):
    """지시 4번: 업무·부서·승인·실행·비용·관제·기억 기록 연결 대조. 모든 시나리오에서 0건, 일부러 어긋내면 잡는다."""

    def scenarios(self):
        def normal(f):
            f.order("o1", ORDER); f.run()

        def approve(f):
            normal(f); f.approve("o1", "g2.t2"); f.approve_job(f.orders["o1"]["tasks"]["g2.t2"]["review_job"]); f.run()

        def reject(f):
            normal(f); f.reject("o1", "g2.t2"); f.run()

        def fail(f):
            f.fail = {"g1.t1": 99}; normal(f)

        def dup(f):
            normal(f); f.order("o1", ORDER); f.run()

        def crash(f):
            f.order("o1", ORDER); f.q.claim(f.worker()); f.tick(10 ** 6); f.recover(); f.run()
        return {"normal": normal, "approve": approve, "reject": reject, "fail": fail, "dup": dup, "crash": crash}

    def test_clean_in_all_scenarios(self):
        from hq_flow import integrity
        for name, go in self.scenarios().items():
            with self.subTest(name), Flow() as f:
                go(f)
                self.assertEqual(integrity.check(f, "o1"), [], name)

    def test_detects_tampering(self):
        from hq_flow import integrity
        with Flow() as f:
            f.order("o1", ORDER)
            f.run()
            row = f.orders["o1"]["tasks"]["g1.t1"]
            other = f.orders["o1"]["tasks"]["g1.t2"]["job"]
            f.job_task[row["job"]], f.job_task[other] = f.job_task[other], f.job_task[row["job"]]   # 대장 뒤바뀜
            f.decisions.append((f.clock["wall"], other, "approved"))                                 # 없는 승인 주장
            codes = {c for c, _, _ in integrity.check(f, "o1")}
        self.assertIn("I3", codes)
        self.assertIn("I8", codes)


if __name__ == "__main__":
    unittest.main()
