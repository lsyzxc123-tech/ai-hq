"""예약 '안 돔' 판정의 오탐 방지 (12-15 실측 패턴). 정상으로 길게 비는 틈(주말·밤사이)은 경보가 아니다."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import heal  # noqa: E402

NOW = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc)


def _runs(times):
    return [{"workflow_id": 1, "name": "w", "path": ".github/workflows/w.yml", "event": "schedule", "status": "completed",
             "conclusion": "success", "head_branch": "main", "created_at": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
             "updated_at": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "run_started_at": t.strftime("%Y-%m-%dT%H:%M:%SZ")} for t in times]


# 실적 엔진: 평일만 도는 일일 실행 (12-04~12-12 실측 모양, 최신순), 마지막 뒤 65시간
WEEKDAY = [NOW - timedelta(hours=65 + h) for h in (0, 24, 50, 78, 102, 179, 203)]
# PTA: 낮에 몰려 돌고 밤사이 비는 모양, 마지막 뒤 13시간
DAYTIME = [NOW - timedelta(hours=13 + h) for h in (0, 3, 6, 7, 24, 27, 30)]


class SilenceThreshold(unittest.TestCase):
    def test_weekend_and_overnight_are_not_late(self):
        for ts in (WEEKDAY, DAYTIME):
            self.assertEqual([p for p in heal.problems("r", _runs(ts), NOW) if p["kind"] == "late"], [])

    def test_real_silence_still_alerts(self):
        # 같은 모양이어도 최대 틈의 1.1배를 넘기면 여전히 경보
        ts = [NOW - timedelta(hours=100 + h) for h in (0, 24, 50, 78, 102, 179, 203)]
        self.assertTrue([p for p in heal.problems("r", _runs(ts), NOW) if p["kind"] == "late"])

    def test_regular_hourly_unchanged(self):
        ts = [NOW - timedelta(hours=5 + h) for h in range(7)]
        self.assertTrue([p for p in heal.problems("r", _runs(ts), NOW) if p["kind"] == "late"])
        self.assertEqual(heal.silence_threshold_h([1.0] * 6), 2.5)


if __name__ == "__main__":
    unittest.main()
