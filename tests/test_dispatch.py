"""hq_dispatch 통합 시험 (합성): 라우터 lab + 예산 계층 + 서버 압력 + 중복 + 그림자 비교 (Claude, 2026-12-15)."""
import importlib
import random
import unittest

from hq_dispatch.dispatch import Dispatcher, MICRO, RUN, DEFER, DUPLICATE, NEEDS_APPROVAL, DENIED
from tests.test_hq_router import Base, task as rtask

R = lambda **k: dict({"approved": True, "quality": 3, "max_risk": 2, "data_max": 1, "cost_per_call": 0,
                      "calls_per_window": 1000, "calls_left": 1000, "reset_at": 0, "caps": ["text"]}, **k)


def pool(sub=40, api=50_000):
    return [R(id="sub", kind="subscription", calls_per_window=sub, calls_left=sub, reset_at=18_000, caps=["text", "arith"]),
            R(id="api", kind="api", quality=5, max_risk=3, cost_per_call=api, caps=["text", "arith"]),
            R(id="calc", kind="deterministic", quality=5, max_risk=3, data_max=2, caps=["arith"])]


HIST = [{"resource": r, "kind": k, "runs": 12, "success_pm": 900} for r in ("sub", "api") for k in ("write", "tally")] + \
       [{"resource": "calc", "kind": "tally", "runs": 12, "success_pm": 1000}]


def T(i, **o):
    return dict({"id": "t%d" % i, "project": "pta", "kind": "write", "caps": ["text"], "quality": 3, "risk": 1,
                 "sensitivity": 0, "calls": 1, "value": 50}, **o)


ACTIVE = {"pta": "active", "sec": "active", "chart": "active"}
CAPS = {"pta": 10**9, "sec": 10**9, "chart": 10**9}


def disp(**kw):
    kw.setdefault("unit_status", ACTIVE)
    kw.setdefault("unit_caps", CAPS)
    kw.setdefault("allow_paid", True)      # tests of the paid paths; the default (False) has its own test below
    d = Dispatcher(pool(**{k: kw.pop(k) for k in list(kw) if k in ("sub", "api")}), **kw)
    d.seed(HIST)
    return d


