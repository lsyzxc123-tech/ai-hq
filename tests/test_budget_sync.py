import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))
import budget_sync as bs  # noqa: E402
import registry  # noqa: E402

REG = {"units": [
    {"id": "youtube", "name": "유튜브", "type": "company", "parent": "hq", "budget": {"monthly_usd": 70, "per_video_usd": 5}},
    {"id": "pta", "name": "Price Tag Atlas", "type": "project", "parent": "youtube", "budget": {"monthly_usd": None}},
]}
MD = "| 프로젝트 | 저장소 | 상태 | 월 한도 | 다음 | 왜 | 확인 |\n|---|---|---|---|---|---|---|\n| 유튜브 | r | 진행 | $70 (API 전용) | | | |\n"
CFG = "CAP_PER_VIDEO = 5.00\nCAP_PER_MONTH = 70.00  # x\n"


class T(unittest.TestCase):
    def test_real_files_agree(self):
        """실제 명부 ↔ projects.md: 한쪽만 고치면 CI 가 막는다."""
        err, _, _ = bs.check(registry.load(), (HQ / "projects.md").read_text(encoding="utf-8"))
        self.assertEqual(err, [])

    def test_match_is_clean(self):
        self.assertEqual(bs.check(REG, MD, CFG)[:2], ([], []))

    def test_projects_md_drift_is_error(self):
        err, _, _ = bs.check(REG, MD.replace("$70", "$50"))
        self.assertEqual(len(err), 1)
        self.assertIn("projects.md", err[0])

    def test_code_cap_drift_is_warning_and_missing_is_not_run(self):
        _, warn, _ = bs.check(REG, MD, CFG.replace("70.00", "50.00").replace("5.00", "3.00"))
        self.assertEqual(len(warn), 2)
        _, _, nr = bs.check(REG, MD, None)
        self.assertEqual(len(nr), 1)
        _, _, nr = bs.check(REG, MD, "garbage")
        self.assertEqual(len(nr), 1)

    def test_channel_inherits_youtube_limit(self):
        """채널(pta)은 한도가 없고 상위 유튜브 한도를 코드 상한과 대조한다. 새 채널을 더해도 같다."""
        reg = {"units": REG["units"] + [{"id": "ch2", "name": "다른 채널", "type": "project", "parent": "youtube", "budget": {"monthly_usd": None}}]}
        self.assertEqual(bs.check(reg, MD, CFG)[:2], ([], []))
        _, warn, _ = bs.check(reg, MD, CFG.replace("70.00", "50.00"))
        self.assertEqual(len(warn), 1)

    def test_first_amount_not_concatenated(self):
        self.assertEqual(bs.first_amount("$70 (API 전용 상한, 영상당 $5)"), 70.0)
        self.assertEqual(bs.first_amount("$50 (Claude Pro $20 포함)"), 50.0)


if __name__ == "__main__":
    unittest.main()
