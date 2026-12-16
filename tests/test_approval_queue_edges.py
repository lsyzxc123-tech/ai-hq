"""승인 목록(approval_queue) 경계 시험 — 결함 삽입(뮤테이션)에서 살아남던 경계를 고정한다 (시험만, 소스 변경 없음).
합성 자료만, 네트워크·시계 없음 (now·today 를 넣어 줌).
python -m unittest tests.test_approval_queue_edges"""
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import approval_queue as aq  # noqa: E402

TODAY = date(2026, 12, 15)
NOW = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)  # KST 12-15 12:00
H = "c" * 40


def row(when, task, repo="ai-hq"):
    return f"| {when} | {task} | {repo} | |"


def pr(n, draft=False, head=H):
    return {"repo": "ai-hq", "number": n, "title": "t", "url": "", "opened": "2026-12-14", "draft": draft, "head": head,
            "mergeable_state": "clean"}


def appr(seq, decision, at="2026-12-15T01:00:00Z", target="ai-hq#5"):
    return {"kind": "승인", "actor": "user", "provenance": "chat_cited", "target": target, "seq": seq, "at": at,
            "decision": decision}


class TodoDates(unittest.TestCase):
    def test_date_equal_to_today_is_not_hold(self):
        out = aq.todo_refs(row("2026-12-15", "#7 승인"), TODAY)
        self.assertFalse(out[("ai-hq", 7)]["hold"])  # 오늘 = 대표가 볼 날

    def test_date_after_today_is_hold(self):
        self.assertTrue(aq.todo_refs(row("2026-12-16", "#7 승인"), TODAY)[("ai-hq", 7)]["hold"])

    def test_impossible_date_is_not_hold(self):
        self.assertFalse(aq.todo_refs(row("2026-02-30", "#7 승인"), TODAY)[("ai-hq", 7)]["hold"])

    def test_ceo_line_wins_over_hold_line_in_either_order(self):
        a = row("2099-01-01", "#7 대기")
        b = row("지금", "#7 승인")
        for text in (a + "\n" + b, b + "\n" + a):
            with self.subTest(order=text[:12]):
                got = aq.todo_refs(text, TODAY)[("ai-hq", 7)]
                self.assertFalse(got["hold"])
                self.assertEqual(got["when"], "지금")

    def test_two_hold_lines_keep_first(self):
        text = row("2099-01-01", "#7 a") + "\n" + row("2099-02-01", "#7 b")
        self.assertEqual(aq.todo_refs(text, TODAY)[("ai-hq", 7)]["when"], "2099-01-01")

    def test_ref_for_other_repo_is_not_attached(self):
        out = aq.todo_refs(row("지금", "other#7 승인"), TODAY)
        self.assertNotIn(("ai-hq", 7), out)


class Freezes(unittest.TestCase):
    def test_freeze_ending_today_still_holds(self):
        f = {"items": [{"name": "동결", "until": "2026-12-15", "prs": ["ai-hq#9"]}]}
        self.assertEqual(aq.frozen_prs(f, TODAY), {("ai-hq", 9): "동결"})

    def test_freeze_ended_yesterday_is_gone(self):
        f = {"items": [{"name": "동결", "until": "2026-12-14", "prs": ["ai-hq#9"]}]}
        self.assertEqual(aq.frozen_prs(f, TODAY), {})

    def test_bad_until_date_drops_the_freeze_and_text_scope_is_ignored(self):
        f = {"items": [{"name": "x", "until": "2026-02-30", "prs": ["ai-hq#9"]}, {"name": "글", "scope": "ai-hq#10"}]}
        self.assertEqual(aq.frozen_prs(f, TODAY), {})


class ApprovalOrder(unittest.TestCase):
    def test_equal_order_later_row_wins(self):
        got = aq.approvals([appr(4, "승인"), appr(4, "거절")])
        self.assertEqual(got[("ai-hq", 5)]["decision"], "거절")

    def test_int_seq_beats_missing_seq_even_if_listed_later(self):
        a = appr(3, "승인")
        b = appr(None, "거절", at="2099-01-01T00:00:00Z")
        self.assertEqual(aq.approvals([a, b])[("ai-hq", 5)]["decision"], "승인")
        self.assertEqual(aq.approvals([b, a])[("ai-hq", 5)]["decision"], "승인")

    def test_unverified_user_row_is_advice_not_approval(self):
        r = dict(appr(1, "승인"), provenance="UNVERIFIED")
        self.assertEqual(aq.approvals([r]), {})
        self.assertEqual(aq.advice_only([r]), {("ai-hq", 5)})


