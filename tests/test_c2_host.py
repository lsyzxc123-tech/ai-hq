"""C2 실제 호스트 도구(tools/c2_host.py)의 합성 시험. 네트워크·실제 비밀값·러너 자원 한도에 기대지 않는다
(연결·한도·홈 폴더·git 은 바꿔 끼움). 이 시험 PASS 는 합성 PASS 다 — 실제 호스트 PASS 는 그 호스트에서 돌린
결과 파일(ai-hq-inbox)로만 인정된다 (dashboard/gates.py)."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "dashboard"))
import c2_host  # noqa: E402
import gates  # noqa: E402
from hq_core import integrity  # noqa: E402

SHA = "a" * 40
CLEAN_ENV = {"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
             "TEMP": os.environ.get("TEMP", ""), "TMP": os.environ.get("TMP", "")}


class Host(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.data = base / "data"
        self.data.mkdir()
        self.ops = base / "ops"
        self.ops.mkdir()
        (self.ops / "live.db").write_text("x")
        self.home = base / "home"
        self.home.mkdir()
        self.digest = integrity.manifest_digest(integrity.manifest(ROOT))
        self.git = {"rev-parse": SHA, "status": ""}
        patches = [
            mock.patch.object(c2_host, "CONNECT", lambda h, p: False),
            mock.patch.object(c2_host, "LIMITS", lambda: {"mem": 1024 * 2 ** 20, "pids": 128}),
            mock.patch.object(c2_host, "HOME", lambda: self.home),
            mock.patch.object(c2_host, "_homes", lambda: {self.home}),
            mock.patch.object(c2_host, "IS_ADMIN", lambda: False),
            mock.patch.object(c2_host, "_git", lambda *a: self.git[a[0]]),
            mock.patch.dict(os.environ, CLEAN_ENV, clear=True),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def pre(self, **kw):
        return c2_host.preflight(kw.get("data", self.data), kw.get("protect", [self.ops]), SHA,
                                 kw.get("expect", self.digest))

    def check(self, res, cid):
        return next(c for c in res["checks"] if c["id"] == cid)["result"]


class Preflight(Host):
    def test_isolated_host_passes(self):
        res = self.pre()
        self.assertEqual(res["result"], "PASS", res["checks"])
        self.assertEqual(len(res["fingerprint"]), 64)

    def test_open_network_or_proxy_fails(self):
        with mock.patch.object(c2_host, "CONNECT", lambda h, p: h == "github.com"):
            self.assertEqual(self.check(self.pre(), "network"), "FAIL")
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://proxy:1"}):
            self.assertEqual(self.check(self.pre(), "network"), "FAIL")

    def test_operating_credentials_fail_and_values_never_written(self):
        secret = "s3" + "cr" + "et-value-xyz"
        with mock.patch.dict(os.environ, {"GH_TOKEN": secret}):
            res = self.pre()
        self.assertEqual(self.check(res, "credentials"), "FAIL")
        self.assertNotIn(secret, json.dumps(res))
        with mock.patch.dict(os.environ, {"HQ_TEST_SIGNING_KEY": secret}):
            self.assertEqual(self.check(self.pre(), "credentials"), "PASS")   # test-only name allowed
        (self.home / ".git-credentials").write_text("x")
        self.assertEqual(self.check(self.pre(), "credentials"), "FAIL")

    def test_limits_unknown_is_not_run_and_too_high_fails(self):
        with mock.patch.object(c2_host, "LIMITS", lambda: {"mem": None, "pids": None}):
            res = self.pre()
        self.assertEqual((self.check(res, "limits"), res["result"]), ("NOT_RUN", "NOT_RUN"))
        with mock.patch.object(c2_host, "LIMITS", lambda: {"mem": 64 * 2 ** 30, "pids": 128}):
            self.assertEqual(self.pre()["result"], "FAIL")
        with mock.patch.object(c2_host, "LIMITS", lambda: {"mem": 2 ** 20, "pids": None}):
            self.assertEqual(self.pre()["result"], "FAIL")   # one cap missing is not limited

    def test_data_dir_must_be_dedicated_and_apart_from_operations(self):
        (self.data / "old.db").write_text("x")
        self.assertEqual(self.check(self.pre(), "data_dir"), "FAIL")
        inside = self.ops / "c2"
        inside.mkdir()
        self.assertEqual(self.check(self.pre(data=inside), "protect"), "FAIL")
        self.assertEqual(self.check(self.pre(protect=[]), "protect"), "FAIL")
        self.assertEqual(self.check(self.pre(data=ROOT / "tests"), "protect"), "FAIL")   # never inside the repo

    def test_integrity_commit_dirty_or_digest_mismatch_fails(self):
        self.assertEqual(self.check(self.pre(expect="0" * 64), "integrity"), "FAIL")
        self.git["status"] = " M hq_core/queue.py"
        self.assertEqual(self.check(self.pre(), "integrity"), "FAIL")
        self.git["status"], self.git["rev-parse"] = "", "b" * 40
        self.assertEqual(self.check(self.pre(), "integrity"), "FAIL")
        self.git["rev-parse"] = None
        self.assertEqual(self.check(self.pre(), "integrity"), "FAIL")

    def test_stop_file_present_fails(self):
        (self.data / c2_host.STOP).write_text("")
        self.assertEqual(self.pre()["result"], "FAIL")


class Drill(Host):
    def drill(self, jobs=5):
        return c2_host.drill(self.data, [self.ops], SHA, self.digest, {"drill_jobs": jobs})

    def test_synthetic_drill_halts_snapshots_and_leaves_operations_alone(self):
        res = self.drill(12)
        self.assertEqual(res["result"], "PASS", res["checks"])
        self.assertTrue((self.data / "snapshot.sqlite3").is_file())
        self.assertEqual(self.check(res, "claims_halted"), "PASS")
        self.assertEqual(res["data"], str(self.data.resolve()))

    def test_stop_file_present_refuses_to_start(self):
        (self.data / c2_host.STOP).write_text("")
        self.assertEqual(self.drill()["result"], "NOT_RUN")

    def test_stop_file_during_run_stops(self):
        orig = c2_host._drill_body

        def body(data, cfg):
            (data / c2_host.STOP).write_text("")
            return orig(data, cfg)
        with mock.patch.object(c2_host, "_drill_body", body):
            res = self.drill(5)
        self.assertIn("0건에서 멈춤", next(c for c in res["checks"] if c["id"] == "stop")["detail"])

    def test_touched_operations_fail(self):
        orig = c2_host._drill_body

        def body(data, cfg):
            (self.ops / "new.log").write_text("x")
            return orig(data, cfg)
        with mock.patch.object(c2_host, "_drill_body", body):
            res = self.drill(3)
        self.assertEqual((self.check(res, "protect"), res["result"]), ("FAIL", "FAIL"))


class Record(Host):
    def test_record_from_inbox_result_is_a_valid_real_record(self):
        inbox = Path(self.tmp.name) / "ai-hq-inbox"
        (inbox / "c2").mkdir(parents=True)
        res = self.pre()
        res["commit"] = SHA
        f = inbox / "c2" / "preflight.json"
        f.write_text(json.dumps(res), encoding="utf-8")
        res["kind"] = "preflight"
        f.write_text(json.dumps(res), encoding="utf-8")
        rec = c2_host.record(f, "c2-host", "G-C2-ISOLATION", ["V6"], inbox=inbox)
        with self.assertRaises(ValueError):
            c2_host.record(f, "c2-host", "G-C2-ISOLATION", ["V5"], inbox=inbox)   # a preflight never proves V5
        with self.assertRaises(ValueError):
            c2_host.record(f, "c2-host", "G-P5-EVIDENCE", [], inbox=inbox)        # no real method for that gate
        self.assertEqual(rec["basis"], "ai-hq-inbox:c2/preflight.json#" + hashlib.sha256(f.read_bytes()).hexdigest())
        self.assertEqual(set(rec), set(gates.FIELDS))
        # judged as real PASS only with the registered fingerprint and the file present
        g = {"id": "G", "kind": "blocker", "status": "open", "checks": ["V6"], "required_for": [], "evidence": [rec],
             "accepts": {"preflight": ["V6"]}}
        envs = {"c2-host": {"fingerprint": res["fingerprint"]}}
        with mock.patch.object(gates, "ARTIFACT_CHECK", lambda *a: True), \
                mock.patch.object(gates, "record_errors", lambda r: []):
            self.assertEqual(gates.gate_view(g, lambda c: [], envs)["real"], "PASS")
            self.assertEqual(gates.gate_view(g, lambda c: [], {})["real"], "RECHECK")
        with mock.patch.object(gates, "ARTIFACT_CHECK", lambda *a: False), \
                mock.patch.object(gates, "record_errors", lambda r: []):
            self.assertEqual(gates.gate_view(g, lambda c: [], envs)["real"], "UNVERIFIED")

    def test_record_refuses_files_outside_inbox_and_foreign_results(self):
        inbox = Path(self.tmp.name) / "ai-hq-inbox"
        inbox.mkdir()
        f = Path(self.tmp.name) / "x.json"
        f.write_text(json.dumps(self.pre()))
        with self.assertRaises(ValueError):
            c2_host.record(f, "c2-host", "G", [], inbox=inbox)
        g = inbox / "y.json"
        g.write_text(json.dumps({"tool": "other", "result": "PASS"}))
        with self.assertRaises(ValueError):
            c2_host.record(g, "c2-host", "G", [], inbox=inbox)


if __name__ == "__main__":
    unittest.main()