class Dispatch(unittest.TestCase):
    def test_free_first_then_defer_inside_deadline(self):
        d = Dispatcher(pool(sub=2)[:1] + pool()[2:], unit_status=ACTIVE)    # free resources only: nothing paid to fall back on
        d.seed(HIST)
        self.assertEqual([d.decide(T(i))["status"] for i in range(2)], [RUN, RUN])
        out = d.decide(T(9, deadline_s=86_400))
        self.assertEqual((out["status"], out["reason"], out["retry_at"]), (DEFER, "window exhausted", 18_000))

    def test_paid_fallback_needs_approval_until_approved(self):
        d = disp(sub=1)
        d.decide(T(0))
        self.assertEqual(d.decide(T(1, deadline_s=60))["status"], NEEDS_APPROVAL)
        d2 = disp(sub=1, approved_ids={"t1"})
        d2.decide(T(0))
        self.assertEqual(d2.decide(T(1, deadline_s=60))["status"], RUN)

    def test_duplicate_input_planned_once(self):
        d = disp()
        a, b = d.decide(T(1, input_hash="h")), d.decide(T(2, input_hash="h"))
        self.assertEqual((a["status"], b["status"]), (RUN, DUPLICATE))

    def test_server_critical_defers_all_but_essential(self):
        d = disp(pressure_slots=0)
        self.assertEqual(d.decide(T(1))["status"], DEFER)
        self.assertEqual(d.decide(T(2, essential=True))["status"], RUN)

    def test_deterministic_code_preferred(self):
        d = disp()
        out = d.decide(T(1, kind="tally", caps=["arith"], deterministic_ok=True))
        self.assertEqual(out["resource"], "calc")

    def test_budget_tiers(self):
        for total, essential, want in [(63_950_000, False, DENIED), (63_950_000, True, RUN),
                                       (79_990_000, True, NEEDS_APPROVAL), (99 * MICRO, True, NEEDS_APPROVAL)]:
            d = disp(sub=1, spend_total=total, approved_ids=set())
            d.decide(T(0))
            t = T(1, essential=essential, quality=5, risk=3, deadline_s=60, calls=2)
            out = d.decide(t)
            self.assertEqual(out["status"], want if want != RUN else RUN, (total, essential, out))

    def test_hard_ceiling_and_project_cap(self):
        d = disp(spend_total=100 * MICRO - 1000, approved_ids={"t1"})
        self.assertEqual(d.decide(T(1, quality=5, risk=3, calls=1))["status"], DENIED)
        d = disp(unit_caps={"pta": 10_000}, approved_ids={"t1"})
        self.assertEqual(d.decide(T(1, quality=5, risk=3))["reason"], "project cap")
        d = disp(unit_caps={}, approved_ids={"t1"})
        self.assertEqual(d.decide(T(1, quality=5, risk=3))["reason"], "no project cap row")

    def test_unknown_or_inactive_unit_is_denied(self):
        d = disp(unit_status={"pta": "quarantined"})
        self.assertEqual(d.decide(T(1))["reason"], "unit not active: quarantined")
        self.assertEqual(d.decide(T(2, project="ghost"))["reason"], "unit not active: UNKNOWN")

    def test_no_history_means_unproven_for_risky_work(self):
        d = Dispatcher(pool(), unit_status=ACTIVE)
        self.assertEqual(d.decide(T(1, risk=2))["status"], DENIED)   # no seed: nothing proven, fail closed
        self.assertEqual(d.decide(T(2, risk=1))["status"], RUN)

    def test_never_exceeds_window_or_ceiling_fuzz(self):
        rng = random.Random(7)
        d = disp(sub=15, spend_total=60 * MICRO, approved_ids={"t%d" % i for i in range(0, 400, 3)})
        for i in range(400):
            t = T(i, quality=rng.choice([2, 3, 5]), risk=rng.choice([1, 2, 3]), calls=rng.choice([1, 2]),
                  essential=rng.random() < 0.1, input_hash=rng.choice([None, "a", "b"]), deadline_s=rng.choice([60, 86_400]))
            d.decide(t)
        self.assertLessEqual(d.total, 100 * MICRO)
        self.assertTrue(all(v >= 0 for v in d.left.values()))

    def test_outcome_feedback_moves_choice_away_from_a_failing_free_resource(self):
        d = Dispatcher(pool() + [R(id="sub2", kind="subscription", caps=["text", "arith"])], unit_status=ACTIVE)
        d.seed(HIST + [{"resource": "sub2", "kind": "write", "runs": 12, "success_pm": 900}])
        first = d.decide(T(1, quality=2))["resource"]
        for _ in range(30):
            d.outcome({"resource": first}, T(1), False)
        self.assertNotEqual(d.decide(T(2, quality=2))["resource"], first)


class NoPaidWithoutApproval(unittest.TestCase):
    """통합 지시 5: 무료 자원 소진을 이유로 승인 없이 유료 자원을 쓰지 않는다 / 정형 코드로 되는 일은 AI 를 부르지 않는다."""

    def run_fuzz(self, allow_paid, approved):
        rng = random.Random(11)
        d = Dispatcher(pool(sub=12), unit_status=ACTIVE, unit_caps=CAPS, allow_paid=allow_paid, approved_ids=approved)
        d.seed(HIST)
        out = []
        for i in range(500):
            arith = rng.random() < 0.3
            t = T(i, kind="tally" if arith else "write", caps=["arith"] if arith else ["text"], deterministic_ok=arith,
                  quality=rng.choice([2, 3, 5]), risk=rng.choice([1, 2, 3]), calls=rng.choice([1, 2]),
                  deadline_s=rng.choice([60, 86_400]), input_hash=rng.choice([None] + ["h%d" % rng.randint(0, 40)]))
            out.append((t, d.decide(t)))
        return d, out

    def test_paid_never_runs_without_approval_by_default(self):
        d, out = self.run_fuzz(False, set())
        paid = [it for _, it in out if it["status"] == RUN and it["resource"] == "api"]
        self.assertEqual(paid, [])
        self.assertEqual(d.total, 0)                                   # no money planned at all

    def test_paid_runs_only_for_approved_tasks_when_enabled_but_free_was_possible(self):
        ids = {"t%d" % i for i in range(0, 500, 7)}
        _, out = self.run_fuzz(True, ids)
        for t, it in out:
            if it["status"] == RUN and it["resource"] == "api":
                # either approved by a human, or no free resource could have taken it (engine meaning)
                self.assertTrue(t["id"] in ids or t["quality"] > 3 or t["risk"] > 2, (t, it))

    def test_code_handles_arithmetic_without_ai(self):
        _, out = self.run_fuzz(False, set())
        tally = [it for t, it in out if t["kind"] == "tally" and it["status"] == RUN]
        self.assertTrue(tally and all(it["resource"] == "calc" for it in tally))


