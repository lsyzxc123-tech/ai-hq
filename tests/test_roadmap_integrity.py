"""로드맵 정합성: 진행률 계산 회귀, 종료 프로젝트, 일정 상태, 지표 구분, 어긋남 점검(읽기만).
네트워크 없음. python -m unittest tests.test_roadmap_integrity"""
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HQ / "dashboard"))
import roadmap  # noqa: E402

TODAY = date(2026, 12, 10)
SRC = """# 제목
- 마지막 갱신: **2026-12-10 09:00 KST** (시험)

## 가
- 저장소: a
- 고비: 12-19 판정

### 1. 하나
- [x] a1
- [x] a2
- [ ] a3

### 2. 둘
- [~] b1
- [ ] b2 (12-01)

## 나
- 저장소: b
- 상태: 종료 (2026-12-08) 저장소 삭제
- 고비: 없음 (종료)

### 1. 끝난 일
- [x] c1
- [ ] c2

## 일정
| 날짜 | 프로젝트 | 일 | 누가 | 상태 |
|---|---|---|---|---|
| 12-08 | 가 | 지난 일 | Claude | |
| 12-09 뒤 | 가 | 시작 가능 | 자동 | |
| 12-05 | 가 | 접은 일 | 너 | 보류 |
| 12-20 | 가 | 앞 일 | 너 | |
| 지금 | 가 | 바로 | 너 | |

## 지표
| 프로젝트 | 항목 | 값 | 목표 | 출처 |
|---|---|---|---|---|
| 가 | x | 1 | 2 | 문서 |
"""


def stages(tmp, gates, stg=None, updated="2026-12-09"):
    p = Path(tmp) / "stages.json"
    p.write_text(json.dumps({"updated": updated, "stages": stg or [{"id": "P1", "state": "done"}, {"id": "P2", "state": "active"}], "gates": gates}), encoding="utf-8")
    return p


class Progress(unittest.TestCase):
    """기존 진행률 계산(항목 수 비율)이 그대로인지 — 종료 처리를 넣어도 활성 프로젝트 값은 안 바뀐다."""

    def test_phase_and_project_pct_unchanged(self):
        p = roadmap.parse(SRC)[0]
        self.assertEqual([x["pct"] for x in p["phases"]], [67, 0])
        self.assertEqual((p["done"], p["total"], p["pct"]), (2, 5, 34))  # 단계 평균 (67+0)/2
        self.assertTrue(p["phases"][1]["current"] is False or p["phases"][0]["current"] is False)

    def test_current_phase_rule_unchanged(self):
        p = roadmap.parse(SRC)[0]
        self.assertTrue(next(x for x in p["phases"] if x["current"])["order"] == 2)  # [~] 가 있는 첫 단계

    def test_real_roadmap_active_numbers_match_checklist_counts(self):
        text = (HQ / "roadmap.md").read_text(encoding="utf-8")
        for p in roadmap.parse(text):
            self.assertEqual(p["done"], sum(x["done"] for x in p["phases"]))
            self.assertEqual(p["pct"], round(sum(x["pct"] for x in p["phases"]) / len(p["phases"])))


