"""조직 명부 시험: python -m unittest discover -s tests   (ai-hq 폴더에서, 네트워크 없음)"""
import copy
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import registry  # noqa: E402
import sync  # noqa: E402

REAL = registry.load()


def reg():
    return copy.deepcopy(REAL)


def unit(uid, parent, **kw):
    u = {"id": uid, "name": kw.pop("name", uid), "type": kw.pop("type", "department"), "parent": parent,
         "status": kw.pop("status", "active"), "owner": "lsyzxc123-tech", "repos": kw.pop("repos", []),
         "tokens": kw.pop("tokens", [])}
    u.update(kw)
    return u


def errors(r):
    return registry.validate(r, HQ)[0]


class RealRegistry(unittest.TestCase):
    def test_valid(self):
        err, _ = registry.validate(REAL, HQ)
        self.assertEqual(err, [])

    def test_generated_docs_fresh(self):
        self.assertEqual(registry.check_docs(REAL, HQ), [])

    def test_every_roadmap_marker_is_registered(self):
        text = (HQ / "roadmap.md").read_text(encoding="utf-8")
        have = {(m.group(1), m.group(2)) for m in sync.AUTO.finditer(text)}
        want = {(r, p) for _, r, p in registry.roadmap_links(REAL)}
        self.assertEqual(have, want)

    def test_tree_is_complete_and_ordered(self):
        rows = registry.tree_rows(REAL)
        self.assertEqual(len(rows), len(REAL["units"]))
        self.assertEqual(rows[0]["id"], "hq")
        pos = {r["id"]: i for i, r in enumerate(rows)}
        for r in rows[1:]:
            self.assertLess(pos[r["parent"]], pos[r["id"]])
            self.assertEqual(r["depth"], rows[pos[r["parent"]]]["depth"] + 1)


class Rules(unittest.TestCase):
    def test_duplicate_id(self):
        r = reg()
        r["units"].append(unit("securities", "hq", name="다른 이름"))
        self.assertTrue(any("두 번" in e for e in errors(r)))

    def test_unknown_parent(self):
        r = reg()
        r["units"].append(unit("x", "nowhere"))
        self.assertTrue(any("명부에 없음" in e for e in errors(r)))

    def test_cycle(self):
        r = reg()
        r["units"] += [unit("a", "b"), unit("b", "a")]
        self.assertTrue(any("순환" in e for e in errors(r)))

    def test_self_parent_cycle(self):
        r = reg()
        r["units"].append(unit("self", "self"))
        self.assertTrue(any("순환" in e for e in errors(r)))

    def test_two_roots(self):
        r = reg()
        r["units"].append(unit("hq2", None, type="hq"))
        self.assertTrue(errors(r))

    def test_repo_owned_twice(self):
        r = reg()
        r["units"].append(unit("dup", "hq", repos=[{"name": "bid-brief", "kind": "사이트", "visibility": "public"}]))
        self.assertTrue(any("같이 소유" in e for e in errors(r)))

    def test_alias_collision(self):
        r = reg()
        r["units"].append(unit("x", "hq", aliases=["증권사"]))
        self.assertTrue(any("겹침" in e for e in errors(r)))

    def test_engine_must_be_public_with_private_core(self):
        r = reg()
        r["units"].append(unit("n", "hq", repos=[
            {"name": "n-core", "kind": "핵심", "visibility": "public", "pair": "n-engine"},
            {"name": "n-engine", "kind": "실행", "visibility": "private", "pair": "n-core"}]))
        e = errors(r)
        self.assertTrue(any("실행 저장소는 공개" in x for x in e))
        self.assertTrue(any("핵심은 비공개" in x for x in e))

    def test_pair_must_point_back(self):
        r = reg()
        r["units"].append(unit("n", "hq", repos=[
            {"name": "n-core", "kind": "핵심", "visibility": "private", "pair": "n-engine"},
            {"name": "n-engine", "kind": "실행", "visibility": "public", "pair": "bid-brief"}]))
        self.assertTrue(any("가리키지 않음" in e for e in errors(r)))

    def test_child_cannot_loosen_permission(self):
        r = reg()
        r["units"].append(unit("sec.loose", "securities", permissions={"real_trade": "자동"}))
        self.assertTrue(any("느슨" in e for e in errors(r)))

    def test_exception_allows_loosening_only_with_record(self):
        r = reg()
        r["units"].append(unit("loose", "hq", permissions={"merge": "자동"},
                               exceptions=[{"key": "merge", "value": "자동", "approved_by": "오너",
                                            "date": "2026-12-03", "source": "시험"}]))
        self.assertEqual(errors(r), [])
        r["units"][-1]["exceptions"][0].pop("approved_by")
        self.assertTrue(errors(r))

    def test_tightening_is_fine(self):
        r = reg()
        r["units"].append(unit("tight", "pta", permissions={"merge": "금지"}))
        self.assertEqual(errors(r), [])

    def test_child_budgets_cannot_exceed_parent(self):
        r = reg()
        r["units"] += [unit("c1", "securities", budget={"monthly_usd": 8}),
                       unit("c2", "securities", budget={"monthly_usd": 5})]
        self.assertTrue(any("한도 합" in e for e in errors(r)))

    def test_live_unit_under_archived_parent(self):
        r = reg()
        r["units"] += [unit("old", "hq", status="archived"), unit("kid", "old")]
        self.assertTrue(any("상위 old" in e for e in errors(r)))

    def test_token_repo_must_exist(self):
        r = reg()
        r["units"].append(unit("t", "hq", tokens=[{"name": "X", "secret_in": "nope", "use": "u", "expires": "2027-01-01"}]))
        self.assertTrue(any("명부에 없음" in e for e in errors(r)))

    def test_deep_nesting(self):
        r = reg()
        r["units"] += [unit("sec.chart.team", "securities.chart", type="team"),
                       unit("sec.chart.team.agent", "sec.chart.team", type="agent")]
        self.assertEqual(errors(r), [])
        rows = {x["id"]: x for x in registry.tree_rows(r)}
        self.assertEqual(rows["sec.chart.team.agent"]["depth"], 4)
        self.assertEqual(registry.top(r, "sec.chart.team.agent")["id"], "securities")
        self.assertEqual(registry.section(r, "sec.chart.team.agent"), "AI 증권사")
        self.assertEqual(registry.effective_permissions(r, "sec.chart.team.agent")["real_trade"], "금지")


