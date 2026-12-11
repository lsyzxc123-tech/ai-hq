"""승인 원장 장애 시험 (사용자 12-11 02:51 P1 장애 복구): python -m unittest tests.test_ledger_faults
1 죽은 시도: 임대(ORPHAN_H) 만료와 실제 종료를 구분 — 종료는 증거(PR 머지·실행 종료)로만, 자동 재실행 없음
2 원장 끝줄 손상 (반쪽 줄·쓰레기 바이트·끝 줄 통째 잘림)
3 디스크 가득 참 (쓰기·교체 실패)
4 승인 재사용·반복 재시도 (승인 1건당 MAX_TRIES)
전부 임시 폴더·가짜 조회. 네트워크·유료 호출 없음."""
import errno
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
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
RUN = "https://github.com/lsyzxc123-tech/ai-hq/actions/runs/123/attempts/1"
WF = ".github/workflows/ledger-exec.yml"
TARGET = "ai-hq#152"


def appr(msg=MSG, target=TARGET, sha=SHA, cost=1, req="cmsg_card0000001"):
    return ledger.approval_entry("t1", msg, req, "승인", "user", target, sha, "PR 머지", cost, EXP, at=AT)


class Probe:
    """가짜 조회: pr = {head, state, merged} 또는 None(조회 실패), run = {status, conclusion} 또는 None."""

    def __init__(self, pr=None, run=None, pr_fail=False, run_fail=False, attempt="x1", target=TARGET):
        self.attempt, self.target = attempt, target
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
        base = {"status": "in_progress", "conclusion": None, "repo": "ai-hq", "started_at": "2026-12-09T12:00:30Z", "id": 123,
                "run_attempt": 1, "path": WF, "display_title": ledger.run_title("t1", self.attempt, self.target, SHA)}
        return {**base, **(self._run or {})}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "ledger.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def claim(self, attempt, now=NOW, run=None, target=TARGET, sha=SHA, cost=0.2):
        return ledger.claim_at("t1", target, sha, attempt, cost, now, path=self.path, run=run, workflow=WF if run else None)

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

    def test_merged_without_attempt_evidence_records_goal_only(self):
        """GPT 12-11 #212 3번: 대상 머지 = 목표 완료 증거일 뿐, 이 시도가 해냈다는 증거가 아니다 (사람이 머지했을 수도)."""
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1")[0])  # 머지는 됐는데 결과 기록 전에 죽음, 묶인 실행 주소 없음
        later = NOW + timedelta(hours=1)
        p = Probe(pr={"head": SHA, "state": "closed", "merged": True, "url": "https://github.com/lsyzxc123-tech/ai-hq/pull/152"})
        v = ledger.ended(self.path, now=later, probe=p)
        self.assertEqual([(x["verdict"], x["goal"], x["attempt_outcome"]) for x in v], [("ENDED_DONE", "DONE", "UNVERIFIED")])
        self.assertEqual(len(ledger.reap(self.path, now=later, probe=p)), 1)
        self.assertEqual(self.states(), [("x1", "RUNNING")])  # 시도 끝 줄 없음 — 사람 확인
        goals = [r for r in ledger.read(self.path) if r.get("kind") == "목표"]
        self.assertEqual([(g["state"], g["evidence"]) for g in goals], [("COMPLETED", "https://github.com/lsyzxc123-tech/ai-hq/pull/152")])
        self.assertEqual(ledger.reap(self.path, now=later, probe=p), [])  # 목표 줄은 한 번만
        ok, why = self.claim("x2", now=later)
        self.assertFalse(ok)
        self.assertIn("목표가 이미 완료", why)  # 같은 승인으로 다시 실행 못 함
        a = ledger.audit(self.path)
        self.assertEqual((a["violations"], a["unclaimed"]), ([], []))

    def test_merged_with_linked_successful_run_closes_attempt_completed(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1", run=RUN)[0])
        later = NOW + timedelta(hours=1)
        merged = {"head": SHA, "state": "closed", "merged": True, "url": "https://github.com/lsyzxc123-tech/ai-hq/pull/152"}
        p = Probe(pr=merged, run={"status": "completed", "conclusion": "success"})
        self.assertEqual(len(ledger.reap(self.path, now=later, probe=p)), 1)
        self.assertEqual(self.states(), [("x1", "RUNNING"), ("x1", "COMPLETED")])
        last = ledger.read(self.path)[-1]
        self.assertEqual((last["via"], last["verdict"], last["evidence"]), ("ended", "ENDED_DONE", RUN))  # 시도 증거 = 실행
        self.assertEqual(sum(r.get("kind") == "목표" for r in ledger.read(self.path)), 1)

    def test_merged_but_linked_run_failed_goal_done_attempt_failed(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1", run=RUN)[0])
        later = NOW + timedelta(hours=1)
        merged = {"head": SHA, "state": "closed", "merged": True, "url": "https://github.com/lsyzxc123-tech/ai-hq/pull/152"}
        ledger.reap(self.path, now=later, probe=Probe(pr=merged, run={"status": "completed", "conclusion": "failure"}))
        self.assertEqual(self.states(), [("x1", "RUNNING"), ("x1", "FAILED")])
        self.assertIn("목표가 이미 완료", self.claim("x2", now=later)[1])

    def test_merged_and_run_not_linked_is_unverified_attempt(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1", run=RUN)[0])
        later = NOW + timedelta(hours=1)
        merged = {"head": SHA, "state": "closed", "merged": True, "url": "https://github.com/lsyzxc123-tech/ai-hq/pull/152"}
        p = Probe(pr=merged, run={"status": "completed", "conclusion": "success", "run_attempt": 2})  # 다른 회차
        self.assertEqual(ledger.ended(self.path, now=later, probe=p)[0]["attempt_outcome"], "UNVERIFIED")
        ledger.reap(self.path, now=later, probe=p)
        self.assertEqual(self.states(), [("x1", "RUNNING")])

    def test_successful_run_but_unmerged_target_writes_nothing(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1", run=RUN)[0])
        later = NOW + timedelta(hours=1)
        p = Probe(run={"status": "completed", "conclusion": "success"})
        self.assertEqual(self.verdicts(later, p), [("x1", "ENDED_UNVERIFIED")])
        self.assertEqual(ledger.reap(self.path, now=later, probe=p), [])
        self.assertEqual(self.states(), [("x1", "RUNNING")])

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
        ok, why = self.claim("x2", now=later)  # F6: 종료 조회로 추정해 적은 실패는 부수 효과를 모른다 → 같은 승인으로는 다시 열리지 않음
        self.assertFalse(ok)
        self.assertIn("새 사람 승인", why)
        ledger.record(appr(msg=MSG2, req="cmsg_card0000002"), self.path)   # 사람이 외부 효과를 확인하고 새 승인을 줌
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
        p = Probe(run={"status": "completed", "conclusion": "success"}, target="ai-hq:registry/units.yaml")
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
        for bad in ("https://example.com/actions/runs/1/attempts/1", "https://github.com/other/ai-hq/actions/runs/1/attempts/1",
                    RUN + " x", "https://github.com/lsyzxc123-tech/ai-hq/actions/runs/123"):  # 회차 없는 주소도 거부
            ok, why = self.claim("x1", run=bad)
            self.assertFalse(ok, bad)
        self.assertFalse(ledger.claim_at("t1", TARGET, SHA, "x1", 0.2, NOW, path=self.path, run=RUN)[0])  # workflow 없이
        self.assertFalse(ledger.claim_at("t1", TARGET, SHA, "x1", 0.2, NOW, path=self.path, workflow=WF)[0])  # run 없이
        self.assertFalse(ledger.claim_at("t1", TARGET, SHA, "x1", 0.2, NOW, path=self.path, run=RUN, workflow="../x.yml")[0])
        self.assertEqual(self.states(), [])


class Ordering(Base):
    def test_pr_merged_between_lookups_is_not_failed(self):
        """PR 조회(미머지) → 실행 조회(종료) 사이에 머지되면 FAILED 가 아니라 다시 본 결과로."""
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1", run=RUN)[0])
        p = Probe(run={"status": "completed", "conclusion": "success"})
        seq = [{"head": SHA, "state": "open", "merged": False}, {"head": SHA, "state": "closed", "merged": True, "url": "https://github.com/lsyzxc123-tech/ai-hq/pull/152"}]
        p.pr = lambda repo, number: dict(seq.pop(0) if len(seq) > 1 else seq[0])
        later = NOW + timedelta(hours=1)
        self.assertEqual(ledger.reap(self.path, now=later, probe=p)[0]["verdict"], "ENDED_DONE")
        self.assertEqual(self.states(), [("x1", "RUNNING"), ("x1", "COMPLETED")])


class ReviewFixes(Base):
    """독립 검토(12-11) 지적: run 주소 바인딩·끝 줄 추가 칸 제한·손으로 쓴 claim 금액."""

    def test_unrelated_run_end_never_unlocks(self):
        """GPT 재검토(12-11): 실행 종료 증거는 attempt·run ID·run_attempt·workflow·대상 PR·승인 SHA 가 다 맞아야. 하나라도 다르면 ENDED_UNVERIFIED."""
        title = ledger.run_title
        cases = {
            "다른 저장소": {"repo": "chart-ai"},
            "다른 run ID": {"id": 999},
            "다른 회차": {"run_attempt": 2},
            "다른 workflow": {"path": ".github/workflows/other.yml"},
            "다른 시도": {"display_title": title("t1", "x0", TARGET, SHA)},
            "다른 PR": {"display_title": title("t1", "x1", "ai-hq#153", SHA)},
            "다른 SHA": {"display_title": title("t1", "x1", TARGET, SHA2)},
            "다른 업무": {"display_title": title("t2", "x1", TARGET, SHA)},
            "제목 없음": {"display_title": None},
            "claim 전 시작": {"started_at": "2026-12-08T00:00:00Z"},
            "시작 시각 없음": {"started_at": None},
            "회차 글자": {"run_attempt": "1 "},
        }
        for name, bad in cases.items():
            with self.subTest(name):
                self.tearDown()
                self.setUp()
                ledger.record(appr(), self.path)
                self.assertTrue(self.claim("x1", run=RUN)[0])
                later = NOW + timedelta(hours=1)
                p = Probe(run={"status": "completed", "conclusion": "failure", **bad})
                self.assertEqual(self.verdicts(later, p), [("x1", "ENDED_UNVERIFIED")])
                self.assertEqual(ledger.reap(self.path, now=later, probe=p), [])
                self.assertEqual(self.states(), [("x1", "RUNNING")])
                self.assertFalse(self.claim("x2", now=later)[0])  # 잠금 유지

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


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


class Anchor(Base):
    """끝 줄 통째 잘림 탐지: 원장 밖 기준점(HQ_LEDGER_ANCHOR). 원격 판본으로만 전진, 뒤로 안 감, 자동 재생성 없음 (GPT 재검토 12-11)."""

    def setUp(self):
        super().setUp()
        self.anchor = Path(self.dir.name) / "anchor" / "ledger.anchor"
        self.anchor.parent.mkdir()
        self.env = mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(self.anchor)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def push(self):  # 원격 = 지금 로컬이라고 보고 전진 (git 없이 쓰는 경우)
        return ledger.anchor(self.path.read_text(encoding="utf-8") if self.path.exists() else "")

    def init(self):
        return ledger.anchor("", init_expect=(0, ledger.GENESIS))

    def test_missing_anchor_is_never_regenerated(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.record(appr(), self.path)  # 기준점 없음 → 쓰기 막힘
        with self.assertRaises(ledger.LedgerError):
            self.push()  # 없으면 전진(=새로 만들기)도 거부
        self.assertFalse(self.anchor.exists())
        self.assertEqual(self.init(), 0)  # 사람이 값을 넘겨서만
        with self.assertRaises(ledger.LedgerError):
            self.init()  # 있으면 init 거부
        ledger.record(appr(), self.path)
        self.assertEqual(self.push(), 1)

    def test_init_needs_exact_values(self):
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: ""}):
            ledger.record(appr(), self.path)
        remote = self.path.read_text(encoding="utf-8")
        head = ledger.read(self.path)[-1]["hash"]
        for wrong in ((0, ledger.GENESIS), (1, "0" * 64), (2, head)):
            with self.assertRaises(ledger.LedgerError):
                ledger.anchor(remote, init_expect=wrong)
        self.assertFalse(self.anchor.exists())
        self.assertEqual(ledger.anchor(remote, init_expect=(1, head)), 1)

    def _setup_done_run(self):
        self.init()
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1")[0])
        ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        self.assertEqual(self.push(), 3)
        return self.path.read_text(encoding="utf-8").splitlines(keepends=True)

    def test_tail_cut_is_blocked_and_anchor_never_retreats(self):
        lines = self._setup_done_run()
        self.path.write_text("".join(lines[:1]), encoding="utf-8")
        self.assertTrue(ledger.verify(self.path)[0])
        ok, why = self.claim("x2")
        self.assertFalse(ok)
        self.assertIn("짧음", why)
        with self.assertRaises(ledger.LedgerError):
            self.push()  # 짧아진 판본으로 기준점 후퇴 거부
        self.assertEqual(json.loads(self.anchor.read_text())["n"], 3)

    def test_tail_rewritten_same_length_is_blocked(self):
        lines = self._setup_done_run()
        self.path.write_text("".join(lines[:2]), encoding="utf-8")
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: ""}):
            ledger.finish("t1", "x1", "FAILED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        self.assertTrue(ledger.verify(self.path)[0])
        ok, why = self.claim("x2")
        self.assertFalse(ok)
        self.assertIn("다름", why)
        with self.assertRaises(ledger.LedgerError):
            self.push()

    def test_broken_remote_chain_does_not_move_anchor(self):
        lines = self._setup_done_run()
        bad = "".join(lines) + lines[-1]  # 같은 줄 두 번 → seq 불일치
        with self.assertRaises(ledger.LedgerError):
            ledger.anchor(bad)
        self.assertEqual(json.loads(self.anchor.read_text())["n"], 3)

    def test_tampered_anchor_file_fails_closed(self):
        self._setup_done_run()
        good = self.anchor.read_text()
        for junk in ("", "{", '{"n": "1", "hash": "x"}', '{"n": -1, "hash": "x"}', '{"n": true, "hash": "x"}',
                     json.dumps({"n": 3, "hash": "f" * 64}), json.dumps({"n": 9, "hash": "f" * 64})):
            with self.subTest(junk=junk):
                self.anchor.write_text(junk, encoding="utf-8")
                self.assertFalse(self.claim("x2")[0])
                with self.assertRaises(ledger.LedgerError):
                    self.push()  # 깨진 기준점에서 전진(덮어쓰기)도 거부
        self.anchor.write_text(good)

    def test_concurrent_anchor_updates_keep_the_longest(self):
        self.init()
        ledger.record(appr(), self.path)
        texts = []
        for i in range(6):  # 판본 1~7줄
            texts.append(self.path.read_text(encoding="utf-8"))
            ledger.record(appr(msg=f"cmsg_TESTUSER00000000000001{i:02d}", req=f"cmsg_card00000{i:02d}"), self.path)
        texts.append(self.path.read_text(encoding="utf-8"))
        errs = []

        def go(t):
            try:
                ledger.anchor(t)
            except ledger.LedgerError:
                errs.append(1)  # 이미 더 긴 판본이 들어간 경우(짧은 쪽) — 정상 거부
        ths = [threading.Thread(target=go, args=(t,)) for t in texts[::-1] * 3]
        for th in ths:
            th.start()
        for th in ths:
            th.join()
        self.assertEqual(json.loads(self.anchor.read_text())["n"], 7)  # 순서와 상관없이 가장 긴 판본, 후퇴 없음
        self.assertLessEqual(len(errs), len(ths) - 1)  # 적어도 한 번은 전진 (거절은 더 짧은 판본만)

    def test_anchor_update_is_serialized(self):
        """잠금 안에서 확인·교체하는지: 확인 직후 끼어든 더 긴 판본이 짧은 판본에 덮이지 않아야 한다 (결정적)."""
        self.init()
        ledger.record(appr(), self.path)
        short = self.path.read_text(encoding="utf-8")
        ledger.record(appr(msg=MSG2, req="cmsg_card0000002"), self.path)
        long_ = self.path.read_text(encoding="utf-8")
        real = ledger._check_anchor
        fired = []

        def check_then_race(rows):
            real(rows)
            if not fired:  # 짧은 쪽이 확인을 마친 순간 다른 스레드가 긴 판본으로 전진 시도
                fired.append(1)
                t = threading.Thread(target=lambda: ledger.anchor(long_))
                t.start()
                t.join(0.5)
                fired.append(t)
        with mock.patch("ledger._check_anchor", side_effect=check_then_race):
            ledger.anchor(short)
        fired[1].join(5)
        self.assertEqual(json.loads(self.anchor.read_text())["n"], 2)  # 잠금이 없으면 1 로 덮임
        self.assertEqual([p.name for p in self.anchor.parent.iterdir() if p.name.endswith(".tmp")], [])

    @unittest.skipUnless(shutil.which("git"), "git 필요")
    def test_real_git_remote_push_flow(self):
        """합성 원격(bare repo) + 두 기계. 기준점은 원격에 실제로 올라간 판본만 따른다."""
        root = Path(self.dir.name)
        remote = root / "remote.git"
        _git(root, "init", "-q", "--bare", "-b", "main", str(remote))
        a, b = root / "a", root / "b"
        _git(root, "clone", "-q", str(remote), str(a))
        for d in (a,):
            _git(d, "config", "user.email", "t@example.invalid")
            _git(d, "config", "user.name", "t")
        la, lb = a / "ledger.jsonl", b / "ledger.jsonl"
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: ""}):
            ledger.record(appr(), la)
        _git(a, "add", "ledger.jsonl")
        _git(a, "commit", "-q", "-m", "approve")
        _git(a, "push", "-q", "origin", "HEAD:main")
        _git(root, "clone", "-q", str(remote), str(b))
        _git(b, "config", "user.email", "t@example.invalid")
        _git(b, "config", "user.name", "t")
        anc_a, anc_b = root / "anc_a", root / "anc_b"
        head = ledger.read(la)[-1]["hash"]
        for anc, d in ((anc_a, a), (anc_b, b)):
            with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(anc)}):
                self.assertEqual(ledger.anchor(ledger.remote_text(d / "ledger.jsonl"), init_expect=(1, head)), 1)

        def commit_push(d, msg):
            _git(d, "add", "ledger.jsonl")
            _git(d, "commit", "-q", "-m", msg)
            return subprocess.run(["git", "-C", str(d), "push", "-q", "origin", "HEAD:main"], capture_output=True).returncode == 0

        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(anc_a)}):
            self.assertTrue(ledger.claim_at("t1", TARGET, SHA, "xa", 0.2, NOW, path=la)[0])
            self.assertTrue(commit_push(a, "claim xa"))
            self.assertEqual(ledger.anchor(ledger.remote_text(la)), 2)  # 원격 확인 뒤 전진
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(anc_b)}):
            self.assertTrue(ledger.claim_at("t1", TARGET, SHA, "xb", 0.2, NOW, path=lb)[0])  # 로컬로는 통과
            self.assertFalse(commit_push(b, "claim xb"))  # push 거절 → 실행 금지
            self.assertEqual(ledger.anchor(ledger.remote_text(lb)), 2)  # 기준점은 원격(xa) 판본: 거절된 xb 줄은 안 들어감
            _git(b, "reset", "-q", "--hard", "origin/main")
            ok, why = ledger.claim_at("t1", TARGET, SHA, "xb2", 0.2, NOW, path=lb)
            self.assertFalse(ok)
            self.assertIn("실행 중", why)  # A 의 실행을 보고 막힘
        # 로컬 브랜치·HEAD·임의 ref 로는 기준점을 못 옮김 (push 안 한 상태 유입 방지)
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(anc_a)}):
            ledger.finish("t1", "xa", "FAILED", TARGET, SHA, path=la, at="2026-12-09T12:10:00Z")
            _git(a, "add", "ledger.jsonl")
            _git(a, "commit", "-q", "-m", "local only")  # push 안 함
            for ref in ("main", "HEAD", "-h", "origin/../main", "refs/heads/main", "origin/main --x"):
                with self.assertRaises(ledger.LedgerError, msg=ref):
                    ledger.anchor(ledger.remote_text(la, ref=ref))
            _git(a, "update-ref", "refs/remotes/origin/main", "HEAD")  # 추적 ref 를 로컬 커밋으로 조작해도
            self.assertEqual(ledger.anchor(ledger.remote_text(la)), 2)  # fetch 가 원격 끝으로 되돌리고 그 판본(2줄)만 씀
            _git(a, "reset", "-q", "--hard", "origin/main")
        # 원격 끝 줄 잘림 + 강제 push (보호 규칙 없는 보관함 흉내) → 두 기계 모두 막힘, 기준점 후퇴 없음
        _git(a, "reset", "-q", "--hard", "HEAD~1")
        _git(a, "push", "-q", "-f", "origin", "HEAD:main")
        for anc, d in ((anc_a, a), (anc_b, b)):
            with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(anc)}):
                _git(d, "fetch", "-q", "origin")
                _git(d, "reset", "-q", "--hard", "origin/main")
                with self.assertRaises(ledger.LedgerError):
                    ledger.anchor(ledger.remote_text(d / "ledger.jsonl"))
                ok, why = ledger.claim_at("t1", TARGET, SHA, "xc", 0.2, NOW, path=d / "ledger.jsonl")
                self.assertFalse(ok)
                self.assertIn("짧음", why)
                self.assertEqual(json.loads(anc.read_text())["n"], 2)

    def test_restore_from_old_backup_is_blocked(self):
        lines = self._setup_done_run()
        backup = "".join(lines[:1])  # 승인만 있던 때의 백업
        self.path.write_text(backup, encoding="utf-8")  # 복원
        ok, why = self.claim("x9")
        self.assertFalse(ok)  # 복원 뒤 기존 승인 재사용 차단
        self.assertIn("짧음", why)
        self.anchor.unlink()  # 기준점까지 지우면
        with self.assertRaises(ledger.LedgerError):
            self.push()  # 자동으로 다시 만들지 않음
        self.assertFalse(self.claim("x9")[0])

    def test_push_rejected_rollback_still_works(self):
        self.init()
        ledger.record(appr(), self.path)
        self.push()
        origin = self.path.read_text(encoding="utf-8")
        self.assertTrue(self.claim("x1")[0])
        self.path.write_text(origin, encoding="utf-8")
        self.assertTrue(self.claim("x1")[0])


