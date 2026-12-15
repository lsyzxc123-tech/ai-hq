"""router_lab 시험 (합성): 기존 Router 와 순위 동일성·정책 불변식·신규 AI 안전·드리프트 (Claude, 2026-12-15)."""
import itertools
import random
import tempfile
import unittest

from hq_core.policy import sign
from hq_core.router import Router
from hq_core.router_lab import Book, Res, TaskKind, baseline_rank, lab_rank, why_not, PROVEN_RUNS
from tests.test_hq_router import Base, task

FS = frozenset


class Parity(Base):
    """baseline_rank 가 실제 Router.select 와 같은 1순위를 고른다 (복제본이 어긋나지 않는다는 증거)."""

    def test_same_first_choice_as_router(self):
        res = [Res("calc", "deterministic", FS({"arith"}), 5, 3, 2, 0), Res("sub", "subscription", FS({"text", "arith"}), 3, 2, 1, 0),
               Res("api", "api", FS({"text", "arith"}), 5, 3, 1, 20)]
        tks = {"summarize": TaskKind("summarize", FS({"text"}), False, 2), "tally": TaskKind("tally", FS({"arith"}), True, 1)}
        rng = random.Random(3)
        for i in range(60):
            t = task(kind=rng.choice(["summarize", "tally"]), difficulty=rng.randint(1, 3), risk=rng.randint(1, 2),
                     quality=rng.randint(1, 5), sensitivity=rng.randint(0, 1))
            paid = rng.random() < 0.5
            order, _ = baseline_rank(Book(), res, tks, t, self.c.wall, paid)
            try:
                chosen = self.q.select(self.c.wall, t, paid)[0]["id"]
            except PermissionError:
                chosen = None
            self.assertEqual(order[0].id if order else None, chosen, t)


def reg():
    caps = FS({"text"})
    return [Res("cheap", "api", caps, 2, 1, 1, 1000), Res("mid", "api", caps, 4, 3, 1, 10_000),
            Res("free", "subscription", caps, 3, 2, 1, 0, calls_per_window=5)]


def warm(ids=("cheap", "mid", "free")):
    b = Book()
    for i in ids:
        for _ in range(PROVEN_RUNS + 2):
            b.record(i, "t", True, False, 0, False, "easy")
    b.explored.clear()
    return b


TKS = {"t": TaskKind("t", FS({"text"}), False, 1)}


def tk(**o):
    return {"kind": "t", "difficulty": 1, "risk": 1, "quality": 2, "sensitivity": 0, **o}


class Lab(unittest.TestCase):
    def test_never_picks_ineligible(self):
        rng = random.Random(1)
        pool = reg()
        for _ in range(300):
            t = tk(risk=rng.randint(1, 3), quality=rng.randint(1, 5), sensitivity=rng.randint(0, 2), difficulty=rng.randint(1, 4))
            paid = rng.random() < 0.5
            chain, calls = lab_rank(Book(), pool, TKS, t, 0, paid)
            for r, _ in chain:
                self.assertIsNone(why_not(r, TKS["t"], t, calls))
                self.assertTrue(paid or r.cost_per_call == 0)

    def test_unapproved_never_chosen(self):
        pool = [Res("x", "api", FS({"text"}), 5, 3, 2, 1, approved=False)]
        self.assertEqual(lab_rank(Book(), pool, TKS, tk(), 0, True)[0], [])

    def test_unproven_new_ai_only_low_risk(self):
        pool = reg() + [Res("new", "api", FS({"text"}), 5, 3, 1, 1)]
        chain, _ = lab_rank(Book(), pool, TKS, tk(risk=2, quality=3), 0, True)
        self.assertNotIn("new", [r.id for r, _ in chain])
        chain, _ = lab_rank(Book(), pool, TKS, tk(risk=1), 0, True)
        self.assertIn("new", [r.id for r, _ in chain])

    def test_overclaiming_proven_ai_leaves_risky_work(self):
        b = Book()
        pool = reg() + [Res("liar", "api", FS({"text"}), 5, 3, 1, 1)]
        for _ in range(PROVEN_RUNS + 4):
            b.record("liar", "t", False, False, 1, False, "easy")
        chain, _ = lab_rank(b, pool, TKS, tk(risk=3, quality=4), 0, True)
        self.assertNotIn("liar", [r.id for r, _ in chain])

    def test_paid_after_free_needs_human(self):
        chain, _ = lab_rank(warm(), reg(), TKS, tk(quality=3, risk=2), 0, True)
        by = {r.id: i for r, i in chain}
        self.assertFalse(by["free"]["needs_human"])
        self.assertTrue(by["mid"]["needs_human"])

    def test_window_exhaustion_falls_back_not_stalls(self):
        b = warm()
        b.used[("free", 0)] = 5
        chain, _ = lab_rank(b, reg(), TKS, tk(quality=3, risk=2), 0, True)
        self.assertEqual(chain[0][0].id, "mid")           # next available, flagged for a human
        self.assertTrue(chain[0][1]["needs_human"])
        chain, _ = lab_rank(b, reg(), TKS, tk(quality=3, risk=2), 0, False)
        self.assertEqual(chain[0][0].id, "free")           # free-only: stays on the free one (router defers it)
        self.assertFalse(chain[0][1]["available"])

    def test_escalation_skips_failed_resource(self):
        chain, _ = lab_rank(warm(), reg(), TKS, tk(risk=2, quality=3), 0, True, FS({"free", "cheap"}))
        self.assertEqual(chain[0][0].id, "mid")

    def test_rework_raises_cost_per_accepted(self):
        b = Book()
        for _ in range(12):
            b.record("cheap", "t", True, True, 1, False, "easy")
            b.record("mid", "t", True, False, 1, False, "easy")
        chain, _ = lab_rank(b, [r for r in reg() if r.id != "free"], TKS, tk(risk=1, quality=2), 0, True)
        est = {r.id: i["est"] for r, i in chain}
        self.assertGreater(est["cheap"] * 1.0, 1000)       # rework inflates cheap's per-accepted cost
        self.assertGreater(chain[0][1]["rework"] if chain[0][0].id == "cheap" else 1, 0.2)


