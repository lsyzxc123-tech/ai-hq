"""승인 B 합성 시험(S1). 임시 키·메모리 예산만. 거절은 전부 '실행 0 + 예산 출금 0' 을 같이 확인한다."""
import copy
import json
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "prototype" / "act_approval"))
import act  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

SHA = "a" * 40
NOW = datetime(2026, 12, 15, 13, 0, 0, tzinfo=timezone.utc)
ARGS = {"method": "squash"}


def ts(d):
    return (NOW + d).strftime("%Y-%m-%dT%H:%M:%SZ")


class Base(unittest.TestCase):
    def setUp(self):
        self.user = Ed25519PrivateKey.generate()
        self.other = Ed25519PrivateKey.generate()
        self.live_state = {"REQ-0001": {"repo": "o/ai-hq", "pr": 7, "action": "merge", "head": SHA, "cost": "0"}}
        self.ex = self.mk()
        self.o = self.obj()

    def mk(self, **kw):
        p = {act.key_id(self.user.public_key()): self.user.public_key()}
        d = dict(pinned=p, revoked=(), live=lambda r: self.live_state.get(r), policy_version="p1", env="prod", budget="5.00")
        d.update(kw)
        return act.Executor(**d)

    def obj(self, **kw):
        d = dict(req_id="REQ-0001", repo="o/ai-hq", pr=7, sha=SHA, action="merge", args=ARGS, scope="prod", cost_cap="1.00",
                 policy_version="p1", nonce="1" * 32, expires=ts(timedelta(hours=1)), at=ts(timedelta(minutes=-1)))
        d.update(kw)
        return act.build(**d)

    def run_one(self, signed, args=ARGS, now=NOW, ex=None):
        ex = ex or self.ex
        a = ex.claim(signed, now, args)
        return ex.execute(a, args, lambda *x: "done")

    def nothing(self, ex=None):
        ex = ex or self.ex
        self.assertEqual(ex.executed, [])
        self.assertEqual(ex.withdrawn, Decimal(0))

    def rejects(self, signed, args=ARGS, now=NOW, ex=None):
        with self.assertRaises(act.Reject):
            self.run_one(signed, args, now, ex)
        self.nothing(ex)


class Happy(Base):
    def test_signed_flow_executes_once(self):
        self.assertEqual(self.run_one(act.sign(self.user, self.o)), "done")
        self.assertEqual(self.ex.executed, [("o/ai-hq", 7, SHA, "merge")])

    def test_preview_shows_every_field_and_hash(self):
        t = act.preview(self.o)
        for k, v in self.o.items():
            self.assertIn(f"{k}: {v}", t)
        self.assertIn(SHA, t)
        self.assertIn("서명 대상 해시", t)


