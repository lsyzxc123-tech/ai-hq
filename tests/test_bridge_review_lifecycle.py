"""P0-B 검토 생명주기 합성 시험 — 네트워크·실제 GPT 호출 없음, 실제 보관함 원문 없음(모두 합성).
요청 → 회신 → 요청·회신 연결 → 대상 sha 대조 → 코드 변경 → 지난 GO 재확인 → 새 회신 → 최종 판정.
각 시험의 docstring 은 막는 운영 위험이다.
python3 -B -m unittest -v tests.test_bridge_review_lifecycle"""
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "bridge"))
import bridge as b  # noqa: E402
import gpt_wake as gw  # noqa: E402

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
A, B, C, D = "a" * 40, "b" * 40, "c" * 40, "d" * 40
RID = "F0-CLAUDE-TASK-20261214-01"


def doc(**kw):
    base = {"schema": "hq.bridge.v1", "id": "F0-GPT-TASK-20261214-01", "kind": "task", "from": "gpt",
            "to": "claude", "category": "review", "sender_identity": "unverified",
            "authority": "ai_recommendation", "cost": "0"}
    base.update(kw)
    return "# 합성\n\n```hq-bridge\n" + "\n".join(f"{k}: {v}" for k, v in base.items() if v is not None) + "\n```\n\n"


class Box:
    """합성 보관함. git=True 면 임시 git 저장소로 만들고 파일마다 커밋한다(커밋 순서 ≠ 파일 이름 순서 재현용)."""

    def __init__(self, git=False):
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(self.td.name)
        (self.d / "reports").mkdir()
        (self.d / "reports_seen.jsonl").write_bytes(b"")
        self.git = git
        self.n = 0
        if git:
            self._g("init", "-q")

    def _g(self, *a):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        return subprocess.run(["git", "-C", str(self.d), *a], check=True, capture_output=True, text=True, env=env).stdout

    def put(self, name, text):
        (self.d / "reports" / name).write_bytes(text.encode("utf-8"))
        if self.git:
            self.n += 1
            self._g("add", "-A")
            self._g("commit", "-q", "-m", f"c{self.n}", "--date", f"2026-12-14T0{self.n % 10}:00:00Z")
        return f"reports/{name}"

    def req(self, rid=RID, targets="o/r#1@" + A, name="2026-12-14-claude-req.md", **kw):
        t = doc(id=rid, **{"from": "claude", "to": "gpt"}, kind="task", category="review", targets=targets, round="1",
                expires="2026-12-20T00:00+00:00", **kw) + "검토 부탁\n"
        self.put(name, t)
        return b.blob_sha(t.encode("utf-8"))

    def rep(self, name, body, pin, rid=RID, gid=None, **kw):
        kw.setdefault("kind", "reply")
        kw.setdefault("reply_to_ref", "x:reports/r.md@" + pin)
        t = doc(id=gid or "F0-GPT-REPLY-20261214-" + name.split("-gpt-")[-1].replace(".md", "").upper().replace("-", ""),
                reply_to=rid, **kw) + body
        return self.put(name, t)

    def rv(self, key="o/r#1", sha=A):
        return b.reviewed(self.d, key, sha)[0]

    def close(self):
        self.td.cleanup()


class T(unittest.TestCase):
    def setUp(self):
        self.x = Box()

    def tearDown(self):
        self.x.close()


