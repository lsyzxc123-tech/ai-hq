"""사전 점검 회차 상태 OK / PARTIAL / FAIL 시험 (12-10 P5, 네트워크 없음).

원장(작업 기록판) 동기화 실패를 정상 완료로 표시하지 않는지 본다:
- gate 판정: precheck.json 의 ledger 칸이 FAIL 이면 PARTIAL, 빠지면 '모름' → 둘 다 전체 확인
- 워크플로 스크립트: 가짜 python·git 으로 합성 실행해 종료 코드 0(OK) / 2(PARTIAL) / 1(FAIL) 과 기록판 변경을 안 올리는지
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import precheck  # noqa: E402

NOW = datetime(2026, 12, 10, 3, 13, tzinfo=timezone.utc)
FRESH = {"status": "completed", "conclusion": "success", "updated_at": "2026-12-10T02:50:00Z"}
BASE = {"orders": 0, "reports": 0, "decisions": 0, "unreadable": []}
WF = HQ / ".github/workflows/hq-precheck.yml"


class GateLedger(unittest.TestCase):
    def test_ok_ends_quietly(self):
        self.assertEqual(precheck.decide({**BASE, "ledger": "OK"}, FRESH, NOW), (True, "처리할 것 없음"))

    def test_fail_is_partial_not_done(self):
        ok, line = precheck.decide({**BASE, "ledger": "FAIL"}, FRESH, NOW)
        self.assertFalse(ok)
        self.assertIn("PARTIAL", line)

    def test_missing_or_odd_state_is_unknown_not_done(self):
        for flag in (BASE, {**BASE, "ledger": "ok"}, {**BASE, "ledger": None}, {**BASE, "ledger": "WARN"}):
            ok, line = precheck.decide(flag, FRESH, NOW)
            self.assertFalse(ok, flag)
            self.assertIn("모름", line)

    def test_unreadable_still_wins(self):
        ok, line = precheck.decide({**BASE, "unreadable": ["chart-ai"], "ledger": "OK"}, FRESH, NOW)
        self.assertFalse(ok)
        self.assertIn("chart-ai", line)


class GateLatestRun(unittest.TestCase):
    """12-10 검토: 최근 '성공' 실행만 보면 최신 실패 뒤 이전 OK 파일로 조용히 끝날 수 있음 → 최신 실행 기준."""
    OK_FLAG = {**BASE, "ledger": "OK"}  # 이전 회차가 남긴 OK 파일

    def assert_full_check(self, run, flag=None, word=None):
        ok, line = precheck.decide(self.OK_FLAG if flag is None else flag, run, NOW)
        self.assertFalse(ok, (run, line))
        self.assertIn("전체 확인", line)
        if word:
            self.assertIn(word, line)

    def test_latest_failed_after_earlier_success_with_old_ok_file(self):
        self.assert_full_check({**FRESH, "conclusion": "failure"}, word="failure")

    def test_latest_save_failed(self):  # FAIL(종료 1)·PARTIAL(종료 2) 둘 다 conclusion=failure
        for c in ("failure", "timed_out", "cancelled", "startup_failure", None):
            self.assert_full_check({**FRESH, "conclusion": c})

    def test_latest_in_progress(self):
        for st in ("in_progress", "queued", "waiting", None):
            self.assert_full_check({**FRESH, "status": st, "conclusion": None}, word="끝나지 않음")

    def test_latest_unreadable(self):
        self.assert_full_check(None, word="조회 불가")
        self.assert_full_check({**FRESH, "updated_at": None}, word="시각 모름")

    def test_old_ok_file_kept_while_latest_not_ok(self):
        for run in ({**FRESH, "conclusion": "failure"}, {**FRESH, "status": "in_progress", "conclusion": None}, None):
            self.assert_full_check(run)

    def test_file_disagrees_with_latest_success(self):
        """최신 실행은 성공인데 파일이 PARTIAL·모름이면 파일이 그 실행 것이 아님 → 전체 확인."""
        self.assert_full_check(FRESH, {**BASE, "ledger": "FAIL"}, "PARTIAL")
        self.assert_full_check(FRESH, dict(BASE), "모름")

    def test_gate_reads_latest_any_status_not_success_only(self):
        seen = []

        def gh(path, raw=False):
            seen.append(path)
            if raw:
                return json.dumps(self.OK_FLAG)
            return {"workflow_runs": [{**FRESH, "updated_at": (NOW.strftime("%Y-%m-%dT%H:%M:%SZ")), "conclusion": "failure"}]}
        with patch.object(precheck, "_gh", gh), patch.object(precheck, "heal_round", lambda: None), \
                patch.object(precheck, "watch_round", lambda: None), patch.object(precheck, "stale", lambda: 0), \
                patch.object(precheck, "numleak_round", lambda: None), patch.object(precheck, "kick", lambda: None):
            self.assertEqual(precheck.gate(), 10)
        q = [p for p in seen if "/runs?" in p]
        self.assertTrue(q and all("status=success" not in p for p in q), q)
        with patch.object(precheck, "_gh", lambda path, raw=False: None), patch.object(precheck, "heal_round", lambda: None), \
                patch.object(precheck, "watch_round", lambda: None), patch.object(precheck, "stale", lambda: 0), \
                patch.object(precheck, "numleak_round", lambda: None), patch.object(precheck, "kick", lambda: None):
            self.assertEqual(precheck.gate(), 10)  # 조회 불가


class GateReadErrors(unittest.TestCase):
    """최신 실행·상태 파일 조회 예외는 gate() 안에서 전체 확인(10). 공통 _gh 는 그대로(예외를 올림)."""
    QUIET = dict(heal_round=lambda: None, watch_round=lambda: None, stale=lambda: 0, numleak_round=lambda: None, kick=lambda: None)

    def gate_with(self, gh):
        with patch.multiple(precheck, _gh=gh, **self.QUIET):
            return precheck.gate()

    def test_timeout_or_broken_json_is_full_check(self):
        import subprocess
        ok_runs = {"workflow_runs": [{**FRESH, "updated_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")}]}
        ok_flag = json.dumps({**BASE, "ledger": "OK"})

        def runs_timeout(path, raw=False):
            if raw:
                return ok_flag
            raise subprocess.TimeoutExpired("gh", 60)

        def runs_bad_json(path, raw=False):
            if raw:
                return ok_flag
            raise json.JSONDecodeError("bad", "x", 0)  # _gh 의 json.loads 실패와 같은 예외

        def flag_timeout(path, raw=False):
            if raw:
                raise subprocess.TimeoutExpired("gh", 60)
            return ok_runs

        def flag_broken(path, raw=False):
            return "{not json" if raw else ok_runs

        def weird(path, raw=False):
            return 12345 if raw else ["x"]
        for gh in (runs_timeout, runs_bad_json, flag_timeout, flag_broken, weird):
            with self.subTest(gh.__name__):
                self.assertEqual(self.gate_with(gh), 10)

    def test_gh_itself_not_widened(self):
        """_gh 는 바꾸지 않음: 실패 코드 = None, 시간 초과·JSON 오류는 그대로 올림 (다른 호출자 동작 유지)."""
        import inspect
        src = inspect.getsource(precheck._gh)
        self.assertNotIn("except", src)


class WriteLedger(unittest.TestCase):
    def test_write_records_state_and_rejects_other(self):
        with tempfile.TemporaryDirectory() as d, patch.object(precheck.orders, "INBOX", Path(d)), \
                patch.object(precheck, "count", lambda: dict(BASE)):
            precheck.write("FAIL")
            self.assertEqual(json.loads((Path(d) / "precheck.json").read_text(encoding="utf-8"))["ledger"], "FAIL")
            precheck.write("OK")
            self.assertEqual(json.loads((Path(d) / "precheck.json").read_text(encoding="utf-8"))["ledger"], "OK")
            with self.assertRaises(ValueError):
                precheck.write("warning")
            with self.assertRaises(SystemExit):
                precheck.main(["write", "--ledger", "PASS"])


def _script():
    text = WF.read_text(encoding="utf-8")
    body = text.split("        run: |\n", 1)[1]
    return "\n".join(l[10:] if l.startswith(" " * 10) else l for l in body.splitlines()) + "\n"


FAKE_PY = """#!/bin/sh
case "$1" in
  *ledger.py) echo ledger >> "$LOG"; [ "$LEDGER_RC" = 0 ] && echo new >> ledger.jsonl; exit "$LEDGER_RC";;
  *precheck.py) echo "write $*" >> "$LOG"; exit "$WRITE_RC";;
