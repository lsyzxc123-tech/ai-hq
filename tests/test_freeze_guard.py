"""동결 파일 변경 차단(tools/freeze_guard.py) 시험 (네트워크 없음): python -m unittest tests.test_freeze_guard"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "tools"))
sys.path.insert(0, str(HQ / "dashboard"))
import discover  # noqa: E402
import freeze_guard as g  # noqa: E402
import freezes  # noqa: E402

TBL = {"items": [{"id": "x-hold", "name": "시험 동결", "files": ["hq_core/*.py", "tools/c2_host.py"]},
                 {"id": "no-files", "name": "파일 없음"}]}


class Pure(unittest.TestCase):
    def test_pattern_hits_including_subfolder(self):
        v = g.violations(TBL, ["hq_core/a.py", "hq_core/sub/b.py", "tools/c2_host.py", "docs/x.md", "hq_core/a.md"])
        self.assertEqual([x[0] for x in v], ["hq_core/a.py", "hq_core/sub/b.py", "tools/c2_host.py"])

    def test_no_table_or_no_files_passes(self):
        self.assertEqual(g.violations(None, ["hq_core/a.py"]), [])
        self.assertEqual(g.violations({"items": [{"id": "a"}]}, ["hq_core/a.py"]), [])


class Real(unittest.TestCase):
    def test_real_table_has_a1_and_a2_guard(self):
        items = {i["id"]: i for i in freezes.load()["items"]}
        self.assertEqual(items["a2-baseline"]["files"], list(discover.DET_FILES))  # 표와 감지 코드 목록이 어긋나면 안 됨
        # 12-20 대표 승인: 합본(queue·router·router_lab·c2_host)만 일시 해제, 나머지 hq_core 는 계속 차단
        hold = items["a1-c2-evidence-hold"]["files"]
        self.assertIn("hq_core/integrity.py", hold)
        for f in ("hq_core/queue.py", "hq_core/router.py", "hq_core/router_lab.py", "tools/c2_host.py"):
            self.assertNotIn(f, hold)

    def test_real_table_valid(self):
        self.assertEqual(freezes.check(freezes.load())[0], [])

    def test_bad_files_field_rejected(self):
        for bad in ([], "hq_core/*.py", ["/etc/x"], ["../x"], [""], [1]):
            t = freezes.load()
            t["items"][0]["files"] = bad
            self.assertTrue(freezes.check(t)[0], bad)


class GitFlow(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        self.git("init", "-q", "-b", "main")
        self.write("registry/freezes.json", json.dumps(TBL))
        self.write("hq_core/a.py", "1\n")
        self.write("docs/x.md", "1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")

    def git(self, *a):
        subprocess.run(["git", *a], cwd=self.d, env=self.env, check=True, capture_output=True)

    def write(self, rel, txt):
        p = Path(self.d) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt, encoding="utf-8")

    def run_guard(self, base="main"):
        r = subprocess.run([sys.executable, str(HQ / "tools" / "freeze_guard.py"), base, "HEAD"],
                           cwd=self.d, capture_output=True, text=True, env=self.env)
        return r.returncode, r.stdout

    def branch(self, files):
        self.git("checkout", "-qb", "pr")
        for k, v in files.items():
            self.write(k, v)
        self.git("add", "-A")
        self.git("commit", "-qm", "pr")

    def test_docs_only_passes(self):
        self.branch({"docs/x.md": "2\n"})
        self.assertEqual(self.run_guard()[0], 0)

    def test_frozen_change_blocked(self):
        self.branch({"hq_core/a.py": "2\n"})
        rc, out = self.run_guard()
        self.assertEqual(rc, 1)
        self.assertIn("hq_core/a.py", out)

    def test_new_and_deleted_frozen_blocked(self):
        self.branch({"hq_core/b.py": "1\n"})
        self.assertEqual(self.run_guard()[0], 1)

    def test_pr_cannot_lift_freeze_in_same_pr(self):
        self.branch({"hq_core/a.py": "2\n", "registry/freezes.json": json.dumps({"items": []})})
        self.assertEqual(self.run_guard()[0], 1)  # 판정은 기준 가지 표

    def test_lift_pr_alone_passes_then_change_allowed(self):
        self.branch({"registry/freezes.json": json.dumps({"items": []})})
        self.assertEqual(self.run_guard()[0], 0)
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", "pr")
        self.git("checkout", "-qb", "pr2")
        self.write("hq_core/a.py", "3\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "later")
        self.assertEqual(self.run_guard()[0], 0)

    def test_unknown_base_fails_closed(self):
        self.branch({"docs/x.md": "2\n"})
        self.assertEqual(self.run_guard("origin/없는가지")[0], 1)

    def test_base_without_table_passes(self):
        self.git("rm", "-q", "registry/freezes.json")
        self.git("commit", "-qm", "no table")
        self.branch({"hq_core/a.py": "2\n"})
        self.assertEqual(self.run_guard()[0], 0)


if __name__ == "__main__":
    unittest.main()
