"""박동 push 합성 시험 + 외부 감시(pair_watch)와의 간격 정합 모의. 가짜 보관함·주입 시계만. 접속 0.
python -m unittest tests.test_heartbeat_push
"""
import json
import random
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "pair_watch"))
import heartbeat_push as hp  # noqa: E402
import pair_watch as pw  # noqa: E402

T0 = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")


class Repo:
    """가짜 보관함 파일 하나: 커밋 내역·sha·충돌·실패 주입."""

    def __init__(self):
        self.commits, self.sha, self.fail, self.conflicts, self.stale_sha_reads = [], "s0", False, 0, 0
        self.branches = set()
        self.now = T0

    def get_sha(self, path, branch):
        self.branches.add(branch)
        return "error" if self.fail == "get" else self.sha

    def put(self, path, text, sha, branch):
        self.branches.add(branch)
        if self.fail == "put":
            return "error"
        if self.conflicts:
            self.conflicts -= 1
            self.sha = f"x{len(self.commits)}"
            return "conflict"
        if sha != self.sha:
            return "conflict"
        self.sha = f"s{len(self.commits) + 1}"
        self.commits.append((self.now, text))
        return "ok"


def hb(t, status="OK", tick=1, **extra):
    return json.dumps({"at": iso(t), "status": status, "tick": tick, **extra})


class Push(unittest.TestCase):
    def setUp(self):
        self.r = Repo()

    def go(self, text, last, now):
        self.r.now = now
        return hp.push(text, last, self.r.put, self.r.get_sha, "status/a1_watch.json", now)

    def test_pushes_only_allowed_keys(self):
        res, last = self.go(hb(T0, steps=[{"out": "secret-ish line"}], new_alerts=3, host="h"), None, T0)
        self.assertEqual(res, "PUSHED")
        sent = json.loads(self.r.commits[-1][1])
        self.assertEqual(set(sent), {"at", "status", "tick"})

    def test_interval_skip_and_status_change(self):
        _, last = self.go(hb(T0), None, T0)
        n = len(self.r.commits)
        t1 = T0 + timedelta(minutes=15)
        self.assertEqual(self.go(hb(t1, tick=2), last, t1)[0], "SKIP_INTERVAL")
        self.assertEqual(self.go(hb(t1, "ALERT", tick=2), last, t1)[0], "PUSHED")  # 상태 바뀌면 바로
        t2 = T0 + timedelta(minutes=30)
        self.assertEqual(self.go(hb(t2, tick=3), last, t2)[0], "PUSHED")
        self.assertEqual(len(self.r.commits), n + 2)

    def test_writes_only_to_heartbeat_branch(self):
        self.go(hb(T0), None, T0)
        self.assertEqual(self.r.branches, {"heartbeat"})
        res, _ = hp.push(hb(T0), None, self.r.put, self.r.get_sha, "status/a1_watch.json", T0, branch="main")
        self.assertEqual(res, "FAIL")               # main 으로 설정이 잘못돼도 쓰지 않음

    def test_same_tick_not_repushed(self):
        _, last = self.go(hb(T0), None, T0)
        self.assertEqual(self.go(hb(T0), last, T0 + timedelta(minutes=40))[0], "SKIP_SAME_TICK")

    def test_every_commit_content_differs(self):   # 내용이 같으면 커밋이 안 생겨 박동이 끊겨 보임
        last = None
        for i in range(6):
            t = T0 + timedelta(minutes=30 * i)
            _, last = self.go(hb(t, tick=i), last, t)
        texts = [c[1] for c in self.r.commits]
        self.assertEqual(len(texts), len(set(texts)))

    def test_failures_never_raise_and_keep_last(self):
        _, last = self.go(hb(T0), None, T0)
        for mode in ("get", "put"):
            self.r.fail = mode
            t = T0 + timedelta(minutes=45)
            res, new = self.go(hb(t, tick=2), last, t)
            self.assertEqual((res, new), ("FAIL", last))     # 실패를 성공으로 기록하지 않음 → 다음 회차 다시 시도

    def test_conflict_retried_once(self):
        self.r.conflicts = 1
        self.assertEqual(self.go(hb(T0), None, T0)[0], "PUSHED")
        self.r.conflicts = 2
        t = T0 + timedelta(minutes=40)
        self.assertEqual(self.go(hb(t, tick=2), None, t)[0], "CONFLICT")

    def test_missing_or_bad_local_heartbeat(self):
        self.assertEqual(self.go(None, None, T0)[0], "NO_HEARTBEAT")    # tick 이 못 썼음(디스크 꽉 참) = 안 올림 → 밖에서 낡음으로 보임
        for bad in ("{", "[]", json.dumps({"at": "x", "status": "OK"}), json.dumps({"at": iso(T0)})):
            self.assertEqual(self.go(bad, None, T0)[0], "BAD_HEARTBEAT")


class CadenceVsWatcher(unittest.TestCase):
    """push 간격 30분 · 감시 stale 90분 정합: 일시 실패는 오탐 0, 실제 동시 중단은 잡음."""

    def sim(self, hours, seed, fail_rate, down_from=None):
        rnd = random.Random(seed)
        repos = {"a1_watch": [], "micro_watch": []}
        fa = []
        for step in range(hours * 2):
            t = T0 + timedelta(minutes=30 * step)
            for k in repos:
                if down_from is not None and t >= T0 + timedelta(hours=down_from):
                    continue
                if rnd.random() >= fail_rate:
                    repos[k].append(t)
            # 6시간마다 외부 감시 회차 (위상 어긋남)
            if step % 12 == 7:
                def gh(path, t=t):
                    if "sha=heartbeat" not in path:
                        return "error", None            # 감시가 main 을 읽으면 시험이 깨짐
                    for k, v in repos.items():
                        if k in path:
                            past = [c for c in v if c <= t]
                            if not past:
                                return "absent", None
                            return "ok", [{"commit": {"committer": {"date": iso(past[-1])}}}]
                    return "absent", None
                gh2 = lambda p, g=gh: ("ok", {}) if p.endswith("/" + pw.REPO) else g(p)
                fa.append((t,) + pw.run(gh2, t, sleep=lambda s: None)[:2])
        return fa

    def test_transient_failures_no_false_alarm(self):
        for seed in range(30):
            for t, v, c in self.sim(48, seed, fail_rate=0.3):
                self.assertNotEqual(c, 1, (seed, t, v))      # 둘 다 동시에 3회 연속 실패는 확률 극미 (이 시드들에선 0)

    def test_real_both_down_is_alerted(self):
        res = self.sim(48, 1, 0.0, down_from=20)
        self.assertTrue(any(c == 1 for _, v, c in res), res)
        self.assertFalse(any(c == 1 for t, v, c in res if t < T0 + timedelta(hours=20)))


if __name__ == "__main__":
    unittest.main()
