"""A4 승인 통제 fail-closed 합성 시험 (docs/A4_FAILCLOSED_SPEC.md): python -m unittest tests.test_ledger_a4
임시 폴더·가짜 id 만 쓴다. 실제 기록판·키·네트워크 없음. 통과해도 운영 검증이 아니다 (claim 을 안 부르는 실행 길은 S4 전까지 못 막음)."""
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import ledger  # noqa: E402

SHA, SHA2 = "a" * 40, "b" * 40
MSG, MSG2 = "cmsg_TESTUSER0000000000000001", "cmsg_TESTUSER0000000000000002"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
AT, EXP = "2026-12-09T11:00:00Z", "2026-12-10T11:00:00Z"
T, TG = "t1", "ai-hq#152"


def appr(task=T, msg=MSG, decision="승인", actor="user", sha=SHA, target=TG, cost=0, expires=EXP, req="req1", provenance="chat_cited"):
    return ledger.approval_entry(task, msg, req, decision, actor, target, sha, "범위", cost, expires, at=AT, provenance=provenance)


def forge(path, entry):
    """손으로 쓴 줄: 사슬 해시는 다시 계산해 맞춘다 (verify 는 통과, 내용 검증만이 막을 수 있음)."""
    rows = ledger.read(path)
    prev = rows[-1]["hash"] if rows else ledger.GENESIS
    row = {"seq": len(rows) + 1, **entry, "prev": prev}
    row["hash"] = ledger._digest(prev, row)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "ledger.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def claim(self, attempt="r1", sha=SHA, now=NOW, task=T, cost=0):
        return ledger.claim_at(task, TG, sha, attempt, cost, now, path=self.path)

    def chk(self, **kw):
        return ledger.check_at(kw.get("task", T), TG, kw.get("sha", SHA), kw.get("now", NOW), path=self.path, cost=kw.get("cost", 0))

    def cli(self, *args):
        return subprocess.run([sys.executable, str(HQ / "dashboard" / "ledger.py"), *args], capture_output=True, text=True,
                              env={**os.environ, "HQ_INBOX": self.dir.name})


class Forgery(Base):
    def test_hand_written_bad_rows_blocked(self):
        for name, mut in [("nan", {"cost_usd": float("nan")}), ("neg", {"cost_usd": -1}), ("bool", {"cost_usd": True}),
                          ("long", {"expires": "2026-12-20T11:00:00Z"}), ("key", {"key": "c:a:forged"}),
                          ("decision", {"decision": "아무거나"}), ("unicode_sha", {"sha": "a" * 39 + "٣"}),
                          ("badmsg", {"msg": "cmsg_x"}), ("nocost", {"cost_usd": None})]:
            with self.subTest(name):
                p = Path(self.dir.name) / f"{name}.jsonl"
                row = {**appr(), **mut}
                forge(p, row)
                ok, why = ledger.check_at(T, TG, row["sha"] if name != "unicode_sha" else SHA, NOW, path=p, cost=5)
                self.assertFalse(ok, why)
                self.assertFalse(ledger.claim_at(T, TG, SHA, "r1", 5, NOW, path=p)[0])

    def test_nan_cost_cannot_pass_range(self):
        forge(self.path, {**appr(), "cost_usd": float("nan")})
        self.assertFalse(self.chk(cost=9999)[0])

    def test_bad_row_is_not_ignored_even_with_good_one(self):
        ledger.record(appr(), self.path)
        forge(self.path, {**appr(msg=MSG2, req="r2"), "cost_usd": -5})
        ok, why = self.chk()
        self.assertFalse(ok)
        self.assertIn("형식 불량", why)

    def test_ai_recommendation_never_approves(self):
        ledger.record(appr(actor="ai", msg=""), self.path)
        self.assertFalse(self.chk()[0])
        ledger.record(appr(provenance="UNVERIFIED", req="past"), self.path)
        self.assertFalse(self.chk()[0])

    def test_other_task_approval_not_usable(self):
        ledger.record(appr(task="other"), self.path)
        self.assertFalse(self.chk()[0])

    def test_approval_written_after_claim_is_violation(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim()[0])
        # 승인 줄을 claim 뒤에 새로 써서 사후 합리화: audit 가 claim 시점 기준으로 다시 확인
        a = ledger.audit(self.path)
        self.assertEqual((a["violations"], a["unclaimed"]), ([], []))
        p = Path(self.dir.name) / "post.jsonl"
        forge(p, {**ledger.attempt_entry(T, "r1", "RUNNING", TG, SHA, at="2026-12-09T12:00:00Z"), "via": "claim", "approval_seq": 2,
                  "approval_msg": MSG, "cost_usd": 0.0})
        forge(p, appr())
        a = ledger.audit(p)
        self.assertEqual(len(a["violations"]), 1)


