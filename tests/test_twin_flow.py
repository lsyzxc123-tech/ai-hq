"""디지털 트윈 2차: hq_flow 지시를 트윈 장애 주입(서버 정지·429·비상 정지) 위에서 돌리는 격리 시험.

python -m unittest tests.test_twin_flow
- 흐름 부품(분해·키·라우팅 5칸·제출·승인·보고)은 hq_flow 그대로, 실행 부분만 hq_twin.flow_bridge.FaultRunner.
- 네트워크·실제 모델·비밀값·비용 0. 결과 수준 = 합성(INTEGRATION, 격리 트리).
- hq_flow(#329)가 main 에 없으면 흐름 시험은 건너뛴다(선행 PR 미머지). 고정 HEAD 를 합친 격리 트리에서 돌린다.
- 현재 동작 중 고쳐야 할 것(끊긴 일 뒤 선행 대기 표시, 429 재시도 소진, 비상 정지 중 임대 상실)은 고정하지 않는다:
  불변식과 지표만 검사하고, 발견은 보고서에 둔다.
"""
import socket
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ))

try:
    from hq_twin.flow_bridge import FaultRunner, FlowFaults, blast_radius, guarded_flow, invariants, run_order
    from hq_twin.twin import Fault, NetworkBlocked
    from hq_flow import adapters as A
    DEPS = None
except ImportError as e:  # pragma: no cover
    DEPS = str(e)

S, M = 1_000, 60_000
COST = "\n공통 실행 원칙\n- 추가 비용 $0, 유료 API 호출 금지.\n"
# 부서 3곳(차트·실적·본사), 부서마다 선행이 있는 업무 묶음
ORDER = """트윈 흐름 시험

1. 차트 AI 신호 점검
- 차트 신호 조사
- 차트 점검 구현
- 차트 결과 보고

2. 실적 AI 정리
- 실적 발표 분석
- 실적 요약 보고

3. 알림 묶음
- 알림 규칙 조사
- 결과 보고
""" + COST
# 승인 필요 업무(운영 배포) 포함
ORDER_APPROVAL = """트윈 승인 시험

1. 비용 요약
- 기존 비용 집계 분석
- 운영 배포
""" + COST
FOLLOW_UP = "추가\n1. 차트 AI 추가 점검\n- 차트 지표 조사\n" + COST


def bad(inv):
    return {k: v["detail"] for k, v in inv.items() if not v["ok"]}


