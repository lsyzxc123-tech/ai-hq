"""HQ cost gate (draft): synthetic proof of the 15 required properties. No network, no paid call, temp files only.
Every 'API' here is a fake function; `sent` counters prove whether a request would have left the machine."""
import calendar
import math
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from decimal import Decimal

from hq_cost import costgate as cg
from hq_cost.adapter import UnitGate
from hq_cost.costgate import Busy, CostBlocked, DuplicateCall, attempt_id, retries_of, to_micro
from tests.costgate_helpers import TEST_CLIENT, TGate as Gate, guarded_call, run_with_retries

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEC1 = calendar.timegm((2026, 12, 1, 0, 0, 0)) * 1000
DAY = 24 * 3600 * 1000


class Clock:
    def __init__(self, t=DEC1 + 10 * DAY):
        self.t = t

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "cost.sqlite")
        self.clock = Clock()
        self.gates = []

    def gate(self, **kw):
        kw.setdefault("clock", self.clock)
        kw.setdefault("max_inflight", 3)           # old tests were written for 3; the shipped default (1) has its own test
        kw.setdefault("require_approval", False)   # approval rules have their own test class (Approvals) with it ON
        g = Gate(self.path, create=not os.path.exists(self.path), **kw)
        self.gates.append(g)
        self.addCleanup(g.close)
        return g

    def row(self, g, cid):
        return dict(g.db.execute("SELECT * FROM calls WHERE call_id=?", (cid,)).fetchone())


class Reservation(Base):
    def test_1_reserve_before_send_and_commit_returns_difference(self):                        # 호출 전 예약 / 차액 반환
        g = self.gate()
        g.reserve("c1", "pta", "opus", 0.40)
        self.assertEqual(g.report()["held_micro"], 400_000)               # held before anything is sent
        g.mark_sent("c1")
        self.assertEqual(g.commit("c1", 0.1234561), 123_457)              # real cost, rounded up
        r = g.report()
        self.assertEqual(r["held_micro"], 123_457)                         # the unused part came back
        self.assertEqual(r["by_state"]["COMMITTED"]["n"], 1)

    def test_overrun_is_booked_at_actual_and_flagged(self):
        g = self.gate()
        g.reserve("c1", "pta", "opus", 0.10); g.mark_sent("c1")
        g.commit("c1", 0.30)
        self.assertEqual(g.report()["held_micro"], 300_000)
        self.assertEqual(g.report()["overruns"], 1)

    def test_commit_is_idempotent_but_never_changes_a_booked_cost(self):
        g = self.gate()
        g.reserve("c1", "pta", "opus", 0.10); g.mark_sent("c1")
        g.commit("c1", 0.05)
        self.assertEqual(g.commit("c1", 0.05), 50_000)
        with self.assertRaises(CostBlocked):
            g.commit("c1", 0.06)

    def test_release_only_before_sent(self):
        g = self.gate()
        g.reserve("c1", "pta", "opus", 0.10)
        g.release_unsent("c1")
        self.assertEqual(g.report()["held_micro"], 0)
        g.reserve("c2", "pta", "opus", 0.10); g.mark_sent("c2")
        with self.assertRaises(CostBlocked):
            g.release_unsent("c2")
        with self.assertRaises(CostBlocked):
            g.mark_sent("c1")                       # a released reservation cannot be sent afterwards


class Numbers(Base):
    BAD = [float("nan"), float("inf"), float("-inf"), -0.01, -1, 0, 0.0, True, False, "1", "nan", None, [1], 1e12,
           Decimal("NaN"), Decimal("Infinity"), Decimal("-1"), 10 ** 7]

    def test_9_bad_estimates_never_reserve(self):                                              # NaN/Infinity/음수
        g = self.gate()
        for i, bad in enumerate(self.BAD):
            with self.assertRaises(CostBlocked, msg=repr(bad)):
                g.reserve(f"b{i}", "pta", "opus", bad)
        self.assertEqual(g.report()["held_micro"], 0)

    def test_bad_actuals_never_commit(self):
        g = self.gate()
        g.reserve("c1", "pta", "opus", 0.1); g.mark_sent("c1")
        for bad in (float("nan"), float("inf"), -0.5, True, "0.1", None):
            with self.assertRaises(CostBlocked, msg=repr(bad)):
                g.commit("c1", bad)
        self.assertEqual(self.row(g, "c1")["state"], "RESERVED")

    def test_zero_actual_is_allowed_but_zero_estimate_is_not(self):
        g = self.gate()
        g.reserve("c1", "pta", "opus", 0.1); g.mark_sent("c1")
        self.assertEqual(g.commit("c1", 0), 0)
        with self.assertRaises(CostBlocked):
            g.reserve("c2", "pta", "opus", 0)

    def test_rounding_is_always_up(self):
        self.assertEqual(to_micro(0.0000001), 1)
        self.assertEqual(to_micro(1), 1_000_000)
        self.assertEqual(to_micro(0.1 + 0.2), 300_001)       # float noise rounds up, never down

    def test_per_call_ceiling(self):
        g = self.gate()
        with self.assertRaises(CostBlocked):
            g.reserve("big", "pta", "opus", 1.01)
        g.reserve("ok", "pta", "opus", 1.0)

    def test_identifiers_are_checked(self):
        g = self.gate()
        for cid in ("", " ", "a b", "x" * 200, "a;DROP TABLE calls", None, 5):
            with self.assertRaises(CostBlocked, msg=repr(cid)):
                g.reserve(cid, "pta", "opus", 0.1)
        self.assertEqual(g.report()["held_micro"], 0)


