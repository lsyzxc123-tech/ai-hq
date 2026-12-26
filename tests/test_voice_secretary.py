"""음성 비서 화면 시제품: 네트워크 0·외부 주소 0·거절어 포함 확인."""
import re
import unittest
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "prototype" / "voice_secretary" / "index.html").read_text(encoding="utf-8")


class VoiceSecretaryTest(unittest.TestCase):
    def test_no_network_or_external_url(self):
        self.assertIsNone(re.search(r"https?://", HTML))
        for bad in ("fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "<script src", "<link", "@import", "localStorage"):
            self.assertNotIn(bad, HTML, bad)

    def test_voice_is_off_by_default_and_disclosed(self):
        self.assertIsNone(re.search(r'id="micSwitch"[^>]*checked', HTML))
        self.assertIn("브라우저 회사 서버", HTML)
        self.assertIn("localService", HTML)

    def test_denies_risky_verbs(self):
        for w in ("승인", "삭제", "결제", "실행", "머지", "배포"):
            self.assertIn(w, re.search(r"const DENY=/\((.*?)\)/", HTML).group(1))

    def test_marked_as_example(self):
        self.assertIn("예시 자료", HTML)


if __name__ == "__main__":
    unittest.main()
