"""G-P8-ALERT-A1: 결과 종류 alert_a1 (tools/alert_proof.py 같은 도구, 기준선 registry/alert_a1_baseline.json).
훈련 = 박동을 멈춘 뒤 감시 작업(hq-a1-watch)이 일부러 실패. 정상 구간에 '메일 줄임' 초록이 섞이면 안 됨. 서버·실제 GitHub 는 NOT_RUN."""
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for d in ("dashboard", "tools", "tests"):
    sys.path.insert(0, str(ROOT / d))
import alert_proof  # noqa: E402
import gates  # noqa: E402
from test_hq_c2_gates import FP, NEVER, REAL, gate  # noqa: E402

A1 = {"mode": "a1", "fail_prefix": "실패", "quiet_prefix": "장애 계속 중", "branch": "main", "repo": "lsyzxc123-tech/ai-hq", "workflow_path": ".github/workflows/hq-a1-watch.yml", "owner_login": "owner1",
      "owner_id": 7, "min_runs": 6, "quiet_lead": 12, "max_gap_hours": 2, "max_age_hours": 12,
      "effective_at": "2026-12-28T00:00:00Z", "ok_step": "박동 확인", "drill_step": "실패 — 박동 오래됨", "evidence_ttl_hours": 24}
NOW = "2026-12-29T03:00:00Z"
CMP = "2026-12-29T02:50:00Z"
DRILL = 500


def run(i, minutes, event="schedule", concl="success", actor="owner1", aid=7, path=A1["workflow_path"], repo=A1["repo"]):
    t = 1767052800 + minutes * 60          # 2025-12-30T00:00Z 기준이 아니라 아래에서 문자열로 만든다
    import datetime
    ts = (datetime.datetime(2026, 12, 29, 0, 0, tzinfo=datetime.timezone.utc) + datetime.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": i, "event": event, "status": "completed", "conclusion": concl, "created_at": ts, "head_sha": "a" * 40,
            "path": path, "repository": {"full_name": repo}, "actor": {"login": actor, "id": aid},
            "head_branch": "main", "run_attempt": 1}


def good_runs(n=18):
    rs = [run(i, i * 15) for i in range(1, n + 1)]                      # 00:15 ~ 04:30 … 훈련은 그 뒤
    rs.append(run(DRILL, (n + 1) * 15, "workflow_dispatch", "failure"))
    return {"workflow_runs": rs}


def job_for(rid, kind="normal", ok="success", drill="failure"):
    """정상 실행: 박동 확인 성공, 실패·장애 계속 중 단계는 건너뜀. 억제 초록: 장애 계속 중 단계 성공. 훈련: 실패 — 박동 오래됨 단계 실패."""
    st = [{"name": "박동 확인", "conclusion": ok}, {"name": "실패 — 박동 오래됨", "conclusion": "skipped"},
          {"name": "실패 — 이상 보고", "conclusion": "skipped"}, {"name": "장애 계속 중(메일 줄임):", "conclusion": "skipped"}]
    if kind == "drill":
        st[1]["conclusion"] = drill
    if kind == "muted":
        st[3] = {"name": "장애 계속 중(메일 줄임):stale", "conclusion": "success"}
    return {"id": rid * 10, "run_id": rid, "steps": st}


def jobs(runs=None, over=None, drop=(), **kw):
    """선택된 실행(앞 정상 18 + 훈련)의 작업 목록. over={run_id: job}, drop=작업 목록을 빼 둘 run id."""
    runs = runs or good_runs()["workflow_runs"]
    out = []
    for r in runs:
        if r["id"] in drop:
            continue
        out.append((over or {}).get(r["id"]) or job_for(r["id"], "drill" if r["id"] == DRILL else "normal", **(kw if r["id"] == DRILL else {})))
    return {"jobs": out}


def ids(rs, js, now="2026-12-29T05:30:00Z", base=A1):
    return {c["id"]: c["result"] for c in alert_proof.evaluate(rs, js, DRILL, base, now)[0]}


