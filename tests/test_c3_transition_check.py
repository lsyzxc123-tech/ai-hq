"""실행기 교체 전·후 읽기 전용 점검(tools/c3_transition_check.py v2, 설계 A-3 8절 24개 + 리허설 A-4) — 12-30.

제거하려는 운영 위험: 구버전 E4·서명·원장 건수를 신규 실행기 승인 근거로 오인 / 신규 3건이 실제로는 같은 작업의 복제·되감기 /
실패·열린 시도·복구 줄이 낀 창의 정상 집계 / 완료 기록만 있고 결과 없음 / 복귀·다른 시대 증거 재사용 / 가동 뒤 코드 교체.
합성 자료(SIMULATED)이며 실서버 PASS 가 아니다. 실제 c3_runner·backup_set·restore_set·c3_count_check 를 그대로 쓴다.
"""
import contextlib
import datetime
import hashlib
import json
import time
import os
import shutil
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "dashboard"), str(ROOT)]
from tests import test_c3_runner as T  # noqa: E402
import c3_transition_check as X  # noqa: E402

R, F = T.R, T.F
OLDC, NEWC = "b" * 40, "a" * 40
REG_FP = X.registered_fingerprint(ROOT)                       # registry/stages.json 의 등록 환경 지문(읽기만)
EXEC_DIR = "/opt/hq/ai-hq"


class FakeClock:
    """c3_runner 의 시각(원장 at·백업 created_at)과 Hub 큐 시계(벽시계·단조시계)를 같은 가짜 시계로: 지금에서 시작해
    bump() 할 때만 흐름 → 작업 사이 간격이 생기고 원장↔Hub 시각 규칙(N3)이 한 시계로 판정한다."""

    def __init__(self, step=600):
        self.t = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
        self.step = step

    def bump(self, sec=None):
        self.t += datetime.timedelta(seconds=self.step if sec is None else sec)

    def now(self, tz=None):
        return self.t if tz else self.t.replace(tzinfo=None)

    @contextlib.contextmanager
    def patched(self):
        clock = self
        real_dt = datetime.datetime

        class DT(real_dt):
            @classmethod
            def now(cls, tz=None):
                return clock.now(tz)
        shim = type("M", (), {k: getattr(datetime, k) for k in dir(datetime) if not k.startswith("__")})
        shim.datetime = DT
        class TM:                                  # Hub 큐·장부 시각(time.time/time_ns)도 같은 가짜 시계로 (N3 시각 규칙: 원장↔Hub 가 한 시계)
            def __getattr__(self, k):
                return getattr(time, k)

            def time(self):
                return clock.t.timestamp()

            def time_ns(self):
                return int(clock.t.timestamp() * 1_000_000_000)
        import hq_core.queue as HQ
        with mock.patch.object(R, "datetime", shim), mock.patch.object(R.ledger, "datetime", DT), mock.patch.object(R, "time", TM()), mock.patch.object(HQ, "time", TM()), \
                mock.patch.object(HQ, "_default_monotonic", lambda: int(clock.t.timestamp() * 1000)):
            yield
PATHS = list(X.CODE_FILES) + ["hq_core/policy.py", "hq_core/glue.py"]


def hashes(commit):
    return {p: hashlib.sha256((commit + p).encode()).hexdigest() for p in PATHS}