class Reuse(Base):
    def test_same_message_two_decisions(self):
        ledger.record(appr(), self.path)
        ledger.record(appr(task="t2", req="r2"), self.path)  # 같은 원문 id 를 다른 업무 승인에 재사용
        self.assertFalse(self.chk()[0])
        self.assertFalse(self.chk(task="t2")[0])

    def test_attempt_id_reuse_and_completed_repeat(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim("r1")[0])
        self.assertFalse(self.claim("r1")[0])
        ledger.finish(T, "r1", "COMPLETED", TG, SHA, path=self.path)
        self.assertFalse(self.claim("r2")[0])  # 같은 업무·SHA 는 한 번

    def test_corrected_approval_dead(self):
        ledger.record(appr(), self.path)
        ledger.record(ledger.correction_entry(1, "잘못", self.path), self.path)
        self.assertFalse(self.chk()[0])
        self.assertFalse(self.claim()[0])

    def test_sha_change_needs_new_approval(self):
        ledger.record(appr(), self.path)
        self.assertFalse(self.claim(sha=SHA2)[0])

    def test_expired(self):
        ledger.record(appr(), self.path)
        self.assertFalse(self.claim(now=datetime(2026, 12, 10, 11, 0, 1, tzinfo=timezone.utc))[0])


class Bypass(Base):
    def test_cli_attempt_running_refused(self):
        ledger.record(appr(), self.path)
        r = self.cli("attempt", "--task", T, "--attempt", "r1", "--state", "RUNNING", "--target", TG, "--sha", SHA)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual([x for x in ledger.read(self.path) if x.get("kind") == "실행"], [])

    def test_finish_without_claim_refused(self):
        ledger.record(appr(), self.path)
        for st in ("COMPLETED", "FAILED"):
            with self.assertRaises(ledger.LedgerError):
                ledger.finish(T, "r1", st, TG, SHA, path=self.path)
        r = self.cli("attempt", "--task", T, "--attempt", "r1", "--state", "COMPLETED", "--target", TG, "--sha", SHA)
        self.assertNotEqual(r.returncode, 0)

    def test_finish_wrong_sha_target_or_twice(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim()[0])
        with self.assertRaises(ledger.LedgerError):
            ledger.finish(T, "r1", "COMPLETED", TG, SHA2, path=self.path)
        with self.assertRaises(ledger.LedgerError):
            ledger.finish(T, "r1", "COMPLETED", "ai-hq#999", SHA, path=self.path)
        ledger.finish(T, "r1", "FAILED", TG, SHA, path=self.path)
        with self.assertRaises(ledger.LedgerError):
            ledger.finish(T, "r1", "COMPLETED", TG, SHA, path=self.path)

    def test_audit_counts_unclaimed_rows(self):
        ledger.record(appr(), self.path)
        ledger.record(ledger.attempt_entry(T, "sneak", "RUNNING", TG, SHA, at=AT), self.path)  # claim 을 안 거친 줄
        ledger.record(ledger.attempt_entry(T, "ghost", "COMPLETED", TG, SHA, at=AT), self.path)
        a = ledger.audit(self.path)
        self.assertEqual(len(a["unclaimed"]), 2)
        r = self.cli("audit")
        self.assertEqual(r.returncode, 1)

    def test_audit_clean_and_claim_records_basis(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim()[0])
        ledger.finish(T, "r1", "COMPLETED", TG, SHA, path=self.path)
        row = [x for x in ledger.read(self.path) if x.get("via") == "claim"][0]
        self.assertEqual((row["approval_seq"], row["approval_msg"]), (1, MSG))
        self.assertNotIn("actor_basis", row)  # assurance 칸은 D2 범위
        a = ledger.audit(self.path)
        self.assertEqual((a["claims"], a["replayed"], a["violations"], a["unclaimed"]), (1, 1, [], []))
        self.assertEqual(self.cli("audit").returncode, 0)

    def test_forged_claim_without_valid_approval_flagged(self):
        forge(self.path, {**ledger.attempt_entry(T, "r1", "RUNNING", TG, SHA, at=AT), "via": "claim", "approval_seq": 7,
                          "approval_msg": MSG, "cost_usd": 0.0})
        self.assertEqual(len(ledger.audit(self.path)["violations"]), 1)

    def test_review_d1_claim_without_basis_fields_is_violation(self):
        for extra in ({"via": "claim"}, {"via": "claim", "approval_seq": 1}, {"via": "claim", "cost_usd": 0.0}):
            p = Path(self.dir.name) / f"d1_{len(extra)}_{sorted(extra)[0]}.jsonl"
            ledger.record(ledger.attempt_entry(T, "x1", "RUNNING", TG, SHA, at=AT, extra=extra), p)
            ledger.finish(T, "x1", "COMPLETED", TG, SHA, path=p)  # 가드는 속아도
            a = ledger.audit(p)
            self.assertTrue(a["violations"], extra)  # audit 가 잡음
            self.assertEqual(ledger.audit.__name__, "audit")

    def test_review_d2_backdated_claim_flagged(self):
        ledger.record(appr(), self.path)
        ledger.record(ledger.attempt_entry(T, "r0", "RUNNING", "ai-hq#1", SHA2, at="2026-12-09T12:30:00Z"), self.path)
        forge(self.path, {**ledger.attempt_entry(T, "r1", "RUNNING", TG, SHA, at="2026-12-09T12:00:00Z"), "via": "claim",
                          "approval_seq": 1, "approval_msg": MSG, "cost_usd": 0.0})
        self.assertTrue(any("과거" in v["why"] for v in ledger.audit(self.path)["violations"]))

    def test_review_d3_non_chat_execution_row_counted(self):
        forge(self.path, {**ledger.attempt_entry(T, "r1", "COMPLETED", TG, SHA, at=AT), "source": "sync"})
        self.assertEqual(len(ledger.audit(self.path)["unclaimed"]), 1)

    def test_review_d4_double_terminal_flagged(self):
        ledger.record(appr(), self.path)
        self.assertTrue(self.claim()[0])
        ledger.finish(T, "r1", "FAILED", TG, SHA, path=self.path)
        ledger.record(ledger.attempt_entry(T, "r1", "COMPLETED", TG, SHA, at="2026-12-09T12:05:00Z"), self.path)
        self.assertTrue(any("두 번" in v["why"] for v in ledger.audit(self.path)["violations"]))

    def test_production_functions_take_no_clock(self):
        import inspect
        for fn in (ledger.claim, ledger.check, ledger.finish):
            self.assertNotIn("now", inspect.signature(fn).parameters)
        with self.assertRaises(TypeError):
            ledger.claim(T, TG, SHA, "r1", 0, path=self.path, now=NOW)  # type: ignore[call-arg]
        ledger.record(appr(expires="2026-12-09T20:00:00Z"), self.path)  # 이미 지난 만료 → 시스템 시계 기준으로 막힘
        self.assertFalse(ledger.claim(T, TG, SHA, "r1", 0, path=self.path)[0])

    def test_unicode_digit_target_and_time_rejected(self):
        with self.assertRaises(ledger.LedgerError):
            appr(target="ai-hq#١٥٢")
        with self.assertRaises(ledger.LedgerError):
            appr(expires="٢٠٢٦-12-10T11:00:00Z")


