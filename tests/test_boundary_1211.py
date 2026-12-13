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
        ok_ext, why_ext = ledger.extends("", self.p)
        self.assertFalse(ok_ext)  # B1: 실제 반환값을 검증 (깨진 파일이면 '앞부분 그대로'로 통과하면 안 됨)
        self.assertIn("UTF-8", why_ext)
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


class CostGateBoundaryB3(unittest.TestCase):
    """GPT 12-11 B3: 장부뿐 아니라 승인 공개키의 모든 조상 경로·링크·파일 유형·경로 교체."""

    def mk(self):
        top = tempfile.mkdtemp(prefix="cb3_")
        os.chmod(top, 0o755)
        self.addCleanup(lambda: __import__("shutil").rmtree(top, ignore_errors=True))
        led, keys = os.path.join(top, "led"), os.path.join(top, "keys")
        for d in (led, keys):
            os.mkdir(d)
            os.chmod(d, 0o700)
        db = os.path.join(led, "cost.db")
        TGate(db, create=True).close()
        pub = os.path.join(keys, "approver.pub")
        Path(pub).write_text("x ref cmsg_x")
        os.chmod(pub, 0o600)
        return top, db, pub

    @unittest.skipUnless(os.name == "posix", "POSIX only")
    def test_ok_returns_identity_and_passes(self):
        _, db, pub = self.mk()
        ident = cg._check_boundary({}, db, pub)
        self.assertIn(db, ident)
        self.assertIn(pub, ident)

    @unittest.skipUnless(os.name == "posix", "POSIX only")
    def test_key_ancestor_writable_is_refused(self):
        top, db, pub = self.mk()
        deep = os.path.join(top, "keys", "deeper")
        os.mkdir(deep)
        os.chmod(deep, 0o700)
        pub2 = os.path.join(deep, "approver.pub")
        Path(pub2).write_text("x ref cmsg_x")
        os.chmod(pub2, 0o600)
        os.chmod(os.path.join(top, "keys"), 0o777)           # 키 폴더의 부모가 열려 있음
        with self.assertRaises(cg.CostBlocked):
            cg._check_boundary({}, db, pub2)

    @unittest.skipUnless(os.name == "posix", "POSIX only")
    def test_symlink_in_any_component_is_refused(self):
        top, db, pub = self.mk()
        link = os.path.join(top, "ledlink")
        os.symlink(os.path.join(top, "led"), link)
        with self.assertRaises(cg.CostBlocked) as c:
            cg._check_boundary({}, os.path.join(link, "cost.db"), pub)
        self.assertIn("symbolic link", str(c.exception))
        klink = os.path.join(top, "keylink")
        os.symlink(os.path.join(top, "keys"), klink)
        with self.assertRaises(cg.CostBlocked):
            cg._check_boundary({}, db, os.path.join(klink, "approver.pub"))

    @unittest.skipUnless(os.name == "posix", "POSIX only")
    def test_wrong_file_type_and_hardlink_are_refused(self):
        top, db, pub = self.mk()
        os.remove(pub)
        os.mkdir(pub)                                          # 키 '파일' 자리에 폴더
        os.chmod(pub, 0o700)
        with self.assertRaises(cg.CostBlocked):
            cg._check_boundary({}, db, pub)
        os.rmdir(pub)
        Path(pub).write_text("x ref cmsg_x")
        os.chmod(pub, 0o600)
        os.link(db, os.path.join(top, "led", "alias.db"))      # 원장 하드링크
        with self.assertRaises(cg.CostBlocked) as c:
            cg._check_boundary({}, db, pub)
        self.assertIn("hard links", str(c.exception))

    @unittest.skipUnless(os.name == "posix", "POSIX only")
    def test_path_swapped_between_check_and_open_is_refused(self):
        _, db, pub = self.mk()
        ident = cg._check_boundary({}, db, pub)
        os.rename(pub, pub + ".old")
        Path(pub).write_text("x ref cmsg_x")                    # 같은 경로, 다른 파일
        os.chmod(pub, 0o600)
        with self.assertRaises(cg.CostBlocked) as c:
            cg._same_files(ident)
        self.assertIn("replaced", str(c.exception))

    @unittest.skipUnless(os.name == "posix" and os.geteuid() == 0, "needs root to chown")
    def test_root_owned_key_is_accepted_but_other_account_is_not(self):
        _, db, pub = self.mk()                                  # root 가 만든 파일 = root 소유
        cg._check_boundary({}, db, pub)
        os.chown(pub, 65534, 65534)
        with self.assertRaises(cg.CostBlocked):
            cg._check_boundary({}, db, pub)


