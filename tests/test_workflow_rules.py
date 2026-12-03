"""공개 저장소 워크플로 공급망 규칙 시험: python -m unittest discover -s tests"""
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import leakcheck  # noqa: E402


def hits(text):
    out = []
    for level, rules in (("빨강", leakcheck.WF_RED), ("노랑", leakcheck.WF_YELLOW)):
        for note, rx, also in rules:
            if rx.search(text) and (also is None or also.search(text)):
                out.append((level, note))
    return out


class WorkflowRules(unittest.TestCase):
    def test_safe_workflow(self):
        self.assertEqual(hits("on: push\njobs:\n  a:\n    steps:\n      - run: pip install -r r.txt\n      - run: npm ci --ignore-scripts\n"), [])

    def test_prt_checkout_head(self):
        t = "on:\n  pull_request_target:\njobs:\n  a:\n    steps:\n      - uses: x\n        with:\n          ref: ${{ github.event.pull_request.head.sha }}\n"
        self.assertTrue(any(l == "빨강" for l, _ in hits(t)))

    def test_prt_install(self):
        self.assertTrue(any("캐시 오염" in n for _, n in hits("on:\n  pull_request_target:\n    steps:\n      - run: npm ci\n")))

    def test_npm_without_ignore_scripts(self):
        self.assertTrue(any("ignore-scripts" in n for _, n in hits("on: push\njobs:\n  a:\n    steps:\n      - run: npm ci\n")))

    def test_idtoken_cache(self):
        t = "permissions:\n  id-token: write\nsteps:\n  - uses: actions/cache@abc\n"
        self.assertTrue(any("id-token" in n for _, n in hits(t)))


if __name__ == "__main__":
    unittest.main()
