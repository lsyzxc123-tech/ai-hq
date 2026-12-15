"""편입 ↔ 명부·성숙도(#318)·자원 계획(#317)·라우터 lab(#316) 연결 합성 시험.
고정 HEAD 작업 트리가 필요하다: ONBOARD_PINNED_ROOT=<경로> (없으면 건너뜀). 만드는 법·정확한 SHA 요구는 tools/onboard_pinned_env.sh 머리말
"""
import copy
import json
import os
import sys
import time
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import onboard as O  # noqa: E402
import onboard_link as L  # noqa: E402
import registry as R  # noqa: E402

ROOT = os.environ.get("ONBOARD_PINNED_ROOT")
MODS = L.load_pinned(ROOT) if ROOT else {}
NEED = all(k in MODS for k in ("maturity", "planner", "router_lab"))
REAL = R.load()
FS = frozenset


def vr(name, vis="private", **kw):
    return {"name": name, "visibility": vis, **kw}


RES = [
    {"id": "calc", "kind": "deterministic", "caps": ["text"], "quality": 5, "max_risk": 3, "data_max": 2, "cost_per_call": 0,
     "calls_left": 100, "calls_per_window": 100, "approved": True, "reset_at": 10**9},
    {"id": "sub", "kind": "subscription", "caps": ["text"], "quality": 3, "max_risk": 2, "data_max": 1, "cost_per_call": 0,
     "calls_left": 100, "calls_per_window": 100, "approved": True, "reset_at": 10**9},
    {"id": "api", "kind": "api", "caps": ["text"], "quality": 5, "max_risk": 3, "data_max": 1, "cost_per_call": 20_000,
     "calls_left": 100, "calls_per_window": 100, "approved": True, "reset_at": 10**9},
]


def tks():
    return {"t": MODS["router_lab"].TaskKind("t", FS({"text"}), False, 1)}


def base_cfg():
    return json.loads((Path(ROOT) / "registry" / "maturity.json").read_text(encoding="utf-8"))


def new_reg(n=1, status="quarantined", budget=0):
    reg = copy.deepcopy(REAL)
    repos = []
    for i in range(n):
        repos += [vr(f"sim-link{i:03d}", description="stock" if i % 4 == 0 else ""), vr(f"sim-link{i:03d}-engine", "public")]
    rep = O.run(reg, repos)
    cur = reg
    for c in O.detect(reg, repos)["candidates"]:
        u = O.draft_unit(cur, c, O.classify(cur, c))
        u["status"], u["budget"] = status, {"monthly_usd": budget}
        cur = O.register(cur, u)
    return cur, [x["unit_id"] for x in rep["reports"]]


