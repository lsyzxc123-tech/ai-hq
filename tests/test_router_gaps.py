"""라우터 사실 대조 시험 (합성, 2026-12-18 야간 7번).

FIX_* : 이번 패치로 고친 것. 패치 전 main 에서는 FAIL, 패치 뒤 PASS.
GAP_* : 고치지 않고 남긴 빈칸을 '현재 동작 그대로' 기록. PASS = 빈칸이 아직 있다는 뜻(고치면 이 시험을 바꾼다).
"""
import unittest

from hq_core import router as R
from hq_core.router_lab import Book, Res, TaskKind, lab_rank, why_not
from hq_resource import planner
from tests.test_hq_router import Base, task

FS = frozenset
HOUR = 3_600_000


class FixCostUnverified(Base):
    """종량제(api) 자원 행의 단가가 0 이면 '무료'가 아니라 비용 미확인이다 → 어떤 경로로도 고르지 않는다."""

    def test_router_never_selects_unpriced_api(self):
        self.admin("resource", id="api", kind="api", provider="anthropic", model="api", capabilities=["text", "arith"],
                   quality=5, max_risk=3, data_max=1, cost_per_call=0, window_ms=60_000, calls_per_window=100,
                   needs_approval=False, approved=True)
        t = task(quality=5)  # sub(quality 3) 는 못 받음 → 남는 후보는 단가 0 api 뿐
        for paid in (False, True):
            with self.assertRaises(PermissionError):
                self.q.select(self.c.wall, t, paid)
        _, _, _, trace = self.q.select(self.c.wall, task(quality=3), False)
        self.assertIn({"id": "api", "excluded": "cost unverified"}, trace["candidates"])

    def test_lab_and_planner_agree(self):
        tk = TaskKind("summarize", FS({"text"}), False, 1)
        api0 = Res("api", "api", FS({"text"}), 5, 3, 2, 0)
        self.assertEqual(why_not(api0, tk, task(quality=5), 1), "cost unverified")
        res = {"id": "api", "kind": "api", "approved": True, "caps": ["text"], "quality": 5, "max_risk": 3,
               "data_max": 2, "cost_per_call": 0, "calls_per_window": 10, "calls_left": 10}
        t = {"caps": ["text"], "quality": 3, "risk": 1, "sensitivity": 0, "calls": 1}
        self.assertEqual(planner._fits(res, t), "cost unverified")

    def test_priced_api_unchanged(self):
        # 단가가 있는 api 는 예전과 같다: allow_paid=False 면 제외, True 면 선택 가능
        t = task(quality=5)
        with self.assertRaises(PermissionError):
            self.q.select(self.c.wall, t, False)
        self.assertEqual(self.q.select(self.c.wall, t, True)[0]["id"], "api")


class FixIndependentReview(unittest.TestCase):
    """독립 검토: 구현자와 같은 공급자(provider)는 후보에서 빠지고, 없으면 빈 목록(같은 공급자로 되돌아가지 않음)."""

    def setUp(self):
        caps = FS({"text"})
        self.res = [Res("opus", "subscription", caps, 5, 3, 2, 0, provider="anthropic"),
                    Res("gpt", "subscription", caps, 4, 3, 2, 0, provider="openai"),
                    Res("noprov", "subscription", caps, 5, 3, 2, 0)]
        self.tks = {"review": TaskKind("review", caps, False, 1)}

    def test_excludes_implementer_provider(self):
        chain, _ = lab_rank(Book(), self.res, self.tks, task(kind="review", quality=4, risk=1), 0, False,
                            independent_of=FS({"anthropic"}))
        self.assertEqual([r.id for r, _ in chain], ["gpt"])

    def test_no_independent_resource_is_empty_not_fallback(self):
        chain, _ = lab_rank(Book(), self.res, self.tks, task(kind="review", quality=5, risk=1), 0, False,
                            independent_of=FS({"anthropic"}))
        self.assertEqual(chain, [])   # gpt(quality 4) 는 못 받음 → 같은 공급자로 되돌아가지 않는다

    def test_default_unchanged(self):
        chain, _ = lab_rank(Book(), self.res, self.tks, task(kind="review", quality=4, risk=1), 0, False)
        self.assertEqual(len(chain), 3)


class GapsStillOpen(Base):
    """고치지 않은 빈칸 (router.py 구조 변경이라 A등급 — 보고서 '승인 필요')."""

    def test_gap_429_is_generic_failure_short_cooldown(self):
        # 429(구독 창 소진)를 일반 실패와 구분하지 않는다: 연속 3번 실패해야 열리고, 열려도 60초뿐(창 재설정 시각 아님)
        self.assertEqual((R.FAILURES_TO_OPEN, R.COOLDOWN_MS), (3, 60_000))
        self.assertEqual(self.q._cooldown("sub", self.c.wall), R.COOLDOWN_MS)

    def test_gap_window_is_epoch_aligned_and_own_calls_only(self):
        # 5시간 창이 '첫 사용부터'가 아니라 시계 기준 고정 칸이다. 창 끝 1분 전에 다 써도 1분 뒤 새 창으로 본다.
        self.resource("max", kind="subscription", caps=["text"], quality=4, risk=2, data=1, cost=0,
                      window_ms=5 * HOUR, calls=10)
        now = self.c.wall - self.c.wall % (5 * HOUR) + 5 * HOUR - 60_000
        self.q.db.execute("INSERT INTO resource_usage VALUES(?,?,?)", ("max", now - now % (5 * HOUR), 10))
        res = self.q.db.execute("SELECT * FROM resources WHERE id='max'").fetchone()
        self.assertFalse(self.q._available(res, 2, now)[0])
        self.assertTrue(self.q._available(res, 2, now + 120_000)[0])   # 실제 구독은 첫 사용 뒤 5시간 동안 막힘

    def test_gap_same_subscription_rows_have_separate_windows(self):
        # Sonnet·Opus 가 같은 Max 구독 한도를 나눠 쓰는데, 행마다 창이 따로라 한쪽 소진 시 다른 쪽을 '가용'으로 본다
        for rid in ("sonnet", "opus"):
            self.resource(rid, kind="subscription", caps=["text"], quality=4, risk=2, data=1, cost=0,
                          window_ms=5 * HOUR, calls=10)
        start = self.c.wall - self.c.wall % (5 * HOUR)
        self.q.db.execute("INSERT INTO resource_usage VALUES(?,?,?)", ("opus", start, 10))
        best = self.q.select(self.c.wall, task(quality=4), False)[0]
        self.assertEqual(best["id"], "sonnet")

    def test_gap_task_cannot_express_independence(self):
        # 업무 칸은 5개 고정: '구현자 공급자'·'독립 검토 필요'를 담을 칸이 없다
        with self.assertRaises(ValueError):
            R.check_task(dict(task(), independent_of="anthropic"))

    def test_gap_no_daily_bundle_or_async_wake(self):
        # 자원 행에 '하루 묶음 상한'·'깨우기 누락'·'비동기 응답' 칸이 없다 (GPT 는 이벤트로만 깨움)
        cols = [r[1] for r in self.q.db.execute("PRAGMA table_info(resources)")]
        self.assertFalse({"per_day", "bundles_per_day", "miss_rate", "async"} & set(cols))


if __name__ == "__main__":
    unittest.main()
