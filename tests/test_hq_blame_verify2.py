"""G-P5-BLAME 독립 검증 2차 (12-07) 재현 → 회귀 시험.
G-P5-BLAME independent verification round 2. Each test FAILS while the bug exists."""
import unittest

from hq_core.connect import FAULT_LIMIT
from hq_core.router import COOLDOWN_MS, Router
from hq_core.policy import sign

from test_hq_connect import HubBase, MEDIA
from test_hq_router import AI, EXEC, task


class VerifyBlame2(HubBase):
    def faults(self, unit):
        row = self.q.db.execute("SELECT consecutive FROM unit_faults WHERE unit=?", (unit,)).fetchone()
        return row[0] if row else 0

    def blames(self, unit):
        return [r[0] for r in self.q.db.execute("SELECT blame FROM unit_outcomes WHERE unit=? AND ok=0 ORDER BY id",
                                                (unit,))]

    def req_dep(self, unit, key, who, parent):
        n = self.nonce()
        args = Router.route_args(key, {"value": 1}, unit, "research", task(), 1_000, True, depends_on=[parent])
        return self.q.request_model(key, {"value": 1}, requester=who, unit=unit, action="research", task=task(),
                                    max_cost=1_000, nonce=n, signature=sign(self.keys[who], "route", args, n,
                                                                            self.q.instance), allow_paid=True,
                                    depends_on=[parent])

    def test_unclaimable_job_of_other_unit_cannot_starve_probe(self):
        """_probe_turn counts any due waiting job of another unit, even one that can never be claimed (unmet
        dependency). The victim, last to fail, yields forever and the circuit stays half-open."""
        parent, _ = self.req_unit("media", "p", MEDIA)
        self.assertIsNotNone(self.q.claim(self.w))
        self.wait(31_000)
        self.q.recover()                                   # parent lost its lease with a live worker -> blocked
        self.req_dep("media", "child", MEDIA, parent)      # due now, never claimable (parent never succeeds)
        for i in range(FAULT_LIMIT):
            self.req_unit("securities", f"s{i}", AI)
        victim, st = self.req_unit("securities", "victim", AI)
        self.assertEqual(st, "authorized")
        for i in range(FAULT_LIMIT):
            self.q.act(self.q.claim(self.w), "fail", cost=0)
        self.assertGreater(self.q.db.execute("SELECT open_until FROM resource_health").fetchone()[0], 0)
        self.wait(COOLDOWN_MS + 1_000)
        got = None
        for _ in range(20):                                # 20 x 6 s: well past any fair probe rotation
            got = self.q.claim(self.w)
            if got:
                break
            self.wait(6_000)
        self.assertIsNotNone(got, [tuple(r) for r in self.q.db.execute(
            "SELECT reason FROM events WHERE job=? ORDER BY id DESC LIMIT 2", (victim,))])

    def test_unit_failures_never_become_resource_or_executor_evidence(self):
        """A UNIT-blamed failure is used as evidence against the executor (worker=? AND unit!=? AND ok=0 has no
        blame filter); the next unit's failure becomes UNKNOWN, which then makes the first unit's failure
        RESOURCE. Two units failing every job on a just-proven-healthy resource open the shared circuit."""
        self.prove_healthy()
        for i in range(3):
            for unit, who in (("media", MEDIA), ("securities", AI)):
                self.req_unit(unit, f"{unit}{i}", who)
                c = self.q.claim(self.w)
                if c is None:
                    break
                self.q.act(c, "fail", cost=0)
        # 둘 다 실패하면 원인을 가릴 증거가 없다: 보류(UNKNOWN, 자원 쪽)가 맞다. 막아야 할 것은 부서 귀책(UNIT)
        # 실패가 실행기·자원 증거로 쓰여 RESOURCE 를 만드는 일 — 이제 없음.
        blames = self.blames("media") + self.blames("securities")
        self.assertNotIn("RESOURCE", blames, blames)
        self.assertNotIn("EXECUTOR", blames, blames)

    def test_hung_job_unit_blame_counted(self):
        """Doc section 7: UNIT 'final failure (lease expiry included)' counts toward quarantine. Code records
        UNIT for a lost lease but _released returns before _fault for 'blocked' (low: the budget freeze from the
        unknown cost stops the unit's new work anyway)."""
        self.prove_healthy()
        self.req_unit("media", "h0", MEDIA)
        self.assertIsNotNone(self.q.claim(self.w))
        self.wait(31_000)
        self.q.recover()
        self.assertEqual(self.blames("media"), ["UNIT"])
        self.assertEqual(self.faults("media"), 1)

    def test_hq_side_lease_loss_is_not_unit(self):
        """HQ changes the resource mid-run: renew is refused by HQ policy, the lease expires with a live
        worker that kept trying, and the record/audit says UNIT although HQ ended the run."""
        self.prove_healthy()
        j, _ = self.req_unit("media", "g1", MEDIA)
        c = self.q.claim(self.w)
        # HQ edits the shared resource (new version): every running route is invalid and its renew refused.
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0,
                      calls=99)
        renewed = []
        for _ in range(7):
            self.wait(5_000)
            try:
                renewed.append(self.q.act(c, "renew"))
            except Exception as e:
                renewed.append(type(e).__name__)
        self.q.recover()
        row = self.q.db.execute("SELECT blame FROM unit_outcomes WHERE job=?", (j,)).fetchone()
        self.assertNotEqual(row and row[0], "UNIT", renewed)

if __name__ == "__main__":
    unittest.main()
