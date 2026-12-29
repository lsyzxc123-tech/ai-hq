"""C3-0 그림자 실행기: 상태 전이 탐색(ORBIT F-04, 2026-12-30)이 찾은 반례의 재현과 회귀 시험. 합성만(서버·네트워크 없음).

F04-A 킬스위치가 복원·새 시작으로 서명 없이 풀림  → 복원·init 이 이어받고, 풀기는 Hub 의 서명 해제뿐
F04-B 초기 설정 도중 멈춘 큐가 안 잡힌 오류(1)로 재시작 고리  → 정지(3)
F04-E 복구 명령(settle·repair-reports·resume-clock)이 잠금 없이 돌아 실행기·백업과 겹침  → 잠금
F04-F 디스크 가득이 전부 안 잡힌 오류(1)  → 정지(3)와 안내
PASS 는 운영 PASS 가 아니다."""
import contextlib
import errno
import io
import json
import os
import shutil
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import c3_facts as F  # noqa: E402
import c3_runner as R  # noqa: E402
from tests import test_c3_runner as T  # noqa: E402

PLACES = (F.QUEUE_DIR, F.BASE + "/ledger", F.BASE + "/stores", F.HEADS)


class Base(T.Base):
    def run_n(self, n):
        r = self.started()
        for _ in range(n):
            r.tick()
        r.close(); self.runners.remove(r)

    def aside(self, name="evidence"):
        """복구 문구 ②: 지금 세트를 증거 폴더로 통째로 옮김(사람 손)."""
        ev = self.tmp / name
        ev.mkdir()
        for rel in ("var/lib/hq-c3", "var/lib/hq-c3-heads"):
            shutil.move(str(self.root / rel), str(ev / rel.replace("/", "_")))
        return ev

    def empty_places(self):
        for d in PLACES:
            (self.root / d).mkdir(parents=True, exist_ok=True)

    def kill(self):
        r = self.runner()
        try:
            self.assertTrue(r._open_hub().kill(R.EXEC_ID, "f04_test"))
        finally:
            r.close(); self.runners.remove(r)

    def killed(self):
        q = next((self.root / F.QUEUE_DIR).glob("*.sqlite3"))
        c = sqlite3.connect(str(q))
        try:
            return c.execute("SELECT kill_at FROM control_state WHERE id=1").fetchone()[0] is not None
        finally:
            c.close()

    def refused_by_the_stop(self):
        r = self.started()
        with self.assertRaisesRegex(R.Halt, "emergency stop"):
            r.tick()
        r.close(); self.runners.remove(r)

    def recover_rows(self):
        return [json.loads(x) for x in (self.root / F.BASE / "ledger/recover.jsonl").read_text(encoding="utf-8").splitlines()]

    def cli(self, *argv):
        """main() 을 시험 키·정책으로: 실행기 만드는 부분만 바꿔 끼움. (종료 코드, 화면 오류 글)"""
        made, real = [], R.ShadowRunner

        def make(root, recovery=False):
            r = real(self.root, key_owner_uid=os.getuid(), policy_path=self.policy_path, key_path=self.pub,
                               out=lambda *_: None, recovery=recovery)
            made.append(r)
            return r
        err = io.StringIO()
        with mock.patch.object(R, "ShadowRunner", make), contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = R.main(list(argv) + ["--root", str(self.root)])
        return code, err.getvalue()


