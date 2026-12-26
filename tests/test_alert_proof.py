"""G-P8-ALERT: 새 결과 종류 alert (tools/alert_proof.py) — 기계 확인과 대표 서명 분리, 다른 증거 불변."""
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import alert_proof  # noqa: E402
import gates  # noqa: E402
from test_hq_c2_gates import FP, NEVER, REAL, gate  # noqa: E402

ENVS = {"github-actions-hq": {"fingerprint": FP}}


def run(i, hours, event="schedule", concl="success", actor="owner1"):
    t = "2026-12-26T%02d:31:00Z" % hours if hours < 24 else "2026-12-27T00:31:00Z"
    return {"id": i, "event": event, "status": "completed", "conclusion": concl, "created_at": t, "actor": {"login": actor}}


def good_runs():
    rs = [run(i, h) for i, h in zip(range(1, 7), (2, 8, 14))]
    base = [("2026-12-%02dT%s:31:00Z" % (d, h)) for d in (24, 25) for h in ("02", "08", "14")]
    sched = [dict(run(i, 0), created_at=t) for i, t in enumerate(base, 1)]
    return {"workflow_runs": sched + [run(99, 12, "workflow_dispatch", "failure")]}


def jobs(ok="success", drill="failure"):
    return {"jobs": [{"steps": [{"name": "예약 작업 회차 기록 확인 (읽기만)", "conclusion": ok},
                                {"name": "알림 전달 훈련 (수동 실행·drill 켠 때만, 일부러 실패)", "conclusion": drill}]}]}


class Evaluate(unittest.TestCase):
    def ids(self, rs, js, owner="owner1"):
        return {c["id"]: c["result"] for c in alert_proof.evaluate(rs, js, 99, owner)}

    def test_all_pass(self):
        self.assertEqual(set(self.ids(good_runs(), jobs()).values()), {"PASS"})

    def test_failed_scheduled_run_or_gap_fails(self):
        r = good_runs()
        r["workflow_runs"][0]["conclusion"] = "failure"
        r["workflow_runs"][1]["created_at"] = "2026-12-20T02:31:00Z"
        self.assertEqual(self.ids(r, jobs())["schedule_recent"], "FAIL")
        r = good_runs()
        r["workflow_runs"][3]["created_at"] = "2026-12-20T02:31:00Z"
        self.assertEqual(self.ids(r, jobs())["schedule_recent"], "FAIL")

    def test_too_few_runs_other_owner_and_odd_input_fail(self):
        r = good_runs()
        r["workflow_runs"] = r["workflow_runs"][3:]
        self.assertEqual(self.ids(r, jobs())["schedule_recent"], "FAIL")
        self.assertEqual(self.ids(good_runs(), jobs(), "someone")["schedule_owner"], "FAIL")
        for bad in (None, [], {"workflow_runs": "x"}, {"workflow_runs": [1, None]}):
            self.assertIn("FAIL", self.ids(bad, jobs()).values())

    def test_drill_must_fail_only_at_the_drill_step(self):
        self.assertEqual(self.ids(good_runs(), jobs(drill="success"))["drill_failed"], "FAIL")   # 훈련 단계가 안 실패
        self.assertEqual(self.ids(good_runs(), jobs(ok="failure"))["drill_failed"], "FAIL")      # 감시 자체가 실패한 것
        self.assertEqual(self.ids(good_runs(), {"jobs": []})["drill_failed"], "FAIL")


class Gate(unittest.TestCase):
    def setUp(self):
        self.inbox = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.inbox, True)
        self.attest = mock.Mock(return_value=True)
        for p in (mock.patch.object(gates, "INBOX", self.inbox), mock.patch.object(gates, "TOOL_SHA_AT", lambda c, t="c2_host": t + "-" * 3),
                  mock.patch.object(gates, "ATTEST_CHECK", self.attest)):
            p.start()
            self.addCleanup(p.stop)

    def made(self, **kw):
        body = {"tool": "alert_proof", "kind": "alert", "result": "PASS", "commit": REAL["commit"], "fingerprint": FP,
                "tool_sha": "alert_proof---", "checks": [{"id": c, "result": "PASS"} for c in gates.ALL_SCOPE["alert"]]}
        body.update(kw)
        (self.inbox / "a.json").write_text(json.dumps(body))
        rec = dict(REAL, env="github-actions-hq@" + FP, covers=["V7"],
                   basis="ai-hq-inbox:a.json#" + hashlib.sha256((self.inbox / "a.json").read_bytes()).hexdigest())
        return gate(checks=["V7"], ev=[rec], accepts={"alert": ["V7"]}, req=["C3.entry/real"]) | {"require": ["alert"]}

    def test_signed_alert_result_closes_the_gate(self):
        self.assertTrue(gates.gate_view(self.made(), NEVER, ENVS)["met"]["real"])

    def test_no_receipt_signature_means_no_pass(self):
        self.attest.return_value = False
        v = gates.gate_view(self.made(), NEVER, ENVS)
        self.assertFalse(v["met"]["real"])
        self.assertEqual(v["real"], "UNVERIFIED")

    def test_wrong_tool_or_failed_scope_or_tool_sha_never_counts(self):
        for kw in ({"tool": "c2_host"}, {"tool_sha": "x" * 64},
                   {"checks": [{"id": c, "result": "PASS" if c != "drill_failed" else "FAIL"} for c in gates.ALL_SCOPE["alert"]]}):
            self.assertFalse(gates.gate_view(self.made(**kw), NEVER, ENVS)["met"]["real"], kw)

    def test_c2_host_cannot_forge_an_alert_kind_and_back(self):
        body = self.made(tool="c2_host", tool_sha="c2_host---")
        self.assertFalse(gates.gate_view(body, NEVER, ENVS)["met"]["real"])
        self.assertEqual(gates.tool_of("alert"), "alert_proof")
        self.assertEqual(gates.tool_of("soak"), "c2_host")

    def test_real_register_is_consistent_and_gate_still_needs_real_evidence(self):
        self.assertEqual(gates.structure_errors(gates.load()), [])
        g = next(x for x in gates.load()["gates"] if x["id"] == "G-P8-ALERT")
        self.assertEqual((g["accepts"], g["require"]), ({"alert": ["V7"]}, ["alert"]))
        self.assertFalse(gates.gate_view(g, NEVER, {})["met"]["real"])


class Record(unittest.TestCase):
    def test_record_refuses_foreign_kind_and_gate_without_accepts(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        inbox = tmp / "ai-hq-inbox"
        inbox.mkdir()
        f = inbox / "a.json"
        f.write_text(json.dumps({"tool": "alert_proof", "kind": "alert", "result": "PASS", "commit": "a" * 40, "fingerprint": "b" * 64}))
        reg = {"gates": [{"id": "G-P8-ALERT", "accepts": {"alert": ["V7"]}}, {"id": "G-X", "accepts": {}}]}
        r = alert_proof.record(f, "github-actions-hq", "G-P8-ALERT", ["V7"], reg, inbox)
        self.assertEqual((r["level"], r["recheck"][0]), ("real", alert_proof.WORKFLOW))
        with self.assertRaises(ValueError):
            alert_proof.record(f, "github-actions-hq", "G-X", ["V7"], reg, inbox)
        f.write_text(json.dumps({"tool": "c2_host", "kind": "soak"}))
        with self.assertRaises(ValueError):
            alert_proof.record(f, "github-actions-hq", "G-P8-ALERT", ["V7"], reg, inbox)

    def test_limits_always_stated(self):
        self.assertTrue(any("A1" in x for x in alert_proof.LIMITS))


if __name__ == "__main__":
    unittest.main()
