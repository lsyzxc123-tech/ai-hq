"""도메인 지시(보관함 GitHub 이슈) → 지시 큐 → 이슈 회신 시험. 네트워크 없음.
python -m unittest tests.test_domain_orders"""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import ledger  # noqa: E402,F401  (orders.ID_RE 를 같이 쓰는 모듈이 그대로 읽히는지)
import orders  # noqa: E402
import precheck  # noqa: E402

OWNER = "lsyzxc123-tech"


def issue(n, title="[지시] 차트 AI 성적 정리해줘", body="차트 AI 성적 정리해줘", login=OWNER, assoc="OWNER",
          state="open", labels=("hq-order",), at="2026-12-13T03:00:00Z", **extra):
    return {"number": n, "title": title, "body": body, "state": state, "created_at": at,
            "user": {"login": login, "type": "User"}, "author_association": assoc,
            "labels": [{"name": l} for l in labels], **extra}


class DomainOrders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "orders.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def cur(self):
        return {o["id"]: o for o in orders.current(self.p)}

    def test_id_keeps_existing_shape(self):
        oid = orders.issue_order_id(issue(7))
        self.assertEqual(oid, "o20261213030000g007")
        self.assertTrue(orders.ID_RE.match(oid))  # ledger·hq-order 와 같은 모양 → 다른 모듈 수정 없음
        self.assertEqual(orders.issue_order_id(issue(36 ** 3 - 1))[-4:], "gzzz")
        self.assertIsNone(orders.issue_order_id(issue(36 ** 3)))
        self.assertIsNone(orders.issue_order_id(issue(0)))
        self.assertIsNone(orders.issue_order_id(issue(5, at="2026-12-13 03:00")))

    def test_import_owner_issue_once(self):
        res = orders.import_issues([issue(7)], self.p)
        self.assertEqual(res, (1, 0, 0))
        o = self.cur()["o20261213030000g007"]
        self.assertEqual((o["status"], o["text"], o["issue"], o["source"]),
                         ("대기", "차트 AI 성적 정리해줘", 7, orders.ISSUE_SOURCE))
        self.assertEqual(o["at"], "2026-12-13T03:00:00Z")
        # 같은 이슈를 다시 받아도 한 번만 (재생 방지)
        self.assertEqual(orders.import_issues([issue(7), issue(7)], self.p), (0, 0, 0))
        self.assertEqual(len(self.p.read_text(encoding="utf-8").splitlines()), 1)

    def test_only_owner_and_marked_issues(self):
        bad = [
            issue(1, login="someone", assoc="COLLABORATOR"),     # 다른 사람
            issue(2, assoc="COLLABORATOR"),                      # 로그인 이름만 같음
            issue(3, login=OWNER, assoc="OWNER", labels=(), title="그냥 메모"),  # 지시 표시 없음
            issue(4, pull_request={"url": "x"}),                 # PR
            {**issue(5), "user": {"login": OWNER, "type": "Bot"}},  # 봇
            "문자열", None,
        ]
        self.assertEqual(orders.import_issues(bad, self.p), (0, 0, 0))
        self.assertFalse(self.p.exists())
        # 라벨이 없어도 제목 '[지시]' 면 받음 (라벨을 아직 안 만든 경우)
        self.assertEqual(orders.import_issues([issue(6, labels=())], self.p)[0], 1)

    def test_closed_before_import_is_ignored_and_close_cancels(self):
        self.assertEqual(orders.import_issues([issue(8, state="closed")], self.p), (0, 0, 0))
        orders.import_issues([issue(9)], self.p)
        self.assertEqual(orders.import_issues([issue(9, state="closed")], self.p), (0, 1, 0))
        self.assertEqual(self.cur()["o20261213030000g009"]["status"], "취소")
        # 처리 중이면 닫아도 취소 안 함 (보관함이 원본)
        orders.import_issues([issue(10)], self.p)
        orders.set_state("o20261213030000g00a", "처리 중", "", self.p)
        self.assertEqual(orders.import_issues([issue(10, state="closed")], self.p), (0, 0, 0))
        self.assertEqual(self.cur()["o20261213030000g00a"]["status"], "처리 중")

    def test_bad_text_blocks_with_reply(self):
        res = orders.import_issues([issue(11, title="[지시] 길다", body="가" * 2001),
                                    issue(12, title="[지시] 숨김", body="보통​글")], self.p)
        self.assertEqual(res, (0, 0, 2))
        for oid in ("o20261213030000g00b", "o20261213030000g00c"):
            o = self.cur()[oid]
            self.assertEqual(o["status"], "막힘")
            self.assertIn("받지 않음", o["answer"])
        self.assertNotIn("​", self.p.read_text(encoding="utf-8"))

    def test_text_from_title_and_body(self):
        self.assertEqual(orders.issue_text(issue(1, title="[지시] 줄인 제목…", body="줄인 제목이 원래 더 긴 글")),
                         "줄인 제목이 원래 더 긴 글")
        self.assertEqual(orders.issue_text(issue(1, title="[지시] 제목만", body="")), "제목만")
        self.assertEqual(orders.issue_text(issue(1, title="손으로 쓴 제목", body="자세한 내용")), "손으로 쓴 제목\n자세한 내용")

    def test_worker_request_id_line_is_stripped(self):
        self.assertEqual(orders.issue_text(issue(1, title="[지시] 보고", body="보고\n\n요청 id: o20261213130000abcd")), "보고")
        self.assertEqual(orders.issue_text(issue(1, title="[지시] 보고", body="보고\r\n\r\n요청 id: o20261213130000abcd\n")), "보고")

    def test_reply_after_done_then_not_again(self):
        orders.import_issues([issue(13)], self.p)
        oid = "o20261213030000g00d"
        self.assertEqual(orders.issue_replies([issue(13)], self.p), [])  # 아직 대기
        orders.set_state(oid, "처리 중", "", self.p)
        self.assertEqual(orders.issue_replies([issue(13)], self.p), [])
        orders.set_state(oid, "완료", orders.format_answer("정리함", "다음 주 다시 보기", "바뀐 것 없음"), self.p)
        out = orders.issue_replies([issue(13), issue(99)], self.p)
        self.assertEqual([r["issue"] for r in out], [13])
        self.assertIn("완료", out[0]["body"])
        self.assertIn("답: 정리함", out[0]["body"])
        # 닫힌 뒤엔 안 나옴 (두 번 답하지 않음)
        self.assertEqual(orders.issue_replies([issue(13, state="closed")], self.p), [])
        # 다른 사람이 같은 번호로 보이게 꾸민 항목은 무시
        self.assertEqual(orders.issue_replies([issue(13, login="x", assoc="NONE")], self.p), [])

    def test_reply_requires_matching_created_at(self):
        orders.import_issues([issue(14)], self.p)
        orders.set_state("o20261213030000g00e", "막힘", "답: x\n추천: y\n변화: 없음", self.p)
        self.assertEqual(orders.issue_replies([issue(14, at="2026-12-14T00:00:00Z")], self.p), [])

    def test_already_replied_marker(self):
        oid = "o20261213030000g00d"
        good = {"user": {"login": OWNER}, "body": f"**완료** · `{oid}`\n\n답: x"}
        self.assertTrue(orders.already_replied([good], oid))
        self.assertFalse(orders.already_replied([{**good, "user": {"login": "someone"}}], oid))   # 남이 쓴 표시
        self.assertFalse(orders.already_replied([{"user": {"login": OWNER}, "body": f"참고 `{oid}`"}], oid))  # 모양 다름
        self.assertFalse(orders.already_replied([{"user": {"login": OWNER}, "body": f"**대기** · `{oid}`\n"}], oid))  # 끝난 상태 아님
        self.assertFalse(orders.already_replied([{"body": "다른 글"}, "x", None], oid))

    def test_open_issue_count(self):
        self.assertEqual(orders.open_issue_orders([issue(1), issue(2, state="closed"), issue(3, login="x", assoc="NONE")]), 1)

    def test_cli_rejects_non_list(self):
        import io
        from unittest.mock import patch
        for cmd, data in (("import-issues", "not json"), ("issue-replies", "{}")):
            with patch("sys.stdin", io.StringIO(data)), self.assertRaises(SystemExit):
                orders.main([cmd])


