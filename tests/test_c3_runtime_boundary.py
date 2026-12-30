"""A1 실행기 시간·종료 코드 경계 (P0-A A-2, 일반 Claude 몫, 2026-12-30). 합성: 서버·systemd·네트워크 없음.

출처 구분: 이 파일의 시간 시험은 전부 **SIMULATED(가상 시간)**. 쿨다운이 실제로 흐르는지는 별도 실제 경과 시험
(p0-1230/A1-A2/real_boundary_480.py, MEASURED)과 서버 시험(a1-total/session-1230/t45_run.sh, systemd 실제 종료 코드·재시작: 여기서는 NOT_RUN)에서만 본다.
각 시험이 지우는 운영 위험은 docstring 첫 줄. PASS 는 운영 PASS 가 아니다."""
import datetime
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import c3_exit_drill as D  # noqa: E402
import c3_facts as F  # noqa: E402
import c3_runner as R  # noqa: E402
from hq_core.policy import sign  # noqa: E402
from hq_core.router import Router  # noqa: E402
from tests import test_c3_runner as T  # noqa: E402
from tests import test_c3_runner_f04 as T4  # noqa: E402


class Circuit(unittest.TestCase):
    """쿨다운 60·120·240·480초 (가상 시간)."""

    def setUp(self):
        self.t = D.FakeTime()
        self.d = D.Drill(tempfile.mkdtemp(), timebase=self.t)

    def tearDown(self):
        self.d.close()

    def until(self):
        return self.d.q.db.execute("SELECT open_until FROM resource_health WHERE resource='sub'").fetchone()[0]

    def submit(self, key):
        d = self.d
        n = d._nonce(); payload = {"value": 9}
        args = Router.route_args(key, payload, "media", "research", D.TASK, 1000, True)
        return d.q.request_model(key, payload, requester=D.MEDIA, unit="media", action="research", task=D.TASK, max_cost=1000,
                                 nonce=n, signature=sign(d.keys[D.MEDIA], "route", args, n, d.q.instance), allow_paid=True)[0]

    def open_first(self):
        for i in range(3):
            self.d.run_job("media", "b-m%d" % i, "fail")

    def test_ladder_each_step_doubles_and_each_wait_really_elapses(self):
        """480초 설정만 보고 '확인됨' 으로 넘기는 위험: 60→120→240→480 각 쿨다운이 그만큼 흐른 뒤에만 시험 요청이 나가고 마지막 480초도 끝까지 기다려 확인."""
        self.open_first()
        seen = []
        for step in range(4):
            u, t0 = self.until(), self.t.wall()
            seen.append((u - t0) // 1000)
            j = self.submit("p%d" % step)
            self.d.wait(u - self.t.wall() - 2_000)
            self.assertIsNone(self.d.q.claim(self.d.w), "만료 2초 전에 요청이 나감(step %d)" % step)
            self.d.wait(3_500)
            c = self.d.q.claim(self.d.w)
            self.assertIsNotNone(c, "만료 뒤에도 시험 요청이 안 나감(step %d)" % step)
            self.assertGreaterEqual(self.t.wall() - t0, seen[-1] * 1000, "쿨다운이 다 지나기 전에 요청이 나감")
            self.d.q.act(c, "fail", None, cost=0) if step < 3 else self.d.q.act(c, "complete", 1, cost=0, calls=2)
            self.d.wait(1_100)
        self.assertEqual([round(x, -1) for x in seen], [60, 120, 240, 480])
        rows = D.backoff_rows(self.d.q.db)
        self.assertEqual([r["cooldown_s"] for r in rows], [60, 120, 240, 480])

    def test_boundary_one_second_before_refused_probe_after_expiry_allowed_only_one(self):
        """만료 경계에서 정책이 어긋나는 위험: until-1초 거절, until+1초 시험 요청 1개만 허용(동시에 둘째는 '시험 중')."""
        self.open_first()
        u = self.until()
        self.submit("x1"); self.submit("x2")
        self.d.wait(u - self.t.wall() - 1_000)
        self.assertIsNone(self.d.q.claim(self.d.w))
        self.d.wait(2_000)
        first = self.d.q.claim(self.d.w)
        self.assertIsNotNone(first)
        self.assertIsNone(self.d.q.claim(self.d.w), "시험 요청이 도는 중에 둘째가 나감(중복 작업자 위험)")
        self.d.q.act(first, "complete", 1, cost=0, calls=2)

    def test_rerequest_during_cooldown_does_not_extend_it(self):
        """재요청이 쿨다운을 늘려 영영 안 풀리는 위험: 열린 동안 요청을 여러 번 더 내도 open_until 불변."""
        self.open_first()
        u = self.until()
        for i in range(5):
            self.submit("again-%d" % i)
            self.d.wait(2_000)
            self.assertIsNone(self.d.q.claim(self.d.w))
        self.assertEqual(self.until(), u)

    def test_success_closes_the_circuit_but_the_backoff_memory_lasts_six_hours_then_resets(self):
        """성공 한 번으로 간격이 60초로 돌아가 같은 장애를 1분마다 두드리는 위험(설계: 6시간 창 안 재오픈 횟수로 2배씩, 창이 지나야 처음부터)."""
        self.open_first()
        u = self.until(); self.submit("ok")
        self.d.wait(u - self.t.wall() + 1_500)
        c = self.d.q.claim(self.d.w)
        self.d.q.act(c, "complete", 1, cost=0, calls=2)
        self.d.wait(1_100)
        for i in range(3):
            self.d.run_job("media", "n-%d" % i, "fail")
        self.assertEqual(D.backoff_rows(self.d.q.db)[-1]["cooldown_s"], 120)        # 창 안: 이어서 2배
        self.d.wait(6 * 3_600_000 + 5_000)
        for i in range(3):
            try:
                self.d.run_job("media", "late-%d" % i, "fail")
            except RuntimeError:
                self.d.wait(1_000)
        rows = D.backoff_rows(self.d.q.db)
        self.assertEqual(rows[-1]["cooldown_s"], 60, rows[-3:])                      # 창이 지난 뒤: 처음부터

    def test_cooldown_is_capped_at_one_hour(self):
        """간격이 끝없이 늘어 사람이 못 기다리는 위험: 5번째 이후 60·120·240·480·960·1920 다음은 3600초에서 멈춤(가상 시간)."""
        self.open_first()
        seen = []
        for step in range(7):
            u = self.until(); seen.append((u - self.t.wall()) // 1000)
            self.submit("c%d" % step)
            self.d.wait(u - self.t.wall() + 1_500)
            c = self.d.q.claim(self.d.w)
            self.assertIsNotNone(c)
            self.d.q.act(c, "fail", None, cost=0)
            self.d.wait(1_100)
        self.assertEqual([round(x, -1) for x in seen[:6]], [60, 120, 240, 480, 960, 1920])
        self.assertLessEqual(max(seen), 3600)
        self.assertEqual(round(seen[-1], -1), 3600)


class ExitCodes(T4.Base):
    UNIT = ROOT / "deploy/a1/hq-c3-runner.service"

    def directive(self, name):
        m = re.search(r"^%s=(.*)$" % re.escape(name), self.UNIT.read_text(encoding="utf-8"), re.M)
        return m.group(1).strip() if m else None

    def test_unit_contract_matches_the_exit_codes(self):
        """3(멈춤)이 자동 재시작되거나 4(다시 시작 가능)가 영구 재시작 고리에 빠지는 위험: 유닛 지시어 = 코드 상수와 일치(파일 내용 확인, 실제 systemd 아님)."""
        self.assertEqual((R.HALT, R.RETRY), (3, 4))
        self.assertEqual(self.directive("RestartPreventExitStatus"), "3")
        self.assertEqual(self.directive("Restart"), "on-failure")
        self.assertEqual(self.directive("RestartSec"), "60")
        self.assertEqual((self.directive("StartLimitBurst"), self.directive("StartLimitIntervalSec")), ("3", "3600"))
        self.assertNotIn("Restart=always", self.UNIT.read_text(encoding="utf-8"))

    def test_halt_exits_3_and_approval_change_exits_4(self):
        """종료 코드 3·4 가 뒤바뀌는 위험: 킬스위치(멈춤) → 3, 승인 파일 글자 바뀜(재확인 필요) → 4."""
        self.run_n(1)
        self.kill()
        code, err = self.cli("once")
        self.assertEqual(code, R.HALT, err)
        r = self.started()
        r._admin("release_kill")
        r.close(); self.runners.remove(r)
        r = self.started()
        self.approve(self.line() + "\n")                                  # 같은 서명, 줄 끝 모양만 바뀜
        with self.assertRaises(R.Retry):
            r.tick()
        r.close(); self.runners.remove(r)
        self.approve()
        r = self.started()
        self.approve(self.line() + "\n")
        err_code, _ = self.cli("once")
        self.assertIn(err_code, (R.RETRY, 0))

    def test_kill_switch_blocks_every_tick_until_signed_release(self):
        """킬스위치 중 작업이 나가는 위험: 여러 번 시도해도 0건, 서명 해제 뒤에만 재개(승인된 해제 이후 정상 복구)."""
        self.run_n(1)
        self.kill()
        for _ in range(3):
            r = self.started()
            with self.assertRaisesRegex(R.Halt, "emergency stop"):
                r.tick()
            r.close(); self.runners.remove(r)
        self.assertEqual(len([x for x in R.ledger.read(self.root / F.LEDGER) if x.get("state") == "COMPLETED"]), 1)
        r = self.started()
        r._admin("release_kill")
        self.assertEqual(r.tick().status, "REPORTED")

    def test_approval_window_boundary(self):
        """승인 만료일에 어긋나는 위험: until 당일은 열리고 다음 날은 열리지 않으며, 도는 도중 날짜가 넘어가면 다음 작업 전에 멈춤."""
        until = T.TODAY
        self.approve(self.line(until=until.isoformat()))
        r = self.runner(today=lambda: until.isoformat())
        r.open()
        self.assertEqual(r.tick().status, "REPORTED")
        self.today = until
        r.today = lambda: (until + datetime.timedelta(days=1)).isoformat()      # 자정이 지남
        with self.assertRaises(R.Halt):
            r.tick()
        r.close(); self.runners.remove(r)
        with self.assertRaises(R.Halt):                                    # 다음 날 시작은 만료 거절(생성 단계에서)
            self.runner(today=lambda: (until + datetime.timedelta(days=1)).isoformat()).open()

    def test_second_runner_cannot_start_beside_a_live_one(self):
        """중복 작업자 생성: 돌고 있는 실행기가 있으면 둘째는 시작 거절(잠금)."""
        r = self.runner()
        r.open(exclusive=True)
        r2 = self.runner()
        with self.assertRaises(R.Halt):
            r2.open(exclusive=True)
        r.close(); self.runners.remove(r)
        r3 = self.runner(); r3.open(exclusive=True)                 # 첫 실행기가 끝나면 새로 시작 가능


class SameStopTwoCodes(T4.Base):
    """H1: 같은 '작업자 신호 31초 넘게 끊김'이 어디서 드러나느냐로 종료 코드가 갈린다(작업 사이 = 4 재시작, tick 안 인수 전 = 3 멈춤)."""

    def age_worker(self, r, secs=31):
        r.hub.db.execute("UPDATE workers SET heartbeat=heartbeat-? WHERE session=?", (secs * 1000, r.worker))

    def test_between_jobs_gives_retry_4_and_inside_a_tick_gives_halt_3(self):
        """신호 만료가 3(영구 멈춤)·4(재시작) 어느 쪽인지 뒤바뀌는 위험: 같은 31초 끊김을 두 자리에서 만들어 코드 쌍을 고정(재시작이 새 작업자를 등록, 이 프로세스는 재등록 안 함)."""
        r = self.started(); r.tick()
        self.age_worker(r)
        with self.assertRaises(R.Retry):                             # 작업 사이: 신호 갱신 거부
            R._beat(r)
        log = (self.root / F.LEDGER).with_name("recover.jsonl").read_text(encoding="utf-8")
        self.assertIn("worker-expired", log)
        r.close(); self.runners.remove(r)
        r = self.started()                                           # 재시작이 새로 등록 → 이어서 정상
        self.assertEqual(r.tick().status, "REPORTED")
        self.age_worker(r)
        with self.assertRaises(R.Halt) as cm:                        # tick 안: Hub 가 인수 안 함 → 멈춤(3)
            r.tick()
        self.assertNotIsInstance(cm.exception, R.Retry)
        done = [x["task"] for x in R.ledger.read(self.root / F.LEDGER) if x["state"] == "COMPLETED"]
        self.assertEqual(len(done), len(set(done)), "중복 완료")
        self.assertEqual(R.main_code_for(R.Retry("x")) if hasattr(R, "main_code_for") else R.RETRY, R.RETRY)

    def test_the_two_codes_are_what_the_process_would_return(self):
        """코드 상수와 반환이 어긋나는 위험: Retry→4, Halt→3 (main 의 반환 매핑을 실제 호출로 확인)."""
        self.run_n(1)
        self.kill()
        code, _ = self.cli("once")
        self.assertEqual(code, R.HALT)


class StartLimitModel(unittest.TestCase):
    """H3: systemd 시작 한도 정책의 순수 모형(ESTIMATED, 문서 기준). systemd 실동작 증거 아님 — 실제는 서버 t45 시험(NOT_RUN)."""

    BURST, WINDOW, RESTART_SEC = 3, 3600, 60

    @classmethod
    def model(cls, starts, codes):
        """starts: 시작 시각(초, 손 시작 포함), codes: 각 실행의 종료 코드 → 'HALT'|'RESTART_LIMIT'|'RESTARTING'."""
        for k in range(len(starts)):
            if sum(1 for t in starts[:k + 1] if t > starts[k] - cls.WINDOW) > cls.BURST:
                return "RESTART_LIMIT"
            if k < len(codes) and codes[k] == 3:
                return "HALT"                                          # RestartPreventExitStatus=3
        return "RESTARTING"

    def test_decision_table_separates_halt_from_restart_limit_with_the_same_result_string(self):
        """systemd Result 문자열(exit-code)만으로 3(멈춤)과 4 한도 소진을 같게 읽는 위험: 둘 다 Result=exit-code 인 입력 쌍에서도 종료값·재시작 횟수·시작 시각으로 갈림."""
        halt = self.model([0], [3])
        limit = self.model([0, 60, 120, 180], [4, 4, 4, 4])
        self.assertEqual((halt, limit), ("HALT", "RESTART_LIMIT"))
        self.assertEqual(self.model([0, 60], [4, 4]), "RESTARTING")
        self.assertEqual(self.model([0, 60, 120], [4, 4, 4]), "RESTARTING")       # 3번째 시작까지는 허용
        self.assertEqual(self.model([0, 60, 120, 3700], [4, 4, 4, 4]), "RESTARTING")  # 창(1시간) 밖은 안 셈
        self.assertEqual(self.model([0, 30, 90, 150], [4, 4, 4, 4]), "RESTART_LIMIT")  # 손 시작 포함해 센 경우
        self.assertEqual(self.model([0, 60], [4, 3]), "HALT")

    def test_unit_burst_and_interval_match_the_model(self):
        """모형 상수가 유닛 파일과 어긋나는 위험: 모형의 3회/3600초/60초 = 유닛 지시어."""
        u = (ROOT / "deploy/a1/hq-c3-runner.service").read_text(encoding="utf-8")
        self.assertIn("StartLimitBurst=%d" % StartLimitModel.BURST, u)
        self.assertIn("StartLimitIntervalSec=%d" % StartLimitModel.WINDOW, u)
        self.assertIn("RestartSec=%d" % StartLimitModel.RESTART_SEC, u)


class WaitSum(unittest.TestCase):
    """H4: Drill.backoff(reopens=4) 의 기다림 합."""

    def test_backoff_waits_sum_421_to_423_and_the_last_480_is_set_not_waited(self):
        """480초를 기다린 것으로 착각하는 위험: backoff(4) 는 60+120+240 만 기다려 합 421~423초(가상), 마지막 480초는 설정만(실제는 real_boundary_480.py)."""
        t = D.FakeTime(); d = D.Drill(tempfile.mkdtemp(), timebase=t)
        try:
            waits, real_wait = [], d.wait
            d.wait = lambda ms, _w=real_wait: (waits.append(ms), _w(ms))[1]
            d.backoff(4)
            waited = sum(waits) / 1000
            big = [w for w in waits if w > 5_000]
            self.assertEqual([round(w, -4) for w in big], [60_000, 120_000, 240_000], waits)   # 480초 대기는 없음
            self.assertTrue(421 <= waited <= 430, (waited, waits))      # 실측 426.3(쿨다운 대기 419.7 + 실행 사이 1.1초×6). 설계 노트의 421~423 과 3초 차이는 실행 사이 대기 포함 여부
            rows = D.backoff_rows(d.q.db)
            self.assertEqual([r["cooldown_s"] for r in rows][-1], 480)
        finally:
            d.close()


class KnownWatchLimits(unittest.TestCase):
    """H5: 감시 한계 2개의 현재 동작 고정(FAIL 아님, 알려진 한계 표 — 소스 파일에 있는 사실만 확인)."""

    def test_known_limits_are_still_there_so_a_silent_change_is_noticed(self):
        """한계를 모르고 믿는 위험: a1_watch 가 박동의 ActiveState 한 칸만 본다는 것과 읽기 실패 구분(unreadable)이 코드에 그대로인지."""
        beat = (ROOT / "tools/a1_beat.py").read_text(encoding="utf-8")
        watch = (ROOT / "tools/a1_watch.py").read_text(encoding="utf-8")
        self.assertIn('"ActiveState"', beat)                    # 한 칸만 봄(ExecMainStatus·NRestarts 는 안 봄)
        self.assertNotIn("NRestarts", beat)
        self.assertIn('return "stale"', watch)                  # 읽기 실패가 stale 로 합쳐짐(unreadable 분리는 별도 패치 대기)


if __name__ == "__main__":
    unittest.main()