class NewUnitFollows(unittest.TestCase):
    """새 부서를 명부에 한 항목 넣으면 저장소 목록·점검·로드맵이 코드 수정 없이 따라오는지."""

    def setUp(self):
        self.r = reg()
        self.r["units"].append(unit("newco", "hq", type="project", name="새 회사", roadmap_section="새 회사",
                                    role="시험용 새 부서", repos=[
            {"name": "newco", "kind": "핵심", "visibility": "private", "roadmap": "docs/로드맵.md", "pair": "newco-engine"},
            {"name": "newco-engine", "kind": "실행", "visibility": "public", "roadmap": "PR", "pair": "newco"}]))
        self.r["units"].append(unit("securities.newdesk", "securities", name="새 부서", repos=[
            {"name": "newdesk-engine", "kind": "실행", "visibility": "public", "roadmap": "PR", "pair": "newdesk"},
            {"name": "newdesk", "kind": "핵심", "visibility": "private", "roadmap": None, "pair": "newdesk-engine"}]))

    def test_valid(self):
        self.assertEqual(errors(self.r), [])

    def test_repo_lists(self):
        names = [x["name"] for x in registry.repos(self.r)]
        for n in ("newco", "newco-engine", "newdesk", "newdesk-engine"):
            self.assertIn(n, names)
        proj = {x["name"]: x["project"] for x in registry.repos(self.r)}
        self.assertEqual(proj["newdesk-engine"], "AI 증권사")

    def test_roadmap_sections_created(self):
        text = (HQ / "roadmap.md").read_text(encoding="utf-8")
        log = []
        out = sync.ensure_sections(text, self.r, log)
        self.assertIn("<!-- 자동 시작: newco docs/로드맵.md -->", out)
        self.assertIn("<!-- 자동 시작: newco-engine PR -->", out)
        self.assertIn("<!-- 자동 시작: newdesk-engine PR -->", out)
        # 새 칸은 '## 일정' 앞, 증권사 부서는 증권사 칸 안
        self.assertLess(out.index("\n## 새 회사\n"), out.index("\n## 일정\n"))
        sec = out[out.index("## AI 증권사"):out.index("## 모멘텀 봇")]
        self.assertIn("newdesk-engine PR", sec)
        # 두 번 돌려도 그대로 (멱등)
        self.assertEqual(sync.ensure_sections(out, self.r, []), out)
        # 원래 줄은 그대로 남음
        for line in text.splitlines():
            self.assertIn(line, out.splitlines())

    def test_leak_config_follows(self):
        import leakcheck
        old = registry.load
        registry.load = lambda *a: self.r
        try:
            cfg = leakcheck.config()
        finally:
            registry.load = old
        self.assertIn("newco", cfg["private"])
        self.assertIn("newco-engine", cfg["known"])
        self.assertIn("allow", cfg)


