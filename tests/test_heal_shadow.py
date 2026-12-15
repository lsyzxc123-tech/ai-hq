"""heal SHADOW(예약 지연: 업무 실행 vs 예약 시스템 분리) 시험 — 네트워크 없음. 기존 알림·깨우기는 그대로여야 한다."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import heal  # noqa: E402

NOW = datetime(2026, 12, 11, 0, 13, tzinfo=timezone.utc)


def run(rid, hours_ago, event="schedule", concl="success", branch="main", path="daily.yml", status="completed"):
    iso = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": rid, "workflow_id": 1, "name": "daily", "path": f".github/workflows/{path}", "event": event, "status": status,
            "conclusion": concl, "run_attempt": 1, "head_branch": branch, "created_at": iso, "updated_at": iso, "run_started_at": iso}


# 기존 판정이 'late' 가 되는 모양: 예약 이벤트가 8시간 간격으로 오다가 20.5시간째 없음 (임계 20시간, 이번 회차에 새로 늦어짐)
SCHED = [run(10 + i, 20.5 + 8 * i) for i in range(4)]


import base64  # noqa: E402

CRON_FILE = base64.b64encode('on:\n  schedule:\n    - cron: "13 22 * * *"\n'.encode()).decode()  # 예정 22:13 UTC → 2시간 전 실행이 정시 깨우기


def go(extra, jobs=lambda rid: [{"conclusion": "success"}], repo="price-tag-atlas-pipeline", sched_concl="success", cron=CRON_FILE):
    sched = [dict(r, conclusion=sched_concl) for r in SCHED]
    runs = sorted(sched + extra, key=lambda r: r["created_at"], reverse=True)
    posts = []

    def get(path):
        if "/contents/" in path:
            return {"content": cron} if cron else None
        if "/jobs" in path:
            j = jobs(int(path.split("/runs/")[1].split("/")[0]))
            return None if j is None else {"jobs": j}
        return {"workflow_runs": runs}
    log, alerts = heal.run_round([repo], set(), get, lambda p: posts.append(p) or True, NOW)
    return log, alerts, posts


class HealShadow(unittest.TestCase):
    def shadow(self, log):
        return [l for l in log if "SHADOW" in l]

    def test_dispatch_work_counts_and_false_late_alert_suppressed(self):
        log, alerts, posts = go([run(99, 2, event="workflow_dispatch")])
        s = self.shadow(log)
        self.assertEqual(len(s), 1)
        self.assertIn("업무 OK", s[0])
        self.assertIn("불일치", s[0])
        self.assertEqual(alerts, [])  # 업무 OK = 오탐 → 알림 생략(승격 12-14)
        self.assertEqual(posts, [])
        self.assertTrue(any("알림 생략" in l for l in log))

    def test_no_work_stays_late_and_matches(self):
        log, alerts, _ = go([], sched_concl="cancelled")
        s = self.shadow(log)
        self.assertEqual(len(s), 1)
        self.assertIn("업무 NONE", s[0])
        self.assertEqual(len(alerts), 1)
        # 예약 실행이 성공했어도 오래됐으면 업무도 LATE (같은 임계값)
        self.assertIn("업무 LATE", self.shadow(go([])[0])[0])

    def test_old_dispatch_beyond_same_threshold_is_late(self):
        s = self.shadow(go([run(98, 26, event="workflow_dispatch")])[0])[0]
        self.assertIn("업무 LATE", s)
        self.assertIn("일치", s)

    def test_failed_cancelled_skipped_and_other_branch_not_counted(self):
        extra = [run(90, 1, event="workflow_dispatch", concl="failure"), run(91, 1, event="workflow_dispatch", concl="cancelled"),
                 run(92, 1, event="workflow_dispatch", concl="skipped"), run(93, 1, event="workflow_dispatch", branch="x"),
                 run(94, 1, event="pull_request"), run(95, 1, event="workflow_dispatch", path="other.yml")]
        self.assertIn("업무 NONE", self.shadow(go(extra, sched_concl="cancelled")[0])[0])

    def test_skipped_job_run_not_counted(self):
        log, _, _ = go([run(97, 2, event="workflow_dispatch")], jobs=lambda rid: [{"conclusion": "success"}, {"conclusion": "skipped"}], sched_concl="cancelled")
        self.assertIn("업무 NONE", self.shadow(log)[0])

    def test_manual_dispatch_off_slot_not_counted(self):
        # 예정 시각(22:13)과 상관없는 시각의 수동 시험 실행 → 업무로 안 셈 → 알림 유지
        log, alerts, _ = go([run(89, 5, event="workflow_dispatch")], sched_concl="cancelled")
        self.assertIn("업무 NONE", self.shadow(log)[0])
        self.assertEqual(len(alerts), 1)

    def test_empty_run_not_counted(self):
        # 작업(job)이 하나도 없이 끝난 실행·취소된 작업이 섞인 실행 = 빈 실행
        for jobs in ([], [{"conclusion": "success"}, {"conclusion": "cancelled"}]):
            log, alerts, _ = go([run(88, 2, event="workflow_dispatch")], jobs=lambda rid, j=jobs: j, sched_concl="cancelled")
            self.assertIn("업무 NONE", self.shadow(log)[0])
            self.assertEqual(len(alerts), 1)

    def test_cron_unreadable_is_unknown_and_alert_kept(self):
        log, alerts, _ = go([run(87, 2, event="workflow_dispatch")], sched_concl="cancelled", cron=None)
        self.assertIn("업무 UNKNOWN", self.shadow(log)[0])
        self.assertEqual(len(alerts), 1)

    def test_jobs_lookup_failure_is_unknown_not_ok(self):
        log, alerts, _ = go([run(96, 2, event="workflow_dispatch")], jobs=lambda rid: None, sched_concl="cancelled")
        self.assertIn("업무 UNKNOWN", self.shadow(log)[0])
        self.assertEqual(len(alerts), 1)

    def test_threshold_and_alert_text_not_loosened(self):
        p = heal.problems("r", sorted(SCHED, key=lambda r: r["created_at"], reverse=True), NOW)
        late = [x for x in p if x["kind"] == "late"][0]
        self.assertAlmostEqual(late["thr_h"], 20.0, places=1)  # 2.5 × 중앙값 8시간 — 그대로

    def test_no_shadow_when_not_late(self):
        fresh = [run(50, 1, event="schedule")] + SCHED
        runs = sorted(fresh, key=lambda r: r["created_at"], reverse=True)
        log, alerts = heal.run_round(["r"], set(), lambda p: {"workflow_runs": runs}, lambda p: True, NOW)
        self.assertEqual([l for l in log if "SHADOW" in l], [])


if __name__ == "__main__":
    unittest.main()