class ConflictingReplies(T):
    """B-1 01·02·03·18: 같은 sha 에 회신 여럿이 어긋나면 파일 이름 순서로 고르지 않는다."""

    def test_hold_then_go_same_sha_is_ambiguous(self):
        """위험: 이름이 뒤인 GO 가 앞의 HOLD 를 덮어 차단 결함이 있는 버전이 머지됨."""
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-a-first.md", "판정: **HOLD**\n", rb)
        self.x.rep("2026-12-14-gpt-b-second.md", "판정: **GO**\n", rb)
        self.assertEqual(self.x.rv(), "AMBIGUOUS")

    def test_newer_hold_named_before_old_go_does_not_lose(self):
        """위험: 최신 HOLD 가 'fix-hold' 처럼 이름이 앞서면 옛 'r1-go' 가 이김(이름순 ≠ 도착순)."""
        x = Box(git=True)
        self.addCleanup(x.close)
        rb = x.req()
        x.rep("2026-12-14-gpt-r1-go.md", "판정: **GO**\n", rb)       # 먼저 커밋
        x.rep("2026-12-14-gpt-fix-hold.md", "판정: **HOLD**\n", rb)  # 나중 커밋, 이름은 앞
        log = x._g("log", "--format=%s", "--name-only").split()
        self.assertLess(log.index("reports/2026-12-14-gpt-fix-hold.md"), log.index("reports/2026-12-14-gpt-r1-go.md"))
        self.assertNotEqual(x.rv(), "GO")
        self.assertEqual(x.rv(), "AMBIGUOUS")

    def test_r10_sorts_before_r9(self):
        """위험: 회차 번호 r10 이 r9 보다 앞에 정렬돼 뒤 회차 판정이 묻힘."""
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-review-r9.md", "판정: **GO**\n", rb)
        self.x.rep("2026-12-14-gpt-review-r10.md", "판정: **HOLD**\n", rb)
        self.assertEqual(self.x.rv(), "AMBIGUOUS")

    def test_agreeing_replies_keep_verdict(self):
        """회귀: 같은 판정 회신 둘(중복 전달 포함)은 그 판정 그대로, 근거 경로 둘 다."""
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-a.md", "판정: **GO**\n", rb)
        self.x.rep("2026-12-14-gpt-b.md", "판정: **GO**\n", rb)
        v, ev = b.reviewed(self.x.d, "o/r#1", A)
        self.assertEqual(v, "GO")
        self.assertIn("gpt-a", ev)
        self.assertIn("gpt-b", ev)

    def test_hold_plus_unreadable_stays_hold(self):
        """회귀: GO 가 하나도 없으면 막는 쪽(HOLD) 그대로 — AMBIGUOUS 로 풀리지 않음."""
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-a.md", "판정: **HOLD**\n", rb)
        self.x.rep("2026-12-14-gpt-b.md", "의견만 적음\n", rb)
        self.assertEqual(self.x.rv(), "HOLD")


class QuotedAndNegated(T):
    """B-1 04·05·08: 인용된 지난 판정·부정형 GO 를 지금 판정으로 읽지 않는다."""

    def test_quoted_past_go_ignored(self):
        """위험: '결론: 보류' + 인용 줄 '> 지난 판정: GO' 가 GO 로 읽힘."""
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-q.md", "## 결론: 보류\n\n> 지난 회차 판정: GO\n", rb)
        self.assertNotEqual(self.x.rv(), "GO")

    def test_codeblock_go_ignored(self):
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-q.md", "HOLD — 차단 2건.\n\n```\n판정: GO\n```\n", rb)
        self.assertNotEqual(self.x.rv(), "GO")

    def test_reply_quoting_old_bridge_block_is_not_skipped(self):
        """위험: 최신 HOLD 가 지난 회신 머리말을 통째 인용하면 parse 가 None → 건너뛰어 옛 GO 가 남음."""
        rb = self.x.req()
        old = self.x.rep("2026-12-14-gpt-r1.md", "판정: **GO**\n", rb)
        quoted = (self.x.d / old).read_text(encoding="utf-8")
        self.x.rep("2026-12-14-gpt-r2.md", "판정: **HOLD**\n\n지난 회신:\n\n" + quoted, rb)
        self.assertIsNone(b.parse((self.x.d / "reports/2026-12-14-gpt-r2.md").read_text(encoding="utf-8")))
        self.assertEqual(self.x.rv(), "AMBIGUOUS")

    def test_negated_go_not_go(self):
        """위험: '결과: GO 불가'·'판정: GO 아님' 이 GO 로 읽힘."""
        for i, body in enumerate(("결과: GO 불가\n", "판정: GO 아님\n", "판정: GO 할 수 없음\n")):
            x = Box()
            self.addCleanup(x.close)
            rb = x.req()
            x.rep(f"2026-12-14-gpt-n{i}.md", body, rb)
            self.assertNotEqual(x.rv(), "GO", body)

    def test_plain_go_still_go(self):
        """회귀: 평범한 '판정: GO' · '판정: **CONDITIONAL GO**' 는 그대로."""
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-a.md", "판정: **GO**\n\n> 참고 인용\n", rb)
        self.assertEqual(self.x.rv(), "GO")
        x = Box()
        self.addCleanup(x.close)
        rb = x.req()
        x.rep("2026-12-14-gpt-c.md", "판정: **CONDITIONAL GO**\n", rb)
        self.assertEqual(x.rv(), "COND_GO")


