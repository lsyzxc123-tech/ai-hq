"""대시보드 폰 넘침·칸 사이 숫자 일치 회귀 시험 (12-18 야간 점검 04, 합성 자료).

- 폰(390px)에서 성적표 '빈 곳' 알약 글이 길어도 화면이 가로로 넓어지지 않는다 (예전: 470px 로 넓어져 아래 탭이 밀림)
- 경보 '승인 N일째 대기 — #번호' 가 승인 목록에서 대표 대기가 아닌 PR 이면 같은 줄에 그 분류를 적는다
- 전체 로드맵 KPI 보조 문구에 항목 전체 비율을 같이 적는다 (큰 숫자 = 프로젝트 평균)
- 10일 넘게 실행이 없는 '초록' 신호등에 '오래됨' 을 적는다
node·playwright 가 없으면 브라우저 시험은 건너뛰고 정적 시험만 돈다. 실데이터·비밀값은 쓰지 않는다."""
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
PAGE = (HQ / "dashboard" / "page.html").read_text(encoding="utf-8")
sys.path.insert(0, str(HQ / "dashboard"))
import publish  # noqa: E402

JS = r"""
const { chromium, devices } = require('playwright');
(async () => {
  const b = await chromium.launch(); const ctx = await b.newContext(devices['iPhone 13']); const p = await ctx.newPage();
  const errs = []; p.on('pageerror', (e) => errs.push(String(e)));
  await p.goto('file://' + process.argv[2]); await p.fill('#pw', 'p'.repeat(16)); await p.click('#gate button');
  await p.waitForSelector('#app:not([hidden])', { timeout: 90000 }); await p.waitForTimeout(500);
  const tab = (v) => p.evaluate((v) => document.querySelector(`.hq-tab[data-v="${v}"]`).click(), v);
  const r = {};
  r.urgent = await p.$$eval('[data-draw="urgent"] ul.ds-list > li', (l) => l.map((x) => x.innerText));
  r.kpi = await p.evaluate(() => document.querySelector('.ds-kpis').innerText);
  r.lamps = await p.$$eval('[data-draw="runLamps"] li', (l) => l.map((x) => x.textContent));
  await tab('score'); await p.waitForTimeout(400);
  r.scoreW = await p.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
  await tab('summary'); await p.waitForTimeout(300);
  r.moreH = await p.$$eval('.ds-more', (l) => l.filter((e) => e.offsetParent).map((e) => Math.round(Math.min(e.getBoundingClientRect().height, e.getBoundingClientRect().width))));
  r.errs = errs; console.log(JSON.stringify(r)); await b.close();
})();
"""

LONG = "합성 부서 아주 긴 이름 claude-sonnet-5-5: 성과가 나온 건 0건 — 표본 적음(30건 미만) 그리고 더 긴 설명"
SCORE = [{"min_n": 30, "cumulative": [], "weeks": [], "models": [], "compare": [], "gaps": [LONG, LONG + " 2", LONG + " 3"], "notes": []}]
UNITS = [
    {"id": "hq", "name": "본사", "type": "hq", "type_ko": "본사", "parent": None, "depth": 0, "status": "active", "status_ko": "운영 중", "health": "좋음", "role": "", "repo_names": "x-hq", "repos": "x-hq", "capabilities": ""},
    {"id": "a", "name": "합성 부서 A", "type": "company", "type_ko": "회사", "parent": "hq", "depth": 1, "status": "active", "status_ko": "운영 중", "health": "좋음", "role": "", "repo_names": "x-a", "repos": "x-a", "capabilities": ""},
]
ALERTS = [{"at": "2026-12-15T00:00:00Z", "kind": "경보", "repo": "x-a", "text": "승인 7일째 대기 — #9"},
          {"at": "2026-12-15T00:00:00Z", "kind": "경보", "repo": "x-a", "text": "승인 5일째 대기 — #8"}]
AQ = {"at": "2026-12-15T00:00:00Z", "complete": True, "failed": [], "open_prs": 2, "requests_ok": True, "ledger": "OK", "scope_repos": 2,
      "summary": {}, "waits": {"unknown": 1, "prior": 1},
      "rows": [{"repo": "x-a", "number": 9, "title": "합성 초안", "url": "", "opened": "2026-12-08", "head": "", "group": "working", "state": "초안", "why": "", "flags": [], "sources": [], "request": None, "wait": "prior", "wait_label": "🔵", "wait_why": ""},
               {"repo": "x-a", "number": 8, "title": "합성 미분류", "url": "", "opened": "2026-12-10", "head": "", "group": "unclassified", "state": "열림", "why": "", "flags": [], "sources": [], "request": None, "wait": "unknown", "wait_label": "❔", "wait_why": ""}]}