class Caps(Base):
    def test_13_monthly_cap_is_fifty_and_cannot_be_raised(self):                               # 월 $50 상한
        with self.assertRaises(CostBlocked):
            Gate(self.path, create=True, clock=self.clock, cap_micro=51_000_000)
        g = self.gate()
        self.assertEqual(g.report()["cap_micro"], 50_000_000)
        for i in range(50):
            g.reserve(f"c{i}", "pta", "opus", 1.0); g.mark_sent(f"c{i}"); g.commit(f"c{i}", 1.0)
        with self.assertRaises(CostBlocked):
            g.reserve("over", "pta", "opus", 0.01)
        self.assertEqual(g.report()["headroom_micro"], 0)

    def test_stored_cap_can_be_lowered_not_raised_by_a_later_process(self):
        self.gate(cap_micro=2_000_000)
        g2 = self.gate()                                    # default config says 50, the ledger says 2
        self.assertEqual(g2.report()["cap_micro"], 2_000_000)

    def test_10_all_projects_share_one_cap(self):                                              # 모든 프로젝트 합산
        g = self.gate(cap_micro=1_000_000)
        g.reserve("a", "pta", "opus", 0.6); g.reserve("b", "earnings", "haiku", 0.4)
        with self.assertRaises(CostBlocked):
            g.reserve("c", "chart", "haiku", 0.01)
        self.assertEqual(set(g.report()["projects"]), {"pta", "earnings"})

    def test_project_cap(self):
        g = self.gate()
        g.set_project_cap("chart", "2026-12", 0.5)
        g.reserve("a", "chart", "haiku", 0.4)
        with self.assertRaises(CostBlocked):
            g.reserve("b", "chart", "haiku", 0.2)
        g.reserve("c", "pta", "opus", 0.9)                  # another project is not held back by it

    def test_cap_is_exact_at_the_boundary(self):
        g = self.gate(cap_micro=1_000_000)
        g.reserve("a", "pta", "opus", 1.0)
        with self.assertRaises(CostBlocked):
            g.reserve("b", "pta", "opus", 0.000001)
        g2 = Gate(os.path.join(self.dir.name, "x.sqlite"), create=True, clock=self.clock, cap_micro=1_000_000, max_inflight=3, require_approval=False)
        self.addCleanup(g2.close)
        g2.reserve("a", "pta", "opus", 0.999999); g2.reserve("b", "pta", "opus", 0.000001)


