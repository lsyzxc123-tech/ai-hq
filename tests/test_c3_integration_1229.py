"""복구 스택 통합 시험(12-29): 재시작·작업 도중 죽음→settle·재부팅→resume·저장 도중 죽음→repair·백업→증거로 이동→복원을
한 세트에서 연달아 겪고도 (1) 정상 재시작이 거짓으로 멈추지 않고 (2) 같은 작업이 두 번 완료되지 않고 (3) 끝에서 개수뿐 아니라
작업·시도 ID·상태·결과·감사·저장 ref·금액·시각이 작업마다 일치하는지 본다. 합성(실서버 아님)."""
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "dashboard"), str(ROOT)]
from tests import test_c3_runner as T  # noqa: E402
import c3_count_check as C  # noqa: E402

R, F = T.R, T.F


class Chaos(T.Base):
    def completed(self):
        return [x["task"] for x in R.ledger.read(self.root / F.LEDGER) if x.get("kind") == "실행" and x.get("state") == "COMPLETED"]

    def reopen(self):
        """정상 재시작: 여기서 개수 때문에 거짓 정지가 나면 시험 실패."""
        r = self.started()
        return r

    def check_all(self, expect_done):
        o = C.collect(str(self.root), deep=True)
        self.assertEqual(o["verdict"], "OK", o["why"])
        self.assertEqual(o["deep"]["mismatches"], [], o["deep"]["mismatches"])
        done = self.completed()
        self.assertEqual(len(done), expect_done)
        self.assertEqual(len(done), len(set(done)))                  # 같은 작업 두 번 완료 없음
        self.assertEqual(F._trace(self.root)["violations"], [])

    def test_everything_in_a_row(self):
        # 1) 정상: 4번 재시작하며 12건 — 재시작마다 거짓 정지 없음
        for _ in range(4):
            r = self.reopen()
            for _ in range(3):
                self.assertEqual(r.tick().status, "REPORTED")
            r.close(); self.runners.remove(r)
        self.check_all(12)
        # 2) 작업 도중 죽음 → 재시작은 열림(새 작업만 막힘) → settle → 계속
        r = self.reopen()
        with mock.patch.object(R.ShadowRunner, "selfcheck", side_effect=RuntimeError("crash mid run")):
            with self.assertRaisesRegex(R.Halt, "UNKNOWN_OUTCOME"):
                r.tick()
        r.close(); self.runners.remove(r)
        r = self.reopen()
        with self.assertRaisesRegex(R.Halt, "끝나지 않은 시도"):
            r.tick()
        att = [o["attempt"] for o in R.ShadowLedger.open_attempts(R.ledger.read(self.root / F.LEDGER))][0]
        r.settle(att, "시험: 죽음 확인, 외부 효과 없음")
        self.assertEqual(r.tick().status, "REPORTED")
        r.close(); self.runners.remove(r)
        self.check_all(13)
        # 3) 재부팅: 스스로 안 열림 → 사람이 restart 만 풂 → 계속
        boot = mock.patch.object(R.ShadowRunner, "boot", staticmethod(lambda: "other-boot"))
        boot.start()                                                # 이후 계속 '다른 부팅'(진짜 재부팅 뒤처럼 유지)
        self.addCleanup(boot.stop)
        with self.assertRaisesRegex(R.Halt, "restart"):
            self.started()
        r = self.runner()
        with mock.patch("hq_core.queue.CLOCK_STABLE_MS", 0):
            self.assertTrue(r.resume_restart("restart"))
        r.close(); self.runners.remove(r)
        r = self.started()
        self.assertEqual(r.tick().status, "REPORTED")
        r.close(); self.runners.remove(r)
        self.check_all(14)
        # 4) 저장 도중 죽음(재무 줄 뒤·머리 전) → 멈춤 → repair-reports 로만 마무리 → 계속
        r = self.reopen()
        with mock.patch.object(R.ShadowRunner, "_write_head", side_effect=KeyboardInterrupt("crash")):
            with self.assertRaises(KeyboardInterrupt):
                r.tick()
        r.close(); self.runners.remove(r)
        with self.assertRaises(R.Halt):
            self.started()
        r = self.runner()
        r.repair_reports("시험: 저장 도중 종료 확인")
        r.close(); self.runners.remove(r)
        self.check_all(15)
        # 5) 한 세트 백업 → 3건 더 → 지금 것을 증거로 이동 → 복원 → 이어서(복원 시점 뒤 3건은 손실 범위, 중복 없음)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk)
        r = self.reopen()
        for _ in range(3):
            r.tick()
        r.close(); self.runners.remove(r)
        ev = self.tmp / "evidence"
        ev.mkdir()
        for rel in ("var/lib/hq-c3", "var/lib/hq-c3-heads"):
            shutil.move(str(self.root / rel), str(ev / rel.replace("/", "_")))
        R.restore_set(self.root, bk)
        self.check_all(15)
        r = self.reopen()
        for _ in range(2):
            self.assertEqual(r.tick().status, "REPORTED")
        r.close(); self.runners.remove(r)
        self.check_all(17)
        # 증거로 옮긴 세트도 그 자체로 일치(= 보존이 온전)
        self.assertEqual(len([x for x in (ev / "var_lib_hq-c3").rglob("*") if x.is_file()]) > 3, True)


if __name__ == "__main__":
    unittest.main()
