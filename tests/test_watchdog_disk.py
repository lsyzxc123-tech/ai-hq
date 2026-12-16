"""G-P2-MIGRATE 디스크 경보·DB 무결성 경보 (dashboard/watchdog.py, 합성). 예약·알림 연결은 하지 않는다."""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import watchdog  # noqa: E402


class DiskAlarm(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)

    def test_low_space_alerts_and_enough_space_is_quiet(self):
        free = watchdog.shutil.disk_usage(self.dir).free // 2 ** 20
        self.assertEqual(watchdog.disk_alerts([self.dir], 1), [])
        got = watchdog.disk_alerts([self.dir], free + 1024)
        self.assertEqual(len(got), 1)
        self.assertIn("디스크 여유", got[0][1])

    def test_unreadable_or_missing_path_is_an_alert_not_silence(self):
        got = watchdog.disk_alerts([self.dir / "없는경로"], 1)
        self.assertEqual(len(got), 1)
        self.assertIn("못 읽음", got[0][1])

    def test_each_path_alerts_separately(self):
        with mock.patch.object(watchdog.shutil, "disk_usage", side_effect=[mock.Mock(free=10 * 2 ** 20), mock.Mock(free=5000 * 2 ** 20)]):
            got = watchdog.disk_alerts([self.dir / "a", self.dir / "b"], 1024)
        self.assertEqual([k for k, _ in got], ["watch:disk:a"])

    def test_db_integrity(self):
        ok = self.dir / "q.sqlite3"
        db = sqlite3.connect(ok)
        db.execute("CREATE TABLE t(x)")
        db.commit()
        db.close()
        self.assertEqual(watchdog.db_alerts([ok]), [])
        self.assertIn("없음", watchdog.db_alerts([self.dir / "none.sqlite3"])[0][1])
        bad = self.dir / "bad.sqlite3"
        bad.write_bytes(b"not a database" * 100)
        self.assertIn("못 읽음", watchdog.db_alerts([bad])[0][1])
        data = bytearray(ok.read_bytes())
        data[:] = data[:100] + b"\xff" * (len(data) - 100)
        torn = self.dir / "torn.sqlite3"
        torn.write_bytes(bytes(data))
        self.assertEqual(len(watchdog.db_alerts([torn])), 1)

    def test_cli_flags_add_lines_and_default_stays_as_before(self):
        import io
        from contextlib import redirect_stdout
        with mock.patch.object(watchdog, "check", return_value=[]):
            buf = io.StringIO()
            with redirect_stdout(buf):
                watchdog.main(["--disk", str(self.dir), "--min-free-mb", "999999999"])
            self.assertIn("디스크 여유", buf.getvalue())
            buf = io.StringIO()
            with redirect_stdout(buf):
                watchdog.main([])
            self.assertEqual(buf.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