class EvaluateA1(unittest.TestCase):
    def test_all_pass(self):
        self.assertEqual(set(ids(good_runs(), jobs()).values()), {"PASS"})

    def test_failure_in_the_quiet_lead_means_muted_greens_may_follow(self):
        r = good_runs()
        r["workflow_runs"][0]["conclusion"] = "failure"          # 가장 앞(lead) 구간의 실패
        self.assertEqual(ids(r, jobs(r["workflow_runs"]))["schedule_recent"], "FAIL")
        r = good_runs()
        r["workflow_runs"][10]["conclusion"] = "failure"
        self.assertEqual(ids(r, jobs(r["workflow_runs"]))["schedule_recent"], "FAIL")

    def test_too_few_runs_before_the_drill_fail(self):
        self.assertEqual((lambda g: ids(g, jobs(g["workflow_runs"])))(good_runs(17))["schedule_recent"], "FAIL")      # 6+12=18 미만

    def test_runs_after_the_drill_never_count_as_normal(self):
        r = good_runs()
        r["workflow_runs"] = r["workflow_runs"][4:]               # 앞 4개 제거 → 14개뿐
        r["workflow_runs"] += [run(700 + i, 19 * 15 + i * 15) for i in range(1, 6)]     # 훈련 뒤 초록 5개로 채워도 안 됨
        self.assertEqual(ids(r, jobs(r["workflow_runs"]))["schedule_recent"], "FAIL")

    def test_gap_over_limit_fails(self):
        rs = [run(i, i * 15 + (180 if i > 9 else 0)) for i in range(1, 19)] + [run(DRILL, 19 * 15 + 180, "schedule", "failure")]
        self.assertEqual(ids({"workflow_runs": rs}, jobs(rs))["schedule_recent"], "FAIL")      # 가운데 3시간 빈틈
        rs = [run(i, i * 15) for i in range(1, 19)] + [run(DRILL, 18 * 15 + 200, "schedule", "failure")]
        self.assertEqual(ids({"workflow_runs": rs}, jobs(rs), "2026-12-29T09:00:00Z")["schedule_recent"], "FAIL")   # 마지막 정상~훈련 3시간 이상

    def test_drill_must_fail_exactly_at_the_stale_step(self):
        self.assertEqual(ids(good_runs(), jobs(drill="success"))["drill_failed"], "FAIL")
        self.assertEqual(ids(good_runs(), jobs(ok="failure"))["drill_failed"], "FAIL")
        self.assertEqual(ids(good_runs(), jobs(drop=(DRILL,)))["drill_failed"], "FAIL")
        r = good_runs()
        r["workflow_runs"][-1]["conclusion"] = "success"          # 일부러 실패가 아니라 초록
        self.assertEqual(ids(r, jobs(r["workflow_runs"]))["drill_failed"], "FAIL")

    def test_drill_is_an_explicit_manual_run_by_the_owner(self):
        """GPT r1 ①(c): 자연 장애·임의 예약 실행은 훈련 증거로 못 쓴다 — 소유자가 직접 실행(workflow_dispatch)한 실행만."""
        r = good_runs()
        for ev in ("schedule", "push", "workflow_run"):
            r["workflow_runs"][-1]["event"] = ev
            self.assertEqual(ids(r, jobs(r["workflow_runs"]))["drill_failed"], "FAIL", ev)
        r["workflow_runs"][-1]["event"] = "workflow_dispatch"
        self.assertEqual(ids(r, jobs(r["workflow_runs"]))["drill_failed"], "PASS")
        r["workflow_runs"][-1]["actor"] = {"login": "someone", "id": 7}
        self.assertEqual(ids(r, jobs(r["workflow_runs"]))["drill_failed"], "FAIL")
        r["workflow_runs"][-1]["actor"] = {"login": "owner1", "id": 99}
        self.assertEqual(ids(r, jobs(r["workflow_runs"]))["drill_failed"], "FAIL")

    def test_muted_green_runs_never_count_as_normal(self):
        """GPT r1 ①: 억제되어 초록으로 끝난 실행('장애 계속 중' 단계 성공)이 정상 구간에 섞이면 FAIL — 앞 구간(lead)이든 직전 구간이든."""
        for rid in (1, 5, 12, 13, 18):
            self.assertEqual(ids(good_runs(), jobs(over={rid: job_for(rid, "muted")}))["schedule_recent"], "FAIL", rid)

    def test_every_selected_normal_run_needs_its_job_list(self):
        for rid in (1, 18):
            self.assertEqual(ids(good_runs(), jobs(drop=(rid,)))["schedule_recent"], "FAIL", rid)
        self.assertEqual(ids(good_runs(), {"jobs": []})["schedule_recent"], "FAIL")
        j = job_for(7); j["steps"] = [x for x in j["steps"] if not x["name"].startswith("박동")]           # 박동 확인 단계 없음
        self.assertEqual(ids(good_runs(), jobs(over={7: j}))["schedule_recent"], "FAIL")
        j = job_for(7); j["steps"].append({"name": "박동 확인", "conclusion": "success"})                # 박동 확인 두 번
        self.assertEqual(ids(good_runs(), jobs(over={7: j}))["schedule_recent"], "FAIL")
        j = job_for(7); j["steps"][1]["conclusion"] = "failure"                                          # 정상 실행에 실패 단계가 있음
        self.assertEqual(ids(good_runs(), jobs(over={7: j}))["schedule_recent"], "FAIL")
        j = job_for(7); j["steps"][2]["conclusion"] = "success"
        self.assertEqual(ids(good_runs(), jobs(over={7: j}))["schedule_recent"], "FAIL")

    def test_whitelist_unknown_success_step_is_not_normal(self):
        """독립 검토: 억제 단계 이름이 원문 식으로 기록되거나 이름을 못 알아봐도(성공한 알 수 없는 단계) 정상으로 안 센다."""
        for nm in ("${{ format('장애 계속 중(메일 줄임):{0}', steps.beat.outputs.class) }}", "muted-step", "Run something"):
            j = job_for(7); j["steps"][3] = {"name": nm, "conclusion": "success"}
            self.assertEqual(ids(good_runs(), jobs(over={7: j}))["schedule_recent"], "FAIL", nm)
        j = job_for(7); j["steps"] = [{"name": "Set up job", "conclusion": "success"}, {"name": "Run actions/checkout@abc", "conclusion": "success"}] + j["steps"] \
            + [{"name": "Post Run actions/checkout@abc", "conclusion": "success"}, {"name": "Complete job", "conclusion": "success"}]
        self.assertEqual(ids(good_runs(), jobs(over={7: j}))["schedule_recent"], "PASS")       # GitHub 가 붙이는 단계는 허용

    def test_only_first_attempt_on_default_branch_counts(self):
        for field, val in (("head_branch", "evil"), ("head_branch", None), ("run_attempt", 2), ("run_attempt", None)):
            for rid in (3, DRILL):
                g = good_runs()
                next(r for r in g["workflow_runs"] if r["id"] == rid)[field] = val
                e = ids(g, jobs(g["workflow_runs"]))
                self.assertEqual(e["drill_failed" if rid == DRILL else "schedule_recent"], "FAIL", (field, val, rid))

    def test_jobs_of_other_runs_or_extra_runs_are_not_a_pass(self):
        g = good_runs()
        extra = jobs(g["workflow_runs"]); extra["jobs"].append(job_for(9999))      # 선택 밖 실행의 작업이 섞임
        self.assertEqual(ids(g, extra)["drill_failed"], "FAIL")
        wrong = jobs(g["workflow_runs"]); wrong["jobs"][0]["run_id"] = 2           # 1번 작업 목록이 2번 것으로 둔갑
        self.assertEqual(ids(g, wrong)["schedule_recent"], "FAIL")

    def test_other_repo_workflow_owner_and_duplicates_never_count(self):
        r = good_runs()
        for x in r["workflow_runs"]:
            x["path"] = ".github/workflows/hq-watcher.yml"       # 다른 워크플로(옛 hq-watcher) 실행으로는 못 채움
        self.assertEqual(set(ids(r, jobs(r["workflow_runs"])).values()), {"FAIL"})
        r = good_runs()
        for x in r["workflow_runs"]:
            x["actor"]["id"] = 8
        self.assertEqual(ids(r, jobs(r["workflow_runs"]))["schedule_owner"], "FAIL")
        r = good_runs()
        r["workflow_runs"] = [x for x in r["workflow_runs"] if x["id"] in (1, 2, DRILL)] * 5
        self.assertEqual(ids(r, jobs(r["workflow_runs"]))["schedule_recent"], "FAIL")

    def test_freshness_and_baseline_window(self):
        self.assertEqual(ids(good_runs(), jobs(), "2027-03-01T00:00:00Z")["schedule_fresh"], "FAIL")
        self.assertEqual(ids(good_runs(), jobs(), "2026-12-28T00:00:00Z")["schedule_fresh"], "FAIL")      # 관측이 훈련보다 앞(미래 실행)
        self.assertEqual(ids(good_runs(), jobs(), base=dict(A1, effective_at="2026-12-29T01:00:00Z"))["baseline_window"], "FAIL")
        self.assertEqual(ids(good_runs(), jobs(), base=dict(A1, effective_at="2099-01-01T00:00:00Z"))["baseline_window"], "FAIL")

    def test_bad_input_is_a_fail_never_an_exception(self):
        for bad in (None, [], {"workflow_runs": "x"}, {"workflow_runs": [1, None]}):
            self.assertIn("FAIL", ids(bad, jobs()).values())

    def test_real_baseline_is_a1_mode_and_pinned_to_the_future(self):
        b = json.loads((ROOT / "registry" / "alert_a1_baseline.json").read_text("utf-8"))
        self.assertEqual((b["mode"], b["workflow_path"], b["min_runs"], b["quiet_lead"]), ("a1", ".github/workflows/hq-a1-watch.yml", 6, 12))
        self.assertGreaterEqual(b["effective_at"], "2026-12-29T15:31:00Z")        # 감시를 켠 시각(#500 머지·수동 200 확인 직후)으로 고정됨. 이보다 이른 실행은 인정 안 됨
        self.assertRegex(b["effective_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual({k: b[k] for k in ("repo", "owner_login", "owner_id")},
                         {k: json.loads((ROOT / "registry" / "alert_baseline.json").read_text("utf-8"))[k] for k in ("repo", "owner_login", "owner_id")})

    def test_a1_baseline_loader_rejects_bad_shapes(self):
        with mock.patch.object(alert_proof, "_git", lambda c, p: json.dumps(dict(A1, mode="x")).encode()):
            with self.assertRaises(ValueError):
                alert_proof.load_baseline("a" * 40, alert_proof.A1_BASELINE)
        with mock.patch.object(alert_proof, "_git", lambda c, p: json.dumps({k: v for k, v in A1.items() if k != "quiet_lead"}).encode()):
            with self.assertRaises(ValueError):
                alert_proof.load_baseline("a" * 40, alert_proof.A1_BASELINE)
        with mock.patch.object(alert_proof, "_git", lambda c, p: json.dumps(A1).encode()):
            self.assertEqual(alert_proof.load_baseline("a" * 40, alert_proof.A1_BASELINE)[0]["mode"], "a1")


class GateA1(unittest.TestCase):
    def setUp(self):
        self.inbox = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.inbox, True)
        self.attest = mock.Mock(return_value=True)
        self.clock = alert_proof._t("2026-12-29T06:00:00Z")
        for p in (mock.patch.object(gates, "INBOX", self.inbox), mock.patch.object(gates, "TOOL_SHA_AT", lambda c, t="c2_host": t + "-" * 3),
                  mock.patch.object(gates, "ATTEST_CHECK", self.attest),
                  mock.patch.object(gates, "ALERT_BASELINE_AT", lambda c, path=None: (A1, "b" * 64)),
                  mock.patch.object(gates, "ALERT_NOW", lambda: self.clock)):
            p.start()
            self.addCleanup(p.stop)

    def fetch(self, rr, jj):
        """가짜 공개 API: 실행 목록은 rr, 실행별 작업 목록은 jj 에서 그 run 것만."""
        allj = json.loads(jj)["jobs"]
        def f(url):
            if "/runs?" in url:
                return rr
            rid = int(url.split("/actions/runs/")[1].split("/")[0])
            return json.dumps({"jobs": [j for j in allj if j["run_id"] == rid]}).encode()
        return f

    def made(self, tamper=None, kind="alert_a1", accepts=None, req=None, fresh_jobs=None):
        rr, jj = json.dumps(good_runs()).encode(), json.dumps(jobs()).encode()
        obs = "2026-12-29T05:30:00Z"
        with mock.patch.object(alert_proof, "load_baseline", lambda c, path=None: (A1, "b" * 64)), \
                mock.patch.object(alert_proof, "workflow_fingerprint", lambda c, path=None: FP):
            receipt, fr, fj = alert_proof.verify_online(rr, jj, DRILL, A1, "2026-12-29T05:20:00Z",
                                                        self.fetch(rr, json.dumps(fresh_jobs).encode() if fresh_jobs else jj))
            rraw = (json.dumps(receipt, sort_keys=True) + "\n").encode()
            body = alert_proof.collect(rr, jj, DRILL, REAL["commit"], obs, stem="a", receipt_raw=rraw if receipt["status"] == "PASS" else None, kind=kind)
        body["tool_sha"] = "alert_proof---"
        for n, b in (("a.runs.json", rr), ("a.jobs.json", jj), ("a.online.json", rraw), ("a.online.runs.json", fr), ("a.online.jobs.json", fj)):
            (self.inbox / n).write_bytes(b)
        if tamper:
            tamper(body)
        (self.inbox / "a.json").write_text(json.dumps(body))
        rec = dict(REAL, env="github-actions-hq@" + FP, covers=["V7"],
                   basis="ai-hq-inbox:a.json#" + hashlib.sha256((self.inbox / "a.json").read_bytes()).hexdigest())
        k = accepts or {"alert_a1": ["V7"]}
        return gate(checks=["V7"], ev=[rec], accepts=k, req=["C3.entry/real"]) | {"require": list(k)}

    def met(self, g):
        return gates.gate_view(g, NEVER, {"github-actions-hq": {"fingerprint": FP}})["met"]["real"]

    def test_signed_a1_result_closes_the_a1_gate(self):
        self.assertTrue(self.met(self.made()))
        self.assertEqual(json.loads((self.inbox / "a.json").read_text())["kind"], "alert_a1")

    def test_online_jobs_must_match_for_every_selected_run(self):
        """GPT r1 ①: 보존한 작업 목록은 '정상'인데 새로 받은 것은 억제 초록(또는 다름)이면 대조 실패 → 결과 PASS 못 만듦."""
        fj = jobs(over={5: job_for(5, "muted")})
        g = self.made(fresh_jobs=fj)
        rc = json.loads((self.inbox / "a.online.json").read_text())
        self.assertEqual(rc["status"], "FAIL")
        self.assertTrue(any("작업 목록" in m for m in rc["mismatches"]))
        self.assertFalse(self.met(g))
        fj2 = jobs(drop=(7,))                      # 새로 받은 쪽에서 한 실행의 작업이 빠짐
        self.assertEqual(json.loads((self.inbox / "a.online.json").read_text()) and self.made(fresh_jobs=fj2) and json.loads((self.inbox / "a.online.json").read_text())["status"], "FAIL")

    def test_gather_builds_raw_files_for_every_selected_run(self):
        rr, jj = json.dumps(good_runs()).encode(), json.dumps(jobs()).encode()
        got_r, got_j = alert_proof.gather_a1(DRILL, A1, self.fetch(rr, jj), "2026-12-29T05:30:00Z")
        ids_ = {j["run_id"] for j in json.loads(got_j)["jobs"]}
        self.assertEqual(ids_, set(range(1, 19)) | {DRILL})
        self.assertEqual(alert_proof.evaluate(json.loads(got_r), json.loads(got_j), DRILL, A1, "2026-12-29T05:30:00Z")[0][1]["result"], "PASS")

    def test_no_attest_no_pass(self):
        self.attest.return_value = False
        self.assertFalse(self.met(self.made()))

    def test_kinds_do_not_cross_gates(self):
        """alert_a1 결과는 G-P8-ALERT(accepts alert)를 못 닫고, alert 결과는 A1 게이트를 못 닫는다."""
        self.assertFalse(self.met(self.made(accepts={"alert": ["V7"]})))
        self.assertFalse(self.met(self.made(kind="alert")))          # kind 를 alert 로 만든 결과는 A1 게이트 accepts 에 없음

    def test_expired_future_and_unreproducible_never_pass(self):
        g = self.made()
        self.clock = alert_proof._t("2026-12-30T06:01:00Z")          # 관측 24시간 넘김
        self.assertFalse(self.met(g))
        self.clock = alert_proof._t("2026-12-29T05:00:00Z")          # 관측보다 앞선 시계
        self.assertFalse(self.met(g))
        self.clock = alert_proof._t("2026-12-29T06:00:00Z")
        def other_sel(b):
            b["provenance"]["selected_runs"] = b["provenance"]["selected_runs"][:-1]
        self.assertFalse(self.met(self.made(tamper=other_sel)))
        (self.inbox / "a.jobs.json").write_text("{}")
        self.assertFalse(self.met(g))

    def test_wrong_tool_scope_or_foreign_kind_never_counts(self):
        def fail_scope(b):
            b["checks"][-1]["result"] = "FAIL"; b["result"] = "FAIL"
        self.assertFalse(self.met(self.made(tamper=fail_scope)))
        self.assertFalse(self.met(self.made(tamper=lambda b: b.update(tool="c2_host"))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b.update(tool_sha="x" * 64))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b.update(kind="soak"))))

    def test_tool_of_and_scope_registry(self):
        self.assertEqual((gates.tool_of("alert_a1"), gates.tool_of("alert"), gates.tool_of("soak")), ("alert_proof", "alert_proof", "c2_host"))
        self.assertEqual(gates.ALL_SCOPE["alert_a1"], gates.ALL_SCOPE["alert"])

    def test_record_accepts_a1_only_at_the_a1_gate(self):
        f = self.inbox / "r.json"
        f.write_text(json.dumps({"tool": "alert_proof", "kind": "alert_a1", "result": "PASS", "commit": "a" * 40, "fingerprint": "b" * 64}))
        reg = {"gates": [{"id": "G-P8-ALERT-A1", "accepts": {"alert_a1": ["V7"]}}, {"id": "G-P8-ALERT", "accepts": {"alert": ["V7"]}}]}
        r = alert_proof.record(f, "github-actions-hq", "G-P8-ALERT-A1", ["V7"], reg, self.inbox)
        self.assertEqual(r["recheck"][0], ".github/workflows/hq-a1-watch.yml")
        with self.assertRaises(ValueError):
            alert_proof.record(f, "github-actions-hq", "G-P8-ALERT", ["V7"], reg, self.inbox)

    def test_real_register_a1_gate_needs_real_evidence_and_versions_unchanged(self):
        a1 = next(x for x in gates.load()["gates"] if x["id"] == "G-P8-ALERT-A1")
        self.assertEqual((a1["accepts"], a1["require"]), ({"alert_a1": ["V7"]}, ["alert_a1"]))
        self.assertFalse(gates.gate_view(a1, NEVER, {})["met"]["real"])
        import subprocess
        for what, want in (("C2", "8af5d31a"), ("G-P4-AUTH", "573fa4f4")):      # 서명된 정의는 이 변경으로 안 바뀜
            out = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "approve.py"), "version", "--what", what], capture_output=True, text=True)
            self.assertTrue(out.stdout.startswith(want), what)


if __name__ == "__main__":
    unittest.main()
