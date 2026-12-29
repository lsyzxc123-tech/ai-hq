"""A1 감시 외부 호출기(초안): 서명 검증기·Worker·증거 도구의 'tick' 실행 인정 규칙. 실서버·실제 GitHub·Cloudflare 는 NOT_RUN."""
import copy
import datetime
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for d in ("tools", "tests"):
    sys.path.insert(0, str(ROOT / d))
import a1_tick_verify as V  # noqa: E402
import alert_proof  # noqa: E402
import test_alert_a1_proof as T  # noqa: E402

VEC = ("test-key", "20261230T0615Z", "15f65fd8b89c14e0244e144eda851fcaef6f940fc7e125eec29eb39ef8081c85")   # edge/a1-tick/test_worker.mjs 와 같은 값
NOW = datetime.datetime(2026, 12, 30, 6, 20, tzinfo=datetime.timezone.utc)
BASE = {**T.A1, "tick_step": "외부 호출 확인", "tick_title_prefix": "tick "}


class Verify(unittest.TestCase):
    def test_vector_matches_worker(self):
        self.assertEqual(V.expected(VEC[0], VEC[1]), VEC[2])
        self.assertEqual(V.check(*VEC, now=NOW), "")

    def test_rejections(self):
        k, s, g = VEC
        self.assertEqual(V.check("", s, g, NOW), "NO_KEY")
        self.assertEqual(V.check(k, "20261230T0616Z", g, NOW), "BAD_SLOT")        # 15분 칸 아님
        self.assertEqual(V.check(k, "x", g, NOW), "BAD_SLOT")
        self.assertEqual(V.check(k, s, "0" * 64, NOW), "BAD_SIG")
        self.assertEqual(V.check("other", s, g, NOW), "BAD_SIG")
        self.assertEqual(V.check(k, s, g, NOW + datetime.timedelta(minutes=30)), "SLOT_OUT_OF_RANGE")   # 오래된 서명 재사용
        self.assertEqual(V.check(k, s, g, NOW - datetime.timedelta(minutes=30)), "SLOT_OUT_OF_RANGE")
        self.assertEqual(V.check(k, s, None, NOW), "BAD_SIG")
        self.assertEqual(V.check(k, s, g.upper(), NOW), "BAD_SIG")                # 대문자·공백·길이 초과는 일찍 거절(입력 제한)
        self.assertEqual(V.check(k, s, g + "0", NOW), "BAD_SIG")
        self.assertEqual(V.check(k, s, " " + g, NOW), "BAD_SIG")
        self.assertEqual(V.check(k, s, "$(id)" * 20, NOW), "BAD_SIG")
        self.assertEqual(V.check(k, "2026123" * 50, g, NOW), "BAD_SLOT")


def tick_runs(n=18, bad_title=None):
    rs = T.good_runs(n)["workflow_runs"]
    for r in rs:
        if r["id"] != T.DRILL:
            r["event"] = "workflow_dispatch"
            r["display_title"] = "tick 2026122%sT%s" % ("9", r["created_at"][11:13] + r["created_at"][14:16] + "Z")      # 칸마다 다른 이름
    return {"workflow_runs": rs}


def tick_job(rid, tick="success"):
    j = T.job_for(rid)
    j["steps"] = [{"name": "외부 호출 확인", "conclusion": tick}] + j["steps"]
    return j


def tick_jobs(rs, over=None):
    out = []
    for r in rs["workflow_runs"]:
        rid = r["id"]
        out.append((over or {}).get(rid) or (T.job_for(rid, "drill") if rid == T.DRILL else tick_job(rid)))
    return {"jobs": out}


def ids(rs, js, base=BASE):
    return {c["id"]: c["result"] for c in alert_proof.evaluate(rs, js, T.DRILL, base, "2026-12-29T05:30:00Z")[0]}


