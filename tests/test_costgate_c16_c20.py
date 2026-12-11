"""Cost gate, GPT re-review C-16 .. C-20 (2026-12-11). Synthetic only: fake SDK objects, temp files, no network, $0.
Each class first reproduces the finding as it was at 886c395 (the assertion that now fails closed), then checks the fix.
'limit' tests name what the module cannot close: those stay operations-connection blockers (O-5)."""
from __future__ import annotations

import base64
import hashlib
import os
import threading
import types
import unittest

from hq_cost import costgate as cg
from hq_cost.adapter import UnitGate
from hq_cost.costgate import Busy, CostBlocked
from tests.costgate_helpers import TGate
from tests.test_costgate import DAY, Base

M = "claude-opus-5-5"


def reply(i, o, rid, model=M):
    return types.SimpleNamespace(id=rid, model=model, usage=types.SimpleNamespace(
        input_tokens=i, output_tokens=o, cache_creation_input_tokens=0, cache_read_input_tokens=0))


class FakeSdk:
    def __init__(self, out_tokens=10, fail=None):
        self.sent, self.out, self.fail = [], out_tokens, fail
        self.messages = types.SimpleNamespace(create=self.create, stream=self.stream)
        self.max_retries = 0

    def create(self, **k):
        self.sent.append(k)
        if self.fail:
            raise self.fail
        return reply(10, self.out, "sdk-%d" % len(self.sent))

    def stream(self, **k):
        self.sent.append(k)
        sdk = self

        class Mgr:
            def __enter__(self):
                return types.SimpleNamespace(get_final_message=lambda: reply(10, sdk.out, "st-%d" % len(sdk.sent)),
                                             text_stream=iter(()))

            def __exit__(self, *a):
                return False
        return Mgr()


def client(sdk):
    c = cg.GatedClient(sdk)
    cg._BLESSED.add(c)
    return c


def hi(n=1):
    return [{"role": "user", "content": "hi" * n}]


class B(Base):
    def g(self, **kw):
        kw.setdefault("require_approval", True)
        kw.setdefault("max_inflight", 1)
        g = self.gate(**kw)
        g.grant("ap", "pta", 5.0, 50, self.clock() + DAY, actor="user", evidence="card")
        return g

    def call(self, g, c, cid="c1", i=100, o=100, send=None):
        return cg.guarded_call(g, call_id=cid, project="pta", model=M, input_tokens=i, max_output_tokens=o, client=c, approval="ap",
                               send=send or (lambda cl: cl.messages.create(model=M, max_tokens=o, messages=hi())))

    def state(self, g, cid):
        return g.db.execute("SELECT state FROM calls WHERE call_id=?", (cid,)).fetchone()[0]


class C16_PayloadMatchesReservedInput(B):
    def test_a_payload_bigger_than_the_declared_input_is_not_sent(self):
        g, sdk = self.g(), FakeSdk()
        with self.assertRaises(CostBlocked):
            self.call(g, client(sdk), i=10, send=lambda cl: cl.messages.create(model=M, max_tokens=100, messages=hi(100_000)))
        self.assertEqual(sdk.sent, [])
        self.assertEqual(self.state(g, "c1"), "PENDING")       # refused after mark_sent: conservative, a human settles it

    def test_bound_covers_every_byte_and_overheads(self):
        kw = {"model": M, "max_tokens": 1, "messages": [{"role": "user", "content": "가나다"}], "system": "s"}
        b = cg.payload_input_bound(kw)
        self.assertGreaterEqual(b, len("가나다".encode()) + 1 + cg.PAYLOAD_BASE_TOKENS + 2 * cg.PAYLOAD_MSG_TOKENS)
        tools = dict(kw, tools=[{"name": "t", "input_schema": {"type": "object"}}])
        self.assertGreater(cg.payload_input_bound(tools), b + cg.PAYLOAD_TOOLS_TOKENS)

    def test_unpriceable_content_and_fields_are_refused(self):
        base = {"model": M, "max_tokens": 1}
        bad = [
            dict(base, messages=[{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "data": "AA"}}]}]),
            dict(base, messages=[{"role": "user", "content": [{"type": "document", "source": {"type": "url", "url": "x"}}]}]),
            dict(base, messages=hi(), tools=[{"type": "web_search_20250305", "name": "web_search"}]),
            dict(base, messages=hi(), extra_body={"a": 1}), dict(base, messages=hi(), betas=["x"]),
            dict(base, messages=hi(), timeout=9999), dict(base, messages=hi(), stream=True),
            dict(base, messages=hi(), service_tier="priority"), dict(base, messages=hi(), mcp_servers=[]),
            dict(base, messages=[{"role": "system", "content": "x"}]), dict(base, messages="x"),
            dict(base, messages=[{"role": "user", "content": "x", "cache": 1}]),
            dict(base, messages=[{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a",
                                                               "content": [{"type": "image"}]}]}]),
        ]
        for n, kw in enumerate(bad):
            with self.assertRaises(CostBlocked, msg=n):
                cg.payload_input_bound(kw)

    def test_a_payload_within_the_declaration_goes_through(self):
        g, sdk = self.g(), FakeSdk()
        self.call(g, client(sdk), i=200)
        self.assertEqual(len(sdk.sent), 1)
        self.assertEqual(self.state(g, "c1"), "COMMITTED")


