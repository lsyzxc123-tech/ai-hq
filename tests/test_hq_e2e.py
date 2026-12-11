"""본사 종단 간 합성 시험 (PAR-E2E, 2026-12-10): 지시 → 기록 → 배정·모델 선택 → 승인 → 실행 → 검증 → 비용 기록 → 보고.

전부 합성이다: 실제 모델·유료 API·실서버·운영 저장소를 쓰지 않는다. PASS 는 운영 PASS 가 아니다.
기대 동작은 시험 전에 docs/E2E_SYNTHETIC_EXPECTATIONS.md 에 고정했다. 구성 요소별 시험(phase8·router·connect·finance·ledger_chat)은
복제하지 않고, 단계를 이을 때 생기는 위험(단계 사이 값 불일치·실패 전파·기록 간 불일치)만 본다.
`Flow` 는 시험 안의 접착 코드다 (운영에 없음) — '이어 붙인다면 이 규칙이어야 한다'를 고정한다.
"""
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from hq_core import finance
from hq_core.connect import FAULT_LIMIT
from hq_core.router import COOLDOWN_MS

from test_hq_connect import HubBase, LEAD, MEDIA
from test_hq_router import AI, OWNER, PERIOD, task

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
import ledger  # noqa: E402

HQ_VIEWER = {"id": OWNER, "kind": "human", "unit": "hq"}
CENT = 100  # 합성 환산: Hub 비용 단위 100 = 1.00 달러
HOUR = 3_600_000
MSG_A = "cmsg_E2ETEST000000000000A001"
MSG_B = "cmsg_E2ETEST000000000000B002"
MSG_C = "cmsg_E2ETEST000000000000C003"


class SyntheticModelError(Exception):
    """합성 모델의 응답 실패. 실제 모델·네트워크 호출은 어디에도 없다."""


class SyntheticModel:
    def __init__(self, cost=40, calls=2, fail=False):
        self.cost, self.calls, self.fail = cost, calls, fail

    def run(self, value):
        if self.fail:
            raise SyntheticModelError("합성 모델 응답 실패")
        return value * 2


class Run:
    def __init__(self, msg, task_id, unit, requester):
        self.msg, self.task, self.unit, self.requester = msg, task_id, unit, requester
        self.job = self.target = self.sha = None
        self.attempts = 0
        self.attempt = None
        self.status = "RECEIVED"
        self.why = ""
        self.report = None


