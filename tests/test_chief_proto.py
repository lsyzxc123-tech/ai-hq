"""비서실장 시제품 시험 (네트워크 없음): python -m unittest tests.test_chief_proto
읽기 전용·합성 표시·토큰 일치·지시문 4절 기능 9개."""
import json
import re
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
HTML = (HQ / "prototype" / "chief" / "index.html").read_text(encoding="utf-8")
TOK = json.loads((HQ / "design" / "tokens.json").read_text(encoding="utf-8"))


class ChiefProto(unittest.TestCase):
    def test_tokens_match_design_tokens(self):
        for name, value in TOK["color"].items():
            self.assertIn(f"--ds-{name}:{value}", HTML, name)

    def test_read_only_no_network_no_storage(self):
        for bad in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", "localStorage", "sessionStorage",
                    "document.cookie", "http://", "https://", "<form action", "Authorization", "Bearer"):
            self.assertNotIn(bad, HTML, bad)

    def test_marked_synthetic_and_noindex(self):
        self.assertIn("합성 자료", HTML)
        self.assertIn('name="robots" content="noindex"', HTML)

    def test_required_features_present(self):
        for need in ("비서실장 채팅", "오늘의 경영 브리핑", "업무 지시", "결정할 것", "프로젝트별 진행",
                     "비용·재무", "위험·동결", "완료된 업무", "병렬 작업"):
            self.assertIn(need, HTML, need)
        for button in ("승인</button>", "거절</button>", "보류</button>"):
            self.assertIn(button, HTML)

    def test_fact_estimate_unverified_ai_tags(self):
        for tag in ("사실", "추정", "미검증", "AI 권고"):
            self.assertIn(f'["{tag}"', HTML)

    def test_every_card_has_source_line(self):
        self.assertEqual(len(re.findall(r'<section class="card">', HTML)), 9)
        self.assertEqual(len(re.findall(r'class="src"', HTML)), 9)

    def test_unknown_never_shown_as_zero(self):
        self.assertIn("비용 모름", HTML)
        self.assertIn("모름은 0 에 더하지 않고", HTML)


if __name__ == "__main__":
    unittest.main()