class Rejections(Base):
    # 기본 9건
    def test_01_wrong_user_key(self):
        self.rejects(act.sign(self.other, self.o))

    def test_02_ai_forged_signature(self):
        s = act.sign(self.user, self.o)
        s["sig"] = act.sign(self.other, self.o)["sig"]
        self.rejects(s)

    def test_03_unsigned(self):
        self.rejects({"msg": act.canonical(self.o)})
        self.rejects(None)

    def test_04_expired(self):
        self.rejects(act.sign(self.user, self.o), now=NOW + timedelta(hours=2))

    def test_05_sha_changed(self):
        self.live_state["REQ-0001"]["head"] = "b" * 40
        self.rejects(act.sign(self.user, self.o))

    def test_06_replay(self):
        s = act.sign(self.user, self.o)
        self.run_one(s)
        n = len(self.ex.executed)
        with self.assertRaises(act.Reject):
            self.run_one(s)
        self.assertEqual(len(self.ex.executed), n)

    def test_06b_same_nonce_other_request(self):
        self.run_one(act.sign(self.user, self.o))
        self.live_state["REQ-0002"] = dict(self.live_state["REQ-0001"])
        n = len(self.ex.executed)
        with self.assertRaises(act.Reject):
            self.run_one(act.sign(self.user, self.obj(req_id="REQ-0002")))
        self.assertEqual(len(self.ex.executed), n)

    def test_07_concurrent_claim_only_one(self):
        s = act.sign(self.user, self.o)
        res = []

        def go():
            try:
                res.append(self.run_one(s))
            except act.Reject:
                res.append("no")
        ts_ = [threading.Thread(target=go) for _ in range(8)]
        [t.start() for t in ts_]
        [t.join() for t in ts_]
        self.assertEqual(res.count("done"), 1)
        self.assertEqual(len(self.ex.executed), 1)

    def test_08_frozen(self):
        self.rejects(act.sign(self.user, self.o), ex=self.mk(frozen=[("o/ai-hq", 7)]))

    def test_09_cost_over_cap_or_budget(self):
        self.live_state["REQ-0001"]["cost"] = "2.00"
        self.rejects(act.sign(self.user, self.o))
        self.live_state["REQ-0001"]["cost"] = "0"
        self.rejects(act.sign(self.user, self.obj(cost_cap="9.00")))

    # GPT 추가 9건
    def test_10_args_swapped(self):
        self.rejects(act.sign(self.user, self.o), args={"method": "rebase"})

    def test_11_action_swapped(self):
        self.live_state["REQ-0001"]["action"] = "close"
        self.rejects(act.sign(self.user, self.o))

    def test_12_repo_swapped(self):
        self.live_state["REQ-0001"]["repo"] = "o/other"
        self.rejects(act.sign(self.user, self.o))

    def test_13_request_swapped(self):
        self.live_state["REQ-0002"] = dict(self.live_state["REQ-0001"], pr=8)
        self.rejects(act.sign(self.user, self.obj(req_id="REQ-0002")))   # 서명은 pr 7, 요청은 pr 8
        self.live_state.pop("REQ-0001")
        self.rejects(act.sign(self.user, self.o))

    def test_14_revoked_key(self):
        kid = act.key_id(self.user.public_key())
        self.rejects(act.sign(self.user, self.o), ex=self.mk(revoked=[kid]))

    def test_15_policy_version_changed(self):
        self.rejects(act.sign(self.user, self.o), ex=self.mk(policy_version="p2"))

    def test_16_canonicalization_ambiguity(self):
        s = act.sign(self.user, self.o)
        pretty = json.dumps(self.o, sort_keys=True, indent=1)        # 같은 뜻, 다른 직렬화
        self.rejects(dict(s, msg=pretty))
        self.rejects(dict(s, msg=s["msg"].replace('"pr":7', '"pr":7,"pr":7')))   # 중복 키
        self.rejects(dict(s, msg=s["msg"].replace('"pr":7', '"pr":7.0')))        # 실수
        with self.assertRaises(act.Reject):
            act.args_digest({"k": "é"})                                      # NFC 아님
        with self.assertRaises(act.Reject):
            act.args_digest({"k": 1.5})

    def test_17_other_environment(self):
        self.rejects(act.sign(self.user, self.obj(scope="staging")))

    def test_18_crash_after_claim_then_target_change(self):
        s = act.sign(self.user, self.o)
        a = self.ex.claim(s, NOW, ARGS)
        with self.assertRaises(RuntimeError):
            self.ex.execute(a, ARGS, lambda *x: "done", crash_before_withdraw=True)
        self.nothing()
        with self.assertRaises(act.Reject):      # 선점·nonce 는 이미 소비 → 새 서명 필요
            self.run_one(s)
        self.nothing()

    def test_19_target_changes_after_verify(self):
        s = act.sign(self.user, self.o)
        a = self.ex.claim(s, NOW, ARGS)
        self.live_state["REQ-0001"]["head"] = "c" * 40
        with self.assertRaises(act.Reject):
            self.ex.execute(a, ARGS, lambda *x: "done")
        self.nothing()


class Schema(Base):
    def test_unknown_field_and_bad_values(self):
        for bad in (dict(self.o, extra=1), {k: v for k, v in self.o.items() if k != "nonce"}, dict(self.o, action="delete"),
                    dict(self.o, sha="abc"), dict(self.o, cost_cap="1e3"), dict(self.o, pr=True)):
            with self.assertRaises(act.Reject):
                act.canonical(bad)

    def test_executor_uses_verified_values_not_caller_ones(self):
        a = self.ex.claim(act.sign(self.user, self.o), NOW, ARGS)
        seen = []
        self.ex.execute(a, ARGS, lambda *x: seen.append(x))
        self.assertEqual(seen, [("o/ai-hq", 7, SHA, "merge", ARGS)])


if __name__ == "__main__":
    unittest.main()