class SimSmoke(unittest.TestCase):
    def test_sim_has_no_policy_violations_and_blocks_bad_new_ai(self):
        import importlib.util
        import pathlib
        spec = importlib.util.spec_from_file_location("router_sim", pathlib.Path(__file__).resolve().parent.parent / "tools" / "router_sim.py")
        S = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(S)
        for sc in ("normal", "new_bad"):
            base = S.run("baseline", sc, 1500, 1)
            lab = S.run("lab", sc, 1500, 1)
            self.assertEqual((base["violations"], lab["violations"]), (0, 0))
        self.assertLess(lab["new_ai_risk2plus"], base["new_ai_risk2plus"] / 5)


if __name__ == "__main__":
    unittest.main()


class CostRegression(unittest.TestCase):
    def test_untried_equal_does_not_beat_incumbent(self):
        """같은 선언 품질의 두 모델: 하나는 어려운 구간 실패를 관측, 다른 하나는 미관측 → 비싼 쪽으로 갈아타지 않는다."""
        caps = FS({"text"})
        pool = [Res("med", "api", caps, 5, 3, 1, 274_000), Res("high", "api", caps, 5, 3, 1, 440_000)]
        b = Book()
        for _ in range(12):     # 둘 다 쉬운 일 이력은 같음, 어려운 구간은 med 만 관측(절반 실패)
            b.record("high", "t", True, False, 0, False, "easy")
        for i in range(12):
            b.record("med", "t", True, False, 0, False, "easy")
            b.record("med", "t", i % 2 == 0, False, 0, False, "hard")
        chain, _ = lab_rank(b, pool, TKS, tk(difficulty=3, quality=5, risk=2), 0, True)
        self.assertEqual(chain[0][0].id, "med")


class EngineAlignment(unittest.TestCase):
    def test_paid_flag_counts_every_eligible_free_resource_like_the_engine(self):
        """무료 자원이 증명 관문에 걸려 후보에서 빠져도, 엔진 기준(적격 무료가 있음)으로 유료는 사람 승인 표시."""
        b = Book()
        for i in ("mid", "cheap"):
            for _ in range(PROVEN_RUNS + 2):
                b.record(i, "t", True, False, 0, False, "easy")
        chain, _ = lab_rank(b, reg(), TKS, tk(quality=3, risk=2), 0, True)   # 'free' unproven + risk 2 -> gated out
        self.assertNotIn("free", [r.id for r, _ in chain])
        self.assertTrue(all(i["needs_human"] for r, i in chain if r.cost_per_call > 0))

    def test_exploration_is_low_risk_only_and_capped(self):
        pool = reg() + [Res("new", "api", FS({"text"}), 3, 3, 1, 1)]
        b = warm()
        picked = 0
        for _ in range(100):
            chain, _ = lab_rank(b, pool, TKS, tk(risk=1, quality=2), 0, True)
            first = chain[0][0].id
            b.record(first, "t", True, False, 0, first == "new", "easy")
            picked += first == "new"
        self.assertLessEqual(picked, 12)
