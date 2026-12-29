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


BASE = {"repo": "lsyzxc123-tech/ai-hq", "workflow_path": ".github/workflows/hq-watcher.yml", "owner_login": "owner1",
        "owner_id": 7, "min_runs": 6, "max_gap_hours": 14, "max_age_hours": 14,
        "effective_at": "2026-12-25T00:00:00Z", "evidence_ttl_hours": 24}
NOW = "2026-12-26T15:00:00Z"
CMP = "2026-12-26T14:50:00Z"          # 온라인 대조 시각(관측 10분 전)


def fake_fetch(runs=None, jobs_obj=None):
    r = json.dumps(runs if runs is not None else good_runs()).encode()
    j = json.dumps(jobs_obj if jobs_obj is not None else jobs()).encode()
    return lambda url: r if "/runs?" in url else j


def make_receipt(rr, jj, fetch=None, now=CMP):
    return alert_proof.verify_online(rr, jj, 99, BASE, now, fetch or fake_fetch())


def run(i, created, event="schedule", concl="success", actor="owner1", aid=7, path=BASE["workflow_path"], repo=BASE["repo"]):
    return {"id": i, "event": event, "status": "completed", "conclusion": concl, "created_at": created, "head_sha": "a" * 40,
            "path": path, "repository": {"full_name": repo}, "actor": {"login": actor, "id": aid}}


def good_runs():
    base = ["2026-12-%02dT%s:31:00Z" % (d, h) for d in (25, 26) for h in ("02", "08", "14")]
    return {"workflow_runs": [run(i, t) for i, t in enumerate(base, 1)] + [run(99, "2026-12-26T12:09:05Z", "workflow_dispatch", "failure")]}


def jobs(ok="success", drill="failure", run_id=99):
    return {"jobs": [{"run_id": run_id, "steps": [{"name": "예약 작업 회차 기록 확인 (읽기만)", "conclusion": ok},
                                                 {"name": "알림 전달 훈련 (수동 실행·drill 켠 때만, 일부러 실패)", "conclusion": drill}]}]}


