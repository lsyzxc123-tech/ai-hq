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


if __name__ == "__main__":
    unittest.main()
