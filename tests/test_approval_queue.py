"""승인 목록 공통 읽기 모델(approval_queue) 시험. 합성 자료만, 네트워크 없음.
python -m unittest tests.test_approval_queue"""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import approval_queue as aq  # noqa: E402
import ledger as ledger_mod  # noqa: E402

PAGE = (HQ / "dashboard" / "page.html").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
H1, H2 = "a" * 40, "b" * 40


def pr(repo, n, title="제목", draft=False, head=H1, ms="clean"):
    return {"repo": repo, "number": n, "title": title, "url": f"https://github.com/o/{repo}/pull/{n}", "opened": "2026-12-14",
            "draft": draft, "head": head, "mergeable_state": ms}


TODOS = """| 날짜 | 할 일 | 저장소 | 근거 |
|---|---|---|---|
| 12-19 판정 뒤 | #281 승인 여부 | ai-hq | https://github.com/lsyzxc123-tech/ai-hq/pull/281 |
| 지금 | #300 승인 여부 | ai-hq | |
| 2099-01-01 | #301 날짜 대기 | ai-hq | |
| 날짜 없음 | #302 승인 (초안, 12-19 판정 뒤 승인) | ai-hq | |
"""


_SEQ = [0]


def ledger(target, decision="승인", sha=H1, expires="2026-12-15T13:00:00Z", at="2026-12-15T11:00:00Z", actor="user", provenance="chat_cited",
           msg=None, task=None):
    """실제 원장 줄 모양(ledger.approval_entry)으로 만든다. 화면의 '승인됨' 은 실행 관문과 같은 검사를 통과해야 하므로 형식·키가 진짜여야 한다."""
    _SEQ[0] += 1
    n = _SEQ[0]
    if actor is None or provenance not in ("chat_cited", "UNVERIFIED"):  # 형식 불량 줄(출처 모름)은 직접 만든다
        return {"kind": "승인", "target": target, "decision": decision, "sha": sha, "expires": expires, "at": at, "actor": actor,
                "provenance": provenance, "seq": n, "source": "chat", "task": task or f"t{n}", "msg": ""}
    r = ledger_mod.approval_entry(task or f"task{n}", msg or (f"cmsg_{n:04d}abcdefgh" if actor == "user" else ""), f"req{n}", decision, actor, target,
                                  sha, "범위", 0, expires, at=at, provenance=provenance)
    r["seq"] = n
    return r


def rows_by(model):
    return {(r["repo"], r["number"]): r for r in model["rows"]}


class Collect(unittest.TestCase):
    def test_failure_of_one_repo_does_not_hide_others(self):
        def fetch(r):
            if r == "bad":
                raise RuntimeError("x")
            return [{"number": 1, "title": "t", "head": {"sha": H1}}]
        prs, failed = aq.collect(["ok", "bad"], fetch)
        self.assertEqual([p["repo"] for p in prs], ["ok"])
        self.assertEqual(list(failed), ["bad"])


