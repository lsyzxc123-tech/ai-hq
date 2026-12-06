"""G-P5-BACKOFF (사용자 Phase 5·6 검토, 12-07): 반복 UNKNOWN·회로 재개방은 같은 속도로 다시 시험하지 않는다.
재개방마다 쿨다운 2배(상한), ESCALATE_AFTER 번째부터 본사 예외 보고(감사 circuit_escalate + 화면 경고)."""
from hq_core.connect import BACKOFF_MAX_MS, BACKOFF_WINDOW_MS, ESCALATE_AFTER, FAULT_LIMIT
from hq_core.router import COOLDOWN_MS

import test_hq_blame as tb
import test_hq_connect as tc
from test_hq_connect import HubBase, MEDIA, OWNER
from test_hq_router import AI


class Backoff(HubBase):
    run_job = tb.Blame.run_job
    strikes = tb.Blame.strikes
    view = tc.FailureIsolation.view

    def open_until(self):
        return self.q.db.execute("SELECT open_until FROM resource_health WHERE resource='sub'").fetchone()[0]

    def reopen(self, i):
        self.wait(self.open_until() - self.c.wall + 1_000)        # cooled down: half-open
        who, unit = (AI, "securities") if i % 2 else (MEDIA, "media")
        self.run_job(unit, f"p{i}", who, "fail")                  # the probe fails (UNKNOWN) → reopen
        return self.open_until() - self.c.wall

    def test_cooldown_doubles_per_reopen_up_to_cap_then_escalates(self):
        for i in range(FAULT_LIMIT):
            self.run_job("media", f"m{i}", MEDIA, "fail")
        self.assertEqual(self.open_until() - self.c.wall, COOLDOWN_MS)
        seen = [self.reopen(i) for i in range(6)]
        self.assertEqual(seen[:3], [COOLDOWN_MS * 2, COOLDOWN_MS * 4, COOLDOWN_MS * 8])
        self.assertTrue(all(b >= a for a, b in zip(seen, seen[1:])))
        self.assertLessEqual(max(seen), BACKOFF_MAX_MS)
        self.assertEqual(seen[-1], BACKOFF_MAX_MS)
        alerts = self.q.circuit_alerts()
        self.assertEqual([a["resource"] for a in alerts], ["sub"])
        self.assertGreaterEqual(alerts[0]["reopens"], ESCALATE_AFTER)
        esc = self.q.db.execute("SELECT detail FROM audit WHERE op='circuit_escalate' ORDER BY id").fetchall()
        self.assertIn('"UNKNOWN"', esc[-1][0])                    # 원인 분포 포함 (반복 UNKNOWN)
        self.assertTrue(any("circuit escalated: sub" in b for b in self.view(OWNER)["banners"]))
        self.assertEqual((self.state("media"), self.state("securities")), ("connected", "connected"))  # 부서 격리 아님
        self.assertTrue(self.q.verify_audit())

    def test_no_escalation_below_threshold_and_window_forgets(self):
        for i in range(FAULT_LIMIT):
            self.run_job("media", f"m{i}", MEDIA, "fail")
        for i in range(ESCALATE_AFTER - 2):
            self.reopen(i)
        self.assertEqual(self.q.circuit_alerts(), [])
        self.wait(BACKOFF_WINDOW_MS + 1_000)                       # 창 밖: 다시 기본 쿨다운부터
        self.assertEqual(self.reopen(9), COOLDOWN_MS)
        self.assertEqual(self.q.circuit_alerts(), [])

    def test_success_still_closes_and_one_probe_at_a_time(self):
        for i in range(FAULT_LIMIT):
            self.run_job("media", f"m{i}", MEDIA, "fail")
        self.reopen(0)
        self.wait(self.open_until() - self.c.wall + 1_000)
        self.req_unit("securities", "q1", AI)
        self.req_unit("securities", "q2", AI)
        probe = self.q.claim(self.w)
        self.assertIsNotNone(probe)
        self.assertIsNone(self.q.claim(self.w))                   # 제한적 복구: 시험 1건만
        self.q.act(probe, "complete", 1, cost=0, calls=2)
        self.assertEqual(self.strikes(), (0, 0))

