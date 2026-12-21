"""대시보드 기기 4종 화면 회귀 시험 (12-21 야간 점검 09, 합성 자료).

실자료로 iPhone 13 · Pixel 7 · Galaxy S9+ · PC 1366 을 자동 점검해 찾은 결함이 다시 생기지 않는지 본다.
- 승인 탭 배지가 두 자리(13 등)면 '1' 위·'3' 아래로 접혀 아이콘을 가림 → 한 줄 유지
- 밝은 상태색(노랑·빨강) 위 흰 글자 명암비 1.9~3.2 (배지·'지금 여기'·현재 단계 동그라미) → 4.5 이상
- 폰에서 목록 제목 링크(할 일·PR·실행 신호등·기록판·승인 표)와 '잠그기' 버튼 터치 높이 17~42px → 44px
- 한눈에 칸 말줄임(…) 글에 전체 글(title)이 없음
점검 스크립트는 tests/dashboard_device_audit.js (실자료 점검에도 같은 것을 씀 — 실자료·실제 비밀번호는 저장소에 남기지 않음).
node·playwright 가 없으면 브라우저 시험은 건너뛰고 정적 시험만 돈다."""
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
SITE = (HQ / "dashboard" / "site_template.html").read_text(encoding="utf-8")
AUDIT = HQ / "tests" / "dashboard_device_audit.js"
sys.path.insert(0, str(HQ / "dashboard"))
import publish  # noqa: E402

LONG = "합성 PR 제목이 아주 길어서 폰 한 줄에 다 안 들어가는 경우 — 말줄임과 줄바꿈 확인용 글"
PRS = [{"repo": "x-a", "number": 100 + i, "title": f"{LONG} {i}", "url": f"https://github.com/example/x-a/pull/{100 + i}",
        "opened": "2026-12-10", "head": "0" * 40, "waiting_approval": True, "draft": False, "note": "", "no_button": False,
        "due": "급하지 않음"} for i in range(13)]  # 13개 → 승인 탭 배지 두 자리
TODOS = [{"when": "지금", "rank": "0", "task": "#9", "repo": "x-a", "link": "https://github.com/example/x-a/pull/9", "ref": ""},
         {"when": "날짜 없음", "rank": "9", "task": "합성 할 일 " + LONG, "repo": "x-a", "link": "https://github.com/example/x-a/pull/8", "ref": ""}]
MERGED = [{"repo": "x-a", "number": 7, "title": "합성 머지 " + LONG, "url": "https://github.com/example/x-a/pull/7", "at": "2026-12-20T00:00:00Z"}]
RUNS = [{"repo": "x-a", "state": "빨강", "note": "합성 예약 지연", "last_kst": "12-20 00:00", "hours_ago": 30.0},
        {"repo": "x-hq", "state": "초록", "note": "최근 실행 정상", "last_kst": "12-21 00:00", "hours_ago": 2.0}]
UNITS = [
    {"id": "hq", "name": "합성 본사", "type": "hq", "type_ko": "본사", "parent": None, "depth": 0, "status": "active", "status_ko": "운영 중", "health": "좋음", "role": "", "repo_names": "x-hq", "repos": "x-hq", "capabilities": ""},
    {"id": "a", "name": "합성 부서 A", "type": "company", "type_ko": "회사", "parent": "hq", "depth": 1, "status": "active", "status_ko": "운영 중", "health": "좋음", "role": "", "repo_names": "x-a", "repos": "x-a", "capabilities": ""},
]
STATUS = [{"unit": "a", "name": "합성 부서 A", "path": "합성 본사 / 합성 부서 A", "status_ko": "운영 중", "claude_project": "합성 프로젝트",
           "claude_project_url": "https://claude.ai/code/project/example", "at_kst": "2026-12-20 00:00", "age_hours": 30.0, "state": "정상",
           "done": "합성", "todo": "합성", "blocked": "없음", "cost": "$0.00", "file": "x", "last_commit": "2026-12-20"}]


def _road(order, pct, status, current=False):
    return {"id": f"합성 P~{order}", "project": "합성 P", "repos": "x-a", "goal": "합성 목표", "milestone": "합성", "source": "",
            "project_pct": 50, "order": order, "phase": f"합성 단계 {order}", "pct": pct, "done": pct // 10, "doing": 0, "total": 10,
            "status": status, "current": current, "next": "합성 다음", "note": "", "done_items": "", "now_items": "", "remaining": "합성 남음"}


ROADMAP = [_road(1, 100, "완료"), _road(2, 40, "진행 중", True), _road(3, 0, "남음")]


