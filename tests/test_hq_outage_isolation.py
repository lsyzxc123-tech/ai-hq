"""본사 장애 격리 합성 시험 (슬롯 3, 2026-12-10). 시험만 — 운영 코드·예약·권한 변경 없음.

물음: 본사(ai-hq 예약·사전 점검·A1 후보 중앙 쪽)가 죽거나 응답이 없거나 엉뚱한 값을 줘도,
하위 엔진(chart·swing·earnings·증권사·PTA)의 기존 운영이 그대로 돌고 장애가 아래로 번지지 않는가.

전부 합성이다: 실제 gh·네트워크·A1·비밀값을 쓰지 않는다 (가짜 gh 실행 파일, 주입한 응답).
PASS 는 운영 PASS 가 아니다. 엔진 저장소 사본이 옆 폴더에 없으면 그 시험은 SKIP = NOT_RUN 이다
(환경 변수 HQ_SIBLING_DIR 로 위치를 바꿀 수 있다).

이미 있는 것은 복제하지 않는다: 예약 누락 판정은 test_schedwatch, 시험이 진짜 dispatch 를 쏘는 결함은 test_precheck,
본사 내부 격리(부서 격리·전역 중지)는 test_hq_e2e 9·10. 여기는 '본사 쪽 장애가 엔진 쪽으로 번지는 길'만 본다.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import yaml

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))
import heal  # noqa: E402
import precheck  # noqa: E402

SIB = Path(os.environ.get("HQ_SIBLING_DIR") or HQ.parent)
ENGINES = ["chart-ai-engine", "swing-lab-engine", "earnings-ai-engine"]  # gate.py 를 가진 세 엔진
ALL_ENGINES = ENGINES + ["ai-securities-engine", "price-tag-atlas-pipeline"]
NOW = datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc)  # 수요일


def engine(name):
    p = SIB / name
    if not (p / ".github" / "workflows").is_dir():
        raise unittest.SkipTest(f"{name} 사본 없음 (NOT_RUN)")
    return p


class EngineIndependence(unittest.TestCase):
    """엔진 쪽 정적 사실: 본사를 부르지도, 본사 값을 읽지도 않는다."""

    def test_no_engine_file_depends_on_hq(self):
        pat = re.compile(r"ai-hq|units\.yaml|hq_core|HQ_READ|HQ_INBOX|HQ_[A-Z_]*TOKEN|ai-hq-inbox", re.I)
        seen = 0
        for name in ALL_ENGINES:
            try:
                root = engine(name)
            except unittest.SkipTest:
                continue
            seen += 1
            for f in list((root / ".github").rglob("*.yml")) + list((root / "tools").glob("*")):
                if f.is_file():
                    self.assertIsNone(pat.search(f.read_text(encoding="utf-8", errors="replace")), f"{name}/{f.name} 가 본사를 참조함")
        if not seen:
            self.skipTest("엔진 사본 없음 (NOT_RUN)")

    def test_kicked_workflows_have_own_schedule_and_only_via_input(self):
        """본사가 깨우는 워크플로(KICKS)는 ① 자기 cron 이 있어 본사가 죽어도 돌고 ② dispatch 입력이 via 하나뿐이라
        본사 호출(ref=main + via=external)로는 다른 칸(예: 운영 전환·재개)을 못 건드린다."""
        seen = 0
        for repo, wf, _hm, _days in precheck.KICKS:
            try:
                root = engine(repo)
            except unittest.SkipTest:
                continue
            f = root / ".github" / "workflows" / wf
            if not f.exists():
                continue  # 증권사 score.yml 처럼 아직 없는 경우는 따로 알림이 이미 있음
            seen += 1
            doc = yaml.safe_load(f.read_text(encoding="utf-8"))
            on = doc.get(True, doc.get("on"))  # YAML 1.1 에서 on → True
            self.assertTrue((on.get("schedule") or [{}])[0].get("cron"), f"{repo}/{wf}: 자기 예약 없음 → 본사가 죽으면 안 돎")
            inputs = set(((on.get("workflow_dispatch") or {}).get("inputs") or {}).keys())
            self.assertLessEqual(inputs, {"via"}, f"{repo}/{wf}: via 외 입력 {inputs - {'via'}} — 본사 깨우기가 권한을 넓힐 길")
        if not seen:
            self.skipTest("엔진 사본 없음 (NOT_RUN)")

    def test_pta_is_not_kicked_by_hq(self):
        """PTA(제작·업로드 경로)는 본사 깨우기 대상이 아니다. 본사가 죽든 잘못 깨우든 PTA 제작은 자기 정지 장치만 따른다."""
        self.assertNotIn("price-tag-atlas-pipeline", {r for r, *_ in precheck.KICKS})
        self.assertNotIn("price-tag-atlas", {r for r, *_ in precheck.KICKS})


GATE_PROBE = textwrap.dedent("""
    import sys, json
    from datetime import datetime, timedelta, timezone
    sys.path.insert(0, "tools"); sys.path.insert(0, ".")
    import gate
    t0 = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)
    t = next((t0 + timedelta(minutes=15 * i) for i in range(96) if gate.M.window(t0 + timedelta(minutes=15 * i))), None)
    out = {"t": t.isoformat() if t else None}
    if t:
        d = gate.decide
        out["native_schedule_hq_silent"] = d("schedule", "", "true", t, [])[0]
        out["kick_autorun_off"] = [d("workflow_dispatch", "external", v, t, [])[0] for v in ("", "false", "False", "TRUE", "1", "yes", "true ")]
        out["native_autorun_off"] = d("schedule", "", "false", t, [])[0]
        out["kick_after_success"] = d("workflow_dispatch", "external", "true", t, ["SUCCESS"])[0]
        out["kick_repeat_while_running"] = d("workflow_dispatch", "external", "true", t, ["RUNNING"])[0]
        out["kick_after_blocked"] = d("workflow_dispatch", "external", "true", t, ["FAILED"] * 9)[0]
    print(json.dumps(out))
