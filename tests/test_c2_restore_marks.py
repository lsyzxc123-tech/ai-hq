"""06 r3 (GPT r2 CONDITIONAL_GO 조건): 모든 실제 복원 진입점이 작업자 시작 전 mark_restore 를 부르고,
빠뜨리면 fail-closed(복원 결과가 PASS 아님) 임을 고정한다."""
import ast
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))
import c2_host  # noqa: E402
from hq_core.queue import Queue  # noqa: E402
from test_c2_host import SHA, Host  # noqa: E402
from test_c2_kinds import FakeClock  # noqa: E402


def _calls(tree, name):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == name]


class RestoreEntryPoints(Host):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(c2_host, "PEAK_RSS", lambda: 50 * 2 ** 20)
        p.start()
        self.addCleanup(p.stop)

    def run_kind(self, fn, *extra, cfg=None):
        return fn(self.data, [self.ops], SHA, self.digest, *extra, **({"cfg": cfg} if cfg is not None else {}))

    def test_restore_marks_and_holds_waiting_jobs(self):
        res = self.run_kind(c2_host.restore, cfg={"clock": FakeClock()})
        self.assertEqual(res["result"], "PASS", res["checks"])
        held = next(c for c in res["checks"] if c["id"] == "pending_held")
        self.assertEqual(held["result"], "PASS", held)
        db = sqlite3.connect(str(Path(res["data"]) / "restored" / "synthetic-queue.sqlite3"))
        try:
            kinds = [k for (k,) in db.execute("SELECT kind FROM clock_log ORDER BY id")]
        finally:
            db.close()
        self.assertIn("restore", kinds)
        self.assertLess(kinds.index("restore"), kinds.index("resume"), "복원 표시가 재개보다 먼저")

    def test_missing_mark_restore_is_fail_closed(self):
        """복원 표시를 빠뜨린 진입점(옛 halt_clock 만 부름)을 흉내 내면 결과가 PASS 가 될 수 없다."""
        with mock.patch.object(Queue, "mark_restore", lambda self, reason: self.halt_clock(reason)):
            res = self.run_kind(c2_host.restore, cfg={"clock": FakeClock()})
        self.assertNotEqual(res["result"], "PASS", res["checks"])
        self.assertEqual(next(c for c in res["checks"] if c["id"] == "pending_held")["result"], "FAIL")

    def test_pending_held_is_required_by_both_scopes(self):
        sys.path.insert(0, str(ROOT / "dashboard"))
        import gates  # noqa: E402
        self.assertIn("pending_held", c2_host.SCOPE["restore"])
        self.assertEqual(tuple(gates.RESULT_SCOPE["restore"]), tuple(c2_host.SCOPE["restore"]))

    def test_no_restore_path_uses_halt_clock(self):
        """복원 진입점 목록: 복원 사본 위에 Queue 를 여는 함수 = c2_host.restore. 새 진입점이 halt_clock 으로
        복원을 표시하면(이미 멈춘 사본에선 원인이 사라짐) 여기서 걸린다."""
        offenders = []
        for p in list((ROOT / "tools").rglob("*.py")) + list((ROOT / "hq_core").rglob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for c in _calls(tree, "halt_clock"):
                arg = c.args[0] if c.args else None
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and "restor" in arg.value:
                    offenders.append("%s:%d" % (p.relative_to(ROOT), c.lineno))
        self.assertEqual(offenders, [], "복원은 mark_restore 로")
        tree = ast.parse((ROOT / "tools" / "c2_host.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "restore")
        marks = _calls(fn, "mark_restore")
        self.assertEqual(len(marks), 1)
        first_worker = min(c.lineno for name in ("claim", "resume_clock", "run_synthetic") for c in _calls(fn, name)
                           if c.lineno > fn.lineno and isinstance(c.func.value, ast.Name) and c.func.value.id == "r")
        self.assertLess(marks[0].lineno, first_worker, "작업자·재개보다 먼저 복원 표시")


if __name__ == "__main__":
    unittest.main()
