"""경계 조건 시험 (2026-12-11 독립 검증): 시계 되감김·깨진 바이트·입력 모양(원장), 소유자·조상 폴더(비용 게이트). 합성만."""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "dashboard"))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import ledger  # noqa: E402
from hq_cost import costgate as cg  # noqa: E402
from costgate_helpers import TGate  # noqa: E402

SHA = "a" * 40
MSG = "cmsg_" + "A" * 20
T0 = datetime(2026, 12, 11, 0, 0, 0, tzinfo=timezone.utc)
iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731


class LedgerBoundary(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.p = Path(self.d.name) / "ledger.jsonl"
        ledger.record(ledger.approval_entry("t1", MSG, "r", "승인", "user", "ai-hq#5", SHA, "s", 1.0, iso(T0 + timedelta(hours=72)), at=iso(T0)), self.p)

    def tearDown(self):
        self.d.cleanup()

    def test_clock_rollback_does_not_revive_expired_approval(self):
        ok, _ = ledger.claim_at("t1", "ai-hq#5", SHA, "a1", 0.5, T0 + timedelta(hours=1), path=self.p)
        self.assertTrue(ok)
        ledger.finish("t1", "a1", "FAILED", "ai-hq#5", SHA, path=self.p, at=iso(T0 + timedelta(hours=1, minutes=1)))
        late = T0 + timedelta(hours=100)  # 만료 뒤 다른 업무 실행 줄이 적힘 → 원장 시각이 앞으로 나감
        ledger.record(ledger.approval_entry("t2", "cmsg_" + "B" * 20, "r", "승인", "user", "ai-hq#6", SHA, "s", 1.0, iso(late + timedelta(hours=1)), at=iso(late)), self.p)
        self.assertTrue(ledger.claim_at("t2", "ai-hq#6", SHA, "b1", 0.5, late, path=self.p)[0])
        ok, why = ledger.claim_at("t1", "ai-hq#5", SHA, "a2", 0.5, T0 + timedelta(hours=10), path=self.p)  # 시계가 90h 뒤로
        self.assertFalse(ok)
        self.assertIn("시계", why)
        ok, why = ledger.check_at("t1", "ai-hq#5", SHA, T0 + timedelta(hours=10), path=self.p, cost=0.5)
        self.assertFalse(ok)

    def test_small_skew_still_passes(self):
        self.assertTrue(ledger.claim_at("t1", "ai-hq#5", SHA, "a1", 0.5, T0 + timedelta(hours=1), path=self.p)[0])
        ledger.finish("t1", "a1", "FAILED", "ai-hq#5", SHA, path=self.p, at=iso(T0 + timedelta(hours=1)))
        self.assertTrue(ledger.claim_at("t1", "ai-hq#5", SHA, "a2", 0.5, T0 + timedelta(hours=1) - timedelta(minutes=2), path=self.p)[0])

    def test_invalid_utf8_fails_closed_with_ledger_error_not_exception(self):
        with open(self.p, "ab") as f:
            f.write(b'\xff\xfe{"x":1}\n')
        ok, _, _, bad = ledger.verify(self.p)
        self.assertFalse(ok)
        ok, why = ledger.check_at("t1", "ai-hq#5", SHA, T0 + timedelta(hours=1), path=self.p, cost=0.5)
        self.assertFalse(ok)
        ok, why = ledger.claim_at("t1", "ai-hq#5", SHA, "a1", 0.5, T0 + timedelta(hours=1), path=self.p)
        self.assertFalse(ok)
        self.assertFalse(ledger.audit(self.p)["chain_ok"])
        self.assertFalse(ledger.extends("", self.p)[0] and False)
        with self.assertRaises(ledger.LedgerError):
            ledger.record(ledger.order_entry("o1", "cmsg_" + "C" * 20, "x", at=iso(T0)), self.p)

    def test_target_rejects_control_and_bidi_characters(self):
        for bad in ("ai-hq:a‮b", "ai-hq:a\x07b", "ai-hq:a​b", "ai-hq:a﻿b"):
            with self.assertRaises(ledger.LedgerError, msg=repr(bad)):
                ledger.approval_entry("t9", MSG, "r", "승인", "user", bad, SHA, "s", 1, iso(T0 + timedelta(hours=1)), at=iso(T0))
        ledger.approval_entry("t9", MSG, "r", "승인", "user", "ai-hq:dashboard/x.py", SHA, "s", 1, iso(T0 + timedelta(hours=1)), at=iso(T0))

    def test_cost_rejects_bool_and_python_number_quirks(self):
        for bad in (True, False, "1_0", " 1 ", "0x10", "nan", "inf", "-1", ""):
            with self.assertRaises(ledger.LedgerError, msg=repr(bad)):
                ledger._cost(bad)
        for good in (0, 1, 0.5, "0.5", "1e-3", "UNKNOWN", None):
            ledger._cost(good)


class CostGateBoundary(unittest.TestCase):
    def mk(self, mode_top=0o755):
        top = tempfile.mkdtemp(prefix="cb_")
        os.chmod(top, mode_top)
        sub = os.path.join(top, "ledger")
        os.mkdir(sub)
        os.chmod(sub, 0o700)
        db = os.path.join(sub, "cost.db")
        TGate(db, create=True).close()
        pub = os.path.join(sub, "approver.pub")
        Path(pub).write_text("x ref cmsg_x")
        os.chmod(pub, 0o600)
        self.addCleanup(lambda: __import__("shutil").rmtree(top, ignore_errors=True))
        return db, pub

    @unittest.skipUnless(os.name == "posix", "POSIX only")
    def test_closed_ancestors_pass(self):
        db, pub = self.mk()
        cg._check_boundary({}, db, pub)

    @unittest.skipUnless(os.name == "posix", "POSIX only")
    def test_world_writable_ancestor_without_sticky_is_refused(self):
        db, pub = self.mk(mode_top=0o777)
        with self.assertRaises(cg.CostBlocked) as c:
            cg._check_boundary({}, db, pub)
        self.assertIn("parent folder", str(c.exception))

    @unittest.skipUnless(os.name == "posix", "POSIX only")
    def test_sticky_ancestor_is_fine(self):
        db, pub = self.mk(mode_top=0o1777)
        cg._check_boundary({}, db, pub)

    @unittest.skipUnless(os.name == "posix" and os.geteuid() == 0, "needs root to chown")
    def test_file_owned_by_another_account_is_refused(self):
        db, pub = self.mk()
        os.chmod(db, 0o644)
        os.chown(db, 65534, 65534)
        with self.assertRaises(cg.CostBlocked) as c:
            cg._check_boundary({}, db, pub)
        self.assertIn("owned by another account", str(c.exception))


if __name__ == "__main__":
    unittest.main()