class Concurrency(Base):
    def test_only_one_of_many_claims_passes(self):
        ledger.record(appr(), self.path)
        res = []
        ts = [threading.Thread(target=lambda i=i: res.append(self.claim(f"c{i}")[0])) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sum(res), 1)
        self.assertEqual(ledger.audit(self.path)["violations"], [])


class FailClosed(Base):
    def test_everything_unknown_is_blocked(self):
        self.assertFalse(self.chk()[0])  # 기록판 없음
        self.assertFalse(self.claim()[0])
        self.assertFalse(self.path.exists() and ledger.read(self.path))
        ledger.record(appr(), self.path)
        self.assertFalse(self.chk(cost=None)[0])  # 비용 미지정
        self.assertFalse(self.chk(cost="UNKNOWN")[0])
        self.assertFalse(self.chk(cost=float("inf"))[0])
        self.assertFalse(self.chk(sha="abc")[0])
        self.assertFalse(self.claim(cost="x")[0])

    def test_broken_chain_blocks_claim_and_audit(self):
        ledger.record(appr(), self.path)
        txt = self.path.read_text(encoding="utf-8").replace("범위", "다른범위")
        self.path.write_text(txt, encoding="utf-8")
        self.assertFalse(self.claim()[0])
        a = ledger.audit(self.path)
        self.assertFalse(a["chain_ok"])
        self.assertTrue(a["violations"])

    def test_malformed_line_blocks(self):
        ledger.record(appr(), self.path)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write("{not json\n")
        self.assertFalse(self.claim()[0])

    def test_view_exposes_counts(self):
        ledger.record(appr(), self.path)
        ledger.record(ledger.attempt_entry(T, "sneak", "RUNNING", TG, SHA, at=AT), self.path)
        chain = ledger.view(self.path)[1][0]
        self.assertEqual((chain["claim_violations"], chain["unclaimed"]), (0, 1))


