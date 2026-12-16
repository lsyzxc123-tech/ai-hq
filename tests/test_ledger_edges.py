"""승인 원장(ledger.check_rows) 경계 시험 — 결함 삽입에서 살아남던 경계 고정 (시험만, 소스 변경 없음).
합성 줄만, 파일·네트워크 없음, 시각은 모두 넣어 줌."""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import ledger  # noqa: E402

SHA = "d" * 40
TARGET = "ai-hq#5"
AT = "2026-12-15T00:00:00Z"
EXP = "2026-12-15T10:00:00Z"
NOW = datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class Rows:
    def __init__(self):
        self.rows = []

    def add(self, r):
        r = dict(r, seq=len(self.rows) + 1)
        self.rows.append(r)
        return r

    def approve(self, cost=1.0, task="t1", msg=None, at=AT, expires=EXP, decision="승인"):
        msg = msg or f"cmsg_m{len(self.rows):04d}abcdef"
        return self.add(ledger.approval_entry(task, msg, "req1", decision, "user", TARGET, SHA, "범위", cost, expires, at=at))

    def restore(self, at=AT):
        return self.add({"at": at, "kind": "복원", "source": "chat", "state": "COMPLETED"})

    def run(self, task="t1", state="RUNNING", at=AT, attempt="a1", **extra):
        return self.add(ledger.attempt_entry(task, attempt, state, TARGET, SHA, at=at, extra=extra))

    def check(self, cost=0, now=NOW, task="t1", attempt=None):
        return ledger.check_rows(self.rows, task, TARGET, SHA, now, cost, attempt)


class Cost(unittest.TestCase):
    def test_cost_just_above_approval_blocks(self):
        b = Rows()
        b.approve(cost=1.0)
        ok, why = b.check(cost=1.5)
        self.assertFalse(ok)
        self.assertIn("비용 범위 밖", why)

    def test_cost_equal_to_approval_passes(self):
        b = Rows()
        b.approve(cost=1.0)
        self.assertTrue(b.check(cost=1.0)[0])

    def test_unknown_run_cost_blocks_with_cost_reason(self):
        for ap in (1.0, "UNKNOWN"):
            with self.subTest(ap=ap):
                b = Rows()
                b.approve(cost=ap)
                ok, why = b.check(cost="UNKNOWN")
                self.assertFalse(ok)
                self.assertIn("비용 범위 밖", why)  # 모름 = 막힘 (예외로 우연히 막히는 게 아니라 비용 규칙으로)

    def test_unknown_approval_allows_only_zero(self):
        b = Rows()
        b.approve(cost="UNKNOWN")
        self.assertTrue(b.check(cost=0)[0])
        self.assertFalse(b.check(cost=0.01)[0])

    def test_negative_and_odd_costs_rejected(self):
        for v in (-1, -0.5, float("nan"), float("inf"), True, "1_0", " 1"):
            with self.subTest(v=v):
                with self.assertRaises(ledger.LedgerError):
                    ledger._cost(v)
        b = Rows()
        b.approve(cost=1.0)
        self.assertFalse(b.check(cost=-1)[0])
        self.assertEqual(ledger._cost("UNKNOWN"), "UNKNOWN")
        self.assertEqual(ledger._cost(None), "UNKNOWN")
        self.assertEqual(ledger._cost("2.5"), 2.5)

    def test_money_ok_shape(self):
        for v in (0, 0.0, 3, 2.5):
            self.assertTrue(ledger._money_ok(v), v)
        for v in (-1, -0.01, True, "1", None, float("nan"), float("inf")):
            self.assertFalse(ledger._money_ok(v), v)

    def test_negative_claim_amount_blocks(self):
        b = Rows()
        ap = b.approve(cost=1.0)
        b.run(state="RUNNING", via="claim", approval_seq=ap["seq"], cost_usd=-0.5, attempt="a1")
        b.run(state="FAILED", attempt="a1")
        ok, why = b.check(cost=0.1)
        self.assertFalse(ok)
        self.assertIn("금액 형식 불량", why)

    def test_cumulative_amount_boundary(self):
        b = Rows()
        ap = b.approve(cost=1.0)
        b.run(state="RUNNING", via="claim", approval_seq=ap["seq"], cost_usd=0.6, attempt="a1")
        b.run(state="FAILED", attempt="a1")
        self.assertTrue(b.check(cost=0.4)[0])
        self.assertFalse(b.check(cost=0.41)[0])


