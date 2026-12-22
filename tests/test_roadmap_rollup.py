"""sync.link_rollup: 한 프로젝트의 단계 목록이 다른 프로젝트 단계의 항목으로 자동 따라오는지. 네트워크 없음."""
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HQ / "dashboard"))
import sync  # noqa: E402

SRC = """## 위
### 1. 아래 것
<!-- 하위 시작: 아래 -->
- [ ] 낡은 줄
<!-- 하위 끝 -->

## 아래
### 1. 가
- [x] a
### 2. 나
- [x] b
- [ ] c
### 3. 다
- [ ] d
"""


class Rollup(unittest.TestCase):
    def test_phases_follow_status(self):
        log = []
        out = sync.link_rollup(SRC, log)
        self.assertIn("- [x] 가\n- [~] 나\n- [ ] 다", out)
        self.assertNotIn("낡은 줄", out)

    def test_unknown_project_left_alone(self):
        log = []
        src = SRC.replace("하위 시작: 아래", "하위 시작: 없는것")
        self.assertEqual(sync.link_rollup(src, log), src)
        self.assertTrue(log)

    def test_idempotent(self):
        once = sync.link_rollup(SRC, [])
        self.assertEqual(sync.link_rollup(once, []), once)

    def test_real_roadmap_block_matches_source(self):
        text = (HQ / "roadmap.md").read_text(encoding="utf-8")
        self.assertEqual(sync.link_rollup(text, []), text)


if __name__ == "__main__":
    unittest.main()