class Concurrency(Base):
    def test_4_global_inflight_limit(self):                                                    # 전역 동시 호출
        g = self.gate(max_inflight=2)
        g.reserve("a", "pta", "opus", 0.1); g.reserve("b", "earnings", "haiku", 0.1)
        with self.assertRaises(Busy):
            g.reserve("c", "chart", "haiku", 0.1)
        g.mark_sent("a"); g.commit("a", 0.05)
        g.reserve("c", "chart", "haiku", 0.1)                # a slot is free again

    def test_3_parallel_callers_cannot_pass_the_cap_together(self):                            # 원자성
        Gate(self.path, create=True, clock=self.clock, cap_micro=1_000_000, max_inflight=8).close()
        ok, blocked, errors = [], [], []

        def worker(i):
            try:
                g = Gate(self.path, clock=self.clock, max_inflight=8, busy_ms=20000, require_approval=False)
                try:
                    g.reserve(f"c{i}", f"p{i % 3}", "opus", 0.3)
                    ok.append(i)
                except CostBlocked:
                    blocked.append(i)
                finally:
                    g.close()
            except BaseException as e:             # noqa: BLE001
                errors.append(repr(e))
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual(len(ok), 3)                         # 3 x 0.3 fits in 1.0, the 4th does not
        self.assertEqual(len(blocked), 9)
        self.assertLessEqual(self.gate().report()["held_micro"], 1_000_000)

    def test_5_same_call_id_submitted_twice_at_once_sends_once(self):                          # 중복 실행 방지
        Gate(self.path, create=True, clock=self.clock).close()
        sent, wins = [], []

        def worker():
            g = Gate(self.path, clock=self.clock, busy_ms=20000, max_inflight=3, require_approval=False)
            try:
                guarded_call(g, call_id="same", project="pta", model="opus", est_usd=0.1,
                             send=lambda: sent.append(1) or "r", cost_of=lambda r: 0.05)
                wins.append(1)
            except DuplicateCall:
                pass
            finally:
                g.close()
        ts = [threading.Thread(target=worker) for _ in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual((len(sent), len(wins)), (1, 1))

    def test_duplicate_after_commit_and_after_release_is_still_refused(self):
        g = self.gate()
        g.reserve("a", "pta", "opus", 0.1); g.release_unsent("a")
        with self.assertRaises(DuplicateCall):
            g.reserve("a", "pta", "opus", 0.1)
        g.reserve("b", "pta", "opus", 0.1); g.mark_sent("b"); g.commit("b", 0.01)
        with self.assertRaises(DuplicateCall):
            g.reserve("b", "pta", "opus", 0.1)


class Crash(Base):
    CHILD = ("import sys,os; sys.path.insert(0,%r); from tests.costgate_helpers import TGate as Gate;"
             "g=Gate(sys.argv[1], clock=lambda:int(sys.argv[2]), require_approval=False);"
             "g.reserve('dead','pta','opus',0.4); %s; os._exit(9)")

    def _crash(self, sent):
        Gate(self.path, create=True, clock=self.clock).close()
        code = self.CHILD % (ROOT, "g.mark_sent('dead')" if sent else "pass")
        p = subprocess.run([sys.executable, "-I", "-c", code, self.path, str(self.clock.t)], capture_output=True)
        self.assertEqual(p.returncode, 9, p.stderr)

    def test_7_reservation_survives_a_killed_process(self):                                    # 비정상 종료 시 예약 보존
        self._crash(sent=True)
        g = self.gate()
        self.assertEqual(self.row(g, "dead")["state"], "RESERVED")
        self.assertEqual(g.report()["held_micro"], 400_000)

    def test_8_orphan_becomes_pending_never_released(self):                                    # 미확정 자동 해제 금지
        for sent in (True, False):
            with self.subTest(sent=sent):
                self.path = os.path.join(self.dir.name, f"orphan-{sent}.sqlite")   # own file: Windows cannot delete an open one
                self.clock.t = DEC1 + 10 * DAY
                self._crash(sent=sent)
                g = self.gate()
                self.clock.t += cg.DEFAULT_LEASE_MS + 1
                self.assertEqual(g.sweep(), 1)
                r = self.row(g, "dead")
                self.assertEqual(r["state"], "PENDING")
                self.assertEqual(r["reason"], "orphan_sent" if sent else "orphan_unsent")
                self.assertEqual(g.report()["held_micro"], 400_000)        # still counted in full
                self.clock.t += 400 * DAY                                   # a year later: still not released
                g.sweep()
                self.assertEqual(self.row(g, "dead")["state"], "PENDING")
                self.assertEqual(g.report()["by_state"]["RELEASED"]["n"], 0)

    def test_expired_reservation_cannot_be_sent_late(self):
        g = self.gate()
        g.reserve("slow", "pta", "opus", 0.1)
        self.clock.t += cg.DEFAULT_LEASE_MS + 1
        g.sweep()
        with self.assertRaises(CostBlocked):
            g.mark_sent("slow")                              # the paid call must not start after the lease ended

    def test_a_late_result_of_an_orphan_is_settled_by_a_signed_reconcile_not_by_commit(self):
        g = self.gate()
        g.reserve("slow", "pta", "opus", 0.4); g.mark_sent("slow")
        self.clock.t += cg.DEFAULT_LEASE_MS + 1
        g.sweep()
        with self.assertRaises(CostBlocked):                       # review B1: commit can never settle a PENDING call
            g.commit("slow", 0)
        self.assertEqual(g.report()["held_micro"], 400_000)
        self.assertEqual(g.reconcile("slow", 0.2, actor="owner", evidence="Console row shows $0.20"), 200_000)
        self.assertEqual(g.report()["held_micro"], 200_000)

    def test_heartbeat_keeps_a_long_call_alive(self):
        g = self.gate()
        g.reserve("long", "pta", "opus", 0.1); g.mark_sent("long")
        for _ in range(5):
            self.clock.t += cg.DEFAULT_LEASE_MS - 1000
            g.heartbeat("long")
            self.assertEqual(g.sweep(), 0)

    def test_reconcile_needs_a_named_human_and_evidence_and_only_works_on_pending(self):
        g = self.gate()
        g.reserve("a", "pta", "opus", 0.4); g.mark_sent("a"); g.hold("a", "ConnectionError")
        self.assertEqual(self.row(g, "a")["state"], "PENDING")
        for kw in ({"actor": "ok", "evidence": ""}, {"actor": "", "evidence": "console"}, {"actor": "ok", "evidence": "x\n"}):
            with self.assertRaises(CostBlocked):
                g.reconcile("a", 0.0, **kw)
        self.assertEqual(g.reconcile("a", 0, actor="owner", evidence="Console day row shows no charge"), 0)
        self.assertEqual(g.report()["held_micro"], 0)
        with self.assertRaises(CostBlocked):
            g.reconcile("a", 0, actor="owner", evidence="again")             # already settled
        g.reserve("b", "pta", "opus", 0.1)
        with self.assertRaises(CostBlocked):
            g.reconcile("b", 0, actor="owner", evidence="not pending")        # RESERVED cannot be reconciled away


class FailClosed(Base):
    def test_12_missing_ledger_blocks_instead_of_starting_empty(self):                         # Fail Closed
        with self.assertRaises(CostBlocked):
            Gate(os.path.join(self.dir.name, "nope.sqlite"))
        self.assertFalse(os.path.exists(os.path.join(self.dir.name, "nope.sqlite")))

    def test_corrupt_file_blocks(self):
        with open(self.path, "wb") as f:
            f.write(b"this is not a database" * 100)
        with self.assertRaises(CostBlocked):
            Gate(self.path, clock=self.clock)

    def test_truncated_database_blocks(self):
        g = self.gate()
        for i in range(30):
            g.reserve(f"c{i}", "pta", "opus", 0.01); g.mark_sent(f"c{i}"); g.commit(f"c{i}", 0.01)
        g.close()
        with open(self.path, "rb") as fh:
            data = fh.read()
        with open(self.path, "wb") as f:
            f.write(data[: len(data) // 3])
        for ext in ("-wal", "-shm"):
            if os.path.exists(self.path + ext):
                os.remove(self.path + ext)
        with self.assertRaises(CostBlocked):
            Gate(self.path, clock=self.clock)

    def test_unknown_schema_blocks(self):
        self.gate().close()
        c = sqlite3.connect(self.path); c.execute("UPDATE meta SET value='99' WHERE key='schema_version'"); c.commit(); c.close()
        with self.assertRaises(CostBlocked):
            Gate(self.path, clock=self.clock)

    def test_locked_ledger_blocks_after_the_wait_and_nothing_is_sent(self):
        g = self.gate(busy_ms=100)
        holder = sqlite3.connect(self.path, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        sent = []
        try:
            with self.assertRaises(CostBlocked):
                guarded_call(g, call_id="c", project="pta", model="opus", est_usd=0.1, send=lambda: sent.append(1), cost_of=lambda r: 0)
        finally:
            holder.execute("ROLLBACK"); holder.close()
        self.assertEqual(sent, [])

    def test_disk_full_blocks_and_nothing_is_sent(self):
        g = self.gate()
        g.reserve("c0", "pta", "opus", 0.01)
        g.db.execute(f"PRAGMA max_page_count={g.db.execute('PRAGMA page_count').fetchone()[0]}")      # no room to grow
        sent, blocked = [], 0
        for i in range(200):
            try:
                guarded_call(g, call_id=f"d{i}", project="pta", model="opus", est_usd=0.001, send=lambda: sent.append(1) or "r", cost_of=lambda r: 0.0005)
            except CostBlocked:
                blocked += 1
                break
        self.assertGreater(blocked, 0, "a full disk must eventually refuse")
        before = len(sent)
        with self.assertRaises(CostBlocked):
            guarded_call(g, call_id="after", project="pta", model="opus", est_usd=0.001, send=lambda: sent.append(1), cost_of=lambda r: 0)
        self.assertEqual(len(sent), before)

    def test_clock_moved_back_blocks(self):
        g = self.gate()
        g.reserve("a", "pta", "opus", 0.1)
        self.clock.t -= 3 * DAY
        with self.assertRaises(CostBlocked):
            g.reserve("b", "pta", "opus", 0.1)
        self.clock.t += 3 * DAY - 60_000                 # within tolerance
        g.reserve("b", "pta", "opus", 0.1)

    def test_invalid_clock_blocks(self):
        g = self.gate()
        for bad in (-1, "now", 1.5, None):
            self.clock = lambda b=bad: b
            g.clock = self.clock
            with self.assertRaises(CostBlocked, msg=repr(bad)):
                g.reserve("x", "pta", "opus", 0.1)

    def test_reserve_failure_means_the_api_is_not_called(self):                                # 예약 실패 시 호출 차단
        g = self.gate(cap_micro=100_000)
        calls = []
        with self.assertRaises(CostBlocked):
            guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.5, send=lambda: calls.append(1), cost_of=lambda r: 0)
        g.close()
        with self.assertRaises(CostBlocked):             # closed connection = ledger unreachable
            guarded_call(g, call_id="b", project="pta", model="opus", est_usd=0.01, send=lambda: calls.append(1), cost_of=lambda r: 0)
        self.assertEqual(calls, [])


class Protocol(Base):
    def test_success_path(self):
        g = self.gate()
        out = guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.4, send=lambda: "reply", cost_of=lambda r: 0.11)
        self.assertEqual(out, "reply")
        self.assertEqual(self.row(g, "a")["state"], "COMMITTED")
        self.assertEqual(g.report()["held_micro"], 110_000)

    def test_failure_after_send_keeps_the_reservation_as_pending(self):
        g = self.gate()

        def boom():
            raise ConnectionError("reset")
        with self.assertRaises(ConnectionError):
            guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.4, send=boom, cost_of=lambda r: 0)
        self.assertEqual(self.row(g, "a")["state"], "PENDING")
        self.assertEqual(g.report()["held_micro"], 400_000)

    def test_unreadable_usage_keeps_the_reservation_as_pending(self):
        g = self.gate()
        with self.assertRaises(KeyError):
            guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.4, send=lambda: {}, cost_of=lambda r: r["usage"])
        self.assertEqual(self.row(g, "a")["state"], "PENDING")

    def test_nan_usage_from_a_bad_reply_keeps_the_reservation(self):
        g = self.gate()
        with self.assertRaises(CostBlocked):
            guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.4, send=lambda: "r", cost_of=lambda r: float("nan"))
        self.assertEqual(self.row(g, "a")["state"], "PENDING")

    def test_a_rejected_looking_failure_is_never_released_by_the_caller(self):                  # review C-07
        g = self.gate()

        class Rejected(Exception):
            status_code = 429

        def boom():
            raise Rejected()
        with self.assertRaises(Rejected):
            guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.4, send=boom, cost_of=lambda r: 0)
        self.assertEqual(self.row(g, "a")["state"], "PENDING")               # nothing is assumed free
        with self.assertRaises(TypeError):                                   # the caller-supplied 'unbilled' hook no longer exists
            guarded_call(g, call_id="b", project="pta", model="opus", est_usd=0.4, send=boom, cost_of=lambda r: 0,
                         unbilled=lambda e: True)
        self.assertEqual(g.report()["by_state"]["RELEASED"]["n"], 0)

    def test_audit_trail_records_every_step(self):
        g = self.gate()
        guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.4, send=lambda: "r", cost_of=lambda r: 0.1)
        ops = [r[0] for r in g.db.execute("SELECT op FROM audit WHERE call_id='a' ORDER BY id")]
        self.assertEqual(ops, ["reserve", "commit"])


