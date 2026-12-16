"""G-P6-SIGN (합성): 장부 정정·수기 항목이 승인자 본인 서명 없이는 안 들어가고, 저장은 덧붙이기 전용 해시 사슬."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hq_core.finance import CONTRACT
from hq_core.finance_store import SignedStore
from hq_core.policy import sign

KEY, OTHER = b"k" * 32, b"o" * 32
INSTANCE = "inst-1"


def entry(eid="e1", amount=100, source="hub_settlement", approver=None, corrects=None, ref=None):
    return {"contract": CONTRACT, "entry_id": eid, "unit": "securities", "at": 1_800_000_000_000, "category": "model_api",
            "amount": amount, "source": source, "ref": ref or "job:%s:1" % eid, "corrects": corrects,
            "approved_by": approver, "note": "합성"}


class Store(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name) / "fin.jsonl"
        self.audit = []

    def open(self, **kw):
        return SignedStore(self.path, INSTANCE, {"owner": KEY}, ["owner"], on_append=lambda k, d: self.audit.append((k, d)), **kw)

    def signed(self, e, nonce="n1", key=KEY, instance=INSTANCE):
        return {"nonce": nonce, "sig": sign(key, "fin_entry", e, nonce, instance)}

    def test_unsigned_settlement_ok_but_corrections_and_manual_need_the_approvers_own_signature(self):
        s = self.open()
        self.assertEqual(s.add(entry("e1")), "stored")
        fix = entry("e2", 90, approver="owner", corrects="e1")
        for bad in ({}, self.signed(fix, key=OTHER), self.signed(fix, instance="other-host"),
                    self.signed(entry("e2", 91, approver="owner", corrects="e1"))):     # 없음·남의 키·다른 호스트·다른 내용
            with self.assertRaises(PermissionError):
                s.add(fix, **bad)
        self.assertEqual(s.n, 1)
        self.assertEqual(s.add(fix, **self.signed(fix)), "stored")
        self.assertEqual([e["entry_id"] for e in s.ledger.live()], ["e2"])

    def test_nonce_cannot_be_replayed_and_unsigned_entry_cannot_carry_a_signature(self):
        s = self.open()
        a = entry("m1", source="manual", approver="owner")
        s.add(a, **self.signed(a, "n9"))
        b = entry("m2", source="manual", approver="owner")
        with self.assertRaises(PermissionError):
            s.add(b, **self.signed(b, "n9"))
        with self.assertRaises(PermissionError):
            s.add(entry("e5"), nonce="x", sig="y")

    def test_reopen_replays_everything_and_audit_hook_gets_each_line(self):
        s = self.open()
        s.add(entry("e1"))
        fix = entry("e2", 90, approver="owner", corrects="e1")
        s.add(fix, **self.signed(fix))
        self.assertEqual([k for k, _ in self.audit], ["finance_entry"] * 2)
        r = self.open()
        self.assertEqual((r.n, r.head), (s.n, s.head))
        self.assertEqual(r.ledger.trail("e2"), ["e1", "e2"])
        self.assertEqual(r.add(entry("e1")), "duplicate")
        self.assertEqual(r.n, 2)                                               # 같은 줄을 다시 쓰지 않음

    def test_tampering_is_found_on_open(self):
        s = self.open()
        for i in range(3):
            s.add(entry("e%d" % i))
        good = self.path.read_text(encoding="utf-8")
        lines = good.splitlines()
        edits = {"changed": [lines[0].replace('"amount":100', '"amount":1'), *lines[1:]],
                 "removed middle": [lines[0], lines[2]],
                 "reordered": [lines[1], lines[0], lines[2]]}
        for name, ls in edits.items():
            self.path.write_text("\n".join(ls) + "\n", encoding="utf-8")
            with self.assertRaises(ValueError, msg=name):
                self.open()
        self.path.write_text(good[:-5], encoding="utf-8")                        # 반쪽 줄
        with self.assertRaises(ValueError):
            self.open()
        self.path.write_text(good, encoding="utf-8")
        self.assertEqual(self.open().n, 3)

    def test_cut_tail_and_full_rewrite_need_the_head_kept_elsewhere(self):
        s = self.open()
        for i in range(3):
            s.add(entry("e%d" % i))
        head = (s.n, s.head)
        self.path.write_text("\n".join(self.path.read_text(encoding="utf-8").splitlines()[:2]) + "\n", encoding="utf-8")
        self.assertEqual(self.open().n, 2)                                       # 사슬만으로는 못 잡음
        with self.assertRaises(ValueError):
            self.open(expected_head=head)                                         # 밖에 둔 머리는 잡음

    def test_write_failure_leaves_file_and_memory_unchanged(self):
        s = self.open()
        s.add(entry("e1"))
        before = self.path.read_bytes()
        with mock.patch("hq_core.finance_store.os.write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                s.add(entry("e2"))
        self.assertEqual((self.path.read_bytes(), s.n, list(s.ledger.entries)), (before, 1, ["e1"]))
        self.assertEqual(s.add(entry("e2")), "stored")

    def test_two_writers_cannot_fork_the_chain(self):
        a, b = self.open(), self.open()
        a.add(entry("e1"))
        with self.assertRaises(RuntimeError):
            b.add(entry("e2"))

    def test_refused_entries_are_never_written(self):
        s = self.open()
        s.add(entry("e1"))
        before = self.path.read_bytes()
        orphan = entry("e9", approver="owner", corrects="nope")
        with self.assertRaises(ValueError):
            s.add(orphan, **self.signed(orphan, "n3"))
        self.assertEqual(self.path.read_bytes(), before)

    def test_only_appends_never_rewrites(self):
        s = self.open()
        sizes = []
        for i in range(4):
            s.add(entry("e%d" % i))
            sizes.append(self.path.stat().st_size)
        self.assertEqual(sizes, sorted(set(sizes)))
        first = self.path.read_text(encoding="utf-8").splitlines()[0]
        s.add(entry("e9"))
        self.assertEqual(self.path.read_text(encoding="utf-8").splitlines()[0], first)

    def test_link_path_refused(self):
        real = self.path.with_name("real.jsonl")
        real.write_text("")
        try:
            os.symlink(real, self.path)
        except (OSError, NotImplementedError):
            self.skipTest("symlink 불가")
        with self.assertRaises(ValueError):
            self.open()


if __name__ == "__main__":
    unittest.main()
