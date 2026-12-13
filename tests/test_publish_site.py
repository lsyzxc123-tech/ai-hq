"""본사 사이트 게시 스크립트(dashboard/publish_site.sh) 시험. 로컬 임시 저장소만 쓴다(네트워크·토큰·실제 저장소 없음).

P1 3건(GPT 12-11 22:53 #243 HOLD)을 각각 따로 재현한다:
  ① 복사·삭제·add 실패 → 불완전한 사이트를 올리지 않는다   ② commit 실패 + push 성공(기존 커밋 재푸시) → 성공으로 표시하지 않는다
  ③ 최신성: 실행 시작 시각 기준(없으면 중단), 시작 뒤 올라온 더 새 게시는 덮어쓰지 않음, 같은 초는 덮어씀
그 밖에: 필수 산출물 검증, 푸시가 거짓 성공을 말하는 경우, 강제 푸시 금지 저장소에서 성공, 끼어들기 재시도.
"""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "dashboard" / "publish_site.sh"
NF_HOOK = ('#!/bin/sh\nwhile read old new ref; do\n  [ "$old" = 0000000000000000000000000000000000000000 ] && continue\n'
           '  git merge-base --is-ancestor "$old" "$new" || { echo "GH013 non-fast-forward"; exit 1; }\ndone\n')


def sh(*a, cwd=None, env=None, check=True):
    r = subprocess.run(a, cwd=cwd, env=env, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"{a} -> {r.stderr}")
    return r


GIT_ID = ("-c", "user.name=t", "-c", "user.email=t@t")


