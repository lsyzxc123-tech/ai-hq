"""Phase 6 통합 재무·사업 관리 (합성 장부). 필수 검증: 합계·기간 경계·중복과 정정·권한별 노출 + 대조."""
import calendar
import unittest

from hq_core.finance import (CONTRACT, Ledger, aggregate, business_summary, hub_settlements, period_of,
                             reconcile, scope_of, validate_entry)

HQ = {"id": "owner", "kind": "human", "unit": "hq"}
LEAD = {"id": "lead", "kind": "human", "unit": "securities"}
BOT = {"id": "bot", "kind": "ai", "unit": "securities"}

NOV_END = calendar.timegm((2026, 11, 30, 23, 59, 59)) * 1000 + 999   # 11월 마지막 ms (UTC)
DEC_START = NOV_END + 1


def entry(eid, unit="securities", at=NOV_END - 10_000, amount=100, category="model_api", source="unit_report",
          ref=None, corrects=None, approved_by=None, note=""):
    return {"contract": CONTRACT, "entry_id": eid, "unit": unit, "at": at, "category": category, "amount": amount,
            "source": source, "ref": ref if ref is not None else "ref-" + eid, "corrects": corrects, "approved_by": approved_by, "note": note}


def report(unit, run_id, at, state="정상", cost=0.0):
    return {"contract": "hq.report.v1", "unit": unit, "run_id": run_id, "at": at, "state": state, "done": "d",
            "todo": "t", "blocked": "", "cost_usd": cost, "evidence": ["ai-hq#1"]}


class Contract(unittest.TestCase):
    def test_valid_and_invalid(self):
        self.assertEqual(validate_entry(entry("a")), [])
        bad = [entry("a", category="lunch"), entry("a", amount=-1), entry("a", amount=1.5),
               entry("a", source="guess"), entry("a", corrects="b"), entry("a", source="manual"),
               entry("a", note="x\n"), entry("a", unit="bad unit"), {**entry("a"), "extra": 1}]
        for e in bad:
            self.assertTrue(validate_entry(e), e)
        self.assertEqual(validate_entry(entry("a", amount=None)), [])   # 모름 = null, 0 아님

    def test_period_boundary_is_hub_budget_month(self):
        self.assertEqual(period_of(NOV_END), "2026-11")
        self.assertEqual(period_of(DEC_START), "2026-12")


class Totals(unittest.TestCase):
    def setUp(self):
        self.l = Ledger(approvers={"owner"})
        self.l.add(entry("a", amount=100))
        self.l.add(entry("b", amount=250, category="subscription"))
        self.l.add(entry("c", amount=None))
        self.l.add(entry("d", amount=40, at=DEC_START))                 # 12월
        self.l.add(entry("e", unit="media", amount=7))

    def test_totals_trace_and_unknown(self):
        agg = aggregate(self.l, "2026-11", HQ)
        self.assertEqual(agg["known_total"], 357)
        self.assertEqual(agg["unknown_entries"], 1)
        self.assertFalse(agg["complete"])
        api = [r for r in agg["rows"] if r["unit"] == "securities" and r["category"] == "model_api"][0]
        self.assertEqual((api["known"], api["unknown"], api["entries"]), (100, 1, ["a", "c"]))
        self.assertEqual(aggregate(self.l, "2026-12", HQ)["known_total"], 40)

    def test_duplicate_and_conflict(self):
        self.assertEqual(self.l.add(entry("a", amount=100)), "duplicate")
        self.assertEqual(self.l.add(entry("a", amount=101)), "refused")
        self.assertEqual(self.l.review[-1]["kind"], "conflict")
        self.assertEqual(aggregate(self.l, "2026-11", HQ)["known_total"], 357)

    def test_correction_replaces_and_keeps_trail(self):
        self.assertEqual(self.l.add(entry("a2", amount=90, corrects="a", approved_by="owner", source="manual")),
                         "stored")
        self.assertEqual(aggregate(self.l, "2026-11", HQ)["known_total"], 347)
        self.assertIn("a", self.l.entries)                               # 지우지 않음
        self.assertEqual(self.l.trail("a"), ["a", "a2"])
        self.assertEqual(self.l.add(entry("a3", amount=80, corrects="a", approved_by="owner")), "refused")
        self.assertEqual(self.l.add(entry("a3", amount=80, corrects="a2", approved_by="owner")), "stored")
        self.assertEqual(self.l.trail("a2"), ["a", "a2", "a3"])

    def test_correction_rules(self):
        self.assertEqual(self.l.add(entry("x", amount=1, corrects="a", approved_by="lead")), "refused")  # HQ 승인자 아님
        self.assertEqual(self.l.add(entry("y", unit="media", amount=1, corrects="a", approved_by="owner")), "refused")
        self.assertEqual(self.l.add(entry("z", amount=1, corrects="nope", approved_by="owner")), "refused")
        self.assertEqual([r["kind"] for r in self.l.review], ["approval", "correction", "correction"])

    def test_correction_can_move_period(self):
        self.l.add(entry("d2", amount=40, at=NOV_END, corrects="d", approved_by="owner"))
        self.assertEqual(aggregate(self.l, "2026-12", HQ)["known_total"], 0)
        self.assertEqual(aggregate(self.l, "2026-11", HQ)["known_total"], 397)

    def test_exposure_by_role(self):
        self.assertEqual(scope_of(HQ), "hq")
        self.assertEqual(scope_of(LEAD), "unit")
        self.assertIsNone(scope_of(BOT))
        lead = aggregate(self.l, "2026-11", LEAD)
        self.assertEqual({r["unit"] for r in lead["rows"]}, {"securities"})
        self.assertEqual(lead["known_total"], 350)
        self.assertRaises(PermissionError, aggregate, self.l, "2026-11", BOT)
        self.assertRaises(PermissionError, reconcile, self.l, [], "2026-11", LEAD)


