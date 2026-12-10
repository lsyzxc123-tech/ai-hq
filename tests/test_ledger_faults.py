"""승인 원장 장애 시험 (사용자 12-11 02:51 P1 장애 복구): python -m unittest tests.test_ledger_faults
1 죽은 시도: 임대(ORPHAN_H) 만료와 실제 종료를 구분 — 종료는 증거(PR 머지·실행 종료)로만, 자동 재실행 없음
2 원장 끝줄 손상 (반쪽 줄·쓰레기 바이트·끝 줄 통째 잘림)
3 디스크 가득 참 (쓰기·교체 실패)
4 승인 재사용·반복 재시도 (승인 1건당 MAX_TRIES)
전부 임시 폴더·가짜 조회. 네트워크·유료 호출 없음."""
import errno
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import ledger  # noqa: E402

SHA = "a" * 40
SHA2 = "b" * 40
MSG = "cmsg_TESTUSER0000000000000001"  # 시험용 가짜 id
MSG2 = "cmsg_TESTUSER0000000000000002"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
AT = "2026-12-09T11:00:00Z"
EXP = "2026-12-10T11:00:00Z"
RUN = "https://github.com/lsyzxc123-tech/ai-hq/actions/runs/123"
TARGET = "ai-hq#152"


def appr(msg=MSG, target=TARGET, sha=SHA, cost=1, req="cmsg_card0000001"):
    return ledger.approval_entry("t1", msg, req, "승인", "user", target, sha, "PR 머지", cost, EXP, at=AT)


class Probe:
    """가짜 조회: pr = {head, state, merged} 또는 None(조회 실패), run = {status, conclusion} 또는 None."""

    def __init__(self, pr=None, run=None, pr_fail=False, run_fail=False):
        self._pr = pr or {"head": SHA, "state": "open", "merged": False, "url": "https://github.com/lsyzxc123-tech/ai-hq/pull/152"}
        self._run, self.pr_fail, self.run_fail = run, pr_fail, run_fail
        self.calls = []

    def pr(self, repo, number):
        self.calls.append(("pr", repo, number))
        return None if self.pr_fail else dict(self._pr)

    def run(self, url):
        self.calls.append(("run", url))
        if self.run_fail:
            return None
        base = {"status": "in_progress", "conclusion": None, "repo": "ai-hq", "created_at": "2026-12-09T12:00:30Z"}
        return {**base, **(self._run or {})}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "ledger.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def claim(self, attempt, now=NOW, run=None, target=TARGET, sha=SHA, cost=0.2):
        return ledger.claim_at("t1", target, sha, attempt, cost, now, path=self.path, run=run)

    def states(self):
        return [(r["attempt"], r["state"]) for r in ledger.read(self.path) if r.get("kind") == "실행"]

    def verdicts(self, now, probe):
        return [(x["attempt"], x["verdict"]) for x in ledger.ended(self.path, now=now, probe=probe)]


