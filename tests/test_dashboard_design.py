"""디자인 시스템 v1 불변 조건 (dashboard/page.html)."""
import re
import unittest
from pathlib import Path

PAGE = (Path(__file__).resolve().parents[1] / "dashboard" / "page.html").read_text(encoding="utf-8")


class DesignSystem(unittest.TestCase):
    def test_dark_tokens_scoped_to_dashboard(self):
        self.assertIn(".hq{color-scheme:dark;", PAGE)
        self.assertIn("--font-anthropic-serif:var(--ds-font)", PAGE)

    def test_every_overview_draw_is_registered(self):
        start = PAGE.index("data-view='summary'")
        summary = PAGE[start:PAGE.index("data-view='orders'")]
        for name in re.findall(r"data-draw='(\w+)'", summary):
            self.assertRegex(PAGE, r"(hq|dash\.draw)\('" + name + "'", name)

    def test_overview_cards_carry_provenance(self):
        for name in ("urgent", "phases", "autonomy", "matrix", "chatEntry"):
            body = PAGE[PAGE.index("hq('" + name + "'"):]
            body = body[:body.index("\n});")]
            self.assertIn("prov(", body, name)

    def test_unknown_is_never_drawn_as_zero_or_ok(self):
        self.assertIn("'기록 없음', '이번 달 비용 기록 파일이 없음 (0원이라는 뜻 아님)'", PAGE)
        self.assertIn("정상으로 보지 않음", PAGE)

    def test_status_red_not_a_category_color(self):
        line = re.search(r"const LINES = \[([^\]]+)\]", PAGE).group(1).lower()
        self.assertNotIn("#ff6b6b", line)
        self.assertNotIn("#e6261f", line)

    def test_no_secret_or_token_names_in_page(self):
        self.assertNotRegex(PAGE, r"(?i)ghp_|github_pat_|HQ_DECISION_TOKEN")


class SharedTokens(unittest.TestCase):
    """design/tokens.json 하나를 대시보드와 콘솔이 같이 쓴다."""

    def setUp(self):
        import json
        self.tokens = json.loads((Path(__file__).resolve().parents[1] / "design" / "tokens.json").read_text(encoding="utf-8"))

    def test_page_matches_tokens(self):
        block = PAGE[PAGE.index(".hq{color-scheme:dark;"):]
        block = block[:block.index("}")]
        for name, value in self.tokens["color"].items():
            self.assertIn(f"--ds-{name}:{value}", block, name)
        self.assertIn("const LINES = [" + ", ".join(f"'{c}'" for c in self.tokens["categorical"]) + "]", PAGE)

    def test_console_page_uses_tokens(self):
        from hq_core.console import Console, design_tokens
        self.assertEqual(design_tokens()["color"]["accent"], self.tokens["color"]["accent"])
        snap = {"as_of": 0, "snapshot": "x", "viewer": "v", "scope": "hq", "banners": [], "audit_ok": True,
                "policy_version": 1, "jobs": [], "budgets": [], "resources": [], "pending": []}
        page = Console.render_page(snap, 0)
        for value in self.tokens["color"].values():
            self.assertIn(value, page)
        self.assertNotIn("#ddd", page)


class StatusSeven(unittest.TestCase):
    """상태 7종 표시 (12-12): 판정 값은 그대로, 보여 주는 이름만 7종. 색·기호·글자를 같이 쓴다."""
    CODES = ("PASS", "FAIL", "HOLD", "RUNNING", "UNKNOWN", "NOT_RUN", "APPROVAL_REQUIRED")

    def block(self):
        return PAGE[PAGE.index("const ST7 = {"):PAGE.index("const st7Code")]

    def test_seven_codes_with_symbol_and_words(self):
        b = self.block()
        for c in self.CODES:
            self.assertRegex(b, c + r": \['[^']+', '[^']+', '[^']+'\]", c)
            self.assertIn(".hq-st7." + c, PAGE, c)

    def test_every_existing_value_is_mapped(self):
        b = self.block()
        for v in ("'초록'", "'노랑'", "'빨강'", "'막힘'", "'모름'", "'정상'", "'오래됨'", "'보고 없음'", "'대기'", "'처리 중'", "'완료'", "'승인 필요'", "'취소'",
                  "COMPLETED", "RUNNING", "RECEIVED", "QUEUED", "AWAITING_APPROVAL", "BLOCKED", "FAILED", "CANCELLED",
                  "done", "active", "blocked", "todo", "paused", "quarantined", "idea", "archived", "'좋음'", "'주의'", "'나쁨'"):
            self.assertIn(v, b, v)

    def test_unmapped_falls_back_to_unknown_not_pass(self):
        self.assertIn("|| 'UNKNOWN';", PAGE[PAGE.index("const st7Code"):][:120])

    def test_original_value_kept_in_title(self):
        self.assertIn("' · 원래 표시: ' + raw", PAGE)

    def test_status_views_use_badge(self):
        for name in ("runLamps", "projStatus", "ledgerList", "phases", "autonomy", "matrix", "orgTree", "chatEntry"):
            body = PAGE[PAGE.index("hq('" + name + "'"):]
            body = body[:body.index("\n});")]
            self.assertIn("st7(", body, name)


class CostUnknownShown(unittest.TestCase):
    """비용 미확인 (12-12): 못 읽은 장부를 0원처럼 보이지 않게. 합계 계산(cost_total)은 그대로."""

    def test_reads_cost_unknown_dataset(self):
        self.assertIn("dash.data('cost_unknown')", PAGE)
        self.assertIn("unreadable_ledgers", PAGE)

    def test_kpi_matrix_bars_show_gap(self):
        for name in ("dsKpis", "matrix", "bars"):
            body = PAGE[PAGE.index("hq('" + name + "'"):]
            body = body[:body.index("\n});")]
            self.assertIn("costUnk()", body, name)
        self.assertIn("0원이 아님", PAGE)

    def test_unreadable_gap_data_is_not_an_empty_list(self):
        # 미확인 자료를 못 읽으면(없음·오류) [] 가 아니라 null → '미확인 자료 못 읽음'으로 표시, 완전한 집계처럼 그리지 않음
        body = PAGE[PAGE.index("const costGaps = "):][:300]
        self.assertIn("if (d.status !== 'ok' || !Array.isArray(d.data)) return null;", body)
        self.assertIn("미확인 자료 못 읽음 — 합계가 전부인지 모름", PAGE)
        self.assertIn("any: gaps == null ||", PAGE)

    def test_old_unknown_record_count_still_shown(self):
        # 기존 unknownCost()(장부 안 '비용 모름' 기록 수) 정보가 미확인 요약에 남는다
        body = PAGE[PAGE.index("const costUnk = "):][:700]
        self.assertIn("unknownCost()", body)
        self.assertIn("'비용 모름 ' + uc + '건'", body)

    def test_over_limit_stays_bad_even_with_unknown(self):
        # 확인된 비용만으로 한도를 넘으면 미확인 여부와 관계없이 위험(bad) 먼저
        self.assertIn("cell(lim > 0 && sum > lim ? 'bad' : unk || gOwn.length || miss ? 'warn' : 'ok'", PAGE)

    def test_total_calc_unchanged(self):
        self.assertIn("return Math.round(costs.filter((r) => r.month === m).reduce((s, r) => s + Number(r.cost_usd), 0) * 100) / 100;", PAGE)


if __name__ == "__main__":
    unittest.main()
