"""운영 접착 코드 G1~G8 합성 시험 준비 (슬롯 4, 2026-12-10). 기대 동작은 docs/OPS_GLUE_DESIGN.md 2-1·2-2·4-1.

전부 합성이다: 실제 모델·서버·Actions·운영 기록판을 쓰지 않는다. PASS 는 운영 PASS 가 아니다.
운영에는 이 접착 코드가 아직 없다. `GlueFlow` 는 e2e 시험의 `Flow` 를 이어받은 시험 안 접착 코드로,
'운영에 옮긴다면 이 규칙이어야 한다'를 고정한다 (G6 실행 직전 재검증 · G7 불명이면 재실행 금지 · G8 단일 실행기·경계 강제 ·
전체 지문 검증 · Hub 응답 3종 구분). e2e 시험이 이미 보는 것(만료·중지·동결·예산 개별 동작)은 복제하지 않고,
'원장 claim 과 Hub 가 집는 사이'에 조건이 바뀌는 틈과 실패 응답의 구분만 본다. hq_core·ledger 는 고치지 않는다.
"""
import sys
import unittest
from unittest import mock

import test_hq_e2e as e2e  # 모듈째 불러와 e2e 시험이 이 파일에서 다시 발견·실행되지 않게 한다
from test_hq_e2e import Flow, SyntheticModel, MSG_A, MSG_B, MSG_C, CENT, PERIOD, AI, OWNER, ledger


class GlueFlow(Flow):
    """G1~G8 을 지키는 접착 코드(시험 안). execute 는 Hub 응답을 세 가지로 가른다."""

    def __init__(self, t):
        super().__init__(t)
        self.runners = RunnerRegistry()

    def full_digest(self, run):
        return self.t.q.db.execute("SELECT digest FROM authorizations WHERE job=?", (run.job,)).fetchone()[0]

    def bind(self, run):
        super().bind(run)
        run.fingerprint = self.full_digest(run)  # 전체 지문 (원장 SHA 는 그 앞 40자 기록용 키일 뿐, Git 커밋 SHA 와 별개)

    def full_digest_ok(self, run):
        return self.full_digest(run) == run.fingerprint

    def boundary_ok(self, run, runner="runner-a", kind="publish"):
        """G8: 실행 경계. 등록된 단일 실행기이고 원장에 이 업무의 열린 시도(RUNNING)가 있어야 집을 수 있다."""
        if not self.runners.allowed(kind, runner):
            return False, "등록되지 않은 실행기"
        open_ = [r for r in self.t.rows("실행") if r["task"] == run.task and r["attempt"] == run.attempt]
        if not open_ or open_[-1]["state"] != "RUNNING":
            return False, "원장에 열린 시도 없음"
        return True, ""

    def execute_g(self, run, model=None, between=None, runner="runner-a", kind="publish"):
        t = self.t
        model = model or SyntheticModel()
        if not self.full_digest_ok(run):  # 전체 지문 비교 — 앞 40자만 맞는 것으로는 통과 못 함
            run.status, run.why = "REFUSED", "전체 지문 불일치"
            return run
        used = {r["attempt"] for r in t.rows("실행") if r["task"] == run.task}
        run.attempts = len(used) + 1
        run.attempt = "%s-a%d" % (run.task, run.attempts)
        ok, why = ledger.claim_at(run.task, run.target, run.sha, run.attempt, self.estimate(run) / CENT, self.now(), path=t.path)
        if not ok:
            run.status, run.why = "REFUSED", why
            return run
        if between:
            between()  # 원장 claim 과 Hub 가 집는 사이에 조건이 바뀌는 틈
        ok, why = self.boundary_ok(run, runner, kind)
        if not ok:  # 경계에서 막힘: 열린 시도를 미시작으로 닫는다
            self.close_attempt(run, "FAILED", "경계 거부(미시작)")
            run.status, run.why = "BOUNDARY_REFUSED", why
            return run
        try:
            c = t.q.claim(t.w)
        except (TimeoutError, OSError) as e:  # G7: 응답을 못 받음 = 실행 여부 불명. 닫지 않는다
            run.status, run.why = "UNKNOWN_OUTCOME", type(e).__name__
            return run
        if c is None or c[0] != run.job:  # 명확한 미실행 거부(예산·중지·동결·만료·권한 철회)
            if c is not None:
                t.q.act(c, "block")
            self.close_attempt(run, "FAILED", "Hub 미실행 거부")
            run.status, run.why = "NOT_STARTED", "Hub 가 작업을 집지 않음"
            return run
        run.claim = c
        t.q.act(c, "complete", model.run(run.value), cost=model.cost, calls=model.calls)
        run.out, run.status = model.run(run.value), "EXECUTED"
        return run