class DeadAttempt(Base):
    """claim 뒤 실행자가 죽은 경우. 임대 만료만으로는 풀지 않고, 종료 증거가 있을 때만 끝 줄을 쓴다."""

    def test_lease_expiry_alone_never_unlocks(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1")[0])
        p = Probe()
        self.assertEqual(self.verdicts(NOW + timedelta(minutes=10), p), [("x1", "LIVE")])  # 결과 기록 대기 중
        self.assertEqual(p.calls, [])  # 대기 중엔 조회도 안 함
        self.assertEqual(self.verdicts(NOW + timedelta(hours=1), p), [("x1", "LIVE")])
        later = NOW + timedelta(hours=7)
        self.assertEqual(self.verdicts(later, p), [("x1", "LEASE_EXPIRED")])
        self.assertEqual(ledger.reap(self.path, now=later, probe=p), [])
        self.assertEqual(self.states(), [("x1", "RUNNING")])
        ok, why = self.claim("x2", now=later)
        self.assertFalse(ok)
        self.assertIn("고아 의심 x1", why)

    def test_zombie_still_running_after_lease_is_not_ended(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1", run=RUN)[0])
        later = NOW + timedelta(hours=9)
        p = Probe(run={"status": "in_progress", "conclusion": None})  # 임대는 끝났지만 실행은 살아 있음
        self.assertEqual(self.verdicts(later, p), [("x1", "LEASE_EXPIRED")])
        self.assertEqual(ledger.reap(self.path, now=later, probe=p), [])
        self.assertFalse(self.claim("x2", now=later)[0])

    def test_merged_at_approved_sha_is_recorded_completed(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1")[0])  # 머지는 했는데 결과 기록 전에 죽음
        later = NOW + timedelta(hours=1)
        p = Probe(pr={"head": SHA, "state": "closed", "merged": True, "url": "https://github.com/lsyzxc123-tech/ai-hq/pull/152"})
        self.assertEqual(self.verdicts(later, p), [("x1", "ENDED_DONE")])
        self.assertEqual(len(ledger.reap(self.path, now=later, probe=p)), 1)
        self.assertEqual(self.states(), [("x1", "RUNNING"), ("x1", "COMPLETED")])
        last = ledger.read(self.path)[-1]
        self.assertEqual((last["via"], last["verdict"]), ("ended", "ENDED_DONE"))
        ok, why = self.claim("x2", now=later)
        self.assertFalse(ok)
        self.assertIn("이미 완료", why)  # 같은 승인으로 다시 실행 못 함
        a = ledger.audit(self.path)
        self.assertEqual((a["violations"], a["unclaimed"]), ([], []))

    def test_run_ended_and_not_merged_unlocks_but_never_reruns(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1", run=RUN)[0])
        later = NOW + timedelta(hours=1)
        p = Probe(run={"status": "completed", "conclusion": "failure"})
        self.assertEqual(self.verdicts(later, p), [("x1", "ENDED_NOT_DONE")])
        self.assertEqual(len(ledger.reap(self.path, now=later, probe=p)), 1)
        self.assertEqual(self.states(), [("x1", "RUNNING"), ("x1", "FAILED")])  # 새 RUNNING 없음 = 자동 재실행 없음
        self.assertEqual(ledger.reap(self.path, now=later, probe=p), [])  # 다시 돌려도 그대로
        self.assertEqual(len(self.states()), 2)
        self.assertTrue(self.claim("x2", now=later)[0])  # 재시도는 사람이·같은 확인(승인·만료·SHA·횟수)을 다시 거쳐서만
        a = ledger.audit(self.path)
        self.assertEqual((a["violations"], a["unclaimed"]), ([], []))

    def test_conflicts_and_lookup_failures_stay_locked(self):
        cases = [
            (Probe(pr={"head": SHA2, "state": "closed", "merged": True}), "CONFLICT"),  # 다른 SHA 로 머지됨
            (Probe(pr={"head": SHA, "state": "closed", "merged": False}), "CONFLICT"),  # 머지 없이 닫힘
            (Probe(pr_fail=True), "UNKNOWN"),
            (Probe(run_fail=True), "UNKNOWN"),
        ]
        for p, want in cases:
            with self.subTest(want=want):
                self.tearDown()
                self.setUp()
                ledger.record(appr(), self.path)
                self.assertTrue(self.claim("x1", run=RUN)[0])
                later = NOW + timedelta(hours=8)
                self.assertEqual(self.verdicts(later, p), [("x1", want)])
                self.assertEqual(ledger.reap(self.path, now=later, probe=p), [])
                self.assertEqual(self.states(), [("x1", "RUNNING")])

    def test_non_pr_target_run_ended_needs_human(self):
        ledger.record(appr(target="ai-hq:registry/units.yaml"), self.path)
        self.assertTrue(self.claim("x1", run=RUN, target="ai-hq:registry/units.yaml")[0])
        later = NOW + timedelta(hours=1)
        p = Probe(run={"status": "completed", "conclusion": "success"})
        self.assertEqual(self.verdicts(later, p), [("x1", "ENDED_UNVERIFIED")])  # 끝났지만 결과를 확인할 방법 없음
        self.assertEqual(ledger.reap(self.path, now=later, probe=p), [])

    def test_executor_result_wins_over_reap(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1", run=RUN)[0])
        ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        p = Probe(run={"status": "completed", "conclusion": "failure"})
        self.assertEqual(self.verdicts(NOW + timedelta(hours=1), p), [])  # 끝난 시도는 판정 대상 아님
        self.assertEqual(ledger.reap(self.path, now=NOW + timedelta(hours=1), probe=p), [])

    def test_run_address_is_checked(self):
        ledger.record(appr(), self.path)
        for bad in ("https://example.com/actions/runs/1", "https://github.com/other/ai-hq/actions/runs/1", RUN + " x"):
            ok, why = self.claim("x1", run=bad)
            self.assertFalse(ok, bad)
        self.assertEqual(self.states(), [])


class ReviewFixes(Base):
    """독립 검토(12-11) 지적: run 주소 바인딩·끝 줄 추가 칸 제한·손으로 쓴 claim 금액."""

    def test_run_from_other_repo_or_before_claim_is_not_evidence(self):
        for bad in ({"status": "completed", "repo": "chart-ai"}, {"status": "completed", "created_at": "2026-12-08T00:00:00Z"},
                    {"status": "completed", "created_at": None}):
            with self.subTest(bad=bad):
                self.tearDown()
                self.setUp()
                ledger.record(appr(), self.path)
                self.assertTrue(self.claim("x1", run=RUN)[0])
                later = NOW + timedelta(hours=1)
                p = Probe(run=bad)
                self.assertEqual(self.verdicts(later, p), [("x1", "UNKNOWN")])
                self.assertEqual(ledger.reap(self.path, now=later, probe=p), [])
                self.assertEqual(self.states(), [("x1", "RUNNING")])

    def test_finish_extra_cannot_override_fields(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1")[0])
        for extra in ({"state": "RUNNING"}, {"task": "other"}, {"key": "c:x:dup"}, {"via": "claim"}, {"run": RUN}):
            with self.assertRaises(ledger.LedgerError, msg=extra):
                ledger.finish("t1", "x1", "FAILED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z", extra=extra)
        self.assertEqual(self.states(), [("x1", "RUNNING")])

    def test_hand_written_claim_with_bad_amount_blocks_and_audit_flags(self):
        for bad in ("0.9", float("nan"), -100, True, "UNKNOWN", float("inf")):
            with self.subTest(bad=repr(bad)):
                self.tearDown()
                self.setUp()
                ledger.record(appr(cost=1), self.path)
                forged = ledger.attempt_entry("t1", "f1", "RUNNING", TARGET, SHA, at="2026-12-09T11:30:00Z",
                                              extra={"via": "claim", "approval_seq": 1, "approval_msg": MSG, "cost_usd": bad})
                ledger.record(forged, self.path)
                ledger.record(ledger.attempt_entry("t1", "f1", "FAILED", TARGET, SHA, at="2026-12-09T11:31:00Z"), self.path)
                ok, why = self.claim("x1", cost=0.9)
                self.assertFalse(ok)
                self.assertIn("금액 형식 불량", why)
                self.assertTrue(any("금액" in v["why"] for v in ledger.audit(self.path)["violations"]))


class Anchor(Base):
    """끝 줄 통째 잘림 자동 탐지: 원장 밖 기준점(HQ_LEDGER_ANCHOR). push 확인 뒤 anchor 로 옮기고, 모든 쓰기 전에 대조."""

    def setUp(self):
        super().setUp()
        self.anchor = Path(self.dir.name) / "anchor" / "ledger.anchor"
        self.anchor.parent.mkdir()
        self.env = mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(self.anchor)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_missing_anchor_fails_closed_until_init(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.record(appr(), self.path)
        self.assertEqual(ledger.anchor(self.path, init=True), 0)
        ledger.record(appr(), self.path)
        self.assertEqual(ledger.anchor(self.path), 1)

    def _setup_done_run(self):
        ledger.anchor(self.path, init=True)
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1")[0])
        ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        self.assertEqual(ledger.anchor(self.path), 3)  # push 확인됐다고 보고 기준점 이동
        return self.path.read_text(encoding="utf-8").splitlines(keepends=True)

    def test_tail_cut_is_blocked_on_next_write(self):
        lines = self._setup_done_run()
        self.path.write_text("".join(lines[:1]), encoding="utf-8")
        self.assertTrue(ledger.verify(self.path)[0])  # 사슬은 정상으로 보여도
        ok, why = self.claim("x2")
        self.assertFalse(ok)  # 기준점 대조로 막힘 (anchor 없을 땐 통과하던 경우)
        self.assertIn("짧음", why)
        with self.assertRaises(ledger.LedgerError):
            ledger.anchor(self.path)  # 기준점은 뒤로 안 감

    def test_tail_rewritten_same_length_is_blocked(self):
        lines = self._setup_done_run()
        self.path.write_text("".join(lines[:2]), encoding="utf-8")
        # 같은 줄 수로 다른 끝 줄을 사슬 맞춰 새로 씀 (anchor 를 잠깐 끄고)
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: ""}):
            ledger.finish("t1", "x1", "FAILED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        self.assertTrue(ledger.verify(self.path)[0])
        ok, why = self.claim("x2")
        self.assertFalse(ok)
        self.assertIn("다름", why)

    def test_push_rejected_rollback_still_works(self):
        ledger.anchor(self.path, init=True)
        ledger.record(appr(), self.path)
        ledger.anchor(self.path)  # 승인 줄 push 확인
        origin = self.path.read_text(encoding="utf-8")
        self.assertTrue(self.claim("x1")[0])  # 로컬 claim, push 거절 → 기준점 안 옮김
        self.path.write_text(origin, encoding="utf-8")  # 원격으로 되돌림
        self.assertTrue(self.claim("x1")[0])  # 다시 claim 가능 (기준점은 원격 확인분만)

    def test_bad_anchor_file_fails_closed(self):
        ledger.anchor(self.path, init=True)
        ledger.record(appr(), self.path)
        for junk in ("", "{", '{"n": "1", "hash": "x"}', '{"n": -1, "hash": "x"}', '{"n": true, "hash": "x"}'):
            with self.subTest(junk=junk):
                self.anchor.write_text(junk, encoding="utf-8")
                self.assertFalse(self.claim("x1")[0])


class TailDamage(Base):
    def setUp(self):
        super().setUp()
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1")[0])
        ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        self.good = self.path.read_text(encoding="utf-8")

    def test_half_written_last_line_blocks_everything(self):
        self.path.write_text(self.good[:-25], encoding="utf-8")  # 마지막 줄 반쪽
        self.assertFalse(ledger.verify(self.path)[0])
        ok, why = self.claim("x2")
        self.assertFalse(ok)
        self.assertIn("사슬", why)
        with self.assertRaises(ledger.LedgerError):
            ledger.record(appr(msg=MSG2), self.path)

    def test_trailing_garbage_blocks(self):
        for junk in ("\x00\x00\x00", '{"seq":', "�\n"):
            with self.subTest(junk=repr(junk)):
                self.path.write_text(self.good + junk, encoding="utf-8")
                self.assertFalse(ledger.verify(self.path)[0])
                self.assertFalse(self.claim("x2")[0])

    def test_whole_rows_cut_from_tail_pass_chain_but_not_prior_copy(self):
        lines = self.good.splitlines(keepends=True)
        self.path.write_text("".join(lines[:1]), encoding="utf-8")  # COMPLETED·RUNNING 두 줄을 통째로 자름
        self.assertTrue(ledger.verify(self.path)[0])  # 사슬만으로는 못 잡음 (알려진 한계)
        self.assertTrue(self.claim("x2")[0])  # → 이미 끝난 일을 다시 실행할 수 있게 됨
        self.path.write_text("".join(lines[:1]), encoding="utf-8")
        same, why = ledger.extends(self.good, self.path)
        self.assertFalse(same)
        self.assertIn("줄었음", why)

    def test_prior_copy_check_passes_on_normal_growth_and_catches_rewrite(self):
        ledger.record(appr(msg=MSG2, req="cmsg_card0000002"), self.path)
        self.assertTrue(ledger.extends(self.good, self.path)[0])
        lines = self.good.splitlines(keepends=True)
        lines[0] = lines[0].replace("PR 머지", "PR 머지 ")
        self.assertFalse(ledger.extends("".join(lines), self.path)[0])

    def test_truncated_to_empty_fails_closed(self):
        self.path.write_text("", encoding="utf-8")
        self.assertTrue(ledger.verify(self.path)[0])
        ok, why = self.claim("x2")
        self.assertFalse(ok)  # 승인 줄도 사라져서 막힘 (빈 원장 = 승인 없음)
        self.assertIn("사람 승인 기록 없음", why)
        self.assertFalse(ledger.extends(self.good, self.path)[0])


class DiskFull(Base):
    def setUp(self):
        super().setUp()
        ledger.record(appr(), self.path)
        self.before = self.path.read_bytes()

    def _left_tmp(self):
        return [p.name for p in Path(self.dir.name).iterdir() if p.name.endswith(".tmp")]

    def test_write_fails_with_enospc(self):
        real_open = open

        def full(file, mode="r", *a, **kw):
            if "w" in mode and str(file).endswith(".tmp"):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_open(file, mode, *a, **kw)

        with mock.patch("builtins.open", side_effect=full):
            ok, why = self.claim("x1")
        self.assertFalse(ok)
        self.assertIn("막음", why)
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertEqual(self._left_tmp(), [])

    def test_replace_fails_with_enospc(self):
        with mock.patch("ledger.os.replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            ok, why = self.claim("x1")
        self.assertFalse(ok)
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertEqual(self._left_tmp(), [])
        self.assertTrue(self.claim("x1")[0])  # 공간이 돌아오면 같은 시도 id 로 정상 (반쪽 기록 없음)

    def test_reap_on_full_disk_writes_nothing_and_stays_locked(self):
        self.assertTrue(self.claim("x1", run=RUN)[0])
        before = self.path.read_bytes()
        p = Probe(run={"status": "completed", "conclusion": "failure"})
        with mock.patch("ledger.os.replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaises(OSError):
                ledger.reap(self.path, now=NOW + timedelta(hours=1), probe=p)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.claim("x2", now=NOW + timedelta(hours=1))[0])

    @unittest.skipUnless(hasattr(os, "fork") and sys.platform.startswith("linux"), "RLIMIT_FSIZE 는 리눅스만")
    def test_real_file_size_limit(self):
        import resource
        import signal
        pid = os.fork()
        if pid == 0:  # 자식: 파일 크기 한도를 지금 크기로 → 다음 쓰기는 EFBIG
            try:
                signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
                resource.setrlimit(resource.RLIMIT_FSIZE, (len(self.before), len(self.before)))
                ok, _ = self.claim("x1")
                os._exit(3 if ok else 7)
            except BaseException:  # noqa: BLE001
                os._exit(9)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.WEXITSTATUS(status), 7)
        self.assertEqual(self.path.read_bytes(), self.before)


class ApprovalReuse(Base):
    def fail(self, attempt, now=NOW):
        ledger.finish("t1", attempt, "FAILED", TARGET, SHA, path=self.path, at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))

    def test_failed_retries_are_capped_per_approval(self):
        ledger.record(appr(), self.path)
        for i in range(ledger.MAX_TRIES):
            self.assertTrue(self.claim(f"x{i}")[0], i)
            self.fail(f"x{i}")
        ok, why = self.claim("x9")
        self.assertFalse(ok)
        self.assertIn("번 시도함", why)
        ledger.record(appr(msg=MSG2, req="cmsg_card0000002"), self.path)  # 사람이 새로 승인하면 다시 셈
        self.assertTrue(self.claim("x9")[0])

    def test_reaped_failures_count_as_tries(self):
        ledger.record(appr(), self.path)
        t = NOW
        for i in range(ledger.MAX_TRIES):
            self.assertTrue(self.claim(f"x{i}", now=t, run=RUN)[0], i)
            p = Probe(run={"status": "completed", "conclusion": "failure", "created_at": (t + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")})
            t += timedelta(hours=1)
            self.assertEqual(len(ledger.reap(self.path, now=t, probe=p)), 1)
        self.assertIn("번 시도함", self.claim("x9", now=t)[1])  # 죽고 풀리고를 반복해도 승인 한 건으로 무한 재시도 못 함

    def test_approved_amount_is_cumulative_across_attempts(self):
        ledger.record(appr(cost=1), self.path)
        self.assertFalse(self.claim("x0", cost=1.01)[0])  # 한 번에 승인 금액 초과
        self.assertTrue(self.claim("x0", cost=0.4)[0])
        self.fail("x0")
        self.assertTrue(self.claim("x1", cost=0.4)[0])
        self.fail("x1")
        ok, why = self.claim("x2", cost=0.4)  # 0.8 + 0.4 > 1 — 실패한 시도도 청구됐을 수 있으니 셈
        self.assertFalse(ok)
        self.assertIn("누적 초과", why)
        self.assertTrue(self.claim("x2", cost=0.2)[0])  # 합 1.0 = 승인 금액까지는 됨
        self.fail("x2")
        self.assertIn("번 시도함", self.claim("x3", cost=0)[1])  # 그 뒤엔 횟수 상한

    def test_worst_case_spend_per_approval_is_the_approved_amount(self):
        ledger.record(appr(cost=1), self.path)
        spent, i = 0.0, 0
        while self.claim(f"x{i}", cost=0.3)[0]:
            spent += 0.3
            self.fail(f"x{i}")
            i += 1
        self.assertLessEqual(spent, 1.0)  # 승인 1건 최대 노출 = 승인 금액 (시도·실패 재시도를 다 합쳐도)
        self.assertEqual(i, 3)

    def test_unknown_approved_amount_allows_only_free_attempts(self):
        ledger.record(appr(cost="UNKNOWN"), self.path)
        self.assertFalse(self.claim("x0", cost=0.01)[0])
        self.assertTrue(self.claim("x0", cost=0)[0])

    def test_reuse_across_target_sha_message(self):
        ledger.record(appr(), self.path)
        self.assertFalse(self.claim("x1", sha=SHA2)[0])  # 승인 뒤 SHA 바뀜
        self.assertFalse(self.claim("x1", target="ai-hq#153")[0])  # 다른 대상
        ledger.record(appr(target="ai-hq#153", req="cmsg_card0000009"), self.path)  # 같은 원문으로 다른 승인
        ok, why = self.claim("x1", target="ai-hq#153")
        self.assertFalse(ok)
        self.assertIn("한 원문은 한 결정만", why)

    def test_completed_then_reuse_and_expiry(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1")[0])
        ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        self.assertIn("이미 완료", self.claim("x2")[1])
        self.tearDown()
        self.setUp()
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1")[0])
        self.fail("x1")
        ok, why = self.claim("x2", now=datetime(2026, 12, 10, 11, 0, tzinfo=timezone.utc))  # 만료 시각
        self.assertFalse(ok)
        self.assertIn("만료", why)


if __name__ == "__main__":
    unittest.main()