""")


class EngineGateWithoutHQ(unittest.TestCase):
    """엔진 gate 판정 함수를 서브프로세스에서 실제로 돌린다 (엔진마다 같은 이름 모듈이 있어 한 프로세스에 섞지 않는다)."""

    def probe(self, name):
        root = engine(name)
        r = subprocess.run([sys.executable, "-I", "-c", GATE_PROBE], cwd=root, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-400:])
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_engines_run_on_own_schedule_when_hq_is_silent(self):
        for name in ENGINES:
            with self.subTest(name):
                o = self.probe(name)
                self.assertIsNotNone(o["t"], "시험용 회차 창을 못 찾음")
                self.assertTrue(o["native_schedule_hq_silent"])  # 본사 깨우기 없이도 자기 예약은 통과

    def test_hq_kick_cannot_override_autorun_or_double_run(self):
        """본사가 엉뚱한 값을 줘도(변수 꺼짐·철자 다른 값) 외부 깨우기는 통과 못 함. 이미 처리·진행·차단된 회차도 못 뚫음."""
        for name in ENGINES:
            with self.subTest(name):
                o = self.probe(name)
                self.assertEqual(o["kick_autorun_off"], [False] * 7)
                self.assertFalse(o["native_autorun_off"])
                self.assertFalse(o["kick_after_success"])
                self.assertFalse(o["kick_repeat_while_running"])
                self.assertFalse(o["kick_after_blocked"])

    def test_gate_fails_closed_when_github_history_unreadable(self):
        """회차 이력 조회가 깨지면(가짜 gh 가 실패) 통과가 아니라 닫힘. 엉뚱한 응답(JSON 아님)도 닫힘."""
        for name in ENGINES:
            for kind, body in (("gh 실패", "exit 1"), ("깨진 응답", "echo 'not json'")):
                with self.subTest(f"{name} {kind}"):
                    root = engine(name)
                    with tempfile.TemporaryDirectory() as d:
                        gh = Path(d) / "gh"
                        gh.write_text(f"#!/bin/sh\n{body}\n")
                        gh.chmod(0o755)
                        out = Path(d) / "out"
                        o = self.probe(name)
                        env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "x/y", "EVENT": "schedule",
                               "VIA": "", "AUTORUN": "true", "GATE_NOW": o["t"], "GITHUB_OUTPUT": str(out), "RUN_ID": "1"}
                        r = subprocess.run([sys.executable, "-I", "tools/gate.py", "gate", "w.yml", "run"], cwd=root, env=env,
                                           capture_output=True, text=True, timeout=60)
                        self.assertEqual(r.returncode, 0, r.stderr[-300:])
                        self.assertIn("go=false", out.read_text())


class FakeProc:
    def __init__(self, rc=0, out=""):
        self.returncode, self.stdout = rc, out


class HQWriteScope(unittest.TestCase):
    """본사가 엔진에 쓰는 것(dispatch·재실행)은 입력 없는 ref=main + via=external, 실패 재실행뿐이다. 권한 확대 입력 없음."""

    def test_dispatch_payload_is_only_ref_and_via(self):
        calls = []
        with mock.patch.object(precheck.subprocess, "run", lambda cmd, **k: calls.append(cmd) or FakeProc(0)):
            self.assertTrue(precheck._dispatch("chart-ai-engine", "chart-ai.yml"))
        cmd = calls[0]
        fields = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-f"]
        self.assertEqual(sorted(fields), ["inputs[via]=external", "ref=main"])
        self.assertIn("POST", cmd)

    def test_heal_writes_only_plain_dispatch(self):
        """#202 뒤: heal 은 실패 작업 재실행(rerun-failed-jobs)을 하지 않는다. decide 가 옛 값 'rerun' 을 줘도 쓰기 0."""
        posts = []
        prob = {"repo": "r", "wf": "w", "file": "w.yml", "kind": "late", "run_id": None, "attempt": 0, "event": "schedule",
                "age_h": 9, "thr_h": 2, "med_h": 1, "new": True, "private": False}
        failed = {**prob, "kind": "failed", "run_id": 7, "attempt": 1}
        with mock.patch.object(heal, "problems", lambda *a, **k: [prob, failed]), \
                mock.patch.object(heal, "decide", lambda p, now=None: "dispatch" if p["kind"] == "late" else "rerun"):
            heal.run_round(["r"], set(), lambda p: {"workflow_runs": []}, lambda p: posts.append(p) or True, NOW)
        self.assertEqual(len(posts), 1)
        self.assertTrue(posts[0].endswith("/actions/workflows/w.yml/dispatches?ref=main"))  # 입력 없음
        for p in posts:
            self.assertNotRegex(p, r"rerun|inputs|production|resume|AUTORUN|variables|secrets")