class Evidence(unittest.TestCase):
    def test_signed_tick_runs_count_as_normal(self):
        rs = tick_runs()
        self.assertEqual(set(ids(rs, tick_jobs(rs)).values()), {"PASS"})

    def test_without_baseline_keys_dispatch_runs_are_not_counted(self):
        rs = tick_runs()
        self.assertEqual(ids(rs, tick_jobs(rs), base=T.A1)["schedule_recent"], "FAIL")           # 기존 기준선(예약만)은 그대로

    def test_wrong_signature_step_failure_breaks_the_chain(self):
        rs = tick_runs()
        rs["workflow_runs"][5]["conclusion"] = "failure"
        js = tick_jobs(rs, {rs["workflow_runs"][5]["id"]: tick_job(rs["workflow_runs"][5]["id"], "failure")})
        self.assertEqual(ids(rs, js)["schedule_recent"], "FAIL")

    def test_tick_step_skipped_or_missing_on_a_tick_titled_run_is_not_normal(self):
        rs = tick_runs()
        rid = rs["workflow_runs"][3]["id"]
        for over in (tick_job(rid, "skipped"), T.job_for(rid)):               # 서명 확인 단계 건너뜀·없음 = 이름만 tick 인 가짜
            self.assertEqual(ids(rs, tick_jobs(rs, {rid: over}))["schedule_recent"], "FAIL")

    def test_schedule_run_must_not_have_a_successful_tick_step(self):
        rs = T.good_runs()
        rid = rs["workflow_runs"][2]["id"]
        self.assertEqual(ids(rs, T.jobs(rs["workflow_runs"], {rid: tick_job(rid)}))["schedule_recent"], "FAIL")

    def test_manual_dispatch_without_tick_title_is_ignored_not_counted(self):
        rs = tick_runs()
        extra = T.run(900, 4 * 15 + 7, "workflow_dispatch", "success")        # 수동 실행(이름 평범) 중간에 끼어듦
        js = tick_jobs(rs)                                                    # 작업 목록은 선택된 실행(정상 18 + 훈련)의 것만
        rs["workflow_runs"].append(extra)
        out = ids(rs, js)
        self.assertEqual(out["schedule_recent"], "PASS")                       # 18연속 계산에 안 들어감
        self.assertEqual(out["drill_failed"], "PASS")

    def test_a_tick_titled_dispatch_cannot_be_the_drill(self):
        rs = tick_runs()
        for r in rs["workflow_runs"]:
            if r["id"] == T.DRILL:
                r["display_title"] = "tick 20261229T0500Z"
        self.assertEqual(ids(rs, tick_jobs(rs))["drill_failed"], "FAIL")

    def test_replayed_slot_cannot_add_runs(self):
        rs = tick_runs()
        a, b = [r for r in rs["workflow_runs"] if r["id"] != T.DRILL][:2]
        b["display_title"] = a["display_title"]                                # 같은 칸 서명을 다시 보냄
        self.assertEqual(ids(rs, tick_jobs(rs))["schedule_recent"], "FAIL")

    def test_gap_rule_still_applies(self):
        rs = tick_runs()
        for r in rs["workflow_runs"]:
            if r["id"] in (10, 11):
                r["created_at"] = (datetime.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) + datetime.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(ids(rs, tick_jobs(rs))["schedule_recent"], "FAIL")


class Worker(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node 없음")
    def test_node_suite(self):
        out = subprocess.run(["node", "--test", "test_worker.mjs"], cwd=ROOT / "edge" / "a1-tick", capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stdout[-3000:] + out.stderr[-2000:])

    def test_no_secrets_and_no_web_handler(self):
        js = (ROOT / "edge" / "a1-tick" / "worker.js").read_text(encoding="utf-8")
        toml = (ROOT / "edge" / "a1-tick" / "wrangler.toml").read_text(encoding="utf-8")
        self.assertNotIn("async fetch(", js)
        self.assertIn("workers_dev = false", toml)
        for bad in ("GH_TOKEN =", "TICK_KEY =", "github_pat_", "ghp_"):
            self.assertNotIn(bad, toml + js)
        wf = (ROOT / ".github" / "workflows" / "hq-a1-watch.yml").read_text(encoding="utf-8")
        self.assertIn("python3 -I tools/a1_tick_verify.py", wf)
        for line in wf.splitlines():
            if line.strip().startswith("run:"):
                self.assertNotIn("inputs.", line)


if __name__ == "__main__":
    unittest.main()