class FreezeUntouched(unittest.TestCase):
    def test_ledger_not_in_a2_frozen_files(self):
        import discover
        self.assertNotIn("dashboard/ledger.py", discover.DET_FILES)


if __name__ == "__main__":
    unittest.main()


class AssuranceD2(Base):
    """D2 (사용자 12-10): 승인 근거 수준 칸. 지금 입증되는 상태만 쓰고, 판정(check·claim)은 이 칸을 보지 않는다."""

    def test_new_rows_unsigned_old_rows_unknown_not_backfilled(self):
        new = appr()
        self.assertEqual(new["assurance"], "UNSIGNED")
        self.assertEqual(ledger.assurance_of({**new, "seq": 1}), "UNSIGNED")
        old = {k: v for k, v in new.items() if k != "assurance"}
        self.assertEqual(ledger.assurance_of({**old, "seq": 1}), "UNKNOWN")  # 근거 없이 UNSIGNED 로 소급 안 함
        self.assertEqual(ledger.assurance_of({"kind": "지시", "source": "chat"}), "UNKNOWN")

    def test_unprovable_states_are_invalid_not_trusted(self):
        for claimed in ("VERIFIED", "SIGNED_UNVERIFIED", "아무거나", None, 5):
            r = {**appr(), "assurance": claimed}
            self.assertEqual(ledger.assurance_of(r), "INVALID", claimed)
        self.assertEqual(ledger.assurance_of({**appr(), "cost_usd": float("nan")}), "INVALID")  # 형식 불량
        self.assertEqual(ledger.assurance_of({**appr(), "key": "forged"}), "INVALID")

    def test_five_states_exist_but_only_three_producible(self):
        self.assertEqual(set(ledger.ASSURANCE), {"UNKNOWN", "UNSIGNED", "SIGNED_UNVERIFIED", "VERIFIED", "INVALID"})
        seen = {ledger.assurance_of({**appr(), "assurance": v}) for v in ("UNSIGNED", "VERIFIED", "SIGNED_UNVERIFIED")}
        seen.add(ledger.assurance_of({k: v for k, v in appr().items() if k != "assurance"}))
        self.assertEqual(seen, {"UNSIGNED", "INVALID", "UNKNOWN"})  # VERIFIED·SIGNED_UNVERIFIED 는 만들 수 없음

    def test_decisions_identical_with_or_without_field(self):
        """하위 호환·롤백: 칸을 지워도(옛 코드가 보는 모양) 판정 결과가 같다. 칸의 값이 뭐든 판정에 안 쓰인다."""
        def scenarios(strip, junk=None):
            p = Path(self.dir.name) / f"s_{strip}_{junk}.jsonl"
            def mod(e):
                e = dict(e)
                if strip:
                    e.pop("assurance", None)
                if junk:
                    e["assurance"] = junk
                return e
            ledger.record(mod(appr()), p)
            out = [ledger.check_at(T, TG, SHA, NOW, path=p, cost=0), ledger.check_at(T, TG, SHA2, NOW, path=p, cost=0),
                   ledger.check_at(T, TG, SHA, NOW, path=p, cost=5)]
            out.append(ledger.claim_at(T, TG, SHA, "r1", 0, NOW, path=p))
            out.append(ledger.claim_at(T, TG, SHA, "r2", 0, NOW, path=p))
            return [(o[0], o[1].split(" (")[0].split("—")[0]) for o in out], ledger.verify(p)[0]
        base = scenarios(False)
        self.assertEqual(scenarios(True), base)
        self.assertEqual(scenarios(False, "UNSIGNED"), base)

    def test_old_reader_still_verifies_new_file(self):
        ledger.record(appr(), self.path)
        key_before = appr()["key"]
        self.assertEqual(key_before, ledger.read(self.path)[0]["key"])  # key·해시 사슬에 새 칸이 영향 없음(키 계산에 안 들어감)
        self.assertTrue(ledger.verify(self.path)[0])

    def test_view_and_counts(self):
        ledger.record(appr(), self.path)
        forge(self.path, {k: v for k, v in appr(msg=MSG2, req="r2").items() if k != "assurance"})
        forge(self.path, {**appr(msg="cmsg_TESTUSER0000000000000003", req="r3"), "assurance": "VERIFIED"})
        ev, chain = ledger.view(self.path)
        self.assertEqual([e["assurance"] for e in ev][::-1], ["UNSIGNED", "UNKNOWN", "INVALID"])
        self.assertEqual(chain[0]["assurance"], {"UNKNOWN": 1, "UNSIGNED": 1, "SIGNED_UNVERIFIED": 0, "VERIFIED": 0, "INVALID": 1})

    def test_briefing_shows_assurance(self):
        import brief
        ledger.record(appr(), self.path)
        st, rows = brief.read_ledger(self.path, NOW)
        pan = brief.panel_decisions(st, rows, NOW)
        dec = [i for i in pan["rows"] if i.get("kind") == "decided"]
        self.assertTrue(dec, pan)
        self.assertEqual(dec[0]["assurance"], "UNSIGNED")