class HQSideBadInput(unittest.TestCase):
    """본사 쪽 읽기 응답이 이상할 때 엔진에 쓰기가 나가지 않는가 (실제 gh·네트워크 0)."""

    def run_kick(self, gh):
        sent = []
        with mock.patch.object(precheck, "_gh", gh), \
                mock.patch.object(precheck, "_dispatch", lambda r, w, via=True: sent.append((r, w)) or True):
            err = None
            try:
                precheck.kick(NOW)
            except Exception as e:  # noqa: BLE001 - 어떤 예외든 아래서 따로 단정
                err = e
        return sent, err

    def test_unreadable_or_empty_means_no_dispatch(self):
        for label, gh in (("읽기 실패", lambda p, raw=False: None), ("빈 목록", lambda p, raw=False: {"workflow_runs": []}),
                          ("키 없음", lambda p, raw=False: {})):
            with self.subTest(label):
                sent, err = self.run_kick(gh)
                self.assertEqual(sent, [])
                self.assertIsNone(err)

    def test_garbage_response_never_dispatches(self):
        """깨진 응답이면 예외가 나더라도 dispatch 는 0 (실패해도 엉뚱한 곳을 깨우지 않음)."""
        for label, gh in (("시각 깨짐", lambda p, raw=False: {"workflow_runs": [{"created_at": "garbage"}]}),
                          ("문자열", lambda p, raw=False: {"workflow_runs": "x"}),
                          ("목록 응답", lambda p, raw=False: ["a"]),
                          ("시간 초과", lambda p, raw=False: (_ for _ in ()).throw(subprocess.TimeoutExpired("gh", 60)))):
            with self.subTest(label):
                sent, _err = self.run_kick(gh)
                self.assertEqual(sent, [])

    def test_one_bad_reply_is_isolated_rest_continue(self):
        """(12-10 수정, 옛 KNOWN_GAP) 첫 저장소 응답이 시간 초과여도 그 저장소만 UNKNOWN, 나머지 저장소·본사 사전 점검은 계속 조회.
        시간 초과 저장소는 깨우지 않고 같은 회차에 다시 묻지 않는다."""
        n = []
        first = precheck.KICKS[0][0]
        old = {"workflow_runs": [{"created_at": "2026-12-09T00:00:00Z"}]}  # 어제 실행만 = 오늘 몫 없음

        def gh(p, raw=False):
            n.append(p)
            if f"/{first}/" in p:
                raise subprocess.TimeoutExpired("gh", 60)
            return old
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            sent, err = self.run_kick(gh)
        self.assertIsNone(err)  # 예외가 위로 안 올라옴
        self.assertEqual(len(n), len(precheck.KICKS) + 1)  # 모든 저장소 + 본사 점검 조회
        self.assertEqual(sum(f"/{first}/" in p for p in n), 1)  # 결과 불명 저장소 재조회 없음
        self.assertNotIn(first, {r for r, _ in sent})  # 그 저장소는 안 깨움
        self.assertIn(f"UNKNOWN): {first}/", buf.getvalue())

    def test_missing_created_at_is_unknown_not_dispatched(self):
        """created_at 누락·null·빈 값 = 시각 불명 UNKNOWN (예약 미실행으로 보고 깨우지 않음). 나머지 저장소는 계속."""
        first = precheck.KICKS[0][0]
        today = datetime(2026, 12, 9, 23, 59, tzinfo=timezone.utc)  # 수요일, 모든 엔진 예약+유예 지남
        old = {"workflow_runs": [{"created_at": "2026-12-08T00:00:00Z"}]}  # 어제 실행만 → 깨울 대상
        import io
        from contextlib import redirect_stdout
        for label, row in (("누락", {}), ("null", {"created_at": None}), ("빈 값", {"created_at": ""}), ("공백", {"created_at": "  "})):
            with self.subTest(label):
                asked, sent = [], []

                def gh(p, raw=False, row=row):
                    asked.append(p)
                    return {"workflow_runs": [row]} if f"/{first}/" in p or "/ai-hq/" in p else old
                buf = io.StringIO()
                with mock.patch.object(precheck, "_gh", gh), redirect_stdout(buf), \
                        mock.patch.object(precheck, "_dispatch", lambda r, w, via=True: sent.append(r) or True):
                    precheck.kick(today)
                out = buf.getvalue()
                self.assertNotIn(first, sent)  # 그 저장소 dispatch 0
                self.assertNotIn("ai-hq", sent)  # 본사 사전 점검도 시각 불명이면 안 깨움
                self.assertIn(f"UNKNOWN): {first}/", out)
                self.assertIn("UNKNOWN): ai-hq/", out)
                self.assertEqual(len(asked), len(precheck.KICKS) + 1)  # 나머지 저장소 점검 지속
                self.assertIn("chart-ai-engine", sent)  # 정상 저장소는 그대로 깨움

    def test_unreadable_vs_zero_runs_vs_garbage_are_distinct(self):
        import io
        from contextlib import redirect_stdout
        lines = {}
        for label, gh in (("조회 실패", lambda p, raw=False: None), ("0건", lambda p, raw=False: {"workflow_runs": []}),
                          ("비정상", lambda p, raw=False: ["x"])):
            buf = io.StringIO()
            with redirect_stdout(buf):
                sent, err = self.run_kick(gh)
            self.assertEqual((sent, err), ([], None))
            lines[label] = buf.getvalue()
        self.assertIn("UNKNOWN, 조회 실패", lines["조회 실패"])
        self.assertIn("실행 기록 0건", lines["0건"])
        self.assertNotIn("UNKNOWN", lines["0건"])
        self.assertIn("UNKNOWN): ", lines["비정상"])
        self.assertNotIn("조회 실패", lines["비정상"])

    def test_heal_round_isolates_bad_repo(self):
        """(12-10 수정, 옛 KNOWN_GAP) heal.run_round: 한 저장소가 예외·비정상 타입이면 그 저장소만 UNKNOWN, 나머지는 판정 계속."""
        posts, asked = [], []
        bad = {"a": lambda: ["not", "a", "dict"], "b": lambda: (_ for _ in ()).throw(subprocess.TimeoutExpired("gh", 60)),
               "c": lambda: {"workflow_runs": "x"}}

        def get(p):
            repo = p.split("/")[2]
            asked.append(repo)
            return bad[repo]() if repo in bad else {"workflow_runs": []}
        log, alerts = heal.run_round(["a", "b", "c", "d"], set(), get, lambda p: posts.append(p) or True, NOW)
        self.assertEqual(asked, ["a", "b", "c", "d"])  # 나머지도 계속 조회
        self.assertEqual(posts, [])  # 쓰기 0
        self.assertEqual(sum("UNKNOWN" in l for l in log), 3)
        log, alerts = heal.run_round(["a", "b"], set(), lambda p: None, lambda p: posts.append(p) or True, NOW)
        self.assertEqual((log, alerts, posts), ([], [], []))  # None = 못 읽음은 조용히 건너뜀 (아침 요약이 '모름'으로 알림)

    def test_heal_dispatch_unknown_result_not_retried(self):
        prob = {"repo": "ai-hq", "wf": "w", "file": "hq-dashboard.yml", "kind": "late", "run_id": None, "attempt": 0,
                "event": "schedule", "age_h": 9, "thr_h": 2, "med_h": 1, "new": True, "private": False}
        calls = []

        def post(p):
            calls.append(p)
            raise subprocess.TimeoutExpired("gh", 60)
        with mock.patch.object(heal, "problems", lambda *a, **k: [prob]):
            log, alerts = heal.run_round(["ai-hq"], set(), lambda p: {"workflow_runs": []}, post, NOW)
        self.assertEqual(len(calls), 1)  # 결과 불명 → 재시도 없음
        self.assertTrue(any("결과 불명" in l for l in log))
        self.assertEqual(len(alerts), 1)


if __name__ == "__main__":
    unittest.main()
