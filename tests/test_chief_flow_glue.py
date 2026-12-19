"""비서실장 흐름 → 지시 연결 시험 (합성·격리): python -m unittest tests.test_chief_flow_glue
흐름 보고(flow/v1) → 지시 상태(orders.apply_flow_report) · 산출물 근거 0 은 완료 아님 · 부서 거절은 재시도 안 함 ·
회신 못 한 지시 드러내기(orders.reply_gaps) · 같은 글 중복 의심 표시(orders_view). 가짜 id·임시 폴더만, 네트워크·비용 0."""
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
for p in (HQ, HQ / "dashboard"):
    sys.path.insert(0, str(p))
import orders  # noqa: E402
import orders_view  # noqa: E402

try:
    from hq_flow.pipeline import Flow  # noqa: E402
    DEPS = None
except ImportError as e:  # pragma: no cover
    Flow, DEPS = None, str(e)

OID = "o20261218000000g001"
ORDER = """합성 지시

1. 알림 묶음
- 알림 중복 묶기 규칙 조사
- 묶음 자동 생성 구현
- 결과 보고

공통 실행 원칙
- 추가 비용 $0, 유료 API 호출 금지.
"""


def rep(*states, oid=OID):
    return {"schema": "flow/v1", "order_id": oid,
            "tasks": [{"task": f"g1.t{i + 1}", "state": s, "reason": "합성 사유"} for i, s in enumerate(states)]}


class Outcome(unittest.TestCase):
    def test_mapping_priority(self):
        self.assertEqual(orders.flow_outcome(rep("DONE", "DONE"))[0], "완료")
        self.assertEqual(orders.flow_outcome(rep("DONE", "APPROVAL_REQUIRED"))[0], "승인 필요")
        self.assertEqual(orders.flow_outcome(rep("DONE", "FAILED", "APPROVAL_REQUIRED"))[0], "막힘")
        self.assertEqual(orders.flow_outcome(rep("FAILED", "REJECTED"))[0], "막힘")
        self.assertIn("거절", orders.flow_outcome(rep("DONE", "REJECTED"))[1])
        self.assertIn("일부 성공 1/2", orders.flow_outcome(rep("DONE", "REVIEW_FAILED"))[1])
        self.assertEqual(orders.flow_outcome(rep())[0], "막힘")

    def test_in_flight_and_bad_shape(self):
        self.assertIsNone(orders.flow_outcome(rep("DONE", "QUEUED")))  # 진행 중 = 그대로
        for bad in (None, {"schema": "x", "tasks": []}, {"schema": "flow/v1", "tasks": [1]}):
            with self.assertRaises(orders.OrderError):
                orders.flow_outcome(bad)


