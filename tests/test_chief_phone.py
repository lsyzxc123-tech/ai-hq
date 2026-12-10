"""폰용 비서실장 입력 칸 시험 (네트워크 없음): python -m unittest tests.test_chief_phone
입력 칸은 Console.parse 결과 표만 쓴다 — 표가 최신인지, JS 해석이 Console.parse 와 같은지, 폰 손가락 크기 규칙."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
HTML = (HQ / "prototype" / "chief" / "index.html").read_text(encoding="utf-8")
sys.path.insert(0, str(HQ / "prototype" / "chief"))
import intent_table  # noqa: E402

CORPUS = ["상태 #12", "상태 12", "status #7", "승인 #12", "approve 12", "승인 #7", "승인 #999", "승인", "상태", "승인 abc",
          "대기", "pending", "대기 #3", "중단", "stop", "중단 점검 필요", "stop #5", "목표 비용 줄이기", "goal  x ",
          "목표", "목표 " + "가" * 200, "목표 " + "가" * 201, "아무 말", "", "  상태   #12  ", "승인 #007", "STATUS 12",
          "상태 #" + "9" * 12, "승인 12 13", "거절 #12", "reject 12", "보류 #12", "hold #7", "거절 #999", "보류", "거절 abc", "HOLD 12"]  # 15자리 넘는 번호는 JS 숫자 정밀도 밖(표시용이라 허용)


class ChiefPhone(unittest.TestCase):
    def test_table_is_current(self):
        m = intent_table.MARK.search(HTML)
        self.assertEqual(m.group(2).strip(), intent_table.render(intent_table.build()))

    def test_table_has_no_signing_material(self):
        for bad in ("signature", "nonce", "secret", "token", "key"):
            self.assertNotIn(bad, intent_table.render(intent_table.build()).lower().replace("keys", ""))

    def test_commands_come_from_console(self):
        from hq_core.console import Console
        verbs = set(Console.COMMANDS.pattern.split("(")[1].split(")")[0].split("|"))
        from synthetic_cmds import EXTRA
        self.assertEqual(verbs | set(EXTRA), set(intent_table.VERBS))
        self.assertFalse(verbs & set(EXTRA))

    def test_reject_hold_stay_synthetic(self):
        from hq_core.console import Console
        c = Console(tempfile.gettempdir(), keys={"hq-human": b"x" * 16})
        snap = intent_table.SNAP
        for t in ("거절 #12", "보류 #12", "reject 12", "hold 12"):
            self.assertEqual(c.parse(t, snap, snap["as_of"]), {"intent": "unknown"}, t)  # 운영 Console 은 모른다
        got = intent_table._console().parse("거절 #12", snap, snap["as_of"])
        self.assertEqual((got["intent"], got["synthetic"]), ("reject", True))
        self.assertNotIn("sign", got)  # 서명할 내용 없음 = 효력 없음

    @unittest.skipUnless(shutil.which("node"), "node 없음")
    def test_js_matches_console_parse(self):
        js = HTML[HTML.index("const IT="):HTML.index("const CARD=")]
        table = intent_table.MARK.search(HTML).group(2)
        c = intent_table._console()
        want = [c.parse(t, intent_table.SNAP, intent_table.SNAP["as_of"]) for t in CORPUS]
        prog = ("const $=()=>({textContent:%s});\n%s\nconst out=%s.map(parseIntent);console.log(JSON.stringify(out));"
                % (json.dumps(table), js, json.dumps(CORPUS)))
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "p.js"
            f.write_text(prog, encoding="utf-8")
            r = subprocess.run(["node", str(f)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        for text, g, w in zip(CORPUS, got, want):
            self.assertEqual(g, w, repr(text))

    def test_phone_touch_rules_in_css(self):
        self.assertRegex(HTML, r"@media\(max-width:700px\)\{\s*button,input\{min-height:44px\}")
        self.assertIn("input{font-size:16px}", HTML)
        self.assertIn("summary{min-height:44px", HTML)

    def test_input_has_no_send_path(self):
        self.assertNotIn("fetch(", HTML)
        self.assertEqual(len(re.findall(r'id="intent-table"', HTML)), 1)


if __name__ == "__main__":
    unittest.main()
