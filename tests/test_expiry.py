"""승인 만료·대상 버전 묶기 시험 (네트워크 없음): python -m unittest discover -s tests"""
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import expiry  # noqa: E402

T0 = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)
HEAD = "a" * 40


def row(status="처리 대기", at=T0, decision="승인", head=HEAD, expires=None, note=""):
    return {"at": expiry.fmt(at), "repo": "ai-hq", "number": "7", "decision": decision, "status": status, "note": note,
            "source": "사이트", "head": head, "expires": expires if expires is not None else expiry.default_expires(at)}


class Effective(unittest.TestCase):
    def test_valid_within_ttl(self):
        self.assertEqual(expiry.effective(row(), T0 + timedelta(hours=71), HEAD)[0], "처리 대기")

    def test_expires_after_ttl(self):
        st, why = expiry.effective(row(), T0 + timedelta(hours=72), HEAD)
        self.assertEqual(st, "만료")
        self.assertIn("다시 승인", why)

    def test_head_change_invalidates(self):
        st, why = expiry.effective(row(), T0 + timedelta(hours=1), "b" * 40)
        self.assertEqual(st, "대상 바뀜")
        self.assertIn("aaaaaaa → bbbbbbb", why)

    def test_unknown_live_head_checks_time_only(self):
        self.assertEqual(expiry.effective(row(), T0 + timedelta(hours=1), None)[0], "처리 대기")

    def test_short_sha_matches(self):
        self.assertEqual(expiry.effective(row(head="aaaaaaa"), T0, HEAD)[0], "처리 대기")

    def test_hold_and_closed_never_expire(self):
        late = T0 + timedelta(days=30)
        self.assertEqual(expiry.effective(row(decision="보류"), late, "b" * 40)[0], "처리 대기")
        for s in ("처리됨", "막힘", "만료"):
            self.assertEqual(expiry.effective(row(status=s), late, "b" * 40)[0], s)

    def test_legacy_row_without_columns(self):
        legacy = {"at": expiry.fmt(T0), "repo": "ai-hq", "number": "7", "decision": "승인", "status": "처리 대기", "note": "", "source": "사이트"}
        self.assertEqual(expiry.effective(legacy, T0 + timedelta(hours=10), "b" * 40)[0], "처리 대기")  # head 모르면 시간만
        self.assertEqual(expiry.effective(legacy, T0 + timedelta(hours=73), None)[0], "만료")

    def test_reserved_uses_process_day_and_note_head(self):
        r = {"at": "2026-11-29T16:58:06Z", "repo": "ai-hq", "number": "7", "decision": "승인", "status": "예약",
             "note": "처리일 2026-12-03 · head 33d09d2 · 자동 확인", "source": "사용자(채팅)"}
        self.assertEqual(expiry.effective(r, datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc), "33d09d2ffff")[0], "예약")
        self.assertEqual(expiry.effective(r, datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc), "1234567")[0], "대상 바뀜")
        self.assertEqual(expiry.effective(r, datetime(2026, 12, 6, 15, 1, tzinfo=timezone.utc), "33d09d2")[0], "만료")