class InvoiceScope(unittest.TestCase):
    def test_hub_overlap_vs_independent_invoice(self):
        """Hub 정산과 겹치는 청구서는 근거로만, Hub 밖 독립 비용 청구서는 합계에 (과소 집계 방지, 사용자 12-07)."""
        l = Ledger()
        l.add(entry("h", amount=20, source="hub_settlement", ref="job:1:1"))
        l.add(entry("i1", amount=20, source="vendor_invoice", ref="inv-api"))
        l.add(entry("i2", amount=9, category="subscription", source="vendor_invoice", ref="inv-sub"))
        agg = aggregate(l, "2026-11", HQ)
        self.assertEqual(agg["known_total"], 29)
        self.assertEqual(agg["invoiced"]["model_api"]["entries"], ["i1"])
        self.assertNotIn("subscription", agg["invoiced"])


class Reconcile(unittest.TestCase):
    def test_mismatches_are_review_items(self):
        l = Ledger(approvers={"owner"})
        l.add(entry("h1", amount=20, source="hub_settlement", ref="job:1:1"))
        l.add(entry("h2", amount=30, source="hub_settlement", ref="job:2:1"))
        l.add(entry("h9", amount=5, source="hub_settlement", ref="job:9:1"))
        l.add(entry("h4", amount=None, source="hub_settlement", ref="job:4:1"))
        l.add(entry("inv", amount=60, source="vendor_invoice", ref="invoice-11"))
        l.add(entry("h5", unit="media", amount=10, source="hub_settlement", ref="job:7:1"))
        l.add(entry("h6", amount=10, source="hub_settlement", ref="job:7:1"))
        hub = [{"job": 1, "generation": 1, "unit": "securities", "period": "2026-11", "amount": 50, "actual": 20, "state": "settled"},
               {"job": 2, "generation": 1, "unit": "securities", "period": "2026-11", "amount": 50, "actual": 35, "state": "settled"},
               {"job": 3, "generation": 1, "unit": "media", "period": "2026-11", "amount": 50, "actual": 10, "state": "settled"},
               {"job": 4, "generation": 1, "unit": "securities", "period": "2026-11", "amount": 50, "actual": 3, "state": "settled"},
               {"job": 5, "generation": 1, "unit": "media", "period": "2026-11", "amount": 50, "actual": None, "state": "unknown"},
               {"job": 6, "generation": 1, "unit": "media", "period": "2026-11", "amount": 50, "actual": None, "state": "reserved"},
               {"job": 7, "generation": 1, "unit": "media", "period": "2026-11", "amount": 50, "actual": 10, "state": "settled"}]
        kinds = sorted(r["kind"] for r in reconcile(l, hub, "2026-11", HQ))
        self.assertEqual(kinds, ["amount_mismatch", "duplicate_line", "hub_cost_unknown", "invoice_unknown",
                                 "ledger_cost_unknown", "missing_in_hub", "missing_in_ledger", "possible_duplicate"])
        self.assertRaises(PermissionError, reconcile, l, hub, "2026-11", BOT)

    def test_unit_mismatch(self):
        l = Ledger()
        l.add(entry("h1", unit="media", amount=20, source="hub_settlement", ref="job:1:1"))
        l.add(entry("inv", amount=20, source="vendor_invoice", ref="i"))
        hub = [{"job": 1, "generation": 1, "unit": "securities", "period": "2026-11", "amount": 50, "actual": 20, "state": "settled"}]
        self.assertEqual([r["kind"] for r in reconcile(l, hub, "2026-11", HQ)], ["unit_mismatch"])

    def test_clean_month_has_no_items(self):
        l = Ledger()
        l.add(entry("h1", amount=20, source="hub_settlement", ref="job:1:1"))
        l.add(entry("inv", amount=20, source="vendor_invoice", ref="invoice-11"))
        hub = [{"job": 1, "generation": 1, "unit": "securities", "period": "2026-11", "amount": 50, "actual": 20, "state": "settled"}]
        self.assertEqual(reconcile(l, hub, "2026-11", HQ), [])
        l.add(entry("inv2", amount=1, source="vendor_invoice", ref="invoice-11b"))
        self.assertEqual([r["kind"] for r in reconcile(l, hub, "2026-11", HQ)], ["invoice_mismatch"])


