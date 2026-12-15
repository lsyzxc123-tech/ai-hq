"""파일 통째로 읽는 json.loads 경로에서 깊게 중첩된 JSON(RecursionError)이 크래시 대신 기존 '못 읽음' 처리로 가는지 시험.
fail-closed 인 곳(기준점·복원 표시)은 완화가 아니라 같은 LedgerError 로 막힘을 본다. 합성 자료만.
python -m unittest tests.test_deep_json_files"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import brief  # noqa: E402
import gates  # noqa: E402
import ledger  # noqa: E402
import watchdog  # noqa: E402

DEEP = "[" * 100000 + "]" * 100000
NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)


class DeepFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def deep(self, name):
        f = self.d / name
        f.write_text(DEEP, encoding="utf-8")
        return f

    def test_brief_read_json_unreadable(self):
        st, data = brief.read_json("x", self.deep("a.json"), NOW)
        self.assertEqual((st["status"], data), ("unreadable", None))

    def test_brief_sync_state_ignored(self):
        led = self.d / "ledger.jsonl"
        led.write_text("", encoding="utf-8")
        self.deep(ledger.SYNC_STATE)
        st, _ = brief.read_ledger(led, NOW)
        self.assertIn(st["status"], ("ok", "unreadable"))  # 크래시 아님
        self.assertIsNone(st.get("sync"))

    def test_watchdog_read_is_unreadable(self):
        self.assertEqual(watchdog._read(self.deep("w.json")), (None, "못 읽음"))

    def test_gates_result_field_none(self):
        self.deep("r.json")
        with mock.patch.object(gates, "INBOX", self.d):
            self.assertIsNone(gates.result_field("r.json", "result"))

    def test_ledger_anchor_blocks_writes_same_as_unreadable(self):
        f = self.deep("anchor.json")
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(f)}):
            with self.assertRaises(ledger.LedgerError):
                ledger._check_anchor([])

    def test_ledger_restore_marker_blocks_same_as_unreadable(self):
        led = self.d / "ledger.jsonl"
        led.write_text("", encoding="utf-8")
        self.deep(ledger.RESTORE_NAME)
        with self.assertRaises(ledger.LedgerError):
            ledger._restore_marker(led)

    def test_ledger_cli_intake_rejects_cleanly(self):
        f = self.deep("in.json")
        with mock.patch("sys.stderr"), mock.patch("sys.stdout"):
            try:
                ledger.main(["intake", "--file", str(f)])
            except SystemExit:
                pass
            except RecursionError:
                self.fail("RecursionError 가 그대로 샘")


if __name__ == "__main__":
    unittest.main()