class Flow:
    """한 흐름을 단계별로 이어 주는 접착 코드. 규칙: 기록 먼저(실패하면 다음 단계 없음) · 원장 claim 통과 뒤에만 Hub 가 집음 ·
    검증(감사·원장 사슬·비용 대조) 뒤에만 완료 기록과 성공 보고."""

    def __init__(self, t):
        self.t = t
        self.n = 0

    # 시각: Hub 시험 시계 하나를 원장에도 쓴다 (둘이 어긋나는 위험을 시험에서 없앰)
    def now(self):
        return datetime.fromtimestamp(self.t.c.wall / 1000, tz=timezone.utc)

    def iso(self, plus_ms=0):
        return datetime.fromtimestamp((self.t.c.wall + plus_ms) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def receive(self, msg, unit="securities", requester=AI):
        n, skipped = ledger.intake([{"id": msg, "author": "user", "at": self.iso()}], self.t.path)  # 기록 실패 → 예외 → 중단
        if skipped:
            raise ledger.LedgerError(skipped[0][1])
        run = Run(msg, "msg-" + msg[-16:], unit, requester)
        run.new = n == 1
        return run

    def assign(self, run, action="publish", quality=5, value=1, max_cost=1_000):
        """배정·모델 선택. 업무 id 가 곧 Hub 작업 key. 거부되면 PermissionError (작업 0)."""
        t = self.t
        n = t.nonce()
        from hq_core.policy import sign
        from hq_core.router import Router
        tk = task(quality=quality)
        args = Router.route_args(run.task, {"value": value}, run.unit, action, tk, max_cost, True)
        run.job, state = t.q.request_model(run.task, {"value": value}, requester=run.requester, unit=run.unit,
                                           action=action, task=tk, max_cost=max_cost, nonce=n,
                                           signature=sign(t.keys[run.requester], "route", args, n, t.q.instance),
                                           allow_paid=True)
        run.value = value
        run.status = "AWAITING_APPROVAL" if state == "pending" else "QUEUED"
        self.bind(run)
        return state

    def bind(self, run):
        """승인 대상 = 작업 지문. 원장 target·SHA 는 Hub 승인 지문에서 나온다 (단계 사이 값이 하나로 묶임)."""
        digest = self.t.q.db.execute("SELECT digest FROM authorizations WHERE job=?", (run.job,)).fetchone()[0]
        run.target, run.sha = "synthetic#%d" % run.job, digest[:40]

    def estimate(self, run):
        return self.t.q.explain(run.job)["estimate"]

    def decide(self, run, decision="승인", ttl_ms=2 * HOUR, msg=None, scope_cost=None, hub=True):
        """사람 결정: 원장 줄 먼저, 그 뒤 Hub 서명 승인/취소."""
        t = self.t
        self.n += 1
        msg = msg or "cmsg_E2EAPPR%016d" % self.n
        # 승인 금액 = 그 승인으로 나갈 수 있는 최대 금액(시도 누적). 기본은 예상 × 승인당 시도 수 → 재시도까지 한 승인으로 덮음
        cost = (self.estimate(run) * ledger.MAX_TRIES / CENT) if scope_cost is None else scope_cost
        ledger.record(ledger.approval_entry(run.task, msg, "req-%d" % self.n, decision, "user", run.target, run.sha,
                                            "합성 시험 범위", cost, self.iso(ttl_ms), at=self.iso()), t.path)
        if not hub:
            return
        if decision == "승인":
            t_approve(t, run.job, ttl_ms)
        elif decision == "거절":
            t.admin("revoke", job=run.job)

    def execute(self, run, model=None, now=None):
        """실행 직전 원장 claim → Hub 가 집음 → 합성 모델 → Hub 결과·비용. 한 번의 시도."""
        t, model = self.t, model or SyntheticModel()
        used = {r["attempt"] for r in self.t.rows("실행") if r["task"] == run.task}
        run.attempts = len(used) + 1  # 시도 번호는 기록판에서 센다 (같은 지시를 다시 받은 객체도 같은 번호 체계)
        attempt = "%s-a%d" % (run.task, run.attempts)
        run.attempt = attempt
        est = self.estimate(run)
        ok, why = ledger.claim_at(run.task, run.target, run.sha, attempt, est / CENT, now or self.now(), path=t.path)
        if not ok:
            run.status, run.why = "REFUSED", why
            return run
        self.mark_running(run)
        c = t.q.claim(t.w)
        if c is None or c[0] != run.job:
            if c is not None:  # 다른 작업을 집었으면 되돌려 둔다 (이 시험에서는 일어나지 않아야 함)
                t.q.act(c, "block")
            self.close_attempt(run, "FAILED", "Hub 가 집지 않음(미시작)")
            run.status, run.why = "NOT_STARTED", "Hub 가 작업을 집지 않음"
            return run
        run.claim = c
        try:
            out = model.run(run.value)
        except SyntheticModelError as e:
            t.q.act(c, "fail", cost=0, calls=model.calls) if self.give_up else t.q.act(c, "retry", cost=0, calls=model.calls)
            run.status, run.why = "MODEL_FAILED", str(e)
            return self.finish_failed(run)
        t.q.act(c, "complete", out, cost=model.cost, calls=model.calls)
        run.out, run.status = out, "EXECUTED"
        return run

    give_up = True

    def mark_running(self, run):
        run.status = "RUNNING"

    def close_attempt(self, run, state, result):
        try:
            ledger.finish(run.task, run.attempt, state, run.target, run.sha, result, path=self.t.path, at=self.iso())
            return True
        except (ledger.LedgerError, OSError):
            return False

    def finish_failed(self, run):
        closed = self.close_attempt(run, "FAILED", run.why[:60])
        run.status = "FAILED" if closed else "FAILED_UNRECORDED"
        return run

    def settlement(self, run):
        r = self.t.q.db.execute("SELECT * FROM reservations WHERE job=? ORDER BY generation DESC LIMIT 1", (run.job,)).fetchone()
        return dict(r)

    def book(self, run, amount=...):
        """비용 기록: 이 작업의 Hub 정산 전부(재시도·중단 시도 포함) → 장부 한 줄씩. amount 를 주면 마지막 시도만 일부러 다르게 적는다."""
        rows = self.t.q.db.execute("SELECT * FROM reservations WHERE job=? AND state IN ('settled','unknown') ORDER BY generation",
                                   (run.job,)).fetchall()
        for i, s in enumerate(rows):
            actual = s["actual"] if (amount is ... or i < len(rows) - 1) else amount
            e = {"contract": finance.CONTRACT, "entry_id": "fin-%d-%d" % (run.job, s["generation"]), "unit": run.unit,
                 "at": self.t.c.wall, "category": "model_api", "amount": actual, "source": "hub_settlement",
                 "ref": "job:%d:%d" % (run.job, s["generation"]), "corrects": None, "approved_by": None, "note": "합성"}
            self.t.fin.add(e)

    def verify(self, run):
        """검증: 감사 사슬·원장 사슬·Hub 정산·장부 대조·결과값. 하나라도 틀리면 (False, 이유 목록)."""
        t, bad = self.t, []
        if not t.q.verify_audit():
            bad.append("감사 사슬")
        if not ledger.verify(t.path)[0]:
            bad.append("원장 사슬")
        row = t.q.db.execute("SELECT state FROM jobs WHERE id=?", (run.job,)).fetchone()
        if row[0] != "succeeded":
            bad.append("작업 상태 " + row[0])
        s = self.settlement(run)
        if s["state"] != "settled":
            bad.append("정산 " + s["state"])
        res = t.q.db.execute("SELECT value FROM results WHERE job=?", (run.job,)).fetchone()
        if res is None or res[0] != run.value * 2:
            bad.append("결과값")
        rec = [r for r in finance.reconcile(t.fin, finance.hub_settlements(t.q, PERIOD), PERIOD, HQ_VIEWER)
               if str(r.get("ref", "")).startswith("job:%d:" % run.job) or r.get("kind") == "duplicate_line"]
        # 청구서 대조(missing_invoice 등)는 월 1회 별도 점검 — 이 흐름의 한 건 검증 대상이 아님 (NOT_RUN)
        if rec:
            bad.append("비용 대조 " + ",".join(sorted({r["kind"] for r in rec})))
        return not bad, bad

    def complete(self, run, amount=...):
        """실행이 끝난 시도를 마무리: 비용 기록 → 검증 → 완료 기록 → 성공 보고. 어느 단계든 실패하면 거기서 멈춘다."""
        t = self.t
        self.book(run, amount)
        ok, bad = self.verify(run)
        if not ok:
            run.status, run.why = "UNVERIFIED", ";".join(bad)  # 원장은 RUNNING 으로 둔다: 사람이 확인하기 전 재실행 막음
            return run
        try:
            ledger.finish(run.task, run.attempt, "COMPLETED", run.target, run.sha, "합성 완료", path=t.path, at=self.iso())
        except (ledger.LedgerError, OSError) as e:
            run.status, run.why = "UNVERIFIED", "완료 기록 실패: %s" % type(e).__name__
            return run
        run.status = "COMPLETED"
        return self.report(run)

    def report(self, run):
        t = self.t
        s = self.settlement(run)
        body = {"contract": "hq.report.v1", "unit": run.unit, "run_id": run.task, "at": t.c.wall, "state": "정상",
                "done": "합성 작업 완료", "todo": "없음", "blocked": "없음", "cost_usd": s["actual"] / CENT,
                "evidence": ["synthetic#%d" % run.job]}
        run.report = t.send(body, signer=run.requester)
        run.status = "REPORTED"
        return run


def t_approve(t, job, ttl_ms):
    """Hub 서명 승인 (HubBase.approve 는 만료가 60초로 고정이라 길이를 받는 판)."""
    from hq_core.policy import sign
    a = t.q.db.execute("SELECT digest FROM authorizations WHERE job=?", (job,)).fetchone()
    version = t.q.db.execute("SELECT policy_version FROM control_state").fetchone()[0]
    expires = t.c.wall + ttl_ms
    args = {"job": job, "digest": a[0], "policy_version": version, "expires": expires}
    n = t.nonce()
    return t.q.approve(OWNER, job, expires, n, sign(t.keys[OWNER], "approve", args, n, t.q.instance))


class E2E(HubBase):
    def setUp(self):
        super().setUp()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "ledger.jsonl"
        self.fin = finance.Ledger(approvers=[OWNER])
        self.admin("policy", approval_actions=["publish"], auto_limit=100)
        for who, unit in ((AI, "securities"), (MEDIA, "media")):
            self.admin("grant", principal=who, unit=unit, action="publish", max_cost=10_000)
        self.admin("data_floor", unit="securities", action="publish", sensitivity=0, risk=1)
        self.admin("data_floor", unit="media", action="publish", sensitivity=0, risk=1)
        self.flow = Flow(self)

    # ---- 읽기 도우미 ----
    def rows(self, kind=None):
        r = [x for x in ledger.read(self.path) if "_bad" not in x]
        return [x for x in r if kind is None or x["kind"] == kind]

    def hub_state(self, run):
        return self.job_state(run.job)

    def reserved(self, unit="securities"):
        return self.q.budget(unit, PERIOD)["reserved"]

    def approved_run(self, msg=MSG_A, unit="securities", requester=AI, **kw):
        f = self.flow
        run = f.receive(msg, unit, requester)
        self.assertEqual(f.assign(run, **kw), "pending")
        f.decide(run)
        return run

    # ---- 정상 1 ----
    def test_00_normal_flow_end_to_end(self):
        f = self.flow
        run = f.receive(MSG_A)
        self.assertEqual([r["state"] for r in self.rows("지시")], ["RECEIVED"])
        self.assertEqual(f.assign(run), "pending")  # 승인이 필요한 행동 → 승인 대기
        route = self.q.explain(run.job)
        self.assertEqual(route["resource"], "api")  # 품질 5 → 라우터가 유료 모델을 고르고 이유(후보 전체)를 남김
        self.assertTrue(route["reasons"]["candidates"])
        self.assertIsNone(self.q.claim(self.w))  # 승인 전에는 아무도 집지 못함
        self.assertEqual(self.q.db.execute("SELECT cost FROM authorizations WHERE job=?", (run.job,)).fetchone()[0], 40)
        f.decide(run)
        f.execute(run)
        self.assertEqual(run.status, "EXECUTED")
        f.complete(run)
        self.assertEqual(run.status, "REPORTED")
        self.assertEqual(run.report, "stored")
        # 같은 업무가 모든 기록에서 하나의 값으로 이어진다
        self.assertEqual({r["task"] for r in self.rows() if "task" in r}, {run.task})
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "COMPLETED"])
        self.assertEqual(self.hub_state(run), "succeeded")
        s = f.settlement(run)
        self.assertEqual((s["state"], s["actual"]), ("settled", 40))
        self.assertEqual(self.q.budget("securities", PERIOD)["spent"], 40)
        self.assertEqual(self.reserved(), 0)
        rec = finance.reconcile(self.fin, finance.hub_settlements(self.q, PERIOD), PERIOD, HQ_VIEWER)
        self.assertEqual({r["kind"] for r in rec}, {"missing_invoice"})  # 건별 대조는 깨끗, 청구서는 월말 점검(NOT_RUN)
        self.assertEqual(self.q.reports("securities")[-1]["cost_usd"], 0.4)
        self.assertTrue(self.q.verify_audit() and ledger.verify(self.path)[0])
        ok, why = ledger.check_at(run.task, run.target, run.sha, self.flow.now(), self.path, cost=0.4)
        self.assertFalse(ok)  # 끝난 업무는 같은 승인으로 다시 못 돈다
        self.assertIn("이미 완료", why)

    # ---- 1. 승인 거절 · 만료 ----
    def test_01a_rejected_never_runs(self):
        f = self.flow
        run = f.receive(MSG_A)
        f.assign(run)
        f.decide(run, "거절")
        f.execute(run)
        self.assertEqual(run.status, "REFUSED")
        self.assertIn("거절", run.why)
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.hub_state(run), "cancelled")
        self.assertEqual(self.rows("실행"), [])
        self.assertEqual(self.fin.live(), [])
        self.assertEqual(self.q.budget("securities", PERIOD)["spent"], 0)

    def test_01b_expired_approval_stops_both_layers(self):
        f = self.flow
        run = f.receive(MSG_A)
        f.assign(run)
        f.decide(run, ttl_ms=10 * 60_000)
        self.wait(11 * 60_000)  # 만료
        f.execute(run)
        self.assertEqual(run.status, "REFUSED")
        self.assertIn("만료", run.why)
        # 원장을 우회해 Hub 에 바로 물어도 Hub 가 막음 (두 층이 따로 막는다)
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.hub_state(run), "blocked")
        self.assertEqual(self.rows("실행"), [])
        self.assertEqual(self.fin.live(), [])
        # 재승인하면 이어서 끝까지 간다 (새 원문 id)
        f.decide(run, msg=MSG_B)
        f.execute(run)
        f.complete(run)
        self.assertEqual(run.status, "REPORTED")

    # ---- 2. 중복 지시 ----
    def test_02_duplicate_instruction_runs_once(self):
        f = self.flow
        first = f.receive(MSG_A)
        self.assertTrue(first.new)
        second = f.receive(MSG_A)
        self.assertFalse(second.new)  # '이미 있음'으로 구분됨
        self.assertEqual(len(self.rows("지시")), 1)
        f.assign(first)
        again = f.assign(second)  # 같은 작업 key → 같은 작업, 같은 승인 상태
        self.assertEqual(first.job, second.job)
        self.assertEqual(again, "pending")
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM authorizations").fetchone()[0], 1)  # 승인 대상도 한 건
        f.decide(first)
        f.execute(first)
        f.complete(first)
        f.execute(second)  # 두 번째 시도
        self.assertEqual(second.status, "REFUSED")
        self.assertIn("이미 완료", second.why)
        self.assertEqual(self.q.budget("securities", PERIOD)["spent"], 40)
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "COMPLETED"])

    def test_02b_same_key_different_content_is_conflict(self):
        f = self.flow
        run = f.receive(MSG_A)
        f.assign(run, value=1)
        other = f.receive(MSG_A)
        with self.assertRaises(ValueError):  # 같은 지시 id 에 다른 내용 → 조용히 합치지 않음
            f.assign(other, value=2)
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)

    # ---- 3. 잘못된 프로젝트 배정 ----
    def test_03_wrong_project_assignment_refused(self):
        f = self.flow
        run = f.receive(MSG_A, unit="securities", requester=MEDIA)  # media 요청자가 securities 일을 배정
        with self.assertRaises(PermissionError):
            f.assign(run)
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)
        self.assertEqual(self.rows("실행"), [])
        self.assertEqual(self.reserved(), 0)
        denied = self.q.db.execute("SELECT count(*) FROM audit WHERE op='request' AND decision='deny'").fetchone()[0]
        self.assertGreaterEqual(denied, 1)  # 거부가 감사 기록에 남음
        ghost = f.receive(MSG_B, unit="ghost-unit")
        with self.assertRaises((PermissionError, ValueError)):  # 명부에 없는 부서
            f.assign(ghost)
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    # ---- 4. 비용 한도 초과 ----
    def test_04a_claim_above_approved_cost_refused(self):
        f = self.flow
        run = f.receive(MSG_A)
        f.assign(run)
        f.decide(run, scope_cost=0.1)  # 승인 범위 $0.10, 예상 $0.40
        f.execute(run)
        self.assertEqual(run.status, "REFUSED")
        self.assertIn("비용 범위", run.why)
        self.assertIsNone(self.q.db.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone())
        self.assertEqual(self.rows("실행"), [])

    def test_04b_budget_cap_holds_new_work(self):
        self.admin("budget", unit="securities", period=PERIOD, cap=50)  # 한 건(40)만 들어감
        f = self.flow
        a = self.approved_run(MSG_A)
        b = self.approved_run(MSG_B)
        f.execute(a)
        f.complete(a)
        self.assertEqual(a.status, "REPORTED")
        f.execute(b)  # 두 번째는 상한(50) 초과 → Hub 가 보류, 원장 시도는 미시작으로 닫힘
        self.assertEqual(b.status, "NOT_STARTED")
        self.assertEqual(self.hub_state(b), "blocked")
        self.assertEqual(self.q.budget("securities", PERIOD)["spent"], 40)
        self.assertEqual([r["state"] for r in self.rows("실행") if r["task"] == b.task], ["RUNNING", "FAILED"])
        self.assertEqual(len([e for e in self.fin.live()]), 1)  # 안 쓴 돈은 장부에 없음

    def test_04c_actual_over_reserved_freezes_and_books_unknown(self):
        f = self.flow
        run = self.approved_run()
        f.execute(run, SyntheticModel(cost=900))  # 예약 40 인데 실제 900
        self.assertEqual(self.q.budget("securities", PERIOD)["frozen"], "overrun")
        f.complete(run)
        self.assertEqual(run.status, "UNVERIFIED")  # 성공으로 닫지 않음
        self.assertIsNone(run.report)
        self.assertEqual(self.rows("실행")[-1]["state"], "RUNNING")  # 사람이 확인하기 전 재실행 막음
        s = f.settlement(run)
        self.assertEqual(s["state"], "unknown")
        kinds = {r["kind"] for r in finance.reconcile(self.fin, finance.hub_settlements(self.q, PERIOD), PERIOD, HQ_VIEWER)}
        self.assertIn("hub_cost_unknown", kinds)  # 0 이 아니라 사람 검토 대상
        nxt = f.receive(MSG_B)
        f.assign(nxt)
        f.decide(nxt)
        f.execute(nxt)
        self.assertEqual(nxt.status, "NOT_STARTED")  # 동결 동안 새 작업 못 집힘
        again = f.receive(MSG_A)
        again.job, again.target, again.sha, again.value = run.job, run.target, run.sha, run.value
        f.execute(again)
        self.assertEqual(again.status, "REFUSED")  # 같은 업무 재실행 막힘 (RUNNING 이 남아 있음)
        self.assertIn("실행 중", again.why)

    # ---- 5. AI 응답 실패 ----
    def test_05_model_failure_is_not_success(self):
        f = self.flow
        run = self.approved_run()
        f.execute(run, SyntheticModel(fail=True))
        self.assertEqual(run.status, "FAILED")
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "FAILED"])
        self.assertEqual(self.fin.live(), [])  # 성공 비용 줄 없음
        self.assertEqual(self.q.reports("securities"), [])  # 성공 보고 없음
        self.assertNotEqual(self.hub_state(run), "succeeded")
        stat = self.q.db.execute("SELECT successes,runs FROM resource_stats WHERE resource='api'").fetchone()
        self.assertEqual((stat[0], stat[1]), (0, 1))  # 성공으로 집계되지 않음
        self.assertEqual(self.reserved(), 0)

    def test_05b_failed_attempt_then_retry_books_each_attempt_once(self):
        f = self.flow
        f.give_up = False  # 재시도 허용: 실패 → 대기 → 새 시도
        run = self.approved_run()
        f.execute(run, SyntheticModel(fail=True))
        self.assertEqual(run.status, "FAILED")
        self.assertEqual(self.hub_state(run), "retry_wait")
        self.wait(5_000)
        f.execute(run)  # 새 시도 id, 같은 승인
        self.assertEqual(run.status, "EXECUTED")
        f.complete(run)
        self.assertEqual(run.status, "REPORTED")
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "FAILED", "RUNNING", "COMPLETED"])
        refs = sorted(e["ref"] for e in self.fin.live() if e["ref"].startswith("job:%d:" % run.job))
        self.assertEqual(refs, ["job:%d:1" % run.job, "job:%d:2" % run.job])  # 두 시도 모두, 한 번씩
        self.assertEqual(self.q.budget("securities", PERIOD)["spent"], 40)  # 실패 시도는 0, 성공 시도만 40

    # ---- 6. 실행 도중 중단 + 재개 ----
    def test_06_interrupted_run_resumes_without_double_effect(self):
        f = self.flow
        run = self.approved_run()
        ok, _ = ledger.claim_at(run.task, run.target, run.sha, run.task + "-a1", 0.4, f.now(), self.path)
        self.assertTrue(ok)
        c = self.q.claim(self.w)
        self.assertEqual(c[0], run.job)
        self.c.tick(31_000)  # 일꾼이 죽음: 생존 신호 없이 임대 만료
        self.assertEqual(self.q.recover(), 1)
        self.assertFalse(self.q.act(c, "complete", 2, cost=40, calls=2))  # 옛 임대로는 결과를 못 냄
        self.w = self.worker(label="w2")  # 죽은 일꾼 세션은 되살아나지 않는다 — 새로 등록한 일꾼만 일함
        self.assertEqual(self.hub_state(run), "blocked")  # 자동 재실행 없음
        self.assertIsNone(self.q.claim(self.w))
        self.assertEqual(self.q.budget("securities", PERIOD)["frozen"], "unknown cost")  # 쓴 돈을 모름 → 부서 동결
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING"])  # 원장에는 끝 안 난 시도
        orphan = ledger.orphans(self.path, now=f.now().replace(year=2027))
        self.assertEqual([o["attempt"] for o in orphan], [run.task + "-a1"])  # 고아로 보임
        ok, why = ledger.claim_at(run.task, run.target, run.sha, run.task + "-a2", 0.4, f.now(), self.path)
        self.assertFalse(ok)  # 사람이 중단을 기록하기 전에는 새 시도 막힘
        self.assertIn("실행 중", why)
        # 사람이 결과를 확인: 원장에 중단 기록 + Hub 에 확인된 비용(0) 정산 + 재승인
        run.attempt = run.task + "-a1"
        f.close_attempt(run, "FAILED", "중단: 일꾼 소멸")
        self.admin("reconcile", job=run.job, generation=1, actual=0)
        self.assertIsNone(self.q.budget("securities", PERIOD)["frozen"])
        f.decide(run, msg=MSG_C)
        f.execute(run)
        self.assertEqual(run.status, "EXECUTED")
        f.complete(run)
        self.assertEqual(run.status, "REPORTED")
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "FAILED", "RUNNING", "COMPLETED"])
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM results WHERE job=?", (run.job,)).fetchone()[0], 1)
        self.assertEqual(self.q.budget("securities", PERIOD)["spent"], 40)  # 비용은 한 번만 (중단 시도는 0)
        self.assertEqual(len([e for e in self.fin.live() if e["ref"].startswith("job:%d:" % run.job)]), 2)  # 두 시도 모두 장부에

    # ---- 7. 기록 저장 실패 ----
    def test_07a_intake_failure_means_no_job(self):
        f = self.flow
        with mock.patch.object(ledger.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                f.receive(MSG_A)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    def test_07b_claim_record_failure_means_hub_does_not_run(self):
        f = self.flow
        run = self.approved_run()
        with mock.patch.object(ledger.os, "replace", side_effect=OSError("disk full")):
            f.execute(run)
        self.assertEqual(run.status, "REFUSED")
        self.assertIn("기록 실패", run.why)
        self.assertEqual(self.hub_state(run), "queued")  # Hub 는 집지 않음
        self.assertEqual(self.rows("실행"), [])
        f.execute(run)  # 기록이 복구되면 이어서 가능
        self.assertEqual(run.status, "EXECUTED")

    def test_07c_finish_record_failure_blocks_success_report(self):
        f = self.flow
        run = self.approved_run()
        f.execute(run)
        real = ledger.os.replace
        with mock.patch.object(ledger.os, "replace", side_effect=OSError("disk full")):
            f.complete(run)
        self.assertEqual(run.status, "UNVERIFIED")
        self.assertIsNone(run.report)
        self.assertEqual(self.q.reports("securities"), [])  # 성공 보고 없음
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING"])
        self.assertEqual(len(ledger.orphans(self.path, now=f.now().replace(year=2027))), 1)  # 탐지됨
        # 복구 뒤 같은 명령을 다시: 비용 줄은 이미 있어도 한 줄(중복 아님), 완료 기록 한 줄
        f.complete(run)
        self.assertEqual(run.status, "REPORTED")
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "COMPLETED"])
        live = [e for e in self.fin.live() if e["ref"].startswith("job:%d" % run.job)]
        self.assertEqual(len(live), 1)
        self.assertEqual(self.fin.duplicates(), set())

    # ---- 8. 데이터 불일치 ----
    def test_08a_changed_target_after_approval_refused_by_both_layers(self):
        f = self.flow
        run = self.approved_run()
        run.sha = "f" * 40  # 승인 뒤 대상이 바뀌었다고 주장
        f.execute(run)
        self.assertEqual(run.status, "REFUSED")
        self.assertIn("SHA", run.why)
        self.assertEqual(self.rows("실행"), [])
        self.q.db.execute("UPDATE authorizations SET digest=? WHERE job=?", ("0" * 64, run.job))  # Hub 쪽 지문이 바뀐 경우
        self.q.db.commit()
        self.assertIsNone(self.q.claim(self.w))  # Hub 도 막음

    def test_08b_ledger_amount_mismatch_blocks_success(self):
        f = self.flow
        run = self.approved_run()
        f.execute(run)
        f.complete(run, amount=30)  # 장부는 30, Hub 정산은 40
        self.assertEqual(run.status, "UNVERIFIED")
        self.assertIn("amount_mismatch", run.why)
        self.assertEqual(self.q.reports("securities"), [])
        self.assertEqual(self.rows("실행")[-1]["state"], "RUNNING")

    def test_08c_missing_ledger_line_is_found(self):
        f = self.flow
        run = self.approved_run()
        f.execute(run)
        rec = finance.reconcile(self.fin, finance.hub_settlements(self.q, PERIOD), PERIOD, HQ_VIEWER)
        self.assertIn("missing_in_ledger", {r["kind"] for r in rec})
        ok, bad = f.verify(run)
        self.assertFalse(ok)

    # ---- 9. 하위 프로젝트 장애 ----
    def test_09_sick_unit_isolated_others_finish(self):
        f = self.flow
        self.prove_healthy()
        queued = self.approved_run(MSG_B, unit="media", requester=MEDIA)  # 격리 전에 이미 승인돼 큐에 있던 media 작업
        for i in range(FAULT_LIMIT):  # media 가 계약 위반 보고를 한도만큼
            with self.assertRaises(PermissionError):
                self.send({"contract": "hq.report.v1", "unit": "media", "run_id": "bad%d" % i}, signer=MEDIA)
        self.assertEqual(self.state("media"), "quarantined")
        sick = f.receive(MSG_C, unit="media", requester=MEDIA)
        with self.assertRaisesRegex(PermissionError, "quarantined"):
            f.assign(sick)  # 새 배정 거부
        self.assertEqual(self.q.db.execute("SELECT count(*) FROM jobs WHERE request_key=?", (sick.task,)).fetchone()[0], 0)
        f.execute(queued)  # 이미 큐에 있던 일도 못 집힘: 원장 시도는 미시작으로 닫힘
        self.assertEqual(queued.status, "NOT_STARTED")
        self.assertNotEqual(self.hub_state(queued), "running")
        self.assertEqual(self.q.budget("media", PERIOD)["reserved"], 0)  # 집히지 않았으니 예약도 없음
        self.assertEqual(self.q.budget("media", PERIOD)["spent"], 0)
        run = self.approved_run()  # securities 는 끝까지 감
        f.execute(run)
        f.complete(run)
        self.assertEqual(run.status, "REPORTED")
        self.assertEqual(self.state("securities"), "connected")
        self.assertEqual([r["state"] for r in self.rows("실행") if r["task"] == queued.task], ["RUNNING", "FAILED"])

    # ---- 10. 전체 긴급 중지 ----
    def test_10_global_stop_mid_flow(self):
        f = self.flow
        run = self.approved_run()
        run.attempts = 1
        run.attempt = run.task + "-a1"
        ok, _ = ledger.claim_at(run.task, run.target, run.sha, run.attempt, 0.4, f.now(), self.path)
        self.assertTrue(ok)
        c = self.q.claim(self.w)  # 일이 돌고 있는 중에
        self.assertEqual(c[0], run.job)
        self.assertTrue(self.q.kill(AI, "e2e-stop"))
        self.assertFalse(self.q.act(c, "renew"))  # 연장은 안 됨
        later = f.receive(MSG_B)
        with self.assertRaisesRegex(PermissionError, "emergency stop"):
            f.assign(later)  # 새 요청 0
        self.assertTrue(self.q.act(c, "complete", 2, cost=40, calls=2))  # 이미 돌던 일의 결과·비용은 받음
        run.value, run.status = 1, "EXECUTED"
        f.complete(run)
        self.assertEqual(run.status, "REPORTED")
        self.assertTrue(self.q.verify_audit() and ledger.verify(self.path)[0])  # 중지 중에도 사슬 정상
        self.admin("release_kill", signer=OWNER)
        again = f.receive(MSG_C)
        self.assertEqual(f.assign(again), "pending")
        f.decide(again)
        self.q.kill(AI, "e2e-stop-2")
        f.execute(again)
        self.assertEqual(again.status, "NOT_STARTED")  # 중지 중에는 아무것도 집히지 않음
        with self.assertRaises(PermissionError):
            self.admin("release_kill", signer=LEAD)  # 계열사 사람은 못 풂
        self.assertTrue(self.q.verify_audit() and ledger.verify(self.path)[0])
        self.admin("release_kill", signer=OWNER)
        f.execute(again)
        f.complete(again)
        self.assertEqual(again.status, "REPORTED")

    # ---- 검토 반영: 승인 자격 · 대상 불일치 · 변조된 사슬 · 재시도 한도 ----
    def test_11a_unqualified_approver_cannot_unlock_job(self):
        from hq_core.policy import sign
        f = self.flow
        run = f.receive(MSG_A)
        f.assign(run)
        digest = self.q.db.execute("SELECT digest FROM authorizations WHERE job=?", (run.job,)).fetchone()[0]
        version = self.q.db.execute("SELECT policy_version FROM control_state").fetchone()[0]
        exp = self.c.wall + HOUR
        args = {"job": run.job, "digest": digest, "policy_version": version, "expires": exp}
        for signer in (LEAD, AI):  # 승인 권한 없는 계열사 사람 · AI
            n = self.nonce()
            with self.assertRaises(PermissionError):
                self.q.approve(signer, run.job, exp, n, sign(self.keys[signer], "approve", args, n, self.q.instance))
        f.decide(run, hub=False)  # 원장에만 승인이 있고 Hub 승인은 없는 상태
        f.execute(run)
        self.assertEqual(run.status, "NOT_STARTED")  # 한 층의 승인만으로는 못 돈다
        self.assertEqual(self.hub_state(run), "blocked")

    def test_11b_target_mismatch_alone_refused_by_ledger(self):
        f = self.flow
        run = self.approved_run()
        run.target = "synthetic#9999"  # SHA 는 그대로, 대상만 다름
        f.execute(run)
        self.assertEqual(run.status, "REFUSED")
        self.assertIn("대상", run.why)
        self.assertEqual(self.rows("실행"), [])

    def test_11c_tampered_ledger_chain_blocks_run_and_success(self):
        f = self.flow
        run = self.approved_run()
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.path.write_text("\n".join(lines[:1] + [lines[1].replace("승인", "거절", 1)] + lines[2:]) + "\n", encoding="utf-8")
        self.assertFalse(ledger.verify(self.path)[0])
        f.execute(run)
        self.assertEqual(run.status, "REFUSED")
        self.assertEqual(self.hub_state(run), "queued")

    def test_11d_tampered_audit_chain_blocks_success(self):
        f = self.flow
        run = self.approved_run()
        f.execute(run)
        db = self.q.db
        db.execute("DROP TRIGGER audit_append_only_u")
        db.execute("UPDATE audit SET actor='someone' WHERE id=2")
        f.complete(run)
        self.assertEqual(run.status, "UNVERIFIED")
        self.assertIn("감사 사슬", run.why)
        self.assertEqual(self.q.reports("securities"), [])

    def test_05c_hub_retry_limit_ends_in_failed(self):
        f = self.flow
        f.give_up = False  # Flow 는 계속 재시도만 요청 — 멈추는 건 Hub 의 시도 한도
        run = self.approved_run()
        for _ in range(3):
            f.execute(run, SyntheticModel(fail=True))
            self.wait(5_000)
        self.assertEqual(self.hub_state(run), "failed")
        self.assertEqual([r["state"] for r in self.rows("실행")], ["RUNNING", "FAILED"] * 3)
        self.assertEqual(self.q.reports("securities"), [])
        f.decide(run, hub=False)  # 원장 재승인(시도 상한 초기화) 뒤에도 Hub 가 끝난 작업을 다시 집지 않는다
        f.execute(run)
        self.assertNotEqual(run.status, "EXECUTED")  # 끝난 작업은 다시 안 돈다
        self.assertEqual(run.status, "NOT_STARTED", run.why)  # 막은 쪽이 원장(시도 상한)이 아니라 Hub 여야 함