class RunnerRegistry:
    """G8: 작업 종류 하나에 실행기 하나. 옮기려면 먼저 해제."""

    def __init__(self):
        self.by_kind = {}

    def register(self, kind, runner):
        cur = self.by_kind.get(kind)
        if cur not in (None, runner):
            raise PermissionError("종류 %s 은 이미 %s 가 맡음" % (kind, cur))
        self.by_kind[kind] = runner

    def retire(self, kind, runner):
        if self.by_kind.get(kind) == runner:
            del self.by_kind[kind]

    def allowed(self, kind, runner):
        return self.by_kind.get(kind) == runner


class Glue(e2e.E2E):
    """E2E 의 준비 도우미(setUp·rows 등)만 이어받고, 기존 시험은 따로 돈다(아래에서 제거)."""

    def setUp(self):
        super().setUp()
        self.flow = GlueFlow(self)
        self.flow.runners.register("publish", "runner-a")

    def run_g(self, msg=MSG_A, **kw):
        f = self.flow
        run = f.receive(msg)
        self.assertEqual(f.assign(run), "pending")
        f.decide(run)
        return run

    # ---- G6: 원장 claim 뒤·Hub 가 집기 전에 조건이 바뀜 → 실행 0, 시도는 미시작으로 닫힘 ----
    def assertNotStarted(self, run, why_part=None):
        self.assertEqual(run.status, "NOT_STARTED")
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "FAILED"])  # 열린 채로 두지 않음
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM results WHERE job=?", (run.job,)).fetchone()[0], 0)
        self.assertEqual(self.q.budget("securities", PERIOD)["spent"], 0)
        self.assertEqual(self.reserved(), 0)
        self.assertEqual(self.fin.live(), [])

    def test_g6a_approval_expires_between_ledger_claim_and_hub_claim(self):
        f = self.flow
        run = f.receive(MSG_A)
        f.assign(run)
        f.decide(run, ttl_ms=10 * 60_000)
        f.execute_g(run, between=lambda: self.wait(11 * 60_000))
        self.assertNotStarted(run)
        self.assertEqual(self.hub_state(run), "blocked")  # 만료 → 새 승인 필요
        self.assertEqual(self.q.reports("securities"), [])

    def test_g6b_stop_or_freeze_or_budget_change_between_claim_and_run(self):
        f = self.flow
        cases = [
            ("긴급 중지", lambda: self.q.kill(AI, "g6b-stop")),
            ("예산 동결", lambda: self.q.db.execute("UPDATE unit_budgets SET frozen='g6b' WHERE unit='securities'")),
            ("예산 상한 하향", lambda: self.admin("budget", unit="securities", period=PERIOD, cap=1)),
        ]
        for i, (name, change) in enumerate(cases):
            with self.subTest(name):
                msg = "cmsg_G6BTEST%020d" % i
                run = self.run_g(msg)
                f.execute_g(run, between=change)
                self.assertEqual(run.status, "NOT_STARTED", name)
                states = [r["state"] for r in self.rows("실행") if r["task"] == run.task]
                self.assertEqual(states, ["RUNNING", "FAILED"], name)
                self.assertEqual(self.q.db.execute("SELECT count(*) FROM results WHERE job=?", (run.job,)).fetchone()[0], 0)
                # 다음 사례를 위해 원상 복구
                self.q.db.execute("UPDATE unit_budgets SET frozen=NULL WHERE unit='securities'")
                self.admin("budget", unit="securities", period=PERIOD, cap=10_000)
                if name == "긴급 중지":
                    self.admin("release_kill", signer=OWNER)

    def test_g6c_runner_grant_withdrawn_between_claim_and_run(self):
        f = self.flow
        run = self.run_g()
        f.execute_g(run, between=lambda: self.admin("grant", principal=AI, unit="securities", action="publish", max_cost=0))
        self.assertNotStarted(run)
        self.assertEqual(self.hub_state(run), "blocked")  # 권한 철회 → 새 승인 필요

    # ---- G7: 결과 불명이면 재실행 금지, 확인·정산이 먼저 ----
    def test_g7a_unknown_outcome_blocks_rerun_until_human_settles(self):
        f = self.flow
        run = self.run_g()
        with mock.patch.object(self.q, "claim", side_effect=TimeoutError("응답 없음")):
            f.execute_g(run)
        self.assertEqual(run.status, "UNKNOWN_OUTCOME")
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING"])  # 닫지 않음
        again = f.execute_g(run)  # 같은 승인으로 다시 돌리려 함
        self.assertEqual(again.status, "REFUSED")
        self.assertIn("실행 중", again.why)
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM results WHERE job=?", (run.job,)).fetchone()[0], 0)
        late = ledger.orphans(self.path, now=f.now().replace(year=2027))
        self.assertEqual([o["attempt"] for o in late], [run.task + "-a1"])  # 기존 고아 탐지에 보임
        # 사람이 결과를 확인해 닫은 뒤에만 새 시도 (기존 수동 절차 재사용)
        run.attempt = run.task + "-a1"
        f.close_attempt(run, "FAILED", "확인: 미실행")  # Hub 는 이 작업을 집은 적이 없음을 확인함
        f.execute_g(run)
        self.assertEqual(run.status, "EXECUTED")
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "FAILED", "RUNNING"])

    def test_g7b_reapproval_before_settlement_is_refused_by_freeze(self):
        f = self.flow
        run = self.run_g()
        run.attempt = run.task + "-a1"
        ok, _ = ledger.claim_at(run.task, run.target, run.sha, run.attempt, 0.4, f.now(), self.path)
        self.assertTrue(ok)
        c = self.q.claim(self.w)
        self.assertEqual(c[0], run.job)
        self.c.tick(31_000)  # 일꾼이 죽음 → 결과·비용 불명
        self.assertEqual(self.q.recover(), 1)
        self.w = self.worker(label="w2")
        self.assertEqual(self.q.budget("securities", PERIOD)["frozen"], "unknown cost")
        f.close_attempt(run, "FAILED", "사람이 닫음(비용은 아직 미정산)")  # 원장만 닫고 Hub 정산은 아직
        f.decide(run, msg=MSG_C)  # 재승인
        f.execute_g(run)
        self.assertEqual(run.status, "NOT_STARTED")  # 정산 전에는 Hub 가 동결로 거부
        self.assertEqual(self.q.budget("securities", PERIOD)["frozen"], "unknown cost")
        self.assertEqual(f.settlement(run)["state"], "unknown")  # 쓴 돈을 모름 = 0 으로 보지 않음
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "FAILED", "RUNNING", "FAILED"])
        self.admin("reconcile", job=run.job, generation=1, actual=0)  # 확인된 비용으로 정산
        self.assertIsNone(self.q.budget("securities", PERIOD)["frozen"])
        f.execute_g(run)  # 승인은 그대로 유효(Hub 는 동결 때문에만 거부했음)
        self.assertEqual(run.status, "EXECUTED")
        self.assertEqual(self.q.budget("securities", PERIOD)["spent"], 40)  # 비용은 한 번만

    # ---- G8: 단일 실행기, 실행 경계 강제 ----
    def test_g8a_runner_that_skips_glue_is_blocked_at_boundary(self):
        f = self.flow
        run = self.run_g()
        run.attempt = run.task + "-a1"  # 원장 claim 을 안 한 실행기
        ok, why = f.boundary_ok(run)
        self.assertFalse(ok)
        self.assertIn("열린 시도", why)
        stranger = f.boundary_ok(run, runner="runner-old")  # 등록 안 된 구형 실행기
        self.assertFalse(stranger[0])
        self.assertIn("등록", stranger[1])
        # 현재 Hub 는 원장을 모른다: 경계 점검 없이 Hub 에 바로 물으면 집힌다 = 알려진 갭(경계 구현 전까지 접착 함수가 유일한 방어)
        c = self.q.claim(self.w)
        self.assertIsNotNone(c)  # 이 줄은 '지금 사실'을 고정. 경계가 Hub 쪽으로 옮겨지면 이 시험이 바뀌어야 한다
        self.assertEqual(self.rows("실행"), [])  # 그런데도 원장에는 아무 기록이 없다 → 우회 실행이 탐지 대상이 됨(기록 없는 실행)

    def test_g8b_one_runner_per_kind(self):
        reg = self.flow.runners
        with self.assertRaises(PermissionError):
            reg.register("publish", "runner-old")  # 구형이 같은 종류를 또 맡으려 함
        self.assertTrue(reg.allowed("publish", "runner-a"))
        self.assertFalse(reg.allowed("publish", "runner-old"))
        reg.retire("publish", "runner-a")  # 이전은 정지 → 해제 → 새 등록 순서만
        reg.register("publish", "runner-old")
        self.assertFalse(reg.allowed("publish", "runner-a"))
        run = self.run_g()
        self.flow.execute_g(run, runner="runner-a")  # 옛 실행기는 경계에서 거부
        self.assertEqual(run.status, "BOUNDARY_REFUSED")
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "FAILED"])
        self.assertEqual(self.hub_state(run), "queued")  # Hub 는 집지 않음

    # ---- 전체 지문 ----
    def test_fingerprint_full_digest_not_prefix(self):
        f = self.flow
        run = self.run_g()
        full = f.full_digest(run)
        self.assertGreater(len(full), 40)
        self.assertEqual(run.sha, full[:40])  # 원장 SHA = 지문 앞 40자 (기록용 키)
        self.q.db.execute("UPDATE authorizations SET digest=? WHERE job=?", (full[:40] + ("0" if full[-1] != "0" else "1") * (len(full) - 40), run.job))
        ok, _ = ledger.check_at(run.task, run.target, run.sha, f.now(), self.path, cost=0.4)
        self.assertTrue(ok)  # 앞 40자만 보는 원장 점검은 통과한다 → 이것만으로는 부족
        f.execute_g(run)
        self.assertEqual(run.status, "REFUSED")
        self.assertIn("지문", run.why)
        self.assertEqual(self.rows("실행"), [])  # 시도조차 열지 않음
        self.assertEqual(self.hub_state(run), "queued")

    # ---- Hub 응답 3종은 서로 다른 상태로 남는다 ----
    def test_hub_three_outcomes_stay_distinct(self):
        f = self.flow
        # ① 명확한 미실행 거부 (예산 상한)
        self.admin("budget", unit="securities", period=PERIOD, cap=1)
        a = self.run_g(MSG_A)
        f.execute_g(a)
        self.admin("budget", unit="securities", period=PERIOD, cap=10_000)
        self.admin("revoke", job=a.job)  # 집지 않은 작업이 뒤 시험의 claim 순서를 가로채지 않게 Hub 쪽만 취소 (원장 기록은 그대로)
        # ② 실행 여부 불명 (응답 없음)
        b = self.run_g(MSG_B)
        with mock.patch.object(self.q, "claim", side_effect=TimeoutError("응답 없음")):
            f.execute_g(b)
        self.admin("revoke", job=b.job)  # 위와 같은 이유(시험 순서 정리). 원장의 열린 시도는 그대로 둔다
        # ③ 실행 후 기록 실패 (끝 기록 저장 실패)
        c = self.run_g(MSG_C)
        f.execute_g(c)
        with mock.patch.object(ledger.os, "replace", side_effect=OSError("disk full")):
            f.complete(c)
        self.assertEqual((a.status, b.status, c.status), ("NOT_STARTED", "UNKNOWN_OUTCOME", "UNVERIFIED"))
        end = lambda r: [x["state"] for x in self.rows("실행") if x["task"] == r.task][-1]
        self.assertEqual((end(a), end(b), end(c)), ("FAILED", "RUNNING", "RUNNING"))  # ①만 닫힘, ②③은 사람이 확인할 때까지 열림
        self.assertIsNone(c.report)
        self.assertEqual(self.q.reports("securities"), [])  # 어느 쪽도 성공 보고 없음
        self.assertEqual({o["attempt"] for o in ledger.orphans(self.path, now=f.now().replace(year=2027))},
                         {b.task + "-a1", c.task + "-a1"})  # 열린 둘만 고아로 보임


