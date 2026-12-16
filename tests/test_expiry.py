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


def fake_compare(diffs=None, on_main="ahead"):
    """compare(repo, base, head) 흉내: (base, head) → 결과. diffs = {head: [(파일, 패치)]}."""
    diffs = diffs or {}

    def cmp(repo, base, head):
        if head == "main":
            return {"status": on_main} if on_main else None
        if head not in diffs:
            return None
        return {"files": [{"filename": f, "status": "modified", "patch": pt} for f, pt in diffs[head]]}
    return cmp


SAME = {HEAD: [("a.py", "@@ -1 +1 @@\n-x\n+y")], "d" * 40: [("a.py", "@@ -5 +5 @@\n-x\n+y")]}


class CheckAndRebind(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "decisions.csv"
        self.addCleanup(self.tmp.cleanup)
        saved = expiry.policy_changed, expiry.compare
        expiry.policy_changed = lambda repo, since: False   # 기본: 승인 뒤 규칙 변경 없음 (네트워크 없음)
        expiry.compare = fake_compare(SAME)
        self.addCleanup(lambda: setattr(expiry, "policy_changed", saved[0]) or setattr(expiry, "compare", saved[1]))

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

    def test_ai_written_approval_is_not_an_approval(self):
        self.put(row(note="", ) | {"source": "Claude"})
        ok, msg = expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), self.pr())
        self.assertFalse(ok)
        self.assertIn("사람", msg)
        # 사람 승인 뒤 Claude 의 head 다시 묶음 줄은 사람 승인을 이어받는다
        self.p.unlink()
        self.put(row())
        expiry.rebind("ai-hq", 7, "d" * 40, "main 합치기", self.p, T0 + timedelta(hours=2), parents=lambda r, s: ["f" * 40, HEAD])
        self.assertTrue(expiry.check("ai-hq", 7, "d" * 40, self.p, T0 + timedelta(hours=3), self.pr("d" * 40))[0])
        # Claude 가 'head 다시 묶음' 처럼 보이는 줄로 사람 승인 없이 시작하면 막힘
        self.p.unlink()
        self.put(row() | {"source": "Claude", "note": "head 다시 묶음 0000000 → aaaaaaa · 가짜"})
        self.assertFalse(expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), self.pr())[0])

    def test_policy_change_after_approval_blocks(self):
        self.put(row())
        ok, msg = expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), self.pr(), policy=lambda r, t: True)
        self.assertFalse(ok)
        self.assertIn("규칙", msg)
        ok, msg = expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), self.pr(), policy=lambda r, t: None)
        self.assertFalse(ok)
        self.assertIn("확인 못 함", msg)
        seen = []
        expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1), self.pr(), policy=lambda r, t: seen.append((r, t)) or False)
        self.assertEqual(seen, [("ai-hq", T0)])  # 사람이 승인한 시각부터 본다

    def test_rebind_requires_unchanged_pr_diff_and_main_parent(self):
        merge = lambda repo, sha: ["f" * 40, HEAD]
        self.put(row())
        changed = fake_compare({HEAD: [("a.py", "@@ -1 +1 @@\n-x\n+y")], "d" * 40: [("a.py", "@@ -1 +1 @@\n-x\n+z")]})
        extra = fake_compare({HEAD: [("a.py", "@@ -1 +1 @@\n-x\n+y")], "d" * 40: [("a.py", "@@ -1 +1 @@\n-x\n+y"), ("b.py", "+evil")]})
        nopatch = fake_compare({HEAD: [("a.py", "@@ -1 +1 @@\n-x\n+y")], "d" * 40: []})
        nopatch_fn = lambda repo, base, head: nopatch(repo, base, head) if head != "d" * 40 else {"files": [{"filename": "bin", "status": "modified"}]}
        for cmp in (changed, extra, nopatch_fn, fake_compare(SAME, on_main="diverged"), fake_compare(SAME, on_main=None)):
            with self.assertRaises(ValueError):
                expiry.rebind("ai-hq", 7, "d" * 40, "main 합치기", self.p, T0 + timedelta(hours=1), parents=merge, compare_fn=cmp)
        # 줄 번호만 밀린 같은 변경은 통과
        expiry.rebind("ai-hq", 7, "d" * 40, "main 합치기", self.p, T0 + timedelta(hours=1), parents=merge, compare_fn=fake_compare(SAME))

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