class Bundles(T):
    """B-1 06: 여러 대상 묶음에서 판정 하나를 모든 대상에 퍼뜨리지 않는다 (#478·#491·#493 혼합 판정 구조)."""

    def setUp(self):
        super().setUp()
        self.tg = f"o/r#478@{A}, o/r#491@{B}, o/r#493@{C}"
        self.rb = self.x.req(targets=self.tg)

    def test_bundle_single_go_line_is_ambiguous(self):
        """위험: '#491 판정: GO' 한 줄이 #478·#493 까지 GO 로 퍼짐."""
        self.x.rep("2026-12-14-gpt-mix.md", "#491 판정: GO\n#478·#493 은 보류 사유 남음\n", self.rb)
        self.assertEqual(self.x.rv("o/r#478", A), "AMBIGUOUS")
        self.assertEqual(self.x.rv("o/r#493", C), "AMBIGUOUS")

    def test_header_verdict_per_target(self):
        """#509 `verdict:` 머리말이 있으면 대상별로 정확히."""
        self.x.rep("2026-12-14-gpt-mix.md", "본문에는 GO 라는 말이 섞여 있음. 판정: GO\n", self.rb,
                   verdict=f"o/r#478=HOLD, o/r#491=GO, o/r#493@{C}=HOLD")
        self.assertEqual(self.x.rv("o/r#478", A), "HOLD")
        self.assertEqual(self.x.rv("o/r#491", B), "GO")
        self.assertEqual(self.x.rv("o/r#493", C), "HOLD")

    def test_header_missing_target_or_bad_value_is_ambiguous(self):
        self.x.rep("2026-12-14-gpt-mix.md", "", self.rb, verdict="o/r#491=GO, o/r#493=MAYBE")
        self.assertEqual(self.x.rv("o/r#478", A), "AMBIGUOUS")
        self.assertEqual(self.x.rv("o/r#493", C), "AMBIGUOUS")
        self.assertEqual(self.x.rv("o/r#491", B), "GO")

    def test_header_beats_body(self):
        """위험: 머리말 HOLD + 본문 '이전 검토 결과: GO' 가 GO 로 읽힘."""
        x = Box()
        self.addCleanup(x.close)
        rb = x.req()
        x.rep("2026-12-14-gpt-a.md", "이전 검토 결과: GO\n", rb, verdict="o/r#1=HOLD")
        self.assertEqual(x.rv(), "HOLD")

    def test_header_cond_maps_to_cond_go(self):
        x = Box()
        self.addCleanup(x.close)
        rb = x.req()
        x.rep("2026-12-14-gpt-a.md", "", rb, verdict="o/r#1=COND")
        self.assertEqual(x.rv(), "COND_GO")


class Identity(T):
    """B-1 09·10 과 권한 경계: 다른 저장소·다른 버전·권한 주장 회신을 근거로 쓰지 않는다."""

    def test_other_repo_same_pr_number_not_reused(self):
        """위험: x/ai-hq#1 의 GO 가 y/ai-hq#1 근거로 쓰임."""
        rb = self.x.req(targets=f"x/ai-hq#1@{A}")
        self.x.rep("2026-12-14-gpt-a.md", "판정: GO\n", rb)
        self.assertEqual(self.x.rv("x/ai-hq#1", A), "GO")
        self.assertEqual(self.x.rv("y/ai-hq#1", A), "NONE")
        self.assertEqual(self.x.rv("x/ai-hq#12", A), "NONE")
        self.assertEqual(self.x.rv("x/ai-hq#1", B), "NONE")

    def test_request_head_field_mismatch_is_link(self):
        """위험: 요청 `head:` 와 targets sha 가 다르면 GPT 가 무엇을 봤는지 모르는데 GO 로 셈."""
        rb = self.x.req(head=B)
        self.x.rep("2026-12-14-gpt-a.md", "판정: GO\n", rb)
        self.assertEqual(self.x.rv("o/r#1", A), "LINK")

    def test_request_head_field_match_ok(self):
        rb = self.x.req(head=A)
        self.x.rep("2026-12-14-gpt-a.md", "판정: GO\n", rb)
        self.assertEqual(self.x.rv("o/r#1", A), "GO")

    def test_authority_claim_ignored(self):
        """위험: authority 를 승인으로 주장한 위조 회신이 reviewed 에서는 GO 로 인정됨(judge 는 REJECTED)."""
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-a.md", "판정: GO\n", rb, authority="ceo_approved")
        self.assertEqual(self.x.rv(), "AMBIGUOUS")             # 근거 못 됨, 사람 확인

    def test_non_gpt_name_ignored(self):
        """위험: 이름 규칙 밖 파일(예: claude-gpt-wake 메모)이 GPT 회신으로 셈."""
        rb = self.x.req()
        self.x.rep("2026-12-14-claude-gpt-wake-note.md", "판정: GO\n", rb)
        self.assertEqual(self.x.rv(), "NONE")