class Build(unittest.TestCase):
    def test_every_open_pr_is_listed_even_without_approval_word_in_title(self):
        m = aq.build([pr("ai-hq", 198, "사설 대시보드 인증 설계 (문서만)"), pr("ai-hq-inbox", 113, "report: 읽기 모델")], {}, "", [], now=NOW)
        r = rows_by(m)
        self.assertEqual(len(m["rows"]), 2)
        self.assertEqual(r[("ai-hq", 198)]["group"], "unclassified")  # 모름 = 분류 안 됨, 승인 가능·0건 아님
        self.assertTrue(aq.waiting(r[("ai-hq", 198)]))

    def test_title_word_is_a_hint_not_authority(self):
        r = rows_by(aq.build([pr("a", 1, "무엇 승인", draft=True)], {}, "", [], now=NOW))[("a", 1)]
        self.assertEqual(r["group"], "working")
        self.assertIn("제목에 승인(참고만)", r["flags"])
        self.assertFalse(aq.waiting(r))

    def test_todos_drive_hold_and_decide(self):
        prs = [pr("ai-hq", n, draft=(n == 302)) for n in (281, 300, 301, 302)]
        r = rows_by(aq.build(prs, {}, TODOS, [], now=NOW))
        self.assertEqual(r[("ai-hq", 281)]["group"], "hold")
        self.assertEqual(r[("ai-hq", 300)]["group"], "decide")
        self.assertEqual(r[("ai-hq", 301)]["group"], "hold")  # 미래 날짜
        self.assertEqual(r[("ai-hq", 302)]["group"], "hold")  # 날짜 칸이 비어도 글이 선행 조건을 말함(초안보다 우선)

    def test_ledger_states_bind_to_head_and_expiry(self):
        prs = [pr("r", 1), pr("r", 2, head=H2), pr("r", 3), pr("r", 4)]
        led = [ledger("r#1"), ledger("r#2"), ledger("r#3", decision="보류"), ledger("r#4", expires="2026-12-15T11:30:00Z")]
        r = rows_by(aq.build(prs, {}, "", led, now=NOW))
        self.assertEqual(r[("r", 1)]["group"], "approved")
        self.assertEqual(r[("r", 2)]["group"], "expired")  # HEAD 달라짐
        self.assertEqual(r[("r", 3)]["group"], "hold")  # 보류는 거절이 아님
        self.assertEqual(r[("r", 4)]["group"], "expired")  # 만료
        self.assertFalse(aq.waiting(r[("r", 1)]))

    def test_ai_advice_or_unknown_source_is_never_approved(self):
        """독립 검토 12-15 차단: actor=ai 권고 줄이 HEAD 일치·만료 전이어도 '승인됨' 으로 보이면 안 됨"""
        prs = [pr("r", 1), pr("r", 2), pr("r", 3)]
        led = [ledger("r#1", actor="ai"), ledger("r#2", actor=None, provenance=None), ledger("r#3", provenance="inferred")]
        r = rows_by(aq.build(prs, {}, "", led, now=NOW))
        for n in (1, 2, 3):
            self.assertNotIn(r[("r", n)]["group"], ("approved", "expired", "rejected"), n)
        self.assertIn("원장에 AI 권고 줄 있음(승인 아님)", r[("r", 1)]["flags"])

    def test_ai_line_does_not_override_real_user_approval_or_rejection(self):
        led = [ledger("r#1", at="2026-12-15T10:00:00Z"), ledger("r#1", decision="거절", actor="ai", at="2026-12-15T11:00:00Z")]
        self.assertEqual(rows_by(aq.build([pr("r", 1)], {}, "", led, now=NOW))[("r", 1)]["group"], "approved")

    # ---- 과제 15: 화면의 '승인됨' 은 실행 관문(ledger.check_rows)보다 느슨하면 안 된다 ----
    def group(self, led, head=H1, n=1):
        return rows_by(aq.build([pr("r", n, head=head)], {}, "", led, now=NOW))[("r", n)]

    def test_short_sha_prefix_is_not_an_approval_of_the_head(self):
        a = ledger("r#1")
        a["sha"] = H1[:7]
        self.assertNotEqual(self.group([a])["group"], "approved")

    def test_same_message_used_for_two_approvals_is_not_approved(self):
        led = [ledger("r#1", msg="cmsg_sharedmsg01"), ledger("r#2", msg="cmsg_sharedmsg01")]
        m = rows_by(aq.build([pr("r", 1), pr("r", 2)], {}, "", led, now=NOW))
        self.assertNotEqual(m[("r", 1)]["group"], "approved")
        self.assertNotEqual(m[("r", 2)]["group"], "approved")

    def test_user_row_without_a_real_user_message_id_is_not_approved(self):
        a = ledger("r#1")
        a["msg"] = "no-message"
        self.assertNotEqual(self.group([a])["group"], "approved")

    def test_hand_edited_row_is_not_approved(self):
        a = ledger("r#1")
        a["cost_usd"] = 99   # key 가 내용과 달라짐 = 손으로 고친 줄
        self.assertNotEqual(self.group([a])["group"], "approved")

    def test_correction_voids_the_approval(self):
        a = ledger("r#1")
        c = {"kind": "정정", "of": a["seq"], "source": "chat", "seq": a["seq"] + 100, "at": "2026-12-15T11:30:00Z"}
        self.assertNotEqual(self.group([a, c])["group"], "approved")

    def test_restore_row_after_approval_voids_it(self):
        a = ledger("r#1")
        rs = {"kind": "복원", "source": "chat", "seq": a["seq"] + 100, "at": "2026-12-15T11:30:00Z"}
        self.assertNotEqual(self.group([a, rs])["group"], "approved")

    def test_old_head_approval_is_not_reused_for_new_head(self):
        led = [ledger("r#1", sha=H1)]
        self.assertEqual(self.group(led, head=H1)["group"], "approved")
        g = self.group(led, head=H2)
        self.assertEqual(g["group"], "expired")
        self.assertTrue(aq.waiting(g))
        self.assertIn("재승인", g["why"])

    def test_later_hold_decision_replaces_approval(self):
        led = [ledger("r#1", task="same"), ledger("r#1", decision="보류", task="same")]
        self.assertEqual(self.group(led)["group"], "hold")

    def test_approved_without_signature_is_flagged(self):
        g = self.group([ledger("r#1")])
        self.assertEqual(g["group"], "approved")
        self.assertIn("서명 없음(채팅 인용만)", g["flags"])

    # ---- 대기 5종 (사용자 12-15): 🔴 만 대표 결정, 나머지는 AI 내부 대기 ----
    def wait(self, prs, todos="", led=None, gpt=None, freezes=None):
        m = aq.build(prs, {}, todos, led or [], now=NOW, gpt=gpt, freezes=freezes)
        return rows_by(m), m

    def test_wait_kinds_from_structured_sources(self):
        t = "| 지금 | #300 승인 여부 | ai-hq | |\n"
        gpt = {"rows": {"ai-hq#301": {"verdict": "HOLD", "sha": H1}}, "pending": {"ai-hq#302": {"sha": H1, "request": "X"}}}
        prs = [pr("ai-hq", 300), pr("ai-hq", 301, ), pr("ai-hq", 302), pr("ai-hq", 303, draft=True), pr("ai-hq", 304), pr("ai-hq", 305)]
        t += "| 지금 | #301 승인 | ai-hq | |\n| 지금 | #302 승인 | ai-hq | |\n"
        r, m = self.wait(prs + [pr("ai-hq", 306)], t, [ledger("ai-hq#305")], gpt)
        self.assertEqual(r[("ai-hq", 300)]["wait"], "ceo")
        self.assertEqual(r[("ai-hq", 301)]["wait"], "prior")   # GPT HOLD(이 HEAD) → 수정 뒤
        self.assertEqual(r[("ai-hq", 302)]["wait"], "gpt")
        self.assertEqual(r[("ai-hq", 303)]["wait"], "prior")   # 초안
        self.assertEqual(r[("ai-hq", 304)]["wait"], "unknown")  # 근거 없음 = 대표 결정으로 추측하지 않음
        self.assertEqual(r[("ai-hq", 305)]["wait"], "auto")    # 승인됨 → 자동 실행
        self.assertEqual((m["waits"]["ceo"], m["waits"]["unknown"]), (1, 2))  # 대표 결정은 근거 있는 #300 하나, 근거 없는 #304·#306 은 분류 안 됨
        self.assertEqual(sorted(k for k, v in r.items() if aq.waiting(v)), [("ai-hq", 300), ("ai-hq", 304), ("ai-hq", 306)])

    def test_only_ceo_and_unknown_count_as_waiting_on_ceo(self):
        r, _ = self.wait([pr("a", 1, draft=True), pr("a", 2)], "", [])
        self.assertFalse(aq.waiting(r[("a", 1)]))   # 초안 = AI 내부
        self.assertTrue(aq.waiting(r[("a", 2)]))    # 모름은 숨기지 않음

    def test_explicit_tag_decides_unless_ledger_fact_overrides(self):
        t = "| 지금 | #1 승인 [대기:외부] | a | |\n| 지금 | #2 승인 [대기:GPT] | a | |\n| 지금 | #3 승인 [대기:대표] | a | |\n| 지금 | #4 승인 [대기:자동] | a | |\n"
        r, _ = self.wait([pr("a", n) for n in (1, 2, 3, 4)], t, [ledger("a#4", decision="거절")])
        self.assertEqual([r[("a", n)]["wait"] for n in (1, 2, 3)], ["external", "gpt", "ceo"])
        self.assertEqual(r[("a", 4)]["wait"], "none")   # 원장의 거절이 꼬리표보다 앞

    def test_expired_approval_goes_back_to_ceo(self):
        r, _ = self.wait([pr("a", 1, head=H2)], "", [ledger("a#1")])
        self.assertEqual(r[("a", 1)]["wait"], "ceo")

    def test_freeze_and_external_words(self):
        t = "| 12-19 판정 뒤 | #1 승인 | a | |\n| 지금 | #2 A1 접근 권한 뒤 승인 | a | |\n"
        fz = {"items": [{"id": "f", "name": "동결", "until": "2099-01-01", "prs": ["a#3"]}]}
        r, _ = self.wait([pr("a", 1), pr("a", 2), pr("a", 3)], t, [], freezes=fz)
        self.assertEqual(r[("a", 1)]["wait"], "prior")
        self.assertEqual(r[("a", 2)]["wait"], "external")
        self.assertEqual(r[("a", 3)]["wait"], "prior")

    def test_failed_lookup_is_external_wait(self):
        m = aq.build([], {"x": "RuntimeError"}, "", [], now=NOW)
        self.assertEqual(m["rows"][0]["wait"], "external")

    def test_expired_needs_reapproval_so_it_waits(self):
        r = rows_by(aq.build([pr("r", 1, head=H2)], {}, "", [ledger("r#1")], now=NOW))[("r", 1)]
        self.assertEqual(r["group"], "expired")
        self.assertTrue(aq.waiting(r))

    def test_latest_ledger_line_wins(self):
        led = [ledger("r#1", at="2026-12-15T10:00:00Z"), ledger("r#1", decision="거절", at="2026-12-15T11:00:00Z")]
        self.assertEqual(rows_by(aq.build([pr("r", 1)], {}, "", led, now=NOW))[("r", 1)]["group"], "rejected")

    def test_lookup_failure_is_a_row_and_incomplete(self):
        m = aq.build([], {"x": "RuntimeError"}, "", [], now=NOW)
        self.assertFalse(m["complete"])
        self.assertEqual(m["rows"][0]["group"], "failed")

    def test_request_card_marks_decide_but_has_no_effect(self):
        m = aq.build([pr("r", 1)], {}, "", [], cards=[{"repo": "r", "number": 1, "state": "REQUEST_ONLY", "decision": "승인"},
                                                      {"repo": "r", "number": 1, "state": "REJECTED", "decision": "승인"}], now=NOW)
        r = rows_by(m)[("r", 1)]
        self.assertEqual((r["group"], r["request"]), ("decide", "승인"))
        self.assertEqual(m["effect"], "none")

    def test_conflict_flag(self):
        self.assertIn("충돌", rows_by(aq.build([pr("r", 1, ms="dirty")], {}, "", [], now=NOW))[("r", 1)]["flags"])

    def test_structured_freeze_only(self):
        fz = {"items": [{"id": "f1", "name": "동결1", "until": "2026-12-19", "prs": ["r#1", "잘못"]},
                        {"id": "f2", "name": "글만", "until": "2026-12-19", "scope": "r 의 2번 PR"},
                        {"id": "f3", "name": "끝난", "until": "2026-12-01", "prs": ["r#3"]}]}
        r = rows_by(aq.build([pr("r", 1), pr("r", 2), pr("r", 3)], {}, "", [], now=NOW, freezes=fz))
        self.assertEqual(r[("r", 1)]["group"], "hold")
        self.assertEqual(r[("r", 2)]["group"], "unclassified")  # 글 해석으로 동결 붙이지 않음
        self.assertEqual(r[("r", 3)]["group"], "unclassified")  # 기간 끝난 동결은 안 붙음