@unittest.skipIf(sys.platform == "win32", "게시 스크립트는 리눅스 실행기(bash·git hook)에서만 돈다")
class PublishSite(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pubsite-"))
        self.remote = self.tmp / "remote.git"
        sh("git", "init", "-q", "--bare", "-b", "main", str(self.remote))
        hook = self.remote / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(NF_HOOK)
        hook.chmod(0o755)
        self.commit_remote("index.html", "old", "옛 게시", "2020-01-01T00:00:00")
        self.work = self.tmp / "work"
        (self.work / "site").mkdir(parents=True)
        (self.work / "site" / "index.html").write_text("v1")
        self.env = {**os.environ, "HQ_DASHBOARD_REMOTE_URL": str(self.remote), "HQ_PUBLISH_RETRY_SLEEP": "0",
                    "HQ_RUN_START_TS": str(int(time.time()) - 3)}

    def commit_remote(self, name, text, msg, date, extra_env=None):
        c = self.tmp / f"c{len(list(self.tmp.iterdir()))}"
        if (self.remote / "refs/heads/main").exists():
            sh("git", "clone", "-q", str(self.remote), str(c))
        else:
            sh("git", "init", "-q", "-b", "main", str(c))
        (c / name).write_text(text)
        sh("git", "-C", str(c), "add", "-A")
        e = {**os.environ, "GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date}
        sh("git", "-C", str(c), *GIT_ID, "commit", "-qm", msg, env=e)
        sh("git", "-C", str(c), "push", "-q", str(self.remote), "HEAD:main")

    def wrapper(self, cmd, body):
        d = self.tmp / "bin"
        d.mkdir(exist_ok=True)
        f = d / cmd
        f.write_text(body)
        f.chmod(0o755)
        self.env["PATH"] = f"{d}:{os.environ['PATH']}"

    def git_wrapper(self, fail_word, exit_code=1, silent_ok=False):
        """git 호출 인자에 fail_word 가 있으면 실패(또는 silent_ok 면 아무것도 안 하고 성공이라고 거짓말)."""
        real = sh("bash", "-c", "command -v git").stdout.strip()
        act = "exit 0" if silent_ok else f"echo 'injected failure' >&2; exit {exit_code}"
        self.wrapper("git", f'#!/bin/sh\nfor a in "$@"; do [ "$a" = "{fail_word}" ] && {{ {act}; }}; done\nexec "{real}" "$@"\n')

    def run_pub(self):
        return sh("bash", str(SCRIPT), cwd=self.work, env=self.env, check=False)

    def head(self):
        return sh("git", "--git-dir", str(self.remote), "rev-parse", "main").stdout.strip()

    def content(self):
        return sh("git", "--git-dir", str(self.remote), "show", "main:index.html").stdout

    def log(self):
        return sh("git", "--git-dir", str(self.remote), "log", "--format=%s", "main").stdout.split("\n")[:-1]

    def assert_blocked(self, r, before, why=""):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("게시 완료", r.stdout)
        self.assertEqual(self.head(), before, f"원격이 바뀜 {why}")
        self.assertEqual(self.content(), "old")

    # ---- 정상 경로
    def test_publish_on_repo_that_blocks_force_push_keeps_history(self):
        r = self.run_pub()
        self.assertEqual((r.returncode, "게시 완료" in r.stdout), (0, True), r.stdout + r.stderr)
        self.assertEqual(self.content(), "v1")
        self.assertEqual(self.log()[-1], "옛 게시")
        self.assertEqual(len(self.log()), 2)

    def test_same_content_makes_no_commit(self):
        self.run_pub()
        n = len(self.log())
        self.env["HQ_RUN_START_TS"] = str(int(time.time()) + 2)  # 다음 실행(앞 게시 뒤에 시작)
        r = self.run_pub()
        self.assertEqual(r.returncode, 0)
        self.assertIn("변화 없음", r.stdout)
        self.assertEqual(len(self.log()), n)

    def test_cname_only_when_variable_set(self):
        r = self.run_pub()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        files = sh("git", "--git-dir", str(self.remote), "ls-tree", "--name-only", "main").stdout.split()
        self.assertNotIn("CNAME", files)  # 변수 없음 = 지금과 같음
        self.env["HQ_SITE_CNAME"] = "hq.example.dev"
        self.env["HQ_RUN_START_TS"] = str(int(time.time()) + 2)
        r = self.run_pub()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cname = sh("git", "--git-dir", str(self.remote), "show", "main:CNAME").stdout
        self.assertEqual(cname, "hq.example.dev\n")
        self.assertEqual(self.content(), "v1")

    def test_bad_cname_blocks_publish(self):
        before = self.head()
        for bad in ("hq.example.dev evil.com", "HQ.Example.dev", "nodot", "a.b/../c", "x.dev\nother.dev", "-a.dev"):
            self.env["HQ_SITE_CNAME"] = bad
            self.assert_blocked(self.run_pub(), before, bad)

    def test_interleaved_publish_retries_on_latest(self):
        inter = self.tmp / "inter"
        sh("git", "clone", "-q", str(self.remote), str(inter))
        real = sh("bash", "-c", "command -v git").stdout.strip()
        done = self.tmp / "done"
        self.wrapper("git", f'#!/bin/sh\nif [ "$1" = push ] && [ ! -e "{done}" ]; then touch "{done}"; (cd "{inter}" && "{real}" pull -q origin main '
                            f'&& echo mid > mid.txt && "{real}" add -A && GIT_COMMITTER_DATE=2020-06-01T00:00:00 "{real}" -c user.name=t -c user.email=t@t '
                            f'commit -qm 끼어든게시 && "{real}" push -q origin main); fi\nexec "{real}" "$@"\n')
        r = self.run_pub()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("끼어든게시", self.log())
        self.assertEqual(self.content(), "v1")

    # ---- P1-1: 복사·삭제·add 실패 → 게시 차단
    def test_copy_failure_blocks_publish(self):
        before = self.head()
        self.wrapper("cp", "#!/bin/sh\necho 'injected cp failure' >&2\nexit 1\n")
        self.assert_blocked(self.run_pub(), before)

    def test_remove_failure_blocks_publish(self):
        before = self.head()
        self.wrapper("find", "#!/bin/sh\necho 'injected find failure' >&2\nexit 1\n")
        self.assert_blocked(self.run_pub(), before)

    def test_git_add_failure_blocks_publish(self):
        before = self.head()
        self.git_wrapper("add")
        self.assert_blocked(self.run_pub(), before)

    def test_partial_copy_is_detected(self):  # cp 가 0 으로 끝났지만 index.html 을 못 만든 경우
        before = self.head()
        self.wrapper("cp", "#!/bin/sh\nexit 0\n")
        self.assert_blocked(self.run_pub(), before)

    def test_missing_or_empty_required_artifact_blocks(self):
        before = self.head()
        (self.work / "site" / "index.html").write_text("")
        self.assert_blocked(self.run_pub(), before)
        (self.work / "site" / "index.html").unlink()
        self.assert_blocked(self.run_pub(), before)
        (self.work / "site").rmdir() if not any((self.work / "site").iterdir()) else None
        self.assert_blocked(self.run_pub(), before)

    # ---- P1-2: commit 실패 뒤 push 성공을 성공으로 표시하지 않음
    def test_commit_failure_with_successful_push_is_not_success(self):
        before = self.head()
        self.git_wrapper("commit")  # 커밋만 실패. push(기존 HEAD 재푸시)는 성공할 수 있는 상태
        r = self.run_pub()
        self.assert_blocked(r, before)
        self.assertIn("commit 실패", r.stdout)

    def test_push_that_lies_is_not_success(self):  # push 가 0 으로 끝났지만 원격에 안 올라간 경우
        before = self.head()
        self.git_wrapper("push", silent_ok=True)
        r = self.run_pub()
        self.assert_blocked(r, before)
        self.assertIn("확인하지 못함", r.stdout)

    def test_all_pushes_rejected_fails(self):
        before = self.head()
        self.git_wrapper("push", exit_code=1)
        self.assert_blocked(self.run_pub(), before)

    def test_unreachable_remote_fails(self):
        self.env["HQ_DASHBOARD_REMOTE_URL"] = str(self.tmp / "nope.git")
        r = self.run_pub()
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("게시 완료", r.stdout)

    # ---- P1-3: 최신성은 실행 시작 시각 기준
    def test_missing_or_bad_run_start_blocks(self):
        before = self.head()
        for bad in (None, "", "abc", "12 3", "-5"):
            env = dict(self.env)
            env.pop("HQ_RUN_START_TS", None)
            if bad is not None:
                env["HQ_RUN_START_TS"] = bad
            r = sh("bash", str(SCRIPT), cwd=self.work, env=env, check=False)
            self.assertEqual(r.returncode, 1, bad)
            self.assertEqual(self.head(), before)

    def test_late_run_does_not_overwrite_newer_publish(self):
        start = int(time.time()) - 600  # 오래전에 시작한 실행이 이제야 게시하려 함
        self.commit_remote("index.html", "newer", "더새게시", f"@{start + 300} +0000")
        self.env["HQ_RUN_START_TS"] = str(start)
        r = self.run_pub()
        self.assertEqual(r.returncode, 0)
        self.assertIn("건너뜀", r.stdout)
        self.assertEqual(self.content(), "newer")

    def test_same_second_publishes_and_one_second_later_skips(self):
        t = int(time.time()) - 100
        self.commit_remote("index.html", "same", "같은초", f"@{t} +0000")
        self.env["HQ_RUN_START_TS"] = str(t)  # 같은 초: 그 게시는 이 실행 자료보다 먼저 → 덮어씀
        r = self.run_pub()
        self.assertEqual((r.returncode, self.content()), (0, "v1"), r.stdout + r.stderr)
        self.commit_remote("index.html", "later", "1초뒤", f"@{t + 1} +0000")
        self.env["HQ_RUN_START_TS"] = str(t)  # 1초 뒤: 이 실행 시작 뒤에 올라온 게시 → 건너뜀
        r = self.run_pub()
        self.assertIn("건너뜀", r.stdout)
        self.assertEqual(self.content(), "later")

    def test_workflow_records_start_before_anything_else_and_script_has_no_force(self):
        body = SCRIPT.read_text()
        for bad in ("push -q -f", "--force", "push -f", "reset --hard"):
            self.assertNotIn(bad, body)
        wf = (SCRIPT.parent.parent / ".github" / "workflows" / "hq-dashboard.yml").read_text()
        i_start, i_checkout = wf.index("HQ_RUN_START_TS="), wf.index("actions/checkout")
        self.assertLess(i_start, i_checkout)  # 데이터를 읽기 전에 시작 시각을 찍음
        self.assertIn("bash dashboard/publish_site.sh", wf)


if __name__ == "__main__":
    unittest.main()
