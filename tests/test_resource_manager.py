"""전사 자원·사용량 관리 모의 시험 (합성, 운영 연결 없음). hq_resource/ 대상."""
import json
import unittest

from hq_resource import collect, planner, server, sim, workload
from hq_resource.planner import MICRO

NOW = 1_797_000_000  # 2026-12


ST = {"pta": "active", "sec": "active", "chart": "active"}
CAPS = {"pta": 50 * MICRO, "sec": 50 * MICRO, "chart": 50 * MICRO}


def P(*a, **k):
    k.setdefault("unit_status", ST)
    k.setdefault("unit_caps", CAPS)
    return planner.plan(*a, **k)


def res(id, kind="subscription", caps=("text",), quality=3, risk=2, data=1, cost=0, left=100, approved=True, reset=NOW + 600):
    return {"id": id, "kind": kind, "caps": list(caps), "quality": quality, "max_risk": risk, "data_max": data,
            "cost_per_call": cost, "calls_per_window": 100, "calls_left": left, "reset_at": reset, "approved": approved}


def task(id="t1", project="pta", kind="write", caps=("text",), calls=1, value=50, essential=False, quality=3, risk=1,
         sens=0, det=False, h=None, deadline=86_400, **kw):
    return dict({"id": id, "project": project, "kind": kind, "caps": list(caps), "calls": calls, "value": value,
                 "essential": essential, "quality": quality, "risk": risk, "sensitivity": sens,
                 "deterministic_ok": det, "input_hash": h, "deadline_s": deadline}, **kw)


class Collect(unittest.TestCase):
    def test_subscription_has_no_official_api_and_is_manual_only(self):
        self.assertIn("subscription_window", collect.coverage()["no_official_api"])
        self.assertEqual(collect.SOURCES["subscription_window"]["method"], "manual")
        self.assertEqual(collect.SOURCES["subscription_model_split"]["method"], "none")

    def test_automatic_sources_cannot_be_hand_entered(self):
        with self.assertRaises(ValueError):
            collect.validate_manual({"at": "2026-12-15T13:00Z", "source": "api_spend", "metric": "x", "value": 1})
        with self.assertRaises(ValueError):  # 수집 안 함(none) 도 수동 입력 불가
            collect.validate_manual({"at": "2026-12-15T13:00Z", "source": "subscription_model_split", "metric": "x", "value": 1})

    def test_good_entry_and_unknown_is_not_zero(self):
        e = collect.validate_manual({"at": "2026-12-15T13:00Z", "source": "subscription_window", "metric": "used_pct",
                                     "value": 42.5, "unit": "pct"})
        self.assertEqual(e["value"], 42.5)
        u = collect.validate_manual({"at": "2026-12-15T13:00Z", "source": "subscription_window", "metric": "used_pct", "value": None})
        self.assertEqual(u["value"], collect.UNKNOWN)
        self.assertNotEqual(u["value"], 0)

    def test_rejects_credential_like_fields_and_values(self):
        base = {"at": "2026-12-15T13:00Z", "source": "console_balance", "metric": "promo_usd", "value": 1, "unit": "usd"}
        for bad in ({"cookie": "a"}, {"session_token": "a"}, {"api_key": "a"}, {"Authorization": "x"}):
            with self.assertRaises(ValueError, msg=bad):
                collect.validate_manual(dict(base, **bad))
        for text in ("sk-ant-abc", "ghp_" + "a" * 30, "eyJ" + "a" * 30, "A" * 50):
            with self.assertRaises(ValueError, msg=text):
                collect.validate_manual(dict(base, note=text))

    def test_rejects_bad_numbers_time_unit(self):
        base = {"at": "2026-12-15T13:00Z", "source": "console_balance", "metric": "m", "value": 1, "unit": "usd"}
        for patch in ({"value": -1}, {"value": float("nan")}, {"value": float("inf")}, {"value": True}, {"value": "1"},
                      {"at": "2026-12-15 13:00"}, {"unit": "krw"}, {"unit": "pct", "value": 101}, {"extra": 1}):
            with self.assertRaises(ValueError, msg=patch):
                collect.validate_manual(dict(base, **patch))

    def test_bad_line_does_not_drop_good_lines(self):
        text = "\n".join([json.dumps({"at": "2026-12-15T13:00Z", "source": "console_balance", "metric": "m", "value": 1}),
                          "not json", json.dumps({"cookie": 1})])
        good, bad = collect.parse_lines(text)
        self.assertEqual(len(good), 1)
        self.assertEqual([n for n, _ in bad], [2, 3])

    def test_latest_stale_or_missing_is_unknown(self):
        e = [collect.validate_manual({"at": "2026-12-15T10:00Z", "source": "subscription_window", "metric": "used_pct", "value": 30, "unit": "pct"})]
        now = collect._epoch("2026-12-15T12:00Z")
        self.assertEqual(collect.latest(e, "subscription_window", "used_pct", now, 3 * 3600), 30)
        self.assertEqual(collect.latest(e, "subscription_window", "used_pct", now, 3600), collect.UNKNOWN)
        self.assertEqual(collect.latest(e, "subscription_window", "other", now, 10**6), collect.UNKNOWN)
        self.assertEqual(collect.latest(e, "subscription_window", "used_pct", collect._epoch("2026-12-15T09:00Z"), 10**6), collect.UNKNOWN)  # 미래 값 무시