esac
exit 0
"""
FAKE_GIT = """#!/bin/sh
echo "git $*" >> "$LOG"
case "$*" in
  clone*) mkdir -p "$HQ_INBOX"; exit 0;;
  "diff --cached --quiet") exit "$DIFF_RC";;
  push*) n=$(grep -c "^git push" "$LOG"); [ "$n" -le "${PUSH_FAILS:-0}" ] && exit 1; exit "$PUSH_RC";;
  checkout*) exit "${CHECKOUT_RC:-0}";;
esac
exit 0
"""


@unittest.skipUnless(os.name == "posix" and shutil.which("sh") and shutil.which("bash"), "POSIX 셸 필요")
class WorkflowStates(unittest.TestCase):
    def run_wf(self, ledger_rc=0, write_rc=0, diff_rc=1, push_rc=0, push_fails=0, checkout_rc=0, seed_ledger=False):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        bin_ = d / "bin"
        bin_.mkdir()
        for name, src in (("python", FAKE_PY), ("git", FAKE_GIT), ("pip", "#!/bin/sh\nexit 0\n"), ("sleep", "#!/bin/sh\nexit 0\n")):
            f = bin_ / name
            f.write_text(src, encoding="utf-8")
            f.chmod(f.stat().st_mode | stat.S_IEXEC)
        log = d / "log"
        env = {"PATH": f"{bin_}:/usr/bin:/bin", "LOG": str(log), "HQ_INBOX": str(d / "inbox"), "GITHUB_WORKSPACE": str(d),
               "HQ_INBOX_TOKEN": "x", "LEDGER_RC": str(ledger_rc), "WRITE_RC": str(write_rc), "DIFF_RC": str(diff_rc),
               "PUSH_RC": str(push_rc), "PUSH_FAILS": str(push_fails), "CHECKOUT_RC": str(checkout_rc)}
        (d / "inbox").mkdir()
        if seed_ledger:
            (d / "inbox" / "ledger.jsonl").write_text("half\n", encoding="utf-8")
        p = subprocess.run(["bash", "-e", "-c", _script()], env=env, capture_output=True, text=True, timeout=30)
        self.inbox = d / "inbox"
        return p.returncode, p.stdout, log.read_text(encoding="utf-8")

    def test_ok(self):
        rc, out, log = self.run_wf()
        self.assertEqual(rc, 0)
        self.assertIn("OK: 기록함", out)
        self.assertIn("--ledger OK", log)
        self.assertIn("git add ledger.jsonl", log)

    def test_ok_nothing_changed(self):
        rc, out, _ = self.run_wf(diff_rc=0)
        self.assertEqual((rc, out.strip()), (0, "OK: 바뀐 것 없음"))

    def test_ledger_fail_is_partial_not_green(self):
        rc, out, log = self.run_wf(ledger_rc=1)
        self.assertEqual(rc, 2)
        self.assertIn("PARTIAL", out)
        self.assertIn("--ledger FAIL", log)
        self.assertNotIn("git add ledger.jsonl", log)  # 실패한 회차의 기록판 변경은 올리지 않음
        self.assertIn("git checkout -q -- ledger.jsonl", log)

    def test_ledger_fail_unchanged_is_still_partial(self):
        rc, out, _ = self.run_wf(ledger_rc=1, diff_rc=0)
        self.assertEqual(rc, 2)
        self.assertIn("PARTIAL", out)

    def test_count_fail_is_fail(self):
        rc, out, _ = self.run_wf(write_rc=1)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL: 세기 실패", out)

    def test_push_fail_three_times_is_fail(self):
        rc, out, log = self.run_wf(push_rc=1)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL: 보관함에 못 씀", out)
        self.assertEqual(log.count("git push"), 3)

    def test_ledger_fail_and_push_fail_is_fail(self):
        rc, out, log = self.run_wf(ledger_rc=1, push_rc=1)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL: 보관함에 못 씀", out)
        self.assertNotIn("git add ledger.jsonl", log)

    def test_first_push_fails_then_ok(self):
        rc, out, log = self.run_wf(push_fails=1)
        self.assertEqual(rc, 0)
        self.assertIn("OK: 기록함", out)
        self.assertEqual(log.count("git push"), 2)

    def test_untracked_ledger_removed_on_fail(self):
        """기록판 파일이 아직 git 에 없을 때(checkout 실패) 실패 회차 파일은 지워 다음 재시도가 실어 나르지 않음."""
        rc, _, _ = self.run_wf(ledger_rc=1, checkout_rc=1, seed_ledger=True)
        self.assertEqual(rc, 2)
        self.assertFalse((self.inbox / "ledger.jsonl").exists())

    def test_no_silent_warning_left(self):
        text = WF.read_text(encoding="utf-8")
        self.assertNotIn('|| echo "기록판 쓰기 실패', text)
        self.assertIn('cron: "47 * * * *"', text)  # 예약 시각 그대로


if __name__ == "__main__":
    unittest.main()
