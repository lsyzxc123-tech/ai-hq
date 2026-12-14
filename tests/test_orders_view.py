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

    def test_read_only(self):
        self.sync()
        before = (self.op.read_bytes(), self.lp.read_bytes())
        self.view()
        self.assertEqual(before, (self.op.read_bytes(), self.lp.read_bytes()))

    def test_missing_ledger_file_ok(self):
        self.assertEqual(len(orders_view.load(True, self.op, self.lp / "none")["items"]), 1)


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


if __name__ == "__main__":
    unittest.main()
