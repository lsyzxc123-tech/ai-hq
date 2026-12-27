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
        if "a2-baseline" in items:               # A2 고정이 끝나면 표에서 빠짐 (registry/a2_freeze.json active=false)
            self.assertEqual(items["a2-baseline"]["files"], list(discover.DET_FILES))  # 표와 감지 코드 목록이 어긋나면 안 됨
        hold = items["a1-c2-evidence-hold"]
        if "files" in hold:                      # 보류 중: 고정 파일 둘 다 막혀 있어야 함 (12-20 합본 머지 뒤 전체 복원)
            self.assertIn("hq_core/*.py", hold["files"])
            self.assertIn("tools/c2_host.py", hold["files"])
        else:                                    # 12-22 임시 풀림: 이유와 복원 약속이 항목에 적혀 있어야 함
            self.assertIn("12-22", hold["note"])
            self.assertIn("복원", hold["note"])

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

    def test_tag_named_like_base_is_not_used(self):
        self.branch({"hq_core/a.py": "2\n"})
        self.git("tag", "origin/main", "pr")
        self.git("update-ref", "refs/remotes/origin/main", "main")
        self.assertEqual(self.run_guard("origin/main")[0], 1)

    def test_unicode_name_in_frozen_folder_blocked(self):
        self.branch({"hq_core/\uc815\ucc45.py": "1\n"})
        self.assertEqual(self.run_guard()[0], 1)

    def test_unknown_base_fails_closed(self):
        self.branch({"docs/x.md": "2\n"})
        self.assertEqual(self.run_guard("origin/없는가지")[0], 1)

    def test_base_without_table_passes(self):
        self.git("rm", "-q", "registry/freezes.json")
        self.git("commit", "-qm", "no table")
        self.branch({"hq_core/a.py": "2\n"})
        self.assertEqual(self.run_guard()[0], 0)


class Shadows(unittest.TestCase):
    """n2 12-20 우회 검토: 가리는 파일·이름 모양·장치 자신."""

    def test_shadow_files_and_case_variants_hit(self):
        files = ["hq_core/__pycache__/a.cpython-312.pyc", "hq_core/a.cpython-312-x86_64-linux-gnu.so", "hq_core/a.pyd",
                 "HQ_CORE/a.py", "Tools/c2_host.py", "hq_core/\uc815\ucc45.py", 'hq_core/q"x.py', "docs/a.pyc", "lib/a.so"]
        hit = [v[0] for v in g.violations(TBL, files)]
        self.assertEqual(hit, files[:7])

    def test_guard_files_blocked_only_together_with_frozen(self):
        self.assertEqual(g.violations(TBL, ["tools/freeze_guard.py", ".github/workflows/hq-tests.yml", "docs/x.md"]), [])
        hit = [v[0] for v in g.violations(TBL, ["tools/freeze_guard.py", ".github/workflows/hq-tests.yml", "hq_core/a.py"])]
        self.assertEqual(sorted(hit), [".github/workflows/hq-tests.yml", "hq_core/a.py", "tools/freeze_guard.py"])

    def test_odd_table_shapes_raise(self):
        for bad in ([1, 2], {"items": "x"}, {"items": [1]}, {"items": [{"id": "a", "files": "hq_core/*.py"}]}):
            with self.assertRaises(RuntimeError):
                g.violations(bad, ["hq_core/a.py"])


class NoCommittedBinaries(unittest.TestCase):
    def test_no_compiled_python_in_repo(self):
        r = subprocess.run(["git", "-c", "core.quotePath=false", "ls-files", "-z"], cwd=HQ, capture_output=True, text=True)
        if r.returncode != 0:
            self.skipTest("git 저장소 아님")
        bad = [f for f in r.stdout.split("\0") if f and (f.lower().endswith((".pyc", ".pyo", ".so", ".pyd")) or "/__pycache__/" in "/" + f)]
        self.assertEqual(bad, [])   # 커밋된 .pyc·.so 는 같은 이름의 .py 를 가릴 수 있다


if __name__ == "__main__":
    unittest.main()
