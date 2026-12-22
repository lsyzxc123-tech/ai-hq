"""비서실장 격리 시제품 시험 (모의 자료만, 운영 연결 0·쓰기 0). prototype/chief_flow"""
import ast
import subprocess
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HQ / "prototype" / "chief_flow"))
sys.path.insert(0, str(HQ))
import flow  # noqa: E402
import mock_data  # noqa: E402

SRC = [HQ / "prototype" / "chief_flow" / "flow.py", HQ / "prototype" / "chief_flow" / "mock_data.py"]


class Receive(unittest.TestCase):
    def test_empty_long_hidden_rejected(self):
        self.assertFalse(flow.receive("  ")["ok"])
        self.assertFalse(flow.receive("가" * 20001)["ok"])
        self.assertFalse(flow.receive("1. 목표\n- 일\u200b하기")["ok"])   # 제로폭 글자
        self.assertFalse(flow.receive(None)["ok"])

    def test_same_text_same_fingerprint(self):
        a = flow.receive(mock_data.ORDERS["ok"])
        self.assertTrue(a["ok"])
        self.assertEqual(a["fingerprint"], flow.receive(mock_data.ORDERS["ok"])["fingerprint"])

    def test_rejected_order_produces_no_plan(self):
        out = flow.run_all("1. 목표\n- 일\u200b하기")
        self.assertNotIn("plan", out)
        self.assertEqual(out["report"]["한 일"], "접수 거부")


class Flow(unittest.TestCase):
    def test_ok_order_all_assigned_not_to_deterministic_calc(self):
        o = flow.run_all(mock_data.ORDERS["ok"])
        a = o["assignment"]
        self.assertEqual((len(a["assigned"]), len(a["cards"]), len(a["held"])), (5, 0, 0))
        self.assertTrue(all(x["worker"] in ("sonnet", "opus") for x in a["assigned"]))
        self.assertTrue(all(r["mock"] for r in o["results"]))

    def test_parallel_cap_three(self):
        o = flow.run_all(mock_data.ORDERS["ok"])
        starts = {}
        for s in o["schedule"]["slots"]:
            starts.setdefault(s["start"], 0)
            starts[s["start"]] += 1
        self.assertLessEqual(max(starts.values()), 3)

    def test_approval_task_becomes_card_never_assigned(self):
        o = flow.run_all(mock_data.ORDERS["approval"])
        self.assertEqual(len(o["assignment"]["cards"]), 1)
        self.assertEqual(o["assignment"]["cards"][0]["grade"], "S")
        assigned_ids = {x["task"] for x in o["assignment"]["assigned"]}
        self.assertNotIn(o["assignment"]["cards"][0]["task"], assigned_ids)
        self.assertEqual(o["report"]["승인 필요"][0]["등급"], "S")

    def test_dependent_of_blocked_is_held(self):
        o = flow.run_all(mock_data.ORDERS["approval"])
        self.assertEqual(o["assignment"]["assigned"], [])      # 시험 업무도 승인 업무에 걸려 배정 0
        self.assertEqual(len(o["assignment"]["held"]), 1)

    def test_unknown_cost_is_blocked(self):
        o = flow.run_all(mock_data.ORDERS["nocost"])
        self.assertEqual(o["assignment"]["assigned"], [])
        self.assertTrue(any(v[0] == "E7" for v in o["plan"]["violations"]))

    def test_no_resource_held_not_crash(self):
        plan, sched = flow.decompose(mock_data.ORDERS["ok"])
        a = flow.assign(plan, sched, pool=[])
        self.assertEqual((len(a["assigned"]), len(a["held"])), (0, 5))
        self.assertTrue(all(h["state"] == "NO_RESOURCE" for h in a["held"]))

    def test_cold_book_keeps_unproven_off_risky_work(self):
        from hq_core.router_lab import Book
        plan, sched = flow.decompose(mock_data.ORDERS["ok"])
        a = flow.assign(plan, sched, book=Book())     # 기록 0 = 모두 미검증 → 위험 2 이상은 배정 안 됨 (router_lab 규칙)
        self.assertLess(len(a["assigned"]), 5)
        self.assertTrue(all(h["state"] == "NO_RESOURCE" for h in a["held"]))

    def test_report_marks_real_run_not_run_and_cost_zero(self):
        r = flow.run_all(mock_data.ORDERS["ok"])["report"]
        self.assertIn("NOT_RUN", r["검증"]["실제 실행"])
        self.assertTrue(r["비용"].startswith("$0"))
        for k in ("목표", "한 일", "결정과 근거", "검증", "위험", "비용", "다음", "승인 필요"):
            self.assertIn(k, r)

    def test_deterministic_output(self):
        a = flow.run_all(mock_data.ORDERS["ok"])["report"]
        b = flow.run_all(mock_data.ORDERS["ok"])["report"]
        self.assertEqual(a, b)

    def test_unknown_outcome_is_not_pass(self):
        asg = {"assigned": [{"task": "x", "kind": "weird", "worker": "sonnet", "model": "sonnet"}]}
        self.assertEqual(flow.run_mock(asg)[0]["result"], "NOT_RUN")


class Isolation(unittest.TestCase):
    BANNED_IMPORTS = {"subprocess", "socket", "urllib", "http", "requests", "shutil", "sqlite3", "ftplib", "smtplib"}
    BANNED_NAMES = {"open", "eval", "exec", "system", "popen"}

    def test_source_has_no_io(self):
        for p in SRC:
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for n in ast.walk(tree):
                if isinstance(n, ast.Import):
                    self.assertFalse({a.name.split(".")[0] for a in n.names} & self.BANNED_IMPORTS, p.name)
                if isinstance(n, ast.ImportFrom):
                    self.assertNotIn((n.module or "").split(".")[0], self.BANNED_IMPORTS, p.name)
                if isinstance(n, ast.Call):
                    f = n.func
                    nm = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
                    self.assertNotIn(nm, self.BANNED_NAMES | {"write_text", "write_bytes", "mkdir", "unlink", "environ"}, p.name)

    def test_only_hq_core_import_is_router_lab(self):
        for p in SRC:
            for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("hq_core"):
                    self.assertEqual(n.module, "hq_core.router_lab")
                if isinstance(n, ast.Import):
                    self.assertFalse([a for a in n.names if a.name.startswith("hq_core")])

    def test_running_leaves_tree_clean(self):
        before = subprocess.run(["git", "status", "--porcelain", "--", "hq_core", "registry", "dashboard"], cwd=HQ, capture_output=True, text=True).stdout
        for k in mock_data.ORDERS:
            flow.run_all(mock_data.ORDERS[k])
        after = subprocess.run(["git", "status", "--porcelain", "--", "hq_core", "registry", "dashboard"], cwd=HQ, capture_output=True, text=True).stdout
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
