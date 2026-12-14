"""화면 결정 버튼 → [결정] 이슈 → 요청 카드(효력 0) 시험. 네트워크·GitHub 없음. python -m unittest tests.test_decisions_web"""
import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import decisions_web as dw  # noqa: E402
import ledgergate  # noqa: E402

H1, H2 = "a" * 40, "b" * 40
NOW = datetime(2026, 12, 14, 1, 0, 0, tzinfo=timezone.utc)
RID = "o20261214000000abcd"


def issue(n, decision="승인", repo="ai-hq", num=262, head=H1, at="2026-12-14T00:00:00Z", rid=RID, login="lsyzxc123-tech",
          assoc="OWNER", state="open", title=None, body=None, **extra):
    return {"number": n, "state": state, "created_at": at, "user": {"login": login, "type": "User"}, "author_association": assoc,
            "title": title or f"[결정] {repo}#{num} {decision}",
            "body": body or f"결정: {decision}\n저장소: {repo}\nPR: {num}\nhead: {head or '-'}\n\n요청 id: {rid}", **extra}


def pr(head=H1, state="open", merged=False):
    return lambda repo, number: {"head": head, "state": state, "merged": merged}


def run(issues, info=None, now=NOW):
    return dw.cards(issues, now=now, repos={"ai-hq", "chart-ai"}, pr_info=info or pr())


class FetchPages(unittest.TestCase):
    """보관함 열린 이슈는 쪽을 넘겨 끝까지 읽는다. 읽기 실패·10쪽 초과면 아무것도 안 함(조용히 놓치지 않음)."""
    def _patch(self, fake):
        import issue_reply
        old = issue_reply.gh
        issue_reply.gh = fake
        self.addCleanup(setattr, issue_reply, "gh", old)

    def test_reads_second_page(self):
        calls = []

        def fake(args, payload=None):
            calls.append(args[-1])
            n = int(args[-1].rsplit("page=", 1)[1])
            return [{"number": n * 1000 + i} for i in range(100 if n == 1 else 3)]
        self._patch(fake)
        self.assertEqual(len(dw.fetch_issues()), 103)
        self.assertEqual(len(calls), 2)

    def test_second_page_failure_returns_no_partial(self):
        import issue_reply

        def fake(args, payload=None):
            if args[-1].endswith("page=2"):
                raise issue_reply.ReplyError("x")
            return [{"number": i} for i in range(100)]
        self._patch(fake)
        with self.assertRaises(SystemExit):
            dw.fetch_issues()

    def test_ten_full_pages_stops(self):
        self._patch(lambda args, payload=None: [{"number": 1}] * 100)
        with self.assertRaises(SystemExit):
            dw.fetch_issues()

    def test_non_list_response_stops(self):
        self._patch(lambda args, payload=None: {"message": "bad"})
        with self.assertRaises(SystemExit):
            dw.fetch_issues()

    def test_gh_timeout_and_bad_json_become_reply_error(self):
        import issue_reply
        import subprocess
        from unittest import mock
        with mock.patch.object(issue_reply.subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 60)):
            with self.assertRaises(issue_reply.ReplyError):
                issue_reply.gh(["-X", "GET", "x"])
        bad = mock.Mock(returncode=0, stdout="<html>")
        with mock.patch.object(issue_reply.subprocess, "run", return_value=bad):
            with self.assertRaises(issue_reply.ReplyError):
                issue_reply.gh(["-X", "GET", "x"])

    def test_failure_does_nothing(self):
        import issue_reply

        def fake(args, payload=None):
            raise issue_reply.ReplyError("x")
        self._patch(fake)
        with self.assertRaises(SystemExit):
            dw.fetch_issues()


class Cards(unittest.TestCase):
    def test_valid_request_is_request_only_with_72h_expiry(self):
        c = run([issue(90)])[0]
        self.assertEqual((c["state"], c["decision"], c["head"], c["expires"]), ("REQUEST_ONLY", "승인", H1, "2026-12-17T00:00:00Z"))
        self.assertIn("효력 없음", c["reply"])
        self.assertIn("채팅 결정 카드", c["reply"])

    def test_card_never_counts_as_ledger_approval(self):
        c = run([issue(90)])[0]
        row = {"id": "x", "subject": f"{c['repo']} #{c['number']}", "ruling": "승인", "scope": c["head"], "source_doc": "",
               "source_msg": "", "actor": "사이트"}
        ok, _ = ledgergate.ledger_gate("ai-hq", "262", H1, "S", decisions=[row, c])
        self.assertFalse(ok)  # 사용자 원문 메시지(cmsg_)·사용자 행위자 줄이 아니면 승인 아님

    def test_module_has_no_write_or_merge_path(self):
        src = (HQ / "dashboard" / "decisions_web.py").read_text(encoding="utf-8")
        code = re.sub(r'""".*?"""', "", src, count=1, flags=re.S)
        for bad in ("decisions.csv", "expiry", "csv", ".write(", "write_text", "open(", "/merge", "workflow", "dispatch", "ledger.py", "-X\", \"POST", "-X\", \"PUT"):
            self.assertNotIn(bad, code.replace("ledgergate.py", ""), bad)

    def test_reject_and_hold_cards_even_if_pr_changed_but_marked(self):
        for dec in ("거절", "보류"):
            c = run([issue(91, dec, rid="o20261214000001abcd")], info=pr(H2))[0]
            self.assertEqual(c["state"], "REQUEST_ONLY")
            self.assertIn("바뀜", c["why"])

    def test_approve_request_refused_when_pr_changed_expired_closed_unreadable(self):
        self.assertEqual(run([issue(90)], info=pr(H2))[0]["state"], "REJECTED")
        self.assertEqual(run([issue(90, at="2026-12-10T00:00:00Z")])[0]["state"], "EXPIRED")
        self.assertEqual(run([issue(90)], info=pr(state="closed"))[0]["state"], "REJECTED")
        self.assertEqual(run([issue(90)], info=pr(merged=True))[0]["state"], "REJECTED")
        self.assertEqual(run([issue(90)], info=lambda *a: None)[0]["state"], "REJECTED")

    def test_duplicate_rid_and_cancel(self):
        cs = run([issue(93), issue(94)])
        self.assertEqual([c["state"] for c in cs], ["REQUEST_ONLY", "REJECTED"])
        c = run([issue(95, "취소", head="", rid="o20261214000002abcd")], info=lambda *a: None)[0]  # 취소는 PR 상태 안 봄
        self.assertEqual(c["state"], "REQUEST_ONLY")

    def test_not_owner_or_bad_shape(self):
        ignored = [issue(1, login="someone"), issue(2, assoc="CONTRIBUTOR"), issue(3, pull_request={}), issue(4, state="closed"),
                   issue(5, title="[지시] 아무거나")]
        self.assertEqual(run(ignored), [])  # 주인이 아니거나 닫힘·PR·지시 이슈는 카드도 댓글도 없음
        bad = [issue(6, title="[결정] ai-hq#262 머지"), issue(7, body="결정: 승인"), issue(8, repo="evil-repo"),
               issue(9, title="[결정] ai-hq#263 승인"), issue(10, head="abc"), issue(11, head="")]
        self.assertTrue(all(c["state"] == "REJECTED" and c["reply"] == "" for c in run(bad)))

    def test_registry_default(self):
        self.assertIn("ai-hq", dw.default_repos())


if __name__ == "__main__":
    unittest.main()
