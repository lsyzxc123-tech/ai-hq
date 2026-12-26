import itertools
import threading
import unittest

from hq_c4 import signedloop as sl
from hq_c4.toctou import KEY_RE, Refused, fingerprint, guarded_run

KEY = hashlib = None
FP = fingerprint(task="t1", kind="shadow", target="a1", inputs_sha256="ab" * 32, approval_id="cmsg_x1", executor="a1")
CID = "claim-0001"


class World:
    """공유 원격(조건부 갱신) + 독립 로컬 원장. 호출 순서·인자·영속 상태를 전부 기록."""
    remote = None

    def __init__(self, remote=None, cid=CID, **over):
        self.remote = remote if remote is not None else {"claims": {}, "lock": threading.Lock(), "effects": []}
        self.cid, self.calls, self.states, self.over = cid, [], [], over
        self.claimed = {}

    def ctx_ok(self, ctx):
        return ctx == {"key": FP, "claim_id": self.cid}

    def _ov(self, name, default):
        v = self.over.get(name, default)
        if isinstance(v, Exception):
            raise v
        return v(default) if callable(v) else v

    def started(self, ctx):
        self.calls.append("started"); return self._ov("started", {"present": False, **ctx})

    def claim(self, ctx):
        self.calls.append("claim")
        assert self.ctx_ok(ctx)
        if ctx["key"] in self.claimed:
            return {"claimed": False, "dup": True, **ctx}
        self.claimed[ctx["key"]] = True
        return self._ov("claim", {"claimed": True, **ctx})

    def push(self, ctx):
        self.calls.append("push"); assert self.ctx_ok(ctx)
        d = None
        with self.remote["lock"]:
            if ctx["key"] in self.remote["claims"]:
                d = {"pushed": False, **ctx}
            else:
                self.remote["claims"][ctx["key"]] = ctx["claim_id"]; d = {"pushed": True, **ctx}
        return self._ov("push", d)

    def recheck(self, ctx):
        self.calls.append("recheck"); assert self.ctx_ok(ctx)
        return self._ov("recheck", {**ctx, "checks": {k: True for k in ("approval", "expiry", "revoked_absent", "not_stopped", "budget_reserved", "owner")}})

    def run(self, ctx):
        self.calls.append("run"); assert self.ctx_ok(ctx)
        with self.remote["lock"]:
            self.remote["effects"].append(ctx["claim_id"])
        return self._ov("run", {"executed": True, "effect_id": "eff-" + ctx["claim_id"], **ctx})

    def record(self, ctx, state, detail):
        self.calls.append("record:" + state)
        r = self._ov("record", {"recorded": True, **ctx})
        if isinstance(r, dict) and r.get("recorded") is True:
            self.states.append(state)
        return r

    def go(self, cid=None):
        return guarded_run(FP, cid or self.cid, self)


CTX = {"key": FP, "claim_id": CID}
OTHER = {"key": "b" * 64, "claim_id": "claim-0002"}


class NoThreadErrors(unittest.TestCase):
    """스레드 안에서 처리 안 된 예외는 시험 실패로 전달한다(스레드가 조용히 죽어도 OK 로 끝나는 거짓 통과 방지)."""
    def setUp(self):
        self._errs, self._old = [], threading.excepthook
        threading.excepthook = lambda a: self._errs.append(a)

    def tearDown(self):
        threading.excepthook = self._old
        self.assertEqual(self._errs, [], "스레드 미처리 예외: %r" % [(e.exc_type.__name__, str(e.exc_value)) for e in self._errs])


