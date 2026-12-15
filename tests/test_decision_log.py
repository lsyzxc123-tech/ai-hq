"""결정 장부 읽기 목록(decision_log) + 화면·게시 연결 시험. 합성 자료만, 네트워크·운영 보관함 없음.
python -m unittest tests.test_decision_log"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import decision_log  # noqa: E402
import orders  # noqa: E402
import publish  # noqa: E402

PAGE = (HQ / "dashboard" / "page.html").read_text(encoding="utf-8")


def line(i, at, **kw):
    return json.dumps({"id": i, "at": at, "subject": "주제 " + i, "ruling": "결정", "scope": "범위 비공개", "excluded": "제외 비공개",
                       "source_doc": "원문 출처 비공개", "cost_usd": "0", **kw}, ensure_ascii=False)


class Load(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, *lines):
        (self.d / "2026-12.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_missing_dir_is_none_not_empty(self):
        self.assertIsNone(decision_log.load(self.d / "none"))
        self.assertIsNone(decision_log.load(self.d))  # 폴더는 있는데 장부 파일 0개

    def test_newest_first_and_bad_lines_counted(self):
        self.write(line("D-1", "2026-12-01T00:00:00Z"), "깨진줄", "[1]", json.dumps({"id": 5}), line("D-2", "2026-12-05T00:00:00Z"))
        r = decision_log.load(self.d)
        self.assertEqual([x["id"] for x in r["rows"]], ["D-2", "D-1"])
        self.assertEqual((r["total"], r["skipped"], r["latest_at"]), (2, 3, "2026-12-05T00:00:00Z"))

    def test_correction_marks_old_row_and_handles_all_shapes(self):
        self.write(line("D-1", "2026-12-01T00:00:00Z", correction_of="None"), line("D-2", "2026-12-02T00:00:00Z", correction_of=["D-1"]),
                   line("D-3", "2026-12-03T00:00:00Z", correction_of="D-2"), line("D-4", "2026-12-04T00:00:00Z", correction_of=None))
        r = {x["id"]: x for x in decision_log.load(self.d)["rows"]}
        self.assertEqual(r["D-1"]["corrected_by"], ["D-2"])
        self.assertEqual(r["D-2"]["corrected_by"], ["D-3"])
        self.assertEqual(r["D-3"]["corrects"], ["D-2"])
        self.assertEqual(r["D-4"]["corrects"], [])

    def test_deeply_nested_line_is_skipped_not_fatal(self):
        """GPT 독립 검토 12-15: 깊게 중첩된 JSON 줄이 RecursionError 로 게시 전체를 멈추던 문제"""
        self.write("[" * 100000 + "]" * 100000, line("D-1", "2026-12-01T00:00:00Z"))
        r = decision_log.load(self.d)
        self.assertEqual((r["total"], r["skipped"]), (1, 1))

    def test_only_summary_fields_leave_the_module(self):
        self.write(line("D-1", "2026-12-01T00:00:00Z"))
        blob = json.dumps(decision_log.load(self.d), ensure_ascii=False)
        for secret in ("범위 비공개", "제외 비공개", "원문 출처 비공개"):
            self.assertNotIn(secret, blob)

    def test_long_text_is_clipped_and_rows_capped(self):
        self.write(*[line("D-%03d" % i, "2026-12-01T00:%02d:00Z" % (i % 60), subject="가" * 500) for i in range(60)])
        r = decision_log.load(self.d)
        self.assertEqual(len(r["rows"]), decision_log.MAX_ROWS)
        self.assertEqual(r["total"], 60)
        self.assertLessEqual(len(r["rows"][0]["subject"]), 90)

    def test_publish_uses_it_and_failure_gives_none(self):
        self.write(line("D-1", "2026-12-01T00:00:00Z"))
        with mock.patch.object(orders, "INBOX", self.d.parent / "nope"), mock.patch("decision_log.load", return_value=None):
            self.assertIsNone(publish.decision_log_rows())
        with mock.patch("decision_log.load", side_effect=OSError("x")):
            self.assertIsNone(publish.decision_log_rows())
        with mock.patch("decision_log.load", return_value={"rows": [], "total": 0, "skipped": 0, "latest_at": ""}):
            self.assertEqual(len(publish.decision_log_rows()), 1)


class Page(unittest.TestCase):
    def test_card_and_draws_once(self):
        for k in ("id='decisionLog'", "data-draw='decisionLog'", "data-draw='decisionLogNote'", "hq('decisionLog'", "hq('decisionLogNote'"):
            self.assertEqual(PAGE.count(k), 1, k)

    def test_read_only_and_not_an_approval(self):
        block = PAGE.split("// ---- 결정 기록")[1].split("// ---- 활동 타임라인")[0]
        for bad in ("fetch(", "XMLHttpRequest", "sendOrder", "mk('button'", "onclick", "api.github.com"):
            self.assertNotIn(bad, block)
        self.assertIn("승인·실행의 근거가 아님", PAGE.split("id='decisionLog'")[1][:400])

    def test_missing_data_is_not_shown_as_zero(self):
        self.assertIn("미수집", PAGE.split("hq('decisionLog',")[1][:500])


if __name__ == "__main__":
    unittest.main()
