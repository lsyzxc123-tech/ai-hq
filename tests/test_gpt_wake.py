"""GPT 자동 깨우기 판정 시험 (사용자 12-16 승인 조건: 20분 미회신·요청당 1회·처리 중 중복·무한 반복·상한 유지).
python -m unittest tests.test_gpt_wake"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "bridge"))

import gpt_wake as gw  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 16, 3, 0, tzinfo=UTC)


def req(bid, expires="2026-12-17T21:00+09:00", to="gpt", kind="task"):
    return ("# 요청\n\n```hq-bridge\nschema: hq.bridge.v1\n"
            f"id: {bid}\nkind: {kind}\nfrom: claude\nto: {to}\ncategory: review\nround: 1\nexpires: {expires}\n"
            "sender_identity: unverified\nauthority: ai_recommendation\ncost: 0\n```\n")


def reply(bid):
    return ("```hq-bridge\nschema: hq.bridge.v1\nid: R-" + bid + "\nkind: result\nfrom: gpt\nto: claude\n"
            f"category: review\nreply_to: {bid}\n```\n결과\n")


class Box:
    """임시 보관함 + 파일별 추가 시각(added_at 주입)."""

    def __init__(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        (self.root / "reports").mkdir()
        self.times = {}

    def add(self, name, text, minutes_ago):
        (self.root / "reports" / name).write_text(text, encoding="utf-8")
        self.times[f"reports/{name}"] = NOW - timedelta(minutes=minutes_ago) if minutes_ago is not None else None

    def added_at(self, folder, rel):
        return self.times.get(rel)

    def scan(self, now=NOW):
        return gw.scan(self.root, now, added_at=self.added_at)


class Judge(unittest.TestCase):
    def setUp(self):
        self.b = Box()

    def tearDown(self):
        self.b.td.cleanup()

    def test_due_after_20min_only(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 25)
        self.b.add("2026-12-16-claude-b-review-request.md", req("T-B"), 10)
        self.assertEqual(self.b.scan()["due"], ["T-A"])

    def test_replied_not_due(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 40)
        self.b.add("2026-12-16-gpt-a-review.md", reply("T-A"), 30)
        self.assertEqual(self.b.scan()["due"], [])

    def test_once_per_request_then_exhausted(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 60)
        self.b.add("2026-12-16-claude-gpt-wake-1130.md", gw.memo_text(["T-A"], NOW), 30)
        s = self.b.scan()
        self.assertEqual(s["due"], [])
        self.assertEqual(s["exhausted"], ["T-A"])  # 더 깨우지 않고 대표에게 알릴 대상

    def test_exhausted_waits_20min_after_wake(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 60)
        self.b.add("2026-12-16-claude-gpt-wake-1130.md", gw.memo_text(["T-A"], NOW), 5)
        s = self.b.scan()
        self.assertEqual((s["due"], s["exhausted"]), ([], []))

    def test_busy_gpt_recent_reply_blocks(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 40)
        self.b.add("2026-12-16-gpt-other-review.md", reply("T-X"), 2)
        s = self.b.scan()
        self.assertTrue(s["busy"])
        self.assertEqual(s["due"], [])

    def test_cooldown_other_wake_blocks_new_ids(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 40)
        self.b.add("2026-12-16-claude-b-review-request.md", req("T-B"), 40)
        self.b.add("2026-12-16-claude-gpt-wake-1150.md", gw.memo_text(["T-A"], NOW), 10)
        s = self.b.scan()
        self.assertTrue(s["cooldown"])
        self.assertEqual(s["due"], [])
        s2 = self.b.scan(NOW + timedelta(minutes=11))
        self.assertEqual(s2["due"], ["T-B"])  # T-A 는 이미 깨움 → 다시 안 깨움

    def test_expired_and_non_gpt_ignored(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A", expires="2026-12-16T09:00+09:00"), 90)
        self.b.add("2026-12-16-claude-b-report.md", req("T-B", to="user"), 90)
        self.b.add("2026-12-16-claude-c-report.md", req("T-C", kind="report"), 90)
        self.assertEqual(self.b.scan()["due"], [])

    def test_unknown_time_or_bad_block_not_woken(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), None)
        self.b.add("2026-12-16-claude-b-review-request.md", req("T-B", expires="모름"), 90)
        s = self.b.scan()
        self.assertEqual(s["due"], [])
        self.assertEqual(len(s["unknown"]), 2)

    def test_duplicate_id_not_woken(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 90)
        self.b.add("2026-12-16-claude-a2-review-request.md", req("T-A"), 80)
        self.assertEqual(self.b.scan()["due"], [])

    def test_wake_memo_unknown_time_counts_as_now(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 60)
        self.b.add("2026-12-16-claude-gpt-wake-1100.md", gw.memo_text(["T-A"], NOW), None)
        s = self.b.scan()
        self.assertTrue(s["cooldown"])
        self.assertEqual((s["due"], s["exhausted"]), ([], []))

    def test_memo_is_not_a_request(self):
        t = gw.memo_text(["T-A", "T-B"], NOW)
        self.assertNotIn("hq-bridge", t)
        self.assertEqual(gw._wake_ids(t), {"T-A", "T-B"})
        self.b.add("2026-12-16-claude-gpt-wake-1100.md", t, 90)
        self.assertEqual(self.b.scan()["due"], [])  # 메모 자체는 깨울 대상이 아님 (무한 반복 X)

    def test_marker_counts_as_woken_and_notified_24h(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 90)
        (self.b.root / "wakes").mkdir()
        mk = gw.marker_text("T-A", NOW - timedelta(minutes=60))
        (self.b.root / "wakes" / "T-A.md").write_text(mk, encoding="utf-8")
        s = self.b.scan()
        self.assertEqual((s["due"], s["exhausted"]), ([], ["T-A"]))
        (self.b.root / "wakes" / "T-A.md").write_text(mk + f"notified: {(NOW - timedelta(hours=2)).isoformat()}\n", encoding="utf-8")
        self.assertEqual(self.b.scan()["exhausted"], [])  # 24시간 안엔 다시 안 알림
        self.assertEqual(self.b.scan(NOW + timedelta(hours=23))["exhausted"], ["T-A"])

    def test_marker_bad_or_future_time_counts_as_now(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 90)
        (self.b.root / "wakes").mkdir()
        (self.b.root / "wakes" / "T-A.md").write_text("wake_for: T-A\nat: 2099-01-01T00:00:00+00:00\n", encoding="utf-8")
        s = self.b.scan()
        self.assertTrue(s["cooldown"])
        self.assertEqual((s["due"], s["exhausted"]), ([], []))

    def test_paths_for_due_and_memo_lists_them(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 90)
        s = self.b.scan()
        self.assertEqual(s["paths"], {"T-A": "reports/2026-12-16-claude-a-review-request.md"})
        t = gw.memo_text(["T-A"], NOW, s["paths"])
        self.assertIn("- T-A: reports/2026-12-16-claude-a-review-request.md", t)
        self.assertNotIn("hq-bridge", t)
        self.assertEqual(gw._wake_ids(t), {"T-A"})  # 경로 줄이 wake_for 를 바꾸지 않음

    def test_memo_drops_unsafe_paths(self):
        t = gw.memo_text(["T-A", "T-B"], NOW, {"T-A": "../etc/passwd", "T-B": "reports/x y.md"})
        self.assertNotIn("읽을 요청 파일", t)
        self.assertNotIn("passwd", t)

    def test_memo_id_validation(self):
        with self.assertRaises(ValueError):
            gw.memo_text([], NOW)
        with self.assertRaises(ValueError):
            gw.memo_text(["a b"], NOW)
        with self.assertRaises(ValueError):
            gw.memo_text([f"T-{i:03d}" for i in range(gw.MAX_IDS + 1)], NOW)


def _env(date=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return env


def G(cwd, *args, date=None):
    return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=cwd, env=_env(date), check=True,
                          capture_output=True, text=True)


class Claim(unittest.TestCase):
    """표식 push 선점: 두 세션이 같은 id 를 동시에 깨우려 하면 한쪽만 성공."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        r = Path(self.td.name)
        self.bare = r / "inbox.git"
        G(r, "init", "-q", "--bare", "-b", "main", str(self.bare))
        seed = r / "seed"
        G(r, "clone", "-q", str(self.bare), str(seed))
        G(seed, "checkout", "-q", "-b", "main")
        (seed / "reports").mkdir()
        (seed / "reports" / "2026-12-16-claude-a-review-request.md").write_text(req("T-A"), encoding="utf-8")
        G(seed, "add", ".")
        G(seed, "commit", "-q", "-m", "req", date="2026-12-16T02:00:00+00:00")
        G(seed, "push", "-q", "origin", "main")
        self.a, self.b = r / "a", r / "b"
        for c in (self.a, self.b):
            G(r, "clone", "-q", "-b", "main", str(self.bare), str(c))
            # gw.claim 은 환경 변수 없이 git 을 부른다 → 저장소 자체 설정으로 신원·줄바꿈 고정 (Windows CI 엔 전역 신원 없음)
            G(c, "config", "user.name", "t")
            G(c, "config", "user.email", "t@example.invalid")
            G(c, "config", "core.autocrlf", "false")

    def tearDown(self):
        self.td.cleanup()

    def test_two_sessions_only_one_wins(self):
        ok_a, memo = gw.claim(self.a, ["T-A"], NOW, git="git", origin_re=None)
        ok_b, why = gw.claim(self.b, ["T-A"], NOW, git="git", origin_re=None)
        self.assertTrue(ok_a, memo)
        self.assertIn("wake_for: T-A", memo)
        self.assertFalse(ok_b)
        self.assertEqual(G(self.b, "status", "--porcelain").stdout, "")  # 진 쪽은 로컬 커밋 되돌림
        G(self.b, "pull", "-q", "origin", "main")
        ok_b2, why2 = gw.claim(self.b, ["T-A"], NOW + timedelta(minutes=30), git="git", origin_re=None)
        self.assertFalse(ok_b2)  # 표식이 main 에 있어 PR 이 열린 채·머지 전이어도 다시 안 깨움
        self.assertIn("깨울 대상 아님", why2)

    def test_both_scan_due_before_any_push_still_one(self):
        """둘 다 due 를 본 뒤(TOCTOU) 동시에 push 해도 non-ff 로 한쪽만."""
        self.assertEqual(gw.scan(self.a, NOW)["due"], ["T-A"])
        self.assertEqual(gw.scan(self.b, NOW)["due"], ["T-A"])
        res = [gw.claim(c, ["T-A"], NOW, git="git", origin_re=None)[0] for c in (self.a, self.b)]
        self.assertEqual(sorted(res), [False, True])

    def test_notified_records_and_dirty_refused(self):
        self.assertTrue(gw.claim(self.a, ["T-A"], NOW, git="git", origin_re=None)[0])
        later = NOW + timedelta(minutes=30)
        self.assertEqual(gw.scan(self.a, later)["exhausted"], ["T-A"])
        self.assertTrue(gw.mark_notified(self.a, ["T-A"], later, git="git", origin_re=None)[0])
        self.assertEqual(gw.scan(self.a, later)["exhausted"], [])
        (self.a / "junk.txt").write_text("x", encoding="utf-8")
        self.assertFalse(gw.mark_notified(self.a, ["T-A"], later, git="git", origin_re=None)[0])

    def test_origin_check(self):
        ok, why = gw.claim(self.a, ["T-A"], NOW, git="git")  # 기본 origin 검사: 임시 저장소는 보관함이 아님
        self.assertFalse(ok)
        self.assertIn("origin", why)

    def test_shallow_flag(self):
        self.assertFalse(gw.scan(self.a, NOW)["shallow"])
        sh = Path(self.td.name) / "sh"
        G(Path(self.td.name), "clone", "-q", "--depth", "1", f"file://{self.bare.as_posix()}", str(sh))
        s = gw.scan(sh, NOW)
        self.assertTrue(s["shallow"])
        self.assertEqual(s["due"], [])  # 경계 커밋 = 시각 모름 → 안 깨움