class Closed(unittest.TestCase):
    def test_closed_excluded_by_default_included_on_request(self):
        self.assertEqual([p["name"] for p in roadmap.parse(SRC)], ["가"])
        allp = roadmap.parse(SRC, closed=True)
        self.assertEqual([p["name"] for p in allp], ["가", "나"])
        self.assertTrue(allp[1]["closed"] and "저장소 삭제" in allp[1]["closed_note"])
        self.assertNotIn("나", {r["project"] for r in roadmap.rows(SRC)})  # 대시보드 자료에서도 빠짐

    def test_average_excludes_closed_and_summary_says_so(self):
        with tempfile.TemporaryDirectory() as t:
            out = roadmap.rewrite(SRC.replace("## 일정", "<!-- 요약 시작 -->\n<!-- 요약 끝 -->\n\n## 일정"), stages(t, []))
        head = out.split("<!-- 요약 끝 -->")[0]
        self.assertIn("활성 프로젝트 1개 평균", head)
        self.assertIn("종료(평균에서 제외, 기록 보존): 나", head)
        # 종료 프로젝트의 단계 진행 줄은 그대로 써 둔다 (기록 보존)
        self.assertRegex(out, r"### 1\. 끝난 일\n> 진행: .*50% \(1/2\)")

    def test_rewrite_idempotent(self):
        with tempfile.TemporaryDirectory() as t:
            sp = stages(t, [])
            once = roadmap.rewrite(SRC.replace("## 일정", "<!-- 요약 시작 -->\n<!-- 요약 끝 -->\n\n## 일정"), sp)
            self.assertEqual(roadmap.rewrite(once, sp), once)

    def test_real_roadmap_bidbrief_closed_and_preserved(self):
        text = (HQ / "roadmap.md").read_text(encoding="utf-8")
        names = [p["name"] for p in roadmap.parse(text)]
        self.assertNotIn("공고브리프", names)
        bid = next(p for p in roadmap.parse(text, closed=True) if p["name"] == "공고브리프")
        self.assertTrue(bid["closed"])
        self.assertEqual((bid["done"], bid["total"]), (4, 6))  # 기록 그대로 (항목·완료 수 안 바뀜)
        self.assertIn("2026-12-08", bid["closed_note"])


class Dates(unittest.TestCase):
    def test_states(self):
        by = {r["what"].split("] ")[-1]: r for r in roadmap.dates(SRC, TODAY)}
        self.assertEqual(by["지난 일"]["state"], "기한 초과")
        self.assertTrue(by["지난 일"]["what"].startswith("[기한 초과] "))  # 화면에서 보임
        self.assertEqual(by["시작 가능"]["state"], "예정")  # '뒤' 는 마감이 아님
        self.assertEqual(by["접은 일"]["state"], "보류")
        self.assertEqual(by["앞 일"]["state"], "예정")
        self.assertEqual(by["바로"]["state"], "예정")

    def test_overdue_never_becomes_done_automatically(self):
        self.assertNotIn("완료", {r["state"] for r in roadmap.dates(SRC, TODAY)})

    def test_old_four_column_table_still_reads(self):
        old = "## 일정\n| 날짜 | 프로젝트 | 일 | 누가 |\n|---|---|---|---|\n| 12-20 | 가 | 앞 일 | 너 |\n"
        self.assertEqual(roadmap.dates(old, TODAY)[0]["state"], "예정")


class Review(unittest.TestCase):
    def test_year_wrap_range(self):
        self.assertEqual(roadmap.last_date("12-28~01-03", date(2027, 1, 5)), date(2027, 1, 3))

    def test_done_visible_and_unknown_state_flagged(self):
        t = "## 일정\n| 날짜 | 프로젝트 | 일 | 누가 | 상태 |\n|---|---|---|---|---|\n| 12-20 | 가 | 끝 | 너 | 완료 |\n| 12-20 | 가 | 오타 | 너 | 진행 |\n"
        self.assertTrue(roadmap.dates(t, TODAY)[0]["what"].startswith("[완료] "))
        self.assertTrue(any("알 수 없는 값" in m for _, m in roadmap.audit(t, TODAY, stages_path="/x")))

    def test_closed_exact_match(self):
        t = "## 가\n- 상태: 종료 예정\n### 1. a\n- [x] a\n"
        self.assertEqual(len(roadmap.parse(t)), 1)


