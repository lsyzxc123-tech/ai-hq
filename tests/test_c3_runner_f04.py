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
        with mock.patch.object(R.shutil, "copy2", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            code, err = self.cli("backup-set", "--dir", str(self.tmp / "bk"))
        self.assertEqual(code, R.HALT)
        self.assertIn("자리를 비운 뒤", err)
        self.assertFalse((self.tmp / "bk").exists())
        self.assertTrue(list(self.tmp.glob("bk.FAILED-*")))


if __name__ == "__main__":
    unittest.main()