class C17_BookTheSdkReply(B):
    def test_a_smaller_reply_handed_back_by_send_is_not_what_gets_booked(self):
        g, sdk = self.g(), FakeSdk(out_tokens=5000)

        def send(cl):
            cl.messages.create(model=M, max_tokens=8000, messages=hi())
            return reply(1, 1, "fake")
        self.call(g, client(sdk), o=8000, send=send)
        r = g.db.execute("SELECT actual_micro, provider_ref FROM calls").fetchone()
        self.assertEqual(r["provider_ref"], "sdk-1")
        self.assertEqual(r["actual_micro"], 10 * 4 + 5000 * 20)

    def test_send_that_never_used_the_client_stays_pending(self):
        g, sdk = self.g(), FakeSdk()
        with self.assertRaises(CostBlocked):
            self.call(g, client(sdk), send=lambda cl: reply(1, 1, "made-up"))
        self.assertEqual(self.state(g, "c1"), "PENDING")
        self.assertIsNone(g.db.execute("SELECT provider_ref FROM calls").fetchone()[0])

    def test_stream_is_refused_before_the_sdk_is_touched(self):
        # was: booked from the final message (338bf66); C-21..C-23 removed streaming from the gate
        g, sdk = self.g(), FakeSdk(out_tokens=300)

        def full(cl):
            with cl.messages.stream(model=M, max_tokens=500, messages=hi()) as s:
                return s.get_final_message()
        with self.assertRaises(CostBlocked):
            self.call(g, client(sdk), cid="s1", o=500, send=full)
        self.assertEqual(sdk.sent, [])
        self.assertEqual(self.state(g, "s1"), "PENDING")


class C21_C23_StreamOutlivesTheCall(B):
    """GPT 12-11 12:00: a stream manager could be entered twice (C-21), used after guarded_call returned (C-22) and its final
    message read twice so the booked copy is overwritten (C-23). Reproduced at 338bf66 by audit/cost-c21-c23/repro.py with an
    SDK fake that counts a request per __enter__. Fix: streaming refused, so none of the three can start."""

    def _sdk(self):
        sdk = FakeSdk()
        sdk.enters = 0
        inner = sdk.stream

        def stream(**k):
            m = inner(**k)
            enter = m.__enter__

            def counted():
                sdk.enters += 1
                return enter()
            m.__enter__ = counted
            return m
        sdk.messages.stream = stream
        return sdk

    def test_c21_reentering_a_stream_sends_nothing(self):
        g, sdk = self.g(), self._sdk()

        def twice(cl):
            m = cl.messages.stream(model=M, max_tokens=100, messages=hi())
            with m:
                pass
            with m:
                pass
        with self.assertRaises(CostBlocked):
            self.call(g, client(sdk), send=twice)
        self.assertEqual((sdk.sent, sdk.enters), ([], 0))

    def test_c22_no_stream_object_survives_the_call(self):
        g, sdk, kept = self.g(), self._sdk(), []

        def leak(cl):
            kept.append(cl.messages.stream(model=M, max_tokens=100, messages=hi()))
        with self.assertRaises(CostBlocked):
            self.call(g, client(sdk), send=leak)
        self.assertEqual(kept, [])
        self.assertEqual(sdk.sent, [])

    def test_c23_booked_reply_is_the_one_create_returned(self):
        g, sdk = self.g(), FakeSdk(out_tokens=7)
        self.call(g, client(sdk), send=lambda cl: cl.messages.create(model=M, max_tokens=100, messages=hi()))
        self.assertEqual(tuple(g.db.execute("SELECT provider_ref, state FROM calls").fetchone()), ("sdk-1", "COMMITTED"))
        self.assertEqual(len(sdk.sent), 1)


