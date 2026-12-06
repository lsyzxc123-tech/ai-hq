"""비용 모름(UNKNOWN) 처리 시험 — 네트워크 없음: python -m unittest tests.test_cost_unknown
단가표에 없는 모델·빈 금액·잘못된 줄을 0원으로 더하지 않고 '모름'으로 따로 센다."""
import csv
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import alerts  # noqa: E402
import build  # noqa: E402


def write_csv(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


class CsvLedger(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_tokens_unknown_model_is_not_zero(self):
        p = self.dir / "t.csv"
        write_csv(p, ["ts", "model", "input_tokens", "output_tokens"], [
            ["2026-12-01", "claude-haiku-5-5", "1000000", "0"],
            ["2026-12-01", "모르는-모델", "1000000", "1000000"],
            ["2026-12-01", "claude-haiku-5-5", "abc", "0"],
            ["2026-12-01", "claude-haiku-5-5", "0", "0"]])
        got = list(build.csv_ledger(p, {"kind": "tokens", "path": "t.csv", "when": "ts"}))
        known = build.PRICE["claude-haiku-5-5"][0]
        self.assertEqual(got, [("2026-12-01", known), ("2026-12-01", None), ("2026-12-01", None), ("2026-12-01", 0.0)])

    def test_csv_blank_or_bad_usd_is_unknown_but_zero_is_free(self):
        p = self.dir / "c.csv"
        write_csv(p, ["d", "usd"], [["2026-12-01", "0.25"], ["2026-12-01", ""], ["2026-12-01", "x"],
                                    ["2026-12-01", "-1"], ["2026-12-01", "nan"], ["2026-12-01", "0"]])
        got = [u for _, u in build.csv_ledger(p, {"kind": "csv", "path": "c.csv", "when": "d", "usd": "usd"})]
        self.assertEqual(got, [0.25, None, None, None, None, 0.0])

    def test_missing_file_yields_nothing(self):
        self.assertEqual(list(build.csv_ledger(self.dir / "없음.csv", {"kind": "csv", "when": "d", "usd": "u"})), [])


class Aggregate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "r1").mkdir()
        write_csv(self.root / "r1" / "c.csv", ["d", "usd"], [
            ["2026-11-30", "1.5"], ["2026-12-01", "0.5"], ["2026-12-01", ""], ["", "x"], ["2026-12-02", "0"]])
        self.saved = build.ROOT, build._REG_REPOS, build.registry.cost_sources
        build.ROOT = self.root
        build._REG_REPOS = [{"name": "r1", "read": True}, {"name": "r2", "read": True}]
        srcs = {"r1": [{"kind": "csv", "path": "c.csv", "when": "d", "usd": "usd"}],
                "r2": [{"kind": "sqlite", "branch": "state", "path": "l.sqlite"}]}
        build.registry.cost_sources = lambda r: srcs[r["name"]]

    def tearDown(self):
        build.ROOT, build._REG_REPOS, build.registry.cost_sources = self.saved

    def test_known_total_kept_and_unknown_counted(self):
        rows = {(r["month"], r["repo"]): r for r in build.costs()}
        self.assertEqual(rows[("2026-11", "r1")]["cost_usd"], 1.5)
        dec = rows[("2026-12", "r1")]
        self.assertEqual((dec["cost_usd"], dec["records"], dec["unknown_records"]), (0.5, 1, 1))
        gaps = {g["repo"]: g for g in build.cost_unknown()}
        self.assertEqual((gaps["r1"]["unknown_records"], gaps["r1"]["undated_unknown"]), (2, 1))
        self.assertEqual(gaps["r2"]["unreadable_ledgers"], ["state:l.sqlite"])  # 장부 브랜치를 못 받음 → 0원 아님
        self.assertIn("비용 모름 2건", build.cost_unknown_text(gaps["r1"]))

    def test_sqlite_reads_named_branch_not_fetch_head(self):
        repo = self.root / "r2"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]

        def commit(rows, ref):
            db = repo / "l.sqlite"
            db.unlink(missing_ok=True)
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE cost_ledger(ts TEXT, usd)")
            con.executemany("INSERT INTO cost_ledger VALUES(?,?)", rows)
            con.commit()
            con.close()
            subprocess.run(git + ["add", "l.sqlite"], check=True)
            subprocess.run(git + ["commit", "-q", "-m", ref], check=True)
            if ref == "FETCH_HEAD":  # 새 git(2.5x)은 update-ref 로 의사 ref 를 못 씀 → fetch 처럼 파일로
                sha = subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
                (repo / ".git" / "FETCH_HEAD").write_text(sha + "\t\tbranch 'other' of origin\n", encoding="utf-8")
            else:
                subprocess.run(git + ["update-ref", ref, "HEAD"], check=True)

        commit([("2026-12-01T01:00:00Z", 2.0), ("2026-12-01T02:00:00Z", None), ("2026-12-01T03:00:00Z", "x")],
               build.ledger_ref("state"))
        commit([("2026-12-01T01:00:00Z", 99.0)], "FETCH_HEAD")  # 다른 브랜치를 마지막에 받은 상황
        known, unknown, ok = build.sqlite_ledger(repo, "state", "l.sqlite")
        self.assertTrue(ok)
        self.assertEqual(known, [("2026-12-01", 2.0, 1)])
        self.assertEqual(unknown, {"2026-12-01": 2})
        self.assertFalse(build.sqlite_ledger(repo, "없는-브랜치", "l.sqlite")[2])
        sha = subprocess.run(git + ["rev-parse", build.ledger_ref("state")], capture_output=True, text=True).stdout.strip()
        build.LEDGER_READ.clear()
        build.sqlite_ledger(repo, "state", "l.sqlite")
        self.assertEqual(build.LEDGER_READ, [{"repo": "r2", "branch": "state", "path": "l.sqlite", "commit": sha}])
        gaps = {g["repo"]: g for g in build.cost_unknown()}
        self.assertEqual(gaps["r2"]["read_ledgers"], [f"state:l.sqlite@{sha[:12]}"])  # 무엇을 읽었는지 커밋까지 남김
        self.assertEqual(gaps["r2"]["unknown_records"], 2)
        self.assertFalse(build.sqlite_ledger(repo, "../x", "l.sqlite")[2])


class TimelineRows(unittest.TestCase):
    def test_no_alert_without_gap_and_unreadable_is_not_zero(self):
        rows = build.alert_rows({"cost_unknown": [
            {"repo": "ok", "unknown_records": 0, "undated_unknown": 0, "unreadable_ledgers": [], "read_ledgers": ["b:p@1"]},
            {"repo": "bad", "unknown_records": 0, "undated_unknown": 0, "unreadable_ledgers": ["b:p"]}]})
        self.assertEqual([r["repo"] for r in rows], ["bad"])
        self.assertIn("못 읽은 장부 1개", rows[0]["text"])


class Alerts(unittest.TestCase):
    def test_unknown_cost_alert(self):
        found = alerts.find({"cost_unknown": [{"repo": "r1", "unknown_records": 3, "undated_unknown": 0,
                                               "unreadable_ledgers": []},
                                              {"repo": "r2", "unknown_records": 0, "undated_unknown": 0,
                                               "unreadable_ledgers": []}]}, None)
        self.assertEqual(len(found), 1)
        self.assertIn("비용 모름 3건", found[0][1])


if __name__ == "__main__":
    unittest.main()
