"""시크릿 이전 점검 시험: python -m unittest discover -s tests"""
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import envcheck  # noqa: E402


def make(files):
    d = Path(tempfile.mkdtemp())
    w = d / ".github" / "workflows"
    w.mkdir(parents=True)
    for n, t in files.items():
        (w / n).write_text(t, encoding="utf-8")
    return d


MAIN_OK = "on:\n  workflow_dispatch:\njobs:\n  a:\n    environment: main-only\n    runs-on: x\n    steps:\n      - run: echo ${{ secrets.KEY_A }}\n"
MAIN_BAD = MAIN_OK.replace("    environment: main-only\n", "")
PR_READ = "on:\n  pull_request:\njobs:\n  t:\n    runs-on: x\n    steps:\n      - run: echo ${{ secrets.READ_ONLY }} ${{ secrets.GITHUB_TOKEN }}\n"
TOKS = [{"name": "KEY_A", "secret_in": "r"}, {"name": "READ_ONLY", "secret_in": "r", "scope": "repo"}]


class Env(unittest.TestCase):
    def test_workflow_scan(self):
        miss, prs, used = envcheck.scan_workflows(make({"a.yml": MAIN_OK, "b.yml": PR_READ}))
        self.assertEqual(miss, [])
        self.assertEqual(prs, {"READ_ONLY"})
        self.assertEqual(used, {"KEY_A", "READ_ONLY"})

    def test_missing_environment(self):
        miss, _, _ = envcheck.scan_workflows(make({"a.yml": MAIN_BAD}))
        self.assertEqual(miss, ["a.yml:a"])

    def test_green_yellow_red(self):
        miss, prs, used = envcheck.scan_workflows(make({"a.yml": MAIN_OK, "b.yml": PR_READ}))
        self.assertEqual(envcheck.judge("r", TOKS, miss, prs, used)["level"], "노랑")  # 옮김 확인 전
        moved = [dict(TOKS[0], env_moved="2026-12-05"), TOKS[1]]
        self.assertEqual(envcheck.judge("r", moved, miss, prs, used)["level"], "초록")
        miss2, prs2, used2 = envcheck.scan_workflows(make({"a.yml": MAIN_BAD}))
        self.assertEqual(envcheck.judge("r", moved, miss2, prs2, used2)["level"], "빨강")

    def test_pr_job_with_unlisted_secret_is_red(self):
        miss, prs, used = envcheck.scan_workflows(make({"b.yml": PR_READ}))
        j = envcheck.judge("r", [{"name": "READ_ONLY", "secret_in": "r"}], miss, prs, used)  # scope 가 repo 가 아님
        self.assertEqual(j["level"], "빨강")

    def test_secrets_inherit_counts(self):
        d = make({"c.yml": "on: push\njobs:\n  x:\n    uses: o/r/.github/workflows/w.yml@v1\n    secrets: inherit\n"})
        miss, _, _ = envcheck.scan_workflows(d)
        self.assertEqual(miss, ["c.yml:x"])

    def test_todo_rows(self):
        res = [{"repos": [{"repo": "r", "level": "빨강", "note": "n", "unmoved": []},
                          {"repo": "s", "level": "노랑", "note": "n", "unmoved": ["K"]},
                          {"repo": "t", "level": "초록", "note": "", "unmoved": []}], "missed": []}]
        rows = envcheck.todo(res)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["rank"], "0")
        self.assertTrue(rows[1]["link"].endswith("/s/settings/environments"))


if __name__ == "__main__":
    unittest.main()
