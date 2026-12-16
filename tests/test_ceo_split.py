"""대표 첫 화면 3칸(내 결정 · AI 처리 중 · 막힘) 시험. 합성 자료만, 네트워크 없음.
정적 검사(읽기 전용·자료 목록 그대로)는 항상, 브라우저 검사는 node·playwright 가 있을 때만 돈다.
python -m unittest tests.test_ceo_split"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))
import publish  # noqa: E402

PAGE = (HQ / "dashboard" / "page.html").read_text(encoding="utf-8")


def split_js():
    a = PAGE.index("// ---- 대표 첫 화면 3칸")
    b = PAGE.index("// ---- 개발 단계·운영 관문")
    return PAGE[a:b]


class Static(unittest.TestCase):
    def test_section_on_summary_top(self):
        self.assertIn("data-draw='ceoSplit'", PAGE)
        self.assertLess(PAGE.index("data-draw='ceoSplit'"), PAGE.index("data-draw='dsKpis'"))

    def test_read_only_no_effect(self):
        js = split_js()
        for bad in ("fetch(", "localStorage", "sendDecision", "XMLHttpRequest", ".submit(", "approve("):
            self.assertNotIn(bad, js)
        self.assertNotRegex(js, re.compile(r"mk\('button'"))  # 승인 버튼 없음 (이동 버튼은 goBtn 만)

    def test_publish_names_unchanged(self):
        self.assertNotIn("ceo", " ".join(publish.NAMES))


JS = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 390, height: 844 } });
  const errs = []; p.on('pageerror', (e) => errs.push(String(e)));
  await p.goto('file://' + process.argv[2]); await p.fill('#pw', 'p'.repeat(16)); await p.click('#gate button');
  await p.waitForSelector('#app:not([hidden])', { timeout: 90000 }); await p.waitForTimeout(500);
  const loading = JSON.parse(process.argv[3] || '[]');  // 이 자료들은 '불러오는 중'으로 흉내 내고 다시 그림
  if (loading.length) { await p.evaluate((ids) => { const real = window.dash.data; window.dash.data = (id) => ids.includes(id) ? { status: 'loading', data: [] } : real(id); window.HQ_RUN(); }, loading); await p.waitForTimeout(300); }
  const r = await p.$$eval('#ceoSplit .ds-col', (cols) => cols.map((c) => ({ key: c.className, n: c.querySelector('.ch .n').textContent, items: [...c.querySelectorAll('li .t')].map((x) => x.textContent), text: c.innerText })));
  const english = await p.evaluate(() => (document.querySelector('#ceoSplit').innerText.match(/\b(RUNNING|HOLD|NOT_RUN|APPROVAL_REQUIRED|UNKNOWN)\b/g) || []).length);
  r.push({ errs, english }); console.log(JSON.stringify(r)); await b.close();
})();
"""

ROW = lambda n, wait, group, why="합성": {"repo": "x-a", "number": n, "title": "합성 PR %d" % n, "url": "https://github.com/x/x-a/pull/%d" % n, "opened": "2026-12-10", "head": "a" * 40,
                                          "group": group, "state": group, "why": why, "flags": [], "sources": [], "request": "", "wait": wait, "wait_label": wait, "wait_why": why}
AQ = {"at": "2026-12-16T00:00:00Z", "complete": True, "failed": [], "open_prs": 6, "effect": "none", "waits": {}, "summary": {},
      "rows": [ROW(1, "ceo", "decide"), ROW(2, "unknown", "unclassified"), ROW(3, "gpt", "working"), ROW(4, "prior", "working"), ROW(5, "prior", "hold"), ROW(6, "external", "hold")]}
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
OLD = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
OU = {"at": NOW, "ledger": {"status": "OK"}, "items": [
    {"id": "o1", "title": "합성 지시 처리 중", "state": "RUNNING", "status": "처리 중", "at": NOW, "updated": NOW},
    {"id": "o2", "title": "합성 지시 승인", "state": "AWAITING_APPROVAL", "status": "승인 필요", "at": NOW, "updated": NOW},
    {"id": "o3", "title": "", "state": "RECEIVED", "status": "채팅 지시", "at": OLD, "updated": OLD, "source": "채팅(원장)"},
    {"id": "o4", "title": "합성 지시 끝", "state": "COMPLETED", "status": "완료", "at": NOW, "updated": NOW}]}
PS = [{"unit": "a", "name": "합성 부서 A", "state": "정상", "blocked": "합성 외부 키 대기", "at_kst": "2026-12-16 09:00"},
      {"unit": "a", "name": "합성 부서 A2", "state": "보고 없음", "blocked": ""}]
