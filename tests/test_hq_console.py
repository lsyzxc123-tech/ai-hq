"""Phase 4 통합 콘솔·실행기 결합 시험 (합성) (Claude, 2026-12-06)."""
import json
import os
import sqlite3
import unittest

from hq_core.console import Console, STALE_MS, Unavailable, view_args
from hq_core.policy import sign
from hq_core.router import Router

from test_hq_router import AI, AI2, Base, EXEC, OWNER, OWNER_KEY, PERIOD, task

LEAD, LEAD_KEY = "lead", b"l" * 32
YT, YT_KEY = "ytbot", b"y" * 32
EXEC2, EXEC2_KEY = "exec2", b"f" * 32


class ConsoleBase(Base):
    def setUp(self):
        super().setUp()
        for k, v in ((LEAD, LEAD_KEY), (YT, YT_KEY), (EXEC2, EXEC2_KEY)):
            self.keys[k] = v
            self.q._keys[k] = v
        self.admin("principal", id=LEAD, kind="human", unit="securities")
        self.admin("principal", id=YT, kind="ai", unit="youtube")
        self.admin("principal", id=EXEC2, kind="service", unit="hq")
        self.console = Console(self.dir, keys=self.keys)

    def floor(self):
        return self.q.db.execute("SELECT last_ms FROM clock_floor").fetchone()[0]

    def snap(self, viewer=OWNER, at=None, key=None):
        at = self.floor() if at is None else at
        sig = sign(key or self.keys[viewer], "view", view_args(viewer, at), "view", self.q.instance)
        return self.console.snapshot(viewer, at, sig)


class Visibility(ConsoleBase):
    """권한별 표시 범위."""

    def setUp(self):
        super().setUp()
        self.mine, _ = self.req("a")
        self.other, _ = self.req("b", requester=AI2)

    def test_hq_sees_everything_with_details(self):
        s = self.snap()
        self.assertEqual({j["job"] for j in s["jobs"]}, {self.mine, self.other})
        self.assertIn("route_reasons", s["jobs"][0])
        self.assertTrue(s["budgets"])

    def test_unit_human_sees_own_unit(self):
        s = self.snap(LEAD)
        self.assertEqual(s["scope"], "unit")
        self.assertEqual({j["unit"] for j in s["jobs"]}, {"securities"})
        self.assertTrue(all(b["unit"] == "securities" for b in s["budgets"]))

    def test_ai_sees_only_own_jobs_without_restricted_fields(self):
        s = self.snap(AI)
        self.assertEqual([j["job"] for j in s["jobs"]], [self.mine])
        self.assertNotIn("payload", s["jobs"][0])
        self.assertNotIn("route_reasons", s["jobs"][0])
        self.assertEqual(s["budgets"], [])
        self.assertEqual(self.snap(YT)["jobs"], [])  # 다른 계열사 AI

    def test_bad_tokens_refused(self):
        with self.assertRaises(PermissionError):
            self.snap(OWNER, key=b"x" * 32)
        with self.assertRaises(PermissionError):
            self.snap(OWNER, at=self.floor() - 10 * 60_000)  # 오래된 보기 토큰
        with self.assertRaises(PermissionError):
            self.snap("nobody", key=b"n" * 32)
        self.admin("principal", id=LEAD, kind="human", unit="securities", active=False)
        with self.assertRaises(PermissionError):
            self.snap(LEAD)


class Consistency(ConsoleBase):
    """같은 작업의 상태·근거가 화면 간 일치."""

    def test_chat_and_page_agree(self):
        a, _ = self.req("a")
        b, _ = self.req("b", t=task(quality=5, difficulty=5))  # 사람 승인 대기
        s = self.snap()
        now = s["as_of"]
        text = Console.render_text(s, now)
        page = Console.render_page(s, now)
        for j in s["jobs"]:
            self.assertIn(f"#{j['job']} {j['state']} · auth {j['authorization']}", text)
            self.assertIn(f"data-job=\"{j['job']}\" data-state=\"{j['state']}\"", page)
        self.assertIn(f"#{b}", text.splitlines()[-1])  # 승인 필요 줄
        self.assertIn(s["snapshot"], page)

    def test_snapshot_changes_with_state(self):
        self.req("a")
        s1 = self.snap()
        self.q.claim(self.w)
        s2 = self.snap()
        self.assertNotEqual(s1["snapshot"], s2["snapshot"])
        self.assertEqual(s2["jobs"][0]["state"], "running")