class RealGit(unittest.TestCase):
    """실제 git 으로 추가 시각 읽기 + 얕은 복제 경계는 모름(None)."""

    def _git(self, cwd, *args, date=None):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        if date:
            env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=cwd, env=env, check=True, capture_output=True)

    def test_added_at_and_shallow_boundary(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            (src / "reports").mkdir(parents=True)
            self._git(src, "init", "-q", "-b", "main")
            (src / "reports" / "old.md").write_text("x", encoding="utf-8")
            self._git(src, "add", ".")
            self._git(src, "commit", "-q", "-m", "a", date="2026-12-16T02:00:00+00:00")
            (src / "reports" / "new.md").write_text("y", encoding="utf-8")
            self._git(src, "add", ".")
            self._git(src, "commit", "-q", "-m", "b", date="2026-12-16T02:30:00+00:00")
            self.assertEqual(gw._added_at(src, "reports/old.md"), datetime(2026, 12, 16, 2, 0, tzinfo=UTC))
            self.assertEqual(gw._added_at(src, "reports/new.md"), datetime(2026, 12, 16, 2, 30, tzinfo=UTC))
            self.assertIsNone(gw._added_at(src, "reports/none.md"))
            sh = Path(td) / "sh"
            subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{src.as_posix()}", str(sh)], check=True,
                           capture_output=True)
            self.assertIsNone(gw._added_at(sh, "reports/old.md"))  # 경계 커밋 = 진짜 추가 시각 모름


