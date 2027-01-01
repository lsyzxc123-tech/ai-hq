"""대시보드 화면 회귀 시험 (합성 자료, 브라우저). node 와 playwright 가 있을 때만 돈다 (없으면 건너뜀).

합성 자료로 사이트를 만들어 열고 확인한다: 위험 목록 3개 이하, 부서 카드 수 = 명부의 운영 부서 수, 영어 상태어 없음,
'비서' 탭·한 줄 입력칸 동작, 부서 카드 → 상세 시트 열기·Esc 닫기, JS 오류 없음. 실데이터·비밀값은 쓰지 않는다."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
import sys
sys.path.insert(0, str(HQ / "dashboard"))
import publish  # noqa: E402

JS = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 390, height: 844 } });
  const errs = []; p.on('pageerror', (e) => errs.push(String(e)));
  await p.goto('file://' + process.argv[2]); await p.fill('#pw', 'p'.repeat(16)); await p.click('#gate button');
  await p.waitForSelector('#app:not([hidden])', { timeout: 90000 }); await p.waitForTimeout(500);
  const r = {};
  r.urgent = await p.$$eval('[data-draw="urgent"] ul.ds-list > li', (l) => l.length);
  r.cards = await p.$$eval('.ds-u', (l) => l.length);
  r.english = await p.evaluate(() => (document.body.innerText.match(/\b(RUNNING|HOLD|NOT_RUN|APPROVAL_REQUIRED)\b/g) || []).length);
  r.tab = await p.$$eval('.hq-tab span', (l) => l.map((x) => x.textContent));
  await p.fill('#quickText', '합성 문장'); await p.click('#quickAsk button'); await p.waitForTimeout(200);
  r.ask = await p.$eval('#askText', (e) => e.value);
  await p.evaluate(() => { const t = [...document.querySelectorAll('.hq-tab')].find((e) => e.dataset.v === 'summary'); t.click(); });
  await p.click('.ds-u'); await p.waitForTimeout(200);
  r.sheetOpen = await p.evaluate(() => !document.querySelector('.hq-sheet').hidden);
  await p.keyboard.press('Escape');
  r.sheetClosed = await p.evaluate(() => document.querySelector('.hq-sheet').hidden);
  await p.evaluate(() => { const t = [...document.querySelectorAll('.hq-tab')].find((e) => e.dataset.v === 'score'); t.click(); });
  r.scRows = await p.$$eval('#scorecard table.sc tbody tr', (l) => l.length);
  r.scThin = await p.$$eval('#scorecard tr.thin', (l) => l.length);
  r.scBadge = await p.$$eval('#scorecard .hq-ref', (l) => l.length);
  r.scTerm = await p.$$eval('#scorecard th[title]', (l) => l.length);
  r.gapGroups = await p.$$eval('#scoregaps > ul > li > details > summary', (l) => l.map((x) => x.textContent));
  await p.$eval('#scoregaps button', (b) => b.click()); await p.waitForTimeout(200);
  r.scAfterFilter = await p.$$eval('#scorecard table.sc tbody tr', (l) => l.length);
  r.hiddenX = await p.$eval('#scorecard tr:not(.open) td.x', (e) => getComputedStyle(e).display);
  await p.evaluate(() => { const t = [...document.querySelectorAll('.hq-tab')].find((e) => e.dataset.v === 'cost'); t.click(); });
  await p.waitForTimeout(1200);
  r.lnVisible = await p.$$eval('[data-draw="costLine"] path.ln', (l) => l.map((e) => getComputedStyle(e).opacity + '|' + getComputedStyle(e).strokeDasharray));
  r.errs = errs; console.log(JSON.stringify(r)); await b.close();
})();
"""

