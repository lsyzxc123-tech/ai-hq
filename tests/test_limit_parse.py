"""대시보드 월 한도 글자 읽기 (page.html parseLimit): '$50 (Claude Pro $20 포함 ...)' 가 5020 이 되던 버그 재발 방지."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

PAGE = (Path(__file__).resolve().parent.parent / "dashboard" / "page.html").read_text(encoding="utf-8")


@unittest.skipUnless(shutil.which("node"), "node 없음")
class ParseLimit(unittest.TestCase):
    def run_js(self, inputs):
        m = re.search(r"^const parseLimit = .*$", PAGE, re.M)
        self.assertIsNotNone(m)
        code = m.group(0) + "\nconsole.log(JSON.stringify(%s.map(parseLimit)));" % json.dumps(inputs)
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout
        return json.loads(out.replace("null", "null"))

    def test_first_dollar_amount_only(self):
        r = self.run_js(["$50 (Claude Pro $20 포함, 저장소 SYSTEM_SPEC 에서 오너 승인한 상한)", "$10", "$1,250.50 상한", "5", ""])
        self.assertEqual(r[:3], [50, 10, 1250.5])
        self.assertEqual(r[3], 5)
        self.assertIsNone(r[4])  # NaN 은 JSON 에서 null

    def test_old_bug_pattern_gone(self):
        self.assertNotIn("replace(/[^0-9.]/g, '')", PAGE)


if __name__ == "__main__":
    unittest.main()