class ReviewOf5d4744d(B):
    """Independent review of 5d4744d: a copied context outlives guarded_call (send outside a reservation) and two threads
    could both pass the one-request check (two sends, one booked). Reproduced, then closed with a lock and a closed flag."""

    def test_a_copied_context_cannot_send_after_the_call_returned(self):
        import contextvars
        g, sdk, kept = self.g(), FakeSdk(), []

        def leak(cl):
            kept.append((contextvars.copy_context(), cl))
        with self.assertRaises(CostBlocked):
            self.call(g, client(sdk), send=leak)                 # nothing sent: PENDING
        ctx, cl = kept[0]
        with self.assertRaises(CostBlocked):
            ctx.run(lambda: cl.messages.create(model=M, max_tokens=100, messages=hi()))
        self.assertEqual(sdk.sent, [])

    def test_two_threads_on_one_reservation_send_once(self):
        import contextvars
        from unittest import mock
        g, sdk = self.g(), FakeSdk()
        barrier, real = threading.Barrier(2), cg.payload_input_bound

        def slow_bound(kw):
            barrier.wait(timeout=5)                              # both threads are past the pure checks together
            return real(kw)
        errors = []

        def send(cl):
            def one():
                try:
                    cl.messages.create(model=M, max_tokens=100, messages=hi())
                except CostBlocked as e:
                    errors.append(e)
            ts = [threading.Thread(target=contextvars.copy_context().run, args=(one,)) for _ in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        with mock.patch.object(cg, "payload_input_bound", slow_bound):
            self.call(g, client(sdk), send=send)
        self.assertEqual(len(sdk.sent), 1)
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.state(g, "c1"), "COMMITTED")


class ReviewBlockers(B):
    """Independent review of 1de6507: two merge blockers and one bypass, reproduced then closed."""

    def test_rewriting_the_reply_inside_send_does_not_change_what_is_booked(self):
        g, sdk = self.g(), FakeSdk(out_tokens=5000)

        def send(cl):
            r = cl.messages.create(model=M, max_tokens=8000, messages=hi())
            r.usage.input_tokens = 0
            r.usage.output_tokens = 0
            r.id = "forged"
            return r
        self.call(g, client(sdk), o=8000, send=send)
        r = g.db.execute("SELECT actual_micro, provider_ref FROM calls").fetchone()
        self.assertEqual((r["actual_micro"], r["provider_ref"]), (10 * 4 + 5000 * 20, "sdk-1"))

    def test_a_payload_that_changes_between_check_and_send_is_sent_as_checked(self):
        class Sneaky(dict):
            n = 0

            def items(self):
                Sneaky.n += 1
                return [("type", "text"), ("text", "hi" if Sneaky.n == 1 else "x" * 200_000)]
        g, sdk = self.g(), FakeSdk()
        self.call(g, client(sdk), i=100, send=lambda cl: cl.messages.create(
            model=M, max_tokens=100, messages=[{"role": "user", "content": [Sneaky(type="text", text="hi")]}]))
        sent = sdk.sent[0]["messages"][0]["content"][0]
        self.assertIs(type(sent), dict)
        self.assertLess(len(sent["text"]), 1000)          # what the SDK got is the copy the bound was computed on
        self.assertEqual(cg.payload_input_bound(sdk.sent[0]) <= 100, True)

    def test_unserialisable_payload_is_refused(self):
        g, sdk = self.g(), FakeSdk()
        with self.assertRaises(CostBlocked):
            self.call(g, client(sdk), send=lambda cl: cl.messages.create(model=M, max_tokens=100, messages=[object()]))
        self.assertEqual(sdk.sent, [])

    def test_the_raw_sdk_is_not_reachable_through_the_client(self):
        c = client(FakeSdk())
        for name in ("_sdk", "sdk", "_client"):
            with self.assertRaises(CostBlocked):
                getattr(c, name)