class SameSha(unittest.TestCase):
    def test_prefix_rules(self):
        full = "abcdef1" + "0" * 33
        self.assertTrue(aq._same("abcdef1", full))  # 7자 접두 = 같은 HEAD
        self.assertTrue(aq._same(full.upper(), full))
        self.assertFalse(aq._same("abcdef", full))  # 6자 = 너무 짧음
        self.assertFalse(aq._same(full, "abcdef1"))  # 현재 HEAD 가 짧으면 아님
        self.assertFalse(aq._same("abcdef2", full))
        self.assertFalse(aq._same("", full))


class WaitKinds(unittest.TestCase):
    def test_no_go_on_this_head_is_prior(self):
        for verdict in ("HOLD", "NO-GO"):
            with self.subTest(verdict=verdict):
                wk, _ = aq.wait_kind("decide", None, {"verdict": verdict, "sha": H}, None, H)
                self.assertEqual(wk, "prior")

    def test_go_or_other_head_falls_through(self):
        self.assertEqual(aq.wait_kind("decide", None, {"verdict": "GO", "sha": H}, None, H)[0], "ceo")
        self.assertEqual(aq.wait_kind("decide", None, {"verdict": "NO-GO", "sha": "d" * 40}, None, H)[0], "ceo")

    def test_pending_review_marks_sha_mismatch(self):
        wk, why = aq.wait_kind("decide", None, None, {"sha": "d" * 40}, H)
        self.assertEqual(wk, "gpt")
        self.assertIn("재요청", why)
        self.assertNotIn("재요청", aq.wait_kind("decide", None, None, {"sha": H}, H)[1])

    def test_hold_with_external_word_is_external(self):
        self.assertEqual(aq.wait_kind("hold", {"task": "OCI 토큰", "when": "x"}, None, None, H)[0], "external")
        self.assertEqual(aq.wait_kind("hold", {"task": "판정", "when": "x"}, None, None, H)[0], "prior")
        self.assertEqual(aq.wait_kind("hold", None, None, None, H)[0], "prior")


class GateOutcomes(unittest.TestCase):
    """원장 검사 결과에 따른 화면 그룹 (관문 결과는 주입)."""

    def build(self, gate):
        led = [dict(appr(1, "승인"), task="t1", target="ai-hq#5")]
        with mock.patch.object(aq, "gate_check", return_value=gate), mock.patch.object(aq, "_assurance", return_value="UNSIGNED"):
            return {(r["repo"], r["number"]): r for r in aq.build([pr(5)], {}, "", led, now=NOW)["rows"]}[("ai-hq", 5)]

    def test_already_done_counts_as_approved_with_flag(self):
        r = self.build((False, "같은 업무·SHA 가 이미 완료됨 — 중복 실행 막음"))
        self.assertEqual(r["group"], "approved")
        self.assertIn("실행 중·완료 기록", r["flags"])

    def test_running_counts_as_approved(self):
        self.assertEqual(self.build((False, "같은 업무·SHA 가 실행 중 (a1) — 중복 실행 막음"))["group"], "approved")

    def test_other_gate_failure_is_expired(self):
        r = self.build((False, "승인 만료 — 재승인 필요"))
        self.assertEqual(r["group"], "expired")
        self.assertEqual(r["wait"], "ceo")

    def test_gate_error_is_not_approved(self):
        with mock.patch.dict(sys.modules, {"ledger": None}):  # import 실패 → 승인 아님
            ok, why = aq.gate_check([], {"task": "t", "target": "ai-hq#5"}, H, NOW)
        self.assertFalse(ok)
        self.assertIn("원장 검사 오류", why)

    def test_unknown_decision_is_unclassified(self):
        led = [dict(appr(1, "몰라"), target="ai-hq#5")]
        r = aq.build([pr(5)], {}, "", led, now=NOW)["rows"][0]
        self.assertEqual(r["group"], "unclassified")
        self.assertTrue(aq.waiting(r))


class Pages(unittest.TestCase):
    def test_paging_stops_on_short_page_and_fails_closed(self):
        class Out:
            def __init__(self, code, text):
                self.returncode, self.stdout = code, text
        pages = iter([Out(0, "[" + ",".join(["{}"] * 100) + "]"), Out(0, "[{}]")])
        with mock.patch.object(aq.subprocess, "run", side_effect=lambda *a, **k: next(pages)):
            self.assertEqual(len(aq._gh_pages("r")), 101)
        for bad in (Out(1, "[]"), Out(0, "{}")):
            with mock.patch.object(aq.subprocess, "run", return_value=bad):
                with self.assertRaises(RuntimeError):
                    aq._gh_pages("r")
        with mock.patch.object(aq.subprocess, "run", return_value=Out(0, "[" + ",".join(["{}"] * 100) + "]")):
            with self.assertRaises(RuntimeError):  # 10쪽 넘음 = 실패 (빈 목록으로 위장하지 않음)
                aq._gh_pages("r")


if __name__ == "__main__":
    unittest.main()