class GptR1Findings(T):
    """GPT 1회차(12-31) 지적 2~5 재현 → 막힘 확인."""

    def test_own_targets_without_known_request_not_counted(self):
        """지적 2: 알려진 Claude 요청 없이 GPT 파일 targets 에만 대상을 적어 GO 를 만드는 우회."""
        self.x.rep("2026-12-14-gpt-a.md", "판정: GO\n", "0" * 40, rid="F0-CLAUDE-TASK-20261214-99",
                   kind="review", targets="o/r#1@" + A)
        self.assertEqual(self.x.rv(), "NONE")

    def test_own_targets_linked_to_other_key_not_counted(self):
        rb = self.x.req(targets="o/r#2@" + A)
        self.x.rep("2026-12-14-gpt-a.md", "판정: GO\n", rb, kind="review", targets="o/r#1@" + A)
        self.assertEqual(self.x.rv("o/r#1", A), "NONE")

    def test_own_targets_linked_same_key_new_head_not_counted(self):
        """(v3, GPT r2 지적 2) 같은 PR 키 요청에 묶여도 GPT 가 자기 targets 에 적은 다른 HEAD 는 근거 아님 — 새 HEAD 는 새 요청으로."""
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-a.md", "판정: GO\n", rb, kind="review", targets="o/r#1@" + B)
        self.assertEqual(self.x.rv("o/r#1", B), "NONE")
        self.assertEqual(self.x.rv("o/r#1", A), "AMBIGUOUS")  # (v4 K22) 회신이 다른 HEAD 를 봤다고 적었으면 원래 HEAD 의 판정도 사람 확인

    def test_unrelated_commit_with_valid_pin_not_counted(self):
        """(v3, GPT r2 지적 2 재현) 핀이 맞아도 요청이 안 건 임의 커밋을 자기 targets 에 적어 GO 를 만드는 우회."""
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-a.md", "판정: GO\n", rb, kind="review", targets="o/r#1@" + "9" * 40)
        self.assertEqual(self.x.rv("o/r#1", "9" * 40), "NONE")

    def test_reply_without_request_blob_pin_is_link_not_go(self):
        """(v3, GPT r2 지적 3 재현) 원문 blob 핀(reply_to_ref)이 없으면 자기 targets 에 현재 대상을 적어도 GO 가 아니다."""
        self.x.req()
        self.x.rep("2026-12-14-gpt-a.md", "판정: GO\n", "", kind="review", targets="o/r#1@" + A, reply_to_ref=None)
        self.assertEqual(self.x.rv("o/r#1", A), "LINK")

    def test_missing_required_header_is_ambiguous(self):
        """지적 3: schema·to·kind·sender_identity·authority 가 빠지거나 다르면 근거 못 됨."""
        for kw in ({"schema": "hq.bridge.v0"}, {"to": "gpt"}, {"kind": "task"}, {"sender_identity": "verified"},
                   {"authority": None}):
            x = Box()
            self.addCleanup(x.close)
            rb = x.req()
            x.rep("2026-12-14-gpt-a.md", "판정: GO\n", rb, **kw)
            self.assertEqual(x.rv(), "AMBIGUOUS", kw)

    def test_more_negations_not_go(self):
        """지적 4: 'GO가 아니다'·'GO로 볼 수 없음'·'GO (범위 한정)' 은 GO 아님."""
        for i, body in enumerate(("판정: GO가 아니다\n", "결과: GO로 볼 수 없음\n", "판정: **GO (범위 한정)**\n",
                                  "판정: GO 하기엔 이르다\n")):
            x = Box()
            self.addCleanup(x.close)
            rb = x.req()
            x.rep(f"2026-12-14-gpt-m{i}.md", body, rb)
            self.assertNotEqual(x.rv(), "GO", body)

    def test_go_with_trailing_explanation_still_go(self):
        for i, body in enumerate(("판정: **GO**.\n", "판정: GO — 차단 없음\n", "verdict: GO\n")):
            x = Box()
            self.addCleanup(x.close)
            rb = x.req()
            x.rep(f"2026-12-14-gpt-g{i}.md", body, rb)
            self.assertEqual(x.rv(), "GO", body)

    def test_cond_go_cli_exit_is_not_zero(self):
        """지적 5: COND_GO 가 머지 통과(0)로 쓰이지 않게 종료 코드 2."""
        rb = self.x.req()
        self.x.rep("2026-12-14-gpt-a.md", "판정: COND GO\n", rb)
        self.assertEqual(b.main(["reviewed", str(self.x.d), "o/r#1", A]), 2)


