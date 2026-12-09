"""승인·지시 원장 채팅 입력 경로(P0-B) 회귀 시험: python -m unittest tests.test_ledger_chat
사용자 12-09 지정 10개: 중복 승인 메시지 · 동일 업무 중복 실행 · 승인 뒤 SHA 변경 · 승인 만료 · AI 권고의 승인 오인 · 원장 기록 실패 ·
기록 도중 강제 종료 · 동시 기록 충돌 · 승인 성공 뒤 실행 실패 · 기존 원장 형식과의 호환성. 그 밖에 정정·소급(UNVERIFIED)·비용 범위."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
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


def appr(task="t1", msg=MSG, decision="승인", actor="user", sha=SHA, target="ai-hq#152", cost=0, expires=EXP, req="cmsg_card0000001",
         provenance="chat_cited"):
    return ledger.approval_entry(task, msg, req, decision, actor, target, sha, "문서·코드 PR 머지", cost, expires, at=AT, provenance=provenance)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "ledger.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def check(self, task="t1", target="ai-hq#152", sha=SHA, **kw):
        kw.setdefault("cost", 0)
        return ledger.check_at(task, target, sha, path=self.path, now=kw.pop("now", NOW), **kw)

    def ok(self):
        v = ledger.verify(self.path)
        self.assertTrue(v[0], v)
        return v


class Regression(Base):
    def test_01_duplicate_approval_message(self):
        self.assertEqual(ledger.record(appr(), self.path), 1)
        self.assertEqual(ledger.record(appr(), self.path), 0)  # 같은 원문·요청·결정 → 한 줄
        self.assertEqual(self.ok()[1], 1)
        self.assertTrue(self.check()[0])

    def test_02_duplicate_execution(self):
        ledger.record(appr(), self.path)
        ledger.record(ledger.attempt_entry("t1", "run1", "RUNNING", "ai-hq#152", SHA, at=AT), self.path)
        ok, why = self.check(attempt="run2")
        self.assertFalse(ok)
        self.assertIn("실행 중", why)
        self.assertTrue(self.check(attempt="run1")[0])  # 같은 시도 자신은 통과
        ledger.record(ledger.attempt_entry("t1", "run1", "COMPLETED", "ai-hq#152", SHA, at=AT), self.path)
        ok, why = self.check(attempt="run3")
        self.assertFalse(ok)
        self.assertIn("이미 완료", why)
        self.assertEqual(ledger.record(ledger.attempt_entry("t1", "run1", "COMPLETED", "ai-hq#152", SHA, at=AT), self.path), 0)

    def test_03_sha_changed_after_approval(self):
        ledger.record(appr(), self.path)
        ok, why = self.check(sha=SHA2)
        self.assertFalse(ok)
        self.assertIn("SHA 바뀜", why)
        ok, why = self.check(target="ai-hq#153")
        self.assertFalse(ok)
        self.assertIn("대상", why)
        self.assertFalse(self.check(sha=SHA[:12])[0])  # 짧은 해시 금지

    def test_04_expired(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.check(now=datetime(2026, 12, 10, 10, 59, tzinfo=timezone.utc))[0])
        ok, why = self.check(now=datetime(2026, 12, 10, 11, 0, tzinfo=timezone.utc))
        self.assertFalse(ok)
        self.assertIn("만료", why)
        with self.assertRaises(ledger.LedgerError):
            appr(expires="2026-12-09T10:00:00Z")  # 기록 시각보다 이른 만료

    def test_05_ai_recommendation_is_not_approval(self):
        ledger.record(appr(actor="ai", msg=""), self.path)
        ok, why = self.check()
        self.assertFalse(ok)
        self.assertIn("AI 권고", why)
        row = ledger.read(self.path)[0]
        self.assertEqual(row["state"], "AWAITING_APPROVAL")
        with self.assertRaises(ledger.LedgerError):
            appr(msg="")  # 사람 승인은 원문 id 필수
        with self.assertRaises(ledger.LedgerError):
            appr(msg="승인합니다")
        ledger.record(appr(provenance="UNVERIFIED", req="past"), self.path)  # 확인 못 한 과거 기록은 소급 승인 아님
        self.assertFalse(self.check()[0])

    def test_06_record_failure_blocks(self):
        with mock.patch("ledger.os.replace", side_effect=OSError("디스크 가득")):
            with self.assertRaises(OSError):
                ledger.record(appr(), self.path)
        self.assertFalse(self.path.exists())
        self.assertEqual(sorted(p.name for p in Path(self.dir.name).iterdir()), ["ledger.jsonl.lock"])  # 임시 파일 안 남음 (잠금 파일은 늘 있음, 잠금은 풀림)
        ok, why = self.check()
        self.assertFalse(ok)
        r = subprocess.run([sys.executable, str(HQ / "dashboard" / "ledger.py"), "check", "--task", "t1", "--target", "ai-hq#152",
                            "--sha", SHA, "--cost", "0"], capture_output=True, text=True, env={**os.environ, "HQ_INBOX": self.dir.name})
        self.assertEqual(r.returncode, 1)

    def test_07_killed_mid_write(self):
        ledger.record(appr(), self.path)
        good = self.path.read_text(encoding="utf-8")
        # (a) 새 방식: 임시 파일에 쓰다 죽으면 원본은 그대로
        with mock.patch("ledger.os.fsync", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                ledger.record(ledger.attempt_entry("t1", "r", "RUNNING", "ai-hq#152", SHA, at=AT), self.path)
        self.assertEqual(self.path.read_text(encoding="utf-8"), good)
        self.assertTrue(self.check()[0])
        # (b) 옛 방식 append 가 끊겨 반쪽 줄이 남은 경우 → 사슬 깨짐, 쓰기·실행 모두 막힘
        self.path.write_text(good + '{"seq": 2, "at": "2026-12-09T11:0', encoding="utf-8")
        self.assertFalse(ledger.verify(self.path)[0])
        self.assertFalse(self.check()[0])
        with self.assertRaises(ledger.LedgerError):
            ledger.record(ledger.attempt_entry("t1", "r", "RUNNING", "ai-hq#152", SHA, at=AT), self.path)

    def test_08_concurrent_writers(self):
        errs = []

        def w(i):
            try:
                ledger.record(ledger.attempt_entry(f"t{i}", f"a{i}", "RUNNING", "ai-hq#152", SHA, at=AT), self.path)
            except Exception as e:  # pragma: no cover
                errs.append(e)
        ts = [threading.Thread(target=w, args=(i,)) for i in range(16)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errs, [])
        self.assertEqual(self.ok()[1], 16)
        # 다른 기계와 충돌 → origin 으로 되돌린 뒤 같은 명령 다시: key 가 같아 한 번만 남음
        before = self.path.read_text(encoding="utf-8")
        ledger.record(appr(), self.path)
        self.path.write_text(before, encoding="utf-8")  # push 거절 → reset
        ledger.record(appr(), self.path)
        ledger.record(appr(), self.path)
        self.assertEqual(sum(1 for r in ledger.read(self.path) if r["kind"] == "승인"), 1)
        self.ok()

    def test_09_approved_then_execution_failed(self):
        ledger.record(appr(), self.path)
        ledger.record(ledger.attempt_entry("t1", "run1", "RUNNING", "ai-hq#152", SHA, at=AT), self.path)
        ledger.record(ledger.attempt_entry("t1", "run1", "FAILED", "ai-hq#152", SHA, result="CI 실패", at=AT), self.path)
        ok, why = self.check(attempt="run2")
        self.assertTrue(ok, why)  # 실패는 완료가 아님 → 같은 승인 범위에서 새 시도 가능
        rows = [r for r in ledger.read(self.path) if r["kind"] == "실행"]
        self.assertEqual([r["state"] for r in rows], ["RUNNING", "FAILED"])

    def test_10_legacy_format_compat(self):
        mod_path = HQ / "tests" / "fixtures" / "ledger_v1_bbd0a80.py"  # 채팅 경로 전 코드 고정 사본
        spec = importlib.util.spec_from_file_location("ledger_old", mod_path)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        orders = [{"id": "o2026120404072791op", "at": "2026-12-04T04:07:36Z", "status": "대기", "text": "지시"}]
        decisions = [{"at": "2026-12-03T09:22:42Z", "repo": "ai-securities", "number": "100", "decision": "승인", "status": "처리 대기", "note": ""}]
        now = datetime(2026, 12, 4, tzinfo=timezone.utc)
        self.assertEqual(old.sync(self.path, orders, decisions, now=now), 2)       # 옛 코드로 만든 기록판
        self.assertTrue(ledger.verify(self.path)[0])                               # 새 코드가 읽음
        ledger.record(appr(), self.path)                                           # 새 형식 줄 덧붙임
        self.assertEqual(ledger.sync(self.path, orders, decisions, now=now), 0)    # 새 sync 도 같은 key 는 안 씀
        self.assertTrue(old.verify(self.path)[0])                                  # 옛 코드도 새 파일을 정상으로 봄
        self.assertEqual(old.sync(self.path, orders, decisions, now=now), 0)
        ev, chain = ledger.view(self.path)
        self.assertEqual(chain[0]["events"], 3)
        base = {"seq", "at", "kind", "ref", "state", "label", "note", "evidence"}
        self.assertEqual(set(ev[0]), base | {"assurance"})  # 새 채팅 승인 줄만 근거 수준 칸이 하나 더 (D2, 사용자 12-10 승인)
        self.assertTrue(all(set(e) == base for e in ev[1:]))  # 옛 sync 줄의 화면 칸은 그대로


class ReviewFixes(Base):
    """독립 검증 1차 결함 재현 (12-09)."""
    def test_ai_correction_cannot_revive_rejected(self):
        ledger.record(appr(), self.path)
        ledger.record(appr(decision="거절", msg=MSG2, req="cmsg_card0000009"), self.path)
        self.assertFalse(self.check()[0])
        ledger.record(ledger.correction_entry(2, "오기", self.path, at=AT), self.path)  # 거절 줄 정정
        ok, why = self.check()
        self.assertFalse(ok)
        self.assertIn("정정", why)

    def test_message_reuse_for_new_sha_or_expiry_blocked(self):
        ledger.record(appr(), self.path)
        ledger.record(appr(sha=SHA2, req="cmsg_cardNEW00001"), self.path)  # 같은 원문으로 다른 SHA
        ok, why = self.check(sha=SHA2)
        self.assertFalse(ok)
        self.assertIn("원문", why)
        with self.assertRaises(ledger.LedgerError):
            appr(expires="2099-01-01T00:00:00Z")  # 72시간 넘는 만료는 못 씀

    def test_message_reuse_cannot_extend_expiry(self):
        ledger.record(appr(expires="2026-12-09T12:00:00Z"), self.path)
        self.assertTrue(self.check(now=datetime(2026, 12, 9, 11, 30, tzinfo=timezone.utc))[0])
        ledger.record(appr(expires="2026-12-12T10:00:00Z", req="cmsg_cardNEW00002"), self.path)  # 같은 원문으로 만료 늘리기
        ok, why = self.check(now=datetime(2026, 12, 9, 11, 30, tzinfo=timezone.utc))
        self.assertFalse(ok)
        self.assertIn("원문", why)

    def test_cost_required(self):
        ledger.record(appr(cost=0), self.path)
        ok, why = ledger.check_at("t1", "ai-hq#152", SHA, path=self.path, now=NOW)
        self.assertFalse(ok)
        self.assertIn("비용", why)

    def test_key_collision_free(self):
        a = ledger.approval_entry("t:cmsg_AAAAAAAA1", "cmsg_BBBBBBBB1", "r", "승인", "user", "ai-hq#1", SHA, "s", 0, EXP, at=AT)
        b = ledger.approval_entry("t", "cmsg_AAAAAAAA1", "cmsg_BBBBBBBB1:r", "승인", "user", "ai-hq#1", SHA, "s", 0, EXP, at=AT)
        self.assertNotEqual(a["key"], b["key"])
        x = ledger.attempt_entry("a:b", "c", "RUNNING", "ai-hq#1", SHA, at=AT)
        y = ledger.attempt_entry("a", "b:c", "RUNNING", "ai-hq#1", SHA, at=AT)
        self.assertNotEqual(x["key"], y["key"])

    def test_corrected_record_then_new_human_approval(self):
        ledger.record(appr(expires="2026-12-09T11:30:00Z"), self.path)  # 만료를 잘못 적음
        ledger.record(ledger.correction_entry(1, "만료 오기", self.path, at=AT), self.path)
        self.assertFalse(self.check()[0])
        ledger.record(appr(msg=MSG2, req="cmsg_card0000010"), self.path)
        self.assertTrue(self.check()[0])

    def test_correction_cannot_lift_duplicate_guard(self):
        ledger.record(appr(), self.path)
        ledger.record(ledger.attempt_entry("t1", "run1", "COMPLETED", "ai-hq#152", SHA, at=AT), self.path)
        self.assertFalse(self.check()[0])
        ledger.record(ledger.correction_entry(2, "다른 업무 실행을 잘못 적음", self.path, at=AT), self.path)
        self.assertFalse(self.check()[0])  # 정정해도 중복 실행 막음은 그대로 (다시 하려면 새 업무 id + 새 승인)

    def test_replay_after_rejection_blocked(self):
        ledger.record(appr(), self.path)
        ledger.record(appr(decision="거절", msg=MSG2, req="cmsg_card0000011"), self.path)
        ledger.record(appr(req="cmsg_cardREPLAY01"), self.path)  # 옛 승인 원문을 새 요청 id 로 다시
        ok, why = self.check()
        self.assertFalse(ok)
        self.assertIn("원문", why)

    def test_same_attempt_id_claim_twice(self):
        ledger.record(appr(), self.path)
        self.assertTrue(ledger.claim_at("t1", "ai-hq#152", SHA, "A1", 0, path=self.path, now=NOW)[0])
        ok, why = ledger.claim_at("t1", "ai-hq#152", SHA, "A1", 0, path=self.path, now=NOW)
        self.assertFalse(ok)
        ledger.record(ledger.attempt_entry("t1", "A1", "FAILED", "ai-hq#152", SHA, at=AT), self.path)
        self.assertFalse(ledger.claim_at("t1", "ai-hq#152", SHA, "A1", 0, path=self.path, now=NOW)[0])  # 실패 뒤 같은 id 재사용 금지
        self.assertTrue(ledger.claim_at("t1", "ai-hq#152", SHA, "A2", 0, path=self.path, now=NOW)[0])

    def test_malformed_row_blocks(self):
        e = appr()
        e["cost_usd"] = None
        ledger.record(e, self.path)
        ok, why = self.check()
        self.assertFalse(ok)

    def test_claim_is_atomic(self):
        ledger.record(appr(), self.path)
        res = []

        def go(i):
            res.append(ledger.claim_at("t1", "ai-hq#152", SHA, f"run{i}", 0, path=self.path, now=NOW)[0])
        ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(res.count(True), 1)  # 한 시도만 통과
        self.assertEqual(sum(1 for r in ledger.read(self.path) if r["kind"] == "실행"), 1)
        self.ok()

    def test_claim_blocked_writes_nothing(self):
        ok, why = ledger.claim_at("t1", "ai-hq#152", SHA, "run1", 0, path=self.path, now=NOW)
        self.assertFalse(ok)
        self.assertFalse(self.path.exists() and ledger.read(self.path))

    def test_leftover_lock_file_does_not_block(self):
        """죽은 쓰기가 남긴 잠금 파일: OS 잠금은 프로세스와 같이 풀리므로 파일이 있어도 바로 쓴다."""
        lock = self.path.with_name(self.path.name + ".lock")
        lock.write_text("999999 0\n")
        self.assertEqual(ledger.record(appr(), self.path), 1)
        code = ("import sys,os;sys.path.insert(0,%r);import ledger;from pathlib import Path;"
                "l,fd=ledger._lock(Path(%r));os._exit(0)") % (str(HQ / "dashboard"), str(self.path))
        subprocess.run([sys.executable, "-c", code], check=True)  # 잠근 채 강제 종료
        self.assertEqual(ledger.record(ledger.attempt_entry("t1", "r9", "RUNNING", "ai-hq#152", SHA, at=AT), self.path), 1)


class Extra(Base):
    def test_correction_voids_without_editing(self):
        ledger.record(appr(), self.path)
        first = self.path.read_text(encoding="utf-8")
        ledger.record(ledger.correction_entry(1, "잘못된 대상 기록", self.path, at=AT), self.path)
        self.assertTrue(self.path.read_text(encoding="utf-8").startswith(first))  # 지난 줄 그대로
        self.assertFalse(self.check()[0])
        ledger.record(appr(req="cmsg_card0000002"), self.path)  # 같은 원문으로 다시 적기 → 막음
        self.assertFalse(self.check()[0])
        ledger.record(appr(msg=MSG2, req="cmsg_card0000005"), self.path)  # 새 사람 원문
        self.assertTrue(self.check()[0])  # 마지막 결정(MSG2, 한 번만 쓰임) 기준 통과
        

    def test_latest_human_decision_wins(self):
        ledger.record(appr(), self.path)
        ledger.record(appr(decision="보류", msg=MSG2, req="cmsg_card0000003"), self.path)
        ok, why = self.check()
        self.assertFalse(ok)
        self.assertIn("보류", why)

    def test_cost_bounds(self):
        ledger.record(appr(cost=0.5), self.path)
        self.assertTrue(self.check(cost="0.4")[0])
        self.assertFalse(self.check(cost="0.6")[0])
        self.assertFalse(self.check(cost="UNKNOWN")[0])
        ledger.record(appr(cost="UNKNOWN", msg=MSG2, req="cmsg_card0000004"), self.path)
        self.assertFalse(self.check(cost="0.01")[0])  # 모름은 0 이 아님
        self.assertTrue(self.check(cost="0")[0])

    def test_other_task_not_reused(self):
        ledger.record(appr(task="t1"), self.path)
        self.assertFalse(self.check(task="t2")[0])

    def test_order_row_and_cli(self):
        env = {**os.environ, "HQ_INBOX": self.dir.name}
        r = subprocess.run([sys.executable, str(HQ / "dashboard" / "ledger.py"), "order", "--task", "p0", "--msg", MSG, "--note", "P0 개발 승인"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([sys.executable, str(HQ / "dashboard" / "ledger.py"), "approve", "--task", "p0", "--msg", "bad", "--req", "x",
                            "--decision", "승인", "--actor", "user", "--target", "ai-hq#1", "--sha", SHA, "--scope", "s", "--cost", "0",
                            "--expires", "2099-01-01T00:00:00Z"], capture_output=True, text=True, env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("기록 실패", r.stderr)
        rows = ledger.read(self.path)
        self.assertEqual([(x["kind"], x["state"], x["msg"]) for x in rows], [("지시", "RECEIVED", MSG)])
        self.assertNotIn("text", json.dumps(rows))  # 원문 전체는 안 넣음


if __name__ == "__main__":
    unittest.main()


class Review3(Base):
    """독립 검증 3차 결함: 끝 줄바꿈 · 미래 시각 · 끝 줄 순서 · 줄 끊는 글자 · 원문 재사용(행위자 무관)."""

    def test_trailing_newline_rejected(self):
        for kw in ({"msg": MSG + "\n"}, {"task": "t1\n"}, {"sha": SHA + "\n"}, {"target": "ai-hq#152\n"}):
            with self.assertRaises(ledger.LedgerError, msg=kw):
                appr(**kw)
        with self.assertRaises(ledger.LedgerError):
            ledger.attempt_entry("t1\n", "x1", "RUNNING", "ai-hq#152", SHA, at=AT)
        self.assertFalse(ledger.check_rows([], "t1", "ai-hq#152", SHA + "\n", NOW, 0)[0])

    def test_completed_sha_not_rerun_via_newline_variant(self):
        ledger.record(appr(), self.path)
        self.assertTrue(ledger.claim_at("t1", "ai-hq#152", SHA, "x1", 0, path=self.path, now=NOW)[0])
        ledger.record(ledger.attempt_entry("t1", "x1", "COMPLETED", "ai-hq#152", SHA, at=AT), self.path)
        with self.assertRaises(ledger.LedgerError):
            appr(task="t1\n", msg=MSG2 + "\n")
        self.assertFalse(ledger.claim_at("t1", "ai-hq#152", SHA, "x2", 0, path=self.path, now=NOW)[0])

    def test_future_dated_approval_blocked(self):
        ledger.record(ledger.approval_entry("t1", MSG, "r1", "승인", "user", "ai-hq#152", SHA, "s", 0,
                                            "2026-12-23T00:00:00Z", at="2026-12-20T00:00:00Z"), self.path)
        ok, why = self.check()
        self.assertFalse(ok)
        self.assertIn("미래", why)

    def test_small_clock_skew_allowed(self):
        ledger.record(ledger.approval_entry("t1", MSG, "r1", "승인", "user", "ai-hq#152", SHA, "s", 0,
                                            "2026-12-10T12:00:00Z", at="2026-12-09T12:03:00Z"), self.path)
        self.assertTrue(self.check()[0])

    def test_failed_before_running_does_not_hide_open_run(self):
        ledger.record(appr(), self.path)
        ledger.record(ledger.attempt_entry("t1", "x1", "FAILED", "ai-hq#152", SHA, at=AT), self.path)
        ledger.record(ledger.attempt_entry("t1", "x1", "RUNNING", "ai-hq#152", SHA, at=AT), self.path)
        ok, why = ledger.claim_at("t1", "ai-hq#152", SHA, "x9", 0, path=self.path, now=NOW)
        self.assertFalse(ok)
        self.assertIn("실행 중", why)

    def test_failed_after_running_frees_rerun(self):
        ledger.record(appr(), self.path)
        self.assertTrue(ledger.claim_at("t1", "ai-hq#152", SHA, "x1", 0, path=self.path, now=NOW)[0])
        ledger.record(ledger.attempt_entry("t1", "x1", "FAILED", "ai-hq#152", SHA, at=AT), self.path)
        self.assertTrue(ledger.claim_at("t1", "ai-hq#152", SHA, "x2", 0, path=self.path, now=NOW)[0])

    def test_line_breaking_chars_never_written(self):
        ledger.record(appr(), self.path)
        for ch in (" ", " ", "\x85", "\x1c"):
            with self.assertRaises(ledger.LedgerError):
                ledger.attempt_entry("t1", "x1", "RUNNING", "ai-hq#152", SHA, evidence="https://x" + ch + "y", at=AT)
            with self.assertRaises(ledger.LedgerError):
                ledger.approval_entry("t1", MSG2, "r" + ch, "승인", "user", "ai-hq#152", SHA, "s", 0, EXP, at=AT)
            with self.assertRaises(ledger.LedgerError):
                ledger.attempt_entry("t1", "x1", "RUNNING", "ai-hq#152", SHA, at=AT + ch)
            e = ledger.order_entry("t1", MSG2, "n", at=AT)
            e["note"] = "a" + ch + "b"  # 입력 검사를 건너뛴 줄도 쓰기 단계에서 막힘 (\x1c 는 json 이 \u001c 로 바꿔 안전)
            if ch == "\x1c":
                continue
            with self.assertRaises(ledger.LedgerError):
                ledger.record(e, self.path)
        self.ok()
        self.assertTrue(self.check()[0])

    def test_message_reused_by_unverified_or_ai_row_blocks(self):
        ledger.record(appr(), self.path)
        ledger.record(appr(provenance="UNVERIFIED", req="other"), self.path)
        self.assertFalse(self.check()[0])

    def test_pr_url_odd_target(self):
        with self.assertRaises(ledger.LedgerError):
            appr(target="ai-hq:x#1#2")
        e = appr(target="ai-hq:docs/a.md")
        self.assertEqual(e["evidence"], "")
        self.assertTrue(appr()["evidence"].endswith("/ai-hq/pull/152"))


class ClaimFailures(Base):
    """ChatGPT P0 검토 3절: claim 직후 종료 · 실행 성공 뒤 결과 기록 실패 · 원격 push 충돌 재검증.
    고아 RUNNING 은 탐지·차단만 하고 자동으로 풀지 않는다 (사람이 실제 결과를 확인하고 기록)."""

    def claim(self, attempt, path=None, now=NOW):
        return ledger.claim_at("t1", "ai-hq#152", SHA, attempt, 0, path=path or self.path, now=now)

    def test_killed_right_after_claim(self):
        ledger.record(appr(), self.path)
        code = ("import sys, os; sys.path.insert(0, sys.argv[1]); import ledger; from datetime import datetime, timezone; "
                "from pathlib import Path; ok, why = ledger.claim_at('t1', 'ai-hq#152', sys.argv[3], 'x1', 0, path=Path(sys.argv[2]), "
                "now=datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)); os._exit(9 if ok else 3)")
        r = subprocess.run([sys.executable, "-c", code, str(HQ / "dashboard"), str(self.path), SHA])
        self.assertEqual(r.returncode, 9)  # 실행권 확보 직후 강제 종료
        self.ok()
        self.assertEqual([x["state"] for x in ledger.read(self.path) if x.get("kind") == "실행"], ["RUNNING"])
        ok, why = self.claim("x2")
        self.assertFalse(ok)
        self.assertNotIn("고아", why)  # 아직 6시간 안
        later = datetime(2026, 12, 9, 18, 30, tzinfo=timezone.utc)
        ok, why = self.claim("x2", now=later)
        self.assertFalse(ok)  # 고아여도 자동 해제 안 함
        self.assertIn("고아 의심 x1", why)
        self.assertEqual([o["attempt"] for o in ledger.orphans(self.path, now=later)], ["x1"])
        self.assertEqual(ledger.orphans(self.path, now=NOW), [])
        # 사람이 실제 결과를 확인하고 FAILED 기록 → 그때만 새 시도 가능
        ledger.record(ledger.attempt_entry("t1", "x1", "FAILED", "ai-hq#152", SHA, result="종료 확인, 외부 변경 없음", at="2026-12-09T18:31:00Z"), self.path)
        self.assertTrue(self.claim("x2", now=later)[0])
        self.assertEqual(ledger.orphans(self.path, now=later), [])

    def test_success_then_result_record_failed(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("x1")[0])
        # 외부 작업은 성공했는데 COMPLETED 기록이 실패
        with mock.patch("ledger.os.replace", side_effect=OSError("push·디스크 실패")):
            with self.assertRaises(OSError):
                ledger.record(ledger.attempt_entry("t1", "x1", "COMPLETED", "ai-hq#152", SHA, at=AT), self.path)
        self.ok()
        ok, why = self.claim("x2")
        self.assertFalse(ok)  # 결과를 모르면 RUNNING 으로 남아 재실행 막음 (중복 실행 없음)
        self.assertIn("실행 중", why)
        later = datetime(2026, 12, 9, 18, 30, tzinfo=timezone.utc)
        self.assertEqual([o["attempt"] for o in ledger.orphans(self.path, now=later)], ["x1"])
        # 사람이 결과물을 확인하고 COMPLETED 를 다시 기록 → 같은 승인으로 다시 실행 못 함
        ledger.record(ledger.attempt_entry("t1", "x1", "COMPLETED", "ai-hq#152", SHA, evidence="https://github.com/o/r/pull/1",
                                           at="2026-12-09T18:31:00Z"), self.path)
        ok, why = self.claim("x3", now=later)
        self.assertFalse(ok)
        self.assertIn("이미 완료", why)
        self.assertEqual(ledger.orphans(self.path, now=later), [])

    def test_remote_push_conflict_revalidates(self):
        import shutil
        ledger.record(appr(), self.path)  # self.path = 원격(보관함 main) 역할
        base = self.path.read_text(encoding="utf-8")
        a = Path(self.dir.name) / "a.jsonl"
        b = Path(self.dir.name) / "b.jsonl"
        shutil.copy(self.path, a)
        shutil.copy(self.path, b)

        def push(local, seen):  # 원격이 내가 받은 뒤 바뀌었으면 거절 (강제 push 안 함)
            if self.path.read_text(encoding="utf-8") != seen:
                return False
            shutil.copy(local, self.path)
            return True

        self.assertTrue(self.claim("xa", path=a)[0])
        self.assertTrue(push(a, base))  # A 가 먼저 확정 → A 만 실행
        self.assertTrue(self.claim("xb", path=b)[0])  # B 는 로컬에선 통과하지만
        self.assertFalse(push(b, base))  # push 거절 → 실행 금지
        shutil.copy(self.path, b)  # 원격으로 되돌린 뒤 다시 claim (재검증)
        ok, why = self.claim("xb", path=b)
        self.assertFalse(ok)
        self.assertIn("실행 중", why)
        self.assertTrue(ledger.verify(self.path)[0])
        self.assertEqual([x["attempt"] for x in ledger.read(self.path) if x.get("kind") == "실행"], ["xa"])
        # A 완료 뒤에도 같은 승인을 B 가 다시 쓰지 못함 (동일 승인 중복 소비 방지)
        ledger.record(ledger.attempt_entry("t1", "xa", "COMPLETED", "ai-hq#152", SHA, at=AT), a)
        self.assertTrue(push(a, self.path.read_text(encoding="utf-8")))
        shutil.copy(self.path, b)
        ok, why = self.claim("xb2", path=b)
        self.assertFalse(ok)
        self.assertIn("이미 완료", why)

    def test_orphans_cli(self):
        ledger.record(appr(), self.path)
        ledger.record(ledger.attempt_entry("t1", "x1", "RUNNING", "ai-hq#152", SHA, at="2026-01-01T00:00:00Z"), self.path)
        r = subprocess.run([sys.executable, str(HQ / "dashboard" / "ledger.py"), "orphans"], capture_output=True, text=True,
                           env={**os.environ, "HQ_INBOX": self.dir.name})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("고아 의심 1건", r.stdout)
        self.assertEqual(len(ledger.read(self.path)), 2)  # 읽기만


class IntakeAndSyncStateTest(unittest.TestCase):
    """12-10 R1 intake(멱등·AI 작성자 거부) · R4 sync 상태 파일(입력 없음 vs 수집 실패)."""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.p = self.d / "ledger.jsonl"

    def items(self):
        return [{"id": MSG, "author": "user", "at": AT}, {"id": MSG2, "author": "agent", "at": AT}]

    def test_intake_idempotent_and_skips_non_user(self):
        n, skipped = ledger.intake(self.items(), self.p)
        self.assertEqual((n, len(skipped)), (1, 1))
        self.assertEqual(ledger.intake(self.items(), self.p)[0], 0)
        rows = ledger.read(self.p)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["msg"], rows[0]["note"], rows[0]["provenance"]), (MSG, "", "chat_cited"))
        self.assertTrue(ledger.verify(self.p)[0])

    def test_intake_never_makes_approval_and_rejects_bad_input(self):
        ledger.intake(self.items(), self.p)
        ok, why = ledger.check_at("msg-x", "ai-hq#1", SHA, NOW, path=self.p, cost=0)
        self.assertFalse(ok)  # 지시 줄은 승인이 아님
        n, sk = ledger.intake([{"id": "bad", "author": "user", "at": AT}, "x", {"id": MSG, "author": "user", "at": "어제"}], self.p)
        self.assertEqual((n, len(sk)), (0, 3))

    def test_intake_refuses_broken_chain(self):
        ledger.intake(self.items(), self.p)
        self.p.write_text(self.p.read_text(encoding="utf-8").replace('"label": "채팅 지시"', '"label": "변조"'), encoding="utf-8")
        with self.assertRaises(ledger.LedgerError):
            ledger.intake([{"id": MSG2, "author": "user", "at": AT}], self.p)

    def test_sync_state_separates_no_input_from_failure(self):
        st = ledger.write_sync_state(self.p, 0, order_rows=[{"at": "2026-12-04T06:15:40Z"}], decision_rows=[], now=AT)
        self.assertEqual((st["appended"], st["source_ok"], st["last_input_at"]), (0, True, "2026-12-04T06:15:40Z"))
        st = ledger.write_sync_state(self.p, 0, error="사슬 깨짐", order_rows=[], decision_rows=[], now=AT)
        self.assertFalse(st["source_ok"])
        self.assertEqual(json.loads((self.d / ledger.SYNC_STATE).read_text(encoding="utf-8"))["error"], "사슬 깨짐")
        self.assertEqual(ledger.verify(self.p)[1], 0)  # 상태 파일은 사슬을 안 건드림

    def test_sync_state_unreadable_source_is_failure(self):
        def boom():
            raise OSError("읽기 실패")
            yield
        st = ledger.write_sync_state(self.p, 0, order_rows=boom(), decision_rows=[], now=AT)
        self.assertFalse(st["source_ok"])

    def test_intake_rejects_non_list(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.intake({"id": MSG}, self.p)


class ReconcileTest(unittest.TestCase):
    """12-10 R2 reconcile: 원문 id 대조 보충 · 소급 금지(since) · 중복 방지 · NOT_RUN."""
    SINCE = "2026-12-09T00:00:00Z"

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.p = self.d / "ledger.jsonl"

    def state(self):
        return json.loads((self.d / ledger.SYNC_STATE).read_text(encoding="utf-8"))

    def test_appends_missing_only_after_since_and_is_idempotent(self):
        items = [{"id": MSG, "author": "user", "at": AT, "body_sha256": "a" * 64},
                 {"id": MSG2, "author": "user", "at": "2026-12-01T00:00:00Z"},  # since 이전 → 소급 안 함
                 {"id": "cmsg_AGENT00000000000000001", "author": "agent", "at": AT}]
        r = ledger.reconcile(items, self.SINCE, self.p)
        self.assertEqual((r["checked"], r["already"], r["appended"], len(r["skipped"])), (1, 0, 1, 1))
        self.assertEqual(ledger.read(self.p)[0]["body_sha256"], "a" * 64)
        r2 = ledger.reconcile(items, self.SINCE, self.p)
        self.assertEqual((r2["already"], r2["appended"]), (1, 0))
        self.assertEqual(self.state()["reconcile"]["status"], "PARTIAL")  # 목록만 = 완전성 미확인
        self.assertTrue(ledger.verify(self.p)[0])

    def test_no_duplicate_with_order_or_approval_path(self):
        ledger.record(ledger.order_entry("manual-task", MSG, "수동", at=AT), self.p)
        r = ledger.reconcile([{"id": MSG, "author": "user", "at": AT}], self.SINCE, self.p)
        self.assertEqual((r["already"], r["appended"]), (1, 0))
        self.assertEqual(len(ledger.read(self.p)), 1)

    def test_duplicate_ids_in_one_list_and_bad_hash(self):
        r = ledger.reconcile([{"id": MSG, "author": "user", "at": AT}, {"id": MSG, "author": "user", "at": AT},
                              {"id": MSG2, "author": "user", "at": AT, "body_sha256": "zz"}], self.SINCE, self.p)
        self.assertEqual((r["appended"], r["already"], len(r["skipped"])), (1, 1, 1))

    def test_not_run_state_is_distinct_and_refuses_broken_chain(self):
        ledger.write_reconcile_state(self.p, None, now=AT)
        self.assertEqual(self.state()["reconcile"]["status"], "NOT_RUN")
        ledger.reconcile([{"id": MSG, "author": "user", "at": AT}], self.SINCE, self.p)
        self.p.write_text(self.p.read_text(encoding="utf-8").replace('"label": "채팅 지시"', '"label": "변조"'), encoding="utf-8")
        with self.assertRaises(ledger.LedgerError):
            ledger.reconcile([{"id": MSG2, "author": "user", "at": AT}], self.SINCE, self.p)

    def test_never_creates_approval_and_requires_list_and_since(self):
        ledger.reconcile([{"id": MSG, "author": "user", "at": AT}], self.SINCE, self.p)
        self.assertFalse(ledger.check_at("msg-x", "ai-hq#1", SHA, NOW, path=self.p, cost=0)[0])
        with self.assertRaises(ledger.LedgerError):
            ledger.reconcile({"id": MSG}, self.SINCE, self.p)
        with self.assertRaises(ledger.LedgerError):
            ledger.reconcile([], "어제", self.p)

    def test_sync_state_keeps_reconcile_and_empty_list_refused(self):
        ledger.reconcile([{"id": MSG, "author": "user", "at": AT}], self.SINCE, self.p)
        ledger.write_sync_state(self.p, 0, order_rows=[], decision_rows=[], now=AT)
        self.assertEqual(self.state()["reconcile"]["status"], "PARTIAL")
        with self.assertRaises(ledger.LedgerError):
            ledger.reconcile([], self.SINCE, self.p)
        with self.assertRaises(ledger.LedgerError):  # 빈 목록 + 완료 표시 없음
            ledger.reconcile({"items": [], "complete": False}, self.SINCE, self.p)

    def test_unique_msg_inside_lock(self):
        # 대조 뒤 다른 경로가 같은 원문을 쓴 경우를 _append 가 잠금 안에서 거름
        e = ledger.order_entry("msg-" + MSG[-16:], MSG, "", at=AT)
        ledger.record(ledger.order_entry("other", MSG, "", at=AT), self.p)
        self.assertEqual(ledger._append(self.p, [e], unique_msg=True), 0)
        self.assertEqual(len(ledger.read(self.p)), 1)


class ReconcileR2Test(unittest.TestCase):
    """12-10 사용자 CONDITIONAL GO 3절 필수 검증: 완전성·페이지·마지막 지점·중단 재시도·부분 조회·동시 실행·민감정보·기존 기록 무변경."""
    SINCE = "2026-12-09T00:00:00Z"

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.p = self.d / "ledger.jsonl"

    def state(self):
        return json.loads((self.d / ledger.SYNC_STATE).read_text(encoding="utf-8"))["reconcile"]

    def pay(self, n, complete=True, has_more=False, pages=3):
        return {"items": [{"id": f"cmsg_PAGE{i:020d}", "author": "user", "at": f"2026-12-09T{10 + i // 60:02d}:{i % 60:02d}:00Z"} for i in range(n)],
                "complete": complete, "has_more": has_more, "pages": pages}

    def test_full_multi_page_ok_and_last_checked_point(self):
        r = ledger.reconcile(self.pay(130), self.SINCE, self.p, now=AT)
        st = self.state()
        self.assertEqual((st["status"], st["checked"], st["missing"], st["recovered"], st["unrecovered"], st["pages"]), ("OK", 130, 130, 130, 0, 3))
        self.assertEqual(st["last_checked_at"], "2026-12-09T12:09:00Z")  # 가장 늦은 원문 시각
        self.assertEqual(st["last_success_at"], AT)
        self.assertEqual(ledger.reconcile(self.pay(130), self.SINCE, self.p)["appended"], 0)

    def test_partial_fetch_never_counts_as_success(self):
        ledger.reconcile(self.pay(5), self.SINCE, self.p, now=AT)  # 성공 1회
        for pay in (self.pay(3, complete=False), self.pay(3, complete=True, has_more=True)):
            ledger.reconcile(pay, self.SINCE, self.p, now="2026-12-09T20:00:00Z")
            st = self.state()
            self.assertEqual(st["status"], "PARTIAL")
            self.assertEqual(st["last_success_at"], AT)  # 부분 조회는 마지막 성공 시각을 갱신하지 않음

    def test_failure_is_not_run_and_keeps_last_success(self):
        ledger.reconcile(self.pay(2), self.SINCE, self.p, now=AT)
        ledger.write_reconcile_state(self.p, None, now="2026-12-09T20:00:00Z", error="조회 도구 오류")
        st = self.state()
        self.assertEqual((st["status"], st["error"], st["last_success_at"]), ("NOT_RUN", "조회 도구 오류", AT))
        self.assertNotIn("checked", st)  # 0건으로 표시하지 않음

    def test_complete_empty_window_is_ok_zero(self):
        ledger.reconcile({"items": [], "complete": True, "has_more": False, "pages": 1}, self.SINCE, self.p, now=AT)
        st = self.state()
        self.assertEqual((st["status"], st["checked"]), ("OK", 0))

    def test_interrupted_append_then_retry_has_no_duplicates(self):
        real = ledger._append
        calls = {"n": 0}

        def boom(*a, **k):
            calls["n"] += 1
            raise OSError("중단")
        with mock.patch.object(ledger, "_append", boom):
            with self.assertRaises(OSError):
                ledger.reconcile(self.pay(4), self.SINCE, self.p)
        self.assertFalse(self.p.exists() and ledger.read(self.p))  # 반쪽 기록 없음
        ledger.reconcile(self.pay(4), self.SINCE, self.p)
        ledger.reconcile(self.pay(4), self.SINCE, self.p)
        self.assertEqual(len(ledger.read(self.p)), 4)
        self.assertTrue(ledger.verify(self.p)[0])

    def test_sensitive_body_never_stored_and_existing_rows_unchanged(self):
        ledger.record(ledger.order_entry("t0", MSG2, "기존", at=AT), self.p)
        before = self.p.read_text(encoding="utf-8")
        pay = self.pay(1)
        pay["items"][0]["body"] = "SECRET-TOKEN-xyz"
        pay["items"][0]["body_sha256"] = "c" * 64
        ledger.reconcile(pay, self.SINCE, self.p)
        after = self.p.read_text(encoding="utf-8")
        self.assertTrue(after.startswith(before))  # 기존 줄 불변 (덧붙이기만)
        self.assertNotIn("SECRET-TOKEN", after)
        self.assertNotIn("SECRET-TOKEN", (self.d / ledger.SYNC_STATE).read_text(encoding="utf-8"))

    def test_reconcile_creates_no_approval_or_budget_authority(self):
        ledger.reconcile(self.pay(3), self.SINCE, self.p)
        rows = ledger.read(self.p)
        self.assertTrue(all(r["kind"] == "지시" and r["state"] == "RECEIVED" for r in rows))
        self.assertFalse(ledger.check_at("msg-x", "ai-hq#1", SHA, NOW, path=self.p, cost=0)[0])

    def test_concurrent_reconcile_and_intake_no_duplicate(self):
        errs = []

        def run(fn):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        payload = self.pay(25)
        ts = [threading.Thread(target=run, args=(lambda: ledger.reconcile(payload, self.SINCE, self.p),)) for _ in range(3)]
        ts += [threading.Thread(target=run, args=(lambda: ledger.intake(payload["items"], self.p),)) for _ in range(3)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errs, [])
        msgs = [r["msg"] for r in ledger.read(self.p)]
        self.assertEqual(len(msgs), len(set(msgs)))
        self.assertEqual(len(msgs), 25)
        self.assertTrue(ledger.verify(self.p)[0])

    def test_invalid_item_or_missing_pages_blocks_ok(self):
        pay = self.pay(3)
        pay["items"].append({"id": "bad", "author": "user", "at": AT})  # 형식 불량 = 확인 못 한 항목
        ledger.reconcile(pay, self.SINCE, self.p, now=AT)
        self.assertEqual((self.state()["status"], self.state()["last_success_at"]), ("PARTIAL", None))
        for pg in (0, -1, None):
            pay2 = self.pay(2, pages=pg)
            if pg is None:
                del pay2["pages"]
            ledger.reconcile(pay2, self.SINCE, self.p)
            self.assertEqual(self.state()["status"], "PARTIAL")

    def test_non_user_items_are_normal_exclusion(self):
        pay = self.pay(2)
        pay["items"].append({"id": "cmsg_AGENT00000000000000009", "author": "agent", "at": AT})
        ledger.reconcile(pay, self.SINCE, self.p, now=AT)
        self.assertEqual(self.state()["status"], "OK")
