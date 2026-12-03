"""작업 기록판 시험 (네트워크 없음)."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import expiry  # noqa: E402
import ledger  # noqa: E402

T0 = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)
OID = "o20261203010000abcd"


def orow(status, at="2026-12-03T01:00:00Z", text="", answer=""):
    return {"id": OID, "at": at, "status": status, "text": text, "answer": answer, "source": "사이트"}


def drow(status, at, decision="승인", head="a" * 40, expires=None, note=""):
    return {"at": at, "repo": "ai-hq", "number": "7", "decision": decision, "status": status, "note": note, "source": "사이트",
            "head": head, "expires": expires if expires is not None else ""}


class Ledger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "ledger.jsonl"
        self.addCleanup(self.tmp.cleanup)

    def test_sync_is_idempotent_and_maps_states(self):
        o = [orow("대기", text="  차트 AI 성적 정리해줘  "), orow("처리 중", "2026-12-03T01:05:00Z"),
             orow("완료", "2026-12-03T01:09:00Z", answer="정리함 https://github.com/o/r/pull/3 끝")]
        n = ledger.sync(self.p, o, [], T0)
        self.assertEqual(n, 3)
        self.assertEqual(ledger.sync(self.p, o, [], T0), 0)
        rows = ledger.read(self.p)
        self.assertEqual([r["state"] for r in rows], ["RECEIVED", "RUNNING", "COMPLETED"])
        self.assertEqual(rows[0]["note"], "차트 AI 성적 정리해줘")
        self.assertEqual(rows[2]["evidence"], "https://github.com/o/r/pull/3")
        # 새 줄만 덧붙음
        self.assertEqual(ledger.sync(self.p, o + [orow("막힘", "2026-12-03T02:00:00Z")], [], T0), 1)
        self.assertEqual([r["seq"] for r in ledger.read(self.p)], [1, 2, 3, 4])
        self.assertTrue(ledger.verify(self.p)[0])

    def test_long_order_text_is_clipped(self):
        ledger.sync(self.p, [orow("대기", text="가" * 500)], [], T0)
        self.assertLessEqual(len(ledger.read(self.p)[0]["note"]), 40)

    def test_tamper_detected_and_sync_stops(self):
        ledger.sync(self.p, [orow("대기", text="a"), orow("처리 중", "2026-12-03T01:05:00Z")], [], T0)
        lines = self.p.read_text(encoding="utf-8").splitlines()
        row = json.loads(lines[0]); row["note"] = "고침"
        lines[0] = json.dumps(row, ensure_ascii=False, sort_keys=True)
        self.p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        ok, n, _, bad = ledger.verify(self.p)
        self.assertEqual((ok, bad), (False, 1))
        with self.assertRaises(ledger.LedgerError):
            ledger.sync(self.p, [orow("대기", text="a")], [], T0)

    def test_deleted_line_detected(self):
        ledger.sync(self.p, [orow("대기", text="a"), orow("처리 중", "2026-12-03T01:05:00Z"), orow("완료", "2026-12-03T01:09:00Z")], [], T0)
        lines = self.p.read_text(encoding="utf-8").splitlines()
        self.p.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")
        self.assertEqual(ledger.verify(self.p)[3], 2)

    def test_approval_expiry_recorded_once(self):
        press = drow("처리 대기", "2026-12-03T00:00:00Z", expires="2026-12-03T06:00:00Z")
        later = T0 + timedelta(hours=7)
        self.assertEqual(ledger.sync(self.p, [], [press], T0 + timedelta(hours=1)), 1)  # 아직 유효: 누름만
        self.assertEqual(ledger.sync(self.p, [], [press], later), 1)  # 만료 줄
        self.assertEqual(ledger.sync(self.p, [], [press], later + timedelta(hours=1)), 0)  # 다시 안 씀
        last = ledger.read(self.p)[-1]
        self.assertEqual((last["state"], last["label"], last["at"]), ("CANCELLED", "승인 만료", "2026-12-03T06:00:00Z"))
        self.assertEqual(last["evidence"], "https://github.com/lsyzxc123-tech/ai-hq/pull/7")

    def test_head_change_recorded(self):
        press = drow("처리 대기", "2026-12-03T00:00:00Z", expires="2026-12-06T00:00:00Z")
        ledger.sync(self.p, [], [press], T0 + timedelta(hours=1), heads={("ai-hq", 7): "b" * 40})
        self.assertEqual(ledger.read(self.p)[-1]["label"], "승인 대상 바뀜")

    def test_closed_approval_not_marked_expired(self):
        rows = [drow("처리 대기", "2026-12-03T00:00:00Z", expires="2026-12-03T06:00:00Z"),
                drow("처리됨", "2026-12-03T02:00:00Z", note="머지 abc1234")]
        ledger.sync(self.p, [], rows, T0 + timedelta(days=5))
        self.assertEqual([r["label"] for r in ledger.read(self.p)], ["승인 · 처리 대기", "승인 · 처리됨"])

    def test_view_has_chain_state(self):
        ledger.sync(self.p, [orow("대기", text="a")], [], T0)
        ev, chain = ledger.view(self.p)
        self.assertEqual(len(ev), 1)
        self.assertTrue(chain[0]["ok"])
        self.assertEqual(chain[0]["events"], 1)

    def test_real_sources_derive(self):
        rows = ledger.derive([], expiry.read(HQ / "dashboard" / "decisions.csv"), T0)
        self.assertTrue(rows)


if __name__ == "__main__":
    unittest.main()
