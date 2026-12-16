import json
import tempfile
import threading
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "prototype" / "pr_test_wake"))
import pr_test_wake as w  # noqa: E402

REPO = "owner/private-repo"
H1 = "a" * 40
H2 = "b" * 40


class Fake:
    def __init__(self, fail=0, results=()):
        self.calls, self.fail, self.results = [], fail, set(results)
        self.lock = threading.Lock()

    def dispatch(self, repo, pr, head):
        with self.lock:
            self.calls.append((repo, pr, head))
            if self.fail > 0:
                self.fail -= 1
                return False
            return True

    def has_result(self, repo, pr, head):
        return (repo, pr, head) in self.results


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.logs = []
        self.log = self.logs.append

    def run_(self, f, runner="r1", now=1000.0):
        return w.run_once(self.d, f.dispatch, f.has_result, runner, now, self.log)

    def test_normal_once(self):
        f = Fake()
        w.request(self.d, REPO, 7, H1, 1000.0, self.log)
        self.run_(f)
        self.run_(f, now=1010.0)  # 다시 돌려도 더 안 부름
        self.assertEqual(f.calls, [(REPO, 7, H1)])

    def test_same_head_twice(self):
        f = Fake()
        k1, c1 = w.request(self.d, REPO, 7, H1, log=self.log)
        k2, c2 = w.request(self.d, REPO, 7, H1, log=self.log)
        self.assertEqual(k1, k2)
        self.assertEqual((c1, c2), (True, False))
        self.run_(f)
        self.assertEqual(len(f.calls), 1)

    def test_head_changed_new_one(self):
        f = Fake()
        w.request(self.d, REPO, 7, H1, log=self.log)
        self.run_(f)
        w.request(self.d, REPO, 7, H2, log=self.log)
        self.run_(f, now=1010.0)
        self.assertEqual(f.calls, [(REPO, 7, H1), (REPO, 7, H2)])

    def test_two_runners_concurrent(self):
        f = Fake()
        for n in range(5):
            w.request(self.d, REPO, 100 + n, H1, log=self.log)
        bar = threading.Barrier(2)

        def go(name):
            bar.wait()
            self.run_(f, runner=name)
        ts = [threading.Thread(target=go, args=(n,)) for n in ("r1", "r2")]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(f.calls), 5)
        self.assertEqual(len(set(f.calls)), 5)  # 중복 dispatch 없음

    def test_claim_blocks_while_lease_alive_and_takeover_after(self):
        key, _ = w.request(self.d, REPO, 7, H1, log=self.log)
        root = Path(self.d)
        self.assertTrue(w._try_claim(root, key, "r1", 1000.0))
        self.assertFalse(w._try_claim(root, key, "r2", 1100.0))   # 임대 중
        self.assertTrue(w._try_claim(root, key, "r2", 1000.0 + w.LEASE_SEC + 1))  # 죽은 실행기 인수

    def test_retry_cap(self):
        f = Fake(fail=99)
        w.request(self.d, REPO, 7, H1, log=self.log)
        for i in range(6):
            self.run_(f, now=1000.0 + i)
        self.assertEqual(len(f.calls), w.MAX_ATTEMPTS)
        self.assertTrue(any("action=exhausted" in x for x in self.logs))

    def test_retry_then_success(self):
        f = Fake(fail=1)
        w.request(self.d, REPO, 7, H1, log=self.log)
        for i in range(4):
            self.run_(f, now=1000.0 + i)
        self.assertEqual(len(f.calls), 2)

    def test_skip_when_result_exists(self):
        f = Fake(results=[(REPO, 7, H1)])
        w.request(self.d, REPO, 7, H1, log=self.log)
        self.run_(f)
        self.assertEqual(f.calls, [])
        self.assertTrue(any("action=skipped" in x for x in self.logs))

    def test_public_log_has_no_private_info(self):
        f = Fake(fail=1)
        w.request(self.d, REPO, 4242, H1, log=self.log)
        for i in range(3):
            self.run_(f, now=1000.0 + i)
        w.request(self.d, REPO, 4242, H1, log=self.log)
        text = "\n".join(self.logs)
        for bad in (REPO, "private-repo", "4242", H1, H1[:12]):
            self.assertNotIn(bad, text)
        # 허용된 칸만
        for line in self.logs:
            self.assertRegex(line, r"^wake key=[0-9a-f]{8} action=[a-z_]+( attempt=\d+)?( reason=[a-z_]+)?$")

    def test_no_title_stored_and_bad_input_rejected(self):
        with self.assertRaises(TypeError):
            w.request(self.d, REPO, 7, H1, title="비공개 제목")
        with self.assertRaises(ValueError):
            w.request(self.d, "bad repo;x", 7, H1)
        with self.assertRaises(ValueError):
            w.request(self.d, REPO, 7, "zz")
        key, _ = w.request(self.d, REPO, 7, H1, log=self.log)
        rec = json.loads((Path(self.d) / "requests" / f"{key}.json").read_text())
        self.assertEqual(set(rec), {"repo", "pr", "head", "state", "attempts", "at"})

    def test_dispatch_exception_not_leaked(self):
        def boom(*a):
            raise RuntimeError("secret title 12345")
        w.request(self.d, REPO, 7, H1, log=self.log)
        w.run_once(self.d, boom, lambda *a: False, "r1", 1000.0, self.log)
        self.assertNotIn("secret", "\n".join(self.logs))


if __name__ == "__main__":
    unittest.main()
