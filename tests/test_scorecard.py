"""주간 성적표 시험 (네트워크 없음, 가짜 저장소 폴더)."""
import csv
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import scorecard  # noqa: E402


def w(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        c = csv.writer(f)
        c.writerow(header)
        c.writerows(rows)


def reg():
    def u(i, parent, repo, sc):
        return {"id": i, "name": i, "type": "department", "parent": parent, "status": "active", "owner": "x",
                "scorecard": sc, "repos": [{"name": repo, "kind": "핵심", "visibility": "private"}]}
    return {"units": [u("hq", None, "hqr", None) | {"scorecard": None}, u("a", "hq", "ra", {"dept": "da", "source": "shadow_all"}),
                      u("b", "hq", "rb", {"dept": "db", "source": "earnings_eval"}),
                      u("c", "hq", "rc", {"dept": "dc", "source": "none"})]}


class Scorecard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = scorecard.ROOT
        scorecard.ROOT = Path(self.tmp.name)
        r = scorecard.ROOT
        w(r / "ra/ledger/scores.csv", ["date", "dept", "ticker", "score", "ret_5", "ex_5", "ret_10", "ex_10", "ret_20", "ex_20"],
          [["2026-11-30", "da", "X", 1, "", "1", "", "2", "", ""], ["2026-12-01", "da", "Y", 1, "", "", "", "", "", ""],
           ["2026-12-01", "db", "Z", 1, "", "3", "", "-1", "", ""]])
        w(r / "ra/ledger/shadow_book.csv", ["status", "entry", "exit", "exit_date", "pnl_usd", "depts"],
          [["closed", "10", "11", "2026-12-01", "100", "da"], ["open", "10", "", "", "", "da"]])
        (r / "ra/ledger/gate_state.json").write_text(json.dumps({"account_ret_pct": 1.0, "spy_ret_pct": 0.5, "equity": 101000, "perf": {"days": 3}}))
        w(r / "ra/ledger/shadow_equity.csv", ["date", "equity"], [["2026-11-30", "100500"], ["2026-12-02", "101000"]])
        w(r / "rb/data/evaluation.csv", ["status", "exit_date", "stock_ret%", "excess%"], [["완료", "2026-12-02", "4", "3"], ["보유중 D+3", "", "", ""]])

    def tearDown(self):
        scorecard.ROOT = self.old
        self.tmp.cleanup()

    def test_units_from_registry_only_scorecard_ones(self):
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        self.assertEqual([r["id"] for r in d["cumulative"]], ["a", "b", "c"])  # hq 는 scorecard 칸이 없어 빠짐

    def test_week_and_cumulative_numbers(self):
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        cur = d["weeks"][0]
        self.assertTrue(cur["partial"])
        a = cur["rows"][0]
        self.assertEqual(a["signal"]["n"], 2)
        self.assertEqual(a["signal"]["ex10"], 2.0)
        self.assertEqual(a["trades"]["n"], 1)
        self.assertEqual(a["trades"]["win"], 100.0)
        self.assertEqual(a["account"]["total"], 1.0)
        b = d["cumulative"][1]
        self.assertEqual(b["trades"]["n"], 1)  # 보유 중은 뺌
        self.assertEqual(b["trades"]["ex"], 3.0)

    def test_gaps_explicit(self):
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        text = " ".join(d["gaps"])
        self.assertIn("표본 적음", text)
        self.assertIn("자체 거래(페이퍼) 기록 없음", text)  # source none 인 부서

    def test_sample_warn_structured_and_alert(self):
        import alerts
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        keys = {x["key"] for x in d["sample_warn"]}
        self.assertIn("trade:a", keys)
        self.assertTrue(all(x["text"] in d["gaps"] for x in d["sample_warn"]))
        found = alerts.find({"scorecard": [d]}, date(2026, 12, 3))
        self.assertTrue(any(k == "sample:trade:a" and "표본 적음" in line for k, line in found))
        from datetime import datetime, timedelta
        now = datetime(2026, 12, 10, 9, 0)
        sent = {"sample:trade:a": (now - timedelta(days=5)).isoformat()}
        self.assertEqual([k for k, _ in alerts.due(found, sent, now) if k == "sample:trade:a"], [])  # 7일 안엔 다시 안 알림
        sent = {"sample:trade:a": (now - timedelta(days=8)).isoformat()}
        self.assertEqual([k for k, _ in alerts.due(found, sent, now) if k == "sample:trade:a"], ["sample:trade:a"])

    def test_skew_and_sum_check(self):
        self.assertTrue(scorecard.skewed(5.0, 1.0, 10))
        self.assertTrue(scorecard.skewed(1.0, -1.0, 10))   # 부호 반대
        self.assertFalse(scorecard.skewed(1.0, 0.8, 10))
        self.assertFalse(scorecard.skewed(5.0, 0.0, 2))    # 3건 미만은 검사 안 함
        self.assertEqual(scorecard.med([1, 3, None, 100]), 3)
        rows = [["2026-11-%d" % (24 + i), "dd", "T", 1, "", "", "", v, "", ""] for i, v in zip(range(1, 6), ["30", "1", "1", "1", "1"])]
        w(scorecard.ROOT / "ra/ledger/scores.csv", ["date", "dept", "ticker", "score", "ret_5", "ex_5", "ret_10", "ex_10", "ret_20", "ex_20"], rows)
        r = reg()
        r["units"][1]["scorecard"] = {"dept": "dd", "source": "shadow_all"}
        d = scorecard.build(r, today=date(2026, 12, 3))
        keys = {x["key"] for x in d["sample_warn"]}
        self.assertIn("skew-signal:a", keys)               # 평균 6.8 vs 중앙값 1
        self.assertFalse(any(k.startswith("sum-") for k in keys))  # 정상 자료는 합 검산 통과
        orig = scorecard.signal_stats  # 주별 건수만 부풀려 합이 누적보다 커지게
        scorecard.signal_stats = lambda sc, dept, lo, hi: {**orig(sc, dept, lo, hi), "n": orig(sc, dept, lo, hi)["n"] + (5 if lo.year > 2000 else 0)}
        try:
            d = scorecard.build(r, today=date(2026, 12, 3))
        finally:
            scorecard.signal_stats = orig
        self.assertIn("sum-신호:a", {x["key"] for x in d["sample_warn"]})

    def test_defs_change_alert(self):
        import alerts
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        self.assertEqual(set(d["defs"]), {"_global", "a", "b", "c"})
        self.assertEqual(d["defs"], scorecard.build(reg(), today=date(2026, 12, 4))["defs"])  # 날짜가 바뀌어도 지문 같음
        self.assertEqual([k for k, _ in alerts.find({"scorecard": [d]}, date(2026, 12, 3)) if k.startswith("defs:")], [])  # 처음엔 알림 없음
        prev = dict(d["defs"])
        r = reg()
        r["units"][2]["scorecard"] = {"dept": "db", "source": "none"}  # 기록 종류를 바꿈
        d2 = scorecard.build(r, today=date(2026, 12, 3))
        got = [k for k, _ in alerts.find({"scorecard": [d2], "defs_prev": prev}, date(2026, 12, 3)) if k.startswith("defs:")]
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0].startswith("defs:b:"))
        self.assertEqual([k for k, _ in alerts.find({"scorecard": [d], "defs_prev": prev}, date(2026, 12, 3)) if k.startswith("defs:")], [])

    def test_partial_week_never_reported(self):
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        self.assertFalse(scorecard.last_complete_week(d)["partial"])  # 진행 중인 주는 보고서에 안 씀

    def test_report_marks_small_counts(self):
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        md = scorecard.report_md(d, d["weeks"][1])
        self.assertIn("표본 경고:", md)
        self.assertIn("1*", md)  # 거래 1건은 * 표시

    def test_missing_data_does_not_crash(self):
        (scorecard.ROOT / "rb/data/evaluation.csv").unlink()
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        self.assertTrue(any("못 읽음" in g for g in d["gaps"]))

    def test_models_split_and_cost(self):
        w(scorecard.ROOT / "rb/data/evaluation.csv", ["status", "exit_date", "stock_ret%", "excess%", "model", "cost_usd", "entry_date"],
          [["완료", "2026-12-02", "4", "3", "m1", "0.02", "2026-11-01"], ["완료", "2026-12-02", "1", "-1", "m2", "0.002", "2026-11-05"],
           ["보유중 D+3", "", "", "", "m2", "0.002", "2026-11-06"]])
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        m = next(x for x in d["models"] if x["id"] == "b")
        r = {x["model"]: x for x in m["rows"]}
        self.assertEqual(r["m2"]["scored"], 2)
        self.assertEqual(r["m2"]["cost_per"], 0.002)
        self.assertEqual(r["m2"]["done"], 1)
        self.assertEqual(r["m1"]["ex"], 3.0)
        self.assertTrue(any("모델별 기록 없음" in g for g in d["gaps"]))  # 모델 기록 없는 부서는 빈 곳으로

    def test_compare_from_engine_csv(self):
        w(scorecard.ROOT / "rb/data/model_compare.csv", ["accession", "ticker", "model", "score", "confidence", "cost_usd", "excess%", "haiku_score", "haiku_cost_usd"],
          [["a1", "X", "m1", 2, 3, 0.02, 5, 1, 0.002], ["a2", "Y", "m1", -1, 3, 0.02, -2, 2, 0.002], ["a3", "Z", "m1", 3, 3, 0.02, 4, -1, 0.002]])
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        r = d["compare"][0]["rows"]
        self.assertEqual(r[0]["n"], 3)
        self.assertEqual(r[0]["picks"], 2)      # m1 점수>0 : a1, a3
        self.assertEqual(r[0]["pick_ex"], 4.5)
        self.assertEqual(r[0]["cost_per"], 0.02)
        self.assertEqual(r[1]["picks"], 2)      # haiku 점수>0 : a1, a2
        self.assertEqual(r[1]["pick_ex"], 1.5)
        self.assertAlmostEqual(r[0]["rank_corr"], 0.5)

    def test_report_once_per_week(self):
        d = scorecard.build(reg(), today=date(2026, 12, 3))
        inbox = scorecard.ROOT / "inbox"
        p = scorecard.write_report(inbox, d)
        self.assertTrue(p.name.endswith("-weekly-scorecard.md"))
        self.assertRegex(p.name, r"^\d{4}-\d{2}-\d{2}-")
        self.assertIsNone(scorecard.write_report(inbox, d))  # 같은 주 두 번째는 건너뜀
        self.assertIn("빈 곳", p.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
