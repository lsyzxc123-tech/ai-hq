"""전사 성과·재무·감사 통합 시험 (합성, 읽기 전용). hq_unify/ 대상."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

from hq_unify import catalog, facts, integrity, prices, view  # noqa: E402

NOW = facts.epoch("2026-12-15T12:00:00Z")
R2U = {"price-tag-atlas": "pta", "chart-ai": "securities.chart", "ai-securities": "securities"}
UNITS = {"pta", "securities", "securities.chart"}


def rollup(**kw):
    d = {"generated_at": "2026-12-15T11:00:00Z", "month": "2026-12",
         "by_repo": [{"repo": "price-tag-atlas", "usd": 10.0}, {"repo": "chart-ai", "usd": 0.5}], "unknown_by_repo": {}}
    d.update(kw)
    return d


def costs_rows(**over):
    rows = [{"month": "2026-12", "repo": "price-tag-atlas", "cost_usd": 10.0, "records": 5, "unknown_records": 0},
            {"month": "2026-12", "repo": "chart-ai", "cost_usd": 0.5, "records": 3, "unknown_records": 0}]
    for r in rows:
        r.update(over.get(r["repo"], {}))
    return rows


def rec(fs):
    return integrity.reconcile(fs, NOW, UNITS)


def status_of(r, metric, subject):
    return next(x["status"] for x in r["rows"] if x["metric"] == metric and x["subject"] == subject)


class Facts(unittest.TestCase):
    def test_fact_rejects_unknown_metric_and_bad_values(self):
        with self.assertRaises(ValueError):
            facts.fact("nope", "hq", None, 1, "x")
        for bad in ("1", float("nan"), float("inf"), [1]):
            with self.assertRaises(ValueError):
                facts.fact("cost_usd", "pta", "2026-12", bad, "cost_rollup")
        self.assertIsNone(facts.fact("cost_usd", "pta", "2026-12", None, "cost_rollup")["value"])

    def test_epoch(self):
        self.assertEqual(facts.epoch("1970-01-01T00:01Z"), 60)
        for bad in (None, "x", "2026-12-15", 5):
            self.assertIsNone(facts.epoch(bad))

    def test_repos_in_two_units_rejected(self):
        with self.assertRaises(ValueError):
            facts.repo_to_unit([{"id": "a", "repos": [{"name": "r"}]}, {"id": "b", "repos": [{"name": "r"}]}])

    def test_cost_rollup_unknown_zero_is_explicit_authority_value(self):
        fs = facts.from_cost_rollup(rollup(), R2U)
        self.assertIn(("cost_unknown_records", "pta", 0), [(f["metric"], f["subject"], f["value"]) for f in fs])

    def test_multi_repo_unit_sums(self):
        d = rollup(by_repo=[{"repo": "chart-ai", "usd": 1.0}, {"repo": "chart-ai", "usd": 2.0}])
        self.assertEqual(next(f["value"] for f in facts.from_cost_rollup(d, R2U) if f["metric"] == "cost_usd"), 3.0)

    def test_unlisted_repo_becomes_question_subject(self):
        f = facts.from_cost_rollup(rollup(by_repo=[{"repo": "mystery", "usd": 1}]), R2U)[0]
        self.assertEqual(f["subject"], "?mystery")

    def test_console_picks_latest_and_marks_derived(self):
        e = [{"at": "2026-12-10T00:31:00Z", "month": "2026-12", "spend_usd": 19.44},
             {"at": "2026-12-11T02:54:00Z", "month": "2026-12", "spend_usd": 20.31, "spend_basis": "derived"}]
        f = facts.from_console(e)[0]
        self.assertEqual((f["value"], f["kind"]), (20.31, "derived"))
        self.assertIsNone(facts.from_console([])[0]["value"])

    def test_actions_usage_list_form_and_unreadable_time_is_stale_not_current(self):
        d = [{"month": "2026-11", "by_repo": [{"repo": "ai-securities", "minutes": 5}]},
             {"month": "2026-12", "by_repo": [{"repo": "ai-securities", "minutes": 7, "measured_kst": "garbage"}]}]
        fs = facts.from_actions_usage(d, R2U)
        self.assertEqual([f["value"] for f in fs], [7])
        self.assertEqual(rec(fs)["rows"][0]["status"], "STALE")

    def test_flow_report_cost_is_kept_apart_from_ledger_cost(self):
        rep = {"schema": "flow/v1", "order_id": "o1", "counts": {"FAILED": 1, "BLOCKED": 2}, "cost_micro": 1_500_000, "audit_ok": True}
        fs = facts.from_flow_report(rep)
        self.assertEqual({f["metric"] for f in fs}, {"flow_failed", "flow_cost_usd", "flow_audit_ok"})
        self.assertEqual(next(f["value"] for f in fs if f["metric"] == "flow_failed"), 3)
        self.assertNotIn("cost_usd", {f["metric"] for f in fs})
        with self.assertRaises(ValueError):
            facts.from_flow_report({"schema": "flow/v2", "order_id": "o"})
        with self.assertRaises(ValueError):
            facts.from_flow_report({"schema": "flow/v1"})

    def test_ci_results_pending_and_none_count_nowhere(self):
        prs = [{"repo": "chart-ai", "ci": "success"}, {"repo": "chart-ai", "ci": "pending"}, {"repo": "chart-ai", "ci": "none"},
               {"repo": "chart-ai", "ci": "failure"}]
        got = {f["metric"]: f["value"] for f in facts.from_ci_results(prs, R2U)}
        self.assertEqual(got, {"verification_pass": 1, "verification_fail": 1})

    def test_status_logs_age_and_no_line_is_unknown(self):
        logs = {"pta": "2026-12-15 20:00 KST | pta | 한 일: x | 남은 일: y | 막힌 점: 없음 | 비용: $0\n", "empty": ""}
        got = {f["subject"]: f["value"] for f in facts.from_status_logs(logs, NOW)}
        self.assertEqual(got["pta"], 3600)  # 20:00 KST = 11:00Z, 지금 12:00Z
        self.assertIsNone(got["empty"])


class Chain(unittest.TestCase):
    def _line(self, rows):
        import ledger
        out, prev = [], ledger.GENESIS
        for i, (kind, ref, state) in enumerate(rows, 1):
            r = {"seq": i, "at": "2026-12-15T11:00:00Z", "kind": kind, "ref": ref, "state": state, "label": "", "note": "",
                 "evidence": "", "key": "k%d" % i, "prev": prev}
            r["hash"] = ledger._digest(prev, r)
            prev = r["hash"]
            out.append(json.dumps(r))
        return "\n".join(out)

    def test_counts_use_last_state_per_ref(self):
        text = self._line([("지시", "a", "RECEIVED"), ("지시", "a", "AWAITING_APPROVAL"), ("지시", "b", "FAILED"), ("지시", "c", "AWAITING_APPROVAL"), ("지시", "c", "COMPLETED")])
        got = {f["metric"]: f["value"] for f in facts.from_work_ledger(text, NOW)}
        self.assertEqual((got["approvals_pending"], got["work_failed"], got["work_chain_ok"]), (1, 1, True))

    def test_broken_chain_makes_counts_unknown_not_zero(self):
        lines = self._line([("지시", "a", "RECEIVED"), ("지시", "b", "FAILED")]).splitlines()
        row = json.loads(lines[0]); row["state"] = "COMPLETED"; lines[0] = json.dumps(row)
        got = {f["metric"]: f["value"] for f in facts.from_work_ledger("\n".join(lines), NOW)}
        self.assertEqual(got["work_chain_ok"], False)
        self.assertIsNone(got["approvals_pending"])
        self.assertIsNone(got["work_failed"])

    def test_empty_ledger_is_ok_with_zero(self):
        got = {f["metric"]: f["value"] for f in facts.from_work_ledger("", NOW)}
        self.assertEqual(got["approvals_pending"], 0)


class Reconcile(unittest.TestCase):
    def both(self, **over):
        return facts.from_cost_rollup(rollup(), R2U) + facts.from_build_costs(costs_rows(**over), R2U, "2026-12")

    def test_two_aggregators_agree_counts_duplicate_source_not_conflict(self):
        r = rec(self.both())
        self.assertEqual(status_of(r, "cost_usd", "pta"), "AGREE")
        self.assertEqual(r["review"], [])
        self.assertGreater(r["duplicate_sources"], 0)

    def test_difference_beyond_tolerance_is_conflict_and_authority_wins(self):
        r = rec(self.both(**{"chart-ai": {"cost_usd": 0.6}}))
        row = next(x for x in r["rows"] if x["metric"] == "cost_usd" and x["subject"] == "securities.chart")
        self.assertEqual((row["status"], row["value"], row["source"]), ("CONFLICT", 0.5, "cost_rollup"))
        self.assertEqual(r["review"][0]["copy_value"], 0.6)

    def test_tolerance_edge(self):
        tol = catalog.METRICS["cost_usd"]["tol"]
        self.assertEqual(status_of(rec(self.both(**{"chart-ai": {"cost_usd": 0.5 + tol}})), "cost_usd", "securities.chart"), "AGREE")
        self.assertEqual(status_of(rec(self.both(**{"chart-ai": {"cost_usd": 0.5 + tol * 3}})), "cost_usd", "securities.chart"), "CONFLICT")

    def test_copy_only_is_not_promoted_to_value(self):
        r = rec(facts.from_build_costs(costs_rows(), R2U, "2026-12"))
        row = next(x for x in r["rows"] if x["metric"] == "cost_usd" and x["subject"] == "pta")
        self.assertEqual((row["status"], row["value"]), ("COPY_ONLY", None))
        self.assertEqual(row["fallback"][0]["value"], 10.0)

    def test_authority_unknown_with_copy_number_stays_unknown(self):
        fs = [facts.fact("cost_usd", "pta", "2026-12", None, "cost_rollup", NOW),
              facts.fact("cost_usd", "pta", "2026-12", 5.0, "dashboard_build", NOW)]
        r = rec(fs)
        self.assertEqual((r["rows"][0]["status"], r["rows"][0]["value"]), ("AUTH_UNKNOWN", None))

    def test_copy_unknown_vs_authority_number_is_conflict(self):
        fs = [facts.fact("cost_usd", "pta", "2026-12", 5.0, "cost_rollup", NOW),
              facts.fact("cost_usd", "pta", "2026-12", None, "dashboard_build", NOW)]
        self.assertEqual(rec(fs)["rows"][0]["status"], "CONFLICT")

    def test_stale_and_boundary(self):
        age = catalog.METRICS["cost_usd"]["max_age_s"]
        old = facts.fact("cost_usd", "pta", "2026-12", 1.0, "cost_rollup", NOW - age)
        older = facts.fact("cost_usd", "pta", "2026-12", 1.0, "cost_rollup", NOW - age - 1)
        self.assertEqual(rec([old])["rows"][0]["status"], "OK")
        self.assertEqual(rec([older])["rows"][0]["status"], "STALE")

    def test_unknown_source_and_subject_rejected(self):
        fs = [facts.fact("cost_usd", "pta", "2026-12", 1.0, "random_script", NOW),
              facts.fact("cost_usd", "ghost", "2026-12", 1.0, "cost_rollup", NOW),
              facts.fact("cost_usd", "?repo", "2026-12", 1.0, "cost_rollup", NOW)]
        r = rec(fs)
        kinds = {x["kind"] for x in r["review"]}
        self.assertEqual(kinds, {"BAD_SOURCE", "UNKNOWN_SUBJECT"})
        self.assertEqual(r["counts"], {"UNKNOWN_SUBJECT": 2})

    def test_authority_two_values_flagged(self):
        fs = [facts.fact("cost_usd", "pta", "2026-12", 1.0, "cost_rollup", NOW - 10),
              facts.fact("cost_usd", "pta", "2026-12", 2.0, "cost_rollup", NOW)]
        r = rec(fs)
        self.assertEqual(r["rows"][0]["value"], 2.0)
        self.assertEqual(r["review"][0]["kind"], "AUTH_SELF_CONFLICT")

    def test_input_not_mutated_and_order_independent(self):
        fs = self.both()
        before = json.dumps(fs, sort_keys=True)
        a = rec(fs)
        b = rec(list(reversed(fs)))
        self.assertEqual(json.dumps(fs, sort_keys=True), before)
        self.assertEqual(a["rows"], b["rows"])

    def test_roadmap_items_are_not_compared_to_stage_count(self):
        # 단위가 다른 사본(항목 수 vs 단계 수)은 CONFLICT 가 아니라 별도 표시여야 함: ref 로 구분하는 어댑터 규칙 확인
        f = facts.from_roadmap_md("- [x] a\n- [x] b\n- [ ] c\n")[0]
        self.assertIn("not stages", f["ref"])


class View(unittest.TestCase):
    def test_total_is_partial_when_any_unit_untrusted(self):
        fs = facts.from_cost_rollup(rollup(), R2U)
        fs.append(facts.fact("cost_usd", "securities", "2026-12", None, "cost_rollup", NOW))
        t = view.total(rec(fs), "cost_usd")
        self.assertEqual((t["value"], t["partial"], t["counted"]), (10.5, True, 2))
        self.assertEqual(t["missing"][0]["subject"], "securities")

    def test_stale_and_conflict_excluded_from_total(self):
        fs = [facts.fact("cost_usd", "pta", "2026-12", 5.0, "cost_rollup", 1)]
        t = view.total(rec(fs), "cost_usd")
        self.assertEqual((t["value"], t["partial"]), (0, True))

    def test_bool_never_summed(self):
        fs = [facts.fact("work_chain_ok", "hq", None, True, "work_ledger", NOW)]
        self.assertEqual(view.total(rec(fs), "work_chain_ok")["value"], 0)

    def test_dashboard_ready_blocks_on_broken_chain_and_conflict(self):
        r = rec([facts.fact("work_chain_ok", "hq", None, False, "work_ledger", NOW)])
        self.assertFalse(view.dashboard_ready(r)["ready"])
        r = rec(Reconcile().both(**{"chart-ai": {"cost_usd": 9}}))
        self.assertIn("1 conflicts", view.dashboard_ready(r)["reasons"])
        self.assertTrue(view.dashboard_ready(rec(Reconcile().both()))["ready"])

    def test_unit_view_has_hq_once_and_lists_unregistered(self):
        r = rec([facts.fact("stages_done", "hq", None, 3, "stages_json", NOW), facts.fact("cost_usd", "ghost", "2026-12", 1, "cost_rollup", NOW)])
        rows, extra = view.unit_view(r, [{"id": "hq", "name": "본사"}, {"id": "pta"}])
        self.assertEqual([x["id"] for x in rows], ["hq"])
        self.assertEqual(extra, ["ghost"])


class Prices(unittest.TestCase):
    T = {"claude-haiku-5-5": (0.1, 0.5), "claude-sonnet-5-5": (2.0, 10.0)}

    def test_classify(self):
        src = 'P = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (3.0, 15.0), "claude-x-1": (1, 1)}\nPRICE_IN, PRICE_OUT = 0.10, 0.50\nMODEL, PRICE_IN, PRICE_OUT = "claude-sonnet-5-5", 2.0, 10.0\nBP = {"claude-haiku-5-5": (0.05, 0.25)}\nIN_PRICE_IN, IN_PRICE_OUT = 7.0, 7.0\n'
        got = [(f["model"], f["status"]) for f in prices.scan_text(src, self.T)]
        self.assertEqual(got, [("claude-haiku-5-5", "SAME"), ("claude-sonnet-5-5", "DRIFT"), ("claude-x-1", "UNKNOWN_MODEL"),
                               (None, "SAME_ANON"), (None, "SAME_ANON"), ("claude-haiku-5-5", "BATCH_HALF"), (None, "DRIFT")])

    def test_scan_tree_skips_tests_and_reads_only(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "tests").mkdir()
            (Path(d) / "tests" / "a.py").write_text('P={"claude-haiku-5-5": (9, 9)}')
            (Path(d) / "m.py").write_text('P={"claude-haiku-5-5": (0.1, 0.5)}')
            f = prices.scan_tree(d, self.T)
            self.assertEqual([x["file"] for x in f], ["m.py"])

    def test_real_registry_matches_costgate_table_for_shared_models(self):
        import registry
        from hq_cost.costgate import PRICES_MICRO
        t = prices.ssot(registry.model_prices(registry.load()))
        d = prices.micro_table_drift(PRICES_MICRO, t)
        self.assertEqual(d["drift"], [], "명부 단가와 비용 게이트 단가가 어긋남")
        self.assertGreaterEqual(d["compared"], 3)
        self.assertEqual(d["only_registry"], [])

    def test_micro_drift_detected(self):
        d = prices.micro_table_drift({"claude-haiku-5-5": (200_000, 500_000)}, self.T)
        self.assertEqual(len(d["drift"]), 1)

    def test_repo_code_copies_in_this_repo_have_no_drift(self):
        import registry
        t = prices.ssot(registry.model_prices(registry.load()))
        bad = [f for f in prices.scan_tree(HQ, t) if f["status"] in ("DRIFT", "UNKNOWN_MODEL")]
        self.assertEqual(bad, [])


class RealRegistryAdapters(unittest.TestCase):
    def test_every_real_repo_maps_to_a_registry_unit(self):
        import registry
        reg = registry.load()
        ids = {u["id"] for u in registry.units(reg)}
        for r in registry.repos(reg):
            self.assertIn(r["unit"], ids)

    def test_real_stages_json_reads(self):
        d = json.loads((HQ / "registry" / "stages.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(facts.from_stages(d)[0]["value"], 1)


if __name__ == "__main__":
    unittest.main()
