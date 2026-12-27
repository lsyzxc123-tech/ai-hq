"""A2 그림자 기준선 동안 고정 파일(discover.DET_FILES) 변경을 PR 시험에서 막는다 (사용자 12-08 조건 4).

registry/a2_freeze.json 의 active 가 true 인 동안 감지·정책 코드 해시가 고정 값과 같아야 한다.
바꿔야 하면: A2 판정을 끝내고 active=false 로 하거나, 사용자 재시작 승인 뒤 attempt 를 올리고 det_hash 를 새로 적는다.
판정을 끝낼 때(active=false)는 attempt 를 올리지 않고 그 시도의 결과를 history 에 남긴다 — 다음 시도는 새 사전 등록 + 사용자 승인 뒤에만.
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))
import discover  # noqa: E402

FZ = json.loads((ROOT / "registry" / "a2_freeze.json").read_text(encoding="utf-8"))


class A2Freeze(unittest.TestCase):
    def test_frozen_files_unchanged(self):
        if not FZ["active"]:
            self.skipTest("A2 고정 꺼짐")
        self.assertEqual(discover.det_hash(), FZ["det_hash"],
                         "A2 기준선 고정 파일(discover.DET_FILES)이 바뀜 — 되돌리거나 사용자 재시작 승인 뒤 attempt 를 올림 "
                         "(docs/AUTONOMY_A2_BASELINE.md 0절)")

    def test_freeze_shape(self):
        self.assertIs(type(FZ["attempt"]), int)
        self.assertGreaterEqual(FZ["attempt"], 1)
        past = [h["attempt"] for h in FZ["history"]]
        # 지난 시도는 지우지 않고 전부 남김. 판정이 끝나 꺼진(active=false) 시도는 다음 시도를 열지 않고도 history 에 결과를 남긴다.
        closed = not FZ["active"] and bool(past) and past[-1] == FZ["attempt"]
        self.assertEqual(past, list(range(1, FZ["attempt"] + (1 if closed else 0))))
        if FZ["active"]:
            self.assertNotIn(FZ["attempt"], past)  # 돌고 있는 시도에 결과를 미리 적지 않음
        else:
            self.assertTrue(closed, "고정을 끄려면 이번 시도의 결과·사유를 history 에 남겨야 함 (사유 없이 끄기 금지)")
        for h in FZ["history"]:
            self.assertIn(h["result"], ("FAIL", "PASS", "ABORTED"))
            self.assertTrue(h["reason"].strip())
            self.assertLessEqual(h["from"], h["to"])
            self.assertEqual(len(h["det_hash"]), 16)
            if h["attempt"] == FZ["attempt"]:    # 끝난 이번 시도: 시작 뒤에 끝남, 해시는 고정했던 값 그대로 (judge 가 이 값으로 다시 잼)
                self.assertLess(FZ["attempt_start"], h["to"])
                self.assertLessEqual(FZ["attempt_start"], h["from"])
                self.assertEqual(h["det_hash"], FZ["det_hash"])
            else:
                self.assertLessEqual(h["to"], FZ["attempt_start"])
        self.assertEqual(len(FZ["det_hash"]), 16)


if __name__ == "__main__":
    unittest.main()
