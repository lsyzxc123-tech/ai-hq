"""단계·관문 명부 (registry/stages.json) 검사."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT / "registry" / "stages.json").read_text(encoding="utf-8"))


class Stages(unittest.TestCase):
    def test_ids_unique_and_states_known(self):
        ids = [s["id"] for s in DATA["stages"]]
        self.assertEqual(len(ids), len(set(ids)))
        for s in DATA["stages"]:
            self.assertIn(s["state"], DATA["states"], s["id"])
            self.assertIn(s["track"], DATA["tracks"], s["id"])
            self.assertIsInstance(s["synthetic"], bool)
            for ref in s["evidence"]:
                self.assertRegex(ref, r"^[a-z0-9-]+#\d+$")

    def test_done_needs_evidence(self):
        for s in DATA["stages"]:
            if s["state"] == "done":
                self.assertTrue(s["evidence"], s["id"] + " 완료인데 근거 없음")

    def test_gates_point_to_stages_and_docs(self):
        ids = {s["id"] for s in DATA["stages"]}
        gids = [g["id"] for g in DATA["gates"]]
        self.assertEqual(len(gids), len(set(gids)))
        for g in DATA["gates"]:
            self.assertIn(g["stage"], ids, g["id"])
            self.assertIn(g["kind"], DATA["gate_kinds"], g["id"])
            self.assertIn(g["status"], ("open", "closed"), g["id"])
            self.assertTrue((ROOT / g["doc"]).exists(), g["doc"])

    def test_operation_cutover_not_done_while_blockers_open(self):
        open_blockers = [g for g in DATA["gates"] if g["kind"] == "blocker" and g["status"] == "open"]
        p8 = next(s for s in DATA["stages"] if s["id"] == "P8")
        if open_blockers:
            self.assertNotEqual(p8["state"], "done")

    def test_roadmap_gate_tags_exist(self):
        """roadmap.md 의 {관문 ID} 표시는 이 명부에 있어야 한다 (글자 추측 대신 명시)."""
        gids = {g["id"] for g in DATA["gates"]}
        for tag in re.findall(r"\{관문 ([A-Z0-9-]+)\}", (ROOT / "roadmap.md").read_text(encoding="utf-8")):
            self.assertIn(tag, gids)

    def test_no_secrets(self):
        text = json.dumps(DATA, ensure_ascii=False)
        self.assertNotRegex(text, r"(?i)ghp_|github_pat_|sk-ant-|password")


    def test_growth_track_is_plan_only(self):
        """사업 성장(Phase 9~14)은 향후 계획만 (사용자 12-07): 상태·근거·관문을 만들지 않는다."""
        growth = [s for s in DATA["stages"] if s["track"] == "growth"]
        self.assertEqual([s["id"] for s in growth], ["P9", "P10", "P11", "P12", "P13", "P14"])
        for s in growth:
            self.assertEqual((s["state"], s["evidence"], s["verify"]), ("planned", [], {}), s["id"])
        self.assertFalse([g for g in DATA["gates"] if g["stage"] in {s["id"] for s in growth}])
        for s in DATA["stages"]:
            if s["track"] != "growth":
                self.assertNotEqual(s["state"], "planned", s["id"])


class Completion(unittest.TestCase):
    """합성 완료와 운영 완료를 섞지 않는다 (사용자 12-10 결정). 새 상태 엔진 없이 stages.json 칸 + 이 검사만."""
    ORDER = ["PLANNED", "DESIGNED", "IMPLEMENTED", "SYNTHETIC_PASS", "OPERATIONAL_PASS", "STABLE"]

    def real_pass(self, g):
        ev = [e for e in g.get("evidence", []) if isinstance(e, dict)]
        return any(e.get("level") == "real" and e.get("result") == "PASS" for e in ev) and not any(e.get("level") == "real" and e.get("result") != "PASS" for e in ev)

    def test_levels_defined_in_order(self):
        self.assertEqual(list(DATA["completions"]), self.ORDER)
        self.assertEqual(set(DATA["completion_flags"]), {"BLOCKED", "FAIL", "NOT_RUN", "UNKNOWN", "FROZEN"})

    def test_every_stage_has_known_completion_and_flags(self):
        for s in DATA["stages"]:
            self.assertIn(s["completion"], self.ORDER, s["id"])
            self.assertTrue(set(s["flags"]) <= set(DATA["completion_flags"]), s["id"])

    def test_operational_needs_real_pass_on_every_gate_of_the_stage(self):
        for s in DATA["stages"]:
            if s["completion"] in ("OPERATIONAL_PASS", "STABLE"):
                gates = [g for g in DATA["gates"] if g["stage"] == s["id"] and g["kind"] != "approval"]
                self.assertTrue(gates and all(self.real_pass(g) for g in gates), s["id"] + " 실제 PASS 없이 운영 완료로 표시")

    def test_synthetic_pass_needs_synthetic_evidence(self):
        for s in DATA["stages"]:
            if s["completion"] in ("SYNTHETIC_PASS",):
                self.assertTrue(s["synthetic"] and s["evidence"] and s["verify"].get("tests"), s["id"])

    def test_blocked_and_not_run_flags_follow_gates(self):
        for s in DATA["stages"]:
            gates = [g for g in DATA["gates"] if g["stage"] == s["id"]]
            blocked = any(g["kind"] == "blocker" and g["status"] == "open" for g in gates)
            self.assertEqual("BLOCKED" in s["flags"], blocked, s["id"] + " BLOCKED 표시와 열린 차단 관문이 다름")
            if s["completion"] in ("IMPLEMENTED", "SYNTHETIC_PASS") and not s.get("na_note"):
                self.assertIn("NOT_RUN", s["flags"], s["id"] + " 실제 운영 검증 미실행 표시 빠짐")

    def test_done_history_not_rewritten(self):
        done = {s["id"] for s in DATA["stages"] if s["state"] == "done"}
        self.assertTrue({"P0", "P1", "P2", "P3", "P4", "P5", "P6", "P7", "A1"} <= done)  # 옛 완료 기록은 지우지 않음

    def test_audit_no_longer_calls_synthetic_done_a_mismatch(self):
        import sys
        sys.path.insert(0, str(ROOT / "dashboard"))
        import roadmap
        from datetime import date
        found = roadmap.audit("# x", date(2026, 12, 10), stages_path=ROOT / "registry" / "stages.json")
        self.assertFalse([m for k, m in found if k == "불일치" and "stages.json" in m])


if __name__ == "__main__":
    unittest.main()
