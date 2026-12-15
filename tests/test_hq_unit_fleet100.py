"""과제 6: 가상 100개 이상 프로젝트 — 명부 상속·어댑터·Hub 연결·장애 격리·등록·종료 (합성, 실제 편입 0) (Claude, 2026-12-15)."""
import copy
import sys
import time
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
import registry  # noqa: E402

from hq_core.router import COOLDOWN_MS  # noqa: E402
from hq_core.connect import FAULT_LIMIT, links_digest, plan_links, unit_key  # noqa: E402
from hq_unit import conformance, contract as C, mock  # noqa: E402
from hq_unit.inherit import adapter_in, effective_budget_micro, effective_status  # noqa: E402
from hq_unit.status_probe import KIND, status_handler  # noqa: E402

from test_hq_connect import HubBase  # noqa: E402
from test_hq_router import PERIOD  # noqa: E402

NOW = 1_800_000_000_000
REAL = registry.load()
LINE = "2026-12-15 20:10 KST | %s | 한 일: 점검 | 남은 일: 없음 | 막힌 점: 없음 | 비용: $0"


def row(uid, parent, typ, status="active", **kw):
    r = dict(id=uid, name=uid.upper(), type=typ, parent=parent, aliases=[], role="가상", capabilities=["가상"], status=status,
             owner="virtual", policies=[], permissions={}, budget={"monthly_usd": None}, threads=[], repos=[], tokens=[],
             claude_project="모름")
    r.update(kw)
    return r


def virtual_registry(companies=4, depts=6, projects=4):
    """hq + companies*(1 + depts*(1 + projects)) 부서. 상태는 규칙적으로 섞되 비활성 아래는 전부 비활성(명부 검사 통과)."""
    hq = copy.deepcopy(registry.by_id(REAL)["hq"])
    hq["repos"], hq["tokens"] = [], []
    units, n = [hq], 0
    for c in range(companies):
        cs = "paused" if c == 3 else "active"
        units.append(row("vc%d" % c, "hq", "company", cs, permissions={"real_trade": "금지"} if c == 0 else {},
                         budget={"monthly_usd": 10}))
        for d in range(depts):
            ds = cs if cs != "active" else ("archived" if (c, d) == (1, 5) else "active")
            units.append(row("vc%d.d%d" % (c, d), "vc%d" % c, "department", ds,
                             budget={"monthly_usd": 2 if d == 1 else None}))
            for p in range(projects):
                n += 1
                ps = ds if ds != "active" else ("paused" if n % 11 == 0 else "idea" if n % 17 == 0 else "active")
                units.append(row("vc%d.d%d.p%d" % (c, d, p), "vc%d.d%d" % (c, d), "project", ps))
    reg = dict(REAL)
    reg["units"] = units
    return reg


class VirtualRegistry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reg = virtual_registry()
        cls.units = [u for u in registry.units(cls.reg) if u["id"] != "hq"]

    def test_size_and_registry_validator_passes(self):
        self.assertGreaterEqual(len(self.units), 100)
        err, _ = registry.validate(self.reg)
        self.assertEqual(err, [])
        self.assertEqual(len({unit_key(u["id"]) for u in self.units}), len(self.units))

    def test_permission_inheritance_to_every_descendant_and_no_loosening(self):
        for u in self.units:
            perm = registry.effective_permissions(self.reg, u["id"])
            if u["id"].startswith("vc0"):
                self.assertEqual(perm["real_trade"], "금지", u["id"])
            else:
                self.assertEqual(perm["real_trade"], "승인 후", u["id"])
        loose = copy.deepcopy(self.reg)
        next(u for u in loose["units"] if u["id"] == "vc0.d2.p1")["permissions"] = {"real_trade": "승인 후"}
        err, _ = registry.validate(loose)
        self.assertTrue(any("vc0.d2.p1" in e for e in err), err)  # 예외 근거 없이는 거부

    def test_budget_inherits_from_nearest_ancestor(self):
        self.assertEqual(effective_budget_micro(self.reg, "vc0.d0.p0"), 10_000_000)
        self.assertEqual(effective_budget_micro(self.reg, "vc0.d1.p0"), 2_000_000)
        self.assertEqual(effective_budget_micro(self.reg, "vc0.d1"), 2_000_000)

    def test_status_is_the_whole_chain(self):
        self.assertEqual(effective_status(self.reg, "vc0.d0.p0"), "active")
        self.assertTrue(effective_status(self.reg, "vc3.d0.p0").startswith("paused"))
        slipped = copy.deepcopy(self.reg)  # 검사를 못 거친 행: 부모는 보관인데 자식은 active
        next(u for u in slipped["units"] if u["id"] == "vc0.d0")["status"] = "archived"
        next(u for u in slipped["units"] if u["id"] == "vc0.d0.p0")["status"] = "active"
        self.assertEqual(effective_status(slipped, "vc0.d0.p0"), "ancestor_archived:vc0.d0")
        r = adapter_in(slipped, "vc0.d0.p0", mock.handlers(), lambda: NOW).execute(
            C.make_task("a1", unit_key("vc0.d0.p0"), "status", NOW))
        self.assertEqual(r["reason"], "unit_not_active")  # 어댑터가 닫아 둠 (fail closed)

    def test_every_unit_polled_through_its_own_adapter(self):
        lines = {u["id"]: [LINE % u["id"]] for u in self.units}
        res = {}
        for u in self.units:
            a = adapter_in(self.reg, u["id"], {KIND: status_handler(u["id"], "repo-x", lambda uid: lines[uid], lambda: NOW)},
                           lambda: NOW)
            res[u["id"]] = a.execute(C.make_task("p1", unit_key(u["id"]), KIND, NOW, order_id="poll", flow_task="status"))
        for u in self.units:
            ok = effective_status(self.reg, u["id"]) == "active"
            self.assertEqual(res[u["id"]]["status"], "done" if ok else "refused", u["id"])
        done = sum(r["status"] == "done" for r in res.values())
        self.assertTrue(0 < done < len(self.units))

    def test_all_effective_active_units_pass_the_20_checks(self):
        n = 0
        for u in self.units:
            if effective_status(self.reg, u["id"]) != "active":
                continue
            n += 1
            uk = unit_key(u["id"])
            bad = conformance.run(lambda frozen=None, link=lambda: "connected", u=u: adapter_in(
                self.reg, u["id"], mock.handlers(), lambda: NOW, frozen=frozen, link=link), uk, NOW)
            self.assertEqual(bad, [], u["id"])
        self.assertGreaterEqual(n, 60)