class Server(unittest.TestCase):
    MEM = "MemTotal:       6000000 kB\nMemAvailable:   4096000 kB\n"
    DF = "Filesystem 1048576-blocks Used Available Capacity Mounted on\n/dev/sda1 100000 40000 60000 40% /\n"

    def test_parse_and_ok(self):
        s = server.snapshot(self.MEM, "0.10 0.2 0.3 1/200 99", self.DF, cpus=1)
        self.assertEqual(s["mem_avail_mb"], 4000)
        self.assertEqual(server.pressure(s, 1024)[0], server.OK)

    def test_unreadable_is_unknown_and_not_ok(self):
        s = server.snapshot("", "", "", cpus=1)
        self.assertEqual(s["mem_avail_mb"], server.UNKNOWN)
        self.assertEqual(server.pressure(s, 1024)[0], server.WARN)

    def test_critical_and_warn_edges(self):
        base = server.snapshot(self.MEM, "0.1 0 0", self.DF, 1)
        self.assertEqual(server.pressure(dict(base, mem_avail_mb=1023), 1024)[0], server.CRIT)
        self.assertEqual(server.pressure(dict(base, mem_avail_mb=1024), 1024)[0], server.WARN)
        self.assertEqual(server.pressure(dict(base, mem_avail_mb=1536), 1024)[0], server.OK)
        self.assertEqual(server.pressure(dict(base, disk_avail_mb=100), 1024)[0], server.CRIT)
        self.assertEqual(server.pressure(dict(base, load_per_cpu=1.5), 1024)[0], server.CRIT)

    def test_garbage_input(self):
        self.assertEqual(server.parse_meminfo("MemTotal: x kB")["mem_avail_mb"], server.UNKNOWN)
        self.assertEqual(server.parse_df("Filesystem\n/dev 10 5 99 1% /")["disk_avail_mb"], server.UNKNOWN)  # 여유 > 전체
        self.assertEqual(server.parse_loadavg("nan 0 0", 1)["load_per_cpu"], server.UNKNOWN)
        self.assertEqual(server.parse_loadavg("0.5", 0)["load_per_cpu"], server.UNKNOWN)

    def test_slots_follow_profile(self):
        from hq_core.profiles import SMALL
        self.assertEqual(server.slots("OK", SMALL.max_running), SMALL.max_running)
        self.assertEqual(server.slots("WARN", 2), 1)
        self.assertEqual(server.slots("CRIT", 4), 0)