class Merge(unittest.TestCase):
    def test_adds_missing_overrides_flag_and_drops_closed_when_complete(self):
        old = [{"repo": "r", "number": 1, "title": "t", "waiting_approval": True, "draft": False, "head": ""},
               {"repo": "r", "number": 9, "title": "닫힘", "waiting_approval": True}]
        m = aq.build([pr("r", 1, draft=True), pr("r", 2)], {}, "", [], now=NOW)
        out = {(p["repo"], p["number"]): p for p in aq.merge_into_prs(old, m)}
        self.assertEqual(set(out), {("r", 1), ("r", 2)})
        self.assertFalse(out[("r", 1)]["waiting_approval"])  # 초안 → 대기 아님
        self.assertTrue(out[("r", 2)]["waiting_approval"])   # 옛 목록에 없던 PR 이 추가됨
        self.assertEqual(out[("r", 1)]["head"], H1)

    def test_incomplete_model_keeps_old_rows(self):
        old = [{"repo": "r", "number": 9, "title": "옛", "waiting_approval": True}]
        m = aq.build([pr("r", 1)], {"x": "E"}, "", [], now=NOW)
        self.assertIn(("r", 9), {(p["repo"], p["number"]) for p in aq.merge_into_prs(old, m)})


class Page(unittest.TestCase):
    def test_card_once_read_only(self):
        for k in ("id='approvalQueue'", "data-draw='approvalQueue'", "data-draw='approvalQueueNote'", "hq('approvalQueue'", "hq('approvalQueueNote'"):
            self.assertEqual(PAGE.count(k), 1, k)
        block = PAGE.split("// ---- 승인 목록 (공통")[1].split("// ---- 활동 타임라인")[0]
        for bad in ("fetch(", "XMLHttpRequest", "sendOrder", "mk('button'", "onclick", "api.github.com"):
            self.assertNotIn(bad, block)
        self.assertIn("승인·실행의 근거가 아님", PAGE.split("id='approvalQueue'")[1][:500])
        self.assertIn("대기 0건이라는 뜻 아님", block)