class CheckAndRebind(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "decisions.csv"
        self.addCleanup(self.tmp.cleanup)

    def put(self, *rows):
        for r in rows:
            expiry.append(r, self.p)

    def pr(self, head=HEAD, state="open", merged=False):
        return {"head": head, "state": state, "merged": merged}

    def test_check_paths(self):
        self.assertFalse(expiry.check("ai-hq", 7, HEAD, self.p, T0, self.pr())[0])  # 기록 없음
        self.put(row())
        self.assertTrue(expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), self.pr())[0])
        self.assertTrue(expiry.check("ai-hq", 7, None, self.p, T0 + timedelta(hours=1), self.pr())[0])
        self.assertFalse(expiry.check("ai-hq", 7, "c" * 40, self.p, T0 + timedelta(hours=1), self.pr("c" * 40))[0])
        self.assertFalse(expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=80), self.pr())[0])

    def test_check_fails_closed_when_live_head_unknown(self):
        self.put(row())
        expiry.pr_info, saved = (lambda repo, number: None), expiry.pr_info
        try:
            ok, msg = expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1))
        finally:
            expiry.pr_info = saved
        self.assertFalse(ok)
        self.assertIn("확인 못 함", msg)
        self.assertFalse(expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), {})[0])

    def test_check_fails_closed_without_bound_head(self):
        self.put(row(head=""))
        ok, msg = expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), self.pr())
        self.assertFalse(ok)
        self.assertIn("묶인 head 없음", msg)

    def test_check_fails_closed_without_readable_expiry(self):
        self.put(row(at=T0, expires="?"))
        rows = expiry.read(self.p)
        rows[-1]["at"] = "엉망"
        self.p.unlink()
        self.put(*rows)
        ok, msg = expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), self.pr())
        self.assertFalse(ok)
        self.assertIn("만료 시각", msg)

    def test_check_refuses_closed_or_merged_pr(self):
        self.put(row())
        for info in (self.pr(merged=True, state="closed"), self.pr(state="closed")):
            ok, msg = expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), info)
            self.assertFalse(ok)
            self.assertIn("열려 있지 않음", msg)

    def test_check_requires_merge_sha_to_match_live(self):
        self.put(row())
        ok, msg = expiry.check("ai-hq", 7, "e" * 40, self.p, T0 + timedelta(hours=1), self.pr())
        self.assertFalse(ok)
        self.assertIn("다름", msg)
        self.assertFalse(expiry.check("ai-hq", 7, "zz", self.p, T0 + timedelta(hours=1), self.pr())[0])

    def test_legacy_row_without_head_is_not_auto_approved(self):
        legacy = {"at": expiry.fmt(T0), "repo": "ai-hq", "number": "7", "decision": "승인", "status": "처리 대기",
                  "note": "", "source": "사이트"}
        self.put(legacy)
        self.assertFalse(expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), self.pr())[0])

    def test_replay_blocked_after_processed(self):
        self.put(row(), row(status="처리됨", at=T0 + timedelta(hours=1)))
        ok, msg = expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=2), self.pr())
        self.assertFalse(ok)
        self.assertIn("다시 못 씀", msg)

    def test_rebind_keeps_expiry(self):
        self.put(row())
        merge = lambda repo, sha: ["f" * 40, HEAD]
        expiry.rebind("ai-hq", 7, "d" * 40, "main 합치기", self.p, T0 + timedelta(hours=2), parents=merge)
        r = expiry.last_by_pr(expiry.read(self.p))[("ai-hq", "7")]
        self.assertEqual(r["head"], "d" * 40)
        self.assertEqual(r["expires"], expiry.default_expires(T0))  # 만료는 안 늘어남
        self.assertTrue(expiry.check("ai-hq", 7, "d" * 40, self.p, T0 + timedelta(hours=3), self.pr("d" * 40))[0])

    def test_rebind_refused_when_expired_or_missing_note(self):
        self.put(row())
        merge = lambda repo, sha: ["f" * 40, HEAD]
        with self.assertRaises(ValueError):
            expiry.rebind("ai-hq", 7, "d" * 40, "x", self.p, T0 + timedelta(hours=80), parents=merge)
        with self.assertRaises(ValueError):
            expiry.rebind("ai-hq", 7, "d" * 40, "", self.p, T0 + timedelta(hours=1), parents=merge)

    def test_rebind_refuses_non_merge_or_unverifiable_commit(self):
        self.put(row())
        cases = [lambda r, s: None,                 # 부모 확인 못 함
                 lambda r, s: [HEAD],               # 합치기가 아닌 새 커밋
                 lambda r, s: ["f" * 40, "9" * 40]]  # 묶인 head 위가 아님
        for parents in cases:
            with self.assertRaises(ValueError):
                expiry.rebind("ai-hq", 7, "d" * 40, "main 합치기", self.p, T0 + timedelta(hours=1), parents=parents)
        self.put(row(head=""))
        with self.assertRaises(ValueError):
            expiry.rebind("ai-hq", 7, "d" * 40, "main 합치기", self.p, T0 + timedelta(hours=1),
                          parents=lambda r, s: ["f" * 40, HEAD])

    def test_real_csv_header_reads_old_rows(self):
        rows = expiry.read(HQ / "dashboard" / "decisions.csv")
        self.assertTrue(rows)
        self.assertEqual(list(rows[0].keys()), expiry.COLUMNS)


if __name__ == "__main__":
    unittest.main()