class Workload(unittest.TestCase):
    def call(self, ts, key, cost=1000, task="x", project="p"):
        return {"task": task, "project": project, "model": "m", "in_tok": 1, "out_tok": 1, "cost_micro": cost, "ts": ts, "key": key}

    def test_duplicates_within_window_only(self):
        calls = [self.call(0, "a"), self.call(100, "a"), self.call(200_000, "a"), self.call(5, "b")]
        d = workload.duplicates(calls, window_s=86_400)
        self.assertEqual(d["duplicate_calls"], 1)   # 200000초 뒤 호출은 창 밖이라 새 기준
        self.assertEqual(d["wasted_micro"], 1000)
        self.assertEqual(workload.duplicates(calls, window_s=50)["duplicate_calls"], 0)

    def test_missing_key_is_unjudged_not_duplicate(self):
        d = workload.duplicates([self.call(0, None), self.call(1, None)])
        self.assertEqual((d["duplicate_calls"], d["unjudged"]), (0, 2))

    def test_replaceable_rules(self):
        p = dict(structured_input=True, closed_output=True, needs_judgment=False, free_text_out=False, needs_world_knowledge=False)
        self.assertEqual(workload.replaceable(p), "CODE")
        self.assertEqual(workload.replaceable(dict(p, free_text_out=True)), "MODEL")
        self.assertEqual(workload.replaceable(dict(p, needs_judgment=True)), "REVIEW")
        self.assertEqual(workload.replaceable(dict(p, closed_output=False)), "REVIEW")
        with self.assertRaises(ValueError):
            workload.replaceable({"structured_input": True})
        with self.assertRaises(ValueError):
            workload.replaceable(dict(p, closed_output=1))

    def test_shadow_needs_enough_samples(self):
        self.assertEqual(workload.shadow_ready([(1, 1)] * 29)["verdict"], "NOT_ENOUGH")
        self.assertEqual(workload.shadow_ready([(1, 1)] * 30)["verdict"], "PROPOSE")
        self.assertEqual(workload.shadow_ready([(1, 1)] * 28 + [(1, 2)] * 2)["verdict"], "KEEP_MODEL")

    def test_csv_reader_counts_skipped_rows_and_unknown_price_is_not_zero(self):
        text = "ts,job,model,i,o\n2026-11-04 11:13,a,haiku,1000,100\n2026-11-04 11:14,a,unknown,1000,100\nbad,a,haiku,1,1\n"
        calls, skipped = workload.read_csv_calls(text, "p", {"ts": "ts", "task": "job", "model": "model", "in_tok": "i", "out_tok": "o"},
                                                 {"haiku": (1_000_000, 5_000_000)})
        self.assertEqual((len(calls), skipped), (1, 2))
        self.assertEqual(calls[0]["cost_micro"], 1000 + 500)

    def test_per_task_uses_row_call_counts(self):
        c = self.call(0, None)
        c["n"] = 5
        self.assertEqual(workload.per_task([c])[("p", "x")]["calls"], 5)


class Tiers(unittest.TestCase):
    def test_edges(self):
        t = planner.tier
        self.assertEqual(t(0), "NORMAL")
        self.assertEqual(t(40 * MICRO - 1), "NORMAL")
        self.assertEqual(t(40 * MICRO), "WARN")
        self.assertEqual(t(64 * MICRO), "RESTRICT")
        self.assertEqual(t(80 * MICRO), "BLOCK_NEW")
        self.assertEqual(t(100 * MICRO), "BLOCK_NEW")
        self.assertEqual(t(100 * MICRO + 1), "FORBIDDEN")

    def test_state_sums_every_part_and_rejects_bad_numbers(self):
        self.assertEqual(planner.budget_state(10, 5, 3, 2)["total"], 20)
        for bad in (-1, 1.5, True, "1"):
            with self.assertRaises(ValueError):
                planner.budget_state(bad)