class Shadow(Base):
    def test_shadow_records_router_divergence_without_changing_decisions(self):
        d = Dispatcher([R(id="sub", kind="subscription", caps=["text", "arith"]),
                        R(id="api", kind="api", quality=5, max_risk=3, cost_per_call=20, caps=["text", "arith"])],
                       unit_status=ACTIVE, unit_caps=CAPS)
        d.seed([{"resource": r, "kind": "summarize", "runs": 12, "success_pm": 900} for r in ("sub", "api")])
        t = T(1, kind="summarize")
        pick = self.q.select(self.c.wall, rtask(kind="summarize", difficulty=1, risk=1, quality=3), True)[0]["id"]
        out = d.decide(t, router_pick=pick if pick in ("sub", "api") else "sub")
        self.assertIn("shadow", out)
        self.assertEqual(out["status"], RUN)


class Parity317(unittest.TestCase):
    """hq_resource(#317) 가 main 에 들어오면 같은 업무 흐름에서 상태가 같은지 대조한다. 지금은 없으면 건너뜀."""

    def test_same_statuses_as_planner_when_present(self):
        try:
            planner = importlib.import_module("hq_resource.planner")
            sim = importlib.import_module("hq_resource.sim")
        except ImportError:
            self.skipTest("hq_resource not on this HEAD (#317 unmerged)")
        tasks = sim.workload(seed=1, n=60)
        res = sim.resources()
        import inspect
        extra = {"unit_status": ACTIVE} if "unit_status" in inspect.signature(planner.plan).parameters else {}  # #341 규칙이 있을 때만
        want = planner.plan(tasks, res, planner.budget_state(0), unit_caps=CAPS, **extra)["items"]
        d = Dispatcher(res, unit_status=ACTIVE, unit_caps=CAPS, allow_paid=True)
        d.seed([{"resource": r["id"], "kind": k, "runs": 12, "success_pm": 950} for r in res for k in ("write", "tally")])
        got = [d.decide(t)["status"] for t in sorted(tasks, key=lambda t: (tuple(-x for x in planner.priority(t)), t["id"]))]
        same = sum(1 for a, b in zip(want, got) if a["status"] == b)
        self.assertGreaterEqual(same / len(got), 0.9)


if __name__ == "__main__":
    unittest.main()


class ShadowAdapter(Base):
    """flow/v1 ④: 실제 Router 의 자원·통계에서 읽어 lab 의 그림자 선택을 낸다. Router 상태는 바뀌지 않는다."""

    def test_shadow_reads_router_and_changes_nothing(self):
        from hq_dispatch.shadow import shadow
        t = rtask(kind="summarize", difficulty=1, risk=1, quality=3)
        job, _ = self.req("k1", t, allow_paid=True)
        routed = self.route(job)
        before = self.q.db.execute("SELECT COUNT(*) FROM routes").fetchone()[0], self.q.explain(job)
        s = shadow(self.q, self.q.explain(job)["task"], self.c.wall, True, routed)
        self.assertEqual(s["authority"], "none")
        self.assertIn(s["lab"], ("sub", "api", "calc"))
        self.assertEqual((self.q.db.execute("SELECT COUNT(*) FROM routes").fetchone()[0], self.q.explain(job)), before)

    def test_shadow_respects_unapproved_resource(self):
        from hq_dispatch.shadow import shadow
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0, approved=False)
        s = shadow(self.q, rtask(kind="summarize", risk=1, quality=3), self.c.wall, True)
        self.assertNotEqual(s["lab"], "sub")