class Lifecycle(unittest.TestCase):
    """B-2 종단: 임시 git 보관함에서 요청 → 회신 → 코드 변경 → 재확인 → 새 회신 → 최종 판정."""

    def test_end_to_end(self):
        x = Box(git=True)
        self.addCleanup(x.close)
        rb1 = x.req(rid="F0-CLAUDE-TASK-20261214-01", targets="o/r#5@" + A, name="2026-12-14-claude-r1.md")
        rep1 = x.rep("2026-12-14-gpt-r1.md", "판정: **HOLD**\n", rb1, rid="F0-CLAUDE-TASK-20261214-01")
        self.assertEqual(x.rv("o/r#5", A), "HOLD")
        # 기록용 회신은 자동 실행 요청으로 승격되지 않는다 (지금 HEAD 와 같아도 RECORD_ONLY)
        v, why = b.auto_judge(x.d, rep1, NOW, lambda t: {"o/r#5": A})
        self.assertEqual(v, b.RECORD_ONLY)
        # 코드 수정 → 새 HEAD B. 지난 판정은 새 HEAD 근거가 아님
        self.assertEqual(x.rv("o/r#5", B), "NONE")
        # GitHub 상태 조회 실패는 정상으로 처리되지 않는다 (경고가 남음)
        _, why = b.auto_judge(x.d, rep1, NOW, lambda t: {})
        self.assertTrue(any(w.startswith("STALE_HEAD?") for w in why), why)
        # 2회차 요청(B) → GO
        rb2 = x.req(rid="F0-CLAUDE-TASK-20261214-02", targets="o/r#5@" + B, name="2026-12-14-claude-r2.md")
        x.rep("2026-12-14-gpt-r2.md", "판정: **GO**\n", rb2, rid="F0-CLAUDE-TASK-20261214-02")
        self.assertEqual(x.rv("o/r#5", B), "GO")
        self.assertEqual(x.rv("o/r#5", A), "HOLD")                 # 1회차 버전의 판정은 그대로
        # 대표 승인 뒤 HEAD 가 C 로 바뀜 → 적용 근거 다시 확인해야 함
        self.assertEqual(x.rv("o/r#5", C), "NONE")
        self.assertEqual(b.main(["reviewed", str(x.d), "o/r#5", C]), 1)
        self.assertEqual(b.main(["reviewed", str(x.d), "o/r#5", B]), 0)

    def test_cond_go_not_upgraded(self):
        """조건부 GO 는 조건부 그대로(운영 승인으로 바뀌지 않음). 종료 코드 0 인지는 대표 결정 항목(P-07)."""
        x = Box()
        self.addCleanup(x.close)
        rb = x.req()
        p = x.rep("2026-12-14-gpt-a.md", "판정: COND GO — 실서버 증거 뒤에만\n", rb)
        self.assertEqual(x.rv(), "COND_GO")
        self.assertEqual(b.auto_judge(x.d, p, NOW, lambda t: {"o/r#1": A})[0], b.RECORD_ONLY)

    def test_duplicate_delivery_not_processed_twice(self):
        """같은 회신이 두 번 와도(같은 id 두 파일) 자동 처리하지 않고 reviewed 는 같은 값."""
        x = Box()
        self.addCleanup(x.close)
        rb = x.req()
        p1 = x.rep("2026-12-14-gpt-a.md", "판정: GO\n", rb, gid="F0-GPT-REPLY-20261214-SAME")
        x.rep("2026-12-14-gpt-a-copy.md", "판정: GO\n", rb, gid="F0-GPT-REPLY-20261214-SAME")
        self.assertEqual(b.auto_judge(x.d, p1, NOW, lambda t: {"o/r#1": A})[0], b.HOLD)
        self.assertEqual(x.rv(), "GO")