class Plan(unittest.TestCase):
    def plan(self, tasks, resources, spend=0, **kw):
        return P(tasks, resources, planner.budget_state(spend), now=NOW, **kw)

    def status(self, r):
        return {i["task"]: i["status"] for i in r["items"]}

    def test_priority_order_and_essential_first(self):
        r = self.plan([task("lo", value=10), task("hi", value=90), task("ess", value=1, essential=True)], [res("sub")])
        self.assertEqual([i["task"] for i in r["items"]], ["ess", "hi", "lo"])

    def test_quota_never_exceeded_and_remainder_deferred_to_window_reset(self):
        r = self.plan([task("a", calls=2, value=90), task("b", calls=2, value=80), task("c", calls=2, value=70)],
                      [res("sub", left=4)])
        st = self.status(r)
        self.assertEqual((st["a"], st["b"]), ("RUN", "RUN"))
        self.assertEqual(st["c"], "DEFER")
        self.assertEqual(r["calls_used"]["sub"], 4)
        self.assertEqual(next(i for i in r["items"] if i["task"] == "c")["retry_at"], NOW + 600)

    def test_free_exhausted_then_paid_needs_approval_not_auto(self):
        r = self.plan([task("a", calls=2)], [res("sub", left=0), res("api", "api", quality=5, cost=50_000)])
        self.assertEqual(self.status(r)["a"], "NEEDS_APPROVAL")
        r2 = P([task("a", calls=2)], [res("sub", left=0), res("api", "api", quality=5, cost=50_000)],
                          planner.budget_state(0), now=NOW, allow_approved=("a",))
        self.assertEqual(self.status(r2)["a"], "RUN")  # 사람이 승인한 task id 만 통과
        self.assertEqual(r2["total_after"], 100_000)

    def test_deadline_before_reset_asks_approval_instead_of_waiting(self):
        r = self.plan([task("a", deadline=60)], [res("sub", left=0, reset=NOW + 600)])
        self.assertEqual(self.status(r)["a"], "NEEDS_APPROVAL")

    def test_deterministic_preferred_and_free(self):
        r = self.plan([task("a", kind="tally", caps=("arith",), det=True)],
                      [res("sub", caps=("text", "arith")), res("calc", "deterministic", caps=("arith",), quality=5, risk=3, data=2)])
        self.assertEqual(r["items"][0]["resource"], "calc")

    def test_duplicate_input_planned_once(self):
        r = self.plan([task("a", h="x", value=90), task("b", h="x", value=10)], [res("sub")])
        self.assertEqual(self.status(r), {"a": "RUN", "b": "DUPLICATE"})

    def test_unapproved_or_unfit_resource_never_used(self):
        r = self.plan([task("a", sens=2)], [res("sub", data=1), res("x", approved=False, data=2)])
        self.assertEqual(self.status(r)["a"], "DENIED")
        reasons = {t["id"]: t["excluded"] for t in r["items"][0]["trace"]}
        self.assertEqual(reasons, {"sub": "data too sensitive", "x": "not approved"})

    def test_budget_restrict_blocks_nonessential_but_not_essential(self):
        api = res("api", "api", quality=5, cost=1 * MICRO)
        r = self.plan([task("n", value=90, quality=5), task("e", value=1, essential=True, quality=5)], [api], spend=63 * MICRO + 500_000, allow_approved=("n", "e"))
        st = self.status(r)
        self.assertEqual(st["e"], "NEEDS_APPROVAL") if False else None
        self.assertEqual(st["n"], "DENIED")   # 63.5 + 1 = 64.5 → RESTRICT, 비필수 차단
        self.assertEqual(st["e"], "RUN")

    def test_reserve_zone_needs_user_approval_and_hard_ceiling_never_crossed(self):
        api = res("api", "api", quality=5, cost=1 * MICRO)
        r = self.plan([task("e", essential=True, quality=5)], [api], spend=79 * MICRO + 500_000)
        self.assertEqual(self.status(r)["e"], "NEEDS_APPROVAL")
        r = P([task("e", essential=True, quality=5)], [api], planner.budget_state(99 * MICRO + 500_000), now=NOW,
                         allow_approved=("e",))
        self.assertEqual(self.status(r)["e"], "DENIED")  # 승인돼도 $100 초과는 불가
        r = P([task("e", essential=True, quality=5)], [api], planner.budget_state(99 * MICRO), now=NOW,
                         allow_approved=("e",))
        self.assertEqual((self.status(r)["e"], r["total_after"]), ("RUN", 100 * MICRO))

    def test_exact_edges_of_reserve_and_ceiling(self):
        api = res("api", "api", quality=5, cost=1 * MICRO)
        t = lambda: [task("e", essential=True, quality=5)]
        run = lambda spend, ok=("e",): P(t(), [api], planner.budget_state(spend), now=NOW, allow_approved=ok)["items"][0]["status"]
        self.assertEqual(run(79 * MICRO - 1), "RUN")              # 합계 정확히 $80 - 1 micro
        self.assertEqual(run(79 * MICRO, ()), "NEEDS_APPROVAL")       # 합계 정확히 $80 → 예비 구간
        self.assertEqual(run(99 * MICRO, ("e",)), "RUN")          # 합계 정확히 $100
        self.assertEqual(run(99 * MICRO + 1, ("e",)), "DENIED")   # $100 + 1 micro

    def test_inactive_or_unknown_unit_is_never_planned_even_for_free_resources(self):
        for status in ("quarantined", "idea", "archived", "paused", "suspended", None):
            st = {"pta": status} if status else {}
            r = P([task("a")], [res("sub")], planner.budget_state(0), now=NOW, unit_status=st)
            self.assertEqual(r["items"][0]["status"], "DENIED", status)
            self.assertIn("unit not active", r["items"][0]["reason"])
        r = P([task("a")], [res("sub")], planner.budget_state(0), now=NOW, unit_status=None)  # 명시적 None = 상태 모름
        self.assertEqual(r["items"][0]["status"], "DENIED")
        r = planner.plan([task("a")], [res("sub")], planner.budget_state(0), now=NOW)  # 래퍼 없이 = 상태 모름
        self.assertEqual(r["items"][0]["status"], "DENIED")

    def test_paid_without_cap_row_is_denied_not_unlimited(self):
        api = res("api", "api", quality=5, cost=1 * MICRO)
        r = P([task("e", essential=True, quality=5)], [api], planner.budget_state(0), now=NOW, unit_caps={})
        self.assertEqual((r["items"][0]["status"], r["items"][0]["reason"]), ("DENIED", "no project cap row"))
        r = P([task("e", essential=True, quality=5)], [api], planner.budget_state(0), now=NOW, unit_caps={"pta": 0})
        self.assertEqual(r["items"][0]["reason"], "project cap")   # 0 은 '상한 0' 이지 '줄 없음' 이 아님

    def test_free_resource_does_not_need_cap_row(self):
        r = P([task("a")], [res("sub")], planner.budget_state(0), now=NOW, unit_caps={})
        self.assertEqual(r["items"][0]["status"], "RUN")

    def test_basis_separates_simulated_limits_from_enforced_gate_ceiling(self):
        api = res("api", "api", quality=5, cost=20 * MICRO)
        r = P([task("e", essential=True, quality=5)], [api], planner.budget_state(40 * MICRO), now=NOW, allow_approved=("e",))
        b = r["basis"]
        self.assertEqual((b["cost"], b["limits"], b["enforced"]), ("ESTIMATE", "SIMULATED", False))
        self.assertEqual((b["enforced_gate_ceiling_micro"], b["simulated_hard_ceiling_micro"]), (50 * MICRO, 100 * MICRO))
        self.assertTrue(b["over_enforced_ceiling"])   # 모의 $100 안이어도 실제 게이트 $50 은 넘음
        self.assertTrue(r["items"][0]["over_enforced_ceiling"])
        self.assertEqual(r["items"][0]["cost_basis"], "ESTIMATE")

    def test_project_cap_is_not_raised_automatically(self):
        api = res("api", "api", quality=5, cost=3 * MICRO)
        r = P([task("a", quality=5, essential=True)], [api], planner.budget_state(0), now=NOW,
                         unit_spent={"pta": 9 * MICRO}, unit_caps={"pta": 10 * MICRO})
        self.assertEqual(self.status(r)["a"], "DENIED")

    def test_paid_only_task_is_default_denied_like_router_allow_paid_false(self):
        api = res("api", "api", quality=5, cost=1 * MICRO)   # 무료 후보 자체가 없는 유료 단독
        r = P([task("a", essential=True, quality=5)], [api], planner.budget_state(0), now=NOW)
        self.assertEqual(self.status(r)["a"], "NEEDS_APPROVAL")
        self.assertIn("allow_paid=False", r["items"][0]["reason"])
        r = P([task("a", essential=True, quality=5)], [api], planner.budget_state(0), now=NOW, allow_approved=("a",))
        self.assertEqual(self.status(r)["a"], "RUN")

    def test_server_critical_runs_only_essential(self):
        r = self.plan([task("a"), task("e", essential=True)], [res("sub")], pressure="CRIT")
        self.assertEqual(self.status(r), {"e": "RUN", "a": "DEFER"})

    def test_server_slots_make_waves(self):
        r = self.plan([task("t%d" % i, value=90 - i) for i in range(5)], [res("sub")], max_running=2)
        self.assertEqual([i["wave"] for i in r["items"]], [0, 0, 1, 1, 2])

    def test_inputs_not_mutated_and_bad_task_rejected(self):
        rs = [res("sub", left=3)]
        P([task("a", calls=2)], rs, planner.budget_state(0), now=NOW)
        self.assertEqual(rs[0]["calls_left"], 3)
        with self.assertRaises(ValueError):
            self.plan([task("a", calls=0)], rs)
        with self.assertRaises(ValueError):
            self.plan([{"id": "x"}], rs)

    def test_deterministic_result_same_input(self):
        ts = sim.workload(3)
        a = P(ts, sim.resources(), planner.budget_state(0), now=NOW)
        b = P(list(reversed(ts)), sim.resources(), planner.budget_state(0), now=NOW)
        self.assertEqual(a["items"], b["items"])