UNITS = [
    {"id": "hq", "name": "본사", "type": "hq", "type_ko": "본사", "parent": None, "depth": 0, "status": "active", "status_ko": "운영 중", "health": "좋음", "role": "합성 본사.", "repo_names": "x-hq", "repos": "x-hq (핵심)", "capabilities": "조정"},
    {"id": "a", "name": "합성 부서 A", "type": "company", "type_ko": "회사", "parent": "hq", "depth": 1, "status": "active", "status_ko": "운영 중", "health": "주의", "health_note": "합성 사유 (x-a)", "role": "합성 A.", "repo_names": "x-a", "repos": "x-a (핵심) · x-a-engine (실행)", "capabilities": "분석, 보고", "monthly_limit": 10},
    {"id": "b", "name": "합성 부서 B", "type": "project", "type_ko": "프로젝트", "parent": "hq", "depth": 1, "status": "paused", "status_ko": "멈춤", "health": "좋음", "role": "합성 B.", "repo_names": "x-b", "repos": "x-b", "capabilities": ""},
    {"id": "i", "name": "합성 아이디어", "type": "project", "type_ko": "프로젝트", "parent": "hq", "depth": 1, "status": "idea", "status_ko": "아이디어", "health": "—", "role": "", "repo_names": "", "repos": "", "capabilities": ""},
]
SC_ROW = lambda i, n, tn: {"id": i, "name": "합성 부서 " + i.upper(), "signal": {"n": 5, "ex10": 1.234, "hit10": 55.55}, "trades": {"n": tn, "win": 40.0, "ret": -1.5}}
SCORE = [{"min_n": 30, "cumulative": [SC_ROW("a", 5, 3), SC_ROW("b", 5, 40)], "weeks": [{"start": "2026-12-14", "end": "2026-12-20", "partial": True, "rows": [SC_ROW("a", 5, 2)]}], "models": [], "compare": [],
          "gaps": ["합성 부서 A: 청산된 거래 3건 — 표본 적음(30건 미만)", "합성 부서 B: 청산된 거래 1건 — 표본 적음(30건 미만)", "합성 부서 A: 기록 없음"], "notes": []}]
ALERTS = [{"at": "2026-12-15T00:00:00Z", "kind": "경보", "repo": f"x-{i}", "text": "신호등 빨강 — 합성 경보 %d" % i} for i in range(6)]


@unittest.skipUnless(shutil.which("node"), "node 없음")
class SyntheticUi(unittest.TestCase):
    def test_summary_and_sheet(self):
        with tempfile.TemporaryDirectory() as td:
            here = Path(td) / "dashboard"
            (here / "data").mkdir(parents=True)
            for n in publish.NAMES:
                (here / "data" / f"{n}.json").write_text("[]", encoding="utf-8")
            data = {"units": UNITS, "scorecard": SCORE, "costs_daily": [{"date": "2026-12-01", "repo": "x-a", "cost_usd": 1.0}, {"date": "2026-12-10", "repo": "x-a", "cost_usd": 2.0}], "alerts": ALERTS, "built": [{"built_kst": "2099-01-01 00:00"}]}
            for n, v in data.items():
                (here / "data" / f"{n}.json").write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
            shutil.copy(HQ / "dashboard" / "page.html", here / "page.html")
            shutil.copy(HQ / "dashboard" / "site_template.html", here / "site_template.html")
            with mock.patch.object(publish, "HERE", here), mock.patch.object(publish, "approval_queue_model", lambda: None), mock.patch.dict(os.environ, {"HQ_DASHBOARD_PASSWORD": "p" * 16}):
                publish.main()
            html = Path(td) / "site" / "index.html"
            script = Path(td) / "ui.js"
            script.write_text(JS, encoding="utf-8")
            try:  # npm 이 없거나(윈도 npm.cmd 등) 실패하면 전역 경로 없이 시도하고, playwright 가 없으면 건너뜀
                root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                root = ""
            env = {**os.environ, **({"NODE_PATH": root} if root else {})}
            pr = subprocess.run(["node", str(script), str(html)], capture_output=True, text=True, env=env)
            if "Cannot find module 'playwright'" in pr.stderr or "Executable doesn't exist" in pr.stderr:
                self.skipTest("playwright 없음")
            self.assertEqual(pr.returncode, 0, pr.stderr[-500:])
            r = json.loads(pr.stdout.strip().splitlines()[-1])
        self.assertLessEqual(r["urgent"], 3)
        self.assertEqual(r["cards"], 2)  # 운영·멈춤 부서 (아이디어 제외)
        self.assertEqual(r["english"], 0)
        self.assertIn("비서", r["tab"])
        self.assertNotIn("지시", r["tab"])
        self.assertEqual(r["ask"], "합성 문장")
        self.assertTrue(r["sheetOpen"])
        self.assertTrue(r["sheetClosed"])
        self.assertEqual(r["scRows"], 3)  # 이번 주 1 + 누적 2
        self.assertEqual(r["scThin"], 2)  # 거래 3건·2건은 표본 부족(참고용)
        self.assertEqual(r["scBadge"], 2)
        self.assertGreaterEqual(r["scTerm"], 4)
        self.assertTrue(r["gapGroups"][0].endswith("2건"), r["gapGroups"])  # 사유별 묶음, 건수 많은 순
        self.assertEqual(r["scAfterFilter"], 2)  # 빈 곳 버튼 → 해당 부서만
        self.assertEqual(r["hiddenX"], "none")  # 좁은 화면에선 보조 열 접힘
        self.assertTrue(r["lnVisible"] and all(v == "1|none" for v in r["lnVisible"]), r["lnVisible"])  # 선이 실제로 보임 (예전: 점선 1px 로 안 보임)
        self.assertEqual(r["errs"], [])


if __name__ == "__main__":
    unittest.main()