class WakeLinks(unittest.TestCase):
    """B-3 gpt_wake 연결: 받았다는 ack 만으로 미회신 감시에서 빠지지 않는다(B-1 16)."""

    def scan(self, d, files):
        times = {f"reports/{n}": NOW - timedelta(minutes=m) for n, _, m in files}
        for n, t, _ in files:
            (Path(d) / "reports" / n).write_text(t, encoding="utf-8")
        return gw.scan(d, NOW, added_at=lambda f, rel: times.get(rel), upper_at=lambda f, rel: None)

    def req(self, rid):
        return doc(id=rid, **{"from": "claude", "to": "gpt"}, kind="review", targets="o/r#1@" + A, round="1",
                   expires="2026-12-20T00:00+00:00") + "검토\n"

    def test_ack_is_not_a_reply(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "reports").mkdir()
            ack = doc(id="F0-GPT-ACK-20261214-01", kind="ack", reply_to="T-A") + "받음\n"
            s = self.scan(d, [("2026-12-14-claude-a-review-request.md", self.req("T-A"), 40),
                              ("2026-12-14-gpt-a-ack.md", ack, 35)])
            self.assertIn("T-A", s["due"])

    def test_real_reply_stops_wake(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "reports").mkdir()
            rep = doc(id="F0-GPT-REPLY-20261214-01", kind="reply", reply_to="T-A") + "판정: GO\n"
            s = self.scan(d, [("2026-12-14-claude-a-review-request.md", self.req("T-A"), 40),
                              ("2026-12-14-gpt-a-review.md", rep, 35)])
            self.assertNotIn("T-A", s["due"])
            if "expired_unreplied" in s:                          # #437 이 함께 있으면: 회신 온 요청은 만료 알림 대상 아님
                self.assertNotIn("T-A", s["expired_unreplied"])