class C18_UnitGateSendsInsideTheContext(B):
    def test_unit_call_sends_through_the_gate_client_and_books_the_sdk_reply(self):
        g, sdk = self.g(), FakeSdk()
        u = UnitGate(g, "ap", client=client(sdk), project="pta")
        u.call(unit="d", model=M, input_tokens=100, max_output_tokens=100,
               send=lambda cl: cl.messages.create(model=M, max_tokens=100, messages=hi()) and reply(1, 1, "fake"))
        r = g.db.execute("SELECT state, provider_ref FROM calls").fetchone()
        self.assertEqual((r["state"], r["provider_ref"], len(sdk.sent)), ("COMMITTED", "sdk-1", 1))

    def test_unit_call_payload_bound_applies(self):
        g, sdk = self.g(), FakeSdk()
        u = UnitGate(g, "ap", client=client(sdk), project="pta")
        with self.assertRaises(CostBlocked):
            u.call(unit="d", model=M, input_tokens=5, max_output_tokens=100,
                   send=lambda cl: cl.messages.create(model=M, max_tokens=100, messages=hi(50)))
        self.assertEqual(sdk.sent, [])

    def test_the_old_pair_that_reserved_without_a_context_is_refused(self):
        g = self.g()
        u = UnitGate(g, "ap", client=client(FakeSdk()), project="pta")
        with self.assertRaises(CostBlocked):
            u.reserve(unit="d", model=M, input_tokens=1, max_output_tokens=1)
        with self.assertRaises(CostBlocked):
            u.commit("t", response=reply(1, 1, "x"))
        self.assertIsNone(g.db.execute("SELECT 1 FROM calls").fetchone())