class ScopeSkipped(unittest.TestCase):
    LIVE = [{"name": "a", "read": True, "visibility": "private"}, {"name": "b", "read": False, "visibility": "private"},
            {"name": "c", "read": False, "visibility": "public"}]

    def test_only_registry_read_false_private_moves_out(self):
        failed, skipped = aq.split_scope_skipped({"a": "E", "b": "E", "c": "E", "zzz": "E"}, self.LIVE)
        self.assertEqual(skipped, ["b"])
        self.assertEqual(sorted(failed), ["a", "c", "zzz"])  # 읽혀야 하는 저장소·공개 저장소·명부에 없는 것은 그대로 조회 실패

    def test_nothing_disappears(self):
        inp = {"a": "E", "b": "E", "c": "E"}
        failed, skipped = aq.split_scope_skipped(inp, self.LIVE)
        self.assertEqual(sorted(set(failed) | set(skipped)), sorted(inp))
        self.assertEqual(inp, {"a": "E", "b": "E", "c": "E"})  # 입력은 안 바꿈

    def test_skipped_does_not_hide_other_failures(self):
        failed, _ = aq.split_scope_skipped({"b": "E", "a": "E"}, self.LIVE)
        self.assertFalse(aq.build([], failed, "", [], now=NOW)["complete"])

    def test_screen_always_shows_skipped(self):
        self.assertIn("v.scope_skipped", PAGE)
        self.assertIn("토큰 범위 밖", PAGE)
        self.assertIn("승인 대기 PR 은 모름", PAGE)


if __name__ == "__main__":
    unittest.main()
