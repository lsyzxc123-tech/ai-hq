"""비서실장 채팅 조각(격리) 시험 (네트워크 없음): python -m unittest tests.test_hq_chat
page.html 은 읽기만 한다 · 하단 메뉴 7개와 작업 기록판 유지 · 공개 모드 읽기 전용 · 명령 해석 = Console 결과."""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "hq_chat"))
sys.path.insert(0, str(HQ / "prototype" / "chief"))
import build_preview as bp  # noqa: E402
import intent_table  # noqa: E402
from tests.test_chief_phone import CORPUS  # noqa: E402


class HqChat(unittest.TestCase):
    def test_page_html_is_only_read(self):
        before = hashlib.sha256(bp.PAGE.read_bytes()).hexdigest()
        bp.preview("private")
        bp.preview("public")
        self.assertEqual(hashlib.sha256(bp.PAGE.read_bytes()).hexdigest(), before)

    def test_replaces_one_card_keeps_nav_and_ledger(self):
        out = bp.preview("private")
        self.assertEqual(out.count("class='hq-tab'"), 7)
        self.assertEqual(out.count("id='orders'"), 1)
        self.assertIn("id='ledger'", out)
        self.assertIn("data-draw='orderList'", out)  # 기존 지시 기록 목록 유지
        self.assertIn("<h2>비서실장과 대화</h2>", out)
        self.assertNotIn("id='askText'", out)  # 옛 지시 입력칸은 대체됨

    def test_modes(self):
        self.assertIn('mode:"public"', bp.preview("public"))
        self.assertIn('mode:"private"', bp.preview("private"))
        self.assertIn("#orders[data-mode=public] #chatForm", bp.fragment())

    def test_fragment_has_no_network_or_storage(self):
        frag = bp.fragment()
        for bad in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", "localStorage", "sessionStorage", "document.cookie",
                    "http://", "https://", "Authorization", "Bearer", "eval(", "new Function", "<script src", "<img", "<iframe"):
            self.assertNotIn(bad, frag, bad)

    @unittest.skipUnless(shutil.which("node"), "node 없음")
    def test_parse_matches_console(self):
        js = bp.parse_js()
        c = intent_table._console()
        want = [c.parse(t, intent_table.SNAP, intent_table.SNAP["as_of"]) for t in CORPUS]
        prog = js + "\nconst out=%s.map(parseIntent);console.log(JSON.stringify(out));" % json.dumps(CORPUS)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "p.js"
            f.write_text(prog, encoding="utf-8")
            r = subprocess.run(["node", str(f)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        for text, g, w in zip(CORPUS, json.loads(r.stdout), want):
            self.assertEqual(g, w, repr(text))


if __name__ == "__main__":
    unittest.main()