class Indicators(unittest.TestCase):
    def test_real_verified_counts_only_real_pass(self):
        g = [{"id": "a", "status": "open", "kind": "blocker", "evidence": [{"level": "synthetic", "result": "PASS"}]},
             {"id": "b", "status": "closed", "kind": "verify", "evidence": [{"level": "real", "result": "PASS"}]},
             {"id": "c", "status": "open", "kind": "verify", "evidence": [{"level": "real", "result": "PASS"}, {"level": "real", "result": "NOT_RUN"}]},
             {"id": "d", "status": "open", "kind": "approval", "evidence": []}]
        with tempfile.TemporaryDirectory() as t:
            i = roadmap.stage_indicators(stages(t, g))
        self.assertEqual((i["real"], i["gates"], i["blocker"], i["verify"], i["approval"]), (1, 4, 1, 1, 1))

    def test_unknown_when_unreadable(self):
        self.assertIsNone(roadmap.stage_indicators("/nonexistent/stages.json"))
        out = roadmap.summary([], [], None)
        self.assertIn("UNKNOWN", out)
        self.assertNotIn("0/0", out)

    def test_matches_brief_metric_on_real_stages(self):
        import brief
        i = roadmap.stage_indicators()
        stg = json.loads((HQ / "registry" / "stages.json").read_text(encoding="utf-8"))
        m = brief.panel_metrics(datetime(2026, 12, 10, tzinfo=timezone.utc), {}, stg, {"status": "ok"}, [], {"status": "ok"}, {"status": "ok"}, [], None, {}, {})
        v = next(r for r in m["rows"] if r["id"] == "real_verified")
        self.assertEqual(v["value"], [i["real"], i["gates"]])  # 같은 규칙, 따로 계산한 두 값이 일치

    def test_summary_shows_real_rate_not_checklist_rate(self):
        with tempfile.TemporaryDirectory() as t:
            out = roadmap.summary(roadmap.parse(SRC), [], roadmap.stage_indicators(stages(t, [])))
        self.assertIn("체크리스트 완료율", out)
        self.assertIn("실제 운영 검증률: 관문 0/0", out)
        self.assertIn("작업량·운영 검증률 아님", out)


class Audit(unittest.TestCase):
    def kinds(self, text=SRC, **kw):
        return roadmap.audit(text, TODAY, **kw)

    def test_finds_overdue_and_does_not_mutate(self):
        before = SRC
        with tempfile.TemporaryDirectory() as t:
            sp = stages(t, [])
            found = roadmap.audit(SRC, TODAY, stages_path=sp)
            self.assertEqual(before, SRC)
            self.assertEqual(json.loads(sp.read_text())["stages"][0]["state"], "done")  # stages.json 안 건드림
        self.assertTrue(any(k == "기한 초과" and "지난 일" in m for k, m in found))
        self.assertTrue(any(k == "확인 필요" and "b2" in m for k, m in found))  # 날짜 지난 미완료
        self.assertFalse(any("앞 일" in m or "접은 일" in m for _, m in found))

    def test_done_stage_with_open_blocker(self):
        g = [{"id": "G1", "stage": "P1", "status": "open", "kind": "blocker", "evidence": []}]
        with tempfile.TemporaryDirectory() as t:
            found = roadmap.audit(SRC, TODAY, stages_path=stages(t, g))
        self.assertTrue(any(k == "불일치" and "P1" in m for k, m in found))

    def test_registry_vs_roadmap_closed_mismatch(self):
        reg = {"units": [{"id": "x", "status": "archived", "roadmap_section": "가"}, {"id": "y", "status": "active", "roadmap_section": "나"}]}
        with tempfile.TemporaryDirectory() as t:
            found = roadmap.audit(SRC, TODAY, reg=reg, stages_path=stages(t, []))
        msgs = [m for k, m in found if k == "불일치"]
        self.assertTrue(any("x" in m and "활성" in m for m in msgs))
        self.assertTrue(any("y" in m for m in msgs))

    def test_unreadable_sources_are_unknown_not_clean(self):
        found = roadmap.audit("# 빈 문서", TODAY, stages_path="/nonexistent.json")
        self.assertTrue(any(k == "UNKNOWN" for k, _ in found))

    def test_real_repo_has_no_registry_mismatch(self):
        import registry
        found = roadmap.audit((HQ / "roadmap.md").read_text(encoding="utf-8"), TODAY, reg=registry.load())
        self.assertFalse([m for k, m in found if "명부" in m and k == "불일치"])


if __name__ == "__main__":
    unittest.main()