class Simulation(unittest.TestCase):
    def test_managed_never_exceeds_ceiling_or_quota_over_many_seeds(self):
        for seed in range(1, 21):
            ts = sim.workload(seed, 80)
            for start in (0, 39 * MICRO, 63 * MICRO, 79 * MICRO, 99 * MICRO + 900_000):
                rs = sim.resources(sub_calls=15)
                r = P(ts, rs, planner.budget_state(start), now=NOW)
                self.assertLessEqual(r["total_after"], 100 * MICRO, (seed, start))
                self.assertLessEqual(r["calls_used"]["sub"], 15)
                if start >= 80 * MICRO:   # 예비 구간 시작이면 승인 없이는 유료 0
                    self.assertEqual(r["total_after"], start)

    def test_naive_breaks_what_managed_keeps(self):
        out = sim.scenario("S3", start_micro=79 * MICRO + 500_000, res={"sub_calls": 5})
        self.assertGreater(out["naive"]["spent_micro"], 80 * MICRO)
        self.assertLessEqual(out["managed"]["spent_micro"], 80 * MICRO)
        self.assertGreater(out["naive"]["duplicates_executed"], 0)
        self.assertEqual(out["managed"]["duplicates_executed"], 0)

    def test_essential_work_never_blocked_by_tier_and_always_first(self):
        for seed in (1, 2, 3):
            for start in (0, 63 * MICRO, 70 * MICRO, 79 * MICRO):
                ts = sim.workload(seed, 60)
                r = P(ts, sim.resources(sub_calls=5), planner.budget_state(start), now=NOW)
                by = {t["id"]: t for t in ts}
                ess = [i for i in r["items"] if by[i["task"]]["essential"]]
                self.assertTrue(all(i["status"] != "DENIED" or "non-essential" not in i.get("reason", "") for i in ess))
                n = len(ess)
                self.assertTrue(all(by[i["task"]]["essential"] for i in r["items"][:n]), "필수 작업이 맨 앞")

    def test_without_code_resource_arith_goes_to_models(self):
        with_code = sim.scenario("a", res={"sub_calls": 200})["managed"]["spent_micro"]
        without = sim.scenario("b", res={"sub_calls": 200, "code": False})["managed"]["spent_micro"]
        self.assertGreaterEqual(without, with_code)