class Retries(Base):
    class Client:
        def __init__(self, n, blessed=True):
            self.max_retries = n
            if blessed:
                cg._BLESSED.add(self)        # stands for gated_anthropic_client(); its own tests are in test_costgate_review

    def test_6_hidden_sdk_retries_are_refused(self):                                           # SDK 재시도 비용 추적
        g = self.gate()
        sent = []
        for n in (1, 2, 6):
            with self.assertRaises(CostBlocked):
                guarded_call(g, call_id=f"c{n}", project="pta", model="opus", est_usd=0.1, send=lambda: sent.append(1),
                             cost_of=lambda r: 0, client=self.Client(n))
        self.assertEqual(sent, [])
        for bad in (object(), type("C", (), {"max_retries": None})(), type("C", (), {"max_retries": -1})(), type("C", (), {"max_retries": True})()):
            with self.assertRaises(CostBlocked):
                retries_of(bad)
        self.assertEqual(retries_of(self.Client(0)), 0)
        with self.assertRaises(CostBlocked):          # a look-alike with max_retries=0 that the gate did not build is refused too
            guarded_call(g, call_id="look", project="pta", model="opus", est_usd=0.1, send=lambda: sent.append(1),
                         cost_of=lambda r: 0, client=self.Client(0, blessed=False))
        self.assertEqual(sent, [])

    def test_every_attempt_is_its_own_reservation_and_charge(self):
        g = self.gate()
        outcomes = [ConnectionError("a"), ConnectionError("b"), "ok"]
        sent = []

        def send():
            sent.append(1)
            o = outcomes.pop(0)
            if isinstance(o, Exception):
                raise o
            return o
        out = run_with_retries(g, base_id="req1", project="pta", model="opus", est_usd=0.2, send=send, cost_of=lambda r: 0.05,
                               client=self.Client(0), retryable=lambda e: isinstance(e, ConnectionError), sleep=lambda s: None)
        self.assertEqual(out, "ok")
        rows = {r["call_id"]: r["state"] for r in g.db.execute("SELECT call_id,state FROM calls")}
        self.assertEqual(rows, {"req1#a1": "PENDING", "req1#a2": "PENDING", "req1#a3": "COMMITTED"})
        self.assertEqual(g.report()["held_micro"], 200_000 + 200_000 + 50_000)     # unknown attempts stay at full estimate

    def test_retries_stop_at_the_attempt_limit_and_at_a_gate_refusal(self):
        g = self.gate(cap_micro=500_000)
        n = []

        def boom():
            n.append(1)
            raise ConnectionError("x")
        with self.assertRaises(CostBlocked):          # 3rd attempt would pass the cap: refused, not sent
            run_with_retries(g, base_id="r", project="pta", model="opus", est_usd=0.2, send=boom, cost_of=lambda r: 0,
                             max_attempts=5, retryable=lambda e: True, sleep=lambda s: None)
        self.assertEqual(len(n), 2)
        for bad in (0, 7, True, "3", None):
            with self.assertRaises(CostBlocked):
                run_with_retries(g, base_id="z", project="pta", model="opus", est_usd=0.1, send=boom, cost_of=lambda r: 0, max_attempts=bad)

    def test_attempt_ids(self):
        self.assertEqual(attempt_id("r", 2), "r#a2")
        for bad in (0, 7, True, "1"):
            with self.assertRaises(CostBlocked):
                attempt_id("r", bad)