class AnchorClockFloor(unittest.TestCase):
    """GPT 12-11 B4: 원장 줄이 없던 기간의 시계 역행. 기준점 파일에 갱신 시각을 남겨 그보다 과거 시계면 쓰기 거부 (부분 방어)."""

    def test_clock_before_anchor_time_blocks_writes(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            p, af = d / "ledger.jsonl", d / "anchor.json"
            ledger.record(ledger.order_entry("o1", "cmsg_" + "C" * 20, "x", at=iso(T0)), p)
            old = os.environ.get("HQ_LEDGER_ANCHOR")
            os.environ["HQ_LEDGER_ANCHOR"] = str(af)
            try:
                n, h = ledger.verify(p)[1], ledger.verify(p)[2]
                ledger.anchor(p.read_text(), init_expect=(n, h))
                a = __import__("json").loads(af.read_text())
                self.assertIn("at", a)
                a["at"] = iso(datetime.now(timezone.utc) + timedelta(hours=3))   # 기준점이 '미래'에 갱신됨 = 지금 시계가 3시간 되감긴 상태
                af.write_text(__import__("json").dumps(a))
                with self.assertRaises(ledger.LedgerError) as c:
                    ledger.record(ledger.order_entry("o2", "cmsg_" + "D" * 20, "x", at=iso(T0)), p)
                self.assertIn("시계", str(c.exception))
                a["at"] = iso(datetime.now(timezone.utc) + timedelta(minutes=2))  # 허용 오차 안
                af.write_text(__import__("json").dumps(a))
                self.assertEqual(ledger.record(ledger.order_entry("o2", "cmsg_" + "D" * 20, "x", at=iso(T0)), p), 1)
            finally:
                if old is None:
                    os.environ.pop("HQ_LEDGER_ANCHOR", None)
                else:
                    os.environ["HQ_LEDGER_ANCHOR"] = old

    def test_old_anchor_file_without_time_still_works(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            p, af = d / "ledger.jsonl", d / "anchor.json"
            ledger.record(ledger.order_entry("o1", "cmsg_" + "C" * 20, "x", at=iso(T0)), p)
            n, h = ledger.verify(p)[1], ledger.verify(p)[2]
            af.write_text(__import__("json").dumps({"n": n, "hash": h}))
            old = os.environ.get("HQ_LEDGER_ANCHOR")
            os.environ["HQ_LEDGER_ANCHOR"] = str(af)
            try:
                self.assertEqual(ledger.record(ledger.order_entry("o2", "cmsg_" + "D" * 20, "x", at=iso(T0)), p), 1)
            finally:
                if old is None:
                    os.environ.pop("HQ_LEDGER_ANCHOR", None)
                else:
                    os.environ["HQ_LEDGER_ANCHOR"] = old


class RealAccountSplit(unittest.TestCase):
    """GPT 12-11 16:33: root 소유 승인 공개키를 '일반 게이트 계정'(uid 65534)이 실제로 읽고 open_gate 를 통과하는지.
    root 로 도는 합성 환경에서만 가능(자식 프로세스가 setuid). root 가 아니면 NOT_RUN(skip)."""

    CHILD = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
from hq_cost import costgate as cg
env = {"HQ_COST_DB": sys.argv[2], "HQ_APPROVER_PUB": sys.argv[3], "HQ_APPROVER_FP": sys.argv[4]}
try:
    g = cg.open_gate(env=env)
    out = {"open": True, "uid": os.geteuid(), "verifier": callable(g.grant_verifier)}
    g.close()
except cg.CostBlocked as e:
    out = {"open": False, "why": str(e)[:120], "uid": os.geteuid()}
print(json.dumps(out))
"""

    def setUp(self):
        import base64
        import hashlib
        import shutil
        import subprocess
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        self.sp = subprocess
        self.root = tempfile.mkdtemp(prefix="acct_")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        os.chmod(self.root, 0o755)
        code = os.path.join(self.root, "code", "hq_cost")
        os.makedirs(code)
        shutil.copy(HERE.parent / "hq_cost" / "costgate.py", code)
        Path(code, "__init__.py").write_text("")
        for p in (os.path.join(self.root, "code"), code):
            os.chmod(p, 0o755)
        for f in os.listdir(code):
            os.chmod(os.path.join(code, f), 0o644)
        raw = Ed25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.fp = hashlib.sha256(raw).hexdigest()[:16]
        keys = os.path.join(self.root, "keys")
        os.mkdir(keys)
        os.chmod(keys, 0o755)
        self.pub = os.path.join(keys, "approver.pub")
        Path(self.pub).write_text(base64.b64encode(raw).decode() + " ref cmsg_x")
        os.chmod(self.pub, 0o644)                       # root 소유, 게이트 계정은 읽기만
        led = os.path.join(self.root, "led")
        os.mkdir(led)
        self.db = os.path.join(led, "cost.db")
        TGate(self.db, create=True).close()
        for p in (led, self.db):
            os.chown(p, 65534, 65534)
        os.chmod(led, 0o700)
        os.chmod(self.db, 0o600)

    def run_as_gate(self):
        r = self.sp.run([sys.executable, "-I", "-c", self.CHILD, os.path.join(self.root, "code"), self.db, self.pub, self.fp],
                        capture_output=True, text=True, user=65534, group=65534, timeout=60)
        return __import__("json").loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"open": None, "stderr": r.stderr[-300:]}

    @unittest.skipUnless(os.name == "posix" and os.geteuid() == 0, "needs root to run a child as another uid (NOT_RUN otherwise)")
    def test_unprivileged_gate_account_opens_with_root_owned_key(self):
        out = self.run_as_gate()
        self.assertTrue(out.get("open"), out)
        self.assertEqual(out["uid"], 65534)
        self.assertTrue(out["verifier"])

    @unittest.skipUnless(os.name == "posix" and os.geteuid() == 0, "needs root (NOT_RUN otherwise)")
    def test_gate_account_cannot_write_the_key_and_a_third_account_key_is_refused(self):
        r = self.sp.run(["sh", "-c", f"echo x >> '{self.pub}'"], capture_output=True, user=65534, group=65534)
        self.assertNotEqual(r.returncode, 0)             # root 소유 0644 → 게이트 계정이 못 고침
        os.chown(self.pub, 65533, 65533)                 # 제3 계정 소유로 바꾸면 거절
        out = self.run_as_gate()
        self.assertFalse(out.get("open"), out)
        self.assertIn("owned by another account", out.get("why", ""))

    @unittest.skipUnless(os.name == "posix" and os.geteuid() == 0, "needs root (NOT_RUN otherwise)")
    def test_ledger_owned_by_root_is_refused_for_the_gate_account(self):
        os.chown(self.db, 0, 0)                          # 장부가 실행 계정 소유가 아님 → 거절(열 수도 없음)
        out = self.run_as_gate()
        self.assertFalse(out.get("open"), out)


if __name__ == "__main__":
    unittest.main()
