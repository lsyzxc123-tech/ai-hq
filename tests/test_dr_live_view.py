"""재난 복구 × 실시간 관제(#321 live_state) 통합 격리 시험 (합성만).

서버 중단·복구 때 엔진 큐의 실제 상태와 관제 화면의 상태가 어긋나지 않는지 본다:
 - 서버가 죽어 신호가 끊기면 '실행 중'을 그대로 두지 않고 모름(UNKNOWN)
 - 복구 뒤 큐가 blocked 로 바꾼 작업은 화면에서 HOLD (실행 중으로 남지 않음)
 - 큐의 모든 작업 상태와 화면 상태가 매핑표대로 일치
live_state·live_sources 는 ai-hq #321 에 있다. 그 PR 이 main 에 들어오기 전에는 건너뛴다 (PYTHONPATH 에 그 폴더를 주면 돈다).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))
try:
    import live_sources  # noqa: E402
    import live_state  # noqa: E402
except ImportError:  # #321 미머지
    live_state = live_sources = None

from test_hq_connect import HubBase, MEDIA  # noqa: E402

# 큐 상태 → 화면 상태 (live_sources._QUEUE 와 live_state 규칙의 기대값)
EXPECT = {"succeeded": "PASS", "failed": "FAIL", "blocked": "HOLD", "running": "RUNNING", "queued": None}


@unittest.skipUnless(live_state and live_sources, "ai-hq #321(live_state) 미머지 — 건너뜀")
class DrLiveView(HubBase):
    def feed(self, ls, after=-1):
        import os
        db = os.path.join(self.dir, "synthetic-queue.sqlite3")
        evs = live_sources.queue_events(db, "queue", "media", after_seq=after)
        for e in evs:
            ls.ingest(e)
        return evs

    def view_tasks(self, ls, now):
        return {t["task"]: t["state"] for t in ls.view(now)["tasks"]}

    def test_server_down_shows_unknown_then_hold_after_recovery_and_matches_queue(self):
        ls = live_state.LiveState(units=["securities", "media"])
        self.prove_healthy()
        done, _ = self.req_unit("media", "v1", MEDIA)
        c = self.q.claim(self.w)
        self.q.act(c, "complete", 1, cost=0, calls=2)
        run, _ = self.req_unit("media", "v2", MEDIA)
        self.assertIsNotNone(self.q.claim(self.w))                            # 실행 중
        self.feed(ls)
        now = self.c.wall
        self.assertEqual(self.view_tasks(ls, now)[f"job-{run}"], "RUNNING")
        # 서버가 죽음: 큐에 새 기록도 박동도 없이 시간만 흐름 → 화면은 실행 중이라고 우기지 않음
        self.q.close()
        self.c.tick(5 * 60_000)
        self.assertEqual(self.view_tasks(ls, self.c.wall)[f"job-{run}"], "UNKNOWN")
        # 서버 복구
        self.q = self.open()
        self.q.recover()
        self.feed(ls, after=max(s for (_, s) in ls._seen))
        got = self.view_tasks(ls, self.c.wall)
        self.assertEqual(got[f"job-{run}"], "HOLD", "복구 뒤 blocked 로 바뀐 작업은 HOLD")
        self.assertEqual(got[f"job-{done}"], "PASS")
        # 정합성: 큐의 모든 작업이 매핑표대로 화면에 있음
        for jid, st in self.q.db.execute("SELECT id, state FROM jobs").fetchall():
            if EXPECT.get(st):
                self.assertEqual(got.get(f"job-{jid}"), EXPECT[st], (jid, st))
        self.assertEqual(ls.missing(), {}, "순번 누락 없음")


if __name__ == "__main__":
    unittest.main()
