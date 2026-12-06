"""G-P5-BLAME 독립 검증 1차 (12-07) 재현 시험 — 결함 3개(회로 시험 독점·스스로 만든 QUOTA·실행기 귀책 오용) 회귀.
Adversarial verification of G-P5-BLAME (independent verifier). Each test FAILS while the bug exists."""
import unittest

from hq_core.connect import FAULT_LIMIT
from hq_core.router import COOLDOWN_MS, Router
from hq_core.policy import sign

from test_hq_connect import HubBase, MEDIA
from test_hq_router import AI, EXEC, task


class VerifyBlame(HubBase):
    def faults(self, unit):
        row = self.q.db.execute("SELECT consecutive FROM unit_faults WHERE unit=?", (unit,)).fetchone()
        return row[0] if row else 0

    def blames(self, unit):
        return [r[0] for r in self.q.db.execute("SELECT blame FROM unit_outcomes WHERE unit=? AND ok=0 ORDER BY id",
                                                (unit,))]

    def req_big(self, unit, key, who, difficulty):
        n = self.nonce()
        t = task(difficulty=difficulty)
        args = Router.route_args(key, {"value": 1}, unit, "research", t, 1_000, True)
        return self.q.request_model(key, {"value": 1}, requester=who, unit=unit, action="research", task=t,
                                    max_cost=1_000, nonce=n, signature=sign(self.keys[who], "route", args, n,
                                                                            self.q.instance), allow_paid=True)

    def test_unit_self_fills_window_to_get_quota_and_evade_quarantine(self):
        """A unit's own reservations fill the window, so every one of its failures becomes QUOTA."""
        self.prove_healthy()                                  # resource and executor proven healthy
        w2 = self.worker(label="w2")
        claims = []
        for i in range(9):                                    # 2 (proof) + 9 x 10 + 8 = the whole window (100)
            self.req_big("media", f"q{i}", MEDIA, 5)
        self.req_big("media", "q9", MEDIA, 4)
        for w in (self.w, w2):
            while True:
                c = self.q.claim(w)
                if c is None:
                    break
                claims.append(c)
        for c in claims:
            self.q.act(c, "fail", cost=0)
        self.assertGreaterEqual(len(claims), FAULT_LIMIT)
        # Expected: resource proven healthy -> the unit's failures count -> quarantined.
        self.assertEqual(self.state("media"), "quarantined", self.blames("media"))

    def test_unit_captures_half_open_probe_and_holds_shared_circuit_open(self):
        """Idle resource: 3 UNKNOWN failures open the shared circuit; the unit then wins every probe (failure is
        always RESOURCE) and keeps everyone else off the resource without ever being blamed."""
        self.q._fair_order = lambda: []   # 시험 차례 규칙만 따로 본다 (Phase 8 공평 분배는 끔: 그것만으로도 막힘)
        for i in range(12):
            self.req_unit("media", f"m{i}", MEDIA)            # backlog queued first
        victim, _ = self.req_unit("securities", "victim", AI)
        for _ in range(FAULT_LIMIT):
            self.q.act(self.q.claim(self.w), "fail", cost=0)  # UNKNOWN x3 -> circuit open
        self.wait(COOLDOWN_MS + 1_000)
        c = self.q.claim(self.w)
        self.assertEqual(c[0], victim)                        # 회로를 연 부서가 아니라 다른 부서가 시험 차례
        self.q.act(c, "complete", 1, cost=0, calls=2)         # 시험 성공 → 회로 닫힘, 자원 정상 증거
        self.wait(6_000)                                      # 차례를 넘긴 작업이 다시 대상이 됨
        for _ in range(FAULT_LIMIT):
            self.q.act(self.q.claim(self.w), "fail", cost=0)  # 이제 증거가 있어 부서 귀책
        self.assertEqual(self.state("media"), "quarantined", (self.faults("media"), self.blames("media")))
        self.assertEqual(self.state("securities"), "connected")

    def test_executor_blamed_failure_is_used_as_resource_evidence(self):
        """A lease loss (blamed EXECUTOR) of another unit turns a proven-healthy resource into 'RESOURCE' for
        all later failures: the unit's failures open the shared circuit instead of counting against it."""
        w2 = self.worker(label="w2")
        self.req_unit("securities", "healthy", AI)
        self.q.act(self.q.claim(w2), "complete", 1, cost=0, calls=2)   # resource + executor w2 proven healthy
        self.req_unit("securities", "lost", AI)
        self.assertIsNotNone(self.q.claim(self.w))
        for _ in range(7):                                    # w goes silent, w2 stays alive
            self.c.tick(5_000)
            self.q.heartbeat(w2)
        self.q.recover()                                      # securities job on w -> EXECUTOR
        for i in range(FAULT_LIMIT):
            self.req_unit("media", f"m{i}", MEDIA)
            c = self.q.claim(w2)
            self.assertIsNotNone(c)
            self.q.act(c, "fail", cost=0)
        self.assertNotIn("RESOURCE", self.blames("media"))


if __name__ == "__main__":
    unittest.main()