class StaleAndFailure(ConsoleBase):
    """오래된 응답·장애 표시."""

    def test_stale_marked(self):
        s = self.snap()
        self.assertEqual(Console.status(s, s["as_of"] + STALE_MS + 1), "stale")
        self.assertIn('data-status="stale"', Console.render_page(s, s["as_of"] + STALE_MS + 1))
        self.assertTrue(Console.render_text(s, s["as_of"]).startswith("[fresh]"))

    def test_unreadable_db_is_unavailable_not_empty(self):
        self.q.db.execute("PRAGMA user_version=5")
        with self.assertRaises(Unavailable):
            self.snap()
        self.assertIn("state unknown", Console.render_unavailable("unexpected schema"))

    def test_banners(self):
        self.q.kill(AI, "stop")
        self.q.halt_clock("restore")
        s = self.snap()
        self.assertIn("emergency stop", s["banners"])
        self.assertIn("clock halted", s["banners"])

    def test_broken_audit_shown(self):
        path = os.path.join(self.dir, "synthetic-queue.sqlite3")
        db = sqlite3.connect(path)
        db.execute("DROP TRIGGER audit_append_only_u")
        db.execute("UPDATE audit SET actor='forged' WHERE id=1")
        db.commit()
        db.close()
        self.assertIn("integrity: audit chain broken", self.snap()["banners"])

    def test_frozen_budget_banner_scoped(self):
        self.req("a", t=task(quality=5))
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 1, cost=None, calls=2)  # 비용 모름 → 얼림
        self.assertTrue(any(b.startswith("budget frozen: securities") for b in self.snap()["banners"]))
        self.assertFalse(any(b.startswith("budget frozen") for b in self.snap(YT)["banners"]))


class ApprovalCenter(ConsoleBase):
    """채팅 승인 흐름: 키 없이 의도만 만들고, 오래된 의도는 거부."""

    def setUp(self):
        super().setUp()
        self.job, _ = self.req("p", t=task(quality=5, difficulty=5))  # 200 > 자동 한도

    def sign_intent(self, intent, n="c1"):
        return sign(OWNER_KEY, "approve", intent["sign"]["args"], n, self.q.instance)

    def test_approve_via_chat(self):
        s = self.snap()
        self.assertEqual(self.console.parse("대기", s, s["as_of"]), {"intent": "pending", "jobs": [self.job]})
        intent = self.console.parse(f"승인 #{self.job}", s, s["as_of"])
        self.assertEqual(intent["intent"], "approve")
        self.assertTrue(Console.submit_approval(self.q, OWNER, intent, "c1", self.sign_intent(intent)))
        self.assertEqual(self.q.claim(self.w)[0], self.job)

    def test_stale_intent_refused(self):
        s = self.snap()
        intent = self.console.parse(f"승인 {self.job}", s, s["as_of"])
        self.admin("policy", approval_actions=["trade", "deploy"], auto_limit=100)  # 정책 바뀜
        with self.assertRaises(PermissionError) as ctx:
            Console.submit_approval(self.q, OWNER, intent, "c2", self.sign_intent(intent, "c2"))
        self.assertIn("refresh", str(ctx.exception))

    def test_ai_cannot_get_approval_intent_and_unknown_text_ignored(self):
        s = self.snap(AI)
        self.assertEqual(self.console.parse(f"승인 {self.job}", s, s["as_of"])["intent"], "not_approvable")
        self.assertEqual(self.console.parse("승인 해줘 전부", s, s["as_of"])["intent"], "unknown")
        self.assertEqual(self.console.parse("승인 99", self.snap(), s["as_of"])["intent"], "not_visible")

    def test_goal_handed_to_autonomy_loop_interface(self):
        s = self.snap()
        self.assertEqual(self.console.parse("목표 이번 주 증권사 점검", s, s["as_of"]),
                         {"intent": "goal", "text": "이번 주 증권사 점검", "viewer": OWNER})

    def test_page_has_no_secrets_and_escapes(self):
        page = Console.render_page(self.snap(), self.floor())
        for secret in self.keys.values():
            self.assertNotIn(secret.decode(), page)
        self.assertNotIn("signature", page)
        s = self.snap()
        s["jobs"][0]["last_event"] = "<script>x</script>"
        self.assertNotIn("<script>", Console.render_html(s, s["as_of"]))