class Evaluate(unittest.TestCase):
    def ids(self, rs, js, now=NOW, base=BASE):
        return {c["id"]: c["result"] for c in alert_proof.evaluate(rs, js, 99, base, now)[0]}

    def test_all_pass(self):
        self.assertEqual(set(self.ids(good_runs(), jobs()).values()), {"PASS"})

    def test_failed_scheduled_run_or_gap_fails(self):
        r = good_runs()
        r["workflow_runs"][0]["conclusion"] = "failure"
        self.assertEqual(self.ids(r, jobs())["schedule_recent"], "FAIL")
        r = good_runs()
        r["workflow_runs"][3]["created_at"] = "2026-12-20T02:31:00Z"
        self.assertEqual(self.ids(r, jobs())["schedule_recent"], "FAIL")

    def test_old_but_dense_runs_and_future_time_fail_freshness(self):
        """GPT r1 #1: 오래됐지만 촘촘한 6개·미래 시각."""
        self.assertEqual(self.ids(good_runs(), jobs(), "2027-03-01T00:00:00Z")["schedule_fresh"], "FAIL")
        self.assertEqual(self.ids(good_runs(), jobs(), "2026-12-25T00:00:00Z")["schedule_fresh"], "FAIL")
        self.assertEqual(self.ids(good_runs(), jobs(), "2026-12-26T16:00:00Z")["schedule_fresh"], "PASS")

    def test_owner_comes_from_the_baseline_not_the_input(self):
        """GPT r1 #2: 입력의 계정을 그대로 기대값으로 줘도 기준선과 다르면 FAIL, login 이 같아도 id 가 다르면 FAIL."""
        self.assertEqual(self.ids(good_runs(), jobs(), base=dict(BASE, owner_login="someone"))["schedule_owner"], "FAIL")
        r = good_runs()
        for x in r["workflow_runs"]:
            x["actor"]["id"] = 8
        self.assertEqual(self.ids(r, jobs())["schedule_owner"], "FAIL")

    def test_other_repo_workflow_or_mixed_jobs_never_count(self):
        """GPT r1 #3: 다른 저장소·워크플로 실행, 다른 실행의 작업 목록."""
        r = good_runs()
        for x in r["workflow_runs"]:
            x["repository"] = {"full_name": "other/repo"}
        self.assertEqual(set(self.ids(r, jobs()).values()), {"FAIL"})
        r = good_runs()
        for x in r["workflow_runs"]:
            x["path"] = ".github/workflows/other.yml"
        self.assertEqual(self.ids(r, jobs())["schedule_recent"], "FAIL")
        self.assertEqual(self.ids(good_runs(), jobs(run_id=51))["drill_failed"], "FAIL")

    def test_duplicated_run_ids_count_once(self):
        r = good_runs()
        r["workflow_runs"] = [x for x in r["workflow_runs"] if x["id"] in (1, 2, 99)] * 3     # 3개 id 를 9번 복제
        self.assertEqual(self.ids(r, jobs())["schedule_recent"], "FAIL")

    def test_too_few_runs_and_odd_input_fail(self):
        r = good_runs()
        r["workflow_runs"] = r["workflow_runs"][3:]
        self.assertEqual(self.ids(r, jobs())["schedule_recent"], "FAIL")
        for bad in (None, [], {"workflow_runs": "x"}, {"workflow_runs": [1, None]}):
            self.assertIn("FAIL", self.ids(bad, jobs()).values())

    def test_drill_must_fail_only_at_the_drill_step(self):
        self.assertEqual(self.ids(good_runs(), jobs(drill="success"))["drill_failed"], "FAIL")
        self.assertEqual(self.ids(good_runs(), jobs(ok="failure"))["drill_failed"], "FAIL")
        self.assertEqual(self.ids(good_runs(), {"jobs": []})["drill_failed"], "FAIL")

    def test_collect_binds_raw_digests_and_selected_runs(self):
        """GPT r1 #3: 원자료 해시·선택 실행이 결과에 남고, 자료가 바뀌면 해시도 바뀐다."""
        rr, jj = json.dumps(good_runs()).encode(), json.dumps(jobs()).encode()
        with mock.patch.object(alert_proof, "load_baseline", lambda c: (BASE, "b" * 64)), \
                mock.patch.object(alert_proof, "workflow_fingerprint", lambda c: "c" * 64):
            a = alert_proof.collect(rr, jj, 99, "d" * 40, NOW)
            b = alert_proof.collect(rr + b" ", jj, 99, "d" * 40, NOW)
        p = a["provenance"]
        self.assertEqual((p["runs_sha256"], p["jobs_sha256"]), (hashlib.sha256(rr).hexdigest(), hashlib.sha256(jj).hexdigest()))
        self.assertNotEqual(p["runs_sha256"], b["provenance"]["runs_sha256"])
        self.assertEqual((a["result"], p["observed_at"], len(p["selected_runs"])), ("PASS", NOW, 7))
        self.assertEqual(p["repo"], BASE["repo"])

    def test_runs_before_the_baseline_was_fixed_never_count(self):
        """GPT r2 #3: 기준선 고정 전에 이미 있던 실행으로는 바로 PASS 못 한다."""
        late = dict(BASE, effective_at="2026-12-26T13:00:00Z")
        self.assertEqual(self.ids(good_runs(), jobs(), base=late)["baseline_window"], "FAIL")
        self.assertEqual(self.ids(good_runs(), jobs())["baseline_window"], "PASS")

    def test_real_baseline_is_pinned_and_versioned(self):
        b = json.loads((ROOT / "registry" / "alert_baseline.json").read_text("utf-8"))
        self.assertEqual((b["owner_login"], b["repo"]), ("lsyzxc123-tech", "lsyzxc123-tech/ai-hq"))
        self.assertIsInstance(b["owner_id"], int)