UNITS = [{"id": "hq", "name": "본사", "type": "hq", "type_ko": "본사", "parent": None, "depth": 0, "status": "active", "status_ko": "운영 중", "health": "좋음", "role": "", "repo_names": "x-hq", "repos": "x-hq", "capabilities": ""},
         {"id": "a", "name": "합성 부서 A", "type": "company", "type_ko": "회사", "parent": "hq", "depth": 1, "status": "active", "status_ko": "운영 중", "health": "좋음", "role": "", "repo_names": "x-a", "repos": "x-a", "capabilities": ""}]


@unittest.skipUnless(shutil.which("node"), "node 없음")
class Browser(unittest.TestCase):
    def run_site(self, aq, ou, extra=None, loading=()):
        with tempfile.TemporaryDirectory() as td:
            here = Path(td) / "dashboard"
            (here / "data").mkdir(parents=True)
            for n in publish.NAMES:
                (here / "data" / f"{n}.json").write_text("[]", encoding="utf-8")
            data = {"units": UNITS, "project_status": PS, "runs": [{"repo": "x-a", "state": "막힘", "note": "합성 한도", "last_kst": "12-16 09:00"}],
                    "built": [{"built_kst": "2099-01-01 00:00"}]}
            data.update(extra or {})  # 값 None = 자료 없음
            for n, v in data.items():
                (here / "data" / f"{n}.json").write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
            shutil.copy(HQ / "dashboard" / "page.html", here / "page.html")
            shutil.copy(HQ / "dashboard" / "site_template.html", here / "site_template.html")
            with mock.patch.object(publish, "HERE", here), mock.patch.dict(os.environ, {"HQ_DASHBOARD_PASSWORD": "p" * 16}), \
                    mock.patch.object(publish, "approval_queue_model", return_value=aq), mock.patch.object(publish, "orders_unified_rows", return_value=ou), \
                    mock.patch.object(publish, "decision_log_rows", return_value=None), mock.patch.object(publish, "gpt_reviews_rows", return_value=None):
                publish.main()
            script = Path(td) / "ui.js"
            script.write_text(JS, encoding="utf-8")
            try:
                root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                root = ""
            env = {**os.environ, **({"NODE_PATH": root} if root else {})}
            pr = subprocess.run(["node", str(script), str(Path(td) / "site" / "index.html"), json.dumps(list(loading))], capture_output=True, text=True, env=env)
            if "Cannot find module 'playwright'" in pr.stderr or "Executable doesn't exist" in pr.stderr:
                self.skipTest("playwright 없음")
            self.assertEqual(pr.returncode, 0, pr.stderr[-500:])
            return json.loads(pr.stdout.strip().splitlines()[-1])

    def test_mapping(self):
        me, ai, stuck, meta = self.run_site(AQ, OU)
        self.assertEqual(meta["errs"], [])
        self.assertEqual(meta["english"], 0)
        # 내 결정 = 🔴 + 분류 안 됨 + 지시 승인 필요. 🔴 가 맨 위
        self.assertEqual(me["n"], "3")
        self.assertIn("합성 PR 1", me["items"][0])
        self.assertTrue(any("합성 PR 2" in t for t in me["items"]))
        # AI 처리 중 = 🟠 + 🔵 초안 + 지시 처리 중 + 오래된 접수(진행 기록 없음)
        self.assertEqual(ai["n"], "4")
        self.assertIn("진행 기록 없음", ai["text"])
        self.assertIn("모름", ai["text"])  # 도는 작업 목록은 자료에 없음
        # 막힘 = 🔵 동결·선행 + ⚪ + 보고 막힘 + Actions 막힘
        self.assertEqual(stuck["n"], "4")
        self.assertIn("보고 막힘 1", stuck["text"])  # 보고의 막힌 점 (목록은 3건까지만, 나머지는 칩 수)
        self.assertIn("막힘 여부 모름", stuck["text"])  # 보고 없는 곳은 0이 아니라 모름

    def test_missing_queue_is_unknown_not_zero(self):
        me, ai, stuck, meta = self.run_site(None, None)
        self.assertEqual(meta["errs"], [])
        self.assertEqual(me["n"], "모름")
        self.assertEqual(ai["n"], "모름")
        self.assertIn("지시는 0건이 아니라 모름", me["text"])

    def test_missing_orders_is_unknown_not_zero(self):
        # 승인 목록은 있고 지시 자료만 없음 → 지시를 쓰는 두 칸(내 결정·AI 처리 중)은 수가 '모름', 읽은 항목은 그대로 보임. 막힘은 숫자
        me, ai, stuck, meta = self.run_site(AQ, None)
        self.assertEqual(meta["errs"], [])
        self.assertEqual(me["n"], "모름")
        self.assertEqual(ai["n"], "모름")
        self.assertIn("지시는 0건이 아니라 모름", me["text"])
        self.assertIn("합성 PR 1", me["items"][0])  # 승인 목록에서 읽은 것은 계속 보임
        self.assertEqual(stuck["n"], "4")

    def test_missing_status_is_unknown_not_zero(self):
        # 한 줄 보고 자료 없음 → 막힘 수가 '모름' (0 아님). 다른 칸은 숫자
        me, ai, stuck, meta = self.run_site(AQ, OU, extra={"project_status": None})
        self.assertEqual(meta["errs"], [])
        self.assertEqual(stuck["n"], "모름")
        self.assertIn("한 줄 보고 자료 없음", stuck["text"])
        self.assertEqual(me["n"], "3")
        self.assertEqual(ai["n"], "4")

    def test_missing_runs_is_unknown_not_zero(self):
        me, ai, stuck, meta = self.run_site(AQ, OU, extra={"runs": None})
        self.assertEqual(stuck["n"], "모름")
        self.assertEqual(me["n"], "3")

    def test_loading_is_unknown_not_zero(self):
        # 지시·한 줄 보고가 아직 불러오는 중 → 0 이 아니라 '모름'
        me, ai, stuck, meta = self.run_site(AQ, OU, loading=["orders_unified", "project_status"])
        self.assertEqual(meta["errs"], [])
        self.assertEqual(me["n"], "모름")
        self.assertEqual(ai["n"], "모름")
        self.assertEqual(stuck["n"], "모름")
        self.assertIn("지시 불러오는 중", me["text"])
        self.assertIn("한 줄 보고 불러오는 중", stuck["text"])

    def test_loading_queue_is_unknown(self):
        me, ai, stuck, meta = self.run_site(AQ, OU, loading=["approval_queue"])
        self.assertEqual([me["n"], ai["n"], stuck["n"]], ["모름", "모름", "모름"])
        self.assertIn("승인 목록 불러오는 중", me["text"])

    def test_broken_time_only_that_item(self):
        # 지시 시각이 깨져도 3칸 전체가 비지 않고, 그 항목만 '시각 모름'
        ou = json.loads(json.dumps(OU))
        ou["items"][1]["at"] = "깨진-시각"
        ou["items"][1]["updated"] = "깨진-시각"
        aq = json.loads(json.dumps(AQ))
        aq["rows"][0]["opened"] = "깨진-날짜"
        me, ai, stuck, meta = self.run_site(aq, ou)
        self.assertEqual(meta["errs"], [])
        self.assertEqual(me["n"], "3")
        self.assertEqual(ai["n"], "4")
        self.assertEqual(stuck["n"], "4")
        self.assertIn("시각 모름", me["text"])
        self.assertNotIn("NaN", me["text"] + ai["text"] + stuck["text"])
        self.assertIn("합성 지시 처리 중", ai["text"])  # 나머지는 정상

    def test_partial_repo_failure_is_unknown_not_zero(self):
        # 일부 저장소 PR 조회 실패(complete=false) → 그 저장소의 대표 결정을 모르므로 세 칸 수 모두 '모름' (0 으로 새지 않게)
        aq = {**AQ, "rows": [], "open_prs": 0, "complete": False, "failed": ["x-a"]}
        ou = {**OU, "items": []}
        ps = [{"unit": "a", "name": "합성 부서 A", "state": "정상", "blocked": "없음", "at_kst": "2026-12-16 09:00"}]
        me, ai, stuck, meta = self.run_site(aq, ou, extra={"project_status": ps, "runs": []})
        self.assertEqual(meta["errs"], [])
        self.assertEqual([me["n"], ai["n"], stuck["n"]], ["모름", "모름", "모름"])
        self.assertIn("일부 저장소 PR 조회 실패(x-a)", me["text"])

    def test_true_zero_is_zero(self):
        # 자료를 다 읽었고 해당이 없을 때만 0
        aq = {**AQ, "rows": [], "open_prs": 0}
        ou = {**OU, "items": []}
        ps = [{"unit": "a", "name": "합성 부서 A", "state": "정상", "blocked": "없음", "at_kst": "2026-12-16 09:00"}]
        me, ai, stuck, meta = self.run_site(aq, ou, extra={"project_status": ps, "runs": []})
        self.assertEqual(meta["errs"], [])
        self.assertEqual([me["n"], ai["n"], stuck["n"]], ["0", "0", "0"])
        self.assertIn("없음 (읽은 자료 기준)", me["text"])
        self.assertNotIn("0건이 아니라 모름", me["text"] + ai["text"] + stuck["text"])


if __name__ == "__main__":
    unittest.main()
