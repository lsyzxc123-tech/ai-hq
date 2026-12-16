"""모델 라우터(hq_core.router) 경계 시험 — 결함 삽입에서 살아남던 경계 고정 (시험만, 합성·모의 시계, 네트워크 없음)."""
import unittest

from hq_core.router import COOLDOWN_MS
from tests.test_hq_router import Base, task


def frozen(q, unit="securities"):
    row = q.db.execute("SELECT frozen FROM unit_budgets WHERE unit=? AND frozen IS NOT NULL", (unit,)).fetchone()
    return row[0] if row else None


class Floors(Base):
    def test_no_floor_means_secret_and_highest_risk(self):
        eff = self.q._effective("securities", "unknown_action", task(risk=1, sensitivity=0))
        self.assertEqual((eff["sensitivity"], eff["risk"]), (2, 3))

    def test_floor_only_raises(self):
        self.admin("data_floor", unit="securities", action="mid", sensitivity=1, risk=2)
        self.assertEqual(self.q._effective("securities", "mid", task(risk=1, sensitivity=0))["risk"], 2)
        eff = self.q._effective("securities", "mid", task(risk=3, sensitivity=2))
        self.assertEqual((eff["sensitivity"], eff["risk"]), (2, 3))  # 선언이 더 높으면 그대로


class Availability(Base):
    def res(self, rid):
        return self.q.db.execute("SELECT * FROM resources WHERE id=?", (rid,)).fetchone()

    def test_circuit_open_until_now_is_available(self):
        now = self.c.wall
        self.q.db.execute("INSERT INTO resource_health VALUES(?,?,?)", ("sub", 0, now))
        ok, _, why = self.q._available(self.res("sub"), 2, now)
        self.assertTrue(ok, why)
        ok, until, why = self.q._available(self.res("sub"), 2, now - 1)
        self.assertEqual((ok, until, why), (False, now, "circuit open"))

    def test_window_exact_fill_is_allowed(self):
        self.assertTrue(self.q._available(self.res("sub"), 100, self.c.wall)[0])
        self.assertFalse(self.q._available(self.res("sub"), 101, self.c.wall)[0])

    def test_unexplored_success_rate_is_half(self):
        _, _, _, trace = self.q.select(self.c.wall, task(), True)
        cand = {c["id"]: c for c in trace["candidates"] if "success_pm" in c}
        self.assertEqual(cand["sub"]["success_pm"], 500)  # (0+1)/(0+2)
        self.q.db.execute("INSERT INTO resource_stats VALUES('sub','summarize',2,2,0)")
        _, _, _, trace = self.q.select(self.c.wall, task(), True)
        cand = {c["id"]: c for c in trace["candidates"] if "success_pm" in c}
        self.assertEqual(cand["sub"]["success_pm"], 750)  # (2+1)/(2+2)


class PaidFlag(Base):
    def test_cost_one_is_paid(self):
        self.resource("cheap", kind="api", caps=["text"], quality=5, risk=3, data=2, cost=1)
        _, _, _, trace = self.q.select(self.c.wall, task(), False)
        cand = {c["id"]: c for c in trace["candidates"]}
        self.assertEqual(cand["cheap"].get("excluded"), "paid not allowed")
        self.assertNotIn("excluded", cand["sub"])


class RerouteCost(Base):
    def setUp(self):
        super().setUp()
        self.admin("task_kind", kind="note", capabilities=["text"], deterministic_ok=False, base_calls=1)
        self.resource("cheap", kind="api", caps=["text"], quality=3, risk=3, data=1, cost=1)

    def withdraw_sub(self):
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0,
                      approved=False)

    def test_reroute_estimate_one_above_max_cost_denied(self):
        job, _ = self.req(t=task(kind="note"), max_cost=0)
        self.assertEqual(self.route(job), "sub")
        self.withdraw_sub()
        with self.assertRaises(PermissionError) as e:
            self.reroute(job)  # cheap 추정 1 > 서명한 최대 0
        self.assertIn("max_cost", str(e.exception))

    def test_reroute_estimate_equal_to_max_cost_allowed(self):
        job, _ = self.req(t=task(kind="note"), max_cost=1)
        self.withdraw_sub()
        self.assertEqual(self.reroute(job)[0], "cheap")

    def test_request_estimate_equal_to_max_cost_allowed(self):
        self.withdraw_sub()
        job, _ = self.req(t=task(kind="note"), max_cost=1)
        self.assertEqual(self.route(job), "cheap")
        with self.assertRaises(PermissionError):
            self.req("k2", t=task(kind="note"), max_cost=0)


class CallsReport(Base):
    def test_one_call_over_bound_freezes_unit(self):
        job, _ = self.req()
        bound = self.q.explain(job)["calls"]
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 1, cost=0, calls=bound + 1)
        self.assertEqual(frozen(self.q), "call overrun")

    def test_exact_calls_do_not_freeze(self):
        job, _ = self.req()
        bound = self.q.explain(job)["calls"]
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 1, cost=0, calls=bound)
        self.assertIsNone(frozen(self.q))

    def test_completion_without_count_freezes(self):
        self.req()
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 1, cost=0)
        self.assertEqual(frozen(self.q), "calls unknown")


class HalfOpen(Base):
    def test_probe_failing_at_exact_cooldown_end_reopens(self):
        job, _ = self.req()
        self.assertEqual(self.route(job), "sub")
        now = self.c.wall
        self.q.db.execute("INSERT INTO resource_health VALUES('sub',0,?)", (now,))  # 방금 식음 (open_until == now)
        c = self.q.claim(self.w)
        self.assertEqual(c[0], job)  # 시험 실행 1건
        self.q.act(c, "fail", cost=0)  # 같은 시각에 실패
        open_until = self.q.db.execute("SELECT open_until FROM resource_health WHERE resource='sub'").fetchone()[0]
        self.assertEqual(open_until, now + COOLDOWN_MS)

    def test_single_failure_on_closed_circuit_does_not_open(self):
        self.req()
        c = self.q.claim(self.w)
        self.q.act(c, "fail", cost=0)
        h = self.q.db.execute("SELECT failures,open_until FROM resource_health WHERE resource='sub'").fetchone()
        self.assertEqual((h[0], h[1]), (1, 0))


if __name__ == "__main__":
    unittest.main()