if __name__ == "__main__":
    unittest.main()


class CostLedgerTest(unittest.TestCase):
    def test_pta_ledger_declared_and_read_from_registry(self):
        import registry as R
        reg = R.load()
        ledgers = [r for r in R.repos(reg) if r.get("cost_ledger")]
        self.assertTrue(ledgers)
        for r in ledgers:
            for c in registry.cost_sources(r):
                self.assertTrue(c["path"])

    def test_sqlite_ledger_missing_is_empty(self):
        import build
        self.assertEqual(build.sqlite_ledger("/nonexistent", "b", "p"), ([], {}, False))  # 못 읽음 = 0원이 아니라 못 읽음 표시


class CostSourcesTest(unittest.TestCase):
    def test_csv_and_tokens_sources(self):
        import tempfile
        import build
        with tempfile.TemporaryDirectory() as d:
            c = Path(d) / "a.csv"
            c.write_text("date,cost_usd\n2026-11-01,0.5\n2026-11-02,bad\n2026-11-03,\n", encoding="utf-8")
            self.assertEqual(list(build.csv_ledger(c, {"kind": "csv", "when": "date", "usd": "cost_usd"})),
                             [("2026-11-01", 0.5), ("2026-11-02", None), ("2026-11-03", None)])  # 잘못된·빈 금액 = 모름 (0원 아님)
            t = Path(d) / "t.csv"
            t.write_text("timestamp_utc,model,input_tokens,output_tokens\n2026-11-01T00:00,claude-haiku-5-5,1000000,1000000\n", encoding="utf-8")
            self.assertEqual(list(build.csv_ledger(t, {"kind": "tokens", "when": "timestamp_utc"})),
                             [("2026-11-01T00:00", 0.1 + 0.5)])
            self.assertEqual(list(build.csv_ledger(Path(d) / "none.csv", {"kind": "csv", "when": "a", "usd": "b"})), [])

    def test_sources_normalized_and_validated(self):
        import copy
        reg = copy.deepcopy(registry.load())
        self.assertTrue(all(registry.cost_sources(r) for r in registry.repos(reg) if r["name"] in ("chart-ai", "earnings-ai", "ai-securities", "price-tag-atlas")))
        for u in registry.units(reg):
            for r in u.get("repos") or []:
                if r["name"] == "chart-ai":
                    r["cost_ledger"] = {"kind": "csv", "path": "../x.csv", "when": "d", "usd": "u"}
        err, _ = registry.validate(reg)
        self.assertTrue(any("cost_ledger" in e for e in err))


class ModelPricesTest(unittest.TestCase):
    def test_prices_from_registry_match_previous_values(self):
        import build
        self.assertEqual(build.PRICE, {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0),
                                       "claude-opus-5-5": (4.0, 20.0)})

    def test_cache_columns_priced_by_multipliers(self):
        import build, tempfile, pathlib
        f = pathlib.Path(tempfile.mkdtemp()) / "l.csv"
        f.write_text("ts,model,input_tokens,output_tokens,cw,cr\n"
                     "2026-12-05,claude-opus-5-5,1000,0,2000,10000\n"
                     "2026-12-05,claude-haiku-5-5,1000,0,2000,10000\n")
        src = {"kind": "tokens", "when": "ts", "cache_write": "cw", "cache_read": "cr"}
        a, b = [u for _, u in build.csv_ledger(f, src)]
        self.assertAlmostEqual(a, (1000 + 2500 + 500) * 4.0 / 1e6)
        self.assertAlmostEqual(b, (1000 + 2500 + 1000) * 0.10 / 1e6)

    def test_bad_price_is_error(self):
        import copy
        reg = copy.deepcopy(registry.load())
        reg["model_prices"]["claude-haiku-5-5"] = {"input": -1, "output": "x"}
        err, _ = registry.validate(reg)
        self.assertTrue(any("model_prices" in e for e in err))
