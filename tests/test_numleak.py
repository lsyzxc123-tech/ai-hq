"""숫자 유출 점검 시험: python -m unittest discover -s tests   (네트워크 없음, 가짜 값만 씀)"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import numleak as N  # noqa: E402

FAKE_BIG = "987654.32"      # 가짜 잔고 모양
FAKE_PAIR = ("fake_limit_pct", "7.7")


def git(d, *a):
    subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True)


class NumLeak(unittest.TestCase):
    def setUp(self):
        self.pairs = {f"{FAKE_PAIR[0]}={N.canon(FAKE_PAIR[1])}": "money"}
        self.bigs = {N.canon(FAKE_BIG): "money"}

    def test_canon_and_sig(self):
        self.assertEqual(N.canon("1,000.0"), "1000")
        self.assertEqual(N.canon("0.50"), "0.5")
        self.assertEqual(N.sig("12345.67"), 7)
        self.assertEqual(N.sig("20000000"), 1)      # 둥근 수는 큰 숫자가 아님
        self.assertFalse(N.is_big(N.canon("100000")))

    def test_pair_needs_same_key_and_value(self):
        self.assertTrue(N.hits_in_line('{"fake_limit_pct": 7.70}', self.pairs, self.bigs))
        self.assertFalse(N.hits_in_line('{"fake_limit_pct": 7.5}', self.pairs, self.bigs))   # 값이 다름
        self.assertFalse(N.hits_in_line('{"other_pct": 7.7}', self.pairs, self.bigs))        # 키가 다름

    def test_tuple_assignment_pairs(self):
        # 여러 이름 대입도 이름·값이 같은 짝이면 잡는다 (위험 R8)
        self.assertTrue(N.hits_in_line("OTHER, FAKE_LIMIT_PCT = 3, 7.70   # 메모", self.pairs, self.bigs))
        self.assertTrue(N.hits_in_line("A, FAKE_LIMIT_PCT = (1, 7.7)", self.pairs, self.bigs))
        self.assertFalse(N.hits_in_line("OTHER, FAKE_LIMIT_PCT = 3, 7.5", self.pairs, self.bigs))   # 값이 다름
        self.assertFalse(N.hits_in_line("A, B = 1, 2, 3", self.pairs, self.bigs))                   # 개수가 안 맞음
        self.assertEqual(N.tuple_pairs("X, Y = 10_000, 0.5"), [("X", "10000"), ("Y", "0.5")])

    def test_pending_rests_only_until_date_and_same_content(self):
        # 확인된 위험·조치 대기: 만료일 전 + 내용 지문 같을 때만 쉼. 만료·내용 변경이면 다시 경보 (사용자 2026-12-09)
        f = {"repo": "r", "path": "a.py", "kind": "k", "where": "지금 파일", "digest": "d1"}
        p = [{"key": N.key_of(f), "digest": "d1", "until": "2026-12-19"}]
        self.assertEqual(N.pending_state(f, p, "2026-12-19")[0], "대기")
        self.assertEqual(N.pending_state(f, p, "2026-12-20")[0], "")            # 만료 → 경보
        self.assertIn("만료", N.pending_state(f, p, "2026-12-20")[1])
        g = dict(f, digest="d2")
        self.assertEqual(N.pending_state(g, p, "2026-12-10")[0], "")            # 내용 바뀜 → 경보
        h = dict(f, path="b.py")
        self.assertEqual(N.pending_state(h, p, "2026-12-10"), ("", ""))         # 다른 곳(새 위반) → 경보

    def test_big_number_anywhere_but_not_dates(self):
        self.assertEqual(N.hits_in_line("equity = 987,654.32  # 메모", self.pairs, self.bigs), [("big", "money")])
        self.assertFalse(N.hits_in_line("date 2026-12-03 20261203", self.pairs, self.bigs))

    def test_tree_and_history_and_no_value_in_result(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            git(d, "init", "-q")
            git(d, "config", "user.email", "t@example.invalid")
            git(d, "config", "user.name", "t")
            (d / "a.py").write_text(f"X = {FAKE_BIG}\n", encoding="utf-8")
            git(d, "add", "-A")
            git(d, "commit", "-qm", "c1")
            (d / "a.py").write_text("X = 1\n", encoding="utf-8")       # 지금 파일에선 지움
            git(d, "commit", "-qam", "c2")
            now = N.scan_tree("r", d, self.pairs, self.bigs)
            old = N.scan_history("r", d, self.pairs, self.bigs)
            self.assertEqual(now, [])                                    # 지금은 깨끗
            self.assertEqual(len(old), 1)                                # 기록에는 남음
            self.assertEqual(old[0]["level"], "빨강")
            self.assertNotIn(FAKE_BIG, repr(old))                        # 결과에 값이 없음
            self.assertNotIn("ctx", old[0])                              # 줄 내용도 기본은 없음

    def test_alert_lines_hide_values_and_respect_seen(self):
        found = [{"repo": "r", "path": "a.py", "kind": N.KIND["big"], "where": "지금 파일", "count": 2,
                  "level": "빨강", "allowed": ""},
                 {"repo": "r", "path": "b.py", "kind": N.KIND["pair"], "where": "지금 파일", "count": 1,
                  "level": "노랑", "allowed": "허용"}]
        orig = (N.collect, N.load_seen)
        orig_pending = N.load_pending
        try:
            N.collect = lambda history=False: (found, 1, 1, ["x"], [], ["r"])
            N.load_seen = lambda: set()
            lines = N.alert_lines()
            self.assertEqual(len(lines), 1)               # 허용된 건 빠짐
            self.assertIn("a.py", lines[0])
            N.load_seen = lambda: {N.key_of(found[0])}
            self.assertEqual(N.alert_lines(), [])         # 알고 있음 목록에 있으면 조용
            N.load_seen = lambda: set()
            found[0]["digest"] = "d1"
            future = "2999-12-31"
            N.load_pending = lambda: [{"key": N.key_of(found[0]), "digest": "d1", "until": future}]
            self.assertEqual(N.alert_lines(), [])         # 조치 대기(만료 전·내용 같음)면 반복 경보 쉼
            found[0]["digest"] = "d2"
            self.assertIn("내용이 바뀜", N.alert_lines()[0])  # 내용이 바뀌면 다시 경보
            N.load_pending = lambda: [{"key": N.key_of(found[0]), "digest": "d2", "until": "2000-01-01"}]
            self.assertIn("만료", N.alert_lines()[0])       # 만료되면 다시 경보
            N.collect = lambda history=False: (None, 0, 0, [], ["x"], [])
            self.assertIsNone(N.alert_lines())            # 비공개를 못 읽으면 None
        finally:
            N.collect, N.load_seen = orig
            N.load_pending = orig_pending


if __name__ == "__main__":
    unittest.main()