class RouterConsistency(unittest.TestCase):
    """planner 의 자원 선택이 실제 hq_core.Router 와 같은 결론인지 대조 (기존 설계 재사용 증명)."""

    @classmethod
    def setUpClass(cls):
        import test_hq_router as T
        cls.T = T

    def setUp(self):
        T = self.T

        class B(T.Base):
            def runTest(self):
                pass
        self.b = B()
        self.b.setUp()
        self.addCleanup(self.b.doCleanups)

    def mirror(self, calls_left=None):
        rows = {r["id"]: r for r in self.b.q.db.execute("SELECT * FROM resources")}
        out = []
        for id, row in rows.items():
            out.append({"id": id, "kind": row["kind"], "caps": json.loads(row["capabilities"]), "quality": row["quality"],
                        "max_risk": row["max_risk"], "data_max": row["data_max"], "cost_per_call": row["cost_per_call"],
                        "calls_per_window": row["calls_per_window"], "approved": bool(row["approved"]),
                        "calls_left": (calls_left or {}).get(id, row["calls_per_window"]), "reset_at": NOW + 60})
        return out

    def ptask(self, t):
        caps = {"summarize": ["text"], "tally": ["arith"]}[t["kind"]]
        base = {"summarize": 2, "tally": 1}[t["kind"]]
        return task("x", kind=t["kind"], caps=caps, calls=base * t["difficulty"], quality=t["quality"], risk=t["risk"],
                    sens=t["sensitivity"], det=(t["kind"] == "tally"), value=50)

    def test_same_choice_across_task_matrix(self):
        T = self.T
        for kind in ("summarize", "tally"):
            for q in (2, 3, 4, 5):
                for risk in (1, 2, 3):
                    for sens in (0, 1, 2):
                        for diff in (1, 3):
                            t = T.task(kind=kind, difficulty=diff, risk=risk, quality=q, sensitivity=sens)
                            try:
                                rid = self.b.q.select(self.b.c.wall, t)[0]["id"]
                            except PermissionError:
                                rid = None
                            r = P([self.ptask(t)], self.mirror(), planner.budget_state(0), now=NOW,
                                             allow_approved=("x",))
                            item = r["items"][0]
                            got = item.get("resource") if item["status"] != "DENIED" else None
                            self.assertEqual(got, rid, (kind, q, risk, sens, diff))

    def test_window_exhaustion_matches_paid_fallback_flag(self):
        T, b = self.T, self.b
        b.resource("sub", kind="subscription", caps=["text", "arith"], quality=3, risk=2, data=1, cost=0, calls=2)
        job, _ = b.req("a")
        self.assertEqual(b.q.claim(b.w)[0], job)  # 창 2회 다 씀
        t = T.task()
        _, _, _, trace = b.q.select(b.c.wall, t)
        self.assertEqual((trace["chosen"], trace["paid_fallback"]), ("api", True))
        r = P([self.ptask(t)], self.mirror({"sub": 0}), planner.budget_state(0), now=NOW)
        self.assertEqual((r["items"][0]["resource"], r["items"][0]["status"]), ("api", "NEEDS_APPROVAL"))

    def test_new_model_is_one_row_no_code_change(self):
        """신규 AI 추가·교체 가능성: 자원 한 줄 추가로 선택이 바뀌고, 승인 전에는 안 쓰인다."""
        rs = [res("sub", caps=("text",)), res("api", "api", caps=("text",), quality=5, cost=50_000, left=100)]
        before = P([task("a", quality=5)], rs, planner.budget_state(0), now=NOW)["items"][0]["resource"]
        new = res("gpt-x", "api", caps=("text",), quality=5, cost=10_000, approved=False)
        self.assertEqual(P([task("a", quality=5)], rs + [new], planner.budget_state(0), now=NOW)["items"][0]["resource"], before)
        new["approved"] = True
        self.assertEqual(P([task("a", quality=5)], rs + [new], planner.budget_state(0), now=NOW)["items"][0]["resource"], "gpt-x")
        rs[1]["approved"] = False   # 기존 모델 빠져도 계속 동작
        self.assertEqual(P([task("a", quality=5)], rs + [new], planner.budget_state(0), now=NOW)["items"][0]["resource"], "gpt-x")