for _name in [n for n in dir(e2e.E2E) if n.startswith("test_")]:
    setattr(Glue, _name, None)  # 이어받은 e2e 시험은 여기서 다시 돌지 않는다 (test_hq_e2e 가 따로 돌림)


class DefectInjection(unittest.TestCase):
    """시험이 진짜 잡는지: 접착 규칙 한 곳을 일부러 끈 상태에서 해당 시험이 '실패'해야 한다."""

    def run_case(self, name):
        suite = unittest.TestLoader().loadTestsFromName("Glue." + name, sys.modules[__name__])
        result = unittest.TestResult()
        suite.run(result)
        return result

    def assertCaught(self, test_name, patcher):
        clean = self.run_case(test_name)
        self.assertTrue(clean.wasSuccessful(), "고장 내기 전에 통과해야 함: %s %s" % (test_name, clean.failures + clean.errors))
        with patcher:
            broken = self.run_case(test_name)
        self.assertFalse(broken.wasSuccessful(), "고장을 못 잡음: " + test_name)

    def test_boundary_off_is_caught(self):
        self.assertCaught("test_g8b_one_runner_per_kind", mock.patch.object(GlueFlow, "boundary_ok", lambda *a, **k: (True, "")))

    def test_unknown_outcome_closed_as_failed_is_caught(self):
        real = GlueFlow.execute_g

        def closes(self, run, *a, **k):  # 불명 응답을 '실패'로 닫는 고장 (이중 실행 위험)
            out = real(self, run, *a, **k)
            if out.status == "UNKNOWN_OUTCOME":
                self.close_attempt(out, "FAILED", "불명을 실패로 닫음")
            return out
        self.assertCaught("test_g7a_unknown_outcome_blocks_rerun_until_human_settles", mock.patch.object(GlueFlow, "execute_g", closes))

    def test_prefix_only_fingerprint_is_caught(self):
        self.assertCaught("test_fingerprint_full_digest_not_prefix", mock.patch.object(GlueFlow, "full_digest_ok", lambda *a, **k: True))


if __name__ == "__main__":
    unittest.main()