class ExecutorBinding(ConsoleBase):
    """실행기-자원 결합 (Phase 4 인터페이스, 합성)."""

    def test_unbound_worker_cannot_run(self):
        self.req("a")  # sub
        n = self.nonce()
        w2 = self.q.register_worker(EXEC2, "w2", 8, n, sign(self.keys[EXEC2], "worker",
                                                            {"label": "w2", "capacity": 8}, n, self.q.instance))
        self.assertIsNone(self.q.claim(w2))
        self.assertIsNotNone(self.q.claim(self.w))

    def test_bound_worker_skips_others_work(self):
        a, _ = self.req("a")  # sub (먼저)
        b, _ = self.req("b", t=task(kind="tally"))  # calc
        self.admin("bind", principal=EXEC2, resource="calc", bound=True)
        n = self.nonce()
        w2 = self.q.register_worker(EXEC2, "w2", 8, n, sign(self.keys[EXEC2], "worker",
                                                            {"label": "w2", "capacity": 8}, n, self.q.instance))
        self.assertEqual(self.q.claim(w2)[0], b)  # 앞의 sub 작업에 막히지 않음

    def test_bound_worker_not_starved_by_backlog_of_other_resource(self):
        # 재현 근거: 다른 자원 대기 작업이 claim 후보 한도(64)보다 많으면 묶인 워커가 자기 작업을 못 집었음
        for i in range(70):
            self.req(f"a{i}", value=i)  # sub (먼저)
        b, _ = self.req("b", t=task(kind="tally"))  # calc
        self.admin("bind", principal=EXEC2, resource="calc", bound=True)
        n = self.nonce()
        w2 = self.q.register_worker(EXEC2, "w2", 8, n, sign(self.keys[EXEC2], "worker",
                                                            {"label": "w2", "capacity": 8}, n, self.q.instance))
        self.assertEqual(self.q.claim(w2)[0], b)

    def test_worker_registration_is_signed_and_service_only(self):
        with self.assertRaises(PermissionError):
            self.q.register("anon")
        n = self.nonce()
        with self.assertRaises(PermissionError):
            self.q.register_worker(AI, "w3", 1, n, sign(self.keys[AI], "worker", {"label": "w3", "capacity": 1},
                                                        n, self.q.instance))

    def test_unbinding_stops_new_claims(self):
        self.req("a")
        self.admin("bind", principal=EXEC, resource="sub", bound=False)
        self.assertIsNone(self.q.claim(self.w))


class CallLimits(ConsoleBase):
    """최대 호출 횟수."""

    def test_call_overrun_freezes_unit(self):
        self.req("a")
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 1, cost=0, calls=99)
        self.assertEqual(self.q.budget("securities", PERIOD)["frozen"], "call overrun")

    def test_missing_call_count_freezes_unit(self):
        self.req("a")
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 1, cost=0)
        self.assertEqual(self.q.budget("securities", PERIOD)["frozen"], "calls unknown")

    def test_within_bound_is_fine(self):
        self.req("a")
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 1, cost=0, calls=2)
        self.assertIsNone(self.q.budget("securities", PERIOD)["frozen"])


class FreeToPaid(ConsoleBase):
    """무료 → 유료 전환 통제."""

    def test_paid_not_allowed_by_default_signature(self):
        with self.assertRaises(PermissionError):
            self.req("q", t=task(quality=5), allow_paid=False)  # 무료로는 품질 5 불가
        job, _ = self.req("f", allow_paid=False)
        self.assertEqual(self.route(job), "sub")

    def test_paid_fallback_when_free_exhausted_needs_human(self):
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0,
                      calls=2)
        a, _ = self.req("a")
        self.q.claim(self.w)  # 무료 창 소진
        b, state = self.req("b")  # 유료 허용 서명이지만 무료가 잠깐 막혀서 유료로 감
        self.assertEqual((self.route(b), state), ("api", "pending"))
        self.assertTrue(self.q.explain(b)["reasons"]["paid_fallback"])
        c, state = self.req("c", allow_paid=False)
        self.assertEqual((self.route(c), state), ("sub", "authorized"))  # 유료 금지면 무료를 기다림


def _raw(test):
    return sqlite3.connect(os.path.join(test.dir, "synthetic-queue.sqlite3"))


