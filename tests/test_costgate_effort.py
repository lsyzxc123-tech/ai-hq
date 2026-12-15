"""Cost gate and the effort setting (2026-12-15). Synthetic only: no network, $0.

Every PTA call and the venture analyst send output_config={"effort": ...} (survey of 2026-12-15). Before this change the
gate refused the field outright, so connecting those units would have blocked every call. Effort changes how many tokens a
reply spends, never the price per token, and max_tokens still bounds the spend, so effort alone may pass. Every other
output_config key stays refused."""
from __future__ import annotations

import unittest

from hq_cost import costgate as cg
from hq_cost.costgate import CostBlocked
from tests.test_costgate_c16_c20 import B, FakeSdk, client, hi

M = "claude-opus-5-5"


def kw(**extra):
    return dict({"model": M, "max_tokens": 16, "messages": [{"role": "user", "content": "hi"}]}, **extra)


class EffortThroughTheGate(unittest.TestCase):
    def test_effort_alone_passes_and_adds_no_input(self):
        plain = cg.payload_input_bound(kw())
        for level in ("low", "medium", "high", "xhigh", "max"):
            self.assertEqual(cg.payload_input_bound(kw(output_config={"effort": level})), plain, level)

    def test_effort_with_adaptive_thinking_passes(self):
        cg.payload_input_bound(kw(output_config={"effort": "high"}, thinking={"type": "adaptive"}))

    def test_anything_else_in_output_config_is_refused(self):
        bad = [
            {"format": {"type": "json_schema", "schema": {"type": "object"}}},
            {"effort": "high", "format": {"type": "json_schema", "schema": {}}},
            {"effort": "high", "task_budget": {"type": "tokens", "total": 20000}},
            {"effort": "turbo"}, {"effort": None}, {"effort": ["high"]}, {}, "high", None, ["effort"],
        ]
        for n, oc in enumerate(bad):
            with self.assertRaises(CostBlocked, msg=n):
                cg.payload_input_bound(kw(output_config=oc))

    def test_other_billing_fields_stay_refused(self):
        for extra in ({"speed": "fast"}, {"inference_geo": "us"}, {"fallbacks": "default"}, {"thread": {"id": "x"}}):
            with self.assertRaises(CostBlocked, msg=str(extra)):
                cg.payload_input_bound(kw(**extra))


class EffortEndToEnd(B):
    def test_a_pta_shaped_call_is_sent_once_with_its_effort_and_booked(self):
        g, sdk = self.g(), FakeSdk()
        self.call(g, client(sdk), i=200, send=lambda cl: cl.messages.create(
            model=M, max_tokens=100, messages=hi(), thinking={"type": "adaptive"}, output_config={"effort": "low"}))
        self.assertEqual(len(sdk.sent), 1)
        self.assertEqual(sdk.sent[0]["output_config"], {"effort": "low"})
        self.assertEqual(self.state(g, "c1"), "COMMITTED")

    def test_a_format_request_never_reaches_the_sdk(self):
        g, sdk = self.g(), FakeSdk()
        with self.assertRaises(CostBlocked):
            self.call(g, client(sdk), i=200, send=lambda cl: cl.messages.create(
                model=M, max_tokens=100, messages=hi(), output_config={"format": {"type": "json_schema", "schema": {}}}))
        self.assertEqual(sdk.sent, [])


if __name__ == "__main__":
    unittest.main()
