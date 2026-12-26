import hashlib
import os
import socket
import stat
import tempfile
import unittest
from unittest import mock

from hq_c3copy import copyset, replay

COMMIT = "a" * 40
BOOK = ("id,ticker,sector,signal_date,status,entry_date,entry,stop,target,shares,risk_usd,exit_date,exit,exit_reason,pnl_usd,r_multiple\n"
        "t1,AAA,S,2026-01-01,closed,2026-01-02,10.0,9.0,12.0,100,100.0,2026-01-05,9.0,x,-100.0,-1.0\n"
        "t2,BBB,S,2026-01-01,closed,2026-01-02,20.0,19.0,22.0,10,10.0,2026-01-05,22.0,x,20.0,2.0\n"
        "t3,CCC,S,2026-01-01,open,2026-01-02,5.0,4.0,7.0,10,10.0,,,,,\n")
EQ = "date,equity\n2026-01-02,100\n2026-01-05,101\n"


@unittest.skipUnless(os.name == "posix", "POSIX only (A1 리눅스 전용: fcntl 잠금·파일 권한)")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "src")
        self.root = os.path.join(self.tmp.name, "root")
        os.makedirs(os.path.join(self.src, "ledger"))
        os.makedirs(self.root)
        self.put("ledger/shadow_book.csv", BOOK)
        self.put("ledger/shadow_equity.csv", EQ)

    def put(self, rel, text):
        p = os.path.join(self.src, rel)
        with open(p, "w") as f:
            f.write(text)

    def build(self, **kw):
        return copyset.build(self.src, kw.get("commit", COMMIT), self.root, now=1)


class TestBuildVerify(Base):
    def test_roundtrip_and_readonly(self):
        dig = self.build()
        d = os.path.join(self.root, "sets", dig[:12])
        man, data = copyset.verify(d)
        self.assertEqual(man["label"], copyset.LABEL)
        self.assertEqual(set(data), set(copyset.ALLOW))
        for dp, _, fn in os.walk(os.path.join(d, "files")):
            for n in fn:
                self.assertFalse(os.stat(os.path.join(dp, n)).st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))

    def test_dirs_readable_by_service_account(self):
        dig = self.build()
        for dp, _, _ in os.walk(os.path.join(self.root, "sets", dig[:12])):
            self.assertEqual(stat.S_IMODE(os.stat(dp).st_mode), 0o755)

    def test_source_untouched(self):
        before = {p: hashlib.sha256(open(os.path.join(self.src, p), "rb").read()).hexdigest() for p in copyset.ALLOW}
        self.build()
        after = {p: hashlib.sha256(open(os.path.join(self.src, p), "rb").read()).hexdigest() for p in copyset.ALLOW}
        self.assertEqual(before, after)
        self.assertEqual(sorted(os.listdir(os.path.join(self.src, "ledger"))), ["shadow_book.csv", "shadow_equity.csv"])

    def test_same_set_twice_refused_and_digest_stable(self):
        dig = self.build()
        with self.assertRaises(copyset.CopyError):
            self.build()
        other = tempfile.mkdtemp(dir=self.tmp.name)
        self.assertEqual(copyset.build(self.src, COMMIT, other, now=9), dig)

    def test_bad_commit(self):
        for c in ("", "abc", "A" * 40, "a" * 40 + "\n", None, 5):
            with self.assertRaises(copyset.CopyError):
                self.build(commit=c)

    def test_secret_like_content_refused(self):
        self.put("ledger/shadow_equity.csv", EQ + "# api_key=abc\n")
        with self.assertRaises(copyset.CopyError):
            self.build()
        self.assertFalse(os.path.exists(os.path.join(self.root, "sets")) and os.listdir(os.path.join(self.root, "sets")))

    def test_symlink_and_missing_source_refused(self):
        p = os.path.join(self.src, "ledger/shadow_book.csv")
        os.rename(p, p + ".real")
        os.symlink(p + ".real", p)
        with self.assertRaises(copyset.CopyError):
            self.build()
        os.unlink(p)
        with self.assertRaises(copyset.CopyError):
            self.build()

    def test_tamper_extra_missing_detected(self):
        dig = self.build()
        d = os.path.join(self.root, "sets", dig[:12])
        f = os.path.join(d, "files/ledger/shadow_book.csv")
        os.chmod(f, 0o644)
        with open(f, "a") as fh:
            fh.write("x")
        with self.assertRaises(copyset.CopyError):
            copyset.verify(d)
        with open(f, "w") as fh:
            fh.write(BOOK)
        copyset.verify(d)
        with open(os.path.join(d, "files/extra.csv"), "w") as fh:
            fh.write("x")
        with self.assertRaises(copyset.CopyError):
            copyset.verify(d)
        os.unlink(os.path.join(d, "files/extra.csv"))
        os.unlink(os.path.join(d, "files/ledger/shadow_equity.csv"))
        with self.assertRaises(copyset.CopyError):
            copyset.verify(d)

    def test_manifest_edit_and_wrong_dir_name_detected(self):
        dig = self.build()
        d = os.path.join(self.root, "sets", dig[:12])
        mp = os.path.join(d, "MANIFEST.json")
        os.chmod(mp, 0o644)
        s = open(mp).read().replace(COMMIT, "b" * 40)
        open(mp, "w").write(s)
        with self.assertRaises(copyset.CopyError):
            copyset.verify(d)
        os.rename(d, os.path.join(self.root, "sets", "0" * 12))
        with self.assertRaises(copyset.CopyError):
            copyset.verify(os.path.join(self.root, "sets", "0" * 12))