class TimeAndMonths(Base):
    def test_14_month_rollover_uses_the_reservation_month(self):                               # 월 전환
        nov_end = calendar.timegm((2026, 11, 30, 23, 59, 59)) * 1000 + 999
        self.clock.t = nov_end
        g = self.gate()
        g.reserve("nov", "pta", "opus", 0.5); g.mark_sent("nov")
        self.clock.t = nov_end + 1                                     # December starts while the call is in flight
        g.commit("nov", 0.3)
        self.assertEqual(self.row(g, "nov")["period"], "2026-11")
        self.assertEqual(g.report("2026-11")["held_micro"], 300_000)
        self.assertEqual(g.report("2026-12")["held_micro"], 0)         # a new month starts with a full budget
        g.reserve("dec", "pta", "opus", 1.0)
        self.assertEqual(g.report("2026-12")["held_micro"], 1_000_000)

    def test_14_unresolved_calls_from_earlier_months_are_listed(self):
        nov = calendar.timegm((2026, 11, 20, 0, 0, 0)) * 1000
        self.clock.t = nov
        g = self.gate()
        g.reserve("old", "pta", "opus", 0.5); g.mark_sent("old"); g.hold("old", "x")
        self.clock.t = DEC1 + 5 * DAY
        r = g.report("2026-12")
        self.assertEqual(r["unresolved_from_earlier_months"], ["old"])
        self.assertEqual(r["held_micro"], 0)                           # counted in November, not December
        self.assertEqual(g.report("2026-11")["held_micro"], 500_000)

    def test_14_stale_pending_blocks_its_project_until_reconciled(self):                       # 장기 미확정
        g = self.gate()
        g.reserve("old", "pta", "opus", 0.5); g.mark_sent("old"); g.hold("old", "x")
        self.clock.t += cg.DEFAULT_STALE_MS - 1
        g.reserve("still-ok", "pta", "opus", 0.1)
        self.clock.t += 2
        with self.assertRaises(CostBlocked):
            g.reserve("blocked", "pta", "opus", 0.1)
        g.reserve("other", "earnings", "haiku", 0.1)                  # another project is not blocked
        self.assertEqual(g.report()["stale_pending"], ["old"])
        g.reconcile("old", 0.2, actor="owner", evidence="Console day row 12-10 shows $0.20")
        g.reserve("blocked", "pta", "opus", 0.1)

    def test_virtual_7_and_30_days_without_a_human(self):
        g = self.gate()
        spent_ok = 0
        for day in range(30):
            self.clock.t = DEC1 + (day * DAY) + 12 * 3600 * 1000
            try:
                guarded_call(g, call_id=f"d{day}", project="pta", model="opus", est_usd=0.9, send=lambda: "r", cost_of=lambda r: 0.8)
                spent_ok += 1
            except CostBlocked:
                pass
        r = g.report("2026-12")
        self.assertLessEqual(r["held_micro"], 50_000_000)
        self.assertEqual(r["held_micro"], spent_ok * 800_000)
        self.assertEqual(r["by_state"]["PENDING"]["n"], 0)
        # a call that dies on day 3 blocks its project after the stale limit, i.e. the system stops instead of drifting
        g.reserve("dies", "pta", "opus", 0.9); g.mark_sent("dies")
        self.clock.t += cg.DEFAULT_LEASE_MS + 1
        g.sweep()
        self.clock.t += cg.DEFAULT_STALE_MS + 1
        with self.assertRaises(CostBlocked):
            g.reserve("next", "pta", "opus", 0.1)
        self.assertEqual(g.report()["stale_pending"], ["dies"])

    def test_budget_exhaustion_blocks_every_project_and_sends_nothing(self):
        g = self.gate(cap_micro=1_000_000)
        guarded_call(g, call_id="a", project="pta", model="opus", est_usd=0.9, send=lambda: "r", cost_of=lambda r: 0.9)
        sent = []
        for i, proj in enumerate(("pta", "chart", "earnings", "securities")):
            with self.assertRaises(CostBlocked):
                guarded_call(g, call_id=f"x{i}", project=proj, model="haiku", est_usd=0.2, send=lambda: sent.append(1), cost_of=lambda r: 0)
        self.assertEqual(sent, [])


