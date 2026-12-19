"""보고서 자동 수집 시험 (네트워크 없음)."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import registry  # noqa: E402
import reports  # noqa: E402

SHA = "a" * 40


class Reports(unittest.TestCase):
    def test_name_pattern(self):
        ok = ["2026-12-03-hq-report-public-split.md", "2026-12-03-대시보드.md"]
        bad = ["현황_2026-11-27.md", "2026-12-03.md", "2026-12-03-x.txt", "notes.md", "2026-1-3-x.md"]
        self.assertTrue(all(reports.NAME_RE.match(n) for n in ok))
        self.assertFalse(any(reports.NAME_RE.match(n) for n in bad))

    def test_blob_sha_matches_git(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.md"
            p.write_text("# 보고\n한 일: 시험\n", encoding="utf-8")
            git = subprocess.run(["git", "hash-object", "--no-filters", str(p)], capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(reports.blob_sha(p.read_bytes()), git)

    def test_new_changed_and_seen(self):
        with tempfile.TemporaryDirectory() as d:
            seen = Path(d) / "seen.jsonl"
            listing = {"chart-ai": [("reports/2026-12-03-a.md", SHA)], "ai-hq-inbox": [("reports/2026-12-02-b.md", "b" * 40)]}
            new = reports.find_new(listing, reports.seen(seen))
            self.assertEqual([n["path"] for n in new], ["reports/2026-12-02-b.md", "reports/2026-12-03-a.md"])  # 날짜순
            reports.mark("chart-ai", "reports/2026-12-03-a.md", SHA, "차트 주간 정리", seen)
            reports.mark("ai-hq-inbox", "reports/2026-12-02-b.md", "b" * 40, "본사", seen)
            self.assertEqual(reports.find_new(listing, reports.seen(seen)), [])
            # 같은 파일이 고쳐지면 다시 새것
            listing["chart-ai"] = [("reports/2026-12-03-a.md", "c" * 40)]
            again = reports.find_new(listing, reports.seen(seen))
            self.assertEqual(len(again), 1)
            self.assertTrue(again[0]["changed"])
            self.assertEqual(reports.recent(seen_path=seen)[0]["summary"] in ("차트 주간 정리", "본사"), True)

    def test_mark_rejects_bad(self):
        with tempfile.TemporaryDirectory() as d:
            seen = Path(d) / "seen.jsonl"
            for path, sha in [("reports/x.md", SHA), ("reports/2026-12-03-a.md", "zz"), ("../2026-12-03-a.md/..", SHA)]:
                with self.assertRaises(ValueError):
                    reports.mark("r", path, sha, "", seen)

    def test_targets_from_registry(self):
        t = dict(reports.targets(registry.load()))
        self.assertIn("ai-hq-inbox", t)
        self.assertFalse(t["ai-hq-inbox"])
        self.assertTrue(t["ai-hq"])          # 공개 → 보고서를 두면 안 되는 곳으로 따로 알림
        self.assertFalse(t["ai-securities"])  # 비공개 부서 저장소는 읽음

    def test_private_read_false_repos_not_targets(self):
        reg = registry.load()
        t = dict(reports.targets(reg))
        self.assertNotIn("digital-living-notes", t)  # 비공개 + read:false → 못 읽음 경보 대상 아님
        self.assertIn("ai-hq-dashboard", t)          # 공개 + read:false 는 공개 점검 때문에 계속 봄
        for r in registry.repos(reg):
            if r["status"] in registry.LIVE and r["visibility"] == "private" and not r["read"] and r["name"] != "ai-hq-inbox":
                self.assertNotIn(r["name"], t)

    def test_inbox_in_registry_private_and_unread_by_public_loop(self):
        r = {x["name"]: x for x in registry.repos(registry.load())}
        self.assertEqual(r["ai-hq-inbox"]["visibility"], "private")
        self.assertFalse(r["ai-hq-inbox"]["read"])  # HQ_READ_TOKEN 으로 받지 않고 HQ_INBOX_TOKEN 으로 따로


if __name__ == "__main__":
    unittest.main()