class HubHundred(HubBase):
    """Hub 에 가상 부서 110개를 명부로 연결 → 장애 격리 → 새 부서 등록 → 종료. (합성: 실제 저장소·계정 없음)"""
    N = 110

    def ids(self, a, b):
        return ["v%03d" % i for i in range(a, b)]

    def register(self, ids):
        for uid in ids:
            key = uid.encode().ljust(32, b"k")
            req = "ai-" + uid
            self.keys[req] = key
            self.q._keys[req] = key
            self.admin("principal", id=req, kind="ai", unit=uid)
            self.admin("grant", principal=req, unit=uid, action="research", max_cost=10_000)
            self.admin("budget", unit=uid, period=PERIOD, cap=100_000)
            self.admin("data_floor", unit=uid, action="research", sensitivity=0, risk=1)

    def fail_jobs(self, unit, requester, n):
        for i in range(n):
            self.req_unit(unit, "f%s%d" % (unit, i), requester)
            c = self.q.claim(self.w)
            self.assertIsNotNone(c, i)
            self.q.act(c, "fail", cost=0)
        self.wait(COOLDOWN_MS + 1_000)  # 자원 회로 차단(Phase 3)은 부서 격리와 별개

    def plan(self, rows, version):
        return self.link(rows, version=version)

    def test_register_isolate_retire_110(self):
        t0 = time.time()
        ids = self.ids(0, self.N)
        self.register(ids)
        rows = [{"id": u, "status": "active"} for u in ids] + [{"id": "securities", "status": "active"}]
        plan = self.plan(rows, "v1")
        self.assertEqual(len([p for p in plan if p["unit"] in ids]), self.N)
        self.assertTrue(all(self.state(u) == "connected" for u in ids))
        self.assertEqual(plan_links(rows, self.q.links()), [])  # 같은 명부 다시 = 변화 0 (재등록 중복 없음)
        self.prove_healthy()
        # 장애 격리: 한 부서만 연속 실패
        bad = ids[7]
        self.fail_jobs(bad, "ai-" + bad, FAULT_LIMIT)
        self.assertEqual(self.state(bad), "quarantined")
        self.assertEqual(sum(self.state(u) == "connected" for u in ids), self.N - 1)
        self.assertRaisesRegex(PermissionError, "quarantined", self.req_unit, bad, "x", "ai-" + bad)
        for u in (ids[0], ids[50], ids[-1]):  # 나머지는 평소처럼 일함
            self.assertEqual(self.req_unit(u, "ok-" + u, "ai-" + u)[1], "authorized")
            c = self.q.claim(self.w)
            self.assertIsNotNone(c)
            self.q.act(c, "complete", 1, cost=0, calls=2)
        # 등록: 새 5개 = 변경 5개만
        new = self.ids(self.N, self.N + 5)
        self.register(new)
        rows2 = rows + [{"id": u, "status": "active"} for u in new]
        plan2 = self.plan(rows2, "v2")
        self.assertEqual([p["unit"] for p in plan2], sorted(new))
        # 종료: 12개 보관 → 대기 작업 회수·연결 끊김·보고 거절·어댑터 거부
        gone = ids[20:32]
        waiting = {}
        for u in gone:
            waiting[u] = self.req_unit(u, "w-" + u, "ai-" + u)[0]
        rows3 = [dict(r, status="archived") if r["id"] in gone else r for r in rows2]
        plan3 = self.plan(rows3, "v3")
        self.assertEqual(sorted(p["unit"] for p in plan3), sorted(gone))
        for u in gone:
            self.assertEqual(self.state(u), "disconnected")
            self.assertEqual(self.job_state(waiting[u]), "cancelled")
        from hq_unit.adapter import Profile, UnitAdapter
        a = UnitAdapter(Profile(unit=gone[0]), mock.handlers(), lambda: self.c.wall, link=lambda: self.q.links().get(gone[0]))
        self.assertEqual(a.execute(C.make_task("e1", gone[0], "status", NOW))["reason"], "unit_not_linked")
        with self.assertRaises(PermissionError):
            self.send(dict(a.report("r-gone")), signer="ai-" + gone[0])
        self.assertLess(time.time() - t0, 120)


if __name__ == "__main__":
    unittest.main()
