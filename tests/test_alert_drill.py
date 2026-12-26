"""hq-watcher 알림 전달 훈련 입력 시험 (네트워크 없음): python -m unittest tests.test_alert_drill"""
import re
import unittest
from pathlib import Path

WF = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "hq-watcher.yml").read_text(encoding="utf-8")


class AlertDrill(unittest.TestCase):
    def test_drill_is_manual_only_and_default_off(self):
        self.assertRegex(WF, r"(?s)workflow_dispatch:\s+inputs:\s+drill:.*?type: boolean\s+default: false")

    def test_failing_step_runs_only_on_dispatch_with_drill(self):
        m = re.search(r"- name: 알림 전달 훈련[^\n]*\n\s+if: (\$\{\{[^\n]*\}\})\n\s+run: \|\n(.*)", WF, re.S)
        self.assertIsNotNone(m)
        self.assertIn("github.event_name == 'workflow_dispatch'", m.group(1))
        self.assertIn("inputs.drill", m.group(1))
        self.assertIn("exit 1", m.group(2))

    def test_input_never_reaches_a_shell(self):
        run_blocks = re.findall(r"run: \|\n((?:\s{10,}.*\n?)+)", WF)
        self.assertTrue(run_blocks)
        for b in run_blocks:
            self.assertNotIn("inputs.", b)
            self.assertNotIn("${{", b.replace("${{ secrets", ""))

    def test_schedule_permissions_unchanged(self):
        self.assertIn('cron: "31 2,8,14 * * *"', WF)
        self.assertIn("permissions:\n  contents: read", WF)


if __name__ == "__main__":
    unittest.main()