class TestActivate(Base):
    def test_activate_rollback_chain(self):
        A = self.build()
        a = A[:12]
        self.assertIsNone(copyset.activate(self.root, A, now=1))
        self.assertEqual(copyset.current(self.root), a)
        self.put("ledger/shadow_equity.csv", EQ + "2026-01-06,102\n")
        B = copyset.build(self.src, "b" * 40, self.root, now=2)
        b = B[:12]
        self.assertEqual(copyset.activate(self.root, B, now=3), a)
        self.assertEqual(copyset.current(self.root), b)
        self.assertEqual(copyset.rollback(self.root, now=4), a)
        self.assertEqual(copyset.current(self.root), a)
        with self.assertRaises(copyset.CopyError):   # a 는 처음 활성이라 더 되돌릴 곳 없음
            copyset.rollback(self.root)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "sets", b)))   # 교체된 묶음은 지워지지 않음

    def test_activate_refuses_tampered_or_bad_digest(self):
        A = self.build()
        a = A[:12]
        f = os.path.join(self.root, "sets", a, "files/ledger/shadow_book.csv")
        os.chmod(f, 0o644)
        open(f, "a").write("x")
        with self.assertRaises(copyset.CopyError):
            copyset.activate(self.root, A)
        self.assertIsNone(copyset.current(self.root))
        for bad in ("../x", "A" * 12, "short", a + "\n", a, "0" * 64, A + "\n"):
            with self.assertRaises(copyset.CopyError):
                copyset.activate(self.root, bad)

    def test_rollback_refuses_if_previous_tampered(self):
        A = self.build()
        a = A[:12]
        copyset.activate(self.root, A)
        self.put("ledger/shadow_equity.csv", EQ + "2026-01-06,102\n")
        B = copyset.build(self.src, "b" * 40, self.root)
        b = B[:12]
        copyset.activate(self.root, B)
        f = os.path.join(self.root, "sets", a, "files/ledger/shadow_book.csv")
        os.chmod(f, 0o644)
        open(f, "a").write("x")
        with self.assertRaises(copyset.CopyError):
            copyset.rollback(self.root)
        self.assertEqual(copyset.current(self.root), b)

    def test_current_file_garbage_ignored(self):
        open(os.path.join(self.root, "current"), "w").write("../../etc\n")
        self.assertEqual(copyset._state(self.root), (None, None))
        self.assertIsNone(copyset.current(self.root))
        with self.assertRaises(copyset.CopyError):
            replay.run(self.root)