class ReplyStep(unittest.TestCase):
    """issue_reply.run: 셸 없이 gh 인자 목록, 쪽 넘김, 이미 회신이면 닫기만, 댓글·닫기 말고 쓰기 없음."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "orders.jsonl"
        import issue_reply
        self.ir = issue_reply

    def tearDown(self):
        self.tmp.cleanup()

    def fake(self, open_issues, comments):
        calls = []

        def call(args, payload=None):
            calls.append((args, payload))
            path = args[2]
            if args[1] == "GET" and "page=" not in path:
                n = int(path.rsplit("/", 1)[1])
                return next((i for i in open_issues if i.get("number") == n), {})
            if args[1] == "GET":
                page = int(path.rsplit("page=", 1)[1])
                src = comments.get(int(path.split("/issues/")[1].split("/")[0]), []) if "/comments" in path else open_issues
                return src[(page - 1) * 100: page * 100]
            return {}
        return call, calls

    def done(self, n):
        orders.import_issues([issue(n)], self.p)
        oid = orders.issue_order_id(issue(n))
        orders.set_state(oid, "처리 중", "", self.p)
        orders.set_state(oid, "완료", "답: x\n추천: y\n변화: 없음", self.p)
        return oid

    def test_comment_then_close_once(self):
        oid = self.done(20)
        filler = [issue(1000 + i, login="someone", assoc="NONE") for i in range(150)]  # 2쪽 넘김
        call, calls = self.fake(filler + [issue(20)], {})
        out = self.ir.run(call, self.p)
        self.assertEqual(out, [(20, oid, "댓글+닫기")])
        writes = [(a[1], a[2], p) for a, p in calls if a[1] != "GET"]
        self.assertEqual([w[:2] for w in writes], [("POST", "repos/lsyzxc123-tech/ai-hq-inbox/issues/20/comments"),
                                                   ("PATCH", "repos/lsyzxc123-tech/ai-hq-inbox/issues/20")])
        self.assertEqual(writes[1][2], {"state": "closed"})
        for a, _ in calls:
            self.assertTrue(all(isinstance(x, str) for x in a))

    def test_already_replied_only_closes(self):
        oid = self.done(21)
        prev = [{"user": {"login": OWNER}, "body": f"**완료** · `{oid}`\n\n답: x"}]
        call, calls = self.fake([issue(21)], {21: prev})
        self.assertEqual(self.ir.run(call, self.p), [(21, oid, "닫기만(이미 회신)")])
        self.assertEqual([a[1] for a, _ in calls if a[1] != "GET"], ["PATCH"])

    def test_dry_run_writes_nothing(self):
        self.done(22)
        call, calls = self.fake([issue(22)], {})
        self.ir.run(call, self.p, dry=True)
        self.assertTrue(all(a[1] == "GET" for a, _ in calls))

    def test_import_all_pages(self):
        filler = [issue(3000 + i, login="x", assoc="NONE", state="closed") for i in range(120)]
        call, _ = self.fake(filler + [issue(30)], {})
        self.assertEqual(self.ir.import_all(call, self.p), (1, 0, 0))

    def test_issue_flag_touches_only_that_issue(self):
        oid23, oid24 = self.done(23), self.done(24)
        call, calls = self.fake([issue(23), issue(24)], {})
        self.assertEqual(self.ir.run(call, self.p, issue=24), [(24, oid24, "댓글+닫기")])
        self.assertTrue(all("/23" not in a[2] for a, _ in calls))
        self.assertFalse(any("page=" in a[2] and "/comments" not in a[2] for a, _ in calls))  # 전체 목록 안 읽음
        call2, _ = self.fake([issue(25), issue(26)], {})
        self.assertEqual(self.ir.import_all(call2, self.p, issue=26), (1, 0, 0))
        self.assertNotIn(orders.issue_order_id(issue(25)), self.cur_ids())
        with self.assertRaises(self.ir.ReplyError):
            self.ir.run(call2, self.p, issue=999)  # 없는 이슈

    def cur_ids(self):
        return {o["id"] for o in orders.current(self.p)}

    def test_too_many_pages_stops(self):
        call, _ = self.fake([issue(5000 + i, login="x", assoc="NONE") for i in range(1000)], {})
        with self.assertRaises(self.ir.ReplyError):
            self.ir.run(call, self.p)


class GateMerge(unittest.TestCase):
    def test_nothing_stays_nothing(self):
        self.assertEqual(precheck.with_issue_orders(True, "처리할 것 없음", 0), (True, "처리할 것 없음"))

    def test_open_issue_wakes_round(self):
        ok, line = precheck.with_issue_orders(True, "처리할 것 없음", 2)
        self.assertFalse(ok)
        self.assertIn("도메인 지시 2", line)

    def test_query_failure_is_full_check(self):
        ok, line = precheck.with_issue_orders(True, "처리할 것 없음", None)
        self.assertFalse(ok)
        self.assertIn("조회 불가", line)
        ok, line = precheck.with_issue_orders(False, "할 일 있음: 지시 1 · 보고서 0 · 승인 0", 1)
        self.assertFalse(ok)
        self.assertTrue(line.startswith("할 일 있음: 지시 1"))


class GatePageCap(unittest.TestCase):
    """열린 이슈 첫 쪽(100개)이 꽉 찼는데 지시가 0이면 뒷 쪽을 못 본 것 → 셀 수 없음(전체 확인). 놓치는 쪽으로 실패하지 않는다."""
    def test_full_page_without_orders_is_unknown(self):
        full = [issue(i, login="x", assoc="NONE") for i in range(1, 101)]
        self.assertIsNone(precheck.issue_order_count(full))

    def test_full_page_with_order_counts(self):
        full = [issue(i, login="x", assoc="NONE") for i in range(2, 101)] + [issue(1)]
        self.assertEqual(precheck.issue_order_count(full), 1)

    def test_short_page_zero_is_zero_and_non_list_is_unknown(self):
        self.assertEqual(precheck.issue_order_count([issue(1, login="x", assoc="NONE")]), 0)
        self.assertIsNone(precheck.issue_order_count({"message": "rate limited"}))
        self.assertIsNone(precheck.issue_order_count(None))


class SiteViewOnly(unittest.TestCase):
    """도메인 사이트는 여전히 아무것도 보내지 않는다: 토큰 없음, fetch/POST 없음, GitHub 새 이슈 화면만 연다."""

    def setUp(self):
        self.t = (HQ / "dashboard" / "site_template.html").read_text(encoding="utf-8")

    def test_order_goes_only_to_same_origin_worker_or_issue_link(self):
        m = re.search(r"window\.HQ_ORDER = (.*?)\n  };\n", self.t, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        for bad in ("XMLHttpRequest", "sendBeacon", "token", "Authorization", "window.open("):
            self.assertNotIn(bad, body)
        self.assertEqual(body.count("fetch("), 1)
        self.assertIn("JSON.stringify({ text: t, rid })", body)  # 같은 글 다시 보내도 같은 요청 id
        self.assertIn("if (res.status >= 400 && res.status < 500) return { ok: false, link: '', why };", body)  # Worker 거절(상한 등)은 링크 우회 없음
        self.assertIn("redirect: 'error'", body)  # Access 로그인 화면으로 넘어가면 실패로 보고 링크로

    def test_approvals_stay_off(self):
        self.assertIn("window.HQ_SAVE = async () => false;", self.t)
        self.assertIn("delete data.decisions;", self.t)


if __name__ == "__main__":
    unittest.main()