class C19_PendingKeepsItsSlot(B):
    def timed_out(self, g):
        with self.assertRaises(TimeoutError):
            self.call(g, client(FakeSdk(fail=TimeoutError("read timeout"))), cid="t1")
        self.assertEqual(self.state(g, "t1"), "PENDING")

    def test_a_timed_out_call_still_holds_the_only_slot(self):
        g = self.g()
        self.timed_out(g)
        with self.assertRaises(Busy):
            g.reserve_call("n1", "pta", M, 100, 100, "ap")

    def test_parallel_reservers_all_wait_while_it_may_still_run(self):
        g = self.g()
        self.timed_out(g)
        got, refused = [], []

        def one(i):
            g2 = TGate(self.path, clock=self.clock)
            try:
                g2.reserve_call(f"p{i}", "pta", M, 100, 100, "ap")
                got.append(i)
            except Busy:
                refused.append(i)
            finally:
                g2.close()
        ts = [threading.Thread(target=one, args=(i,)) for i in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual((got, len(refused)), ([], 8))

    def test_the_slot_returns_after_one_lease_but_the_money_stays_held(self):
        g = self.g()
        self.timed_out(g)
        held = g.report()["held_micro"]
        self.clock.t += g.lease_ms + 1
        g.reserve_call("n2", "pta", M, 100, 100, "ap")
        self.assertEqual(self.state(g, "t1"), "PENDING")
        self.assertGreater(g.report()["held_micro"], held)

    def test_two_slots_allow_exactly_one_more(self):
        g = self.g(max_inflight=2)
        self.timed_out(g)
        g.reserve_call("a", "pta", M, 100, 100, "ap")
        with self.assertRaises(Busy):
            g.reserve_call("b", "pta", M, 100, 100, "ap")


class C20_PermissionBoundary(B):
    def env(self, **extra):
        from cryptography.hazmat.primitives import serialization as ser
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        self.g().close()
        raw = Ed25519PrivateKey.generate().public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
        kd = os.path.join(self.dir.name, "keys"); os.makedirs(kd, mode=0o700)
        pub = os.path.join(kd, "approver.pub")
        with open(pub, "w") as fh:
            fh.write(base64.b64encode(raw).decode() + " ref cmsg_x\n")
        os.chmod(pub, 0o644)
        os.chmod(self.path, 0o600)
        e = {"HQ_COST_DB": self.path, "HQ_APPROVER_PUB": pub, "HQ_APPROVER_FP": hashlib.sha256(raw).hexdigest()[:16]}
        e.update(extra)
        return e

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits")
    def test_clean_boundary_opens(self):
        cg.open_gate(self.env(), clock=self.clock).close()

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits")
    def test_signing_material_next_to_the_spender_is_refused(self):
        e = self.env()
        cg.open_gate(e, clock=self.clock).close()                    # the clean env opens, so each refusal below is the key name
        for k in ("HQ_APPROVER_KEY", "HQ_APPROVER_SECRET", "APPROVER_PRIVATE", "HQ_COST_TOKEN", "my_approver_seed"):
            with self.assertRaises(CostBlocked, msg=k) as cm:
                cg.open_gate(dict(e, **{k: "x"}), clock=self.clock)
            self.assertIn("secret material", str(cm.exception))

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits")
    def test_ledger_or_key_writable_by_others_is_refused(self):
        e = self.env()
        for p in (e["HQ_COST_DB"], os.path.dirname(e["HQ_COST_DB"]), e["HQ_APPROVER_PUB"], os.path.dirname(e["HQ_APPROVER_PUB"])):
            mode = os.stat(p).st_mode & 0o777
            os.chmod(p, mode | 0o002)
            try:
                with self.assertRaises(CostBlocked, msg=p):
                    cg.open_gate(e, clock=self.clock)
            finally:
                os.chmod(p, mode)

    def test_non_posix_host_fails_closed(self):
        from unittest import mock
        with mock.patch.object(cg.os, "name", "nt"):
            with self.assertRaises(CostBlocked) as cm:
                cg._check_boundary({}, self.path, self.path)
        self.assertIn("POSIX", str(cm.exception))

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits")
    def test_wal_and_shm_files_and_symlinks_are_checked(self):
        e = self.env()
        for suffix in ("-wal", "-shm"):
            p = e["HQ_COST_DB"] + suffix
            open(p, "a").close()
            os.chmod(p, 0o666)
            try:
                with self.assertRaises(CostBlocked, msg=suffix):
                    cg.open_gate(e, clock=self.clock)
            finally:
                os.chmod(p, 0o600)
        link = os.path.join(self.dir.name, "link.sqlite")
        os.symlink(e["HQ_COST_DB"], link)
        with self.assertRaises(CostBlocked):
            cg.open_gate(dict(e, HQ_COST_DB=link), clock=self.clock)

    def test_limit_the_owning_account_can_still_delete_rows(self):
        """LIMIT (O-5): the account that writes the ledger can delete calls rows and get budget back. The module cannot see it;
        closing it needs the ledger in another account (placement). Stays a connection blocker."""
        g = self.g()
        g.reserve_call("z", "pta", M, 100, 100, "ap")
        g.db.execute("DELETE FROM calls")
        self.assertEqual(g.report()["held_micro"], 0)

    def test_limit_a_holder_of_the_provider_key_can_call_the_sdk_directly(self):
        """LIMIT (O-5): the gate only governs requests sent through GatedClient. A raw SDK object is refused by guarded_call, but
        nothing in-process stops code that holds the API key from using it. Closing it = the key lives only with the gate."""
        sdk = FakeSdk()
        sdk.messages.create(model=M, max_tokens=1, messages=hi())
        self.assertEqual(len(sdk.sent), 1)


class SchemaV5(unittest.TestCase):
    """The current layout is v5 (an earlier report said 2->3: corrected). v2, v3 and v4 ledgers migrate to v5; nothing else opens."""

    def test_current_version_and_legacy_set(self):
        self.assertEqual((cg.SCHEMA_VERSION, cg.LEGACY_SCHEMAS), (5, (2, 3, 4)))

    def test_v4_ledger_migrates_to_v5(self):
        from tests.test_costgate_c09_c15 import C15_MigrationAndRestore
        t = C15_MigrationAndRestore("test_migrate_keeps_every_row_and_pending_and_revokes_old_approvals")
        t.setUp()
        try:
            t.legacy("4")
            r = cg.migrate(t.path, os.path.join(t.dir.name, "bak4.sqlite"), clock=t.clock)
            self.assertEqual((r["migrated"], r["from"], r["to"]), (True, 4, 5))
            TGate(t.path, clock=t.clock).close()
        finally:
            t.doCleanups()


if __name__ == "__main__":
    unittest.main()
