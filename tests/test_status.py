"""한 줄 보고·경고 알림 시험: python -m unittest discover -s tests   (네트워크 없음)"""
import copy
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import alerts  # noqa: E402
import registry  # noqa: E402
import status  # noqa: E402

REAL = registry.load()
KST = timezone(timedelta(hours=9))
LINE = "2026-12-03 15:40 KST | pta | 한 일: PR #41 머지 | 남은 일: 12-09 판정 | 막힌 점: 없음 | 비용: $0.30"


class Parse(unittest.TestCase):
    def test_ok(self):
        r = status.parse(LINE)
        self.assertEqual((r["unit"], r["done"], r["blocked"], r["cost"]), ("pta", "PR #41 머지", "없음", "$0.30"))

    def test_wrong_shapes(self):
        for bad in ["", LINE.replace(" KST", ""), LINE.replace("한 일:", "한일:"),
                    LINE.replace(" | 비용: $0.30", ""), LINE.replace("15:40", "25:40"), LINE.replace("pta", "PTA")]:
            self.assertIsNone(status.parse(bad), bad)

    def test_long_cell_cut(self):
        r = status.parse(LINE.replace("PR #41 머지", "가" * 500))
        self.assertLessEqual(len(r["done"]), status.MAX_CELL)


class Collect(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "ai-hq-inbox" / "status").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def test_latest_wins_and_foreign_line_dropped(self):
        old = LINE.replace("15:40", "09:00").replace("PR #41 머지", "옛 일")
        blocked = "2026-12-03 16:00 KST | pta | 한 일: 렌더 | 남은 일: 게시 | 막힌 점: 토큰 만료 | 비용: 모름"
        self.write("ai-hq-inbox/status/pta.log", f"# 주석\n{old}\n{LINE}\n이상한 줄\n")
        self.write("price-tag-atlas/reports/status.log", blocked + "\n")
        self.write("ai-hq-inbox/status/oci.log", LINE + "\n")  # oci 파일에 pta 줄 → 버림
        best, bad = status.collect(REAL, self.root)
        self.assertEqual(best["pta"]["at_kst"], "2026-12-03 16:00")
        self.assertNotIn("oci", best)
        self.assertEqual(bad, 2)
        rows = {r["unit"]: r for r in status.rows(REAL, self.root, now=datetime(2026, 12, 3, 18, 0, tzinfo=KST))}
        self.assertEqual(rows["pta"]["state"], "막힘")
        self.assertEqual(rows["pta"]["age_hours"], 2.0)
        self.assertEqual(rows["oci"]["state"], "보고 없음")
        self.assertNotIn("idea.bybit", rows)

    def test_stale(self):
        self.write("ai-hq-inbox/status/pta.log", LINE + "\n")
        rows = {r["unit"]: r for r in status.rows(REAL, self.root, now=datetime(2026, 12, 20, 9, 0, tzinfo=KST))}
        self.assertEqual(rows["pta"]["state"], "오래됨")


class ClaudeProject(unittest.TestCase):
    def test_known_and_unknown(self):
        self.assertTrue(registry.claude_project(REAL, "pta")["url"].startswith(registry.PROJECT_URL))
        self.assertFalse(registry.claude_project(REAL, "blog")["known"])

    def test_bad_key_is_error(self):
        r = copy.deepcopy(REAL)
        next(u for u in r["units"] if u["id"] == "blog")["claude_project"] = "없는키"
        self.assertTrue(any("claude_project" in e for e in registry.validate(r)[0]))

    def test_bad_id_is_error(self):
        r = copy.deepcopy(REAL)
        r["claude_projects"][0]["id"] = "https://claude.ai/x"
        self.assertTrue(any("chan_" in e for e in registry.validate(r)[0]))


class Alerts(unittest.TestCase):
    TODAY = date(2026, 12, 10)

    def data(self, **kw):
        d = {"actions_usage": [{"month": "2026-12", "used": 1700, "included": 2000, "warn_at": 1600, "pct": 85, "state": "경고",
                                "resets": "2027-01-01 09:00", "by_repo": [{"repo": "price-tag-atlas", "minutes": 1600, "minutes_since": 0}]}],
             "prs": [{"repo": "ai-hq", "number": 5, "title": "승인: 무엇", "url": "https://github.com/x", "opened": "2026-12-05",
                      "waiting_approval": True, "no_button": False, "draft": False},
                     {"repo": "ai-hq", "number": 6, "title": "승인: 새것", "url": "https://github.com/y", "opened": "2026-12-09",
                      "waiting_approval": True, "no_button": False, "draft": False}],
             "decisions": [], "project_status": [], "tokens": [], "todos": []}
        d.update(kw)
        return d

    def keys(self, d):
        return [k for k, _ in alerts.find(d, self.TODAY)]

    def test_actions_and_wait(self):
        self.assertEqual(self.keys(self.data()), ["actions:2026-12:경고", "wait:ai-hq#5"])

    def test_below_warn_line_and_decided_pr_quiet(self):
        d = self.data(decisions=[{"repo": "ai-hq", "number": 5}])
        d["actions_usage"][0]["used"] = 1599
        self.assertEqual(self.keys(d), [])

    def test_blocked_and_token(self):
        d = self.data(project_status=[{"unit": "pta", "name": "PTA", "state": "막힘", "at_kst": "2026-12-09 10:00", "blocked": "토큰"}],
                      tokens=[{"name": "T", "secret_in": "r", "expires": "2026-12-20", "left": 10}], prs=[])
        d["actions_usage"] = []
        self.assertEqual(self.keys(d), ["blocked:pta:2026-12-09 10:00", "token:T:r"])

    def test_dedupe_and_repeat(self):
        now = datetime(2026, 12, 10, 9, 0, tzinfo=KST)
        found = [("a", "A"), ("b", "B")]
        sent = {"a": (now - timedelta(hours=9)).isoformat(), "b": (now - timedelta(days=4)).isoformat(), "gone": now.isoformat()}
        send = alerts.due(found, sent, now)
        self.assertEqual(send, [("b", "B (계속)")])
        state = alerts.next_state(found, sent, send, now)
        self.assertEqual(set(state), {"a", "b"})
        self.assertEqual(state["b"], now.isoformat(timespec="minutes"))


if __name__ == "__main__":
    unittest.main()
