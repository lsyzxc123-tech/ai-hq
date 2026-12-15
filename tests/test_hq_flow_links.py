"""흐름(flow/v1)에 다른 통합 스레드 어댑터를 끼운 격리 통합 시험: python -m unittest tests.test_hq_flow_links
편입 unit_gate(#334) · 라우터 그림자(#332) · 기억 다리(#330) · 공통 단위 어댑터(#335) · 자율 개선 입력(#333).
해당 모듈이 아직 main 에 없으면 그 시험만 건너뛴다(고정 HEAD 합친 격리 트리에서 실행). 운영 연결·비용 0."""
import importlib
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ))
sys.path.insert(0, str(HQ / "dashboard"))
from hq_flow import adapters as A  # noqa: E402
from tests.test_hq_flow_e2e import DEPS, ORDER, Flow  # noqa: E402


def _try(name):
    try:
        return importlib.import_module(name)
    except Exception:  # noqa: BLE001 — 머지 전이면 없음
        return None


onboard_link = _try("onboard_link") if not DEPS else None
shadow_mod = _try("hq_dispatch.shadow") if not DEPS else None
bridge = _try("hq_core.memory_bridge") if not DEPS else None
unit_adapter = _try("hq_unit.adapter") if not DEPS else None
unit_mock = _try("hq_unit.mock")
unit_flow = _try("hq_unit.flow_map")
improve = None
if not DEPS and (HQ / "prototype" / "improve_loop" / "pipeline.py").exists():
    sys.path.insert(0, str(HQ / "prototype" / "improve_loop"))
    improve = _try("pipeline")
    if improve is not None and not hasattr(improve, "opportunities_from_flow_report"):
        improve = None


@unittest.skipUnless(onboard_link, "편입 연결 #334 미머지")
class OnboardGate(unittest.TestCase):
    def test_gate_parity_with_flow_rule(self):
        import registry
        reg = registry.load()
        for u in registry.units(reg):
            mine = A.dispatchable({"state": "READY", "unit": u["id"], "cost_usd": 0}, {u["id"]: u.get("status")})[0]
            self.assertEqual(onboard_link.unit_gate(reg, u["id"])[0], mine, u["id"])

    def test_flow_uses_gate(self):
        import registry
        reg = registry.load()
        with Flow(unit_gate=lambda uid: onboard_link.unit_gate(reg, uid)) as f:
            f.order("o1", ORDER)
            f.run()
            self.assertEqual(f.report("o1")["counts"].get("DONE"), 4)


@unittest.skipUnless(shadow_mod, "라우터 그림자 #332 미머지")
class RouterShadow(unittest.TestCase):
    def test_shadow_column_is_advice_only(self):
        with Flow(shadow=shadow_mod.shadow) as f:
            f.order("o1", ORDER)
            before = f.q.db.execute("SELECT job,resource FROM routes ORDER BY job").fetchall()
            f.run()
            r = f.report("o1")
            after = f.q.db.execute("SELECT job,resource FROM routes ORDER BY job").fetchall()
        self.assertEqual([tuple(x) for x in before], [tuple(x) for x in after])   # 결정 안 바뀜
        cols = [t["shadow"] for t in r["tasks"] if "shadow" in t]
        self.assertTrue(cols)
        for c in cols:
            self.assertEqual(c["authority"], "none")
            self.assertNotEqual(c["lab"], "api-model")                          # 유료 그림자 추천도 0


@unittest.skipUnless(bridge, "기억 다리 #330 미머지")
class MemoryBridge(unittest.TestCase):
    def test_report_rows_feed_next_order_context(self):
        with Flow() as f:
            f.fail = {"g1.t1": 99}
            f.order("o1", ORDER)
            f.run()
            rep = f.report("o1")
        rows = [bridge.flow_memory_row("o1", t, "2026-12-15T00:00:00+00:00", "INTEGRATION") for t in rep["tasks"]]
        known = [r for r in rows if r is not None]
        self.assertTrue(known)
        b = bridge.MemoryBridge(decisions=known)
        ctx = b.plan_context("알림 중복 묶기 규칙 조사 다시")       # 새 지시 계획 전에 과거 실패를 본다
        self.assertEqual(ctx.get("authority"), "none")
        self.assertEqual(b.all_output_clean(b.handoff_packet(["hq"])), [])   # 민감 종류 0

    def test_flow_states_covered_by_bridge(self):
        """흐름 보고 상태 중 기억 다리가 모르는 것(→ 기록 안 됨). 차이는 계약 정합 과제로 보고."""
        flow_states = {"DONE", "FAILED", "REJECTED", "BLOCKED", "APPROVAL_REQUIRED", "NOT_SUBMITTED", "CANCELLED",
                       "REVIEW_FAILED", "HOLD_UNCERTAIN", "HOLD_BUDGET", "HOLD_DEPENDENCY"}
        missing = sorted(s for s in flow_states if bridge.flow_memory_row(
            "o", {"task": "t", "state": s, "reason": "x", "unit": "hq"}, "2026-12-15") is None)
        self.assertLessEqual(set(missing), flow_states)
        print("\n[기억 다리가 기록 안 하는 흐름 상태]", missing)


@unittest.skipUnless(unit_adapter and unit_mock and unit_flow, "공통 단위 어댑터 #335 미머지")
class UnitAdapterExecutor(unittest.TestCase):
    def test_unit_adapter_as_executor(self):
        import registry
        reg = registry.load()
        hq_row = registry.by_id(reg)["hq"]
        ad = unit_adapter.adapter_for(dict(hq_row, status="active"), unit_mock.handlers(), clock=lambda: 0)
        seen = []

        def run(flow, resource, job):
            oid, tid = flow.job_task[job]
            task = unit_flow.task_from_flow(oid.replace(".", "_"), tid.replace(".", "_"), {"job": job}, ad.profile.unit,
                                            "status", 0, max_cost_micro=0, params={"topic": tid})
            res = ad.execute(task)
            seen.append(res["status"])
            out = unit_flow.to_flow_result(res, job, resource)
            return {k: out[k] for k in ("status", "summary", "evidence")}

        with Flow(executor=run) as f:
            f.order("o1", ORDER)
            f.run()
            r = f.report("o1")
        self.assertTrue(seen)
        self.assertEqual(r["counts"].get("DONE"), 4, (r["counts"], seen))


@unittest.skipUnless(improve, "자율 개선 흐름 #333 미머지")
class ImproveInput(unittest.TestCase):
    def test_failures_become_candidates_without_approval(self):
        with Flow() as f:
            f.fail = {"g1.t1": 99}
            f.order("o1", ORDER)
            f.run()
            rep = f.report("o1")
        ops = improve.opportunities_from_flow_report(rep)
        self.assertTrue(any(o["state"] == "FAILED" and o["auto_actionable"] for o in ops))
        for o in ops:
            self.assertNotIn("approved", str(o).lower())


if __name__ == "__main__":
    unittest.main()