class StopSurvivesRestore(Base):
    """F04-A: 킬스위치는 큐 파일 안에만 있다. 증거로 옮기고 그 전 백업을 복원하면 서명 해제 없이 풀렸다."""

    def test_restore_carries_the_emergency_stop(self):
        self.run_n(2)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk, key_owner_uid=os.getuid())      # 킬스위치 전의 백업(완료 수는 같음: 되감기 거절에 안 걸림)
        self.kill()
        self.refused_by_the_stop()
        ev = self.aside()
        out = R.restore_set(self.root, bk, reason="시험: 같은 시점 복원", evidence=ev / "var_lib_hq-c3", key_owner_uid=os.getuid())
        self.assertTrue(out["kill_carried"])
        row = self.recover_rows()[-1]
        self.assertEqual((row["kind"], row["after"]["stop"]["kill_carried"]), ("restore-set", True))
        self.assertTrue(row["after"]["stop"]["evidence"]["kill"])
        self.assertFalse(row["after"]["stop"]["backup"]["kill"])
        self.refused_by_the_stop()                                   # 복원 뒤에도 일이 나가지 않음
        self.assertTrue(self.killed())
        self.assertFalse((self.root / F.HEADS / R.KILL_CARRY).exists())          # 표식은 걸고 나서 이름만 바뀜(지우지 않음)
        self.assertTrue(list((self.root / F.HEADS).glob(R.KILL_CARRY + ".applied-*")))
        r = self.started()
        r._admin("release_kill")                                     # Hub 의 서명 해제만이 푼다
        self.assertEqual(r.tick().status, "REPORTED")
        self.assertEqual(F._trace(self.root)["violations"], [])

    def test_no_stop_in_the_evidence_carries_nothing(self):
        self.run_n(2)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk, key_owner_uid=os.getuid())
        ev = self.aside()
        out = R.restore_set(self.root, bk, reason="시험", evidence=ev / "var_lib_hq-c3", key_owner_uid=os.getuid())
        self.assertFalse(out["kill_carried"])
        self.assertEqual(self.started().tick().status, "REPORTED")
        self.assertFalse(self.killed())

    def test_an_unreadable_evidence_queue_counts_as_stopped(self):
        self.run_n(1)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk, key_owner_uid=os.getuid())
        ev = self.aside()
        q = next((ev / "var_lib_hq-c3/queue").glob("*.sqlite3"))
        for e in ("-wal", "-shm"):
            if Path(str(q) + e).exists():
                Path(str(q) + e).unlink()
        q.write_bytes(b"\x00" * 4096)                                # 킬스위치가 없었다고 말해 줄 수 있는 것이 없음
        out = R.restore_set(self.root, bk, reason="시험", evidence=ev / "var_lib_hq-c3", key_owner_uid=os.getuid())
        self.assertTrue(out["kill_carried"])
        self.assertEqual(self.recover_rows()[-1]["after"]["stop"]["evidence"], "UNREADABLE")
        self.refused_by_the_stop()

    def test_the_evidence_folder_is_only_read(self):
        self.run_n(1)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk, key_owner_uid=os.getuid())
        self.kill()
        ev = self.aside()
        before = sorted((str(p.relative_to(ev)), p.stat().st_size, p.stat().st_mtime_ns) for p in ev.rglob("*") if p.is_file())
        R.restore_set(self.root, bk, reason="시험", evidence=ev / "var_lib_hq-c3", key_owner_uid=os.getuid())
        after = sorted((str(p.relative_to(ev)), p.stat().st_size, p.stat().st_mtime_ns) for p in ev.rglob("*") if p.is_file())
        self.assertEqual(before, after)