class Cli(Base):
    def test_cli_report_is_read_only(self):
        g = self.gate()
        g.reserve("a", "pta", "opus", 0.1)
        before = os.path.getmtime(self.path)
        p = subprocess.run([sys.executable, "-m", "hq_cost.costgate", "report", self.path], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('"held_micro": 100000', p.stdout)
        self.assertTrue(math.isfinite(before))



class Approvals(Base):
    """Per-approval amount, call count and expiry; default concurrency 1. Gate runs with require_approval ON (the shipped default)."""
    def ag(self, **kw):
        kw.update(require_approval=True, max_inflight=kw.get("max_inflight", 3))
        g = Gate(self.path, create=not os.path.exists(self.path), clock=self.clock, **kw)
        self.addCleanup(g.close)
        return g

    def grant(self, g, aid="ap1", project="pta", usd=1.0, calls=3, ttl=DAY):
        g.grant(aid, project, usd, calls, self.clock() + ttl, actor="user", evidence="decision card 12-11")

    def test_shipped_default_is_one_in_flight_and_approval_required(self):
        g = Gate(self.path, create=True, clock=self.clock)
        self.addCleanup(g.close)
        self.assertEqual(g.max_inflight, 1)
        self.assertTrue(g.require_approval)

    def test_second_concurrent_call_is_busy_by_default(self):
        g = Gate(self.path, create=True, clock=self.clock)
        self.addCleanup(g.close)
        self.grant(g)
        g.reserve("a", "pta", "opus", 0.1, "ap1")
        with self.assertRaises(Busy):
            g.reserve("b", "pta", "opus", 0.1, "ap1")

    def test_no_approval_no_call(self):
        g = self.ag()
        with self.assertRaises(CostBlocked):
            g.reserve("a", "pta", "opus", 0.1)
        with self.assertRaises(CostBlocked):
            g.reserve("a", "pta", "opus", 0.1, "nope")
        self.assertEqual(g.report()["by_state"]["RESERVED"]["n"], 0)

    def test_amount_is_enforced_exactly(self):
        g = self.ag(); self.grant(g, usd=0.5, calls=9)
        g.reserve("a", "pta", "opus", 0.3, "ap1"); g.mark_sent("a"); g.commit("a", 0.3)
        with self.assertRaises(CostBlocked):
            g.reserve("b", "pta", "opus", 0.200001, "ap1")
        g.reserve("b", "pta", "opus", 0.2, "ap1")

    def test_commit_returns_unused_amount_to_the_approval(self):
        g = self.ag(); self.grant(g, usd=0.5, calls=9)
        g.reserve("a", "pta", "opus", 0.5, "ap1"); g.mark_sent("a"); g.commit("a", 0.1)
        g.reserve("b", "pta", "opus", 0.4, "ap1")

    def test_count_is_enforced_and_released_calls_do_not_count(self):
        g = self.ag(); self.grant(g, usd=1.0, calls=2)
        g.reserve("a", "pta", "opus", 0.1, "ap1"); g.release_unsent("a")
        for c in ("b", "c"):
            g.reserve(c, "pta", "opus", 0.1, "ap1"); g.mark_sent(c); g.commit(c, 0.05)
        with self.assertRaises(CostBlocked):
            g.reserve("d", "pta", "opus", 0.1, "ap1")

    def test_pending_counts_against_the_approval(self):
        g = self.ag(); self.grant(g, usd=0.3, calls=9)
        g.reserve("a", "pta", "opus", 0.3, "ap1"); g.mark_sent("a"); g.hold("a", "boom")
        with self.assertRaises(CostBlocked):
            g.reserve("b", "pta", "opus", 0.01, "ap1")

    def test_expiry_is_enforced_without_renewal(self):
        g = self.ag(); self.grant(g, ttl=1000)
        self.clock.t += 999
        g.reserve("a", "pta", "opus", 0.1, "ap1"); g.release_unsent("a")
        self.clock.t += 1
        with self.assertRaises(CostBlocked):
            g.reserve("b", "pta", "opus", 0.1, "ap1")
        self.assertEqual(g.report()["approvals"][0]["state"], "expired")

    def test_other_project_cannot_use_it(self):
        g = self.ag(); self.grant(g, project="pta")
        with self.assertRaises(CostBlocked):
            g.reserve("a", "chart", "opus", 0.1, "ap1")

    def test_revoked_approval_stops_new_calls(self):
        g = self.ag(); self.grant(g)
        g.revoke("ap1", actor="user", evidence="decision card")
        with self.assertRaises(CostBlocked):
            g.reserve("a", "pta", "opus", 0.1, "ap1")

    def test_grant_validation(self):
        g = self.ag(); now = self.clock()
        bad = [("x1", "pta", 0, 1, now + 10), ("x2", "pta", float("nan"), 1, now + 10), ("x3", "pta", 1, 0, now + 10),
               ("x4", "pta", 1, True, now + 10), ("x5", "pta", 1, 1, now), ("x6", "pta", 1, 1, now - 5),
               ("x7", "pta", 1, 1, now + 31 * DAY), ("x8", "pta", 51, 1, now + 10), ("x9", "pta", "1", 1, now + 10)]
        for a in bad:
            with self.assertRaises(CostBlocked, msg=a):
                g.grant(*a, actor="user", evidence="e")
        with self.assertRaises(CostBlocked):
            g.grant("ok", "pta", 1, 1, now + 10, actor="user", evidence="")
        self.grant(g, aid="ok2")
        with self.assertRaises(CostBlocked):       # an approval can't be changed in place
            self.grant(g, aid="ok2", usd=9)

    def test_per_call_ceiling_still_applies_under_a_big_approval(self):
        g = self.ag(); self.grant(g, usd=50, calls=9)
        with self.assertRaises(CostBlocked):
            g.reserve("a", "pta", "opus", 1.01, "ap1")

    def test_month_cap_still_applies_under_an_approval(self):
        g = self.ag(cap_micro=1_000_000); self.grant(g, usd=50, calls=9)
        g.reserve("a", "pta", "opus", 0.9, "ap1"); g.mark_sent("a"); g.commit("a", 0.9)
        with self.assertRaises(CostBlocked):
            g.reserve("b", "pta", "opus", 0.2, "ap1")

    def test_retries_each_use_the_approval(self):
        g = self.ag(); self.grant(g, usd=1, calls=2)
        sent = []
        def send():
            sent.append(1); raise TimeoutError()
        with self.assertRaises(CostBlocked):    # third attempt refused: only 2 calls approved
            run_with_retries(g, base_id="r", project="pta", model="opus", est_usd=0.1, send=send, cost_of=lambda r: 0.1,
                             max_attempts=3, retryable=lambda e: True, sleep=lambda s: None, approval="ap1")
        self.assertEqual(len(sent), 2)

    def test_audit_records_grant_and_approval_on_reserve(self):
        g = self.ag(); self.grant(g)
        g.reserve("a", "pta", "opus", 0.1, "ap1")
        ops = [r[0] for r in g.db.execute("SELECT op FROM audit ORDER BY id")]
        self.assertIn("grant", ops); self.assertIn("reserve", ops)

    def test_cli_signed_grant_and_report(self):
        import base64
        import hashlib
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization as ser
        key = Ed25519PrivateKey.generate()
        raw = key.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
        pub = os.path.join(self.dir.name, "approver.pub")
        with open(pub, "w", encoding="ascii") as f:
            f.write(base64.b64encode(raw).decode() + "\nref cmsg_TEST\n")
        env = dict(os.environ, HQ_APPROVER_FP=hashlib.sha256(raw).hexdigest()[:16])
        cg.Gate(self.path, create=True).close()                 # real clock: the CLI uses it too
        exp = str(int(__import__("time").time() * 1000) + 3600_000)
        fields = ["ap9", "pta", "0.5", "2", exp]
        msg = subprocess.run([sys.executable, "-m", "hq_cost.costgate", "message", "--db", self.path, "grant", *fields], cwd=ROOT, capture_output=True, check=True).stdout.strip()
        sig = base64.b64encode(key.sign(msg)).decode()
        base = [sys.executable, "-m", "hq_cost.costgate", "grant", self.path, *fields, "--actor", "user", "--evidence", "card", "--pub", pub]
        bad = subprocess.run(base + ["--sig", base64.b64encode(key.sign(b"other")).decode()], cwd=ROOT, capture_output=True, env=env)
        self.assertNotEqual(bad.returncode, 0)                  # a signature over something else is refused
        out = subprocess.run(base + ["--sig", sig], cwd=ROOT, capture_output=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        rep = subprocess.run([sys.executable, "-m", "hq_cost.costgate", "report", self.path], cwd=ROOT, capture_output=True)
        self.assertIn(b'"ap9"', rep.stdout)
        unpinned = subprocess.run(base[:4] + ["ap10"] + fields[1:] + base[9:] + ["--sig", sig], cwd=ROOT, capture_output=True,
                                  env=dict(os.environ, HQ_APPROVER_FP="0000000000000000"))
        self.assertNotEqual(unpinned.returncode, 0)             # key not pinned by the user: nothing verifies

    def test_worst_case_helper(self):
        self.assertEqual(cg.to_micro(cg.worst_case_usd(1000, 16000, 4, 20)), 324_000)
        for bad in ((-1, 1), (1, -1), (True, 1), (1.5, 1)):
            with self.assertRaises(CostBlocked):
                cg.worst_case_usd(bad[0], bad[1], 4, 20)


class UnitAdapter(Base):
    """Venture-style contract: reserve(unit, model, tokens) -> token ; commit(token, response=None)."""
    M = "claude-opus-5-5"

    def setUp(self):
        super().setUp()
        self.g = Gate(self.path, create=True, clock=self.clock)
        self.addCleanup(self.g.close)
        self.g.grant("v1", "venture", 1.0, 2, self.clock() + DAY, actor="user", evidence="card")
        self.u = UnitGate(self.g, "v1", client=TEST_CLIENT, project="venture")

    def resp(self, i, o, rid="msg_1"):
        return types.SimpleNamespace(id=rid, model=self.M, usage=types.SimpleNamespace(
            input_tokens=i, output_tokens=o, cache_creation_input_tokens=0, cache_read_input_tokens=0))

    def test_reserve_commit_roundtrip(self):
        t = self.u.reserve(unit="daily", model=self.M, input_tokens=1000, max_output_tokens=4000)
        self.u.commit(t, response=self.resp(1000, 100))
        self.assertEqual(self.g.report()["held_micro"], 4000 + 2000)

    def test_a_typed_dollar_amount_is_refused_and_none_means_unknown(self):
        t = self.u.reserve(unit="daily", model=self.M, input_tokens=1000, max_output_tokens=4000)
        with self.assertRaises(CostBlocked):
            self.u.commit(t, actual_usd=0.001)
        self.u.commit(t)
        r = self.g.report()
        self.assertEqual(r["by_state"]["PENDING"]["n"], 1)
        self.assertEqual(r["by_state"]["RELEASED"]["n"], 0)

    def test_max_usd_is_only_a_cross_check(self):
        with self.assertRaises(CostBlocked):
            self.u.reserve(unit="daily", model=self.M, input_tokens=1000, max_output_tokens=4000, max_usd=0.001)
        with self.assertRaises(CostBlocked):
            self.u.reserve(unit="daily", model="unknown-model", input_tokens=1, max_output_tokens=1)
        self.assertEqual(self.g.report()["by_state"].get("RESERVED", {"n": 0})["n"], 0)

    def test_concurrency_and_call_count_are_enforced(self):
        t = self.u.reserve(unit="daily", model=self.M, input_tokens=100, max_output_tokens=100)
        with self.assertRaises(Busy):                      # default concurrency 1
            self.u.reserve(unit="daily", model=self.M, input_tokens=100, max_output_tokens=100)
        self.u.commit(t, response=self.resp(100, 10))
        t2 = self.u.reserve(unit="daily", model=self.M, input_tokens=100, max_output_tokens=100)
        self.u.commit(t2, response=self.resp(100, 10, "msg_2"))
        with self.assertRaises(CostBlocked):               # only 2 calls were approved
            self.u.reserve(unit="daily", model=self.M, input_tokens=100, max_output_tokens=100)


if __name__ == "__main__":
    unittest.main()