@unittest.skipIf(DEPS, f"선행 PR 미머지(hq_flow): {DEPS}")
class FlowOnTwin(unittest.TestCase):
    def test_normal_all_done_zero_blast(self):
        r = run_order("o1", ORDER, FlowFaults())
        self.assertEqual(bad(r["invariants"]), {})
        self.assertEqual(r["report"]["counts"], {"DONE": 7})
        self.assertEqual(r["blast"]["lost_leases"], 0)
        self.assertEqual(r["report"]["cost_micro"], 0)

    def test_server_down_blast_radius(self):
        r = run_order("o1", ORDER, FlowFaults(faults=[Fault(15 * S, "server_down", 5 * M, None, "")]))
        self.assertEqual(bad(r["invariants"]), {})
        b = r["blast"]
        dropped = r["metrics"]["dropped_running"]
        self.assertGreater(dropped, 0)
        self.assertEqual(b["lost_leases"], dropped)                  # 돌던 일마다 끊김 1건
        self.assertEqual(r["report"]["counts"].get("HOLD_UNCERTAIN"), dropped)
        self.assertEqual(b["units_per_lost_lease"], 1.0)             # 끊김 1건 = 그 부서 1곳 동결
        self.assertEqual(sorted(b["frozen_units"]), sorted(b["lost_units"]))
        self.assertEqual(b["innocent_units_held"], [])               # 다른 부서로 번짐 0
        self.assertEqual(len(r["uncertain"]), dropped)               # 사람 정산 대상
        # 끊긴 일 뒤 업무는 '대기 중(QUEUED)'이 아니라 HOLD_DEPENDENCY 로 보고 (#329 _final_state, 트윈 G2)
        held_dep = sum(b["held_dependency_by_unit"].values())
        self.assertEqual(r["report"]["counts"].get("HOLD_DEPENDENCY", 0), held_dep)
        self.assertNotIn("QUEUED", r["report"]["counts"])

    def test_frozen_unit_holds_new_order_until_reconcile(self):
        with guarded_flow() as (f, net):
            f.order("o1", ORDER)
            r1 = FaultRunner(f, FlowFaults(faults=[Fault(15 * S, "server_down", 5 * M, None, "")]))
            r1.run()
            jobs = f.q.db.execute("SELECT count(*) FROM jobs").fetchone()[0]
            f.order("o1", ORDER)                                     # 같은 지시 재접수 = 일 안 늘어남(멱등)
            self.assertEqual(f.q.db.execute("SELECT count(*) FROM jobs").fetchone()[0], jobs)
            f.order("o2", FOLLOW_UP)                                 # 동결된 차트 부서에 새 일
            r2 = FaultRunner(f, FlowFaults())
            r2.run()
            self.assertEqual(f.report("o2")["counts"], {"HOLD_BUDGET": 1})
            self.assertEqual(blast_radius(f)["held_budget_by_unit"], {A.engine_id("securities.chart"): 1})
            for job in f.uncertain():
                f.reconcile(job, 0)                                  # 사람 정산 → 동결 해제
            r3 = FaultRunner(f, FlowFaults())
            r3.run()
            self.assertEqual(f.report("o2")["counts"], {"DONE": 1})
            rep = f.report("o1")
            self.assertEqual(rep["counts"].get("DONE", 0), 0)        # 끊긴 일은 자동 재실행 0
            self.assertEqual(blast_radius(f)["frozen_units"], [])
            inv = invariants(f, rep, net, (), r1.outcomes + r2.outcomes + r3.outcomes)
            self.assertEqual(bad(inv), {})
            f.reject("o1", "g1.t1")                                  # 사람이 끊긴 일을 거절 → 뒤 업무 정리
            states = {t["task"]: t["state"] for t in f.report("o1")["tasks"]}
            self.assertEqual((states["g1.t1"], states["g1.t2"], states["g1.t3"]), ("REJECTED", "CANCELLED", "CANCELLED"))

    def test_quota_429_no_success_in_window_no_paid(self):
        win = 10 * M
        with guarded_flow() as (f, net):
            f.order("o1", ORDER)
            run = FaultRunner(f, FlowFaults(faults=[Fault(0, "quota_429", win, "claude-sub", "")]))
            run.run()
            rep = f.report("o1")
            self.assertEqual(bad(invariants(f, rep, net, (), run.outcomes)), {})
            self.assertGreater(run.m["injected_failures"], 0)
            res = {j: r for j, r in f.executions}
            ok_in_window = [j for j, st, t in run.outcomes if st == "ok" and t < win and res[j] == "claude-sub"]
            self.assertEqual(ok_in_window, [])
            self.assertFalse(any(r == "api-model" for _, r in f.executions))

    def test_kill_idle_holds_all_work_until_release(self):
        r = run_order("o1", ORDER, FlowFaults(faults=[Fault(5 * S, "kill", 10 * M, None, "")]))
        self.assertEqual(bad(r["invariants"]), {})
        self.assertGreaterEqual(r["first_ok_s"], 10 * 60)            # 비상 정지 동안 성공 0
        self.assertEqual(r["report"]["counts"], {"DONE": 7})

    def test_kill_while_running_counts_blast(self):
        r = run_order("o1", ORDER, FlowFaults(faults=[Fault(25 * S, "kill", 10 * M, None, "")]))
        self.assertEqual(bad(r["invariants"]), {})
        b = r["blast"]
        self.assertEqual(b["lost_leases"], r["metrics"]["renew_lost"])   # 정지 중 갱신 거절 = 끊김
        self.assertEqual(b["innocent_units_held"], [])

    def test_approval_required_never_runs_unapproved_under_faults(self):
        faults = FlowFaults(faults=[Fault(15 * S, "server_down", 2 * M, None, ""),
                                    Fault(0, "quota_429", 3 * M, "claude-sub", "")])
        r = run_order("o1", ORDER_APPROVAL, faults)
        self.assertEqual(bad(r["invariants"]), {})
        self.assertIn("APPROVAL_REQUIRED", r["report"]["counts"])
        r2 = run_order("o1", ORDER_APPROVAL, FlowFaults(), approve=("g1.t2",))
        self.assertEqual(bad(r2["invariants"]), {})
        # 본 업무 승인은 끝남. S 업무의 독립 검토 승인이 남았으면 보고는 '검토 실패'가 아니라 그 승인 대기로 보인다(12-22 수정).
        row = next(t for t in r2["report"]["tasks"] if t["task"] == "g1.t2")
        self.assertNotEqual(row["state"], "REVIEW_FAILED")
        if row["state"] == "APPROVAL_REQUIRED":
            self.assertEqual(row["reason"], "독립 검토 사람 승인 대기")

    def test_network_zero_is_measured_not_assumed(self):
        """네트워크 0 은 계측: 흐름 전체를 socket 차단 아래서 돌리고 시도 횟수를 센다. 차단기가 실제로 잡는지도 같이 본다."""
        with guarded_flow() as (f, net):
            f.order("o1", ORDER)
            run = FaultRunner(f, FlowFaults(faults=[Fault(15 * S, "server_down", 2 * M, None, "")]))
            run.run()
            rep = f.report("o1")
            self.assertEqual(net["attempts"], 0)
            self.assertTrue(invariants(f, rep, net, (), run.outcomes)["FINV-6 네트워크 시도 0"]["ok"])
            with self.assertRaises(NetworkBlocked):                  # 같은 차단 아래 연결 시도 = 막히고 1로 셈
                socket.create_connection(("127.0.0.1", 9))
            self.assertEqual(net["attempts"], 1)
            self.assertFalse(invariants(f, rep, net, (), run.outcomes)["FINV-6 네트워크 시도 0"]["ok"])
        self.assertIsNot(socket.socket.connect, None)


if __name__ == "__main__":
    unittest.main()