class DisasterRestore(Base):
    """재난 복구 스레드 제안 R1·R2 (plan/재난복구_설계_2026-12-11.md 5절): 옛 백업 복원 뒤 이미 쓴 승인 재사용 차단."""
    MAN = "c" * 64

    def _old_backup_restored(self):
        ledger.record(appr(), self.path)
        backup = self.path.read_text(encoding="utf-8")  # 백업 시점: 승인만 있음
        self.assertTrue(self.claim("x1")[0])
        ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        self.path.write_text(backup, encoding="utf-8")  # 옛 백업으로 복원 (완료 기록 사라짐)

    def mark(self, **kw):
        self.path.with_name("restore.json").write_text(json.dumps({"manifest_sha256": self.MAN, "backup_created_at": AT, **kw}))

    def test_without_marker_and_without_anchor_approval_reuse_is_possible(self):
        """알려진 한계(명시, GPT 12-11 #212 3번): 복원 표시도 원장 밖 기준점도 없으면 옛 백업 복원 뒤 이미 쓴 승인이 다시 통과한다.
        막을 근거가 원장 안에 없다. 그래서 운영 경로(claim·check)는 기준점이 필수고, 이 구멍은 시험 전용 *_at 경로에만 남는다."""
        self._old_backup_restored()
        self.assertTrue(self.claim("x2")[0])

    def test_ops_path_refuses_without_anchor(self):
        ledger.record(appr(), self.path)
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: ""}):
            for ok, why in (ledger.claim("t1", TARGET, SHA, "x1", 0.2, path=self.path),
                            ledger.check("t1", TARGET, SHA, path=self.path, cost=0.2)):
                self.assertFalse(ok)
                self.assertIn("기준점", why)
        self.assertEqual(self.states(), [])

    def test_ops_path_with_anchor_blocks_the_old_backup(self):
        anc = Path(self.dir.name) / "anc"
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(anc)}):
            ledger.anchor("", init_expect=(0, ledger.GENESIS))
            self._old_backup_restored_anchored()
            ok, why = ledger.check("t1", TARGET, SHA, path=self.path, cost=0.2)
            self.assertFalse(ok)
            self.assertIn("짧음", why)

    def _old_backup_restored_anchored(self):
        ledger.record(appr(), self.path)
        backup = self.path.read_text(encoding="utf-8")
        self.assertTrue(self.claim("x1")[0])
        ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        ledger.anchor(self.path.read_text(encoding="utf-8"))
        self.path.write_text(backup, encoding="utf-8")

    def test_marker_blocks_until_restore_row_and_old_approval_is_void(self):
        ledger.record(appr(), self.path)
        remote = self.path.read_text(encoding="utf-8")  # 백업 = 원격 (잃은 줄 없음)
        self.mark()
        for fn in (lambda: self.claim("x2"), lambda: ledger.check_at("t1", TARGET, SHA, NOW, path=self.path, cost=0.2)):
            ok, why = fn()
            self.assertFalse(ok)
            self.assertIn("복원 줄 없음", why)
        self.assertEqual(ledger.restored(self.path, at="2026-12-09T11:58:00Z", remote=remote), 1)
        self.assertEqual(ledger.restored(self.path, at="2026-12-09T11:59:00Z", remote=remote), 0)  # 같은 복원은 한 줄
        ok, why = self.claim("x2")
        self.assertFalse(ok)
        self.assertIn("복원 줄", why)  # 복원 앞 승인은 무효
        ledger.record(appr(msg=MSG2, req="cmsg_card0000002"), self.path)  # 새 사람 원문
        self.assertTrue(self.claim("x2")[0])  # 복구 경로는 안 막힘
        a = ledger.audit(self.path)
        self.assertEqual((a["violations"], a["unclaimed"]), ([], []))

    def test_restore_from_backup_older_than_remote_is_refused_until_remote_is_taken(self):
        ledger.record(appr(), self.path)
        backup = self.path.read_text(encoding="utf-8")
        self.assertTrue(self.claim("x1")[0])
        ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
        remote = self.path.read_text(encoding="utf-8")  # push 된 원격: 완료 기록 있음
        self.path.write_text(backup, encoding="utf-8")  # 옛 백업 복원
        self.mark()
        with self.assertRaises(ledger.LedgerError):
            ledger.restored(self.path, remote=remote)  # 복원본이 원격을 다 못 담음 → 거부
        self.path.write_text(remote, encoding="utf-8")  # 절차: 원격 판본으로 맞춤
        self.assertEqual(ledger.restored(self.path, at="2026-12-09T11:58:00Z", remote=remote), 1)
        ledger.record(appr(msg=MSG2, req="cmsg_card0000002"), self.path)
        self.assertIn("이미 완료", self.claim("x2")[1])  # 지워졌던 완료 기록이 돌아와 재실행 막음

    def test_restored_needs_remote(self):
        ledger.record(appr(), self.path)
        self.mark()
        with self.assertRaises(ledger.LedgerError):
            ledger.restored(self.path)

    def test_bad_marker_fails_closed(self):
        self._old_backup_restored()
        for bad in ("{", json.dumps({"manifest_sha256": "x"}), json.dumps({"manifest_sha256": self.MAN, "backup_created_at": "어제"})):
            with self.subTest(bad=bad):
                self.path.with_name("restore.json").write_text(bad)
                self.assertFalse(self.claim("x2")[0])
                self.assertFalse(ledger.check_at("t1", TARGET, SHA, NOW, path=self.path, cost=0.2)[0])
                with self.assertRaises(ledger.LedgerError):
                    ledger.restored(self.path)

    def test_restored_needs_marker(self):
        ledger.record(appr(), self.path)
        with self.assertRaises(ledger.LedgerError):
            ledger.restored(self.path)

    def test_readonly_check_sees_anchor(self):
        anc = Path(self.dir.name) / "anc"
        with mock.patch.dict(os.environ, {ledger.ANCHOR_ENV: str(anc)}):
            ledger.anchor("", init_expect=(0, ledger.GENESIS))
            ledger.record(appr(), self.path)
            backup = self.path.read_text(encoding="utf-8")
            self.assertTrue(self.claim("x1")[0])
            ledger.finish("t1", "x1", "COMPLETED", TARGET, SHA, path=self.path, at="2026-12-09T12:05:00Z")
            ledger.anchor(self.path.read_text(encoding="utf-8"))
            self.path.write_text(backup, encoding="utf-8")
            ok, why = ledger.check_at("t1", TARGET, SHA, NOW, path=self.path, cost=0.2)
            self.assertFalse(ok)  # 예전엔 check 만 '통과'로 보였음
            self.assertIn("짧음", why)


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
        """F6(GPT 12-11): 종료 조회로 추정해 적은 실패는 부수 효과를 모르므로 같은 승인으로 다시 열리지 않는다(이전: MAX_TRIES 번까지 자동 재시도 가능).
        재시도는 새 사람 승인마다 1번씩이고, 승인 1건당 횟수 상한과 승인 금액 누적은 그대로다."""
        ledger.record(appr(), self.path)
        t = NOW
        for i in range(ledger.MAX_TRIES):
            ok, why = self.claim(f"x{i}", now=t, run=RUN)
            self.assertTrue(ok, f"{i}: {why}")
            p = Probe(run={"status": "completed", "conclusion": "failure", "started_at": (t + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")},
                      attempt=f"x{i}")
            t += timedelta(hours=1)
            self.assertEqual(len(ledger.reap(self.path, now=t, probe=p)), 1)
            ok, why = self.claim(f"y{i}", now=t)                      # 같은 승인으로는 다시 안 열림
            self.assertFalse(ok)
            self.assertIn("새 사람 승인", why)
            ledger.record(appr(msg=f"cmsg_TESTUSER00000000000000{i + 10}", req=f"cmsg_card00000{i + 10}"), self.path,)   # 사람이 새로 승인
            t += timedelta(seconds=1)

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
