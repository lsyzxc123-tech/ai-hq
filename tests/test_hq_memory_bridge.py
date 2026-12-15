"""memory_bridge 합성+실데이터 시험 (HQ_INBOX 있으면 실제 결정 기록·보고서·KNOWN_ISSUES 사용, 없으면 합성만)."""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hq_core import memory_index as mi  # noqa: E402
from hq_core.memory_bridge import MemoryBridge, export, flow_memory_row, parse_known_issues  # noqa: E402


def dec(i, subject, ruling, **kw):
    return dict({"id": i, "at": "2026-12-12T00:00:00Z", "source_msg": "cmsg_" + i, "subject": subject,
                 "ruling": ruling, "scope": "", "excluded": "", "conditions": ""}, **kw)


class Synth(unittest.TestCase):
    def setUp(self):
        self.rows = [dec("D-20261212-01", "PTA 승인 SHA 불일치", "승인 SHA 와 머지 SHA 가 달라 승인 무효 처리"),
                     dec("D-20261212-02", "예약 cron 지연", "예약 누락 조사 결과 GitHub 쪽 지연", bind={"repo": "r", "pr": 1, "head_sha": "abc1234", "expires_at": 9}),
                     dec("D-20261212-03", "정정: 01 철회", "01 결정 철회", correction_of=["D-20261212-01"])]
        self.b = MemoryBridge(self.rows, [("rep-a", "서버 10.0.3.14 접속 실패 원인은 방화벽")], ["| 2026-12-06 | 승인 SHA 가 달라 머지가 막힘 | 영향 | 상태 | |"])

    def test_discarded_decision_not_searchable(self):
        ctx = self.b.plan_context("승인 SHA 와 머지 SHA 가 달라짐")
        self.assertNotIn("dec:D-20261212-01", [d["id"] for d in ctx["decisions"]])
        self.assertTrue(ctx["failures"])

    def test_unbound_flagged_bound_not(self):
        ctx = self.b.plan_context("예약 cron 누락 조사 지연")
        d = {x["id"]: x for x in ctx["decisions"]}
        self.assertTrue(d["dec:D-20261212-02"]["bound"])
        self.assertEqual(ctx["authority"], "none")

    def test_report_text_redacted_in_index_and_output(self):
        ctx = self.b.plan_context("서버 접속 실패 방화벽", k=3)
        self.assertTrue(ctx["reports"])
        self.assertNotIn("10.0.3.14", " ".join(self.b.docs.values()))
        self.assertEqual(self.b.all_output_clean(ctx), [])

    def test_handoff_current_only_and_clean(self):
        p = self.b.handoff_packet(["PTA", "예약"])
        self.assertNotIn("D-20261212-01", [c["id"] for c in p["current"]])
        self.assertIn("D-20261212-01", p["superseded"])
        self.assertEqual(self.b.all_output_clean(p), [])

    def test_unrelated_task_gets_nothing(self):
        ctx = self.b.plan_context("완전히 무관한 요리 레시피")
        self.assertFalse(ctx["decisions"] or ctx["failures"] or ctx["reports"])


class NewSessionHandoff(unittest.TestCase):
    """세션 A 가 쓴 줄만 가지고 세션 B 가 이어받는다 (메모리 객체 공유 없음)."""

    def rows(self):
        mk = lambda t, st, at, reason="": flow_memory_row("o-9", {"task": t, "unit": "securities", "state": st, "reason": reason}, at)
        return [mk("t1", "DONE", "2026-12-15T01:00:00Z"), mk("t2", "HOLD_UNCERTAIN", "2026-12-15T02:00:00Z", "실행 중 연결 끊김"),
                mk("t3", "REVIEW_FAILED", "2026-12-15T02:10:00Z"), mk("t4", "CANCELLED", "2026-12-15T02:20:00Z"),
                mk("t3", "DONE", "2026-12-15T03:00:00Z", "재검토 통과")]

    def test_holds_survive_and_resolved_ones_drop(self):
        rows = json.loads(json.dumps(self.rows()))          # 직렬화 왕복 = 다른 세션
        p = MemoryBridge(rows).handoff_packet(["securities"])
        holds = {h["task"] for h in p["open_holds"]}
        self.assertEqual(holds, {"t2"})                      # t3 는 나중에 DONE → 열린 보류 아님
        self.assertEqual(p["open_holds"][0]["state_text"], "결과 불확실(사람 정산 필요)")

    def test_cancelled_and_done_are_current_records_not_holds(self):
        p = MemoryBridge(self.rows()).handoff_packet(["securities"])
        ids = {c["id"] for c in p["current"]}
        self.assertIn("F-o-9-t4", ids)
        self.assertNotIn("t4", {h["task"] for h in p["open_holds"]})

    def test_handoff_has_no_extra_keys_and_is_clean(self):
        b = MemoryBridge(self.rows())
        p = b.handoff_packet(["securities"])
        self.assertEqual(b.all_output_clean(p), [])
        self.assertEqual(p["authority"], "none")