class FreshStartIsExplicit(Base):
    """F04-A(가)·F01-13(나): 비워진 자리에서 서비스가 다시 뜨면 조용히 새 큐를 만들어 같은 작업 이름을 또 돌렸고,
    킬스위치·정지도 사라졌다. 명령줄 실행(run/once)은 새 큐를 만들지 않고, 새 큐는 사람이 init 로만 만든다."""

    def test_run_never_begins_a_new_queue_by_itself(self):
        self.run_n(1)
        self.aside()
        self.empty_places()
        code, err = self.cli("once")
        self.assertEqual(code, R.HALT)
        self.assertIn("큐가 비어 있음", err)
        self.assertEqual(list((self.root / F.QUEUE_DIR).glob("*.sqlite3*")), [])   # 빈 큐 파일도 안 남김(복원 자리를 막지 않음)

    def test_init_makes_the_queue_and_leaves_a_record(self):
        code, err = self.cli("init", "--reason", "시험: 첫 설치")
        self.assertEqual((code, err), (0, ""))
        row = self.recover_rows()[-1]
        self.assertEqual((row["kind"], row["before"]["evidence"], row["after"]["kill_carried"]), ("init", "NOT_GIVEN", False))
        self.assertEqual(self.cli("once")[0], 0)
        self.assertEqual(F._trace(self.root)["violations"], [])

    def test_init_carries_the_emergency_stop_of_the_set_moved_aside(self):
        self.run_n(1)
        self.kill()
        ev = self.aside()
        self.empty_places()
        code, err = self.cli("init", "--reason", "시험: 백업 없이 새로 시작", "--evidence", str(ev / "var_lib_hq-c3"))
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(self.recover_rows()[-1]["after"]["kill_carried"])
        self.assertTrue(self.killed())
        code, err = self.cli("once")
        self.assertEqual(code, R.HALT)
        self.assertIn("emergency stop", err)

    def test_init_refuses_places_that_are_not_empty_and_a_wrong_evidence_path(self):
        self.run_n(1)
        code, err = self.cli("init", "--reason", "시험: 이미 도는 자리")
        self.assertEqual(code, R.HALT)
        self.assertIn("비어 있지 않음", err)
        self.aside()
        self.empty_places()
        code, err = self.cli("init", "--reason", "시험: 경로 오기", "--evidence", str(self.tmp / "no-such-folder"))
        self.assertEqual(code, R.HALT)
        self.assertIn("찾을 수 없음", err)
        self.assertEqual(list((self.root / F.QUEUE_DIR).glob("*.sqlite3*")), [])

    def test_a_queue_left_half_made_stops_instead_of_crashing(self):
        """F04-B: 초기 설정 도중 죽은 큐. 전에는 다음 시작마다 PermissionError(종료 1 → 자동 재시작 고리)."""
        r = self.runner()
        real, n = R.ShadowRunner._admin, [0]

        def admin(me, op, **args):
            n[0] += 1
            if n[0] == 5:
                raise KeyboardInterrupt("crash")
            return real(me, op, **args)
        with mock.patch.object(R.ShadowRunner, "_admin", admin):
            with self.assertRaises(KeyboardInterrupt):
                r.open()
        r.close(); self.runners.remove(r)
        with self.assertRaisesRegex(R.Halt, "초기 설정이 끝나지 않은 큐"):
            self.runner().open(exclusive=True)


class RecoveryCommandsTakeTheLock(Base):
    """F04-E: settle·repair-reports·resume-clock 은 잠금 없이 돌았다. 도는 실행기 옆에서 settle 하면 방금 끝난 작업이
    FAILED 로 닫히고, repair-reports 는 실행기(또는 서로)와 같은 임시 파일을 써 안 잡힌 오류로 나갔다."""

    def test_refused_while_a_runner_holds_the_lock(self):
        self.run_n(1)
        a = self.runner()
        a.open(exclusive=True)
        for argv in (("repair-reports", "--reason", "시험"), ("settle", "--attempt", "c3s-q-1-a1", "--reason", "시험"),
                     ("resume-clock", "--confirm", "restart")):
            code, err = self.cli(*argv)
            self.assertEqual(code, R.HALT, argv)
            self.assertIn("잠금 보유", err, argv)
        a.close(); self.runners.remove(a)
        code, err = self.cli("resume-clock", "--confirm", "restart")          # 잠금이 풀리면 명령 자체의 판단으로 넘어감
        self.assertNotIn("잠금 보유", err)

    def test_refused_while_a_backup_is_being_taken(self):
        self.run_n(1)
        real, seen = shutil.copy2, []

        def copy(src, dst, **k):
            if not seen:
                seen.append(self.cli("repair-reports", "--reason", "시험"))
            return real(src, dst, **k)
        with mock.patch.object(R.shutil, "copy2", copy):
            R.backup_set(self.root, self.tmp / "bk", key_owner_uid=os.getuid())
        self.assertEqual(seen[0][0], R.HALT)
        self.assertIn("잠금 보유", seen[0][1])