if __name__ == "__main__":
    unittest.main()


class UnitIds(unittest.TestCase):
    """같은 부서 비용이 다른 키로 갈라지지 않게: 명부 id · 엔진 unit_key · 저장소→부서가 한 갈래."""

    @classmethod
    def setUpClass(cls):
        from dashboard import registry as R
        cls.reg = R.load()
        cls.units = R.units(cls.reg)
        cls.ids = {u["id"] for u in cls.units}

    def test_analyze_and_sim_use_registry_ids_and_engine_key_is_one_to_one(self):
        from hq_core.connect import unit_key
        from hq_resource import analyze, ids
        for _rel, project, _c in analyze.LEDGERS:
            self.assertIn(project, self.ids)
        r = sim.managed([{"id": "x", "project": "securities.chart", "kind": "write", "caps": ["text"],
                          "quality": 1, "risk": 1, "sensitivity": 0, "calls": 1, "value": 1}], [], 0)
        self.assertIsInstance(r, dict)
        keys = {unit_key(i) for i in self.ids}
        self.assertEqual(len(keys), len(self.ids))
        self.assertEqual(unit_key("securities.chart"), "securities_chart")
        self.assertEqual(ids.canonical("chart", self.ids), "securities.chart")
        self.assertEqual(ids.canonical("sec", self.ids), "securities")
        with self.assertRaises(ValueError):
            ids.canonical("secu", self.ids)

    def test_repo_to_unit_matches_registry_and_rejects_split_repo(self):
        from hq_resource import ids
        m = ids.repo_to_unit(self.units)
        self.assertEqual(m["chart-ai"], "securities.chart")
        self.assertEqual(m["ai-securities-engine"], "securities")
        with self.assertRaises(ValueError):
            ids.repo_to_unit([{"id": "a", "repos": [{"name": "r"}]}, {"id": "b", "repos": [{"name": "r"}]}])