class Static(unittest.TestCase):
    def test_badge_one_line_and_dark_text_on_bright(self):
        self.assertIn(".hq-tbadge{white-space:nowrap}", PAGE)
        self.assertIn(".hq-st.cur .dot,.hq-here,.hq-tbadge{color:var(--color-bg)}", PAGE)

    def test_touch_targets_on_lists_and_lock(self):
        self.assertIn("table.stack td>a:first-child{display:inline-flex;align-items:center;min-height:44px;min-width:44px}", PAGE)
        self.assertIn("@media (pointer:coarse){.bar button{min-height:44px}}", SITE)
        # 마우스 화면 24px 규칙이 터치 44px 규칙을 덮지 않음 (같은 선택자라 뒤에 오면 이김)
        self.assertIn("@media not (pointer:coarse){.ds-more{min-height:24px}", PAGE)

    def test_split_ellipsis_has_full_text(self):
        self.assertIn("top.title = String(it.t); mm.title = String(it.m);", PAGE)

    def test_audit_script_present(self):
        js = AUDIT.read_text(encoding="utf-8")
        for name in ("iPhone 13", "Pixel 7", "Galaxy S9+", "PC 1366", "lowContrast", "spill", "small44", "details:not([open])"):
            self.assertIn(name, js)


@unittest.skipUnless(shutil.which("node"), "node 없음")
class Devices(unittest.TestCase):
    def test_four_devices(self):
        with tempfile.TemporaryDirectory() as td:
            here = Path(td) / "dashboard"
            (here / "data").mkdir(parents=True)
            for n in publish.NAMES:
                (here / "data" / f"{n}.json").write_text("[]", encoding="utf-8")
            data = {"units": UNITS, "prs": PRS, "todos": TODOS, "merged": MERGED, "runs": RUNS, "roadmap": ROADMAP,
                    "project_status": STATUS, "built": [{"built_kst": "2099-01-01 00:00"}]}
            for n, v in data.items():
                (here / "data" / f"{n}.json").write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
            shutil.copy(HQ / "dashboard" / "page.html", here / "page.html")
            shutil.copy(HQ / "dashboard" / "site_template.html", here / "site_template.html")
            with mock.patch.object(publish, "HERE", here), mock.patch.object(publish, "approval_queue_model", lambda: None), \
                    mock.patch.object(publish, "decision_log_rows", lambda: None), mock.patch.object(publish, "gpt_reviews_rows", lambda: None), \
                    mock.patch.object(publish, "orders_unified_rows", lambda: None), \
                    mock.patch.dict(os.environ, {"HQ_DASHBOARD_PASSWORD": "p" * 16}):
                publish.main()
            html = Path(td) / "site" / "index.html"
            try:
                root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                root = ""
            env = {**os.environ, **({"NODE_PATH": root} if root else {})}
            pr = subprocess.run(["node", str(AUDIT), str(html), "p" * 16, td, "0", "0"], capture_output=True, text=True, env=env, timeout=900)
            if "Cannot find module 'playwright'" in pr.stderr or "Executable doesn't exist" in pr.stderr:
                self.skipTest("playwright 없음")
            self.assertEqual(pr.returncode, 0, pr.stderr[-800:])
            r = json.loads(pr.stdout.strip().splitlines()[-1])
        self.assertEqual(len(r["devices"]), 4)
        for dev in r["devices"]:
            name = dev["device"]
            self.assertEqual(dev["errors"], [], name)
            self.assertLessEqual(dev["gateW"][0], dev["gateW"][1], name + " 비밀번호 화면 가로 넘침")
            for tab, m in dev["tabs"].items():
                where = f"{name} {tab}"
                self.assertLessEqual(m["scrollW"], m["innerW"], where + " 가로 넘침")
                self.assertEqual(m["offscreenN"], 0, (where, m["offscreen"]))
                self.assertEqual(m["clippedN"], 0, (where, m["clipped"]))
                self.assertEqual(m["spillN"], 0, (where, m["spill"]))
                self.assertEqual(m["lowContrastN"], 0, (where, m["lowContrast"]))
                self.assertEqual(m["ellipsisNoTitleN"], 0, (where, m["ellipsisNoTitle"]))
                if name in ("iPhone 13", "Pixel 7"):
                    self.assertEqual(m["small44N"], 0, (where, m["small44"]))
                    self.assertEqual(m["overlapN"], 0, (where, m["overlaps"]))
                elif name == "Galaxy S9+":  # 320px 에 아래 탭 7개 → 탭 폭 39px (알려진 한계, 높이 54px). 24px(WCAG AA) 미만은 없어야 함
                    self.assertEqual(m["small24N"], 0, (where, m["small24"]))


if __name__ == "__main__":
    unittest.main()