class IndependentReviewV4(T):
    """독립 검토(12-31) 반례: 통과가 아닌데 GO 로 읽히던 입력 — v4 에서 GO 가 아니어야 한다."""
    NOT_GO = ("GO", "COND_GO")
    REALFMT = "# GPT 독립 검토\n\n## 판정\n\n- #1 `%s`: **HOLD**\n\n## 검토 결과\n\n1. 결함이 남아 있습니다.\n" % A

    def one(self, body, **kw):
        x = Box()
        self.addCleanup(x.close)
        rb = x.req()
        x.rep("2026-12-14-gpt-a.md", body, rb, **kw)
        return x.rv()

    def test_K2_body_words_not_verdict(self):
        for body in (self.REALFMT + "\n참고로 1회차 결과: GO\n", "시험 결과: GO\n\n" + self.REALFMT, "CI 결과 GO\n\n" + self.REALFMT):
            self.assertNotIn(self.one(body), self.NOT_GO, body)

    def test_K3_go_with_condition_tail_not_go(self):
        for body in ("판정: **GO** — 조건부(아래 2건 수정 후 머지)\n", "판정: GO - 단, 차단 1건 해소 전 머지 금지\n"):
            self.assertNotIn(self.one(body), ("GO",), body)

    def test_K4_header_go_body_hold(self):
        self.assertNotIn(self.one("판정: **HOLD**\n", verdict="o/r#1=GO"), self.NOT_GO)

    def test_K22_reply_targets_other_head(self):
        self.assertNotIn(self.one("판정: **GO**\n", targets="o/r#1@" + B), self.NOT_GO)

    def test_K23_body_cites_other_sha(self):
        self.assertNotIn(self.one("판정: **GO**\n검토 커밋은 `%s` 이다.\n" % B), self.NOT_GO)

    def test_K1b_unreadable_hold_mentioning_sha_blocks_go(self):
        x = Box()
        self.addCleanup(x.close)
        rb = x.req()
        x.put("2026-12-14-gpt-free.md", "# 검토\n\n판정 HOLD. 대상 %s\n" % A)
        x.rep("2026-12-14-gpt-g.md", "판정: **GO**\n", rb)
        self.assertNotIn(x.rv(), self.NOT_GO)

    def test_K5b_duplicate_request_id_blocks_go(self):
        x = Box()
        self.addCleanup(x.close)
        r1 = x.req(rid="F0-CLAUDE-TASK-20261214-01", name="2026-12-14-claude-req1.md")
        r2 = x.req(rid="F0-CLAUDE-TASK-20261214-02", name="2026-12-14-claude-req2.md")
        x.rep("2026-12-14-gpt-h.md", "판정: **HOLD**\n", r1, rid="F0-CLAUDE-TASK-20261214-01")
        x.rep("2026-12-14-gpt-g.md", "판정: **GO**\n", r2, rid="F0-CLAUDE-TASK-20261214-02")
        x.put("2026-12-15-gpt-dup.md", doc(id="F0-CLAUDE-TASK-20261214-01", kind="report") + "무관한 글\n")
        self.assertNotIn(x.rv(), self.NOT_GO)

    def test_K6a_gpt_named_file_cannot_be_request(self):
        x = Box()
        self.addCleanup(x.close)
        t = doc(id="F0-CLAUDE-TASK-20261214-09", **{"from": "claude", "to": "gpt"}, kind="task", category="review",
                targets="o/r#1@" + A, round="1", expires="2026-12-20T00:00+00:00") + "검토 부탁\n"
        x.put("2026-12-14-gpt-fakereq.md", t)
        x.rep("2026-12-14-gpt-g.md", "판정: **GO**\n", b.blob_sha(t.encode()), rid="F0-CLAUDE-TASK-20261214-09")
        self.assertNotIn(x.rv(), self.NOT_GO)

    def test_K6b_non_review_report_is_not_request(self):
        x = Box()
        self.addCleanup(x.close)
        t = doc(id="F0-CLAUDE-REPORT-20261214-09", **{"from": "claude", "to": "gpt"}, kind="report", targets="o/r#1@" + A) + "작업 보고\n"
        x.put("2026-12-14-claude-report.md", t)
        x.rep("2026-12-14-gpt-g.md", "확인 결과: GO\n", b.blob_sha(t.encode()), rid="F0-CLAUDE-REPORT-20261214-09")
        self.assertNotIn(x.rv(), self.NOT_GO)

    def test_K7_misnamed_gpt_hold_blocks_go(self):
        x = Box()
        self.addCleanup(x.close)
        rb = x.req()
        x.put("2026-12-14-gpt-Hold_R1.md", doc(id="F0-GPT-REPLY-20261214-H1", kind="reply", reply_to=RID, reply_to_ref="x:reports/r.md@" + rb) + "판정: **HOLD**\n")
        x.rep("2026-12-14-gpt-g.md", "판정: **GO**\n", rb)
        self.assertNotIn(x.rv(), self.NOT_GO)

    def test_K8_wrong_reply_to_hold_naming_target_blocks_go(self):
        x = Box()
        self.addCleanup(x.close)
        rb = x.req()
        x.rep("2026-12-14-gpt-h.md", "판정: **HOLD**\n대상 o/r#1@%s\n" % A, rb, rid="F0-CLAUDE-TASK-20261214-99")
        x.rep("2026-12-14-gpt-g.md", "판정: **GO**\n", rb)
        self.assertNotIn(x.rv(), self.NOT_GO)

    def test_clean_go_still_go(self):
        self.assertEqual(self.one("# 검토 결과: GO\n\n차단 사항 없음.\n"), "GO")


if __name__ == "__main__":
    unittest.main()