class Gate(unittest.TestCase):
    def setUp(self):
        self.inbox = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.inbox, True)
        self.attest = mock.Mock(return_value=True)
        self.clock = alert_proof._t("2026-12-26T16:00:00Z")           # 관측 1시간 뒤
        self.now = lambda: self.clock
        for p in (mock.patch.object(gates, "INBOX", self.inbox), mock.patch.object(gates, "TOOL_SHA_AT", lambda c, t="c2_host": t + "-" * 3),
                  mock.patch.object(gates, "ATTEST_CHECK", self.attest),
                  mock.patch.object(gates, "ALERT_BASELINE_AT", lambda c: (BASE, "b" * 64)),
                  mock.patch.object(gates, "ALERT_NOW", self.now)):
            p.start()
            self.addCleanup(p.stop)

    def made(self, tamper=None, drop_prov=False, fetch=None, rc_over=None, no_online=False, store_runs=None, **kw):
        """결과 파일을 실제 수집기(collect)로 만들고 원자료를 옆에 보존한다. tamper(body) 로 결과만 고친다."""
        rr, jj = json.dumps(good_runs()).encode(), json.dumps(jobs()).encode()
        with mock.patch.object(alert_proof, "load_baseline", lambda c: (BASE, "b" * 64)), \
                mock.patch.object(alert_proof, "workflow_fingerprint", lambda c: FP):
            receipt, fr, fj = make_receipt(rr, jj, fetch)
            receipt.update(rc_over or {})
            rraw = (json.dumps(receipt, sort_keys=True) + "\n").encode()
            body = alert_proof.collect(rr, jj, 99, REAL["commit"], NOW, stem="a", receipt_raw=rraw if not no_online else None) \
                if receipt["status"] == "PASS" else alert_proof.collect(rr, jj, 99, REAL["commit"], NOW, stem="a")
        body["tool_sha"] = "alert_proof---"
        (self.inbox / "a.runs.json").write_bytes(rr)
        (self.inbox / "a.jobs.json").write_bytes(jj)
        if not no_online:
            (self.inbox / "a.online.json").write_bytes(rraw)
            (self.inbox / "a.online.runs.json").write_bytes(store_runs if store_runs is not None else fr)
            (self.inbox / "a.online.jobs.json").write_bytes(fj)
        body.update(kw)
        if drop_prov:
            body.pop("provenance")
        if tamper:
            tamper(body)
        (self.inbox / "a.json").write_text(json.dumps(body))
        rec = dict(REAL, env="github-actions-hq@" + FP, covers=["V7"],
                   basis="ai-hq-inbox:a.json#" + hashlib.sha256((self.inbox / "a.json").read_bytes()).hexdigest())
        return gate(checks=["V7"], ev=[rec], accepts={"alert": ["V7"]}, req=["C3.entry/real"]) | {"require": ["alert"]}

    def met(self, g):
        return gates.gate_view(g, NEVER, ENVS)["met"]["real"]

    def test_signed_collector_result_closes_the_gate(self):
        self.assertTrue(self.met(self.made()))

    def test_no_receipt_signature_means_no_pass(self):
        self.attest.return_value = False
        v = gates.gate_view(self.made(), NEVER, ENVS)
        self.assertFalse(v["met"]["real"])
        self.assertEqual(v["real"], "UNVERIFIED")

    def test_handmade_result_without_provenance_never_counts(self):
        """GPT r2 #1: 올바른 tool_sha·PASS checks 만 적은 수제 파일 + 대표 서명으로는 닫히지 않는다."""
        self.assertFalse(self.met(self.made(drop_prov=True)))

    def test_raw_files_baseline_and_claims_must_reproduce(self):
        def bad_digest(b):
            b["provenance"]["runs_sha256"] = "0" * 64
        def other_selected(b):
            b["provenance"]["selected_runs"] = b["provenance"]["selected_runs"][:-1]
        def forged_pass(b):
            b["provenance"]["observed_at"] = "2027-03-01T00:00:00Z"      # 같은 원자료인데 최신성은 FAIL 이어야
        def path_escape(b):         # 부모 폴더에 해시가 맞는 사본을 실제로 두고 ../ 로 가리킨다
            (self.inbox.parent / "esc.runs.json").write_bytes((self.inbox / "a.runs.json").read_bytes())
            b["provenance"]["runs_file"] = "../esc.runs.json"
        for f in (bad_digest, other_selected, forged_pass, path_escape):
            self.assertFalse(self.met(self.made(tamper=f)), f.__name__)
        g = self.made()
        (self.inbox / "a.jobs.json").write_text("{}")          # 보존한 원자료가 바뀜
        self.assertFalse(self.met(g))
        with mock.patch.object(gates, "ALERT_BASELINE_AT", lambda c: (BASE, "c" * 64)):   # 그 커밋 기준선과 해시 불일치
            self.assertFalse(self.met(self.made()))

    def test_wrong_tool_or_failed_scope_or_tool_sha_never_counts(self):
        for kw in ({"tool": "c2_host"}, {"tool_sha": "x" * 64}):
            self.assertFalse(self.met(self.made(**kw)), kw)
        def fail_scope(b):
            b["checks"] = [dict(c, result="FAIL" if c["id"] == "drill_failed" else "PASS") for c in b["checks"]]
        self.assertFalse(self.met(self.made(tamper=fail_scope)))

    def test_c2_host_cannot_forge_an_alert_kind_and_back(self):
        self.assertFalse(self.met(self.made(tool="c2_host", tool_sha="c2_host---")))
        self.assertEqual(gates.tool_of("alert"), "alert_proof")
        self.assertEqual(gates.tool_of("soak"), "c2_host")

    def test_real_register_is_consistent_and_gate_still_needs_real_evidence(self):
        self.assertEqual(gates.structure_errors(gates.load()), [])
        ids = {x["id"]: x for x in gates.load()["gates"]}
        a1 = ids["G-P8-ALERT-A1"]
        self.assertEqual((a1.get("accepts"), a1.get("require")), ({"alert_a1": ["V7"]}, ["alert_a1"]))   # A1 경보는 kind alert_a1 만 받음(alert 종류는 못 씀)
        self.assertFalse(gates.gate_view(a1, NEVER, {})["met"]["real"])
        g = ids["G-P8-ALERT"]
        self.assertEqual((g["accepts"], g["require"]), ({"alert": ["V7"]}, ["alert"]))
        self.assertFalse(gates.gate_view(g, NEVER, {})["met"]["real"])