class FailClosed(unittest.TestCase):
    """GitHub 조회 실패·시간 초과·권한 오류·이상한 응답 → 전부 None → check·rebind 가 막음."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name) / "decisions.csv"
        self.addCleanup(self.tmp.cleanup)
        expiry.append(row(), self.p)

    def run_gh(self, behaviour):
        import subprocess
        from unittest import mock

        def fake(*a, **k):
            if isinstance(behaviour, Exception):
                raise behaviour
            return subprocess.CompletedProcess(a[0], behaviour[0], stdout=behaviour[1], stderr="")
        return mock.patch.object(expiry.subprocess, "run", side_effect=fake)

    def test_every_lookup_failure_blocks(self):
        import subprocess
        cases = [subprocess.TimeoutExpired("gh", 30), FileNotFoundError("gh"), (1, '{"message":"Bad credentials"}'),
                 (0, "not json"), (0, "[]"), (0, '{"head": {"sha": "zz"}}'), (0, '{"head": {"sha": "abc1234"}}'),
                 (0, '{"message": "Not Found"}')]
        for case in cases:
            with self.subTest(case=case), self.run_gh(case):
                self.assertIsNone(expiry.pr_info("ai-hq", 7))
                self.assertFalse(expiry.check("ai-hq", 7, HEAD, self.p, T0 + timedelta(hours=1))[0])
                if case != (0, "[]"):  # 빈 목록 = 바뀐 커밋 없음 (정상 응답)
                    self.assertIsNone(expiry.policy_changed("ai-hq", T0))
                self.assertIsNone(expiry.commit_parents("ai-hq", HEAD))
                self.assertIsNone(expiry.compare("ai-hq", "main", HEAD))
                with self.assertRaises(ValueError):
                    expiry.rebind("ai-hq", 7, "d" * 40, "main 합치기", self.p, T0 + timedelta(hours=1))

    def test_bad_inputs_never_reach_gh(self):
        from unittest import mock
        with mock.patch.object(expiry.subprocess, "run", side_effect=AssertionError("호출되면 안 됨")):
            self.assertIsNone(expiry.pr_info("../x", 7))
            self.assertIsNone(expiry.pr_info("ai-hq", "7; rm"))
            self.assertIsNone(expiry.policy_changed("a b", T0))
            self.assertIsNone(expiry.compare("ai-hq", "main", "x;y"))

    def test_bad_inputs_make_no_gh_call_even_if_errors_are_swallowed(self):
        """_gh_json 은 모든 예외를 삼키므로 side_effect 로 터뜨리는 방식은 호출을 못 잡는다. 호출 기록으로 직접 센다.
        (결함 삽입 시험에서 숫자 검사를 뒤집어도 통과했던 구멍: tools/regress 실측 12-15)"""
        import subprocess
        from unittest import mock
        fake = mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 1, stdout="", stderr=""))
        with mock.patch.object(expiry.subprocess, "run", fake):
            for bad in ("7; rm", "", "-1", "7 8", None, "../7"):
                self.assertIsNone(expiry.pr_info("ai-hq", bad))
            self.assertIsNone(expiry.pr_info("../x", 7))
            self.assertIsNone(expiry.pr_info("", 7))
            self.assertEqual(fake.call_count, 0)
            expiry.pr_info("ai-hq", 7)  # 정상 입력은 실제로 조회까지 간다(검사가 전부 막는 방향으로 깨지지 않았는지)
            self.assertEqual(fake.call_count, 1)


class GhSurface(unittest.TestCase):
    """gh 조회 함수의 입력 검사·반환값·메시지를 호출 기록으로 직접 확인한다.
    (tools/regress 결함 삽입 실측에서 이 줄들을 바꿔도 시험이 안 깨졌다: 호출 안 됨을 '예외'로 확인하면 _gh_json 이 삼켜 가려진다)"""
    def test_live_head_input_check_and_result(self):
        import subprocess
        from unittest import mock
        fake = mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 0, stdout=HEAD + "\n", stderr=""))
        with mock.patch.object(expiry.subprocess, "run", fake):
            for repo, num in (("../x", "7"), ("ai-hq", "7; rm"), ("ai-hq", ""), ("", "7"), ("a b", 7)):
                self.assertIsNone(expiry.live_head(repo, num), (repo, num))
            self.assertEqual(fake.call_count, 0)
            self.assertEqual(expiry.live_head("ai-hq", 7), HEAD)
            self.assertEqual(fake.call_count, 1)
        fail = mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 1, stdout=HEAD, stderr=""))
        with mock.patch.object(expiry.subprocess, "run", fail):
            self.assertIsNone(expiry.live_head("ai-hq", 7))        # 실패한 호출의 출력은 믿지 않는다
        junk = mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 0, stdout="not-a-sha", stderr=""))
        with mock.patch.object(expiry.subprocess, "run", junk):
            self.assertIsNone(expiry.live_head("ai-hq", 7))

    def test_commit_parents_checks_both_inputs_before_calling(self):
        import subprocess
        from unittest import mock
        import json
        ok = json.dumps({"parents": [{"sha": "B" * 40}]})
        fake = mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 0, stdout=ok, stderr=""))
        with mock.patch.object(expiry.subprocess, "run", fake):
            self.assertIsNone(expiry.commit_parents("../x", HEAD))     # 저장소만 나쁨
            self.assertIsNone(expiry.commit_parents("ai-hq", "zz"))    # SHA 만 나쁨
            self.assertEqual(fake.call_count, 0)
            self.assertEqual(expiry.commit_parents("ai-hq", HEAD), ["b" * 40])

    def test_policy_changed_false_true_and_unknown(self):
        import subprocess
        from unittest import mock
        import json
        n = len(expiry.POLICY_PATHS)
        empty = mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 0, stdout="[]", stderr=""))
        with mock.patch.object(expiry.subprocess, "run", empty):
            self.assertIs(expiry.policy_changed("ai-hq", T0), False)   # 바뀐 것 없음은 None 이 아니라 False
            self.assertEqual(empty.call_count, n)
        hit = mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps([{"sha": "x"}]), stderr=""))
        with mock.patch.object(expiry.subprocess, "run", hit):
            self.assertIs(expiry.policy_changed("ai-hq", T0), True)
        bad = mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 0, stdout='{"message":"x"}', stderr=""))
        with mock.patch.object(expiry.subprocess, "run", bad):
            self.assertIsNone(expiry.policy_changed("ai-hq", T0))
            self.assertIsNone(expiry.policy_changed("a b", T0))

    def test_compare_accepts_only_wellformed_responses(self):
        import subprocess
        from unittest import mock
        import json

        def with_body(body):
            return mock.patch.object(expiry.subprocess, "run", mock.Mock(
                return_value=subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps(body), stderr="")))
        with with_body({"status": "ahead", "files": []}):
            self.assertEqual(expiry.compare("ai-hq", "main", HEAD)["status"], "ahead")
        for body in ({"status": "weird", "files": []}, {"status": "ahead", "files": "x"}, {"status": "ahead"}, []):
            with with_body(body):
                self.assertIsNone(expiry.compare("ai-hq", "main", HEAD), body)
        calls = mock.Mock()
        with mock.patch.object(expiry.subprocess, "run", calls):
            self.assertIsNone(expiry.compare("../x", "main", HEAD))
            self.assertIsNone(expiry.compare("ai-hq", "ma in", HEAD))
            self.assertEqual(calls.call_count, 0)

    def test_check_messages_show_seven_char_heads(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "decisions.csv"
            expiry.append(row(), path)
            pr = {"head": "c" * 40, "state": "open", "merged": False}
            ok, msg = expiry.check("ai-hq", 7, "d" * 40, path, T0 + timedelta(hours=1), pr)
            self.assertIn("ddddddd 가 PR 지금 head ccccccc 와 다름", msg)
            self.assertNotIn("dddddddd", msg)
            ok, msg = expiry.check("ai-hq", 7, HEAD, path, T0 + timedelta(hours=1), {"head": HEAD, "state": "open", "merged": False},
                                   policy=lambda repo, at: False)
            self.assertTrue(ok)
            self.assertIn("묶인 head aaaaaaa = 지금 head aaaaaaa", msg)
            self.assertNotIn("aaaaaaaa ", msg)


if __name__ == "__main__":
    unittest.main()
