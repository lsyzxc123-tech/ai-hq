"""음성 비서 화면 시제품: 네트워크 0·외부 주소 0·거절어 포함 확인."""
import re
import unittest
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "prototype" / "voice_secretary" / "index.html").read_text(encoding="utf-8")


class VoiceSecretaryTest(unittest.TestCase):
    def test_only_one_public_read_url(self):
        urls = set(re.findall(r"https?://[^\s\"'<>)]+", HTML))
        self.assertEqual(urls, {"https://raw.githubusercontent.com/lsyzxc123-tech/ai-hq/main/roadmap.md"})
        self.assertEqual(HTML.count("fetch("), 1)
        for bad in ("method:", "POST", "XMLHttpRequest", "WebSocket", "sendBeacon", "<script src", "<link", "@import", "localStorage", "document.cookie"):
            self.assertNotIn(bad, HTML, bad)

    def test_no_invented_values_on_failure(self):
        self.assertNotIn("SNAP.", HTML)
        self.assertIn("읽지 못함", HTML)
        self.assertIn("비공개 · 못 봄", HTML)

    def test_voice_is_off_by_default_and_disclosed(self):
        self.assertIsNone(re.search(r'id="micSwitch"[^>]*checked', HTML))
        self.assertIn("브라우저 회사 서버", HTML)
        self.assertIn("localService", HTML)

    def test_denies_risky_verbs(self):
        for w in ("승인", "삭제", "결제", "실행", "머지", "배포"):
            self.assertIn(w, re.search(r"const DENY=/\((.*?)\)/", HTML).group(1))

    def test_sample_is_labeled(self):
        self.assertIn("예시 자료", HTML)


if __name__ == "__main__":
    unittest.main()