class AssuranceNoFalseInvalid(Base):
    """사용자 12-10 08:05: 검증 근거 없는 기록을 INVALID 로 분류하지 않는다. 칸이 생기기 전(P0-B 시기) 모양의 줄은 전부 UNKNOWN."""

    def test_pre_d2_row_shapes_are_unknown_never_invalid(self):
        shapes = [appr(), appr(actor="ai", msg="", req="r2", cost="UNKNOWN"), appr(decision="거절", msg=MSG2, req="r3"),
                  appr(decision="보류", msg="cmsg_TESTUSER0000000000000003", req="r4"), appr(provenance="UNVERIFIED", req="past", msg=MSG2 + "x"),
                  appr(target="ai-hq:docs/x.md", cost=1.5, req="r5", msg="cmsg_TESTUSER0000000000000004")]
        for i, e in enumerate(shapes, 1):
            old = {k: v for k, v in e.items() if k != "assurance"}
            self.assertEqual(ledger.assurance_of({**old, "seq": i}), "UNKNOWN", old)
        counts = ledger.assurance_counts([{**{k: v for k, v in e.items() if k != "assurance"}, "seq": i} for i, e in enumerate(shapes, 1)])
        self.assertEqual(counts["INVALID"], 0)
        self.assertEqual(counts["UNKNOWN"], len(shapes))

    def test_sync_rows_and_non_chat_rows_not_counted(self):
        rows = [{"seq": 1, "kind": "승인", "ref": "ai-hq#1", "state": "QUEUED"}, {"seq": 2, "kind": "지시", "source": "chat"}]
        self.assertEqual(ledger.assurance_counts(rows), dict.fromkeys(ledger.ASSURANCE, 0))

    def test_invalid_only_when_actually_confirmed_bad(self):
        self.assertEqual(ledger.assurance_of({**appr(), "seq": 1, "assurance": "VERIFIED"}), "INVALID")  # 입증 못 하는 값을 줄이 주장함 = 확인된 불량
        self.assertEqual(ledger.assurance_of({**appr(), "seq": 1, "cost_usd": -1}), "INVALID")  # 형식 불량 확인