@unittest.skipUnless(NEED, "ONBOARD_PINNED_ROOT 없음 — 건너뜀")
class Link(unittest.TestCase):
    def test_caps_from_registry_fill_every_unit(self):
        reg, ids = new_reg(2)
        caps = L.caps_from_registry(reg)
        self.assertTrue(all(i in caps for i in ids))
        self.assertEqual({caps[i] for i in ids}, {0})
        self.assertEqual(len(caps), len(R.units(reg)) - 1)

    def test_quarantined_unit_consistent_everywhere(self):
        reg, ids = new_reg(1)
        r = L.link_report(reg, MODS, ids[0], base_cfg(), RES, tks())
        self.assertTrue(r["ok"], r["checks"])
        self.assertEqual(r["verdict"], "INSUFFICIENT_EVIDENCE")
        self.assertTrue(all(i["status"] == "DENIED" for i in r["plan"]))

    def test_planner_alone_has_no_status_gate_but_link_adds_it(self):
        """통합에서 발견: planner 는 부서 상태를 모른다. 접착 층이 막지 않으면 격리 부서 업무가 무료 자원에서 돈다."""
        reg, ids = new_reg(1)
        t = {"id": "x", "project": ids[0], "kind": "t", "caps": ["text"], "quality": 1, "risk": 1, "sensitivity": 0, "calls": 1, "value": 10}
        raw = MODS["planner"].plan([t], RES, MODS["planner"].budget_state(0), unit_caps=L.caps_from_registry(reg))
        self.assertEqual(raw["items"][0]["status"], "RUN")  # 날것: 돈다 (구멍)
        gated = L.plan_for(reg, MODS, [t], RES)
        self.assertEqual(gated["items"][0]["status"], "DENIED")

    def test_missing_cap_row_would_be_unlimited_without_registry_caps(self):
        """한도 행이 없으면 상한 없음(G3). 명부 한도를 넘기면 유료 업무가 막힌다 (운영 중이어도 한도 0)."""
        reg, ids = new_reg(1, status="active", budget=0)
        t = {"id": "p", "project": ids[0], "kind": "t", "caps": ["text"], "quality": 4, "risk": 1, "sensitivity": 0, "calls": 1, "value": 50,
             "essential": True}
        res = [r for r in RES if r["cost_per_call"] > 0]
        none_cap = MODS["planner"].plan([t], res, MODS["planner"].budget_state(0))
        self.assertEqual(none_cap["items"][0]["status"], "RUN")  # 날것: 한도 없이 유료 실행 계획
        capped = L.plan_for(reg, MODS, [t], res)
        self.assertEqual(capped["items"][0]["status"], "DENIED")

    def test_funded_active_unit_gets_paid_route_only_within_cap(self):
        reg, ids = new_reg(1, status="active", budget=1)
        self.assertGreater(L.caps_from_registry(reg)[ids[0]], 0)
        rt = {"kind": "t", "difficulty": 1, "risk": 1, "quality": 4, "sensitivity": 0}
        order = L.route_for(reg, MODS, ids[0], MODS["router_lab"].Book(), L._lab_res(MODS, RES), tks(), rt)
        self.assertIn("api", [r.id for r in order])
        reg0, ids0 = new_reg(1, status="active", budget=0)
        order0 = L.route_for(reg0, MODS, ids0[0], MODS["router_lab"].Book(), L._lab_res(MODS, RES), tks(), rt)
        self.assertNotIn("api", [r.id for r in order0])

    def test_maturity_claim_blocked_and_archive_verdict(self):
        reg, ids = new_reg(1)
        res, row = L.maturity_for(reg, MODS, ids[0], base_cfg())
        ok, why = MODS["maturity"].claim_check(res, ids[0], "SYNTHETIC_PASS")
        self.assertFalse(ok, why)
        out, _ = O.retire(reg, ids[0])
        _, row2 = L.maturity_for(out, MODS, ids[0], base_cfg())
        self.assertEqual(row2["verdict"], "ARCHIVED")

    def test_retired_unit_cannot_run_or_spend(self):
        reg, ids = new_reg(1, status="active", budget=1)
        out, _ = O.retire(reg, ids[0])
        self.assertEqual(L.caps_from_registry(out)[ids[0]], 0)
        r = L.link_report(out, MODS, ids[0], base_cfg(), RES, tks())
        self.assertTrue(r["ok"], r["checks"])

    def test_unit_gate_matches_contract(self):
        reg, ids = new_reg(1)
        self.assertFalse(L.unit_gate(reg, ids[0])[0])
        for st, want in (("idea", False), ("paused", False), ("active", True), ("suspended", False), ("archived", False)):
            R.by_id(reg)[ids[0]]["status"] = st
            self.assertEqual(L.unit_gate(reg, ids[0])[0], want, st)
        self.assertFalse(L.unit_gate(reg, "no.such")[0])

    def test_defect_injection_caught(self):
        """결함: 격리 부서에 예산을 줬는데 성숙도·권한은 그대로 → 편입 검사(G3)와 연결 점검이 각각 잡는다."""
        reg, ids = new_reg(1)
        R.by_id(reg)[ids[0]]["budget"]["monthly_usd"] = 50
        self.assertTrue(any("G3" in w for w in O.check_unit(reg, ids[0])))
        caps = L.caps_from_registry(reg)
        self.assertEqual(caps[ids[0]], 50 * L.MICRO)
        t = {"id": "q", "project": ids[0], "kind": "t", "caps": ["text"], "quality": 4, "risk": 1, "sensitivity": 0, "calls": 1, "value": 50}
        self.assertEqual(L.plan_for(reg, MODS, [t], RES)["items"][0]["status"], "DENIED")  # 권한 없음은 한도가 있어도 막힘


@unittest.skipUnless(NEED, "ONBOARD_PINNED_ROOT 없음 — 건너뜀")
class Hundred(unittest.TestCase):
    def test_100_projects_register_to_archive(self):
        t0 = time.time()
        reg, ids = new_reg(100)
        self.assertEqual(len(ids), 100)
        cfg = base_cfg()
        # 등록 직후: 명부 검사·연결 점검
        self.assertEqual(R.validate(reg)[0], [])
        bad = []
        for uid in ids:
            r = L.link_report(reg, MODS, uid, cfg, RES, tks())
            if not r["ok"]:
                bad.append((uid, r["checks"]))
        self.assertEqual(bad, [])
        # 합계 한도 0, 새 토큰 0
        caps = L.caps_from_registry(reg)
        self.assertEqual(sum(caps[i] for i in ids), 0)
        # 보관까지
        cur = reg
        for uid in ids:
            cur, todo = O.retire(cur, uid)
        self.assertEqual(R.validate(cur)[0], [])
        by = R.by_id(cur)
        self.assertTrue(all(by[i]["status"] == "archived" and not by[i]["tokens"] for i in ids))
        self.assertTrue(all(not r.get("read", True) for i in ids for r in by[i]["repos"]))
        self.assertTrue(all(O.check_unit(cur, i) == [] for i in ids))
        # 이력 보존(삭제 없음) + 대시보드 단계 표
        self.assertTrue(all(i in by for i in ids))
        stages = {r["id"]: r["stage"] for r in O.stage_rows(cur)}
        self.assertTrue(all(stages[i] == O.STAGE["archived"] for i in ids))
        # 원래 부서는 그대로
        for u in R.units(REAL):
            self.assertEqual(by[u["id"]]["status"], u["status"])
        self.assertLess(time.time() - t0, 300)


if __name__ == "__main__":
    unittest.main()