class Business(unittest.TestCase):
    def test_summary_flags_missing_and_unknown(self):
        l = Ledger()
        l.add(entry("a", amount=10))
        l.add(entry("m", unit="media", amount=None))
        reps = [report("securities", "r1", NOV_END - 5), report("securities", "r2", NOV_END - 1, state="막힘"),
                report("securities", "r0", DEC_START)]
        rows = business_summary(reps, l, "2026-11", HQ, ["securities", "media", "oci"])
        by = {r["unit"]: r for r in rows}
        self.assertEqual(by["securities"]["report"], "r2")
        self.assertEqual(by["securities"]["flags"], ["blocked"])
        self.assertEqual(by["media"]["flags"], ["no report this period", "cost unknown"])
        self.assertEqual(by["oci"]["flags"], ["no report this period", "no cost entries"])
        self.assertIsNone(by["oci"]["known_cost"])                       # 비용 줄 없음 ≠ 0
        self.assertIsNone(by["oci"]["state"])                            # 모름을 정상으로 안 보임
        self.assertEqual([r["unit"] for r in business_summary(reps, l, "2026-11", LEAD, ["securities", "media"])],
                         ["securities"])
        self.assertRaises(PermissionError, business_summary, reps, l, "2026-11", BOT, [])


from test_hq_connect import HubBase  # noqa: E402
from test_hq_router import AI, PERIOD  # noqa: E402


class HubReadOnly(HubBase):
    def test_reconciles_against_real_hub_settlements(self):
        job, _ = self.req_unit("securities", "k1", AI)
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 1, cost=0, calls=2)
        before = self.q.db.total_changes
        rows = [r for r in hub_settlements(self.q, PERIOD) if r["job"] == job]
        self.assertEqual(self.q.db.total_changes, before)                # 읽기만
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["state"], r["period"]), ("settled", period_of(self.c.wall)))
        l = Ledger()
        l.add(entry("h", amount=r["actual"], source="hub_settlement", ref="job:%d:%d" % (job, r["generation"]),
                    at=self.c.wall))
        self.assertEqual([x["kind"] for x in reconcile(l, rows, period_of(self.c.wall), HQ)], ["missing_invoice"])
        l.add(entry("inv", amount=r["actual"], source="vendor_invoice", ref="invoice", at=self.c.wall))
        self.assertEqual(reconcile(l, rows, period_of(self.c.wall), HQ), [])

if __name__ == "__main__":
    unittest.main()
