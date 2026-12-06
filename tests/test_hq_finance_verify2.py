"""Phase 6 독립 검증 2차 (12-07) 재현 → 회귀 시험 (결함 10개).
Phase 6 independent verification round 2. Each test FAILS while the finding exists."""
import copy
import unittest

from hq_core.finance import Ledger, aggregate, business_summary, reconcile, to_json
from test_hq_finance import HQ, LEAD, NOV_END, entry, report

A = frozenset({"owner"})


class Round2(unittest.TestCase):
    def test_G1_invoice_plus_hub_line_double_counted_in_totals(self):
        # reconcile treats the invoice and the hub line as the SAME spend; aggregate adds both.
        l = Ledger()
        l.add(entry("h1", amount=20, source="hub_settlement", ref="job:1:1"))
        l.add(entry("i1", unit="hq", amount=20, source="vendor_invoice", ref="inv-1"))
        hub = [{"job": 1, "generation": 1, "unit": "securities", "period": "2026-11", "amount": 50,
                "actual": 20, "state": "settled"}]
        self.assertEqual(reconcile(l, hub, "2026-11", HQ), [])   # fully reconciled: one spend of 20
        agg = aggregate(l, "2026-11", HQ)
        self.assertFalse(agg["known_total"] == 40 and agg["complete"], "20 of spend reported as 40, complete")

    def test_G2_non_hub_category_invoice_always_mismatch(self):
        l = Ledger()
        l.add(entry("s1", unit="hq", category="subscription", amount=30, source="vendor_invoice", ref="inv-s"))
        kinds = [r["kind"] for r in reconcile(l, [], "2026-11", HQ)]
        self.assertNotIn("invoice_mismatch", kinds, "subscription invoice compared against hub spend of 0")

    def test_G3_same_hub_job_under_two_units_not_flagged_in_aggregate(self):
        l = Ledger()
        l.add(entry("h1", unit="securities", amount=20, source="hub_settlement", ref="job:1:1"))
        l.add(entry("h2", unit="chart", amount=20, source="hub_settlement", ref="job:1:1"))
        self.assertFalse(aggregate(l, "2026-11", HQ)["complete"], "job counted twice, aggregate complete")

    def test_G4_ref_variant_not_flagged(self):
        l = Ledger()
        l.add(entry("a", amount=100, ref="INV-1"))
        l.add(entry("b", amount=100, ref="inv-1 "))
        self.assertTrue(any(r["kind"] == "possible_duplicate" for r in l.review))

    def test_G5_stale_possible_duplicate_against_replaced_entry(self):
        l = Ledger(approvers=A)
        l.add(entry("a", ref="r1"))
        l.add(entry("a2", ref="r2", corrects="a", approved_by="owner"))   # a's ref moved to r2
        l.add(entry("b", ref="r1"))                                       # r1 is free again
        self.assertEqual([r for r in l.review if r["kind"] == "possible_duplicate"], [],
                         "flagged as duplicate of a replaced entry")

    def test_G6_refused_input_hidden_from_current_month_review(self):
        l = Ledger(approvers=A)
        l.add(entry("x", source="manual", approved_by="mallory", at=0))   # refused, dated 1970
        self.assertTrue(any(r["kind"] == "approval" for r in reconcile(l, [], "2026-11", HQ)),
                        "refused approval attempt invisible unless HQ reviews 1970-01")

    def test_G7_append_only_bypass_via_entries_dict(self):
        l = Ledger()
        l.add(entry("a", amount=100))
        l.entries["a"] = {**l.entries["a"], "amount": 0}   # 사본만 바뀜
        l.review.append({"kind": "x"})
        self.assertEqual(l.entry("a")["amount"], 100)
        self.assertEqual(l.review, [])

    def test_G8_entries_not_serialisable_or_copyable(self):
        l = Ledger()
        l.add(entry("a"))
        to_json(dict(l.entries))   # raises TypeError: mappingproxy not JSON serializable
        copy.deepcopy(l)

    def test_G9_unit_cost_dropped_when_unit_not_listed(self):
        l = Ledger()
        l.add(entry("a", unit="chart", amount=100))
        rows = business_summary([], l, "2026-11", HQ, ["securities"])
        self.assertTrue(any("chart" in str(r) for r in rows), "cost of unlisted unit silently dropped")

    def test_G10_invalid_report_from_other_period_flags_this_period(self):
        bad = {**report("securities", "old", NOV_END - 40 * 86400_000), "state": "??"}
        l = Ledger()
        l.add(entry("a"))
        rows = business_summary([bad, report("securities", "r1", NOV_END - 5)], l, "2026-11", LEAD,
                                ["securities"])
        self.assertNotIn("invalid report ignored", rows[0]["flags"])


if __name__ == "__main__":
    unittest.main()