class SettleBeforeTheHubTookTheJob(Base):
    """F04-H: 원장 시작 줄을 쓴 직후·Hub 가 작업을 받기 전에 죽으면(쓰기 2번 사이) 열린 시도 + 대기 중 작업이 남는다.
    실행기는 열린 시도 때문에 멈추고, settle 은 '멈춘 상태가 아님'으로 영영 거절했다(제자리 복구 길 없음)."""

    def died_before_claim(self):
        self.run_n(1)
        r = self.started()
        with mock.patch.object(r.hub, "claim", side_effect=KeyboardInterrupt("crash")):
            with self.assertRaises(KeyboardInterrupt):
                r.tick()
        r.close(); self.runners.remove(r)
        rows = R.ledger.read(self.root / F.LEDGER)
        (attempt,) = [x["attempt"] for x in R.ShadowLedger.open_attempts(rows)]
        return attempt

    def test_settle_closes_it_and_the_job_can_never_run(self):
        attempt = self.died_before_claim()
        with self.assertRaisesRegex(R.Halt, "끝나지 않은 시도"):
            self.started().tick()
        code, err = self.cli("settle", "--attempt", attempt, "--reason", "시험: Hub 인수 전 멈춤 확인")
        self.assertEqual((code, err), (0, ""))
        q = next((self.root / F.QUEUE_DIR).glob("*.sqlite3"))
        c = sqlite3.connect(str(q))
        try:
            self.assertEqual([x[0] for x in c.execute("SELECT state FROM jobs ORDER BY id")], ["succeeded", "cancelled"])
        finally:
            c.close()
        rows = [x for x in R.ledger.read(self.root / F.LEDGER) if x.get("attempt") == attempt]
        self.assertEqual([x["state"] for x in rows], ["RUNNING", "FAILED"])
        r = self.started()
        self.assertEqual(r.tick().status, "REPORTED")                          # 다음 작업은 새 이름으로 이어짐
        done = [x["task"] for x in R.ledger.read(self.root / F.LEDGER) if x["state"] == "COMPLETED"]
        self.assertEqual(len(done), len(set(done)))
        self.assertEqual(F._trace(self.root)["violations"], [])

    def test_settle_can_be_run_again_after_dying_between_its_two_steps(self):
        attempt = self.died_before_claim()
        with mock.patch.object(R.ledger, "finish", side_effect=KeyboardInterrupt("crash")):
            with self.assertRaises(KeyboardInterrupt):
                self.cli("settle", "--attempt", attempt, "--reason", "시험: 닫는 도중 멈춤")
        code, err = self.cli("settle", "--attempt", attempt, "--reason", "시험: 다시 닫음")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.started().tick().status, "REPORTED")


class DiskFull(Base):
    """F04-F: 디스크 가득은 어느 지점에서든 안 잡힌 오류(종료 1)였다. 다시 띄워도 같은 자리에서 또 죽는다 → 정지(3)와 안내."""

    def leave(self, error):
        self.run_n(1)
        with mock.patch.object(R.ShadowRunner, "tick", side_effect=error):
            return self.cli("once")

    def test_no_space_is_a_halt_with_what_to_do(self):
        for error in (OSError(errno.ENOSPC, "No space left on device"), sqlite3.OperationalError("database or disk is full"),
                      sqlite3.OperationalError("disk I/O error")):
            code, err = self.leave(error)
            self.assertEqual(code, R.HALT, error)
            self.assertIn("자리를 비운 뒤", err)
            shutil.rmtree(self.root / "var"); self.empty_places()

    def test_other_errors_keep_their_old_path(self):
        with self.assertRaises(PermissionError):
            self.leave(PermissionError(errno.EACCES, "Permission denied"))
        shutil.rmtree(self.root / "var"); self.empty_places()
        with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
            self.leave(sqlite3.OperationalError("database is locked"))

    def test_backup_out_of_space_is_a_halt_and_the_half_copy_is_kept_marked(self):
        self.run_n(1)
        real = R.backup_set
        as_me = lambda root, out, **kw: real(root, out, key_owner_uid=os.getuid(), **kw)      # 시험 키 주인 = 이 계정(root 가 아니어도 CI 에서 돌게)
        with mock.patch.object(R.shutil, "copy2", side_effect=OSError(errno.ENOSPC, "No space left on device")), \
                mock.patch.object(R, "backup_set", as_me):
            code, err = self.cli("backup-set", "--dir", str(self.tmp / "bk"))
        self.assertEqual(code, R.HALT)
        self.assertIn("자리를 비운 뒤", err)
        self.assertFalse((self.tmp / "bk").exists())
        self.assertTrue(list(self.tmp.glob("bk.FAILED-*")))


if __name__ == "__main__":
    unittest.main()
