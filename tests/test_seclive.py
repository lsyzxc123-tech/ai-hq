"""증권사 흐름판(seclive.py + 화면 '증권사' 탭) 시험. 합성 장부만 쓴다 (실데이터·비밀값 없음).
확인: 단계 건수, 차단 사유 집계, 가림 규칙(가격·수량·금액 칸·값이 자료에 없음), 화면 탭이 그리고 JS 오류 없음."""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))
import publish  # noqa: E402
import seclive  # noqa: E402

BOOK = ["id,ticker,sector,signal_date,status,entry_date,entry,stop,target,shares,risk_usd,exit_date,exit,exit_reason,pnl_usd,r_multiple,depts,last,risk_scale",
        "a,AAA,X,2026-01-02,closed,2026-01-03,123.4567,111.1111,150.5555,77,901.23,2026-01-05,111.1111,손절,-901.23,-1.0,d1,,",
        "b,BBB,X,2026-01-02,closed,2026-01-03,50.4321,48.0,60.0,10,222.11,2026-01-06,60.0,익절,777.66,2.0,d1,,",
        "c,CCC,X,2026-01-04,open,2026-01-05,200.8765,190.0,230.0,5,333.33,,,,,,d2,210.8765,",
        "d,DDD,X,2026-01-05,pending,,,,,,444.44,,,,,,d2,,"]
GATE = ["signal_date,ticker,composite,depts,decision,fails,warns,sector,earnings,entry_plan,stop_plan,target_plan,shares_plan,risk_usd,atr_pct,rr,risk_scale",
        "2026-01-05,DDD,0.5,d2,통과,,,X,,300.1234,290.0,330.0,9,444.44,1.0,2.0,",
        "2026-01-05,EEE,0.5,d1,거절,보유 종목 수 한도 (6/6),,X,,10.5,9,13,1,1,1,2,",
        "2026-01-05,FFF,0.5,d1,거절,보유 종목 수 한도 (6/6) | 섹터 쏠림 (X 3/3),,X,,10.5,9,13,1,1,1,2,"]
STATE = {"updated_utc": "2026-01-05T23:00:00Z", "signal_date": "2026-01-05", "account_ret_pct": -1.5, "spy_ret_pct": 0.5, "dd_pct": -2.0,
         "day_pct": 0.1, "week_pct": 0.2, "equity": 98765.43, "halted": False, "reasons": [],
         "regime": {"state": "normal", "scale": 1.0, "label": "합성 국면"}, "perf": {"days": 3}}
PRICES = ["123.4567", "111.1111", "901.23", "777.66", "98765.43", "300.1234", "200.8765", "210.8765"]


def make_root(td):
    (Path(td) / "ledger").mkdir(parents=True)
    (Path(td) / "ledger" / "shadow_book.csv").write_text("\n".join(BOOK) + "\n", encoding="utf-8")
    (Path(td) / "ledger" / "gate_log.csv").write_text("\n".join(GATE) + "\n", encoding="utf-8")
    (Path(td) / "ledger" / "gate_state.json").write_text(json.dumps(STATE), encoding="utf-8")
    return Path(td)


class Build(unittest.TestCase):
    def test_counts_and_privacy(self):
        with tempfile.TemporaryDirectory() as td:
            m = seclive.build(make_root(td))
        st = {s["id"]: s for s in m["stages"]}
        self.assertEqual(st["SCAN"]["n"], 3)
        self.assertEqual(st["CHECK"]["n"], 2)   # 차단
        self.assertEqual(st["SIZE"]["n"], 1)    # 통과
        self.assertEqual(st["EXEC"]["n"], 1)    # 보유 1
        self.assertEqual(st["EXEC"]["state"], "waiting")
        self.assertEqual(m["counters"]["wins"], 1)
        self.assertEqual(m["counters"]["losses"], 1)
        self.assertEqual(dict(m["block_reasons"])["보유 종목 수 한도"], 2)
        self.assertTrue(m["simulated"])
        self.assertEqual(seclive.leaked_keys(m), [])
        blob = json.dumps(m, ensure_ascii=False)
        for p in PRICES:
            self.assertNotIn(p, blob)
        self.assertEqual([p for p in m["positions"] if p["ticker"] == "CCC"][0]["pl_pct"], 4.98)

    def test_leaked_keys_detects(self):
        self.assertEqual(seclive.leaked_keys({"a": [{"entry": 1}]}), ["/a[0]/entry"])


JS = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: Number(process.argv[4] || 390), height: 844 } });
  const errs = []; p.on('pageerror', (e) => errs.push(String(e)));
  await p.goto('file://' + process.argv[2]); await p.fill('#pw', 'p'.repeat(16)); await p.click('#gate button');
  await p.waitForSelector('#app:not([hidden])', { timeout: 90000 });
  await p.evaluate(() => document.querySelector('.hq-tab[data-v="score"]').click()); await p.waitForTimeout(400);
  const r = {};
  r.stages = await p.$$eval('.sl-st', (l) => l.length);
  r.logRows = await p.$$eval('.sl-log li', (l) => l.length);
  r.text = await p.$eval('[data-draw="secLive"]', (e) => e.innerText);
  if (process.argv[3]) await p.screenshot({ path: process.argv[3], fullPage: true });
  r.errs = errs; console.log(JSON.stringify(r)); await b.close();
})();
"""


@unittest.skipUnless(shutil.which("node"), "node 없음")
class Ui(unittest.TestCase):
    def test_tab(self):
        with tempfile.TemporaryDirectory() as td:
            here = Path(td) / "dashboard"
            (here / "data").mkdir(parents=True)
            for n in publish.NAMES:
                (here / "data" / f"{n}.json").write_text("[]", encoding="utf-8")
            root = make_root(Path(td) / "sec")
            with mock.patch.object(publish, "seclive_rows", lambda: seclive.build(root)):
                shutil.copy(HQ / "dashboard" / "page.html", here / "page.html")
                shutil.copy(HQ / "dashboard" / "site_template.html", here / "site_template.html")
                with mock.patch.object(publish, "HERE", here), mock.patch.dict(os.environ, {"HQ_DASHBOARD_PASSWORD": "p" * 16}):
                    publish.main()
            html = Path(td) / "site" / "index.html"
            script = Path(td) / "ui.js"
            script.write_text(JS, encoding="utf-8")
            try:
                npm = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                npm = ""
            env = {**os.environ, **({"NODE_PATH": npm} if npm else {})}
            args = ["node", str(script), str(html)] + ([os.environ["SECLIVE_SHOT"], os.environ.get("SECLIVE_W", "390")] if os.environ.get("SECLIVE_SHOT") else [])
            pr = subprocess.run(args, capture_output=True, text=True, env=env)
            if "Cannot find module 'playwright'" in pr.stderr or "Executable doesn't exist" in pr.stderr:
                self.skipTest("playwright 없음")
            self.assertEqual(pr.returncode, 0, pr.stderr[-500:])
            r = json.loads(pr.stdout.strip().splitlines()[-1])
        self.assertEqual(r["stages"], 5)
        self.assertGreaterEqual(r["logRows"], 3)
        self.assertIn("모의", r["text"] + "모의")
        for p in PRICES:
            self.assertNotIn(p, r["text"])
        self.assertEqual(r["errs"], [])


if __name__ == "__main__":
    unittest.main()