class Clock(unittest.TestCase):
    def test_run_row_from_the_future_blocks_beyond_skew(self):
        b = Rows()
        b.approve()
        b.run(task="other", state="COMPLETED", at=iso(NOW + ledger.SKEW + timedelta(seconds=1)))
        ok, why = b.check()
        self.assertFalse(ok)
        self.assertIn("시계 되감김", why)

    def test_run_row_within_skew_is_fine(self):
        b = Rows()
        b.approve()
        b.run(task="other", state="COMPLETED", at=iso(NOW + ledger.SKEW))
        self.assertTrue(b.check()[0])

    def test_approval_recorded_in_the_future_blocks(self):
        b = Rows()
        b.approve(at=iso(NOW + timedelta(minutes=6)), expires=iso(NOW + timedelta(hours=2)))
        ok, why = b.check()
        self.assertFalse(ok)
        self.assertIn("미래", why)

    def test_approval_within_skew_passes(self):
        b = Rows()
        b.approve(at=iso(NOW + ledger.SKEW), expires=iso(NOW + timedelta(hours=2)))
        self.assertTrue(b.check()[0])

    def test_expiry_instant_blocks(self):
        b = Rows()
        b.approve()
        exp = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        self.assertTrue(b.check(now=exp - timedelta(seconds=1))[0])
        self.assertFalse(b.check(now=exp)[0])


class Restore(unittest.TestCase):
    def test_approval_between_two_restores_is_void(self):
        b = Rows()
        b.restore()
        b.approve()
        b.restore()
        ok, why = b.check()
        self.assertFalse(ok)
        self.assertIn("복원", why)

    def test_approval_after_last_restore_passes(self):
        b = Rows()
        b.restore()
        b.restore()
        b.approve()
        self.assertTrue(b.check()[0])


class Replay(unittest.TestCase):
    def test_correction_of_earlier_decision_does_not_void_later_approval(self):
        b = Rows()
        first = b.approve(decision="거절")
        b.add({"at": AT, "kind": "정정", "source": "chat", "of": first["seq"]})
        b.approve()
        self.assertTrue(b.check()[0])

    def test_message_reused_twice_blocks(self):
        b = Rows()
        b.approve(msg="cmsg_sameabcdef01", task="t0")
        b.approve(msg="cmsg_sameabcdef01")
        ok, why = b.check()
        self.assertFalse(ok)
        self.assertIn("같은 원문", why)

    def test_ended_failure_before_new_approval_allows_retry(self):
        b = Rows()
        b.approve()
        b.run(state="RUNNING", attempt="a1")
        b.run(state="FAILED", attempt="a1", via="ended")
        self.assertFalse(b.check()[0])
        b.approve()
        self.assertTrue(b.check()[0])

    def test_tries_limit_boundary(self):
        b = Rows()
        ap = b.approve(cost="UNKNOWN")
        for i in range(ledger.MAX_TRIES - 1):
            b.run(state="RUNNING", via="claim", approval_seq=ap["seq"], cost_usd=0, attempt=f"a{i}")
            b.run(state="FAILED", attempt=f"a{i}")
        self.assertTrue(b.check()[0])
        b.run(state="RUNNING", via="claim", approval_seq=ap["seq"], cost_usd=0, attempt="last")
        b.run(state="FAILED", attempt="last")
        ok, why = b.check()
        self.assertFalse(ok)
        self.assertIn("시도함", why)

    def test_other_target_blocks(self):
        b = Rows()
        b.approve()
        ok, why = ledger.check_rows(b.rows, "t1", "ai-hq#6", SHA, NOW, 0)
        self.assertFalse(ok)
        self.assertIn("대상", why)

    def test_missing_cost_and_short_sha_block(self):
        b = Rows()
        b.approve()
        self.assertFalse(ledger.check_rows(b.rows, "t1", TARGET, SHA, NOW, None)[0])
        self.assertFalse(ledger.check_rows(b.rows, "t1", TARGET, SHA[:12], NOW, 0)[0])

    def test_garbage_row_fails_closed(self):
        ok, why = ledger.check_rows([None], "t1", TARGET, SHA, NOW, 0)
        self.assertFalse(ok)
        self.assertIn("막음", why)


class Expiry(unittest.TestCase):
    def test_exactly_72h_is_allowed_and_one_second_more_is_not(self):
        at = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
        r = ledger.approval_entry("t1", "cmsg_abcdefgh01", "r", "승인", "user", TARGET, SHA, "s", 0,
                                  iso(at + timedelta(hours=72)), at=iso(at))
        self.assertIsNone(ledger._row_problem(r))
        with self.assertRaises(ledger.LedgerError):
            ledger.approval_entry("t1", "cmsg_abcdefgh01", "r", "승인", "user", TARGET, SHA, "s", 0,
                                  iso(at + timedelta(hours=72, seconds=1)), at=iso(at))

    def test_effective_expiry_is_the_earlier_of_expires_and_72h(self):
        at = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
        b = Rows()
        b.approve(at=iso(at), expires=iso(at + timedelta(hours=1)))
        self.assertFalse(b.check(now=at + timedelta(hours=2))[0])


if __name__ == "__main__":
    unittest.main()
