"""GPT 자동 깨우기 판정 시험 (사용자 12-16 승인 조건: 20분 미회신·요청당 1회·처리 중 중복·무한 반복·상한 유지).
python -m unittest tests.test_gpt_wake"""
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "bridge"))

import gpt_wake as gw  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 3, 0, tzinfo=UTC)


def req(bid, expires="2026-12-17T21:00+09:00", to="gpt", kind="task"):
    return ("# 요청\n\n```hq-bridge\nschema: hq.bridge.v1\n"
            f"id: {bid}\nkind: {kind}\nfrom: claude\nto: {to}\ncategory: review\nround: 1\nexpires: {expires}\n"
            "sender_identity: unverified\nauthority: ai_recommendation\ncost: 0\n```\n")


def reply(bid):
    return ("```hq-bridge\nschema: hq.bridge.v1\nid: R-" + bid + "\nkind: result\nfrom: gpt\nto: claude\n"
            f"category: review\nreply_to: {bid}\n```\n결과\n")


class Box:
    """임시 보관함 + 파일별 추가 시각(added_at 주입)."""

    def __init__(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        (self.root / "reports").mkdir()
        self.times = {}

    def add(self, name, text, minutes_ago):
        (self.root / "reports" / name).write_text(text, encoding="utf-8")
        self.times[f"reports/{name}"] = NOW - timedelta(minutes=minutes_ago) if minutes_ago is not None else None

    def added_at(self, folder, rel):
        return self.times.get(rel)

    def scan(self, now=NOW):
        return gw.scan(self.root, now, added_at=self.added_at)


class Judge(unittest.TestCase):
    def setUp(self):
        self.b = Box()

    def tearDown(self):
        self.b.td.cleanup()

    def test_due_after_20min_only(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 25)
        self.b.add("2026-12-16-claude-b-review-request.md", req("T-B"), 10)
        self.assertEqual(self.b.scan()["due"], ["T-A"])

    def test_replied_not_due(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 40)
        self.b.add("2026-12-16-gpt-a-review.md", reply("T-A"), 30)
        self.assertEqual(self.b.scan()["due"], [])

    def test_once_per_request_then_exhausted(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 60)
        self.b.add("2026-12-16-claude-gpt-wake-1130.md", gw.memo_text(["T-A"], NOW), 30)
        s = self.b.scan()
        self.assertEqual(s["due"], [])
        self.assertEqual(s["exhausted"], ["T-A"])  # 더 깨우지 않고 대표에게 알릴 대상

    def test_exhausted_waits_20min_after_wake(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 60)
        self.b.add("2026-12-16-claude-gpt-wake-1130.md", gw.memo_text(["T-A"], NOW), 5)
        s = self.b.scan()
        self.assertEqual((s["due"], s["exhausted"]), ([], []))

    def test_busy_gpt_recent_reply_blocks(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 40)
        self.b.add("2026-12-16-gpt-other-review.md", reply("T-X"), 2)
        s = self.b.scan()
        self.assertTrue(s["busy"])
        self.assertEqual(s["due"], [])

    def test_cooldown_other_wake_blocks_new_ids(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 40)
        self.b.add("2026-12-16-claude-b-review-request.md", req("T-B"), 40)
        self.b.add("2026-12-16-claude-gpt-wake-1150.md", gw.memo_text(["T-A"], NOW), 10)
        s = self.b.scan()
        self.assertTrue(s["cooldown"])
        self.assertEqual(s["due"], [])
        s2 = self.b.scan(NOW + timedelta(minutes=11))
        self.assertEqual(s2["due"], ["T-B"])  # T-A 는 이미 깨움 → 다시 안 깨움

    def test_expired_and_non_gpt_ignored(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A", expires="2026-12-16T09:00+09:00"), 90)
        self.b.add("2026-12-16-claude-b-report.md", req("T-B", to="user"), 90)
        self.b.add("2026-12-16-claude-c-report.md", req("T-C", kind="report"), 90)
        self.assertEqual(self.b.scan()["due"], [])

    def test_unknown_time_or_bad_block_not_woken(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), None)
        self.b.add("2026-12-16-claude-b-review-request.md", req("T-B", expires="모름"), 90)
        s = self.b.scan()
        self.assertEqual(s["due"], [])
        self.assertEqual(len(s["unknown"]), 2)

    def test_duplicate_id_not_woken(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 90)
        self.b.add("2026-12-16-claude-a2-review-request.md", req("T-A"), 80)
        self.assertEqual(self.b.scan()["due"], [])

    def test_wake_memo_unknown_time_counts_as_now(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 60)
        self.b.add("2026-12-16-claude-gpt-wake-1100.md", gw.memo_text(["T-A"], NOW), None)
        s = self.b.scan()
        self.assertTrue(s["cooldown"])
        self.assertEqual((s["due"], s["exhausted"]), ([], []))

    def test_memo_is_not_a_request(self):
        t = gw.memo_text(["T-A", "T-B"], NOW)
        self.assertNotIn("hq-bridge", t)
        self.assertEqual(gw._wake_ids(t), {"T-A", "T-B"})
        self.b.add("2026-12-16-claude-gpt-wake-1100.md", t, 90)
        self.assertEqual(self.b.scan()["due"], [])  # 메모 자체는 깨울 대상이 아님 (무한 반복 X)

    def test_write_memo_refuses_already_woken_and_not_due(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 60)
        self.b.add("2026-12-16-claude-b-review-request.md", req("T-B"), 5)
        rel = gw.write_memo(self.b.root, ["T-A"], NOW, added_at=self.b.added_at)
        self.assertTrue(rel.startswith("reports/2026-12-16-claude-gpt-wake-"))
        self.b.times[rel] = NOW
        with self.assertRaises(ValueError):
            gw.write_memo(self.b.root, ["T-A"], NOW + timedelta(minutes=30), added_at=self.b.added_at)
        with self.assertRaises(ValueError):
            gw.write_memo(self.b.root, ["T-B"], NOW, added_at=self.b.added_at)

    def test_memo_id_validation(self):
        with self.assertRaises(ValueError):
            gw.memo_text([], NOW)
        with self.assertRaises(ValueError):
            gw.memo_text(["a b"], NOW)
        with self.assertRaises(ValueError):
            gw.memo_text([f"T-{i:03d}" for i in range(gw.MAX_IDS + 1)], NOW)


class RealGit(unittest.TestCase):
    """실제 git 으로 추가 시각 읽기 + 얕은 복제 경계는 모름(None)."""

    def _git(self, cwd, *args, date=None):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        if date:
            env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=cwd, env=env, check=True, capture_output=True)

    def test_added_at_and_shallow_boundary(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            (src / "reports").mkdir(parents=True)
            self._git(src, "init", "-q", "-b", "main")
            (src / "reports" / "old.md").write_text("x", encoding="utf-8")
            self._git(src, "add", ".")
            self._git(src, "commit", "-q", "-m", "a", date="2026-12-16T02:00:00+00:00")
            (src / "reports" / "new.md").write_text("y", encoding="utf-8")
            self._git(src, "add", ".")
            self._git(src, "commit", "-q", "-m", "b", date="2026-12-16T02:30:00+00:00")
            self.assertEqual(gw._added_at(src, "reports/old.md"), datetime(2026, 12, 16, 2, 0, tzinfo=UTC))
            self.assertEqual(gw._added_at(src, "reports/new.md"), datetime(2026, 12, 16, 2, 30, tzinfo=UTC))
            self.assertIsNone(gw._added_at(src, "reports/none.md"))
            sh = Path(td) / "sh"
            subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{src.as_posix()}", str(sh)], check=True,
                           capture_output=True)
            self.assertIsNone(gw._added_at(sh, "reports/old.md"))  # 경계 커밋 = 진짜 추가 시각 모름


if __name__ == "__main__":
    unittest.main()
