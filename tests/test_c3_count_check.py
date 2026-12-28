"""읽기 전용 개수 점검(tools/c3_count_check.py): 실행기 open() 과 같은 결정을 내고, 파일을 하나도 바꾸지 않는다 (12-29)."""
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "dashboard"), str(ROOT)]
from tests import test_c3_runner as T  # noqa: E402
import c3_count_check as C  # noqa: E402

R, F = T.R, T.F


def snapshot(root):
    """모든 파일의 (상대경로, 크기, 수정시각ns, 내용 sha) + 폴더 목록 — 점검 전후가 같아야 쓰기 0."""
    import hashlib
    out = []
    for p in sorted(Path(root).rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_dir():
            out.append((rel, "dir"))
        else:
            st = p.stat()
            out.append((rel, st.st_size, st.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()))
    return out


class Check(T.Base):
    def check(self):
        return C.collect(str(self.root))

    def test_normal_is_ok_and_writes_nothing_even_while_the_runner_is_open(self):
        r = self.started()
        r.tick(); r.tick(); r.tick()
        before = snapshot(self.root)
        o = self.check()
        self.assertEqual(o["verdict"], "OK", o)
        self.assertEqual(o["ledger"]["completed"], 3)
        self.assertEqual(o["stores"]["lines"], {"finance": 3, "memory": 3})
        self.assertEqual(o["margins"], {"started_minus_done": 0, "ended_plus_open_minus_started": 0})   # 경계값(양쪽 끝)
        self.assertEqual(snapshot(self.root), before)          # 쓰기 0 (실행기가 열려 있는 상태)
        self.assertEqual(C.main(["--root", str(self.root)]), 0)

    def test_crash_leftovers_wal_and_shm_are_readable_without_writing(self):
        r = self.started()
        r.tick(); r.tick()
        # 실행 중(= 죽은 직후와 같은 모양) 파일 세트를 통째로 다른 곳에 복사해 읽는다
        root2 = self.tmp / "root2"
        shutil.copytree(self.root, root2)
        self.assertTrue(list((root2 / F.QUEUE_DIR).glob("*-wal")) and list((root2 / F.QUEUE_DIR).glob("*-shm")))
        before = snapshot(root2)
        o = C.collect(str(root2))
        self.assertEqual(o["verdict"], "OK", o)
        self.assertEqual(snapshot(root2), before)

    def test_lonely_wal_file_is_still_read_and_not_written(self):
        r = self.started()
        r.tick()
        r.close(); self.runners.remove(r)
        q = next((self.root / F.QUEUE_DIR).glob("*.sqlite3"))
        Path(str(q) + "-wal").write_bytes(b"")
        before = snapshot(self.root)
        self.assertEqual(self.check()["verdict"], "OK")
        self.assertEqual(snapshot(self.root), before)

    def test_file_changing_while_copying_is_unknown_not_a_guess(self):
        r = self.started()
        r.tick()
        calls = {"n": 0}
        real = C.Path.stat
        def moving(self_, *a, **k):
            st = real(self_, *a, **k)
            if self_.name.endswith(".sqlite3") and "c3cc-" not in str(self_):
                calls["n"] += 1
                class S:
                    st_size = st.st_size + calls["n"]
                    st_mtime_ns = st.st_mtime_ns + calls["n"]
                return S
            return st
        with mock.patch.object(C.Path, "stat", moving):
            o = self.check()
        self.assertEqual(o["verdict"], "UNKNOWN")

    def test_several_restarts_stay_ok(self):
        for _ in range(4):
            r = self.started()
            r.tick()
            r.close(); self.runners.remove(r)
            before = snapshot(self.root)
            self.assertEqual(self.check()["verdict"], "OK")
            self.assertEqual(snapshot(self.root), before)      # 실행기가 닫힌 뒤(WAL 정리됨)에도 쓰기 0
        self.assertEqual(self.check()["ledger"]["completed"], 4)
        r = self.started()                                    # 실행기도 같은 상태를 연다
        r.tick()

    def test_open_attempt_is_reported_and_is_not_a_halt(self):
        r = self.started()
        r.tick()
        with mock.patch.object(R, "replay", side_effect=[123, RuntimeError("crash mid run")]):
            with self.assertRaisesRegex(R.Halt, "UNKNOWN_OUTCOME"):
                r.tick()
        r.close(); self.runners.remove(r)
        o = self.check()
        self.assertEqual(o["verdict"], "OK")
        self.assertEqual(o["ledger"]["open"], 1)
        self.assertEqual(len(o["ledger"]["open_attempts"]), 1)
        self.started()                                         # 실행기 open() 도 통과(새 claim 만 막힘)

    def test_orphan_queued_job_is_ok(self):
        from hq_core.glue import Glue
        r = self.started()
        r.tick()
        with mock.patch.object(Glue, "full_digest", side_effect=KeyboardInterrupt("crash")):
            with self.assertRaises(KeyboardInterrupt):
                r.tick()
        r.close(); self.runners.remove(r)
        o = self.check()
        self.assertEqual(o["verdict"], "OK", o)
        self.assertGreaterEqual(o["queue"]["orphan_pre_start"], 1)
        self.started()

    def test_parity_with_open_when_one_part_is_rolled_back(self):
        r = self.started()
        r.tick(); r.tick()
        old = self.tmp / "old-ledger.jsonl"
        shutil.copy(self.root / F.LEDGER, old)
        r.tick(); r.tick()
        r.close(); self.runners.remove(r)
        shutil.copy(old, self.root / F.LEDGER)                 # 원장만 과거로
        o = self.check()
        self.assertEqual(o["verdict"], "WOULD_HALT")
        self.assertEqual(C.main(["--root", str(self.root)]), 1)
        with self.assertRaisesRegex(R.Halt, "개수가 서로 다름"):
            self.started()

    def test_store_cut_one_line_is_would_halt(self):
        r = self.started()
        r.tick(); r.tick()
        r.close(); self.runners.remove(r)
        f = self.root / F.BASE / "stores" / "finance.jsonl"
        lines = f.read_text(encoding="utf-8").splitlines()
        f.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        self.assertEqual(self.check()["verdict"], "WOULD_HALT")
        with self.assertRaises(R.Halt):
            self.started()

    def test_missing_queue_is_unknown_not_ok(self):
        o = self.check()
        self.assertEqual(o["verdict"], "UNKNOWN")
        self.assertEqual(C.main(["--root", str(self.root)]), 2)

    def test_runs_from_outside_the_repo_with_repo_flag(self):
        import subprocess
        r = self.started()
        r.tick()
        r.close(); self.runners.remove(r)
        out = self.tmp / "elsewhere"
        out.mkdir()
        shutil.copy(ROOT / "tools" / "c3_count_check.py", out / "c3cc.py")
        before = snapshot(self.root)
        p = subprocess.run([sys.executable, "-I", str(out / "c3cc.py"), "--repo", str(ROOT), "--root", str(self.root), "--json"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('"verdict": "OK"', p.stdout)
        self.assertEqual(snapshot(self.root), before)

    def test_creates_no_pycache_in_the_server_repo_tree(self):
        import subprocess
        r = self.started()
        r.tick()
        r.close(); self.runners.remove(r)
        repo2 = self.tmp / "repo2"
        for d in ("tools", "dashboard", "hq_core", "registry"):
            shutil.copytree(ROOT / d, repo2 / d, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "tools" / "c3_count_check.py", self.tmp / "c3cc.py")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
        p = subprocess.run([sys.executable, "-I", str(self.tmp / "c3cc.py"), "--repo", str(repo2), "--root", str(self.root)],
                           capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([str(x) for x in repo2.rglob("__pycache__")], [])

    def test_judge_boundaries(self):
        ok = lambda d, s, e, o: C.judge(d, s, e, o, {"finance": d, "memory": d}, {"finance": d, "memory": d})
        self.assertEqual(ok(0, 0, 0, 0), [])
        self.assertEqual(ok(5, 5, 5, 0), [])                   # started == done == ended+open
        self.assertEqual(ok(5, 6, 5, 1), [])                   # 열린 시도 1
        self.assertTrue(ok(5, 4, 5, 0))                        # started < done
        self.assertTrue(ok(5, 7, 5, 1))                        # started > ended+open
        self.assertTrue(C.judge(5, 5, 5, 0, {"finance": 4, "memory": 5}, {"finance": 4, "memory": 5}))
        self.assertTrue(C.judge(5, 5, 5, 0, {"finance": 5, "memory": 5}, {"finance": 4, "memory": 5}))


if __name__ == "__main__":
    unittest.main()