class Export(unittest.TestCase):
    def test_unknown_keys_dropped_nested(self):
        v = {"authority": "none", "secret_extra": 1, "decisions": [{"id": "a", "score": 1, "subject": "s", "bound": True, "actor": "x", "source_doc": "y"}]}
        o = export(v, "plan_context")
        self.assertNotIn("secret_extra", o)
        self.assertEqual(set(o["decisions"][0]), {"id", "score", "subject", "bound"})
        with self.assertRaises(ValueError):
            export(v, "nope")

    def test_real_shapes_only_allowed_keys(self):
        b = MemoryBridge([dec("D-20261212-02", "예약 지연", "예약 누락 조사", source_doc="내부 문서 원문", actor="x")])
        ctx = b.plan_context("예약 누락 조사 지연", floor=0.0)
        self.assertLessEqual(set(ctx), {"authority", "data_only", "decisions", "failures", "reports", "lessons", "needs_human_review", "lessons_guidance_only"})
        self.assertNotIn("내부 문서 원문", str(ctx) + str(b.handoff_packet(["예약"])))


class FlowRows(unittest.TestCase):
    def test_row_shape_and_redaction(self):
        r = flow_memory_row("o-1", {"task": "t1", "unit": "securities", "state": "FAILED", "reason": "서버 10.0.3.14 연결 실패"}, "2026-12-15T00:00:00Z")
        self.assertEqual(r["id"], "F-o-1-t1")
        self.assertEqual((r["source"], r["level"]), ("flow", "SYNTHETIC"))
        self.assertNotIn("10.0.3.14", r["ruling"])
        self.assertTrue(r["ruling"].startswith("실패"))

    def test_all_flow_states_recorded_and_human_flags(self):
        for st in ("DONE", "FAILED", "REJECTED", "BLOCKED", "APPROVAL_REQUIRED", "CANCELLED", "HOLD_BUDGET", "HOLD_UNCERTAIN", "NOT_SUBMITTED", "REVIEW_FAILED", "HOLD_DEPENDENCY"):
            r = flow_memory_row("o", {"task": "t", "state": st}, "t")
            self.assertIsNotNone(r, st)
            self.assertEqual(r["needs_human"], st in ("HOLD_UNCERTAIN", "REVIEW_FAILED", "HOLD_BUDGET"), st)

    def test_blocked_secret_and_unknown_state(self):
        self.assertIsNone(flow_memory_row("o", {"task": "t", "state": "DONE", "reason": "키 " + "ab" * 32}, "t"))
        self.assertIsNone(flow_memory_row("o", {"task": "t", "state": "WHAT"}, "t"))
        with self.assertRaises(ValueError):
            flow_memory_row("o", {"task": "t", "state": "DONE"}, "t", level="PROD")

    def test_rejection_row_is_retrievable_and_current(self):
        r = flow_memory_row("o-2", {"task": "t9", "unit": "pta", "state": "REJECTED", "title": "업로드 승인", "reason": "사람이 거절"}, "2026-12-15T00:00:00Z")
        b = MemoryBridge([r])
        ctx = b.plan_context("업로드 승인 거절", floor=0.0)
        self.assertEqual([d["id"] for d in ctx["decisions"]], ["dec:F-o-2-t9"])
        self.assertEqual(ctx["needs_human_review"], ["dec:F-o-2-t9"])    # bind 없음 → 근거 불가


@unittest.skipUnless(os.environ.get("HQ_INBOX"), "HQ_INBOX 없음")
class Real(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        inbox = Path(os.environ["HQ_INBOX"])
        cls.rows = [json.loads(l) for l in (inbox / "decisions" / "2026-12.jsonl").read_text("utf-8").splitlines() if l.strip()]
        reps = [(p.name, p.read_text("utf-8", "replace")) for p in sorted((inbox / "reports").glob("*.md"))[-40:]]
        ki = Path(__file__).resolve().parents[1] / "docs" / "KNOWN_ISSUES.md"
        cls.b = MemoryBridge(cls.rows, reps, parse_known_issues(ki.read_text("utf-8")))

    def test_handoff_never_serves_superseded_as_current(self):
        st = mi.decision_states(self.rows)
        bad = 0
        for r in self.rows:
            for w in str(r["subject"]).replace(":", " ").split()[:3]:
                p = self.b.handoff_packet([w])
                bad += sum(1 for c in p["current"] if st[c["id"]] != "CURRENT")
        self.assertEqual(bad, 0)

    def test_all_outputs_clean(self):
        dirty = []
        for r in self.rows:
            ctx = self.b.plan_context(str(r["subject"]))
            if self.b.all_output_clean(ctx):
                dirty.append(r["id"])
        self.assertEqual(dirty, [])

    def test_subject_recall_not_circular(self):
        """제목은 색인에서 빼고(본문 칸만 색인) 제목으로 질의 — 현재 결정이 상위 5 안에 들어오는 비율."""
        cur = [r for r in self.rows if mi.decision_states(self.rows)[r["id"]] == "CURRENT"]
        hit = sum(1 for r in cur if "dec:" + r["id"] in [d["id"] for d in self.b.plan_context(str(r["subject"]), k=5, floor=0.0)["decisions"]])
        print("subject recall@5 = %d/%d" % (hit, len(cur)))
        self.assertGreaterEqual(hit / len(cur), 0.5)


if __name__ == "__main__":
    unittest.main()