class Regress1218(unittest.TestCase):
    """야간 1218-02 격리 시험에서 찾은 결함 재발 방지: 영구 cooldown·이름 오분류·push 응답 유실·실패 뒤 찌꺼기·중복 id·옛 메모 알림."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.r = Path(self.td.name)
        self.bare = self.r / "inbox.git"
        G(self.r, "init", "-q", "--bare", "-b", "main", str(self.bare))
        self.seed = self.r / "seed"
        G(self.r, "clone", "-q", str(self.bare), str(self.seed))
        G(self.seed, "checkout", "-q", "-b", "main")

    def tearDown(self):
        self.td.cleanup()

    def commit(self, files, when):
        for rel, text in files.items():
            p = self.seed / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8", newline="\n")
        G(self.seed, "add", ".")
        G(self.seed, "commit", "-q", "-m", "c", date=when.isoformat())
        G(self.seed, "push", "-q", "origin", "main")

    def clone(self, name, *extra):
        c = self.r / name
        G(self.r, "clone", "-q", *extra, "-b", "main", f"file://{self.bare.as_posix()}", str(c))
        for k, v in (("user.name", "t"), ("user.email", "t@example.invalid"), ("core.autocrlf", "false")):
            G(c, "config", k, v)
        return c

    def test_shallow_boundary_memo_not_permanent_cooldown(self):
        self.commit({"reports/2026-12-13-claude-gpt-wake-1000.md": gw.memo_text(["T-OLD"], NOW)}, NOW - timedelta(days=3))
        self.commit({"reports/2026-12-14-claude-x.md": "x\n"}, NOW - timedelta(days=2))
        self.commit({"reports/2026-12-16-claude-b-review-request.md": req("T-B")}, NOW - timedelta(minutes=25))
        since = (NOW - timedelta(days=2, hours=12)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        s = gw.scan(self.clone("sh", f"--shallow-since={since}"), NOW)
        self.assertTrue(s["shallow"])
        self.assertEqual((s["cooldown"], s["due"]), (False, ["T-B"]))

    def test_broken_marker_uses_git_time_not_forever_now(self):
        self.commit({"wakes/T-OLD.md": "wake_for: T-OLD\n"}, NOW - timedelta(days=1))
        self.commit({"reports/2026-12-16-claude-b-review-request.md": req("T-B")}, NOW - timedelta(minutes=25))
        s = gw.scan(self.clone("a"), NOW)
        self.assertEqual((s["cooldown"], s["due"]), (False, ["T-B"]))

    def test_push_response_lost_counts_as_claimed(self):
        self.commit({"reports/2026-12-16-claude-a-review-request.md": req("T-A")}, NOW - timedelta(minutes=25))
        a = self.clone("a")
        real = gw.subprocess.run

        def lossy(cmd, *k, **kw):
            r = real(cmd, *k, **kw)
            return subprocess.CompletedProcess(cmd, 1, "", "응답 유실(모의)") if "push" in cmd else r
        with mock.patch.object(gw.subprocess, "run", lossy):
            ok, out = gw.claim(a, ["T-A"], NOW, origin_re=None)
        self.assertTrue(ok, out)
        self.assertIn("wake_for: T-A", out)

    def test_commit_failure_leaves_clean_tree(self):
        self.commit({"reports/2026-12-16-claude-a-review-request.md": req("T-A")}, NOW - timedelta(minutes=25))
        a = self.clone("a")
        real = gw.subprocess.run

        def addfail(cmd, *k, **kw):
            return subprocess.CompletedProcess(cmd, 1, "", "모의 실패") if "add" in cmd else real(cmd, *k, **kw)
        with mock.patch.object(gw.subprocess, "run", addfail):
            self.assertFalse(gw.claim(a, ["T-A"], NOW, origin_re=None)[0])
        self.assertEqual(G(a, "status", "--porcelain").stdout, "")
        self.assertTrue(gw.claim(a, ["T-A"], NOW, origin_re=None)[0])

    def _lossy_after(self, then):
        real = gw.subprocess.run

        def f(cmd, *k, **kw):
            r = real(cmd, *k, **kw)
            if "push" in cmd and r.returncode == 0:
                then()
                return subprocess.CompletedProcess(cmd, 1, "", "응답 유실(모의)")
            return r
        return f

    def test_push_lost_then_remote_advanced_still_claimed(self):
        self.commit({"reports/2026-12-16-claude-a-review-request.md": req("T-A")}, NOW - timedelta(minutes=25))
        a = self.clone("a")

        def other():  # 내 push 성공 직후 다른 정상 커밋이 main 에 들어옴
            G(self.seed, "pull", "-q", "--no-rebase", "origin", "main")
            self.commit({"reports/2026-12-16-claude-other.md": "o\n"}, NOW)
        with mock.patch.object(gw.subprocess, "run", self._lossy_after(other)):
            ok, out = gw.claim(a, ["T-A"], NOW, origin_re=None)
        self.assertTrue(ok, out)
        self.assertIn("wake_for: T-A", out)

    def test_push_lost_then_marker_replaced_not_claimed(self):
        self.commit({"reports/2026-12-16-claude-a-review-request.md": req("T-A")}, NOW - timedelta(minutes=25))
        a = self.clone("a")

        def other():  # 뒤 커밋이 표식을 바꿈 → 내 선점으로 인정하면 안 됨
            G(self.seed, "pull", "-q", "--no-rebase", "origin", "main")
            self.commit({"wakes/T-A.md": gw.marker_text("T-A", NOW, nonce="other")}, NOW)
        with mock.patch.object(gw.subprocess, "run", self._lossy_after(other)):
            ok, out = gw.claim(a, ["T-A"], NOW, origin_re=None)
        self.assertFalse(ok, out)
        self.assertEqual(G(a, "status", "--porcelain").stdout, "")

    def test_second_path_exists_writes_nothing(self):
        self.commit({"reports/2026-12-16-claude-a-review-request.md": req("T-A")}, NOW - timedelta(minutes=25))
        a = self.clone("a")
        (a / "wakes").mkdir()
        (a / "wakes" / "T-B.md").write_text("x", encoding="utf-8")
        files = {"wakes/T-A.md": ("a\n", True), "wakes/T-B.md": ("b\n", True)}
        ok, why = gw._push_files(a, files, "m", "git", None)
        self.assertFalse(ok)
        self.assertFalse((a / "wakes" / "T-A.md").exists())

    def test_write_error_midway_cleans_up(self):
        self.commit({"reports/2026-12-16-claude-a-review-request.md": req("T-A")}, NOW - timedelta(minutes=25))
        a = self.clone("a")
        real = Path.write_text
        calls = []

        def boom(self_, *k, **kw):
            calls.append(self_)
            if len(calls) == 2:
                raise OSError("모의 쓰기 실패")
            return real(self_, *k, **kw)
        files = {"wakes/T-A.md": ("a\n", True), "wakes/T-B.md": ("b\n", True)}
        with mock.patch.object(Path, "write_text", boom), self.assertRaises(OSError):
            gw._push_files(a, files, "m", "git", None)
        self.assertEqual(G(a, "status", "--porcelain", "--untracked-files=all").stdout, "")
        self.assertFalse((a / "wakes").exists())

    def test_mkdir_error_cleans_up(self):
        self.commit({"reports/2026-12-16-claude-a-review-request.md": req("T-A")}, NOW - timedelta(minutes=25))
        a = self.clone("a")
        with mock.patch.object(Path, "mkdir", side_effect=OSError("모의 폴더 실패")), self.assertRaises(OSError):
            gw._push_files(a, {"wakes/T-A.md": ("a\n", True)}, "m", "git", None)
        self.assertEqual(G(a, "status", "--porcelain", "--untracked-files=all").stdout, "")
        self.assertTrue(gw.claim(a, ["T-A"], NOW, origin_re=None)[0])

    def test_legacy_memo_only_id_notified_recordable(self):
        self.commit({"reports/2026-12-16-claude-a-review-request.md": req("T-A")}, NOW - timedelta(minutes=90))
        self.commit({"reports/2026-12-16-claude-gpt-wake-0230.md": gw.memo_text(["T-A"], NOW)}, NOW - timedelta(minutes=30))
        a = self.clone("a")
        self.assertEqual(gw.scan(a, NOW)["exhausted"], ["T-A"])
        self.assertTrue(gw.mark_notified(a, ["T-A"], NOW, origin_re=None)[0])
        s = gw.scan(a, NOW)
        self.assertEqual((s["exhausted"], s["cooldown"]), ([], False))  # 새 표식은 메모 시각으로 → 새 cooldown 없음


class Regress1218Pure(unittest.TestCase):
    def setUp(self):
        self.b = Box()

    def tearDown(self):
        self.b.td.cleanup()

    def test_claude_name_with_gpt_is_request_not_gpt_activity(self):
        self.b.add("2026-12-17-claude-gpt-bundle-a1.md", req("T-A"), 25)
        self.b.add("2026-12-17-claude-gpt-note.md", "메모\n", 1)
        s = self.b.scan()
        self.assertEqual((s["due"], s["busy"]), (["T-A"], False))

    def test_duplicate_id_conflict_and_precheck(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A"), 90)
        self.b.add("2026-12-16-claude-a2-review-request.md", req("T-A"), 80)
        self.assertEqual(self.b.scan()["conflict"], ["T-A"])
        root = self.b.root
        self.assertFalse(gw.precheck(root, "reports/2026-12-16-claude-a3-review-request.md", req("T-A"))[0])  # 같은 id
        self.assertFalse(gw.precheck(root, "reports/2026-12-16-claude-a-review-request.md", req("T-Z"))[0])  # 경로 덮어쓰기
        self.assertFalse(gw.precheck(root, "reports/2026-12-16-gpt-x.md", req("T-Y"))[0])  # Claude 이름 아님
        self.assertFalse(gw.precheck(root, "reports/2026-12-16-claude-y.md", "블록 없음")[0])
        self.assertTrue(gw.precheck(root, "reports/2026-12-16-claude-c-review-request.md", req("T-C"), now=NOW)[0])

    def test_precheck_needs_expires_or_request_falls_out_of_wake(self):
        """expires 없는 요청은 scan 이 unknown 으로 빼서 깨우기·미회신 알림이 안 온다 → 올리기 전에 막는다."""
        no_exp = req("T-N").replace("expires: 2026-12-17T21:00+09:00\n", "")
        self.b.add("2026-12-16-claude-n-review-request.md", no_exp, 300)
        s = self.b.scan()
        self.assertEqual((s["due"], s["exhausted"]), ([], []))  # 5시간 지나도 그물 밖(지금 동작 기록)
        self.assertIn("reports/2026-12-16-claude-n-review-request.md", s["unknown"])
        root = self.b.root
        ok, why = gw.precheck(root, "reports/2026-12-16-claude-n2-review-request.md", no_exp.replace("T-N", "T-N2"), now=NOW)
        self.assertFalse(ok)
        self.assertIn("expires", why)
        self.assertFalse(gw.precheck(root, "reports/2026-12-16-claude-n3.md", req("T-N3", expires="없음"), now=NOW)[0])
        self.assertFalse(gw.precheck(root, "reports/2026-12-16-claude-n4.md", req("T-N4", expires="2026-12-16T12:30+09:00"), now=NOW)[0])  # 30분 뒤 만료
        self.assertTrue(gw.precheck(root, "reports/2026-12-16-claude-n5.md", req("T-N5"), now=NOW)[0])

    def test_marker_has_unique_claim_nonce(self):
        self.assertNotEqual(gw.marker_text("T-A", NOW), gw.marker_text("T-A", NOW))
        self.assertEqual(gw._marker(gw.marker_text("T-A", NOW))[:2], ({"T-A"}, NOW))


if __name__ == "__main__":
    unittest.main()


class ExpiredUnreplied(unittest.TestCase):
    """회신 없이 만료된 요청이 due·exhausted 어디에도 안 남아 조용히 사라지던 구멍 (12-22 야간 모의)."""

    def setUp(self):
        self.b = Box()
        (self.b.root / "wakes").mkdir()

    def tearDown(self):
        self.b.td.cleanup()

    def test_expired_without_reply_listed_once(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A", expires="2026-12-16T02:00+00:00"), 180)
        self.b.add("2026-12-16-claude-b-review-request.md", req("T-B", expires="2026-12-16T02:00+00:00"), 180)
        self.b.add("2026-12-16-gpt-b-review.md", reply("T-B"), 150)
        s = self.b.scan()
        self.assertEqual(s["expired_unreplied"], ["T-A"])           # 회신 온 T-B 는 아님
        self.assertEqual(s["due"], [])
        self.assertIn("T-A", s["paths"])
        (self.b.root / "wakes" / "T-A.md").write_text(gw.marker_text("T-A", NOW) + f"notified: {NOW.isoformat()}\n",
                                                      encoding="utf-8")
        self.assertEqual(self.b.scan()["expired_unreplied"], [])     # 알린 뒤엔 다시 안 뜸

    def test_woken_then_expired_still_reported(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A", expires="2026-12-16T02:30+00:00"), 120)
        (self.b.root / "wakes" / "T-A.md").write_text(gw.marker_text("T-A", NOW - timedelta(minutes=90)), encoding="utf-8")
        s = self.b.scan()
        self.assertEqual(s["exhausted"], [])                        # 만료라 exhausted 에서 빠짐
        self.assertEqual(s["expired_unreplied"], ["T-A"])           # 대신 여기서 알림

    def test_old_expiry_not_flooded(self):
        self.b.add("2026-12-10-claude-a-review-request.md", req("T-A", expires="2026-12-10T02:00+00:00"), 60 * 24 * 6)
        self.assertEqual(self.b.scan()["expired_unreplied"], [])     # 72시간 넘은 옛 만료는 첫 실행에 한꺼번에 뜨지 않음

    def test_reissued_id_handled_by_live_request(self):
        self.b.add("2026-12-16-claude-a-review-request.md", req("T-A", expires="2026-12-16T02:00+00:00"), 180)
        self.b.add("2026-12-16-claude-a2-review-request.md", req("T-A"), 30)
        self.assertEqual(self.b.scan()["expired_unreplied"], [])
