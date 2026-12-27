"""동결 현황 통합표 시험 (네트워크 없음): python -m unittest tests.test_freezes"""
import copy
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))
import freezes  # noqa: E402

TBL = freezes.load()


class Real(unittest.TestCase):
    def test_real_table_passes(self):
        err, _ = freezes.check(TBL)
        self.assertEqual(err, [])

    def test_five_sources_present(self):
        ids = {x["id"] for x in TBL["items"]}
        # a2-baseline 은 고정이 켜진 동안만 (아래 test_a2_table_follows_freeze). r7-gate-watch 는 날짜가 지나 12-28 표에서 뺌
        for need in ("securities-review-freeze", "a1-c2-evidence-hold", "revenue-ban"):
            self.assertIn(need, ids)

    def test_memory_sources_never_checked(self):
        for x in TBL["items"]:
            if x["source_repo"] in freezes.NO_FILE:
                self.assertEqual(x["verified_by"], "unchecked")

    def test_det_files_untouched_by_this_work(self):
        import discover
        import json
        fz = json.loads((HQ / "registry" / "a2_freeze.json").read_text(encoding="utf-8"))
        if not fz["active"]:
            self.skipTest("A2 고정 꺼짐")
        self.assertEqual(discover.det_hash(), fz["det_hash"])

    def test_a2_table_follows_freeze(self):
        import json
        fz = json.loads((HQ / "registry" / "a2_freeze.json").read_text(encoding="utf-8"))
        ids = {x["id"] for x in TBL["items"]}
        self.assertEqual("a2-baseline" in ids, bool(fz["active"]))  # 켜져 있으면 표에 있고, 꺼지면 표에서 빠짐


class Breaks(unittest.TestCase):
    def mut(self, i, **kw):
        t = copy.deepcopy(TBL)
        for x in t["items"]:
            if x["id"] == i:
                x.update(kw)
        return freezes.check(t)[0]

    def test_a2_date_mismatch(self):
        # 실제 표에는 고정이 꺼지면 a2-baseline 이 없으므로, 켜진 상태·꺼진 상태를 합성 자료로 확인
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "registry").mkdir()
            fzp = root / "registry" / "a2_freeze.json"
            fzp.write_text(json.dumps({"active": True, "attempt_start": "2026-12-09T00:00:00Z"}), encoding="utf-8")
            ok = [{"id": "a2-baseline", "since": "2026-12-09", "until": "2026-12-21"}]
            bad = [{"id": "a2-baseline", "since": "2026-12-08", "until": "2026-12-21"}]
            self.assertEqual(freezes._check_a2(ok, root), [])
            self.assertTrue(freezes._check_a2(bad, root))
            self.assertTrue(freezes._check_a2([], root))     # 켜져 있는데 표에 없음
            fzp.write_text(json.dumps({"active": False}), encoding="utf-8")
            self.assertEqual(freezes._check_a2([], root), [])  # 꺼졌고 표에도 없음 = 정상
            self.assertTrue(freezes._check_a2(ok, root))     # 꺼졌는데 표에 남음

    def test_numleak_pending_requires_table_item(self):
        # numleak-pending 항목은 12-23 종료. 대기 줄이 다시 생기면 동결표 항목도 같이 있어야 한다.
        import tempfile, json as _j, shutil
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "dashboard").mkdir()
            f = root / "dashboard" / "numleak_pending.json"
            f.write_text(_j.dumps({"items": []}), encoding="utf-8")
            self.assertEqual(freezes._check_numleak([], root), [])
            f.write_text(_j.dumps({"items": [{"until": "2026-12-30"}]}), encoding="utf-8")
            self.assertTrue(freezes._check_numleak([], root))
            it = {"id": "numleak-pending", "until": "2026-12-30"}
            self.assertEqual(freezes._check_numleak([it], root), [])
            self.assertTrue(freezes._check_numleak([dict(it, until="2026-12-31")], root))

    def test_bad_date_format(self):
        self.assertTrue(self.mut("revenue-ban", until="2027/11/25"))
        self.assertTrue(self.mut("revenue-ban", until="2027-13-40"))

    def test_until_before_since(self):
        self.assertTrue(self.mut("revenue-ban", until="2026-01-01"))

    def test_missing_source_file(self):
        self.assertTrue(self.mut("revenue-ban", source_path="rules/없는파일.md"))

    def test_source_lacks_date(self):
        self.assertTrue(self.mut("revenue-ban", until="2027-11-26"))

    def test_memory_cannot_be_checked(self):
        # 실제 표에 대화 지시 원본 항목이 없어진 뒤(12-28)에도 규칙은 그대로: 파일이 아닌 원본은 checked 로 못 적음
        self.assertTrue(self.mut("momentum-hold", source_repo="project-memory", source_path="대화 지시", verified_by="checked"))
        self.assertEqual(self.mut("momentum-hold", source_repo="project-memory", source_path="대화 지시", verified_by="unchecked"), [])

    def test_extra_or_missing_key(self):
        self.assertTrue(self.mut("revenue-ban", 추가="x"))
        t = copy.deepcopy(TBL)
        del t["items"][0]["note"]
        self.assertTrue(freezes.check(t)[0])

    def test_optional_prs_field(self):
        self.assertFalse(self.mut("revenue-ban", prs=["ai-securities-engine#23"]))
        self.assertTrue(self.mut("revenue-ban", prs=["잘못"]))
        self.assertTrue(self.mut("revenue-ban", prs="ai-hq#1"))

    def test_duplicate_id(self):
        t = copy.deepcopy(TBL)
        t["items"][1]["id"] = t["items"][0]["id"]
        self.assertTrue(freezes.check(t)[0])

    def test_no_pct_or_money_in_public_text(self):  # 공개 저장소: 한도·수치성 글자 방지
        for x in TBL["items"]:
            for k in ("scope", "release_condition", "note"):
                self.assertNotIn("$", x[k])
                self.assertNotIn("%", x[k])

    def test_sibling_source_checked(self):  # CI 에는 형제 저장소가 없어서 가짜 폴더로 대조 경로를 시험
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for x in TBL["items"]:
                if x["source_repo"] != "ai-hq" and x["source_repo"] not in freezes.NO_FILE:  # 형제 저장소 원본 전부
                    p = Path(d) / x["source_repo"] / x["source_path"]
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(f"기간 {x['until']} 까지", encoding="utf-8")
            self.assertEqual(freezes.check(TBL, siblings=d), ([], []))
            sec = Path(d) / "ai-securities" / ".claude/rules/compliance.md"
            sec.write_text("기간 2026-12-18 까지 112-19", encoding="utf-8")
            err, _ = freezes.check(TBL, siblings=d)
            self.assertTrue(any("securities-review-freeze" in e for e in err))


if __name__ == "__main__":
    unittest.main()
