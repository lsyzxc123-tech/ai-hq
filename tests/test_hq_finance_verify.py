"""Phase 6 독립 검증 1차 (12-07) 재현 → 회귀 시험 (결함 8개).
Adversarial repros for hq_core/finance.py. Each test FAILS while the finding exists."""
import unittest

from hq_core.finance import Ledger, aggregate, business_summary, reconcile
from test_hq_finance import HQ, BOT, NOV_END, entry, report


class Findings(unittest.TestCase):
    def test_F1_same_content_new_id_double_counted_is_flagged(self):
        l = Ledger()
        l.add(entry("a", amount=100, source="unit_report", ref="rep-1"))
        l.add(entry("a-dup", amount=100, source="unit_report", ref="rep-1"))   # same body, new id
        items = reconcile(l, [], "2026-11", HQ)
        self.assertTrue(items, "silent double count: aggregate=%d, no review item"
                        % aggregate(l, "2026-11", HQ)["known_total"])

    def test_F1b_hub_duplicate_marks_aggregate_incomplete(self):
        l = Ledger()
        l.add(entry("h1", amount=20, source="hub_settlement", ref="job:1:1"))
        l.add(entry("h1b", amount=20, source="hub_settlement", ref="job:1:1"))
        agg = aggregate(l, "2026-11", HQ)
        # reconcile flags duplicate_line but aggregate still reports 40 as complete
        self.assertFalse(agg["known_total"] == 40 and agg["complete"])

    def test_F2_hub_spend_without_any_invoice_is_flagged(self):
        l = Ledger()
        l.add(entry("h1", amount=20, source="hub_settlement", ref="job:1:1"))
        hub = [{"job": 1, "generation": 1, "unit": "securities", "period": "2026-11", "amount": 50,
                "actual": 20, "state": "settled"}]
        self.assertTrue(reconcile(l, hub, "2026-11", HQ), "no vendor invoice for settled spend, no item")

    def test_F3_unit_without_cost_data_is_flagged_not_zero(self):
        l = Ledger()   # no ledger entries for securities at all
        rows = business_summary([report("securities", "r1", NOV_END - 5, cost=12.0)], l, "2026-11", HQ,
                                ["securities"])
        r = rows[0]
        self.assertFalse(r["known_cost"] == 0 and r["flags"] == [],
                         "missing cost shown as 0 with no flag (report says 12.0)")

    def test_F4_empty_month_not_complete(self):
        self.assertFalse(aggregate(Ledger(), "2026-11", HQ)["complete"])

    def test_F5_ai_viewer_refused_even_when_empty(self):
        l = Ledger()
        l.add(entry("a", amount=1, at=NOV_END + 1))   # December only
        self.assertRaises(PermissionError, aggregate, l, "2026-11", BOT)
        self.assertRaises(PermissionError, business_summary, [], l, "2026-11", BOT, [])

    def test_F6_string_approvers_refused(self):
        self.assertRaises(ValueError, Ledger, approvers="owner")

    def test_F7_live_returns_copies(self):
        l = Ledger()
        l.add(entry("a", amount=100))
        l.live()[0]["amount"] = 0
        self.assertEqual(l.entries["a"]["amount"], 100, "append-only ledger mutable via live()")


if __name__ == "__main__":
    unittest.main()
