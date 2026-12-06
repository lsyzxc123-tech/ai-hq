"""'본사에 지시' 큐 시험: python -m unittest discover -s tests   (네트워크 없음)"""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import orders  # noqa: E402

OID = "o20261203010000abcd"
OID2 = "o20261203020000wxyz"


class OrderQueue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "orders.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def cur(self):
        return {o["id"]: o for o in orders.current(self.p)}

    def test_add_and_lifecycle(self):
        orders.add(OID, "  차트 AI 성적 정리해줘  ", self.p)
        self.assertEqual(self.cur()[OID]["status"], "대기")
        self.assertEqual(self.cur()[OID]["text"], "차트 AI 성적 정리해줘")
        orders.set_state(OID, "처리 중", "", self.p)
        orders.set_state(OID, "완료", "정리함: reports/x.md", self.p)
        o = self.cur()[OID]
        self.assertEqual((o["status"], o["text"], o["answer"]), ("완료", "차트 AI 성적 정리해줘", "정리함: reports/x.md"))
        # 줄은 덧붙이기만
        self.assertEqual(len(self.p.read_text(encoding="utf-8").splitlines()), 3)

    def test_reap_stale_processing(self):
        from datetime import datetime, timezone, timedelta
        orders.add(OID, "x", self.p)
        orders.set_state(OID, "처리 중", "", self.p)
        later = datetime.now(timezone.utc) + timedelta(minutes=31)
        self.assertEqual(orders.reap(self.p, now_dt=datetime.now(timezone.utc) + timedelta(minutes=10)), (0, 0))  # 아직 정상
        self.assertEqual(orders.reap(self.p, now_dt=later), (1, 0))
        o = self.cur()[OID]
        self.assertEqual(o["status"], "대기")
        self.assertEqual(o["text"], "x")
        self.assertEqual(orders.reap(self.p, now_dt=later), (0, 0))  # 대기는 건드리지 않음 (중복 없음)
        for _ in range(1):  # 다시 집었다가 또 멈춤
            orders.set_state(OID, "처리 중", "", self.p)
            later += timedelta(minutes=31)
            orders.reap(self.p, now_dt=later)
        self.assertEqual(self.cur()[OID]["status"], "대기")  # 2번째 되돌림까지
        orders.set_state(OID, "처리 중", "", self.p)
        self.assertEqual(orders.reap(self.p, now_dt=later + timedelta(minutes=31)), (0, 1))
        self.assertEqual(self.cur()[OID]["status"], "막힘")

    def test_closed_order_cannot_change(self):
        orders.add(OID, "a", self.p)
        orders.set_state(OID, "완료", "끝", self.p)
        for st in ("처리 중", "취소", "완료"):
            with self.assertRaises(orders.OrderError):
                orders.set_state(OID, st, "", self.p)

    def test_cancel_only_while_waiting(self):
        orders.add(OID, "a", self.p)
        orders.add(OID2, "b", self.p)
        orders.set_state(OID, "취소", "", self.p)
        self.assertEqual(self.cur()[OID]["status"], "취소")
        orders.set_state(OID2, "처리 중", "", self.p)
        with self.assertRaises(orders.OrderError):
            orders.set_state(OID2, "취소", "", self.p)

    def test_rejects_bad_input(self):
        for bad in ("", "o123", "../etc", "O20261203010000abcd", OID + "x"):
            with self.assertRaises(orders.OrderError):
                orders.add(bad, "x", self.p)
        with self.assertRaises(orders.OrderError):
            orders.add(OID, "   ", self.p)
        with self.assertRaises(orders.OrderError):
            orders.add(OID, "가" * (orders.MAX_TEXT + 1), self.p)
        with self.assertRaises(orders.OrderError):
            orders.set_state(OID, "처리 중", "", self.p)  # 없는 id
        orders.add(OID, "x", self.p)
        with self.assertRaises(orders.OrderError):
            orders.add(OID, "두 번", self.p)  # 같은 id 두 번
        with self.assertRaises(orders.OrderError):
            orders.set_state(OID, "아무거나", "", self.p)

    def test_control_chars_removed_newlines_kept(self):
        orders.add(OID, "첫 줄\r\n둘째\x00 줄\x1b[31m", self.p)
        self.assertEqual(self.cur()[OID]["text"], "첫 줄\n둘째 줄[31m")

    def test_broken_or_foreign_lines_ignored(self):
        orders.add(OID, "a", self.p)
        with open(self.p, "a", encoding="utf-8") as f:
            f.write("{not json\n")
            f.write(json.dumps({"id": OID, "status": "완료", "answer": "가짜 상태값 아님"}) + "\n")
            f.write(json.dumps({"id": "evil", "status": "대기", "text": "x"}) + "\n")
            f.write(json.dumps({"id": OID2, "status": "해킹", "text": "x"}) + "\n")
        c = self.cur()
        self.assertEqual(set(c), {OID})
        self.assertEqual(c[OID]["status"], "완료")  # 모양이 맞는 줄은 상태로 읽음 (쓰기는 커밋 권한자만)

    def test_newest_first(self):
        self.p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in [
            {"id": OID, "at": "2026-12-03T01:00:00Z", "status": "대기", "text": "옛"},
            {"id": OID2, "at": "2026-12-03T02:00:00Z", "status": "대기", "text": "새"},
        ]) + "\n", encoding="utf-8")
        self.assertEqual([o["id"] for o in orders.current(self.p)], [OID2, OID])

    def test_visible_keeps_24h(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
        rows = [
            {"id": "a", "status": "대기", "at": "2026-12-01T00:00:00Z"},                                   # 대기는 오래돼도 보임
            {"id": "b", "status": "완료", "at": "2026-12-03T01:00:00Z", "updated": "2026-12-04T03:00:00Z"},  # 9시간 전 → 보임
            {"id": "c", "status": "완료", "at": "2026-12-03T01:00:00Z", "updated": "2026-12-03T11:59:59Z"},  # 24시간 넘음 → 빠짐
            {"id": "d", "status": "취소", "at": "2026-12-03T12:00:00Z"},                                   # 정확히 24시간 → 보임
            {"id": "e", "status": "막힘", "at": "깨진 시각"},                                              # 시각을 못 읽으면 빠짐
        ]
        self.assertEqual([o["id"] for o in orders.visible(rows, now)], ["a", "b", "d"])

    def test_import_claude_merges_into_inbox(self):
        orders.add(OID, "사이트에서", self.p)
        docs = [
            {"id": OID2, "at": "2026-12-03T09:38:55.529Z", "text": "claude.ai 에서", "status": "대기", "answer": ""},
            {"id": OID, "at": "2026-12-03T09:00:00.000Z", "text": "덮어쓰기 시도", "status": "대기"},       # 이미 있음 → 건드리지 않음
            {"id": "evil", "at": "2026-12-03T09:00:00.000Z", "text": "x", "status": "대기"},               # 모양 틀림 → 무시
            {"id": "o20261203100000zzzz", "at": "깨진", "text": "x", "status": "대기"},                    # 시각 틀림 → 무시
        ]
        self.assertEqual(orders.import_claude(docs, self.p), (1, 0))
        c = self.cur()
        self.assertEqual(c[OID2]["text"], "claude.ai 에서")
        self.assertEqual(c[OID2]["at"], "2026-12-03T09:38:55Z")  # 처음 보낸 시각 유지
        self.assertEqual(c[OID]["text"], "사이트에서")
        self.assertEqual(len(c), 2)
        # 두 번 돌려도 같은 결과
        self.assertEqual(orders.import_claude(docs, self.p), (0, 0))
        # claude.ai 에서 취소 → 보관함 대기가 취소로, 이미 처리 중이면 그대로
        docs[0]["status"] = "취소"
        orders.set_state(OID, "처리 중", "", self.p)
        docs.append({"id": OID, "at": "2026-12-03T09:00:00Z", "text": "x", "status": "취소"})
        self.assertEqual(orders.import_claude(docs, self.p), (0, 1))
        self.assertEqual(self.cur()[OID2]["status"], "취소")
        self.assertEqual(self.cur()[OID]["status"], "처리 중")

    def test_answer_format_fixed(self):
        ok = orders.format_answer("점검 끝. 구멍 3개\n하나는 승인 필요", "숫자 유출 5곳 고치기 지시", "ai-hq #66 머지", "https://github.com/lsyzxc123-tech/ai-hq/pull/66")
        self.assertEqual(ok.splitlines()[0], "답: 점검 끝. 구멍 3개")
        self.assertEqual(ok.splitlines()[1], "하나는 승인 필요")
        self.assertIn("\n추천: 숫자 유출 5곳 고치기 지시\n변화: ai-hq #66 머지\n링크: https://github.com/", ok)
        bad = [
            ("a\nb\nc\nd", "r", "c", ""),             # 답 4줄
            ("가" * 241, "r", "c", ""),                  # 답 글자 초과
            ("a", "r1\nr2", "c", ""),                   # 추천 2줄
            ("a", "r", "c1\nc2\nc3", ""),              # 변화 3줄
            ("a", "r", "", ""),                         # 변화 비었음
            ("a", "r", "c", "http://x.com/y"),          # https 아님
            ("a", "r", "c", "https://x.com/a b"),       # 공백
            ("a\n추천: 끼워넣기", "r", "c", ""),        # 라벨 위조
        ]
        for args in bad:
            with self.assertRaises(orders.OrderError, msg=str(args)):
                orders.format_answer(*args)

    def test_cli_done_requires_three_fields(self):
        import os, subprocess
        env = {**os.environ, "HQ_INBOX": self.tmp.name}
        run = lambda *a: subprocess.run([sys.executable, str(HQ / "dashboard" / "orders.py"), *a], capture_output=True, text=True, env=env)
        orders.add(OID, "a", self.p)
        self.assertNotEqual(run("done", OID, "--answer", "옛 방식 긴 글").returncode, 0)  # 세 칸 없이는 끝낼 수 없음
        r = run("done", OID, "--reply", "됐음", "--rec", "다음엔 X", "--change", "PR #1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.cur()[OID]["answer"], "답: 됐음\n추천: 다음엔 X\n변화: PR #1")

    def test_queue_not_in_public_repo(self):
        # ai-hq 는 공개 저장소 → 지시 큐는 보관함(비공개)에만
        self.assertFalse((HQ / "dashboard" / "orders.jsonl").exists())
        self.assertNotEqual(orders.PATH.resolve().parent, HQ.resolve())
        self.assertFalse(str(orders.PATH.resolve()).startswith(str(HQ.resolve()) + "/"))


class OrderWorkflow(unittest.TestCase):
    """워크플로가 지시 글을 셸에 직접 넣지 않고, 주인만 받는지."""

    def test_workflow_safety(self):
        y = (HQ / ".github" / "workflows" / "hq-order.yml").read_text(encoding="utf-8")
        self.assertIn("if: github.actor == github.repository_owner", y)
        self.assertNotIn("pull_request_target", y)
        run_lines = [l for l in y.splitlines() if "${{" in l and "inputs.text" in l]
        self.assertEqual(len(run_lines), 1)
        self.assertRegex(run_lines[0].strip(), r"^ORDER_TEXT: \$\{\{ inputs\.text \}\}$")
        self.assertFalse(re.search(r"run:.*inputs\.", y))

    def test_site_and_page_wired(self):
        tpl = (HQ / "dashboard" / "site_template.html").read_text(encoding="utf-8")
        page = (HQ / "dashboard" / "page.html").read_text(encoding="utf-8")
        pub = (HQ / "dashboard" / "publish.py").read_text(encoding="utf-8")
        self.assertNotIn("dispatches", tpl)  # 사이트는 보기 전용 (2026-12-06) — 지시는 claude.ai 대시보드에서
        self.assertIn("data-draw='orderList'", page)
        self.assertIn('"orders"', pub)
        # 화면은 글을 textContent 로만 넣는다
        self.assertNotIn("innerHTML", page)


if __name__ == "__main__":
    unittest.main()