class Toctou(NoThreadErrors):
    def test_ok_order_and_state(self):
        w = World(); o = w.go()
        self.assertEqual((o.state, o.success, o.executed, o.pushed), ("DONE", True, True, True))
        self.assertEqual(w.calls, ["started", "claim", "push", "recheck", "run", "record:DONE"])
        self.assertEqual(w.states, ["DONE"]); self.assertEqual(w.remote["effects"], [CID])

    def test_started_must_be_confirmed_absent(self):
        for v in (None, False, True, {"present": True}, {"present": None}, {"present": 0}, "no", OSError("x"), {"present": False},
                  {"present": False, **OTHER}, {"present": False, "key": FP, "claim_id": "claim-0002"}, {"present": False, **CTX, "extra": 1},
                  {"present": True, **CTX}, {"present": 0, **CTX}):
            w = World(started=v)
            with self.assertRaises(Refused): w.go()
            self.assertEqual(w.calls, ["started"])   # claim 도 안 함

    def test_claim_unconfirmed_blocks_push(self):
        for v in (None, False, {"claimed": False}, {"claimed": 1, "key": FP, "claim_id": CID}, {"claimed": True}, {"claimed": True, "key": FP, "claim_id": "other"}, OSError("db"),
                  {"claimed": True, "dup": True, **CTX}, {"claimed": True, **CTX, "extra": 1}, {"claimed": False, **CTX}, {"claimed": False, "dup": True}, {"claimed": False, "dup": 1, **CTX},
                  {"claimed": True, "dup": False, **CTX}, {"claimed": True, **OTHER}):
            w = World(claim=v); o = w.go()
            self.assertEqual(o.state, "CLAIM_UNKNOWN"); self.assertFalse(o.success); self.assertFalse(o.retryable)
            self.assertNotIn("push", w.calls); self.assertEqual(w.remote["effects"], [])

    def test_claim_dup_refused(self):
        w = World(); w.go()
        w2 = World(remote=w.remote); w2.claimed = dict(w.claimed)
        with self.assertRaises(Refused): w2.go()

    def test_push_rejected_is_closed_and_retryable_only_if_recorded(self):
        w = World(); World(remote=w.remote, cid="claim-other").go()
        o = w.go(); self.assertEqual((o.state, o.executed, o.pushed, o.retryable, o.recorded), ("PUSH_REJECTED", False, False, True, True))
        self.assertEqual(w.states, ["PUSH_REJECTED"]); self.assertNotIn("run", w.calls)
        w = World(record=OSError("disk")); World(remote=w.remote, cid="claim-other").go()
        o = w.go(); self.assertFalse(o.retryable); self.assertFalse(o.recorded); self.assertEqual(w.states, [])

    def test_push_unknown_variants(self):
        for v in (None, False, True, "ok", {"pushed": True}, {"pushed": "yes", "key": FP, "claim_id": CID}, {"pushed": True, "key": FP, "claim_id": "other"}, OSError("net"),
                  {"pushed": True, **CTX, "extra": 1}, {"pushed": False, **CTX, "extra": 1}, {"pushed": True, **OTHER}):
            w = World(push=v); o = w.go()
            self.assertEqual((o.state, o.executed, o.pushed, o.retryable), ("PUSH_UNKNOWN", False, "UNKNOWN", False), v)
            self.assertNotIn("run", w.calls); self.assertEqual(w.states, ["PUSH_UNKNOWN"])

    def test_recheck_each_condition_denies(self):
        for k in ("approval", "expiry", "revoked_absent", "not_stopped", "budget_reserved", "owner"):
            checks = {x: True for x in ("approval", "expiry", "revoked_absent", "not_stopped", "budget_reserved", "owner")}; checks[k] = False
            w = World(recheck={"key": FP, "claim_id": CID, "checks": checks}); o = w.go()
            self.assertEqual((o.state, o.executed, o.pushed, o.retryable), ("RECHECK_DENIED", False, True, False), k)
            self.assertNotIn("run", w.calls)

    def test_recheck_error_or_bad_shape_denies(self):
        full = {k: True for k in ("approval", "expiry", "revoked_absent", "not_stopped", "budget_reserved", "owner")}
        for v in (OSError("조회 실패"), None, True, {"key": FP, "claim_id": CID}, {**CTX, "checks": full, "extra": False}, {**OTHER, "checks": full}, {"checks": full}, {"key": FP, "claim_id": CID, "checks": {"approval": True}},
                  {"key": FP, "claim_id": "other", "checks": {k: True for k in ("approval", "expiry", "revoked_absent", "not_stopped", "budget_reserved", "owner")}},
                  {"key": FP, "claim_id": CID, "checks": {k: 1 for k in ("approval", "expiry", "revoked_absent", "not_stopped", "budget_reserved", "owner")}}):
            w = World(recheck=v); self.assertEqual(w.go().state, "RECHECK_DENIED", v); self.assertNotIn("run", w.calls)

    def test_run_failure_values_never_done(self):
        for v in (None, False, True, "ok", {}, {"executed": 1}, {"executed": True}, {"executed": True, "effect_id": "", "key": FP, "claim_id": CID},
                  {"executed": True, "effect_id": "e", "key": FP, "claim_id": "other"}, TimeoutError("t"),
                  {"executed": True, "effect_id": "e", **CTX, "extra": 1}, {"executed": True, "effect_id": 5, **CTX}, {"executed": True, "effect_id": "e", **OTHER}):
            w = World(run=v); o = w.go()
            self.assertEqual((o.state, o.executed, o.success), ("EXEC_UNKNOWN", "UNKNOWN", False), v)
            self.assertNotIn("record:DONE", w.calls); self.assertEqual(w.states, ["EXEC_UNKNOWN"])

    def test_run_explicit_refusal(self):
        w = World(run={"executed": False, "key": FP, "claim_id": CID}); o = w.go()
        self.assertEqual((o.state, o.executed, o.retryable, o.success), ("EXEC_REFUSED", False, False, False))
        w = World(run={"executed": False, "key": FP, "claim_id": CID, "extra": 1}); self.assertEqual(w.go().state, "EXEC_UNKNOWN")

    def test_record_failure_values_not_success(self):
        for v in (None, False, {"recorded": False}, {"recorded": 1, "key": FP, "claim_id": CID}, {"recorded": True}, {"recorded": True, "key": FP, "claim_id": "other"}, OSError("w"), {"recorded": True, **CTX, "extra": 1}):
            w = World(record=lambda d, v=v: (_ for _ in ()).throw(v) if isinstance(v, Exception) else v); o = w.go()
            self.assertFalse(o.success, v); self.assertEqual(o.state, "RECORD_FAILED"); self.assertTrue(o.executed); self.assertFalse(o.retryable)

    def test_exception_text_not_recorded(self):
        w = World(run=RuntimeError("SECRET-TOKEN-123")); o = w.go()
        self.assertNotIn("SECRET", o.detail); self.assertIn("RuntimeError", o.detail)

    def test_recheck_extra_field_and_secret_in_claim_error(self):
        full = {k: True for k in ("approval", "expiry", "revoked_absent", "not_stopped", "budget_reserved", "owner")}
        w = World(recheck={"key": FP, "claim_id": CID, "checks": {**full, "extra": True}}); self.assertEqual(w.go().state, "RECHECK_DENIED")
        w = World(claim=RuntimeError("SECRET-CLAIM")); o = w.go(); self.assertNotIn("SECRET", o.detail); self.assertIn("RuntimeError", o.detail)
        w = World(push=RuntimeError("SECRET-PUSH")); o = w.go(); self.assertNotIn("SECRET", o.detail)

    def test_after_unknown_states_started_blocks_rerun(self):
        # 정산 전 재시작: 영속 원장이 PRESENT 를 돌려주면 같은 지문은 거부
        w = World(run=TimeoutError()); w.go()
        w2 = World(remote=w.remote, started={"present": True})
        with self.assertRaises(Refused): w2.go()

    def test_receipt_other_key_same_claim_id_and_vice_versa(self):
        """key 만 다르거나 claim_id 만 다른 영수증도 각 포트에서 미확정."""
        other_key = {"key": "b" * 64, "claim_id": CID}; other_cid = {"key": FP, "claim_id": "claim-0002"}
        full = {k: True for k in ("approval", "expiry", "revoked_absent", "not_stopped", "budget_reserved", "owner")}
        for oc in (other_key, other_cid):
            with self.assertRaises(Refused): World(started={"present": False, **oc}).go()
            self.assertEqual(World(claim={"claimed": True, **oc}).go().state, "CLAIM_UNKNOWN")
            self.assertEqual(World(push={"pushed": True, **oc}).go().state, "PUSH_UNKNOWN")
            self.assertEqual(World(push={"pushed": False, **oc}).go().state, "PUSH_UNKNOWN")
            self.assertEqual(World(recheck={**oc, "checks": full}).go().state, "RECHECK_DENIED")
            self.assertEqual(World(run={"executed": True, "effect_id": "e", **oc}).go().state, "EXEC_UNKNOWN")
            self.assertEqual(World(run={"executed": False, **oc}).go().state, "EXEC_UNKNOWN")
            self.assertEqual(World(record={"recorded": True, **oc}).go().state, "RECORD_FAILED")
            self.assertEqual(World(claim={"claimed": False, "dup": True, **oc}).go().state, "CLAIM_UNKNOWN")

    def test_bad_inputs(self):
        with self.assertRaises(ValueError): guarded_run("short", CID, World())
        with self.assertRaises(ValueError): guarded_run(FP, "x y", World())
        with self.assertRaises(ValueError): fingerprint(task="t")
        self.assertTrue(KEY_RE.fullmatch(FP))
        for k, c in ((FP + "\n", CID), (FP, CID + "\n"), (FP.upper(), CID), (FP[:-1], CID)):
            w = World()
            with self.assertRaises(ValueError): guarded_run(k, c, w)
            self.assertEqual(w.calls, [])

    def test_fingerprint_changes_with_any_field(self):
        base = dict(task="t1", kind="shadow", target="a1", inputs_sha256="ab" * 32, approval_id="cmsg_x1", executor="a1")
        for k in base:
            self.assertNotEqual(fingerprint(**{**base, k: base[k] + "x"}), FP)

    def test_concurrent_independent_ledgers_shared_remote(self):
        remote = {"claims": {}, "lock": threading.Lock(), "effects": []}
        n = 8; barrier = threading.Barrier(n); res, errs, worlds = [], [], []
        def w(i):
            wd = World(remote=remote, cid="claim-%04d" % i); worlds.append(wd)
            try:
                barrier.wait(timeout=5); res.append(wd.go().state)
            except Exception as e:
                errs.append(e)
        ts = [threading.Thread(target=w, args=(i,)) for i in range(n)]
        [t.start() for t in ts]; [t.join(10) for t in ts]
        self.assertFalse([t for t in ts if t.is_alive()]); self.assertEqual(errs, [])
        self.assertEqual(sorted(res), ["DONE"] + ["PUSH_REJECTED"] * 7)
        self.assertEqual(len(remote["effects"]), 1); self.assertEqual(sum("record:DONE" in x.calls for x in worlds), 1)

    def test_budget_contention_different_keys(self):
        budget = {"left": 1}; lock = threading.Lock(); out = []; barrier = threading.Barrier(2)
        fp2 = fingerprint(task="t2", kind="shadow", target="a1", inputs_sha256="cd" * 32, approval_id="cmsg_x1", executor="a1")
        class W(World):
            def __init__(s, key, **k):
                super().__init__(**k); s.key = key
            def ctx_ok(s, ctx): return ctx["key"] == s.key
            def recheck(s, ctx):
                barrier.wait(timeout=5)
                with lock:
                    ok = budget["left"] > 0
                    if ok: budget["left"] -= 1
                c = {k: True for k in ("approval", "expiry", "revoked_absent", "not_stopped", "budget_reserved", "owner")}; c["budget_reserved"] = ok
                return {**ctx, "checks": c}
            def run(s, ctx):
                s.remote["effects"].append(ctx["key"]); return {"executed": True, "effect_id": "e" + ctx["claim_id"], **ctx}
        remote = {"claims": {}, "lock": threading.Lock(), "effects": []}
        def go(key, cid):
            out.append(guarded_run(key, cid, W(key, remote=remote, cid=cid)).state)
        ts = [threading.Thread(target=go, args=(FP, "claim-0001")), threading.Thread(target=go, args=(fp2, "claim-0002"))]
        [t.start() for t in ts]; [t.join(10) for t in ts]
        self.assertEqual(sorted(out), ["DONE", "RECHECK_DENIED"]); self.assertEqual(len(remote["effects"]), 1)


