import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import gpt_reviews  # noqa: E402

SHA = "a" * 40
SHA2 = "b" * 40


def block(targets, frm="gpt"):
    return f"# t\n\n```hq-bridge\nschema: hq.bridge.v1\nfrom: {frm}\nto: claude\ntargets: {targets}\n```\n\n"


class T(unittest.TestCase):
    def load(self, files):
        with tempfile.TemporaryDirectory() as d:
            for n, t in files.items():
                (Path(d) / n).write_text(t, encoding="utf-8")
            return gpt_reviews.load(d)

    def test_per_target_verdict_and_reason(self):
        t = block(f"lsyzxc123-tech/ai-hq#1@{SHA}, lsyzxc123-tech/ai-hq#2@{SHA2}") + "#1 CONDITIONAL_GO (범위만). 그 밖.\n#2 HOLD. heal.py 문제. 다음.\n"
        r = self.load({"2026-12-15-gpt-x.md": t})["rows"]
        self.assertEqual(r["ai-hq#1"]["verdict"], "조건부 GO")
        self.assertEqual(r["ai-hq#1"]["reason"], "범위만")
        self.assertEqual(r["ai-hq#2"]["verdict"], "HOLD")
        self.assertTrue(r["ai-hq#2"]["reason"].startswith("heal.py"))
        self.assertEqual(r["ai-hq#2"]["sha"], SHA2)

    def test_no_verdict_means_not_listed(self):
        t = block(f"o/ai-hq#1@{SHA}") + "검토 중입니다.\n"
        self.assertEqual(self.load({"2026-12-15-gpt-x.md": t})["rows"], {})

    def test_not_from_gpt_or_no_targets_ignored(self):
        t1 = block(f"o/ai-hq#1@{SHA}", frm="claude") + "GO\n"
        t2 = "# x\n\n```hq-bridge\nfrom: gpt\n```\nGO\n"
        self.assertEqual(self.load({"a-gpt-1.md": t1, "b-gpt-2.md": t2})["rows"], {})

    def test_text_number_does_not_widen_targets(self):
        t = block(f"o/ai-hq#1@{SHA}, o/ai-hq#2@{SHA2}") + "#1 GO. 또 #3 HOLD.\n"
        r = self.load({"a-gpt.md": t})["rows"]
        self.assertEqual(set(r), {"ai-hq#1"})

    def test_later_report_wins(self):
        a = block(f"o/ai-hq#1@{SHA}") + "#1 HOLD. 옛.\n"
        b = block(f"o/ai-hq#1@{SHA2}") + "#1 GO. 새.\n"
        r = self.load({"2026-12-14-gpt-a.md": a, "2026-12-15-gpt-b.md": b})["rows"]["ai-hq#1"]
        self.assertEqual((r["verdict"], r["sha"]), ("GO", SHA2))

    def req(self, rid, targets, exp="2099-01-01T00:00+09:00"):
        return (f"# r\n\n```hq-bridge\nschema: hq.bridge.v1\nid: {rid}\nkind: task\nfrom: claude\nto: gpt\ntargets: {targets}\n"
                f"expires: {exp}\n```\n\n본문\n")

    def test_pending_request_until_gpt_replies(self):
        r = self.req("F0-CLAUDE-TASK-20261215-09", f"o/ai-hq#5@{SHA}")
        got = self.load({"2026-12-15-claude-x.md": r})
        self.assertEqual(got["pending"]["ai-hq#5"]["request"], "F0-CLAUDE-TASK-20261215-09")
        reply = "# g\n\n```hq-bridge\nfrom: gpt\nreply_to: F0-CLAUDE-TASK-20261215-09\n```\n\n결과\n"
        got = self.load({"2026-12-15-claude-x.md": r, "2026-12-15-gpt-x.md": reply})
        self.assertEqual(got["pending"], {})

    def test_expired_request_is_not_pending(self):
        r = self.req("F0-CLAUDE-TASK-20261215-09", f"o/ai-hq#5@{SHA}", exp="2020-01-01T00:00+09:00")
        self.assertEqual(self.load({"2026-12-15-claude-x.md": r})["pending"], {})

    def test_no_dir_is_none(self):
        self.assertIsNone(gpt_reviews.load("/nonexistent-dir-xyz"))

    def test_reason_is_clipped(self):
        t = block(f"o/ai-hq#1@{SHA}") + "#1 GO " + "가" * 300 + "\n"
        self.assertLessEqual(len(self.load({"a-gpt.md": t})["rows"]["ai-hq#1"]["reason"]), gpt_reviews.MAX_REASON)

    def test_unreadable_bytes_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a-gpt.md").write_bytes(b"\xff\xfe\x00bad")
            self.assertEqual(gpt_reviews.load(d)["rows"], {})


if __name__ == "__main__":
    unittest.main()
