"""Workflow policy check (dashboard/wfpolicy.py). Synthetic workflow text only: no network, $0."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import wfpolicy as wp  # noqa: E402

SHA = "11d5960a326750d5838078e36cf38b85af677262"
CLEAN = f"""
on:
  workflow_dispatch:
    inputs:
      step: {{type: choice, options: [a, b]}}
      flag: {{type: boolean}}
permissions:
  contents: read
jobs:
  j:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA}
        with: {{persist-credentials: false}}
      - uses: ./local-action
      - run: python x.py ${{{{ inputs.step }}}} ${{{{ inputs.flag && '--f' || '' }}}}
        env: {{KEY: "${{{{ secrets.KEY }}}}"}}
"""


def rules(text, public=False):
    return sorted(r for r, _ in wp.check_workflow("w.yml", text, public=public))


class Rules(unittest.TestCase):
    def test_a_clean_workflow_has_no_findings(self):
        self.assertEqual(rules(CLEAN, public=True), [])

    def test_tag_pins_and_missing_permissions(self):
        t = "on: push\njobs:\n  j:\n    steps:\n      - uses: actions/checkout@v4\n        with: {persist-credentials: false}\n"
        self.assertEqual(rules(t), ["P1", "P2"])

    def test_reusable_workflow_must_be_pinned_too(self):
        t = "on: push\npermissions: {contents: read}\njobs:\n  j:\n    uses: org/repo/.github/workflows/x.yml@main\n"
        self.assertEqual(rules(t), ["P1"])

    def test_privileged_triggers(self):
        for ev, want in (("pull_request_target", ["P4"]), ("issue_comment", ["P4"]), ("workflow_run", ["P9"])):
            t = f"on:\n  {ev}:\npermissions: {{contents: read}}\njobs:\n  j:\n    steps:\n      - run: echo\n"
            self.assertEqual(rules(t), want, ev)

    def test_checkout_token_left_behind(self):
        t = CLEAN.replace("        with: {persist-credentials: false}\n", "")
        self.assertEqual(rules(t), ["P5"])

    def test_checkout_of_another_repo_with_its_token_is_the_intended_write_path(self):
        t = CLEAN.replace("with: {persist-credentials: false}", "with: {repository: o/r, token: '${{ secrets.T }}'}")
        self.assertEqual(rules(t), [])

    def test_write_permission_is_listed_and_checkout_rule_skipped(self):
        t = CLEAN.replace("contents: read", "contents: write").replace("        with: {persist-credentials: false}\n", "")
        self.assertEqual(rules(t), ["P3"])

    def test_secrets_in_wide_env(self):
        t = CLEAN.replace("permissions:", "env: {K: '${{ secrets.K }}'}\npermissions:")
        self.assertEqual(rules(t), ["P6"])
        t = CLEAN.replace("    runs-on: ubuntu-latest", "    runs-on: ubuntu-latest\n    env: {K: '${{ secrets.K }}'}")
        self.assertEqual(rules(t), ["P6"])
        t = CLEAN.replace("permissions:", "env: {K: '${{ secrets.GITHUB_TOKEN }}'}\npermissions:")
        self.assertEqual(rules(t), [])

    def test_free_text_input_or_event_text_in_run_is_injection(self):
        for expr in ("inputs.note", "github.event.issue.title", "github.head_ref", "github.event.inputs.note"):
            t = CLEAN.replace("${{ inputs.step }}", "${{ %s }}" % expr)
            self.assertEqual(rules(t), ["P7"], expr)

    def test_publishing_run_output_on_a_public_repo(self):
        t = CLEAN.replace("      - uses: ./local-action\n",
                          f"      - uses: actions/upload-artifact@{SHA}\n      - run: echo x >> \"$GITHUB_STEP_SUMMARY\"\n")
        self.assertEqual(rules(t, public=True), ["P8", "P8"])
        self.assertEqual(rules(t, public=False), [])
        quiet = t.replace("permissions:", "defaults:\n  run:\n    shell: bash .engine/tools/quiet.sh {0}\npermissions:")
        self.assertEqual(rules(quiet, public=True), ["P8"])  # the artifact still publishes; the summary is redirected

    def test_a_write_job_does_not_hide_the_token_left_by_a_read_job(self):
        t = (f"on: push\npermissions: {{contents: read}}\njobs:\n  w:\n    permissions: {{contents: write}}\n"
             f"    steps: [{{run: echo}}]\n  r:\n    steps:\n      - uses: actions/checkout@{SHA}\n")
        self.assertEqual(rules(t), ["P3", "P5"])
        read_only_job = t.replace("permissions: {contents: read}", "permissions: {contents: write}").replace(
            "  r:\n", "  r:\n    permissions: {contents: read}\n")
        self.assertEqual(rules(read_only_job), ["P3", "P3", "P5"])  # the job's own read-only permissions replace the top level

    def test_unreadable_file_is_reported_not_skipped(self):
        self.assertEqual(rules("jobs: [unclosed"), ["P0"])
        self.assertEqual(rules("name: x\n"), ["P0"])


class Scan(unittest.TestCase):
    def test_scan_and_summary(self):
        with tempfile.TemporaryDirectory() as d:
            wf = Path(d) / "repo" / ".github" / "workflows"
            wf.mkdir(parents=True)
            (wf / "a.yml").write_text(CLEAN, encoding="utf-8")
            (wf / "b.yaml").write_text("on: push\njobs:\n  j:\n    steps:\n      - uses: actions/checkout@v4\n", encoding="utf-8")
            r = wp.scan_repo(wf.parents[1])
            self.assertEqual(r["workflows"], 2)
            self.assertEqual(sorted(x for x, _ in r["findings"]), ["P1", "P2", "P5"])
            line = wp.summary({"repo": r}).splitlines()[2]
            self.assertTrue(line.startswith("| repo | 2 | 0 | 1 | 1 | 0 | 0 | 1 |"), line)
            (wf / "c.yml").write_text("jobs: [unclosed", encoding="utf-8")
            broken = wp.summary({"repo": wp.scan_repo(wf.parents[1])}).splitlines()
            self.assertIn("P0", broken[0])
            self.assertTrue(broken[2].startswith("| repo | 3 | 1 |"), broken[2])
            self.assertEqual(wp.scan_repo(Path(d) / "none"), {"workflows": 0, "findings": []})


if __name__ == "__main__":
    unittest.main()
