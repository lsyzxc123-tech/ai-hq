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
        a = self.build()[:12]
        self.assertIsNone(copyset.activate(self.root, a, now=1))
        self.assertEqual(copyset.current(self.root), a)
        self.put("ledger/shadow_equity.csv", EQ + "2026-01-06,102\n")
        b = copyset.build(self.src, "b" * 40, self.root, now=2)[:12]
        self.assertEqual(copyset.activate(self.root, b, now=3), a)
        self.assertEqual(copyset.current(self.root), b)
        self.assertEqual(copyset.rollback(self.root, now=4), a)
        self.assertEqual(copyset.current(self.root), a)
        with self.assertRaises(copyset.CopyError):   # a 는 처음 활성이라 더 되돌릴 곳 없음
            copyset.rollback(self.root)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "sets", b)))   # 교체된 묶음은 지워지지 않음

    def test_activate_refuses_tampered_or_bad_digest(self):
        a = self.build()[:12]
        f = os.path.join(self.root, "sets", a, "files/ledger/shadow_book.csv")
        os.chmod(f, 0o644)
        open(f, "a").write("x")
        with self.assertRaises(copyset.CopyError):
            copyset.activate(self.root, a)
        self.assertIsNone(copyset.current(self.root))
        for bad in ("../x", "A" * 12, "short", a + "\n"):
            with self.assertRaises(copyset.CopyError):
                copyset.activate(self.root, bad)

    def test_rollback_refuses_if_previous_tampered(self):
        a = self.build()[:12]
        copyset.activate(self.root, a)
        self.put("ledger/shadow_equity.csv", EQ + "2026-01-06,102\n")
        b = copyset.build(self.src, "b" * 40, self.root)[:12]
        copyset.activate(self.root, b)
        f = os.path.join(self.root, "sets", a, "files/ledger/shadow_book.csv")
        os.chmod(f, 0o644)
        open(f, "a").write("x")
        with self.assertRaises(copyset.CopyError):
            copyset.rollback(self.root)
        self.assertEqual(copyset.current(self.root), b)

    def test_current_file_garbage_ignored(self):
        open(os.path.join(self.root, "current"), "w").write("../../etc\n")
        self.assertIsNone(copyset.current(self.root))
        with self.assertRaises(copyset.CopyError):
            replay.run(self.root)


class TestReplay(Base):
    def test_consistent_and_labelled_and_separate(self):
        a = self.build()[:12]
        copyset.activate(self.root, a)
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
        a = self.build()[:12]
        copyset.activate(self.root, a)
        r1 = replay.run(self.root)
        other = tempfile.mkdtemp(dir=self.tmp.name)
        copyset.build(self.src, COMMIT, other, now=77)
        copyset.activate(other, a)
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
        dig = os.listdir(os.path.join(self.root, "sets"))[0]
        self.assertEqual(main(["activate", self.root, dig]), 0)
        self.assertEqual(main(["run", self.root]), 0)
        self.assertEqual(main(["run", self.root]), 3)   # 같은 묶음 결과 덮어쓰기 거부


if __name__ == "__main__":
    unittest.main()
