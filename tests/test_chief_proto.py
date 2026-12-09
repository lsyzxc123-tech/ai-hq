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
                    "document.cookie", "http://", "https://", "Authorization", "Bearer", "eval(", "new Function",
                    "<script src", "<link", "<img", "<iframe", "window.open", "location.", "import(", "navigator.",
                    "indexedDB", "@import", "url("):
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

    def test_sample_brief_matches_real_contract(self):
        # 시제품의 브리핑 표본이 dashboard/brief.py 의 실제 검사(check_brief)를 통과해야 한다
        import sys
        sys.path.insert(0, str(HQ / "dashboard"))
        import brief
        m = re.search(r'<script type="application/json" id="brief-sample">(.*?)</script>', HTML, re.S)
        sample = json.loads(m.group(1))
        self.assertEqual(brief.check_brief(sample), [])
        self.assertEqual({x["kind"] for x in sample["items"]}, set(brief.KINDS))
        real = brief.build(watch_runner=None)  # 실제 모양과 최상위 칸이 같은지
        self.assertEqual(set(sample), set(real))
        for key in ("kind", "label", "area", "text"):
            self.assertTrue(all(key in x for x in sample["items"]))
        for kind, cls in (("fact", "fact"), ("estimate", "est"), ("unverified", "unv"), ("recommendation", "ai")):
            self.assertIn(f'{kind}:"{cls}"', HTML)

    def test_every_card_has_source_line(self):
        self.assertEqual(len(re.findall(r'<section class="card">', HTML)), 9)
        self.assertEqual(len(re.findall(r'class="src"', HTML)), 9)

    def test_commands_match_console(self):
        # 화면이 안내하는 채팅 문법은 Console 의 정규식과 같아야 한다 (거절·보류·지시: 는 명령이 아님)
        import sys
        sys.path.insert(0, str(HQ))
        from hq_core.console import Console
        for ok in ("승인 #12", "상태", "대기", "목표 예시"):
            self.assertTrue(Console.COMMANDS.match(ok) or Console.GOAL.match(ok), ok)
        for bad in ("거절 D-1", "보류 D-1", "지시: 예시"):
            self.assertFalse(Console.COMMANDS.match(bad) or Console.GOAL.match(bad), bad)
        self.assertNotIn("지시: …", HTML)
        self.assertNotIn("거절 ${d.id}", HTML)

    def test_unknown_never_shown_as_zero(self):
        self.assertIn("비용 모름", HTML)
        self.assertIn("모름은 0 에 더하지 않고", HTML)


if __name__ == "__main__":
    unittest.main()
