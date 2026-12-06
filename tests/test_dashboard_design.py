"""디자인 시스템 v1 불변 조건 (dashboard/page.html)."""
import re
import unittest
from pathlib import Path

PAGE = (Path(__file__).resolve().parents[1] / "dashboard" / "page.html").read_text(encoding="utf-8")


class DesignSystem(unittest.TestCase):
    def test_dark_tokens_scoped_to_dashboard(self):
        self.assertIn(".hq{color-scheme:dark;", PAGE)
        self.assertIn("--font-anthropic-serif:var(--ds-font)", PAGE)

    def test_every_overview_draw_is_registered(self):
        start = PAGE.index("data-view='summary'")
        summary = PAGE[start:PAGE.index("data-view='orders'")]
        for name in re.findall(r"data-draw='(\w+)'", summary):
            self.assertRegex(PAGE, r"(hq|dash\.draw)\('" + name + "'", name)

    def test_overview_cards_carry_provenance(self):
        for name in ("urgent", "phases", "autonomy", "matrix", "chatEntry"):
            body = PAGE[PAGE.index("hq('" + name + "'"):]
            body = body[:body.index("\n});")]
            self.assertIn("prov(", body, name)

    def test_unknown_is_never_drawn_as_zero_or_ok(self):
        self.assertIn("'기록 없음', '이번 달 비용 기록 파일이 없음 (0원이라는 뜻 아님)'", PAGE)
        self.assertIn("정상으로 보지 않음", PAGE)

    def test_status_red_not_a_category_color(self):
        line = re.search(r"const LINES = \[([^\]]+)\]", PAGE).group(1).lower()
        self.assertNotIn("#ff6b6b", line)
        self.assertNotIn("#e6261f", line)

    def test_no_secret_or_token_names_in_page(self):
        self.assertNotRegex(PAGE, r"(?i)ghp_|github_pat_|HQ_DECISION_TOKEN")


if __name__ == "__main__":
    unittest.main()