class FreshAndOnline(Gate):
    """GPT r3: 기한(관측 뒤 24시간, 서명 90일과 별개)과 온라인 대조 영수증."""
    def at(self, iso):
        self.clock = alert_proof._t(iso)

    def test_ttl_just_before_exact_and_after(self):
        g = self.made()
        for iso, want in (("2026-12-27T14:59:59Z", True), ("2026-12-27T15:00:00Z", True), ("2026-12-27T15:00:01Z", False)):
            self.at(iso); self.assertEqual(self.met(g), want, iso)

    def test_clock_going_back_or_future_observation_never_passes(self):
        g = self.made()
        self.at("2026-12-26T14:59:59Z"); self.assertFalse(self.met(g))          # 관측이 현재보다 미래
        def broken(b): b["provenance"]["observed_at"] = "어제"
        def missing(b): b["provenance"].pop("observed_at")
        for f in (broken, missing): self.assertFalse(self.met(self.made(tamper=f)), f.__name__)

    def test_missing_or_bad_ttl_in_baseline_refuses(self):
        for bad in (None, 0, -5, True, "24"):
            b = dict(BASE); b["evidence_ttl_hours"] = bad
            if bad is None: b.pop("evidence_ttl_hours")
            g = self.made()
            with mock.patch.object(gates, "ALERT_BASELINE_AT", lambda c, b=b: (b, "b" * 64)):
                self.assertFalse(self.met(g), repr(bad))

    def test_without_online_receipt_no_pass(self):
        self.assertFalse(self.met(self.made(no_online=True)))

    def test_online_mismatch_blocks_before_a_result_exists(self):
        r = good_runs(); r["workflow_runs"][0]["conclusion"] = "failure"
        rec, _, _ = make_receipt(json.dumps(good_runs()).encode(), json.dumps(jobs()).encode(), fake_fetch(r))
        self.assertEqual(rec["status"], "FAIL"); self.assertTrue(rec["mismatches"])

    def test_every_compared_field_is_checked(self):
        rr, jj = json.dumps(good_runs()).encode(), json.dumps(jobs()).encode()
        for field, val in (("head_sha", "f" * 40), ("event", "push"), ("conclusion", "cancelled"), ("created_at", "2026-12-26T14:31:01Z"),
                           ("status", "queued"), ("path", ".github/workflows/x.yml")):
            r = good_runs(); r["workflow_runs"][5][field] = val
            rec, _, _ = make_receipt(rr, jj, fake_fetch(r)); self.assertEqual(rec["status"], "FAIL", field)
        r = good_runs(); r["workflow_runs"][5]["actor"] = {"login": "other", "id": 7}
        self.assertEqual(make_receipt(rr, jj, fake_fetch(r))[0]["status"], "FAIL")
        r = good_runs(); r["workflow_runs"][5]["repository"] = {"full_name": "x/y"}
        self.assertEqual(make_receipt(rr, jj, fake_fetch(r))[0]["status"], "FAIL")
        self.assertEqual(make_receipt(rr, jj, fake_fetch(jobs_obj=jobs(drill="success")))[0]["status"], "FAIL")

    def test_duplicate_run_id_forgery_is_refused(self):
        rr, jj = good_runs(), jobs()
        fake = dict(rr["workflow_runs"][5], conclusion="failure"); real = dict(rr["workflow_runs"][5], conclusion="failure")
        forged = {"workflow_runs": [dict(rr["workflow_runs"][5], conclusion="success")] + [r for r in rr["workflow_runs"] if r["id"] != 6] + [real]}
        truth = {"workflow_runs": [r for r in rr["workflow_runs"] if r["id"] != 6] + [real]}
        rec, _, _ = make_receipt(json.dumps(forged).encode(), json.dumps(jj).encode(), fake_fetch(truth))
        self.assertEqual(rec["status"], "FAIL"); self.assertTrue(any("두 번" in m for m in rec["mismatches"]))

    def test_omitted_or_inserted_run_in_the_window_is_refused(self):
        rr, jj = good_runs(), jobs()
        newer_fail = run(50, "2026-12-26T14:31:00Z", concl="failure")
        truth = {"workflow_runs": rr["workflow_runs"] + [newer_fail]}                    # 온라인엔 더 최신 실패 예약 실행이 있는데 원자료에서 뺌
        rec, _, _ = make_receipt(json.dumps(rr).encode(), json.dumps(jj).encode(), fake_fetch(truth))
        self.assertEqual(rec["status"], "FAIL")
        inserted = {"workflow_runs": rr["workflow_runs"] + [run(51, "2026-12-26T14:40:00Z")]}   # 원자료에만 있는 가짜 실행
        rec, _, _ = make_receipt(json.dumps(inserted).encode(), json.dumps(jj).encode(), fake_fetch(rr))
        self.assertEqual(rec["status"], "FAIL")
        old_extra = {"workflow_runs": rr["workflow_runs"] + [run(52, "2026-12-01T02:31:00Z")]}   # 선택 구간 이전의 차이는 상관없음
        self.assertEqual(make_receipt(json.dumps(old_extra).encode(), json.dumps(jj).encode(), fake_fetch(rr))[0]["status"], "PASS")

    def test_stored_copies_are_recompared_and_hashed(self):
        for name in ("a.online.runs.json", "a.online.jobs.json", "a.online.json"):
            g = self.made(); (self.inbox / name).write_bytes((self.inbox / name).read_bytes() + b" ")
            self.assertFalse(self.met(g), name)
        g = self.made()                                     # 영수증이 거짓 PASS 를 주장해도 gate 가 원자료 대조를 다시 한다
        r = good_runs(); r["workflow_runs"][2]["head_sha"] = "e" * 40
        fr = json.dumps(r).encode(); (self.inbox / "a.online.runs.json").write_bytes(fr)
        rc = json.loads((self.inbox / "a.online.json").read_text()); rc["fetched_runs_sha256"] = hashlib.sha256(fr).hexdigest()
        self.assertFalse(self.met(self.made(rc_over={"fetched_runs_sha256": hashlib.sha256(fr).hexdigest()})))
        self.assertFalse(self.met(self.made(rc_over={"checked_run_ids": [1]})))
        self.assertFalse(self.met(self.made(rc_over={"mismatches": ["x"]})))

    def test_gate_recompares_even_when_receipt_claims_pass(self):
        r = good_runs(); r["workflow_runs"][2]["head_sha"] = "e" * 40
        fr2 = json.dumps(r).encode()                # 저장된 재조회 사본이 원자료와 다르고, 영수증은 그 사본의 해시를 PASS 로 적음
        self.assertFalse(self.met(self.made(store_runs=fr2, rc_over={"fetched_runs_sha256": hashlib.sha256(fr2).hexdigest()})))

    def test_symlink_beside_result_is_refused(self):
        g = self.made(); outside = self.inbox.parent / "outside.runs.json"
        outside.write_bytes((self.inbox / "a.runs.json").read_bytes()); (self.inbox / "a.runs.json").unlink(); (self.inbox / "a.runs.json").symlink_to(outside)
        self.addCleanup(lambda: outside.unlink() if outside.exists() else None)
        self.assertFalse(self.met(g))

    def test_compared_time_must_be_just_before_observation(self):
        for cmp_at in ("2026-12-26T15:00:01Z", "2026-12-26T13:59:59Z"):
            rr, jj = json.dumps(good_runs()).encode(), json.dumps(jobs()).encode()
            with mock.patch.object(alert_proof, "load_baseline", lambda c: (BASE, "b" * 64)), mock.patch.object(alert_proof, "workflow_fingerprint", lambda c: FP):
                g = self.made(rc_over={"compared_at": cmp_at}); self.assertFalse(self.met(g), cmp_at)

    def test_online_check_not_run_is_not_a_pass_and_makes_no_files(self):
        def down(url): raise alert_proof.OnlineUnavailable("URLError")
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "r.json").write_text(json.dumps(good_runs())); (tmp / "j.json").write_text(json.dumps(jobs()))
        argv = ["collect", "--runs", str(tmp / "r.json"), "--jobs", str(tmp / "j.json"), "--drill-run", "99", "--commit", "d" * 40, "--out", str(tmp / "res.json")]
        with mock.patch.object(alert_proof, "load_baseline", lambda c: (BASE, "b" * 64)), mock.patch.object(alert_proof, "workflow_fingerprint", lambda c: FP), \
                mock.patch.object(alert_proof, "FETCH", down):
            self.assertEqual(alert_proof.main(argv), 3)
        self.assertEqual(sorted(x.name for x in tmp.iterdir()), ["j.json", "r.json"])
        with mock.patch.object(alert_proof, "load_baseline", lambda c: (BASE, "b" * 64)), mock.patch.object(alert_proof, "workflow_fingerprint", lambda c: FP), \
                mock.patch.object(alert_proof, "FETCH", fake_fetch()), mock.patch.object(alert_proof, "_now_utc", lambda: NOW, create=True):
            rc = alert_proof.main(argv)
        self.assertIn(rc, (0, 1)); self.assertTrue((tmp / "res.online.json").exists() and (tmp / "res.json").exists())
        self.assertFalse(any(x.name.endswith(".tmp") for x in tmp.iterdir()))

    def test_symlink_or_odd_names_refused(self):
        def odd(b): b["provenance"]["online"]["file"] = "a/online.json"
        self.assertFalse(self.met(self.made(tamper=odd)))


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
        self.assertEqual((r["level"], r["recheck"]), ("real", [alert_proof.WORKFLOW, alert_proof.BASELINE, "tools/alert_proof.py"]))
        with self.assertRaises(ValueError):
            alert_proof.record(f, "github-actions-hq", "G-X", ["V7"], reg, inbox)
        f.write_text(json.dumps({"tool": "c2_host", "kind": "soak"}))
        with self.assertRaises(ValueError):
            alert_proof.record(f, "github-actions-hq", "G-P8-ALERT", ["V7"], reg, inbox)

    def test_limits_always_stated(self):
        self.assertTrue(any("A1" in x for x in alert_proof.LIMITS))


if __name__ == "__main__":
    unittest.main()
