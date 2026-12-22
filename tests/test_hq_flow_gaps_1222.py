"""흐름(flow/v1) 무작위 장애 소크(12-22 야간)에서 찾은 결함 4건 재발 방지: python -m unittest tests.test_hq_flow_gaps_1222
격리·합성·네트워크 0·비용 0. 각 시험은 수정 전 pipeline.py 에서 실패함을 확인했다."""
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ))
from hq_flow import adapters as A  # noqa: E402
from tests.test_hq_flow_e2e import DEPS, ORDER, Flow  # noqa: E402


@unittest.skipIf(DEPS, f"흐름 의존 모듈 미머지: {DEPS}")
class FlowGaps1222(unittest.TestCase):
    def setUp(self):
        self.f = Flow()

    def tearDown(self):
        self.f.close()

    def test_long_order_ids_do_not_share_engine_jobs(self):
        """앞 20자가 같은 지시 id 둘 → 두 번째가 첫 지시의 일감을 이어받아 실행 누락(키 자름). 이제 거부."""
        self.f.order("o20261222000000a001", ORDER)  # 운영 지시 id 모양(19자)은 그대로 받음
        with self.assertRaises(A.ContractError):
            self.f.order("dash-order-2026-12-22-0002", ORDER)
        with self.assertRaises(A.ContractError):
            self.f.order("o.1", ORDER)  # 구분자만 다른 id('o:1')와 같은 키가 됨

    def test_same_id_different_text_refused(self):
        """같은 id 로 내용을 바꿔 다시 넣으면 옛 일감이 DONE 으로 남고 새 내용은 조용히 실행 안 됨 → 거부."""
        self.f.order("o1", ORDER)
        self.f.run()
        with self.assertRaises(A.ContractError):
            self.f.order("o1", ORDER.replace("알림 중복 묶기 규칙 조사", "알림 우선순위 규칙 조사"))
        self.f.order("o1", ORDER)  # 같은 내용 재접수는 멱등 그대로

    def test_run_survives_circuit_cooldown(self):
        """자원 회로 차단(60초) 대기에서 실행기 박동(30초 수명)이 끊겨 run 이 일을 남긴 채 끝나던 결함."""
        self.f.fail = {"claude-sub": 3}  # 연속 3번 실패 → 회로 열림
        self.f.order("o1", ORDER)
        self.f.run()
        counts = self.f.report("o1")["counts"]
        self.assertNotIn("RETRY_WAIT", counts)
        self.assertNotIn("QUEUED", counts)
        self.assertEqual(counts.get("DONE"), 4, counts)

    def test_review_awaiting_approval_is_not_failure(self):
        """S 업무를 승인했는데 그 독립 검토가 승인 대기면 보고가 REVIEW_FAILED·승인 대기 0건이던 결함."""
        self.f.order("o1", ORDER)
        self.f.run()
        self.f.approve("o1", "g2.t2")
        self.f.run()
        r = self.f.report("o1")
        row = next(t for t in r["tasks"] if t["task"] == "g2.t2")
        self.assertEqual(row["state"], "APPROVAL_REQUIRED", row)
        self.assertIn("g2.t2", r["approvals_pending"])
        self.assertEqual(r["live_view"]["approvals"], 1)  # 관제와 보고가 같은 수

    def test_never_ran_failure_names_parent(self):
        """선행 실패로 엔진이 옮긴 실패는 '실행 안 됨'으로, 실행해서 실패한 것과 구별."""
        self.f.fail = {"g1.t1": 99}
        self.f.order("o1", ORDER)
        self.f.run()
        rows = {t["task"]: t for t in self.f.report("o1")["tasks"]}
        self.assertEqual(rows["g1.t2"]["state"], "FAILED")
        self.assertIn("실행 안 됨", rows["g1.t2"]["reason"])
        self.assertNotIn("실행 안 됨", rows["g1.t1"]["reason"])


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(DEPS, f"흐름 의존 모듈 미머지: {DEPS}")
class LiveTasksMerged(unittest.TestCase):
    """관제 화면 한 업무 = 한 줄 (본 업무 + '/검토'). 검토가 실패·대기면 본 업무가 PASS 로 보이지 않음."""

    def setUp(self):
        self.f = Flow()

    def tearDown(self):
        self.f.close()

    def rows(self):
        r = self.f.report("o1")
        return r, {t["task"]: t for t in r["live_tasks"]}

    def test_one_row_per_task(self):
        self.f.order("o1", ORDER)
        self.f.run()
        r, lt = self.rows()
        self.assertFalse(any(k.endswith("/검토") for k in lt))
        self.assertEqual(set(lt), {t["task"] for t in r["tasks"] if t["job"]})
        self.assertEqual(lt["g1.t1"]["state"], "PASS")

    def test_review_failure_not_shown_as_pass(self):
        self.f.fail = {"g2.t2/review": 99}
        self.f.order("o1", ORDER)
        self.f.run()
        self.f.approve("o1", "g2.t2")
        self.f.approve_job(self.f.orders["o1"]["tasks"]["g2.t2"]["review_job"])
        self.f.run()
        r, lt = self.rows()
        row = next(t for t in r["tasks"] if t["task"] == "g2.t2")
        self.assertEqual(row["state"], "REVIEW_FAILED")
        raw = {t["task"]: t["state"] for t in r["live_view"]["tasks"]}
        self.assertEqual(raw["g2.t2"], "PASS")                 # 원본 사건 줄은 그대로
        self.assertEqual(lt["g2.t2"]["state"], "FAIL")          # 합친 줄은 보고와 같은 결론
        self.assertIn("독립 검토 실패", lt["g2.t2"]["detail"])

    def test_review_awaiting_approval_shown(self):
        self.f.order("o1", ORDER)
        self.f.run()
        self.f.approve("o1", "g2.t2")
        self.f.run()
        _, lt = self.rows()
        self.assertEqual(lt["g2.t2"]["state"], "APPROVAL_REQUIRED")