def fmt(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%a %Y-%m-%d %H:%M:%S UTC")


class Fix(T.Base):
    def setUp(self):
        super().setUp()
        self.ev = self.tmp / "evidence"
        for d in ("old", "new", "staged", "approval", "e4"):
            (self.ev / d).mkdir(parents=True)
        os.environ["HQ_APPROVER_FP"] = self.policy["approver_fp"]
        self.addCleanup(os.environ.pop, "HQ_APPROVER_FP", None)
        self.seq = 30
        self.t0 = None
        self.approve(self.line(at=(T.TODAY - datetime.timedelta(days=2)).isoformat()))    # 가짜 시계가 어제로 흘러도 승인 기간 안

    # ---- 파일 쓰기 ----
    def code(self, rel, commit, head=None, status="clean", mtime=0):
        h = hashes(commit)
        lines = ["# DIR %s" % EXEC_DIR, "# HEAD %s" % (head or commit), "# STATUS %s" % status] + ["%s  %s  %d" % (v, k, mtime) for k, v in h.items()]
        (self.ev / rel).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def unit(self, rel, state, pid, enter=None, inactive=None, dropin=""):
        lines = ["ActiveState=%s" % state, "SubState=%s" % ("running" if state == "active" else "dead"), "MainPID=%s" % pid,
                 "ExecMainStatus=0", "DropInPaths=%s" % dropin]
        if rel.startswith("new"):
            lines += ["User=hq-c3-run", "ExecStart={ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I %s/tools/c3_runner.py run ; }" % EXEC_DIR]
        if enter:
            lines.append("ActiveEnterTimestamp=%s" % fmt(enter))
        if inactive:
            lines.append("InactiveEnterTimestamp=%s" % fmt(inactive))
        if rel.startswith("new") and getattr(self, "_built", False):             # 만든 뒤 다시 쓰는 유닛 파일은 뒤 세트 뒤에 수집한 것으로
            lines.append("# COLLECTED %s" % fmt(X._ts(self._fc.t.strftime("%Y-%m-%dT%H:%M:%SZ")) + 5))
        (self.ev / rel).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def e4(self, commit=NEWC, kinds=X.KINDS, result="PASS", facts_at=None, sign=False, tool_commit=None):
        digests = {}
        fp = self.ev / "e4" / "facts.json"
        fp.write_text(json.dumps({"commit": commit, "collected_at": facts_at if facts_at is not None else self.t0 + 10}), encoding="utf-8")
        f16 = hashlib.sha256(fp.read_bytes()).hexdigest()[:16]
        for k in kinds:
            raw = json.dumps({"result": result, "tool": "c2_host", "kind": k, "commit": commit, "fingerprint": REG_FP,
                              "tool_sha": hashes(tool_commit or commit)["tools/c2_host.py"],
                              "detail": ("서비스 계정으로 수집 (사실 %s)" % f16) if k in ("sidefx", "store") else "사실 파일 불필요"}, ensure_ascii=False).encode()
            (self.ev / "e4" / ("e-%s-e4.json" % k)).write_bytes(raw)
            digests[k] = hashlib.sha256(raw).hexdigest()
        if sign:
            lines = []
            for dg in digests.values():
                self.seq += 1
                lines.append(self.line(seq=self.seq, what="evidence:" + dg, scope=X.ENV, version=commit))
            (self.ev / "signed.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return digests

    def snapdir(self, name):
        if getattr(self, "_fc", None):
            self._fc.bump(60)
        return R.backup_set(self.root, self.ev / name)

    def jobs(self, r, n):
        for _ in range(n):
            if getattr(self, "_fc", None):
                for _ in range(self._fc.step // 20):                       # 작업 사이 간격 동안 20초마다 박동(Hub 일꾼 수명 30초)
                    self._fc.bump(20)
                    r.hub.heartbeat(r.worker)
            r.tick()

    def build(self, n_old=2, n_new=3, old_crash=False, new_crash=False, settle=False, e4=True, sign=False, e4_commit=NEWC, recover=False):
        """한 사이클: 구버전 n_old 건 → 정지 → 경계 세트 B → 신규 실행기 n_new 건 → 뒤 세트 P → 증거 파일."""
        self._built = False
        if getattr(self, "_fc", None) is None:                             # 시험 하나가 한 시계를 끝까지 씀(되돌아가면 Hub 가 시계 이상으로 멈춤)
            self._fc = FakeClock()
            stack = contextlib.ExitStack()
            self.addCleanup(stack.close)
            stack.enter_context(self._fc.patched())
        return self._build(n_old, n_new, old_crash, new_crash, settle, e4, sign, e4_commit, recover)

    def _build(self, n_old, n_new, old_crash, new_crash, settle, e4, sign, e4_commit, recover):
        r = self.started(); self.jobs(r, n_old)
        if old_crash:
            with mock.patch.object(R, "replay", side_effect=[123, RuntimeError("crash mid run")]):
                with self.assertRaisesRegex(R.Halt, "UNKNOWN_OUTCOME"):
                    r.tick()
        r.close(); self.runners.remove(r)
        bc = self.snapdir("boundary")
        self.t0 = X._ts(bc["created_at"])                                      # 같은 초면 B.created_at <= T0 <= 첫 작업 at
        deep = X.c3_count_check.collect(str(self.ev / "boundary"), deep=True)
        (self.ev / "old" / "count_deep.json").write_text(json.dumps(deep, default=str), encoding="utf-8")
        (self.ev / "index.json").write_text(json.dumps({"epoch": bc["set_sha256"], "expected_runner": NEWC}), encoding="utf-8")
        self.unit("old/unit.show", "inactive", "0", enter=self.t0 - 7200, inactive=self.t0 - 5)
        (self.ev / "old" / "pgrep.txt").write_text("", encoding="utf-8")
        (self.ev / "old" / "stop_state.json").write_text(json.dumps({"kill": False, "halted": None, "frozen": []}), encoding="utf-8")
        self.code("old/code.sha256", OLDC, mtime=self.t0 - 9000)
        self.code("staged/code.sha256", NEWC, mtime=self.t0 - 9000)
        (self.ev / "approval" / "shadow.json").write_text(json.dumps({"until": (T.TODAY + datetime.timedelta(days=30)).isoformat()}), encoding="utf-8")
        self.unit("new/unit.show", "active", "4242", enter=self.t0)
        self.code("new/code.sha256", NEWC, mtime=self.t0 - 100)
        (self.ev / "new" / "heads.ls").write_text("finance.head\nmemory.head\nqueue.anchor\n", encoding="utf-8")
        r2 = self.started()
        self.jobs(r2, n_new)
        if new_crash:
            with mock.patch.object(R, "replay", side_effect=[123, RuntimeError("crash mid run")]):
                with self.assertRaisesRegex(R.Halt, "UNKNOWN_OUTCOME"):
                    r2.tick()
        if recover:
            r2._recover_log("resume-clock", "합성 시험: 재부팅 확인", {}, {})
        r2.close(); self.runners.remove(r2)
        if settle:
            r3 = self.started()
            att = [x["attempt"] for x in R.ShadowLedger.open_attempts(R.ledger.read(self.root / F.LEDGER))][0]
            r3.settle(att, "합성 시험: 사람 확인")
            r3.close(); self.runners.remove(r3)
        self.snapdir("post")
        with (self.ev / "new" / "unit.show").open("a", encoding="utf-8") as f:     # 유닛 상태 수집 시각(뒤 세트 뒤)
            f.write("# COLLECTED %s\n" % fmt(X._ts(self._fc.t.strftime("%Y-%m-%dT%H:%M:%SZ")) + 5))
        self._built = True
        if e4:
            self.e4(commit=e4_commit, sign=sign)

    def pre(self, expected=NEWC, **kw):
        res, code = X.check("preflight", self.ev, expected, key_path=self.pub, exp_hash=hashes(expected), **kw)
        self.assertIs(res["operational_authorization"], False)             # 24: 모든 사례에서
        return res, code

    def post(self, expected=NEWC, **kw):
        res, code = X.check("postflight", self.ev, expected, key_path=self.pub, exp_hash=hashes(expected), **kw)
        self.assertIs(res["operational_authorization"], False)
        return res, code


class Table(Fix):
    """설계 8절 24개."""

    def test_01_old_e4_on_new_commit_is_blocked(self):
        self.build(e4=False); self.e4(commit=OLDC, sign=True)
        res, code = self.post()
        self.assertEqual((res["phase"], code), ("BLOCKED", 1))
        self.assertIn("e4_commit_mismatch", res["blocking_reasons"])
        self.assertEqual(res["e4_evidence"]["state"], "OLD_ONLY")
        self.assertFalse(res["signature_verified"])

    def test_02_two_new_jobs_is_observing(self):
        self.build(n_new=2)
        res, code = self.post()
        self.assertEqual((res["phase"], code, res["completed_unique_jobs"]), ("OBSERVING", 1, 2))
        self.assertIn("fewer_than_3_new_jobs", res["blocking_reasons"])

    def test_03_same_job_cloned_three_times_cannot_fill_three(self):
        self.build(n_new=1)
        real = X._set

        def cloned(d):
            o = real(d)
            if Path(d).name == "post":
                run = [r for r in o["rows"] if r.get("kind") == "실행" and r.get("state") in ("RUNNING", "COMPLETED")][-2:]
                o["rows"] = o["rows"] + [dict(r) for r in run] * 2
            return o
        with mock.patch.object(X, "_set", cloned):
            res, code = self.post()
        self.assertEqual(res["phase"], "OBSERVING")
        self.assertEqual(res["completed_unique_jobs"], 0)                   # 복제된 작업은 하나도 안 셈
        self.assertEqual(len(res["duplicate_attempts"]), 1)
        self.assertIn("duplicate_attempts", res["blocking_reasons"])

    def test_04_failed_job_in_window_blocks_even_with_three_done(self):
        self.build(n_new=3, new_crash=True, settle=True)
        res, code = self.post()
        self.assertEqual((res["phase"], code), ("BLOCKED", 1))
        self.assertIn("failed_or_open_in_window", res["blocking_reasons"])
        self.assertNotIn("recover_row_in_window", res["blocking_reasons"])   # settle 은 recover.jsonl 이 아니라 원장에 FAILED 줄을 남김(코드 기준)
        self.assertEqual(res["completed_unique_jobs"], 0)

    def test_05_completion_without_hub_result_is_caught(self):
        self.build(n_new=3, e4=False)
        shutil.rmtree(self.ev / "post")
        q = next((self.root / F.QUEUE_DIR).glob("*.sqlite3"))
        c = sqlite3.connect(str(q)); c.execute("DELETE FROM results WHERE rowid=(SELECT max(rowid) FROM results)"); c.commit(); c.close()
        self.snapdir("post"); self.e4()
        res, code = self.post()
        self.assertIn(res["phase"], ("ROLLBACK_REQUIRED", "BLOCKED"))
        self.assertIn("deep_mismatch", res["blocking_reasons"])

    def test_06_no_stop_evidence_stops_at_precheck_ready(self):
        self.build(e4=False)
        self.unit("old/unit.show", "active", "777", enter=self.t0 - 3000)
        res, code = self.pre()
        self.assertEqual((res["phase"], code), ("PRECHECK_READY", 1))
        self.assertIn("old_runner_not_stopped", res["blocking_reasons"])

    def test_07_source_changing_during_check_is_unknown(self):
        self.build()
        real = X.c3_count_check.collect

        def touching(root, deep=False):
            out = real(root, deep=deep)
            f = self.ev / "new" / "heads.ls"
            f.write_text(f.read_text(encoding="utf-8") + "x\n", encoding="utf-8")
            return out
        with mock.patch.object(X.c3_count_check, "collect", touching):
            res, code = self.post()
        self.assertEqual((res["phase"], code), ("UNKNOWN", 2))
        self.assertIn("evidence_changed_during_check", res["blocking_reasons"])

    def test_08_evidence_from_another_epoch_is_blocked(self):
        self.build(sign=True)
        (self.ev / "index.json").write_text(json.dumps({"epoch": "f" * 64, "expected_runner": NEWC}), encoding="utf-8")
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("evidence_from_previous_epoch", res["blocking_reasons"])

    def test_09_normal_swap_reaches_each_stage_and_never_authorizes(self):
        self.build()
        res, code = self.pre()
        self.assertEqual((res["phase"], code), ("STOP_CONFIRMED", 0), res["blocking_reasons"])
        res, code = self.post()
        self.assertEqual((res["phase"], code, res["completed_unique_jobs"]), ("E4_READY", 0, 3), res["blocking_reasons"])
        self.assertTrue(res["runner_match"])
        self.assertFalse(res["signature_verified"])                          # 서명은 사람 몫
        self.e4(sign=True)
        res, code = self.post()
        self.assertEqual((res["phase"], code), ("SIGNED", 0), res["blocking_reasons"])
        self.assertTrue(res["signature_verified"])

    def test_10_dropin_or_non_git_install_stops_at_e4_pending(self):
        self.build()
        self.unit("new/unit.show", "active", "4242", enter=self.t0, dropin="/etc/systemd/system/hq-c3-runner.service.d/x.conf")
        res, code = self.post()
        self.assertEqual((res["phase"], code), ("E4_PENDING", 1))
        self.assertIn("install_form_not_e4_capable", res["blocking_reasons"])

    def test_11_process_older_than_code_file_is_rollback_required(self):
        self.build()
        self.code("new/code.sha256", NEWC, mtime=self.t0 + 60)               # 가동 뒤에 파일이 바뀜(도는 코드는 옛 것)
        res, _ = self.post()
        self.assertEqual(res["phase"], "ROLLBACK_REQUIRED")
        self.assertIn("process_older_than_code", res["blocking_reasons"])
        self.assertFalse(res["runner_match"])

    def test_12_rows_between_boundary_and_activation_are_blocked(self):
        self.build()
        self.unit("new/unit.show", "active", "4242", enter=self.t0 + 3600)   # 가동 시각이 새 작업 줄보다 늦음 = 그 사이 누가 썼는지 모름
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("rows_before_current_activation", res["blocking_reasons"])

    def test_13_post_set_not_an_extension_of_boundary(self):
        self.build()
        real = X._set

        def mixed(d):
            o = real(d)
            if Path(d).name == "post":
                o["rows"] = [dict(o["rows"][0], note="다른 계보")] + o["rows"][1:]
            return o
        with mock.patch.object(X, "_set", mixed):
            res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("ledger_not_extension_of_boundary", res["blocking_reasons"])

    def test_14_one_file_from_another_time_breaks_the_set_hash(self):
        self.build()
        f = self.ev / "post" / "var/lib/hq-c3/stores/finance.jsonl"
        f.write_text(f.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("set_hash_mismatch", res["blocking_reasons"])

    def test_14b_meta_set_hash_rewritten_is_caught(self):
        self.build()
        m = self.ev / "post" / "META.json"
        j = json.loads(m.read_text(encoding="utf-8")); j["set_sha256"] = "0" * 64
        m.write_text(json.dumps(j), encoding="utf-8")
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("set_hash_mismatch", res["blocking_reasons"])

    def test_15_boundary_with_open_attempt_is_blocked(self):
        self.build(n_old=1, old_crash=True, n_new=0, e4=False)
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("boundary_has_open_attempt", res["blocking_reasons"])

    def test_16_kill_carry_marker_blocks(self):
        self.build()
        (self.ev / "new" / "heads.ls").write_text("finance.head\nmemory.head\nqueue.anchor\nkill-carry.json\n", encoding="utf-8")
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("kill_carry_pending", res["blocking_reasons"])

    def test_17_expired_shadow_approval_is_blocked(self):
        self.build()
        (self.ev / "approval" / "shadow.json").write_text(json.dumps({"until": (T.TODAY - datetime.timedelta(days=1)).isoformat()}), encoding="utf-8")
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("approval_expired", res["blocking_reasons"])

    def test_18_e4_collected_before_activation_is_blocked(self):
        self.build(e4=False); self.e4(facts_at=self.t0 - 5)
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("e4_before_activation", res["blocking_reasons"])

    def test_19_signature_numbers_15_to_19_cannot_be_reused(self):
        self.build(e4=False); self.seq = 14; self.e4(sign=True)
        res, _ = self.post()
        self.assertEqual(res["phase"], "E4_READY")
        self.assertIn("signature_number_reused", res["blocking_reasons"])
        self.assertFalse(res["signature_verified"])

    def test_20_bundle_commit_or_tool_sha_as_expected_is_refused(self):
        self.build()
        res, code = self.post(expected=hashes(NEWC)["tools/c2_host.py"][:40])   # tool_sha 앞 40자를 실행기 SHA 로 넣음
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("runner_commit_mismatch", res["blocking_reasons"])
        res, _ = X.check("postflight", self.ev, NEWC.upper(), exp_hash=hashes(NEWC))
        self.assertEqual(res["phase"], "BLOCKED")

    def test_21_recover_row_in_window_blocks(self):
        self.build(recover=True)
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("recover_row_in_window", res["blocking_reasons"])

    def test_22_retry_attempt_a2_is_not_counted(self):
        self.build(n_new=3)
        real = X._set

        def retried(d):
            o = real(d)
            if Path(d).name == "post":
                last = [r for r in o["rows"] if r.get("kind") == "실행" and r.get("state") == "RUNNING"][-1]
                o["rows"] = o["rows"] + [dict(last, attempt=last["attempt"] + "x2")]
            return o
        with mock.patch.object(X, "_set", retried):
            res, _ = self.post()
        self.assertEqual((res["phase"], res["completed_unique_jobs"]), ("OBSERVING", 2))
        self.assertEqual(len(res["duplicate_attempts"]), 1)

    def test_23_missing_expected_commit_object_is_unknown(self):
        self.build()
        (self.ev / "index.json").write_text(json.dumps({"epoch": "x", "expected_runner": "c" * 40}), encoding="utf-8")
        res, code = X.check("postflight", self.ev, "c" * 40, key_path=self.pub)   # 도구 저장소에 없는 커밋
        self.assertEqual((res["phase"], code), ("UNKNOWN", 2))
        self.assertIn("missing:expected_commit_object", res["blocking_reasons"])

    def test_missing_boundary_blocks(self):
        self.build()
        shutil.rmtree(self.ev / "boundary")
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("boundary_missing", res["blocking_reasons"])

    def test_tool_never_writes_to_evidence(self):
        self.build(sign=True)
        before = X._snapshot(self.ev)
        self.post(); self.pre()
        self.assertEqual(X._snapshot(self.ev), before)

    def test_cli_json_has_every_field(self):
        self.build()
        out = []
        with mock.patch("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))):
            with mock.patch.object(X, "expected_hashes", lambda repo, c: hashes(c)):
                code = X.main(["--postflight", "--evidence-dir", str(self.ev), "--expected-runner", NEWC, "--approver-key", str(self.pub), "--json"])
        j = json.loads(out[0])
        self.assertEqual(code, 0)
        for k in X.FIELDS:
            self.assertIn(k, j)


class UnitClass(unittest.TestCase):
    """A-2 설계 3절 판정표: Result 하나로 HALT·RESTART_LIMIT 를 가르지 않는다(같은 Result=exit-code 한 쌍)."""

    def test_table(self):
        C = X.classify_unit
        run = {"ActiveState": "active", "SubState": "running", "MainPID": "100", "NRestarts": "0", "Result": "success"}
        self.assertEqual(C(run), "RUNNING")
        self.assertEqual(C(dict(run, NRestarts="2"), prev_restarts=1), "RESTARTED")
        self.assertEqual(C({"ActiveState": "activating", "SubState": "auto-restart", "MainPID": "0", "ExecMainStatus": "4", "Result": "exit-code"}), "RESTART_SCHEDULED")
        halt = {"ActiveState": "failed", "SubState": "failed", "MainPID": "0", "ExecMainStatus": "3", "Result": "exit-code"}
        limit = {"ActiveState": "failed", "SubState": "failed", "MainPID": "0", "ExecMainStatus": "4", "Result": "exit-code"}
        self.assertEqual((C(halt), C(limit)), ("HALT", "RESTART_LIMIT"))      # 같은 Result 인데 다르게 분류돼야 함
        self.assertEqual(C(dict(limit, Result="start-limit-hit")), "RESTART_LIMIT")
        stop = {"ActiveState": "inactive", "SubState": "dead", "MainPID": "0", "ExecMainStatus": "0", "Result": "success"}
        self.assertEqual((C(stop, stop_recorded=True), C(stop)), ("STOPPED_CLEAN", "STOPPED_UNEXPECTED"))
        self.assertEqual(C(dict(run, ExecStart="/bin/sh -c sleep 99")), "NOT_RUNNER")
        self.assertEqual(C({"ActiveState": "active"}), "UNKNOWN")
        self.assertEqual(C({}), "UNKNOWN")


class ReturnPath(unittest.TestCase):
    """A-4 5절: 복귀 길 고르는 순서. '2번(B)이 되는데 A 로 간 경우'는 불필요한 되감기라 실패."""

    @staticmethod
    def choose(kill_carried, count_ok, open_n, deep_n, chain_ok=True, b_plus_failed=False):
        if kill_carried:
            return "STOP_PERSON"
        if count_ok and open_n == 0 and deep_n == 0 and chain_ok:
            return "B"
        if open_n and deep_n == 0 and chain_ok and not b_plus_failed:
            return "B+"
        return "A"

    def test_rule(self):
        C = self.choose
        self.assertEqual(C(True, True, 0, 0), "STOP_PERSON")
        self.assertEqual(C(False, True, 0, 0), "B")                 # 새 실행기가 3건 정상 완료한 뒤에도 B(복원 없이)
        self.assertEqual(C(False, True, 1, 0), "B+")
        self.assertEqual(C(False, False, 0, 2), "A")
        self.assertEqual(C(False, True, 1, 0, b_plus_failed=True), "A")
        self.assertNotEqual(C(False, True, 0, 0), "A")              # B 가 되는데 A 는 실패


GOOD = ("E4_READY", "SIGNED")


class Audit(Fix):
    """Fable 내부 감사 1차 반례(a1~a10)를 같은 뜻으로 옮김: 막아야 할 증거 조합이 통과하면 안 된다."""

    def test_a1_postflight_without_old_stop_evidence(self):
        self.build(); shutil.rmtree(self.ev / "old")
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)

    def test_a1b_old_runner_still_alive(self):
        self.build()
        (self.ev / "old" / "pgrep.txt").write_text("1234 /usr/bin/python3 -I /opt/hq/old/tools/c3_runner.py run\n", encoding="utf-8")
        self.unit("old/unit.show", "active", "1234", enter=self.t0 - 7200)
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("old_runner_not_stopped", res["blocking_reasons"])

    def test_a2_new_unit_failed(self):
        self.build(); self.unit("new/unit.show", "failed", "0", enter=self.t0)
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("new_runner_not_active", res["blocking_reasons"])

    def test_a3_activation_time_missing(self):
        self.build()
        p = self.ev / "new" / "unit.show"
        p.write_text("".join(l for l in p.read_text(encoding="utf-8").splitlines(True) if not l.startswith("ActiveEnterTimestamp")), encoding="utf-8")
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)

    def test_a4_local_timezone_is_unknown(self):
        self.build()
        kst = datetime.datetime.fromtimestamp(self.t0, datetime.timezone(datetime.timedelta(hours=9))).strftime("%a %Y-%m-%d %H:%M:%S KST")
        p = self.ev / "new" / "unit.show"
        p.write_text("".join(("ActiveEnterTimestamp=%s\n" % kst) if l.startswith("ActiveEnterTimestamp") else l for l in p.read_text(encoding="utf-8").splitlines(True)), encoding="utf-8")
        res, code = self.post()
        self.assertEqual((res["phase"], code), ("UNKNOWN", 2))

    def test_a5_e4_fingerprint_not_registered(self):
        self.build(e4=False)
        self.e4()
        for k in X.KINDS:
            f = self.ev / "e4" / ("e-%s-e4.json" % k); j = json.loads(f.read_text(encoding="utf-8")); j["fingerprint"] = "f" * 64
            f.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("e4_fingerprint_not_registered", res["blocking_reasons"])

    def test_a6_e4_results_from_another_facts_file(self):
        self.build()
        f = self.ev / "e4" / "facts.json"
        f.write_text(f.read_text(encoding="utf-8") + " ", encoding="utf-8")        # 같은 커밋으로 새로 수집한 사실 파일(해시가 다름)
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("e4_not_bound_to_facts", res["blocking_reasons"])

    def test_a7_service_user_must_match(self):
        self.build()
        p = self.ev / "new" / "unit.show"
        p.write_text(p.read_text(encoding="utf-8").replace("User=hq-c3-run", "User=root"), encoding="utf-8")
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("service_user_mismatch", res["blocking_reasons"])

    def test_a8_same_size_same_mtime_content_change_is_unknown(self):
        self.build()
        p = self.ev / "approval" / "shadow.json"
        st, orig = p.stat(), p.read_bytes()
        real = X.c3_count_check.collect

        def touching(root, deep=False):
            out = real(root, deep=deep)
            p.write_bytes(orig.replace(b"2", b"3", 1)); os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
            return out
        with mock.patch.object(X.c3_count_check, "collect", touching):
            res, _ = self.post()
        self.assertEqual(res["phase"], "UNKNOWN")

    def test_a9_exec_dir_not_bound_to_code_listing(self):
        self.build()
        p = self.ev / "new" / "unit.show"
        p.write_text(p.read_text(encoding="utf-8").replace(EXEC_DIR, "/opt/hq/ELSEWHERE"), encoding="utf-8")
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("exec_dir_mismatch", res["blocking_reasons"])

    def test_a10_three_jobs_within_seconds_are_not_independent(self):
        self.build()
        real = X._set

        def squeezed(d):
            o = real(d)
            if Path(d).name == "post":
                n = len(real(self.ev / "boundary")["rows"])
                t = None
                for r in o["rows"][n:]:
                    t = t or r["at"]
                    r["at"] = t                                              # 전부 같은 시각으로
            return o
        with mock.patch.object(X, "_set", squeezed):
            res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("jobs_too_close", res["blocking_reasons"])

    def test_a10b_spacing_with_fake_clock_is_independent(self):
        self.build()
        rows = [r for r in X._set(self.ev / "post")["rows"] if r.get("state") == "RUNNING"][-3:]
        self.assertGreaterEqual(X._ts(rows[-1]["at"]) - X._ts(rows[0]["at"]), 900)    # 시험 도우미가 가짜 시계로 간격을 벌렸는지
        self.assertEqual(self.post()[0]["phase"], "E4_READY")


class Omission(Fix):
    """판정표 조건마다 '그 칸을 증거에서 뺐을 때 통과하면 안 됨'(없는 검사를 드러내는 누락 시험)."""

    def _drop_line(self, rel, prefix):
        p = self.ev / rel
        p.write_text("".join(l for l in p.read_text(encoding="utf-8").splitlines(True) if not l.startswith(prefix)), encoding="utf-8")

    def _drop_key(self, rel, key):
        p = self.ev / rel
        j = json.loads(p.read_text(encoding="utf-8")); j.pop(key, None)
        p.write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")

    def _check(self, label, mutate, bad=GOOD):
        self.build(sign=True)
        self.assertEqual(self.post()[0]["phase"], "SIGNED", "빼기 전 기준 증거가 통과해야 이 시험이 뜻이 있음")
        mutate()
        res, _ = self.post()
        self.assertNotIn(res["phase"], bad, "%s 를 뺐는데 통과: %s" % (label, res["blocking_reasons"]))

    def test_every_required_evidence_item(self):
        items = []
        for rel in ("index.json", "old/unit.show", "old/pgrep.txt", "approval/shadow.json", "new/unit.show", "new/code.sha256", "new/heads.ls",
                    "e4/facts.json", "boundary", "post") + tuple("e4/e-%s-e4.json" % k for k in X.KINDS):
            items.append((rel, lambda rel=rel: (shutil.rmtree if (self.ev / rel).is_dir() else os.unlink)(self.ev / rel)))
        for key in ("ActiveState", "MainPID", "ActiveEnterTimestamp", "User", "ExecStart", "DropInPaths"):
            items.append(("new/unit.show:" + key, lambda key=key: self._drop_line("new/unit.show", key + "=")))
        for key in ("ActiveEnterTimestamp", "InactiveEnterTimestamp", "SubState"):
            items.append(("old/unit.show:" + key, lambda key=key: self._drop_line("old/unit.show", key + "=")))
        items.append(("new/unit.show:SubState", lambda: self._drop_line("new/unit.show", "SubState=")))
        items.append(("new/unit.show:# COLLECTED", lambda: self._drop_line("new/unit.show", "# COLLECTED ")))
        items.append(("new/code.sha256:수정시각 열", lambda: (self.ev / "new" / "code.sha256").write_text(
            "\n".join(l if l.startswith("#") else "  ".join(l.split()[:2]) for l in (self.ev / "new" / "code.sha256").read_text(encoding="utf-8").splitlines()) + "\n", encoding="utf-8")))
        for key in ("ActiveState", "MainPID"):
            items.append(("old/unit.show:" + key, lambda key=key: self._drop_line("old/unit.show", key + "=")))
        for pre in ("# DIR ", "# HEAD ", "# STATUS ") + tuple(p + "  " for p in []):
            items.append(("new/code.sha256:" + pre.strip(), lambda pre=pre: self._drop_line("new/code.sha256", pre)))
        for path in PATHS:
            items.append(("new/code.sha256:" + path, lambda path=path: (self.ev / "new" / "code.sha256").write_text(
                "".join(l for l in (self.ev / "new" / "code.sha256").read_text(encoding="utf-8").splitlines(True) if "  " + path + "  " not in l), encoding="utf-8")))
        for key in ("commit", "collected_at"):
            items.append(("facts:" + key, lambda key=key: self._drop_key("e4/facts.json", key)))
        for key in ("result", "tool", "kind", "commit", "fingerprint", "tool_sha"):
            items.append(("e4 result:" + key, lambda key=key: self._drop_key("e4/e-sign-e4.json", key)))
        failed = []
        for label, mutate in items:
            with self.subTest(label):
                shutil.rmtree(self.tmp / "evidence", ignore_errors=True)
                self.setUp_evidence()
                try:
                    self._check(label, mutate)
                except AssertionError as e:
                    failed.append(str(e)[:120])
                    raise
        self.assertGreaterEqual(len(items), 40)

    def test_non_utc_old_unit_time_is_unknown(self):
        self.build()
        p = self.ev / "old" / "unit.show"
        p.write_text(p.read_text(encoding="utf-8").replace(" UTC", " KST"), encoding="utf-8")
        res, code = self.post()
        self.assertEqual((res["phase"], code), ("UNKNOWN", 2))

    def test_preflight_non_utc_or_missing_stop_time_is_not_stop_confirmed(self):
        self.build()
        p = self.ev / "old" / "unit.show"; orig = p.read_text(encoding="utf-8")
        p.write_text(orig.replace(" UTC", " KST"), encoding="utf-8")
        self.assertNotEqual(self.pre()[0]["phase"], "STOP_CONFIRMED")
        p.write_text("".join(l for l in orig.splitlines(True) if not l.startswith("InactiveEnterTimestamp")), encoding="utf-8")
        self.assertNotEqual(self.pre()[0]["phase"], "STOP_CONFIRMED")

    def test_new_unit_substate_not_running_is_blocked(self):
        self.build()
        p = self.ev / "new" / "unit.show"
        p.write_text(p.read_text(encoding="utf-8").replace("SubState=running", "SubState=exited"), encoding="utf-8")
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("new_runner_not_active", res["blocking_reasons"])

    def test_ledger_py_is_hashed_and_a_missing_listing_line_blocks(self):
        self.assertIn("dashboard/ledger.py", X.CODE_FILES)
        self.build()
        p = self.ev / "new" / "code.sha256"
        p.write_text("".join(l for l in p.read_text(encoding="utf-8").splitlines(True) if "  dashboard/ledger.py  " not in l), encoding="utf-8")
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("runner_file_mismatch", res["blocking_reasons"])

    def test_unreadable_ledger_row_time_is_unknown_not_zero(self):
        self.build()
        real = X._set

        def garbled(d):
            o = real(d)
            if Path(d).name == "post":
                n = len(real(self.ev / "boundary")["rows"])
                for r in o["rows"][n:]:
                    r["at"] = "어제 오후 3시"
                    break
            return o
        with mock.patch.object(X, "_set", garbled):
            res, code = self.post()
        self.assertEqual((res["phase"], code), ("UNKNOWN", 2))
        self.assertIn("missing:row_time", res["blocking_reasons"])

    def test_boundary_without_created_at_is_blocked(self):
        self.build()
        real = X._set

        def no_created(d):
            o = real(d)
            if Path(d).name == "boundary":
                o["created_at"] = None
            return o
        with mock.patch.object(X, "_set", no_created):
            res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("missing:boundary_created_at", res["blocking_reasons"])

    def test_r3_c1_approval_until_not_a_date(self):
        self.build()
        for bad in (None, "None", "내일", "2026-13-40"):
            (self.ev / "approval" / "shadow.json").write_text(json.dumps({"until": bad}), encoding="utf-8")
            self.assertNotIn(self.post()[0]["phase"], GOOD, bad)

    def test_r3_c2_count_check_without_deep_is_not_evidence(self):
        self.build()
        p = self.ev / "old" / "count_deep.json"; j = json.loads(p.read_text(encoding="utf-8")); j.pop("deep", None)
        p.write_text(json.dumps(j), encoding="utf-8")
        res, _ = self.pre()
        self.assertNotEqual(res["phase"], "STOP_CONFIRMED")
        self.assertIn("missing:old_count_deep", res["blocking_reasons"])

    def test_r3_c4_empty_heads_listing(self):
        self.build()
        (self.ev / "new" / "heads.ls").write_text("", encoding="utf-8")
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("missing:new_heads", res["blocking_reasons"])

    def test_r3_c5_main_pid_not_a_number(self):
        self.build()
        p = self.ev / "new" / "unit.show"
        p.write_text(p.read_text(encoding="utf-8").replace("MainPID=4242", "MainPID=n/a"), encoding="utf-8")
        self.assertNotIn(self.post()[0]["phase"], GOOD)

    def test_binding_note_is_always_in_the_output(self):
        self.build()
        res, _ = self.post()
        self.assertEqual(res["phase"], "E4_READY")
        self.assertIn("시각으로 못 묶음", res["e4_evidence"]["binding_note"])

    def test_stale_unit_state_before_post_set_is_blocked(self):
        self.build()
        p = self.ev / "new" / "unit.show"
        p.write_text(p.read_text(encoding="utf-8") + "# COLLECTED %s\n" % fmt(self.t0 + 1), encoding="utf-8")
        res, _ = self.post()
        self.assertNotIn(res["phase"], GOOD)
        self.assertIn("unit_state_older_than_post_set", res["blocking_reasons"])

    def test_signed_ledger_missing_is_not_signed(self):
        self._check("signed.jsonl", lambda: (self.ev / "signed.jsonl").unlink(), bad=("SIGNED",))

    def setUp_evidence(self):
        self.ev = self.tmp / "evidence"
        for d in ("old", "new", "staged", "approval", "e4"):
            (self.ev / d).mkdir(parents=True)
        shutil.rmtree(self.root / F.BASE, ignore_errors=True); shutil.rmtree(self.root / F.HEADS, ignore_errors=True)
        for d in (F.QUEUE_DIR, F.BASE + "/ledger", F.BASE + "/stores", F.HEADS):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        R.keygen(self.root / F.KEYS) if not (self.root / F.KEYS).exists() else None


class Collect(Fix):
    """서버 수집 하위 명령(collect): 출력 모양이 점검기 입력과 맞고, 읽기 전용이며, 덮어쓰지 않는다."""

    SHOW = ("ActiveState=active\nSubState=running\nMainPID=4242\nExecMainStatus=0\nResult=success\nNRestarts=0\nUser=hq-c3-run\n"
            "ExecStart={ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I %s/tools/c3_runner.py run ; }\nDropInPaths=\n"
            "ActiveEnterTimestamp=Wed 2026-12-30 10:00:00 UTC\nInactiveEnterTimestamp=\n")

    def fake_run(self, calls):
        def run(argv, env_extra=None):
            calls.append(list(argv))
            if argv[0] == "systemctl":
                return 0, self.SHOW % EXEC_DIR
            if argv[0] == "pgrep":
                return 1, ""
            if argv[0] == "git" and "rev-parse" in argv:
                return 0, "%s\n" % NEWC
            if argv[0] == "git" and "status" in argv:
                return 0, ""
            raise AssertionError("허용 안 된 외부 명령: %r" % argv)
        return run

    def test_c6_pgrep_error_is_not_evidence_and_missing_heads_dir_refused(self):
        with self.assertRaises(SystemExit):
            X.collect_pgrep(lambda argv, env_extra=None: (2, ""))
        self.assertEqual(X.collect_pgrep(lambda argv, env_extra=None: (1, "")), "")
        with self.assertRaises(SystemExit):
            X.collect_stage("new", self.tmp / "o2", root=self.tmp / "nothing", code_dir=self.tmp, run=self.fake_run([]))

    def test_unit_output_is_parseable_by_the_checker(self):
        out = X.collect_unit("hq-c3-runner.service", self.fake_run([]), now=lambda: "Wed 2026-12-30 10:05:00 UTC")
        p = self.tmp / "u.show"; p.write_text(out, encoding="utf-8")
        kv = X._kv(p)
        self.assertEqual(kv["User"], "hq-c3-run")
        self.assertEqual(X._ts(kv["ActiveEnterTimestamp"]), X._ts("Wed 2026-12-30 10:00:00 UTC"))
        self.assertEqual(X._collected(p), X._ts("Wed 2026-12-30 10:05:00 UTC"))
        self.assertEqual(X.classify_unit(kv), "RUNNING")

    def test_only_read_only_commands_with_utc_and_property_list(self):
        calls = []
        X.collect_unit("hq-c3-runner.service", self.fake_run(calls))
        self.assertEqual(calls[0][:3], ["systemctl", "show", "hq-c3-runner.service"])
        self.assertTrue(all(a.startswith("--property=") for a in calls[0][3:]))
        self.assertIn("--property=InactiveEnterTimestamp", calls[0])
        src = Path(X.__file__).read_text(encoding="utf-8")
        seg = src[src.index("# ---------- 서버 증거 수집"):src.index("def main(")]
        for bad in ("systemctl\", \"start", "restart", "daemon-reload", "kill\"", "rm ", "unlink", "rmtree", "os.remove", "chmod(0o7", "urlopen", "socket"):
            self.assertNotIn(bad, seg, "수집 구간에 쓰기·변경 흔적: %s" % bad)

    def test_code_listing_matches_expected_hash_convention(self):
        import subprocess
        repo = self.tmp / "gitrepo"
        for rel in list(X.CODE_FILES) + ["hq_core/a.py", "hq_core/sub/b.txt"]:
            f = repo / rel; f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(((Path(X.ROOT) / rel).read_bytes() if (Path(X.ROOT) / rel).is_file() else b"x\r\n") + (b"" if rel.startswith("hq_core") else b""))
        g = lambda *a: subprocess.run(["git", "-C", str(repo)] + list(a), capture_output=True, check=True)
        g("init", "-q"); g("config", "user.email", "t@example.invalid"); g("config", "user.name", "t")
        g("add", "-f", "-A", "--", "."); (repo / ".gitignore").write_text("__pycache__/\n"); g("add", ".gitignore"); g("commit", "-q", "-m", "x")
        (repo / "hq_core" / "__pycache__").mkdir(); (repo / "hq_core" / "__pycache__" / "z.pyc").write_bytes(b"junk")     # 커밋 뒤 생긴 캐시
        head = g("rev-parse", "HEAD").stdout.decode().strip()
        text = X.collect_code(repo)
        p = self.tmp / "c.sha256"; p.write_text(text, encoding="utf-8")
        c = X._code(p)
        self.assertEqual((c["head"], c["status"], c["dir"]), (head, "clean", str(repo.resolve())))
        want = X.expected_hashes(repo, head)
        bad = [k for k, v in (want or {}).items() if c["files"].get(k, (None,))[0] != v]
        self.assertTrue(want and not bad, "기대 해시 규약과 다름: %s" % bad)
        self.assertNotIn("hq_core/__pycache__/z.pyc", c["files"])
        self.assertTrue(all(isinstance(m, int) for _, m in c["files"].values()))
        (repo / "tools").mkdir(exist_ok=True); (repo / "tools" / "c3_runner.py").write_bytes(b"changed")
        p.write_text(X.collect_code(repo), encoding="utf-8")
        self.assertEqual(X._code(p)["status"], "dirty")                       # 파일이 바뀌면 dirty

    def test_stage_writes_only_under_out_and_refuses_overwrite(self):
        out = self.tmp / "evout"; calls = []
        code = self.tmp / "codedir"; (code / "hq_core").mkdir(parents=True); (code / "tools").mkdir()
        (code / "tools" / "c3_runner.py").write_text("x", encoding="utf-8")
        before = X._snapshot(self.root)
        made = X.collect_stage("staged", out, root=self.root, code_dir=code, run=self.fake_run(calls))
        self.assertEqual(made, ["staged/code.sha256"])
        self.assertEqual(X._snapshot(self.root), before)                       # 운영 뿌리(가짜) 불변
        with self.assertRaises(SystemExit):
            X.collect_stage("staged", out, root=self.root, code_dir=code, run=self.fake_run(calls))   # 덮어쓰지 않음

    def test_old_stage_files_feed_the_preflight_check(self):
        self.build(); ev = self.ev
        for name in ("old", "approval"):
            shutil.rmtree(ev / name)
        calls = []
        old_run = self.fake_run(calls)

        def run(argv, env_extra=None):
            if argv[0] == "systemctl":
                return 0, ("ActiveState=inactive\nSubState=dead\nMainPID=0\nExecMainStatus=0\nResult=success\nNRestarts=0\nUser=hq-c3-run\n"
                           "ExecStart=\nDropInPaths=\nActiveEnterTimestamp=%s\nInactiveEnterTimestamp=%s\n" % (fmt(self.t0 - 7200), fmt(self.t0 - 5)))
            return old_run(argv, env_extra)
        made = X.collect_stage("old", ev, root=self.root, code_dir=self.tmp, run=run)
        self.assertIn("old/count_deep.json", made)
        self.assertIn("old/stop_state.json", made)
        kv = X._kv(ev / "old" / "unit.show")
        self.assertEqual(X._ts(kv["InactiveEnterTimestamp"]), self.t0 - 5)
        ss = json.loads((ev / "old" / "stop_state.json").read_text(encoding="utf-8"))
        self.assertIs(ss["kill"], False)
        deep = json.loads((ev / "old" / "count_deep.json").read_text(encoding="utf-8"))
        self.assertEqual(deep["verdict"], "OK")


class Rehearsal(Fix):
    """A-4 교체 통합 리허설: 정상 1 + 실패 전환. 기존 데이터·증거가 남는지(스냅샷 불변)."""

    def live(self):
        return X._snapshot(self.root / F.BASE, self.root / F.HEADS)

    def test_s1_new_runner_never_started(self):
        self.build(n_new=0, e4=False)
        (self.ev / "new" / "unit.show").unlink()
        shutil.rmtree(self.ev / "post")
        before = self.live()
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertEqual(self.live(), before)

    def test_s2_started_but_no_job_yet(self):
        self.build(n_new=0, e4=False)
        res, _ = self.post()
        self.assertEqual((res["phase"], res["completed_unique_jobs"]), ("NEW_STARTED", 0))

    def test_s3_partial_record_then_crash_never_reruns(self):
        self.build(n_new=1, new_crash=True, e4=False)
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("failed_or_open_in_window", res["blocking_reasons"])
        r = self.started()
        with self.assertRaisesRegex(R.Halt, "끝나지 않은 시도"):
            r.tick()

    def test_s4_one_good_job_then_failure(self):
        self.build(n_new=1, e4=False)
        res, _ = self.post()
        self.assertEqual((res["phase"], res["completed_unique_jobs"]), ("OBSERVING", 1))

    def test_s5_backup_failure_keeps_live_data(self):
        r = self.started(); self.jobs(r, 2); r.close(); self.runners.remove(r)
        self.snapdir("boundary")
        before = self.live()
        with self.assertRaisesRegex(R.Halt, "이미 있음"):
            self.snapdir("boundary")
        self.assertEqual(self.live(), before)

    def test_s6_restore_refused_when_backup_is_behind_evidence(self):
        self.build(e4=False)
        ev = self.tmp / "live_aside"; ev.mkdir()
        for rel in ("var/lib/hq-c3", "var/lib/hq-c3-heads"):
            shutil.move(str(self.root / rel), str(ev / rel.replace("/", "_")))
        moved = X._snapshot(ev)
        with self.assertRaisesRegex(R.Halt, "뒤처짐"):
            R.restore_set(self.root, self.ev / "boundary", evidence=ev / "var_lib_hq-c3")
        self.assertEqual(X._snapshot(ev), moved)

    def test_s7_after_rollback_new_evidence_is_dead(self):
        self.build(sign=True)
        ev = self.tmp / "live_aside"; ev.mkdir()
        for rel in ("var/lib/hq-c3", "var/lib/hq-c3-heads"):
            shutil.move(str(self.root / rel), str(ev / rel.replace("/", "_")))
        R.restore_set(self.root, self.ev / "boundary", evidence=ev / "var_lib_hq-c3", accept_rewind=True, reason="합성 시험: 구버전 복귀")
        self.assertTrue(R.backup_set(self.root, self.tmp / "after_rollback")["ok"])
        shutil.rmtree(self.ev / "post"); shutil.copytree(self.tmp / "after_rollback", self.ev / "post")
        self.code("new/code.sha256", OLDC, mtime=self.t0 - 100)               # 구버전이 돌고 있음
        res, _ = self.post()
        self.assertNotIn(res["phase"], ("E4_READY", "SIGNED"))
        self.assertEqual(res["completed_unique_jobs"], 0)

    def test_s8_code_changed_after_evidence(self):
        self.build()
        self.code("new/code.sha256", "d" * 40, mtime=self.t0 - 100)           # E4 는 NEW 로 만들었는데 설치된 코드는 다른 커밋
        res, _ = self.post()
        self.assertIn(res["phase"], ("ROLLBACK_REQUIRED", "BLOCKED"))
        self.assertFalse(res["runner_match"])
        self.assertIn("runner_file_mismatch", res["blocking_reasons"])

    # ---- A-4 판정기준에서 추가 ----
    def test_f4_after_b_plus_the_old_runner_resumes_and_first_era_evidence_is_dead(self):
        """새 실행기 3건 뒤 실패 → B+(settle) → 옛 실행기로 이어 돎(복원 없음) → 두 번째 경계 → 첫 시대 증거를 다시 내면 차단."""
        self.build(n_new=3, new_crash=True, settle=True, sign=True)
        first_index = (self.ev / "index.json").read_text(encoding="utf-8")
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")                               # 창 안에 FAILED 줄
        shutil.rmtree(self.ev / "boundary")
        r = self.started(); self.jobs(r, 1); r.close(); self.runners.remove(r)   # 옛 실행기가 이어서 1건(복원 없이)
        self.snapdir("boundary")                                                 # 두 번째 시대의 경계
        (self.ev / "index.json").write_text(first_index, encoding="utf-8")      # 증거 색인은 첫 시대 것 그대로
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("evidence_from_previous_epoch", res["blocking_reasons"])
        self.assertFalse(res["signature_verified"])

    def test_old_runner_active_after_boundary_ends_the_era(self):
        self.build(sign=True)
        self.unit("old/unit.show", "active", "55", enter=self.t0 + 500)         # 경계 뒤에 옛 유닛이 다시 가동된 흔적
        res, _ = self.post()
        self.assertEqual(res["phase"], "BLOCKED")
        self.assertIn("old_runner_active_after_boundary", res["blocking_reasons"])

    def test_f8_b_code_changed_then_restarted_blocks_old_evidence(self):
        self.build(sign=True)
        self.unit("new/unit.show", "active", "9999", enter=self.t0 + 120)       # 재시작: 가동 시각이 E4 사실 수집(t0+10)보다 늦음
        self.code("new/code.sha256", "d" * 40, mtime=self.t0 + 60)
        res, _ = self.post()
        self.assertFalse(res["runner_match"])
        for why in ("runner_file_mismatch", "e4_before_activation"):
            self.assertIn(why, res["blocking_reasons"])
        self.assertNotIn(res["phase"], ("E4_READY", "SIGNED"))

    def test_common_assertions_on_a_full_cycle(self):
        """P-1 같은 작업 두 번 없음 · P-2 끝 개수 OK·열린 0·심층 0 · P-3 증거 불변 · P-4 승인 false · P-6 열린 시도 id · P-7 결과 줄 필드."""
        self.build(sign=True)
        before = X._snapshot(self.ev)
        res, _ = self.post()
        done = [r["task"] for r in R.ledger.read(self.root / F.LEDGER) if r.get("state") == "COMPLETED"]
        self.assertEqual(len(done), len(set(done)))                                       # P-1
        o = X.c3_count_check.collect(str(self.root), deep=True)
        self.assertEqual((o["verdict"], o["ledger"]["open"], o["deep"]["mismatches"]), ("OK", 0, []))   # P-2
        self.assertEqual(X._snapshot(self.ev), before)                                    # P-3
        self.assertIs(res["operational_authorization"], False)                            # P-4
        self.assertEqual(res["evidence_origin"], "READ_ONLY_COPY")                        # P-7(출처)
        self.assertEqual(res["expected_runner_commit"], NEWC)

    def test_open_attempts_are_listed_with_ids(self):
        self.build(n_new=1, new_crash=True, e4=False)
        res, _ = self.post()
        self.assertTrue(res["open_attempts"] and {"task", "attempt"} <= set(res["open_attempts"][0]))   # P-6

    def test_killswitch_marker_means_no_old_runner_start(self):
        """F6(다) 규칙을 지킨 경우: 표식이 있으면 도구가 차단 → 옛 실행기를 켜지 않으니 작업 0건. 어긴 경우(작업이 나감)는 repro/repK 의 MEASURED 기록 참조, 여기서 재현 안 함(NOT_RUN)."""
        self.build()
        (self.ev / "new" / "heads.ls").write_text("finance.head\nmemory.head\nqueue.anchor\nkill-carry.json\n", encoding="utf-8")
        res, _ = self.post()
        self.assertIn("kill_carry_pending", res["blocking_reasons"])
        self.assertEqual(res["phase"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
