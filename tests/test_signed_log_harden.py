"""SignedLog 보강 (합성): 사슬 HMAC·strict·부분 쓰기 복구·파일 잠금·on_append 실패·JSON 왕복."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from hq_core.policy import canonical, sign
from hq_core.signed_log import GENESIS, SignedLog, _digest

KEY, CHAIN = b"k" * 32, b"c" * 32


class Log(SignedLog):
    op = "t_entry"
    event = "t_entry"

    def _fresh(self, replay):
        return []

    def _replay(self, target, entry):
        if entry in target:
            return "duplicate"
        target.append(entry)
        return "stored"

    def _signer_of(self, entry):
        return entry.get("by")


class Harden(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name) / "log.jsonl"

    def open(self, **kw):
        return Log(self.path, "inst", {"a": KEY}, **kw)

    def put(self, s, n, by="a"):
        e = {"v": n, "by": by} if by else {"v": n}
        if by:
            return s.add(e, nonce="n%d" % n, sig=sign(KEY, "t_entry", e, "n%d" % n, "inst"))
        return s.add(e)

    # ---- chain mac / strict ----
    def test_chain_mac_stops_a_forged_unsigned_line_and_a_rebuilt_chain(self):
        s = self.open(chain_key=CHAIN)
        self.put(s, 1)
        self.put(s, 2, by=None)                                   # 서명자 없는 줄 (Hub 정산 같은 것)
        self.open(chain_key=CHAIN)                                # 정상은 열림
        rows = [json.loads(x) for x in self.path.read_text().splitlines()]
        forged = {"seq": 3, "prev": rows[-1]["hash"], "entry": {"v": 99}, "nonce": None, "sig": None}
        forged["hash"] = _digest(forged)                          # 해시는 키가 없어도 계산 가능
        with open(self.path, "a") as h:
            h.write(canonical(forged) + "\n")
        with self.assertRaises(PermissionError):
            self.open(chain_key=CHAIN)                            # 사슬 키 없는 줄은 mac 이 없다
        # 사슬 전체를 다시 만들어도 mac 이 틀림
        self.path.write_text("")
        for i, r in enumerate(rows[:1], 1):
            r.pop("mac", None)
            r["hash"] = _digest(r)
            with open(self.path, "a") as h:
                h.write(canonical(r) + "\n")
        with self.assertRaises(PermissionError):
            self.open(chain_key=CHAIN)

    def test_wrong_chain_key_or_unexpected_mac_is_refused(self):
        s = self.open(chain_key=CHAIN)
        self.put(s, 1)
        with self.assertRaises(PermissionError):
            self.open(chain_key=b"x" * 32)
        with self.assertRaises(PermissionError):
            self.open()                                           # mac 이 있는데 키 없이 열기

    def test_strict_needs_chain_key_and_expected_head(self):
        for kw in ({}, {"chain_key": CHAIN}, {"expected_head": (0, GENESIS)}):
            with self.assertRaises(ValueError):
                self.open(strict=True, **kw)
        s = self.open(strict=True, chain_key=CHAIN, expected_head=(0, GENESIS))
        self.assertEqual(self.put(s, 1), "stored")
        self.open(strict=True, chain_key=CHAIN, expected_head=(s.n, s.head))
        with self.assertRaises(ValueError):                       # 끝이 잘림
            self.open(strict=True, chain_key=CHAIN, expected_head=(s.n + 1, s.head))

    def test_bad_expected_head_or_chain_key_shape(self):
        for bad in ("x", (1,), (True, "h"), (-1, "h"), (1, 2)):
            with self.assertRaises(ValueError):
                self.open(expected_head=bad)
        with self.assertRaises(ValueError):
            self.open(chain_key=b"short")

    # ---- partial writes ----
    def test_failed_write_leaves_the_file_as_it_was_and_the_store_usable(self):
        s = self.open()
        self.put(s, 1)
        before = self.path.read_bytes()
        real = os.write

        def half(fd, data):
            real(fd, bytes(data[:len(data) // 2]))
            raise OSError("disk full")
        with mock.patch("hq_core.signed_log.os.write", half):
            with self.assertRaises(OSError):
                self.put(s, 2)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual((s.n, len(s.state)), (1, 1))
        self.assertEqual(self.put(s, 2), "stored")                # 같은 nonce 로 다시 가능 (아직 안 쓴 것)
        self.assertEqual(len(self.open().state), 2)

    def test_short_writes_are_completed(self):
        s = self.open()
        real = os.write
        with mock.patch("hq_core.signed_log.os.write", lambda fd, data: real(fd, bytes(data[:7]))):
            self.put(s, 1)
        self.assertEqual(len(self.open().state), 1)

    # ---- torn tail ----
    def test_torn_tail_is_repaired_only_by_the_explicit_step_and_only_if_the_rest_verifies(self):
        s = self.open()
        self.put(s, 1)
        good = self.path.read_bytes()
        with open(self.path, "ab") as h:
            h.write(b'{"seq":2,"prev":"abc')                     # 전원이 나가 반쯤 쓴 줄
        with self.assertRaises(ValueError):
            self.open()                                           # 열기만으로는 고치지 않음
        r = Log.__new__(Log)
        r.__dict__.update(s.__dict__)
        self.assertEqual(r.repair_incomplete_tail(), len(b'{"seq":2,"prev":"abc'))
        self.assertEqual(self.path.read_bytes(), good)
        self.assertTrue(Path(str(self.path) + ".torn").exists())  # 조각은 증거로 남김
        self.assertEqual(self.put(self.open(), 2), "stored")
        self.assertEqual(r.repair_incomplete_tail(), 0)           # 할 일 없음

    def test_a_whole_last_line_missing_only_its_newline_is_kept(self):
        s = self.open()
        self.put(s, 1)
        self.put(s, 2)
        self.path.write_bytes(self.path.read_bytes()[:-1])        # 마지막 줄의 줄바꿈만 없음
        with self.assertRaises(ValueError):
            self.open()
        self.assertEqual(s.repair_incomplete_tail(), 1)
        self.assertEqual(len(self.open().state), 2)               # 항목을 버리지 않음
        self.assertFalse(Path(str(self.path) + ".torn").exists())

    def test_repair_refuses_when_the_complete_lines_are_damaged(self):
        s = self.open()
        self.put(s, 1)
        self.put(s, 2)
        text = self.path.read_text().replace('"v":1', '"v":7', 1)
        self.path.write_text(text + '{"seq":3')
        with self.assertRaises(ValueError):
            s.repair_incomplete_tail()
        self.assertTrue(self.path.read_text().endswith('{"seq":3'))      # 손대지 않음

    # ---- lock ----
    def test_second_writer_waits_for_the_lock(self):
        a, b = self.open(), self.open()
        done = []
        with a._lock():
            t = threading.Thread(target=lambda: done.append(self.put(b, 1)))
            t.start()
            time.sleep(0.3)
            self.assertEqual(done, [])                            # 잠금이 풀리기 전엔 못 씀
        t.join(5)
        self.assertEqual(done, ["stored"])

    def test_writer_that_lost_the_race_is_refused_not_forked(self):
        a, b = self.open(), self.open()
        self.put(a, 1)
        with self.assertRaises(RuntimeError):
            self.put(b, 2)                                        # b 는 낡은 상태 → 다시 열라고 거부
        self.assertEqual(len(self.open().state), 1)

    # ---- on_append / JSON ----
    def test_on_append_failure_does_not_make_the_stored_line_look_failed(self):
        def boom(kind, detail):
            raise RuntimeError("audit down")
        s = self.open(on_append=boom)
        self.assertEqual(self.put(s, 1), "stored")
        self.assertIn("audit down", s.append_error)
        self.assertEqual(len(self.open().state), 1)

    def test_only_plain_json_entries_and_the_caller_keeps_no_handle(self):
        s = self.open()
        for bad in ({1: "x"}, {"v": {1, 2}}, {"v": b"x"}, {"v": (1, object())}):
            with self.assertRaises(ValueError):
                s.add(bad)
        with self.assertRaises(ValueError):
            s.add({"v": float("nan")})
        s.add({"k": (1, 2)})
        self.assertEqual(s.add({"k": [1, 2]}), "duplicate")       # 튜플은 저장 때 리스트가 되므로 같은 항목
        self.assertEqual(len(self.open().state), 1)               # 다시 열어도 열림
        e = {"v": [1, 2]}
        s.add(e)
        e["v"].append(3)                                          # 저장 뒤 호출자가 바꿔도
        self.assertEqual(s.state[1], {"v": [1, 2]})               # 메모리 상태는 그대로
        self.assertEqual(self.open().state, s.state)


if __name__ == "__main__":
    unittest.main()
