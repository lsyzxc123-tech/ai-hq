"""통합 비용 롤업 시험 (가짜 장부만 — 실제 금액·키 없음)."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import cost_rollup as C  # noqa: E402

UTC = timezone.utc


def T(s):
    return C.parse_when(s)[0]


def row(t, usd, repo="r", group="g", model="m", stage="s"):
    return {"t": T(t), "precision": "time", "usd": usd, "model": model, "stage": stage, "repo": repo, "group": group}


class RollupTest(unittest.TestCase):
    def test_parse_when_timezones(self):
        self.assertEqual(C.parse_when("2026-12-10 09:31", "scored_kst")[0], datetime(2026, 12, 10, 0, 31, tzinfo=UTC))
        self.assertEqual(C.parse_when("2026-12-10 09:31", "timestamp_utc")[0], datetime(2026, 12, 10, 9, 31, tzinfo=UTC))
        self.assertEqual(C.parse_when("2026-12-10")[1], "day")
        self.assertEqual(C.parse_when("2026-12-10T09:31:00+09:00")[0], datetime(2026, 12, 10, 0, 31, tzinfo=UTC))
        self.assertIsNone(C.parse_when("어제"))
        self.assertIsNone(C.parse_when("2026-13-40"))

    def test_unknown_is_not_zero_and_cutoff(self):
        rows = [row("2026-12-01 10:00", 1.0), row("2026-12-02 10:00", None), row("2026-12-03 10:00", 2.0), row("2026-11-30 10:00", 9.0)]
        a = C.aggregate(rows, "2026-12", T("2026-12-02 23:00"))
        self.assertAlmostEqual(a["total"], 1.0)
        self.assertEqual(a["unknown_records"], 1)  # 비용 모름은 합계에 안 들어가고 따로 센다
        self.assertAlmostEqual(C.aggregate(rows, "2026-12", T("2026-12-04 00:00"))["total"], 3.0)

    def test_num_rejects_bad(self):
        for bad in ("", "x", "-1", "nan", None):
            self.assertIsNone(C._num(bad))
        self.assertEqual(C._num("0.5"), 0.5)

    def test_projection_uses_full_days_only(self):
        days = {"2026-12-01": 5.0, "2026-12-02": 1.0, "2026-12-03": 1.0, "2026-12-04": 99.0}  # 기준일(12-04) 일부 값은 평균에서 제외
        p = C.project(days, "2026-12", T("2026-12-04 12:00"), 7)
        self.assertEqual(p["future_days"], 27)
        self.assertAlmostEqual(p["spent"], 106.0)
        self.assertAlmostEqual(p["daily_trailing"], 7 / 3, places=3)
        self.assertLessEqual(p["projected_low"], p["projected_high"])

    def test_projection_first_day_unknown(self):
        p = C.project({"2026-12-01": 3.0}, "2026-12", T("2026-12-01 12:00"), 7)
        self.assertIsNone(p["projected_high"])

    def test_reconcile_stable_increase_and_unverified(self):
        rows = [row("2026-12-01 10:00", 10.0), row("2026-12-05 10:00", 5.0)]
        cfg = {"residual_stable_usd": 0.25}
        self.assertEqual(C.reconcile([], rows, "2026-12", cfg)["status"], "미검증")
        e1 = {"month": "2026-12", "at": "2026-12-02T00:00:00Z", "spend_usd": 10.9}
        self.assertEqual(C.reconcile([e1], rows, "2026-12", cfg)["status"], "기준선")
        e2 = {"month": "2026-12", "at": "2026-12-06T00:00:00Z", "spend_usd": 15.95}  # 장부 15.0 → 잔차 0.95, 직전 0.9
        r = C.reconcile([e1, e2], rows, "2026-12", cfg)
        self.assertEqual(r["status"], "안정")
        self.assertAlmostEqual(r["latest"]["residual_usd"], 0.95)
        e3 = {"month": "2026-12", "at": "2026-12-06T00:00:00Z", "spend_usd": 17.5}
        self.assertEqual(C.reconcile([e1, e3], rows, "2026-12", cfg)["status"], "증가")
        e4 = {"month": "2026-12", "date": "2026-12-05", "spend_usd": 12.0, "ledger_snapshot_usd": 11.0}  # 시각 없는 값은 당시 장부 합계 사용
        self.assertAlmostEqual(C.reconcile([e4], rows, "2026-12", cfg)["history"][0]["residual_usd"], 1.0)

    def test_console_file_skips_bad_lines(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "cost").mkdir()
            (Path(d) / "cost" / "console_manual.jsonl").write_text('{"spend_usd": 1.5}\n깨진 줄\n{"spend_usd": "x"}\n', encoding="utf-8")
            self.assertEqual(len(C.read_console(d)), 1)
        self.assertEqual(C.read_console(None), [])

    def test_budget_group_and_limit(self):
        reg = C.registry.load()
        self.assertEqual(C.budget_group(reg, "securities.chart"), "securities")  # 한도는 위 부서 것을 같이 씀
        self.assertEqual(C.budget_group(reg, "pta"), "youtube")  # 채널은 유튜브 부서 한도를 같이 씀
        self.assertEqual(C.group_limit(reg, C.budget_group(reg, "pta"))[0], float(C.registry.monthly_limit(reg, "youtube")))  # 한도는 명부 값(하드코딩 X)
        self.assertEqual(C.group_limit(reg, "momentum")[1], "기본 한도(본사 규칙)")

    def test_check_catches_mismatch_and_html_escapes(self):
        d = {"total_ledger_usd": 1.0, "by_repo": [{"repo": "a", "usd": 1.0}], "by_model": [{"model": "m", "usd": 0.5}],
             "by_stage": [{"stage": "s", "usd": 1.0}], "by_day": [{"day": "d", "usd": 1.0}], "groups": [{"spent_usd": 1.0}]}
        self.assertEqual(len(C.check(d)), 1)
        d["by_model"][0]["usd"] = 1.0
        self.assertEqual(C.check(d), [])

    def test_build_end_to_end_with_fake_ledger(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as inbox:
            reg = C.registry.load()
            r = next(x for x in C.registry.repos(reg) if x["name"] == "chart-ai")
            p = Path(root) / "chart-ai" / r["cost_ledger"]["path"]
            p.parent.mkdir(parents=True)
            p.write_text("date,kind,model,calls,input_tokens,output_tokens,cost_usd\n2026-12-02,daily,claude-haiku-5-5,1,1,1,0.5\n2026-12-03,daily,claude-haiku-5-5,1,1,1,\n", encoding="utf-8")
            d = C.build(root, inbox, now=T("2026-12-05 00:00"))
            self.assertEqual(C.check(d), [])
            self.assertAlmostEqual(d["total_ledger_usd"], 0.5)
            self.assertEqual(d["unknown_records"], 1)
            self.assertTrue(any(n["kind"] == "unverified" for n in d["notes"]))  # 못 읽은 장부·모름 줄은 '미검증'으로 표시
            self.assertIsNone(d["categories"]["cash_paid"]["usd"])  # 모르면 0 이 아니라 null
            self.assertIn("<table>", C.render_html(d))
            json.dumps(d, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
