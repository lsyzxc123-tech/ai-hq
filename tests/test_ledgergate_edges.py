"""머지 전 승인 원장 검사(ledgergate) 경계 시험 — 결함 삽입에서 살아남던 경로 고정 (시험만, 네트워크 없음: gh 호출은 가짜로 바꿈)."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
import ledgergate as lg  # noqa: E402

HEAD = "54b3617" + "0" * 33
LINE = '{"id": "D-1", "source_msg": "cmsg_x", "actor": "사용자", "subject": "ai-hq #228 54b3617", "ruling": "머지 승인"}'


def line(subject="ai-hq #228 54b3617", **kw):
    d = {"id": "D-1", "source_msg": "cmsg_x", "actor": "사용자(대표)", "subject": subject, "source_doc": "", "scope": "", "ruling": "머지 승인"}
    d.update(kw)
    return d


class Out:
    def __init__(self, code, text):
        self.returncode, self.stdout = code, text


class ShaPrefix(unittest.TestCase):
    def test_longer_ledger_sha_that_differs_after_seven_chars_blocks(self):
        rows = [line("ai-hq #228 54b3617999")]  # 앞 7자리는 같지만 그 뒤가 head 와 다름
        ok, msg = lg.ledger_gate("ai-hq", "228", HEAD, "A", rows)
        self.assertFalse(ok, msg)

    def test_longer_matching_prefix_passes(self):
        self.assertTrue(lg.ledger_gate("ai-hq", "228", HEAD, "S", [line("ai-hq #228 54b36170000")])[0])

    def test_six_char_sha_is_not_evidence(self):
        self.assertFalse(lg.ledger_gate("ai-hq", "228", HEAD, "A", [line("ai-hq #228 54b361")])[0])

    def test_head_uppercase_is_normalised(self):
        self.assertTrue(lg.ledger_gate("ai-hq", "228", HEAD.upper(), "A", [line()])[0])


class Inputs(unittest.TestCase):
    def test_grade_case_and_unknown_grade(self):
        self.assertTrue(lg.ledger_gate("ai-hq", "228", HEAD, "a", [line()])[0])
        self.assertFalse(lg.ledger_gate("ai-hq", "228", HEAD, "D", [line()])[0])
        self.assertFalse(lg.ledger_gate("ai-hq", "228", HEAD, None, [line()])[0])

    def test_b_and_c_skip_without_reading_ledger(self):
        with mock.patch.object(lg, "read_decisions", side_effect=AssertionError("읽으면 안 됨")):
            for g in ("B", "C"):
                self.assertTrue(lg.ledger_gate("ai-hq", "228", None, g)[0])

    def test_bad_repo_or_number_blocks(self):
        self.assertFalse(lg.ledger_gate("ai hq", "228", HEAD, "A", [line()])[0])
        self.assertFalse(lg.ledger_gate("ai-hq", "22a", HEAD, "A", [line()])[0])

    def test_non_dict_and_idless_rows_are_skipped(self):
        self.assertFalse(lg.ledger_gate("ai-hq", "228", HEAD, "A", ["x", 3, line(id="")])[0])

    def test_correction_list_voids_original(self):
        rows = [line(), {"id": "D-2", "correction_of": ["D-1", 5]}]
        self.assertFalse(lg.ledger_gate("ai-hq", "228", HEAD, "A", rows)[0])

    def test_sha_in_other_field_counts(self):
        self.assertTrue(lg.ledger_gate("ai-hq", "228", HEAD, "A", [line("ai-hq #228", scope="54b3617")])[0])


class ReadDecisions(unittest.TestCase):
    def test_gh_failure_returns_none_even_with_valid_stdout(self):
        with mock.patch.object(lg.subprocess, "run", return_value=Out(1, LINE)):
            self.assertIsNone(lg.read_decisions())
            self.assertFalse(lg.ledger_gate("ai-hq", "228", HEAD, "A")[0])

    def test_gh_success_is_parsed(self):
        with mock.patch.object(lg.subprocess, "run", return_value=Out(0, LINE + "\n\n")):
            self.assertEqual(len(lg.read_decisions()), 1)
            self.assertTrue(lg.ledger_gate("ai-hq", "228", HEAD, "A")[0])

    def test_gh_exception_returns_none(self):
        with mock.patch.object(lg.subprocess, "run", side_effect=OSError("없음")):
            self.assertIsNone(lg.read_decisions())

    def test_file_path_and_broken_line(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.jsonl"
            p.write_text(LINE + "\n", encoding="utf-8")
            self.assertEqual(len(lg.read_decisions(str(p))), 1)
            p.write_text(LINE + "\n{깨짐\n", encoding="utf-8")
            self.assertIsNone(lg.read_decisions(str(p)))
            self.assertIsNone(lg.read_decisions(str(Path(d) / "없음.jsonl")))


class Main(unittest.TestCase):
    def test_exit_codes(self):
        with mock.patch.object(lg, "read_decisions", return_value=[line()]):
            with self.assertRaises(SystemExit) as e, mock.patch("sys.stdout"):
                lg.main(["ai-hq", "228", "--head", HEAD, "--grade", "A"])
            self.assertEqual(e.exception.code, 0)
        with mock.patch.object(lg, "read_decisions", return_value=None):
            with self.assertRaises(SystemExit) as e, mock.patch("sys.stdout"):
                lg.main(["ai-hq", "228", "--head", HEAD, "--grade", "A"])
            self.assertEqual(e.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