class DefectInjection(unittest.TestCase):
    """시험이 진짜 잡는지: 구성 요소 한 곳을 일부러 고장 낸 상태에서 해당 시험이 '실패'해야 한다. 안 실패하면 그 시험은 무의미하다."""

    def run_case(self, name):
        suite = unittest.TestLoader().loadTestsFromName(name, sys.modules[__name__])
        result = unittest.TestResult()
        suite.run(result)
        return result

    def assertCaught(self, test_name, patcher):
        clean = self.run_case("E2E." + test_name)
        self.assertTrue(clean.wasSuccessful(), "고장 내기 전에 시험이 통과해야 함: " + test_name)
        with patcher:
            broken = self.run_case("E2E." + test_name)
        self.assertFalse(broken.wasSuccessful(), "고장을 못 잡음: " + test_name)

    def test_kill_switch_ignored_is_caught(self):
        from hq_core.policy import Controller
        self.assertCaught("test_10_global_stop_mid_flow", mock.patch.object(Controller, "_killed", lambda self: False))

    def test_ledger_claim_skipped_is_caught(self):
        ok = (True, "통과(고장 주입)", {"seq": 0})
        self.assertCaught("test_01b_expired_approval_stops_both_layers",
                          mock.patch.object(ledger, "_check_core", lambda *a, **k: ok))

    def test_cost_reconcile_blind_is_caught(self):
        self.assertCaught("test_08b_ledger_amount_mismatch_blocks_success",
                          mock.patch.object(finance, "reconcile", lambda *a, **k: []))

    def test_hub_expiry_ignored_is_caught(self):
        from hq_core.policy import Controller
        real = Controller._authorize_claim

        def blind(self, row, worker, now):  # 승인 만료 확인을 건너뛰는 고장
            self.db.execute("UPDATE authorizations SET expires=? WHERE job=? AND expires IS NOT NULL",
                            (now + HOUR, row["id"]))
            return real(self, row, worker, now)
        self.assertCaught("test_01b_expired_approval_stops_both_layers", mock.patch.object(Controller, "_authorize_claim", blind))

    def test_hub_budget_check_removed_is_caught(self):
        from hq_core.policy import Controller
        real = Controller._authorize_claim

        def loose(self, row, worker, now):  # 예산 상한을 모르는 고장
            self.db.execute("UPDATE unit_budgets SET cap=10**9")
            return real(self, row, worker, now)
        self.assertCaught("test_04b_budget_cap_holds_new_work", mock.patch.object(Controller, "_authorize_claim", loose))

    def test_hub_runs_even_when_record_fails_is_caught(self):
        blind = (lambda *a, **k: (True, "고장 주입"))
        self.assertCaught("test_07b_claim_record_failure_means_hub_does_not_run", mock.patch.object(ledger, "claim_at", blind))

    def test_unqualified_approver_accepted_is_caught(self):
        from hq_core.policy import Controller
        self.assertCaught("test_11a_unqualified_approver_cannot_unlock_job",
                          mock.patch.object(Controller, "_approver_ok", lambda *a, **k: True))

    def test_blind_audit_verify_is_caught(self):
        from hq_core.policy import Controller
        self.assertCaught("test_11d_tampered_audit_chain_blocks_success",
                          mock.patch.object(Controller, "verify_audit", lambda self: True))

    def test_ledger_target_check_removed_is_caught(self):
        real = ledger._check_rows

        def blind(all_rows, task, target, sha, *a, **k):  # 대상 불일치를 못 보는 고장: 승인 줄의 대상으로 바꿔 확인
            rows = [r for r in all_rows if r.get("kind") == "승인" and r.get("task") == task]
            return real(all_rows, task, rows[-1]["target"] if rows else target, sha, *a, **k)
        self.assertCaught("test_11b_target_mismatch_alone_refused_by_ledger", mock.patch.object(ledger, "_check_rows", blind))

    def test_duplicate_order_not_deduplicated_is_caught(self):
        real = ledger.intake

        def dup(items, path):
            n, sk = real(items, path)
            return 1, sk  # 항상 '새로 씀'이라고 말하는 고장
        self.assertCaught("test_02_duplicate_instruction_runs_once", mock.patch.object(ledger, "intake", dup))


if __name__ == "__main__":
    unittest.main()
