"""지시 통합 목록(읽기 모델) 시험. 네트워크·운영 보관함 없음.
python -m unittest tests.test_orders_view"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import ledger  # noqa: E402
import orders  # noqa: E402
import orders_view  # noqa: E402

ISSUE = {"number": 93, "title": "[지시] 열린 PR 몇 개야", "body": "열린 PR 몇 개야", "state": "open",
         "created_at": "2026-12-13T17:48:33Z", "user": {"login": "lsyzxc123-tech", "type": "User"},
         "author_association": "OWNER", "labels": [{"name": "hq-order"}]}


class OrdersView(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.op, self.lp = d / "orders.jsonl", d / "ledger.jsonl"
        orders.import_issues([ISSUE], self.op)
        self.oid = orders.issue_order_id(ISSUE)

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self):
        ledger.sync(self.lp, order_rows=orders.read(self.op), decision_rows=[])

    def view(self):
        return orders_view.load(True, self.op, self.lp, now=datetime(2026, 12, 14, tzinfo=timezone.utc))["items"]

    def test_issue_number_roundtrips_from_id(self):
        self.assertEqual(orders_view.issue_of(self.oid), 93)
        self.assertEqual(self.view()[0]["issue"], 93)

    def test_bad_ids_give_no_issue(self):
        for bad in ("o20261213174833x02l", "o20261213174833g000", "zzz", None, 5):
            self.assertIsNone(orders_view.issue_of(bad))

    def test_one_id_joins_order_and_ledger(self):
        orders._append({"id": self.oid, "at": "2026-12-13T17:50:00Z", "status": "처리 중", "text": "", "answer": "", "source": "Claude"}, self.op)
        orders._append({"id": self.oid, "at": "2026-12-13T17:51:00Z", "status": "완료", "text": "",
                        "answer": "답: 7개\n추천: 없음\n변화: 없음 https://github.com/x/y/pull/1", "source": "Claude"}, self.op)
        self.sync()
        (it,) = self.view()
        self.assertEqual(it["state"], "COMPLETED")
        self.assertEqual([t["state"] for t in it["timeline"]], ["RECEIVED", "RUNNING", "COMPLETED"])
        self.assertEqual((it["answer"]["reply"], it["answer"]["rec"]), ("7개", "없음"))
        self.assertEqual(it["answer"]["link"], "https://github.com/x/y/pull/1")
        self.assertEqual(it["flags"], [])
        self.assertIsNone(it["approval"])

    def test_need_approval_is_structured_and_has_no_effect(self):
        orders._append({"id": self.oid, "at": "2026-12-13T17:52:00Z", "status": "승인 필요", "text": "",
                        "answer": "답: PR 머지 필요\n추천: 승인\n변화: main 에 반영", "source": "Claude"}, self.op)
        self.sync()
        (it,) = self.view()
        ap = it["approval"]
        self.assertTrue(ap["required"])
        self.assertEqual(ap["effect"], "none")
        self.assertEqual((ap["what"], ap["recommend"], ap["impact"]), ("PR 머지 필요", "승인", "main 에 반영"))

    def test_drift_and_missing_ledger_are_flagged_not_hidden(self):
        (it,) = self.view()
        self.assertIn("no_ledger", it["flags"])
        self.sync()
        orders._append({"id": self.oid, "at": "2026-12-13T18:00:00Z", "status": "막힘", "text": "", "answer": "답: x", "source": "Claude"}, self.op)
        (it,) = self.view()
        self.assertIn("drift", it["flags"])

    def test_issue_mismatch_flag(self):
        rows = orders.current(self.op)
        rows[0]["issue"] = 94
        it = orders_view.build(rows, [])[0]
        self.assertIn("issue_mismatch", it["flags"])

    def test_answer_without_labels_is_reply(self):
        self.assertEqual(orders_view.parse_answer("그냥 글")["reply"], "그냥 글")
        self.assertEqual(orders_view.parse_answer("")["reply"], "")

    def test_same_second_rows_sorted_by_progress(self):
        row = lambda seq, st: {"kind": "지시", "ref": self.oid, "at": "2026-12-14T00:18:41Z", "state": st, "seq": seq}
        rows = orders.current(self.op)
        rows[0]["status"] = "완료"
        it = orders_view.build(rows, [row(1, "RECEIVED"), row(3, "COMPLETED"), row(2, "RUNNING")][::-1])[0]
        self.assertEqual([t["state"] for t in it["timeline"]], ["RECEIVED", "RUNNING", "COMPLETED"])
        self.assertEqual(it["flags"], [])

    def test_chat_orders_only_in_ledger_are_listed(self):
        rows = [{"kind": "지시", "ref": "a1-ssh-1210", "at": "2026-12-10T01:00:00Z", "state": "RECEIVED", "label": "채팅", "note": "A1 접속", "seq": 5}]
        its = orders_view.build(orders.current(self.op), rows)
        chat = [i for i in its if i["id"] == "a1-ssh-1210"]
        self.assertEqual(len(chat), 1)
        self.assertEqual(chat[0]["source"], "채팅(원장)")
        self.assertEqual(len(its), 2)

    def test_chat_order_follows_its_approval_and_execution_rows(self):
        """12-15 실측: 승인·실행 줄이 같은 ref 로 이어진 채팅 지시가 '접수'에 멈춘 것으로 보이던 오류"""
        base = {"ref": "a1-ssh-1210", "label": "x", "at": "2026-12-10T01:00:00Z"}
        rows = [dict(base, kind="지시", state="RECEIVED", note="A1 접속", seq=5),
                dict(base, kind="승인", state="QUEUED", seq=6),
                dict(base, kind="실행", state="RUNNING", seq=7, at="2026-12-10T01:01:00Z", label="실행 RUNNING"),
                dict(base, kind="실행", state="FAILED", seq=8, at="2026-12-10T02:00:00Z", label="실행 FAILED", note="SECRET-DETAIL 1.2.3.4")]
        it = [i for i in orders_view.build([], rows) if i["id"] == "a1-ssh-1210"][0]
        self.assertEqual(it["state"], "FAILED")
        self.assertEqual(it["title"], "A1 접속")
        self.assertEqual([t["state"] for t in it["timeline"]], ["RECEIVED", "QUEUED", "RUNNING", "FAILED"])
        self.assertNotIn("SECRET-DETAIL", json.dumps(it, ensure_ascii=False))  # 실행 결과 글은 목록에 안 실음

    def test_approval_only_ref_is_not_listed(self):
        rows = [{"kind": "승인", "ref": "z-1", "at": "2026-12-10T01:00:00Z", "state": "QUEUED", "label": "x", "seq": 5}]
        self.assertEqual([i for i in orders_view.build([], rows) if i["id"] == "z-1"], [])

    def test_read_only(self):
        self.sync()
        before = (self.op.read_bytes(), self.lp.read_bytes())
        self.view()
        self.assertEqual(before, (self.op.read_bytes(), self.lp.read_bytes()))

    def test_missing_ledger_file_ok(self):
        self.assertEqual(len(orders_view.load(True, self.op, self.lp / "none")["items"]), 1)


class Gpt0215(unittest.TestCase):
    """GPT 12-15 정적 점검 SYS-01·SYS-03·import_claude 경계를 재현한 뒤 고친 것의 회귀 시험."""
    NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.op, self.lp = Path(self.tmp.name) / "o.jsonl", Path(self.tmp.name) / "l.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, oid, status, at, text="t", answer=""):
        orders._append({"id": oid, "at": at, "status": status, "text": text, "answer": answer, "source": "s"}, self.op)

    def test_hidden_old_order_does_not_come_back_as_chat_ledger(self):  # SYS-01
        self.put("o20261201000000g001", "완료", "2026-12-01T00:00:00Z", answer="답: a\n추천: b\n변화: c")
        self.put("o20261213000000g002", "대기", "2026-12-13T00:00:00Z")
        self.put("o20261213000001g003", "완료", "2026-12-13T23:00:00Z", answer="답: a\n추천: b\n변화: c")
        ledger.sync(self.lp, order_rows=orders.read(self.op), decision_rows=[])
        ids = lambda a: sorted(i["id"] for i in orders_view.load(a, self.op, self.lp, now=self.NOW)["items"])
        self.assertEqual(ids(False), ["o20261213000000g002", "o20261213000001g003"])  # 오래된 완료는 안 보임, 오래된 대기·최근 완료는 보임
        allv = orders_view.load(True, self.op, self.lp, now=self.NOW)["items"]
        self.assertEqual(len(allv), 3)
        self.assertTrue(all(i["source"] == "s" for i in allv))  # 원래 출처 그대로, '채팅(원장)'으로 오분류 0

    def test_chat_only_ledger_orders_follow_same_retention(self):
        old = {"kind": "지시", "ref": "chat-old", "at": "2026-12-01T00:00:00Z", "state": "COMPLETED", "label": "완료", "note": "n", "seq": 1}
        live = {"kind": "지시", "ref": "chat-live", "at": "2026-12-01T00:00:00Z", "state": "RUNNING", "label": "처리 중", "note": "n", "seq": 2}
        self.lp.write_text("")
        items = orders_view._visible(orders_view.build([], [old, live]), self.NOW)
        self.assertEqual([i["id"] for i in items], ["chat-live"])

    def test_answer_roundtrip_four_fields(self):  # SYS-03
        a = orders.format_answer("답1\n답2", "추천1", "변화1\n변화2", "https://github.com/x/y/pull/1")
        p = orders_view.parse_answer(a)
        self.assertEqual(p, {"reply": "답1 답2", "rec": "추천1", "change": "변화1 변화2", "link": "https://github.com/x/y/pull/1"})
        p = orders_view.parse_answer(orders.format_answer("r", "c", "x"))
        self.assertEqual((p["reply"], p["link"]), ("r", ""))
        self.assertEqual(orders_view.parse_answer("답: 보세요 https://a.b/c\n추천: x\n변화: y")["link"], "https://a.b/c")  # 링크 칸 없는 옛 답은 본문 첫 주소
        self.assertEqual(orders_view.parse_answer("링크: 아님 글")["link"], "")

    def test_import_claude_bad_items_skipped(self):
        good = {"id": "o20261213174833g02l", "status": "대기", "text": "t", "at": "2026-12-13T17:48:33Z"}
        docs = [5, None, "s", {"id": "o20261213174833g02m", "status": ["대기"]}, {"id": ["x"], "status": "대기"}, good]
        self.assertEqual(orders.import_claude(docs, self.op), (1, 0))
        self.assertEqual(orders.import_claude({"not": "list"}, self.op), (0, 0))
        self.assertEqual(len(orders.current(self.op)), 1)


class BadRows(unittest.TestCase):
    """지시 큐에 이상한 줄이 한 줄 섞여도 회차 전체가 죽지 않고 그 줄만 건너뜀 (12-15 무작위 시험에서 TypeError 확인)."""
    def test_bad_rows_skipped_not_fatal(self):
        with tempfile.TemporaryDirectory() as d:
            op, lp = Path(d) / "orders.jsonl", Path(d) / "ledger.jsonl"
            good = {"id": "o20261213174833g02l", "at": "2026-12-13T17:48:33Z", "status": "대기", "text": "x", "answer": "", "source": "s"}
            lines = [json.dumps(good), "[]", "5", '"s"', json.dumps({**good, "status": ["대기"]}), json.dumps({**good, "status": {}}), "{broken"]
            op.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertEqual([o["id"] for o in orders.current(op)], [good["id"]])
            ledger.sync(lp, order_rows=orders.read(op), decision_rows=[])
            self.assertEqual(len(orders_view.load(True, op, lp)["items"]), 1)


class LedgerTrust(unittest.TestCase):
    """GPT 12-15 SYS-06: 읽기 모델이 원장 사슬을 같은 스냅샷으로 검증하고, 미검증이면 원장 기반 상태를 안 보인다."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.op, self.lp = d / "o.jsonl", d / "l.jsonl"
        orders._append({"id": "o20261213174833g02l", "at": "2026-12-13T17:48:33Z", "status": "완료", "text": "t", "answer": "답: a\n추천: b\n변화: c", "source": "s"}, self.op)
        orders._append({"id": "o20261213180000g02m", "at": "2026-12-13T18:00:00Z", "status": "대기", "text": "u", "answer": "", "source": "s"}, self.op)
        ledger.sync(self.lp, order_rows=orders.read(self.op), decision_rows=[])
        self.now = datetime(2026, 12, 14, tzinfo=timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()

    def load(self):
        return orders_view.load(True, self.op, self.lp, now=self.now)

    def test_ok(self):
        r = self.load()
        self.assertEqual(r["ledger"], {"status": "OK", "broken_at": 0})
        self.assertTrue(all(i["timeline"] and "ledger_unverified" not in i["flags"] for i in r["items"]))

    def test_tampered_row_with_valid_shape_is_broken(self):
        lines = self.lp.read_text().splitlines()
        row = json.loads(lines[1])
        row["state"] = "COMPLETED"  # 해시 안 고치고 값만 변조
        lines[1] = json.dumps(row, ensure_ascii=False)
        self.lp.write_text("\n".join(lines) + "\n")
        before = self.lp.read_bytes()
        r = self.load()
        self.assertEqual((r["ledger"]["status"], r["ledger"]["broken_at"]), ("BROKEN", 2))
        for i in r["items"]:
            self.assertEqual(i["timeline"], [])  # 원장 기반 칸 비움
            self.assertIn("ledger_unverified", i["flags"])
            self.assertEqual(i["source"], "s")   # 지시 큐 원본은 출처와 함께 그대로
        self.assertEqual(self.lp.read_bytes(), before)  # 원장 바이트 불변

    def test_missing_empty_unreadable(self):
        self.lp.unlink()
        self.assertEqual(self.load()["ledger"]["status"], "MISSING")
        self.assertTrue(all("ledger_unverified" in i["flags"] for i in self.load()["items"]))
        self.lp.write_text("")
        self.assertEqual(self.load()["ledger"]["status"], "EMPTY")
        self.lp.write_bytes(b"\xff\xfe\n")
        self.assertEqual(self.load()["ledger"]["status"], "BROKEN")

    def test_chat_only_items_not_shown_when_ledger_broken(self):
        lines = self.lp.read_text().splitlines()
        lines[0] = lines[0].replace("COMPLETED", "RUNNING") if "COMPLETED" in lines[0] else lines[0].replace("RECEIVED", "RUNNING")
        self.lp.write_text("\n".join(lines) + "\n")
        ids = [i["id"] for i in self.load()["items"]]
        self.assertEqual(sorted(ids), ["o20261213174833g02l", "o20261213180000g02m"])


if __name__ == "__main__":
    unittest.main()