class TestFailures(Base):
    """독립 검토 차단 B1~B5 재현을 시험으로 고정."""

    def _h(self):
        with open(os.path.join(self.root, "history.jsonl")) as f:
            return f.read()

    def _three(self):
        out = []
        for i, c in enumerate(("a", "b", "c")):
            self.put("ledger/shadow_equity.csv", EQ + f"2026-01-0{6 + i},10{i}\n")
            out.append(copyset.build(self.src, c * 40, self.root, now=i))
        return out

    def test_b1_history_failure_never_points_to_wrong_set(self):
        A, B, C = self._three()
        copyset.activate(self.root, A)
        copyset.activate(self.root, B)
        with mock.patch.object(copyset, "_hist", side_effect=OSError(28, "ENOSPC")):
            with self.assertRaises(OSError):
                copyset.activate(self.root, C)
        self.assertEqual(copyset.current(self.root), B[:12])          # 기록 실패면 교체 안 함
        self.assertEqual(copyset.rollback(self.root), A[:12])          # 직전은 current 에 같이 있어 틀리지 않음

    def test_b1_rollback_does_not_need_history(self):
        A, B, _ = self._three()
        copyset.activate(self.root, A)
        copyset.activate(self.root, B)
        os.unlink(os.path.join(self.root, "history.jsonl"))
        self.assertEqual(copyset.rollback(self.root), A[:12])

    def test_b2_broken_history_line_does_not_block(self):
        A, B, _ = self._three()
        copyset.activate(self.root, A)
        with open(os.path.join(self.root, "history.jsonl"), "a") as f:
            f.write('{"op": "activ')   # 반쪽 줄(개행 없음)
        copyset.activate(self.root, B)
        self.assertEqual(copyset.rollback(self.root), A[:12])
        lines = self._h().split("\n")
        self.assertEqual(sum(1 for x in lines if x.startswith('{"at"') and "activate" in x), 2)   # 새 기록은 별도 줄
        self.assertEqual(sum(1 for x in lines if x.startswith('{"at"') and "rollback" in x), 1)   # 되돌리기도 감사 기록

    def test_b4_result_write_failure_leaves_no_blocking_file(self):
        os.mkdir(os.path.join(self.root, "results"))
        A = self.build()
        copyset.activate(self.root, A)
        with mock.patch("hq_c3copy.replay.json.dump", side_effect=OSError(28, "ENOSPC")):
            with self.assertRaises(OSError):
                replay.run(self.root)
        self.assertEqual(os.listdir(os.path.join(self.root, "results")), [])
        self.assertEqual(replay.run(self.root)["verdict"], "CONSISTENT")   # 다시 하면 된다

    def test_b5_run_only_active_set(self):
        os.mkdir(os.path.join(self.root, "results"))
        A, B, _ = self._three()
        copyset.activate(self.root, A)
        for bad in (B[:12], "../sets/" + A[:12], "x" * 12, ""):
            with self.assertRaises(copyset.CopyError):
                replay.run(self.root, bad)
        self.assertEqual(os.listdir(os.path.join(self.root, "results")), [])

    def test_a1_corrupt_current_refuses_activate_and_rollback(self):
        A, B, C = self._three()
        copyset.activate(self.root, A)
        copyset.activate(self.root, B)
        open(os.path.join(self.root, "current"), "w").write("garbage\n")
        for fn in (lambda: copyset.activate(self.root, C), lambda: copyset.rollback(self.root)):
            with self.assertRaises(copyset.CopyError):
                fn()
        self.assertEqual(open(os.path.join(self.root, "current")).read(), "garbage\n")   # 덮어쓰지 않음

    def test_a4_run_waits_for_activate_lock(self):
        import threading
        os.mkdir(os.path.join(self.root, "results"))
        A = self.build()
        copyset.activate(self.root, A)
        done = []
        with copyset._lock(self.root):
            t = threading.Thread(target=lambda: done.append(replay.run(self.root)))
            t.start()
            t.join(0.3)
            self.assertEqual(done, [])        # 잠금 동안 run 은 기다린다
        t.join(5)
        self.assertEqual(len(done), 1)

    def test_run_does_not_need_write_access_to_lock(self):
        os.mkdir(os.path.join(self.root, "results"))
        A = self.build()
        copyset.activate(self.root, A)
        os.chmod(os.path.join(self.root, ".lock"), 0o444)
        self.assertEqual(replay.run(self.root)["verdict"], "CONSISTENT")

    def test_a5_lock_gives_up_with_error(self):
        A = self.build()
        copyset.activate(self.root, A)
        import fcntl
        fd = os.open(os.path.join(self.root, ".lock"), os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        orig = copyset.time.monotonic
        t = [0.0]
        calls = []

        def fake():
            calls.append(1)
            t[0] += 20
            return t[0]
        try:
            with mock.patch.object(copyset.time, "monotonic", fake), mock.patch.object(copyset.time, "sleep", lambda s: None):
                with self.assertRaises(copyset.CopyError):
                    copyset.rollback(self.root)
            self.assertLessEqual(len(calls), 4)   # 30초 제한이 실제로 걸림(수천 번 돌지 않음)
        finally:
            os.close(fd)

    def test_pinned_digest_mismatch_refused(self):
        A, B, _ = self._three()
        with self.assertRaises(copyset.CopyError):
            copyset.activate(self.root, B[:12] + A[12:])

    def test_world_writable_set_refused(self):
        A = self.build()
        os.chmod(os.path.join(self.root, "sets", A[:12], "files"), 0o777)
        with self.assertRaises(copyset.CopyError):
            copyset.activate(self.root, A)

    def test_concurrent_activate_serialized(self):
        import threading
        A, B, C = self._three()
        copyset.activate(self.root, A)
        errs = []

        def go(x):
            try:
                copyset.activate(self.root, x)
            except BaseException as e:
                errs.append(e)
        ts = [threading.Thread(target=go, args=(x,)) for x in (B, C)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errs, [])
        cur, prev = copyset._state(self.root)
        self.assertIn(cur, (B[:12], C[:12]))
        self.assertIn(prev, (B[:12], C[:12], A[:12]))
        self.assertNotEqual(cur, prev)
        rows = [__import__("json").loads(x) for x in self._h().split("\n") if x.startswith('{"at"')]
        self.assertEqual(rows[-1]["to"], cur)                 # 마지막 기록 = 실제 마지막 교체
        self.assertEqual(rows[-1]["from"], prev)


class TestReplay(Base):
    def test_consistent_and_labelled_and_separate(self):
        os.mkdir(os.path.join(self.root, "results"))
        A = self.build()
        a = A[:12]
        copyset.activate(self.root, A)
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network")), \
                mock.patch.object(socket, "create_connection", side_effect=AssertionError("network")):
            r = replay.run(self.root)
        self.assertEqual(r["verdict"], "CONSISTENT")
        self.assertEqual((r["closed_rows"], r["open_or_other_rows"], r["mismatched_rows"]), (2, 1, 0))
        self.assertEqual(r["label"], copyset.LABEL)
        out = os.path.join(self.root, "results", f"copy-{a}.json")
        self.assertTrue(os.path.isfile(out))
        self.assertFalse(os.stat(out).st_mode & stat.S_IWUSR)
        self.assertEqual(sorted(os.listdir(self.src + "/ledger")), ["shadow_book.csv", "shadow_equity.csv"])   # 원본 폴더에 새 파일 없음
        with self.assertRaises(copyset.CopyError):   # 같은 묶음 결과 덮어쓰기 거부
            replay.run(self.root)

    def test_deterministic_digest(self):
        os.mkdir(os.path.join(self.root, "results"))
        A = self.build()
        copyset.activate(self.root, A)
        r1 = replay.run(self.root)
        other = tempfile.mkdtemp(dir=self.tmp.name)
        copyset.build(self.src, COMMIT, other, now=77)
        os.mkdir(os.path.join(other, "results"))
        copyset.activate(other, A)
        self.assertEqual(replay.run(other)["result_digest"], r1["result_digest"])

    def test_detects_wrong_values(self):
        bad = BOOK.replace("-100.0,-1.0", "-90.0,-1.0")
        r = replay.replay(bad.encode(), EQ.encode())
        self.assertEqual(r["verdict"], "MISMATCH")
        self.assertEqual(r["mismatched_rows"], 1)
        self.assertIn("손익", r["mismatches"][0]["why"])
        r = replay.replay(BOOK.replace("100.0,2026-01-05", "50.0,2026-01-05").encode(), EQ.encode())
        self.assertIn("위험액", r["mismatches"][0]["why"])
        r = replay.replay(BOOK.replace("20.0,2.0", "20.0,3.0").encode(), EQ.encode())
        self.assertIn("R 배수", r["mismatches"][0]["why"])

    def test_b3_nonfinite_and_empty_never_consistent(self):
        for book in (BOOK.replace("-100.0,-1.0", "nan,-1.0"), BOOK.replace("-100.0,-1.0", "nan,nan"),
                     BOOK.replace("10.0,9.0,12.0,100,100.0", "nan,nan,nan,nan,nan"),
                     BOOK.replace("-100.0,-1.0", "inf,-1.0")):
            r = replay.replay(book.encode(), EQ.encode())
            self.assertEqual(r["verdict"], "MISMATCH", book)
        for eq in (b"", b"date,equity\n", b"date,equity\n2026-01-02,nan\n", b"date,equity\n2026-01-02,-5\n",
                   b"date,equity\n2026-01-02,inf\n"):
            self.assertEqual(replay.replay(BOOK.encode(), eq)["verdict"], "MISMATCH", eq)

    def test_r5_strict_cases(self):
        dup = BOOK + "t1,AAA,S,2026-01-01,closed,2026-01-02,10.0,9.0,12.0,100,100.0,2026-01-05,9.0,x,-100.0,-1.0\n"
        self.assertIn("중복", replay.replay(dup.encode(), EQ.encode())["mismatches"][-1]["why"])
        self.assertEqual(replay.replay(BOOK.replace("closed", "Closed", 1).encode(), EQ.encode())["verdict"], "MISMATCH")
        neg = BOOK.replace("10.0,9.0,12.0,100,100.0,2026-01-05,9.0,x,-100.0,-1.0", "10.0,11.0,12.0,-100,100.0,2026-01-05,9.0,x,100.0,1.0")
        self.assertEqual(replay.replay(neg.encode(), EQ.encode())["verdict"], "MISMATCH")
        big = BOOK.replace("10.0,9.0,12.0,100,100.0,2026-01-05,9.0,x,-100.0,-1.0", "10.0,9.0,12.0,1000000,1000000.0,2026-01-05,9.0,x,-1000000.0,-1.0")
        self.assertEqual(replay.replay(big.encode(), EQ.encode())["verdict"], "CONSISTENT")   # 정확히 맞으면 큰 수량도 통과
        off = big.replace("-1000000.0,-1.0", "-999990.0,-1.0")
        self.assertEqual(replay.replay(off.encode(), EQ.encode())["verdict"], "MISMATCH")      # 오차는 수량에 비례해 커지지 않음

    def test_a8_strict_numbers(self):
        for bad in ("1_00.0", "١٢", "nan", "inf", "-Infinity", "0x10"):
            r = replay.replay(BOOK.replace("-100.0,-1.0", bad + ",-1.0").encode(), EQ.encode())
            self.assertEqual(r["verdict"], "MISMATCH", bad)
        self.assertEqual(replay.replay(BOOK.replace("12.0,100,100.0,2026-01-05,9.0", "12.0,100,100.0,2026-01-05,-5.0").encode(), EQ.encode())["verdict"], "MISMATCH")
        self.assertEqual(replay.replay(BOOK.encode(), EQ.replace("2026-01-02", "٢٠٢٦-٠١-٠٢").encode())["verdict"], "MISMATCH")

    def test_a8_nonpositive_exit_or_stop(self):
        base = "10.0,9.0,12.0,100,100.0,2026-01-05,9.0,x,-100.0,-1.0"
        self.assertEqual(replay.replay(BOOK.replace(base, "10.0,9.0,12.0,100,100.0,2026-01-05,-5.0,x,-1500.0,-15.0").encode(), EQ.encode())["verdict"], "MISMATCH")
        self.assertEqual(replay.replay(BOOK.replace(base, "10.0,-5.0,12.0,100,1500.0,2026-01-05,9.0,x,-100.0,-0.07").encode(), EQ.encode())["verdict"], "MISMATCH")

    def test_a9_any_error_is_exit_4_not_1(self):
        from hq_c3copy.__main__ import main
        os.mkdir(os.path.join(self.root, "results"))
        self.assertEqual(main(["build", self.src, COMMIT, self.root]), 0)
        dig = [d for d in os.listdir(os.path.join(self.root, "sets"))][0]
        man = copyset.verify(os.path.join(self.root, "sets", dig))[0]
        copyset.activate(self.root, man["digest"])
        with mock.patch("hq_c3copy.replay.replay", side_effect=__import__("csv").Error("field larger")):
            self.assertEqual(main(["run", self.root]), 4)

    def test_pending_is_skipped_unknown_status_is_not(self):
        pend = BOOK.replace("open,2026-01-02", "pending,2026-01-02")
        self.assertEqual(replay.replay(pend.encode(), EQ.encode())["verdict"], "CONSISTENT")
        self.assertEqual(replay.replay(BOOK.replace("open,2026-01-02", "weird,2026-01-02").encode(), EQ.encode())["verdict"], "MISMATCH")

    def test_bad_shapes_do_not_pass(self):
        self.assertEqual(replay.replay(BOOK.encode(), b"date,equity\n2026-01-05,1\n2026-01-02,2\n")["verdict"], "MISMATCH")
        self.assertEqual(replay.replay(BOOK.encode(), b"date,equity\n2026-01-05,1\n2026-01-05,2\n")["verdict"], "MISMATCH")
        self.assertEqual(replay.replay(BOOK.encode(), b"date,equity\n2026-01-05,abc\n")["verdict"], "MISMATCH")
        self.assertEqual(replay.replay(BOOK.replace("closed", "open").encode(), EQ.encode())["verdict"], "MISMATCH")   # 닫힌 거래 0건 = 통과 아님
        r = replay.replay(BOOK.replace("-100.0,-1.0", "abc,-1.0").encode(), EQ.encode())
        self.assertEqual(r["verdict"], "MISMATCH")
        r = replay.replay(BOOK.replace("-100.0,-1.0", ",-1.0").encode(), EQ.encode())
        self.assertIn("빈 칸", r["mismatches"][0]["why"])

    def test_cli_exit_codes(self):
        from hq_c3copy.__main__ import main
        self.assertEqual(main([]), 2)
        self.assertEqual(main(["run", self.root]), 3)
        self.assertEqual(main(["build", self.src, COMMIT, self.root]), 0)
        dig = copyset._digest([{"path": e["path"], "sha256": e["sha256"], "size": e["size"]} for e in
                               copyset.verify(os.path.join(self.root, "sets", os.listdir(os.path.join(self.root, "sets"))[0]))[0]["files"]], COMMIT)
        os.mkdir(os.path.join(self.root, "results"))
        self.assertEqual(main(["activate", self.root, dig[:12]]), 3)   # 64자 전체가 아니면 거부
        self.assertEqual(main(["activate", self.root, dig]), 0)
        self.assertEqual(main(["run", self.root]), 0)
        self.assertEqual(main(["run", self.root]), 3)   # 같은 묶음 결과 덮어쓰기 거부


if __name__ == "__main__":
    unittest.main()