ROADMAP = [{"id": "P~1", "project": "합성 P", "done": 9, "total": 10, "pct": 90}, {"id": "Q~1", "project": "합성 Q", "done": 1, "total": 90, "pct": 1}]
RUNS = [{"repo": "x-a", "state": "초록", "note": "최근 실행 정상", "last_kst": "12-01 00:00", "hours_ago": 400.0},
        {"repo": "x-hq", "state": "초록", "note": "최근 실행 정상", "last_kst": "12-15 00:00", "hours_ago": 2.0}]


class Static(unittest.TestCase):
    def test_gap_pills_wrap(self):
        self.assertIn(".hq-olist .hq-pill,.hq-limits .hq-pill{white-space:normal;", PAGE)

    def test_alert_cross_checks_approval_queue(self):
        self.assertIn("alertAqNote(a)", PAGE)
        self.assertIn("대표 결정 대기 아님", PAGE)

    def test_roadmap_kpi_not_called_item_ratio_alone(self):
        self.assertNotIn("'완료 항목 비율 (작업량 아님)', 'road'", PAGE)
        self.assertIn("rmSub()", PAGE)


@unittest.skipUnless(shutil.which("node"), "node 없음")
class MobileUi(unittest.TestCase):
    def test_phone_layout_and_consistency(self):
        with tempfile.TemporaryDirectory() as td:
            here = Path(td) / "dashboard"
            (here / "data").mkdir(parents=True)
            for n in publish.NAMES:
                (here / "data" / f"{n}.json").write_text("[]", encoding="utf-8")
            data = {"units": UNITS, "scorecard": SCORE, "alerts": ALERTS, "roadmap": ROADMAP, "runs": RUNS, "built": [{"built_kst": "2099-01-01 00:00"}]}
            for n, v in data.items():
                (here / "data" / f"{n}.json").write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
            shutil.copy(HQ / "dashboard" / "page.html", here / "page.html")
            shutil.copy(HQ / "dashboard" / "site_template.html", here / "site_template.html")
            with mock.patch.object(publish, "HERE", here), mock.patch.object(publish, "approval_queue_model", lambda: AQ), \
                    mock.patch.dict(os.environ, {"HQ_DASHBOARD_PASSWORD": "p" * 16}):
                publish.main()
            html = Path(td) / "site" / "index.html"
            script = Path(td) / "ui.js"
            script.write_text(JS, encoding="utf-8")
            try:
                root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                root = ""
            env = {**os.environ, **({"NODE_PATH": root} if root else {})}
            pr = subprocess.run(["node", str(script), str(html)], capture_output=True, text=True, env=env)
            if "Cannot find module 'playwright'" in pr.stderr or "Executable doesn't exist" in pr.stderr:
                self.skipTest("playwright 없음")
            self.assertEqual(pr.returncode, 0, pr.stderr[-500:])
            r = json.loads(pr.stdout.strip().splitlines()[-1])
        sw, cw = r["scoreW"]
        self.assertLessEqual(sw, cw, "성적표 탭이 폰에서 가로로 넘침")
        joined = "\n".join(r["urgent"])
        if "#9" in joined:  # 위험 목록은 상위 3건만 → 보이면 분류가 같이 적혀야 함
            line9 = [x for x in r["urgent"] if "#9" in x][0]
            self.assertIn("대표 결정 대기 아님", line9)
        for x in r["urgent"]:
            if "#8" in x:  # 분류 안 됨(대표 확인) 은 그대로
                self.assertNotIn("대표 결정 대기 아님", x)
        self.assertIn("항목 전체 10%", r["kpi"])  # 10/100 = 10%, 큰 숫자는 평균 46%
        stale = [x for x in r["lamps"] if "x-a" in x]
        fresh = [x for x in r["lamps"] if "x-hq" in x]
        if stale:
            self.assertIn("10일 넘게 실행 없음", stale[0])
        if fresh:
            self.assertNotIn("10일 넘게 실행 없음", fresh[0])
        self.assertTrue(all(h >= 44 for h in r["moreH"]), r["moreH"])
        self.assertEqual(r["errs"], [])


if __name__ == "__main__":
    unittest.main()
