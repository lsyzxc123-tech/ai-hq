import tempfile
import unittest
from pathlib import Path

from dashboard import engine_copies as E


def _mk(root, repo, rel, text):
    p = Path(root) / repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


class EngineCopies(unittest.TestCase):
    def test_same_is_clean_and_diff_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            for r in E.ENGINES:
                _mk(d, r, "corecfg.py", "x")
            self.assertEqual(E.compare(Path(d)), [])
            _mk(d, "swing-lab-engine", "corecfg.py", "y")
            got = E.compare(Path(d))
            self.assertEqual([g["file"] for g in got], ["corecfg.py"])

    def test_missing_repo_is_skipped_not_diff(self):
        with tempfile.TemporaryDirectory() as d:
            _mk(d, "chart-ai-engine", "corecfg.py", "x")
            self.assertEqual(E.compare(Path(d)), [])

    def test_missing_file_in_one_repo_is_diff(self):
        with tempfile.TemporaryDirectory() as d:
            _mk(d, "chart-ai-engine", "tools/gate.py", "g")
            (Path(d) / "swing-lab-engine").mkdir()
            self.assertEqual([g["file"] for g in E.compare(Path(d))], ["tools/gate.py"])


if __name__ == "__main__":
    unittest.main()
