"""사업 점수표 자료(dashboard/bizscore.py): 공개 칸만 내보내고, 틀린 파일에도 안 죽는지."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import bizscore  # noqa: E402
import publish  # noqa: E402

HQ = Path(__file__).resolve().parent.parent

UNITS = [{"id": "pta", "name": "PTA"}, {"id": "blog", "name": "블로그"}]


def make(tmp, latest=None, decisions=None):
    inbox = Path(tmp) / "ai-hq-inbox"
    (inbox / "scorecard").mkdir(parents=True)
    if latest is not None:
        (inbox / "scorecard" / "latest.json").write_text(latest if isinstance(latest, str) else json.dumps(latest), encoding="utf-8")
    if decisions:
        (inbox / "decisions").mkdir()
        (inbox / "decisions" / "2026-12.jsonl").write_text("\n".join(json.dumps(r) for r in decisions) + "\n", encoding="utf-8")


class BizScore(unittest.TestCase):
    def test_only_whitelisted_fields_leave(self):
        with tempfile.TemporaryDirectory() as t:
            make(t, {"scored_kst": "2026-12-24 17:00", "units": [
                {"unit": "pta", "score_adj": 8.2, "grade": "보류", "tags": ["근거 확보 우선", "아무 글"], "coverage_pct": 65,
                 "gates": {"G1": "UNKNOWN", "G2": "PASS", "G3": "해킹"}, "revenue_usd": 123, "evidence": "비공개 숫자"},
                {"unit": "없는사업", "score_adj": 99}]})
            r = bizscore.build(UNITS, t)
        self.assertTrue(r["exists"])
        self.assertEqual(len(r["units"]), 1)
        u = r["units"][0]
        self.assertEqual(u["name"], "PTA")
        self.assertEqual(u["tags"], ["근거 확보 우선"])
        self.assertEqual(u["gates"], {"G1": "UNKNOWN", "G2": "PASS", "G3": "UNKNOWN"})
        self.assertNotIn("revenue_usd", json.dumps(r))
        self.assertNotIn("비공개", json.dumps(r, ensure_ascii=False))

    def test_bad_values_become_unknown_not_numbers(self):
        with tempfile.TemporaryDirectory() as t:
            make(t, {"units": [{"unit": "blog", "score_adj": "높음", "grade": "최고", "coverage_pct": 500}]})
            u = bizscore.build(UNITS, t)["units"][0]
        self.assertIsNone(u["score"])
        self.assertEqual(u["grade"], "UNKNOWN")
        self.assertIsNone(u["coverage_pct"])

    def test_missing_or_broken_file_does_not_raise(self):
        with tempfile.TemporaryDirectory() as t:
            make(t)
            self.assertFalse(bizscore.build(UNITS, t)["exists"])
        with tempfile.TemporaryDirectory() as t:
            make(t, "{깨진 json")
            self.assertFalse(bizscore.build(UNITS, t)["exists"])
        with tempfile.TemporaryDirectory() as t:
            self.assertFalse(bizscore.build(UNITS, t)["exists"])

    def test_weeks_from_decisions(self):
        with tempfile.TemporaryDirectory() as t:
            make(t, {"units": []}, [{"id": "D-1", "at": "2026-12-22T01:00:00Z", "recorded_at": "2026-12-22T01:05:00Z"}])
            w = bizscore.build(UNITS, t)["weeks"]
        self.assertEqual(w[0]["decisions"], 1)
        self.assertEqual(set(w[0]), {"week", "decisions", "cards", "corrections"})

JS = r"""
const { chromium, devices } = require('playwright');
(async () => {
  const b = await chromium.launch(); const ctx = await b.newContext({ ...devices['iPhone 13'], deviceScaleFactor: 2 }); const p = await ctx.newPage();
  const errs = []; p.on('pageerror', (e) => errs.push(String(e)));
  await p.goto('file://' + process.argv[2]); await p.fill('#pw', 'p'.repeat(16)); await p.click('#gate button');
  await p.waitForSelector('#app:not([hidden])', { timeout: 90000 }); await p.waitForTimeout(500);
  await p.evaluate(() => document.querySelector('.hq-tab[data-v="score"]').click()); await p.waitForTimeout(500);
  const r = {};
  r.rows = await p.$$eval('[data-draw="bizScore"] > li', (l) => l.map((x) => x.innerText));
  r.weeks = await p.$$eval('[data-draw="bizWeeks"] > li', (l) => l.map((x) => x.innerText));
  r.w = await p.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
  if (process.argv[3]) await (await p.$('#bizscore')).screenshot({ path: process.argv[3] });
  r.errs = errs; console.log(JSON.stringify(r)); await b.close();
})();
"""

UNITS_UI = [
    {"id": "hq", "name": "본사", "type": "hq", "type_ko": "본사", "parent": None, "depth": 0, "status": "active", "status_ko": "운영 중", "health": "좋음", "role": "", "repo_names": "", "repos": ""},
    {"id": "pta", "name": "Price Tag Atlas (유튜브)", "type": "company", "type_ko": "회사", "parent": "hq", "depth": 1, "status": "active", "status_ko": "운영 중", "health": "좋음", "role": "", "repo_names": "", "repos": ""},
]
BIZ = [{"exists": True, "scored_kst": "2026-12-24 17:00", "rubric": "rules/evaluation.md", "units": [
    {"unit": "pta", "name": "Price Tag Atlas (유튜브)", "score": 8.2, "grade": "보류", "tags": ["근거 확보 우선"], "coverage_pct": 65, "gates": {"G1": "UNKNOWN", "G2": "UNKNOWN", "G3": "PASS"}}],
    "weeks": [{"week": "2026-12-14", "decisions": 15, "cards": 10, "corrections": 2}, {"week": "2026-12-21", "decisions": 5, "cards": 0, "corrections": 1}]}]


@unittest.skipUnless(shutil.which("node"), "node 없음")
class PhoneUi(unittest.TestCase):
    def test_card_fits_phone_and_shows_public_fields(self):
        with tempfile.TemporaryDirectory() as td:
            here = Path(td) / "dashboard"
            (here / "data").mkdir(parents=True)
            for n in publish.NAMES:
                (here / "data" / f"{n}.json").write_text("[]", encoding="utf-8")
            for n, v in {"units": UNITS_UI, "built": [{"built_kst": "2099-01-01 00:00"}]}.items():
                (here / "data" / f"{n}.json").write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
            shutil.copy(HQ / "dashboard" / "page.html", here / "page.html")
            shutil.copy(HQ / "dashboard" / "site_template.html", here / "site_template.html")
            with mock.patch.object(publish, "HERE", here), mock.patch.object(publish, "bizscore_rows", lambda u: BIZ[0]), mock.patch.dict(os.environ, {"HQ_DASHBOARD_PASSWORD": "p" * 16}):
                publish.main()
            script = Path(td) / "ui.js"
            script.write_text(JS, encoding="utf-8")
            try:
                root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                root = ""
            env = {**os.environ, **({"NODE_PATH": root} if root else {})}
            shot = os.environ.get("BIZSCORE_SHOT", "")
            pr = subprocess.run(["node", str(script), str(Path(td) / "site" / "index.html")] + ([shot] if shot else []), capture_output=True, text=True, env=env)
            if "Cannot find module 'playwright'" in pr.stderr or "Executable doesn't exist" in pr.stderr:
                self.skipTest("playwright 없음")
            self.assertEqual(pr.returncode, 0, pr.stderr[-500:])
            r = json.loads(pr.stdout.strip().splitlines()[-1])
        self.assertEqual(len(r["rows"]), 2)  # 사업 1 + 채점 시각 줄
        self.assertIn("8.2점", r["rows"][0])
        self.assertIn("G3 통과", r["rows"][0])
        self.assertIn("G1 미확인", r["rows"][0])
        self.assertEqual(len(r["weeks"]), 2)
        self.assertLessEqual(r["w"][0], r["w"][1], "사업 점수표가 폰에서 가로로 넘침")
        self.assertEqual(r["errs"], [])


if __name__ == "__main__":
    unittest.main()