K = bytes(range(32)); KID = "k1"; LED = "ledger-A"; ENV = "env-a1"; T0 = sl.EPOCH_FLOOR + 1000


def mk(n=3, key=K, anchor_every=True):
    store = sl.AnchorStore(); rows = []
    for i in range(n):
        r = sl.commit(rows, key, LED, KID, ENV, store, T0 + i, T0 + i, f"round{i:02d}", {"x": i})
        assert r["complete"]; rows = r["rows"]
    return rows, store


def anchor_of(rows):
    return sl.Anchor(LED, ENV, KID, len(rows), sl.row_hash(rows[-1]))


def v(rows, **kw):
    a = kw.pop("anchor", anchor_of(rows) if rows else None)
    return sl.verify(rows, kw.pop("key", K), kw.pop("ledger", LED), kw.pop("kid", KID), kw.pop("env", ENV), a, **kw)


def resign(row, **chg):
    """공격자 모사: 검증기와 무관하게(NaN 도 허용하는 정규화로) 올바른 키로 서명."""
    import hashlib, hmac, json
    r = {**row, **chg}
    raw = json.dumps({k: r[k] for k in sl.FIELDS if k != "sig"}, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=True, default=str).encode()
    r["sig"] = hmac.new(K, raw, hashlib.sha256).hexdigest(); return r