class VerifierPhase4Round1(ConsoleBase):
    """Findings of the independent Phase 4 verification, kept as regressions."""

    def test_unbound_or_deactivated_executor_cannot_renew(self):
        self.req("a")
        c = self.q.claim(self.w)
        self.admin("bind", principal=EXEC, resource="sub", bound=False)
        self.assertFalse(self.q.act(c, "renew"))
        self.assertTrue(self.q.act(c, "complete", 1, cost=0, calls=2))  # what it already did is still reported

    def test_deactivated_executor_cannot_renew(self):
        self.req("a")
        c = self.q.claim(self.w)
        self.admin("principal", id=EXEC, kind="service", unit="hq", active=False)
        self.assertFalse(self.q.act(c, "renew"))

    def _tamper_audit(self):
        db = _raw(self)
        db.execute("DROP TRIGGER audit_append_only_u")
        db.execute("UPDATE audit SET detail='{' WHERE id=1")
        db.commit(); db.close()

    def test_unparsable_audit_record_shows_integrity_banner(self):
        self._tamper_audit()
        s = self.snap()
        self.assertFalse(s["audit_ok"])
        self.assertIn("integrity: audit chain broken", s["banners"])
        self.assertFalse(self.q.verify_audit())

    def test_unexpected_contents_are_unavailable(self):
        for sql in ("DELETE FROM clock_floor", "DELETE FROM control_state"):
            with self.subTest(sql=sql):
                db = _raw(self)
                db.execute(sql)
                db.commit(); db.close()
                with self.assertRaises(Unavailable):
                    self.console.snapshot(OWNER, 0, "x")
                self.setUp()

    def test_unparsable_payload_is_unavailable(self):
        self.req("a")
        db = _raw(self)
        db.execute("UPDATE jobs SET payload='not json'")
        db.commit(); db.close()
        with self.assertRaises(Unavailable):
            self.snap()

    def test_denied_reroute_changes_nothing(self):
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0, calls=2)
        self.req("a")
        self.q.claim(self.w)  # free window used up
        b, state = self.req("b")
        self.assertEqual((self.route(b), state), ("api", "pending"))
        before = tuple(self.q.db.execute("SELECT * FROM route_flags WHERE job=?", (b,)).fetchone())
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0, calls=2,
                      approved=False)
        self.admin("grant", principal=AI, unit="securities", action="research", max_cost=1)
        with self.assertRaises(PermissionError):
            self.reroute(b)
        self.assertEqual(tuple(self.q.db.execute("SELECT * FROM route_flags WHERE job=?", (b,)).fetchone()), before)
        a = self.q.db.execute("SELECT * FROM authorizations WHERE job=?", (b,)).fetchone()
        payload = json.loads(self.q.db.execute("SELECT payload FROM jobs WHERE id=?", (b,)).fetchone()[0])
        self.assertEqual(self.q._digest(a["unit"], a["action"], a["cost"], payload, b), a["digest"])

    def test_snapshot_id_changes_with_content(self):
        self.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0, calls=2)
        self.req("a", allow_paid=False)
        self.req("b", allow_paid=False)
        self.q.claim(self.w)
        s1 = self.snap()
        self.assertIsNone(self.q.claim(self.w))  # deferral: event only, same clock and audit head
        s2 = self.snap()
        self.assertNotEqual(s1["jobs"], s2["jobs"])
        self.assertNotEqual(s1["snapshot"], s2["snapshot"])
        self.assertEqual(self.snap()["snapshot"], s2["snapshot"])  # same content, same id


class VerifierPhase4Round2(ConsoleBase):
    """Second independent verification: call-limit freezes need their own reconcile."""

    def _calls_audits(self):
        return self.q.db.execute("SELECT * FROM audit WHERE op='calls'").fetchall()

    def test_call_overrun_freeze_cleared_by_reconciling_that_job(self):
        a, _ = self.req("a")
        ca = self.q.claim(self.w)
        self.q.act(ca, "complete", 1, cost=0, calls=99)
        self.assertEqual(self.q.budget("securities", PERIOD)["frozen"], "call overrun")
        self.admin("budget", unit="securities", period=PERIOD, cap=100_000)
        self.assertIsNotNone(self.q.budget("securities", PERIOD)["frozen"])  # a budget edit does not clear it
        self.admin("reconcile", job=a, generation=ca[2], actual=0)
        self.assertIsNone(self.q.budget("securities", PERIOD)["frozen"])

    def test_other_jobs_reconcile_does_not_clear_call_overrun(self):
        self.req("b")
        cb = self.q.claim(self.w)
        self.req("a", value=2)
        ca = self.q.claim(self.w)
        self.q.act(cb, "complete", 1, cost=None, calls=2)
        self.q.act(ca, "complete", 1, cost=0, calls=99)
        self.admin("reconcile", job=cb[0], generation=cb[2], actual=0)
        self.assertIsNotNone(self.q.budget("securities", PERIOD)["frozen"])
        self.admin("reconcile", job=ca[0], generation=ca[2], actual=0)
        self.assertIsNone(self.q.budget("securities", PERIOD)["frozen"])

    def test_overrun_reported_with_block_is_recorded(self):
        self.req("a")
        c = self.q.claim(self.w)
        self.assertTrue(self.q.act(c, "block", calls=99))
        self.assertEqual(len(self._calls_audits()), 1)
        self.assertIsNotNone(self.q.budget("securities", PERIOD)["frozen"])


if __name__ == "__main__":
    unittest.main()
