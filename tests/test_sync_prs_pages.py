"""sync.from_prs 쪽 넘김 시험 (GPT 12-15 점검 3번): 열린 PR 이 100개 너머로 밀려도 빠지지 않는다. 네트워크 없음."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import sync  # noqa: E402


def fake_gh(open_prs, closed_prs, fail=None):
    def run(cmd, **kw):
        a = {cmd[i + 1].split("=")[0]: cmd[i + 1].split("=", 1)[1] for i, x in enumerate(cmd) if x == "-f"}
        src = open_prs if a["state"] == "open" else closed_prs
        if fail == (a["state"], a["page"]):
            return subprocess.CompletedProcess(cmd, 1, "{}", "")
        page = int(a["page"])
        return subprocess.CompletedProcess(cmd, 0, json.dumps(src[(page - 1) * 100: page * 100]), "")
    return run


def pr(n, state="open", merged=None):
    return {"number": n, "title": f"t{n}", "state": state, "merged_at": merged, "draft": False}


class FromPrs(unittest.TestCase):
    def test_old_open_pr_beyond_first_100_is_kept(self):
        closed = [pr(1000 - i, "closed", f"2026-12-{(i % 28) + 1:02d}T00:00:00Z") for i in range(150)]
        old_open = [pr(5)]  # 번호가 작은(오래 열린) PR
        with mock.patch.object(sync.subprocess, "run", fake_gh(old_open, closed)):
            out = sync.from_prs("x-engine", 1)
        self.assertIn("PR #5 t5", out)
        self.assertIn("전체 150개", out)

    def test_open_pagination(self):
        opens = [pr(2000 - i) for i in range(130)]
        with mock.patch.object(sync.subprocess, "run", fake_gh(opens, [])):
            out = sync.from_prs("x-engine", 1)
        self.assertEqual(out.count("- [~]"), 130)

    def test_page_failure_returns_none_not_partial(self):
        opens = [pr(2000 - i) for i in range(130)]
        with mock.patch.object(sync.subprocess, "run", fake_gh(opens, [], fail=("open", "2"))):
            self.assertIsNone(sync.from_prs("x-engine", 1))

    def test_cap_marks_incomplete(self):
        closed = [pr(9000 - i, "closed", "2026-12-01T00:00:00Z") for i in range(600)]
        with mock.patch.object(sync.subprocess, "run", fake_gh([], closed)):
            out = sync.from_prs("x-engine", 1)
        self.assertIn("못 읽음", out)

    def test_small_repo_unchanged(self):
        with mock.patch.object(sync.subprocess, "run", fake_gh([pr(3)], [pr(2, "closed", "2026-12-10T00:00:00Z")])):
            out = sync.from_prs("x-engine", 1)
        self.assertIn("- [~] PR #3 t3", out)
        self.assertIn("- [x] PR #2 t2 (12-10 머지)", out)
        self.assertNotIn("전체", out)


if __name__ == "__main__":
    unittest.main()