class Sign(NoThreadErrors):
    def test_valid_and_progress(self):
        rows, store = mk(); self.assertEqual(v(rows)["unprotected_tail"], 0); self.assertEqual(store.get().seq, 3)

    def test_key_rules(self):
        for k in (b"", b"short", None, "x" * 40, bytearray(40)):
            with self.assertRaises(sl.ChainError): sl.append([], k, LED, KID, ENV, None, T0, T0, "round01", {})
        rows, _ = mk()
        with self.assertRaises(sl.ChainError): sl.append(rows, b"z" * 32, LED, KID, ENV, anchor_of(rows), T0 + 9, T0 + 9, "round77", {})

    def test_at_validation_on_write(self):
        rows, _ = mk()
        for bad in (None, float("nan"), -1, 1.5, True, sl.EPOCH_FLOOR - 1, 2 ** 70):
            with self.assertRaises(sl.ChainError): sl.append(rows, K, LED, KID, ENV, anchor_of(rows), bad, T0 + 9, "round77", {})
        with self.assertRaises(sl.ChainError): sl.append(rows, K, LED, KID, ENV, anchor_of(rows), T0 + 1, T0 + 9, "round77", {})        # 직전 대비 역행
        with self.assertRaises(sl.ChainError): sl.append(rows, K, LED, KID, ENV, anchor_of(rows), T0 + 9999, T0 + 9, "round77", {})     # 미래
        sl.append(rows, K, LED, KID, ENV, anchor_of(rows), T0 + 2, T0 + 9, "round02", {})                                              # 동시각 허용

    def test_round_validation_on_write(self):
        rows, _ = mk()
        for bad in (None, 1234, "abc", "../x", "abcd\n", "x" * 65, ""):
            with self.assertRaises(sl.ChainError): sl.append(rows, K, LED, KID, ENV, anchor_of(rows), T0 + 5, T0 + 5, bad, {})

    def test_round_reappearance_rejected(self):
        rows, _ = mk(); ok = sl.append(rows, K, LED, KID, ENV, anchor_of(rows), T0 + 5, T0 + 5, "round02", {"again": 1})   # 같은 회차 연속 OK
        with self.assertRaises(sl.ChainError): sl.append(rows, K, LED, KID, ENV, anchor_of(rows), T0 + 5, T0 + 5, "round00", {})
        self.assertEqual(len(ok), 4)

    def test_verifier_independent_row_forgeries(self):
        rows, _ = mk()
        forged = [
            resign(rows[2], at=None), resign(rows[2], at=float("nan")), resign(rows[2], at=-1), resign(rows[2], round="abcd\n"), resign(rows[2], round=1234),
            resign(rows[2], seq=True), resign(rows[2], seq=0), resign(rows[2], seq="3"), resign(rows[2], body=[1]), resign(rows[2], body={"x": float("nan")}),
            resign(rows[2], at=sl.EPOCH_FLOOR - 5), {**resign(rows[2]), "extra": 1}, {k: v2 for k, v2 in resign(rows[2]).items() if k != "kid"},
            resign(rows[2], prev="G" * 64), resign(rows[2], round="round00"), resign(rows[2], at=T0 - 1), resign(rows[2], ledger="other-ledger"), resign(rows[2], kid="k2"),
        ]
        for i, f in enumerate(forged):
            try:
                a = sl.Anchor(LED, ENV, KID, 2, sl.row_hash(rows[1]))
                sl.verify(rows[:2] + [f], K, LED, KID, ENV, a)
            except (sl.ChainError, TypeError, ValueError):
                continue
            self.fail(f"위조 {i} 통과: {str(f)[:80]}")

    def test_each_condition_individually(self):
        rows, _ = mk(); a = sl.Anchor(LED, ENV, KID, 2, sl.row_hash(rows[1]))
        for name, f in (("prev만", resign(rows[2], prev="a" * 64)), ("seq만", resign(rows[2], seq=9)), ("sig만", {**rows[2], "sig": "b" * 64})):
            with self.subTest(name), self.assertRaises(sl.ChainError): sl.verify(rows[:2] + [f], K, LED, KID, ENV, a)

    def test_body_rules(self):
        rows, _ = mk(); body = {"n": {"a": [1, 2]}}
        out = sl.append(rows, K, LED, KID, ENV, anchor_of(rows), T0 + 5, T0 + 5, "round02", body)
        body["n"]["a"].append(3); self.assertEqual(out[-1]["body"], {"n": {"a": [1, 2]}})                 # 호출자 객체와 분리
        for bad in ([], "s", {"x": float("inf")}, {"x": object()}, {"x": "y" * 70000}):
            with self.assertRaises(sl.ChainError): sl.append(rows, K, LED, KID, ENV, anchor_of(rows), T0 + 5, T0 + 5, "round02", bad)

    def test_first_row_below_floor_and_fake_anchor_type(self):
        rows, _ = mk(1)
        low = resign(rows[0], at=5)
        with self.assertRaises(sl.ChainError): sl.verify([low], K, LED, KID, ENV, sl.Anchor(LED, ENV, KID, 1, sl.row_hash(low)))
        class Fake:
            def astuple(self): return (LED, ENV, KID, 1, sl.row_hash(rows[0]))
            seq = 1; hash = sl.row_hash(rows[0])
        with self.assertRaises(sl.ChainError): sl.verify(rows, K, LED, KID, ENV, Fake())

    def test_tamper_delete_wrongkey(self):
        rows, _ = mk(5); a = anchor_of(rows)
        t = rows[:]; t[1] = {**t[1], "body": {"x": "v"}}
        d = rows[:1] + rows[2:]
        for bad in (t, d):
            with self.assertRaises(sl.ChainError): sl.verify(bad, K, LED, KID, ENV, a)
        with self.assertRaises(sl.ChainError): sl.verify(rows, b"z" * 32, LED, KID, ENV, a)

    def test_anchor_required_and_validated(self):
        rows, _ = mk()
        for a in (None, (0, sl.row_hash(rows[-1])), sl.Anchor.__new__(sl.Anchor)):
            with self.assertRaises(sl.ChainError): sl.verify(rows, K, LED, KID, ENV, a)
        for args in ((LED, ENV, KID, 0, "a" * 64), (LED, ENV, KID, True, "a" * 64), (LED, ENV, KID, 1.0, "a" * 64), (LED, ENV, KID, 1, "A" * 64), (LED, ENV, KID, 1, "a" * 63), ("", ENV, KID, 1, "a" * 64)):
            with self.assertRaises(sl.ChainError): sl.Anchor(*args)

    def test_anchor_zero_seq_cannot_pass(self):
        rows, _ = mk(1)
        with self.assertRaises(sl.ChainError): sl.Anchor(LED, ENV, KID, 0, sl.row_hash(rows[-1]))

    def test_anchor_binding_other_ledger_env_kid(self):
        rows, _ = mk()
        for a in (sl.Anchor("ledger-B", ENV, KID, 3, sl.row_hash(rows[2])), sl.Anchor(LED, "env-x", KID, 3, sl.row_hash(rows[2])), sl.Anchor(LED, ENV, "k2", 3, sl.row_hash(rows[2]))):
            with self.assertRaises(sl.ChainError): sl.verify(rows, K, LED, KID, ENV, a)

    def test_old_anchor_tail_visible_not_hidden(self):
        rows, _ = mk(4); old = sl.Anchor(LED, ENV, KID, 2, sl.row_hash(rows[1]))
        info = sl.verify(rows, K, LED, KID, ENV, old); self.assertEqual(info["unprotected_tail"], 2)     # 꼬리 미보호 구간을 숨기지 않음

    def test_truncation_rollback_fork_and_empty_loss(self):
        rows, _ = mk(4); a = anchor_of(rows)
        with self.assertRaises(sl.ChainError): sl.verify(rows[:3], K, LED, KID, ENV, a)
        with self.assertRaises(sl.ChainError): sl.verify([], K, LED, KID, ENV, a)                         # 원장 소실
        alt = rows[:3] + sl.append(rows[:3], K, LED, KID, ENV, sl.Anchor(LED, ENV, KID, 3, sl.row_hash(rows[2])), T0 + 50, T0 + 50, "roundZZ", {"y": 1})[3:]
        with self.assertRaises(sl.ChainError): sl.verify(alt, K, LED, KID, ENV, a)                        # 분기

    def test_init_mode_only_for_empty(self):
        self.assertEqual(sl.verify([], K, LED, KID, ENV, None, mode="init")["len"], 0)
        rows, _ = mk(1)
        with self.assertRaises(sl.ChainError): sl.verify(rows, K, LED, KID, ENV, None, mode="init")
        with self.assertRaises(sl.ChainError): sl.verify([], K, LED, KID, ENV, anchor_of(rows), mode="init")

    def test_append_requires_valid_existing_chain(self):
        rows, _ = mk(); bad = rows[:]; bad[1] = {**bad[1], "body": {"x": 9}}
        with self.assertRaises(sl.ChainError): sl.append(bad, K, LED, KID, ENV, anchor_of(rows), T0 + 9, T0 + 9, "round02", {})
        with self.assertRaises(sl.ChainError): sl.append(rows, K, LED, KID, ENV, None, T0 + 9, T0 + 9, "round02", {})     # 기준점 없이 잇기 거부

    def test_commit_anchor_unreadable_refuses(self):
        rows, store = mk(); store.down = True
        with self.assertRaises(sl.ChainError): sl.commit(rows, K, LED, KID, ENV, store, T0 + 9, T0 + 9, "round09", {})   # 조회 불가는 쓰기 거부

    def test_commit_interrupted_between_ledger_and_anchor(self):
        rows, store = mk(); good = store.get()
        class Flaky(sl.AnchorStore):
            def cas(s, o, n): raise OSError("중단")
        f = Flaky(good)
        r = sl.commit(rows, K, LED, KID, ENV, f, T0 + 9, T0 + 9, "round09", {"k": 1})
        self.assertFalse(r["complete"]); self.assertEqual(f.get(), good)
        self.assertEqual(sl.verify(r["rows"], K, LED, KID, ENV, good)["unprotected_tail"], 1)             # 기준점 확정 전 줄은 '미보호'로 보임

    def test_anchor_store_no_regress_and_cas(self):
        rows, store = mk(3); cur = store.get(); older = sl.Anchor(LED, ENV, KID, 2, sl.row_hash(rows[1]))
        with self.assertRaises(sl.ChainError): store.cas(cur, older)
        same_seq_other = sl.Anchor(LED, ENV, KID, 3, "f" * 64)
        with self.assertRaises(sl.ChainError): store.cas(cur, same_seq_other)
        self.assertFalse(store.cas(older, cur))

    def test_concurrent_writers_same_old_anchor(self):
        """6명이 모두 같은 옛 기준점을 읽은 뒤(동기화) cas 경쟁: 전원 종료·예외 0·True 1·False 5."""
        rows, store = mk(2); n = 6; barrier = threading.Barrier(n); res, errs = [], []
        class SyncStore(sl.AnchorStore):
            def get(s):
                v = store.get(); barrier.wait(timeout=5); return v
            def cas(s, o, nw): return store.cas(o, nw)
        ss = SyncStore()
        def w(i):
            try:
                res.append(sl.commit(rows, K, LED, KID, ENV, ss, T0 + 10, T0 + 10, f"roundW{i}", {"w": i})["complete"])
            except Exception as e:
                errs.append(e)
        ts = [threading.Thread(target=w, args=(i,)) for i in range(n)]
        [t.start() for t in ts]; [t.join(10) for t in ts]
        self.assertFalse([t for t in ts if t.is_alive()]); self.assertEqual(errs, [])
        self.assertEqual((res.count(True), res.count(False)), (1, 5)); self.assertEqual(store.get().seq, 3)

    def test_concurrent_writers_late_reader_is_explicit_error(self):
        """늦게 읽은 쪽은 낡은 rows 스냅숏이 최신 기준점보다 짧아 ChainError 로 거부돼야 한다(예상된 오류만 허용, 그 밖은 실패)."""
        rows, store = mk(2); n = 6; barrier = threading.Barrier(n); outcome, other = [], []
        def w(i):
            barrier.wait(timeout=5)
            try:
                outcome.append(("done" if sl.commit(rows, K, LED, KID, ENV, store, T0 + 10, T0 + 10, f"roundW{i}", {"w": i})["complete"] else "lost"))
            except sl.ChainError:
                outcome.append("stale")
            except Exception as e:
                other.append(e)
        ts = [threading.Thread(target=w, args=(i,)) for i in range(n)]
        [t.start() for t in ts]; [t.join(10) for t in ts]
        self.assertFalse([t for t in ts if t.is_alive()]); self.assertEqual(other, [])
        self.assertEqual(len(outcome), n); self.assertEqual(outcome.count("done"), 1); self.assertEqual(store.get().seq, 3)

    def test_key_rotation_requires_new_kid(self):
        rows, _ = mk()
        with self.assertRaises(sl.ChainError): sl.verify(rows, K, LED, "k2", ENV, anchor_of(rows))

    def test_exception_text_no_key_leak(self):
        try: sl.append([], b"short-secret", LED, KID, ENV, None, T0, T0, "round01", {})
        except sl.ChainError as e: self.assertNotIn("short-secret", str(e))


if __name__ == "__main__":
    unittest.main()