class Apply(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "orders.jsonl"
        orders.add(OID, "합성", path=self.p)
        orders.set_state(OID, "처리 중", path=self.p)

    def tearDown(self):
        self.tmp.cleanup()

    def state(self):
        return {o["id"]: o for o in orders.current(self.p)}[OID]

    def test_rejected_flow_blocks_order(self):  # 지난밤 발견 4: 거절이 지시에 안 돌아오던 것
        self.assertEqual(orders.apply_flow_report(OID, rep("DONE", "REJECTED"), self.p), "막힘")
        self.assertIn("승인 거절", self.state()["answer"])

    def test_other_order_report_refused(self):  # 다른 지시 결과로 완료 방지
        with self.assertRaises(orders.OrderError):
            orders.apply_flow_report(OID, rep("DONE", oid="o20261218000000g002"), self.p)
        self.assertEqual(self.state()["status"], "처리 중")

    def test_in_flight_keeps_running(self):
        self.assertIsNone(orders.apply_flow_report(OID, rep("RUNNING"), self.p))
        self.assertEqual(self.state()["status"], "처리 중")


def issue(n, oid_at="2026-12-18T00:00:00Z", state="open"):
    return {"number": n, "title": "[지시] 합성", "body": "합성", "state": state, "created_at": oid_at,
            "user": {"login": orders.OWNER, "type": "User"}, "author_association": "OWNER", "labels": [{"name": orders.ISSUE_LABEL}]}


class Gaps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "orders.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, oid, n):
        orders._append({"id": oid, "at": "2026-12-18T00:00:00Z", "status": "대기", "text": "합성", "answer": "",
                        "source": orders.ISSUE_SOURCE, "issue": n}, self.p)
        orders.set_state(oid, "처리 중", path=self.p)
        orders.set_state(oid, "완료", orders.format_answer("합성", "없음", "없음"), path=self.p)

    def test_closed_without_reply_and_mismatch(self):
        a = orders.issue_order_id(issue(9101))
        self.put(a, 9101)
        b = "o20261218000001g" + orders._b36(9103, 3)
        self.put(b, 9102)  # issue 칸 ≠ id 끝 번호
        its = [issue(9101, state="closed"), issue(9102, "2026-12-18T00:00:02Z")]
        gaps = orders.reply_gaps(its, {9101: []}, self.p)
        self.assertEqual({(g["id"], g["why"]) for g in gaps}, {(a, "issue_closed"), (b, "issue_mismatch")})

    def test_replied_closed_issue_is_not_gap(self):
        a = orders.issue_order_id(issue(9101))
        self.put(a, 9101)
        c = [{"user": {"login": orders.OWNER}, "body": f"**완료** · `{a}`\n\n답"}]
        self.assertEqual(orders.reply_gaps([issue(9101, state="closed")], {9101: c}, self.p), [])
        self.assertEqual(orders.reply_gaps([issue(9101, state="closed")], {}, self.p), [])  # 댓글 못 읽음 = 모름


class DupFlag(unittest.TestCase):
    def test_same_text_flagged_not_blocked(self):
        rows = [{"id": "o20261218000000g001", "at": "a", "text": "같은  글", "status": "대기"},
                {"id": "o20261218000005g002", "at": "b", "text": "같은 글", "status": "대기"},
                {"id": "o20261218000009g003", "at": "c", "text": "다른 글", "status": "대기"}]
        items = {i["id"]: i for i in orders_view.build(rows, [])}
        self.assertIn("dup_suspect", items["o20261218000000g001"]["flags"])
        self.assertNotIn("dup_suspect", items["o20261218000009g003"]["flags"])


@unittest.skipIf(DEPS, f"흐름 모듈 없음: {DEPS}")
class FlowGates(unittest.TestCase):
    def run_with(self, out):
        with Flow(executor=lambda f, res, job: dict(out)) as f:
            f.order(OID, ORDER)
            f.run()
            return f, f.report(OID), list(f.executions)

    def test_success_without_evidence_is_not_done(self):
        _, r, _ = self.run_with({"status": "ok", "summary": "합성", "evidence": []})
        self.assertNotIn("DONE", r["counts"])
        self.assertIn("REVIEW_FAILED", r["counts"])
        self.assertEqual(orders.flow_outcome(r)[0], "막힘")

    def test_report_rows_carry_evidence(self):
        _, r, _ = self.run_with({"status": "ok", "summary": "합성", "evidence": ["ai-hq#9001"]})
        self.assertTrue(all(t["evidence"] == ["ai-hq#9001"] for t in r["tasks"]))
        self.assertEqual(orders.flow_outcome(r)[0], "완료")

    def test_refusal_not_retried(self):
        _, r, ex = self.run_with({"status": "fail", "summary": "frozen: 합성", "evidence": [], "retry": False})
        first = [j for j, _ in ex]
        self.assertEqual(len(first), len(set(first)))  # 같은 일감 두 번 실행 0
        _, r2, ex2 = self.run_with({"status": "fail", "summary": "handler_error", "evidence": []})
        self.assertGreater(len(ex2), len({j for j, _ in ex2}))  # 일반 실패는 기존대로 재시도


if __name__ == "__main__":
    unittest.main()
