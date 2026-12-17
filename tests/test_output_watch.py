"""산출물 정지 감시(output_watch.py) 시험: python -m unittest tests.test_output_watch
네트워크·저장소 없음 (gh 는 가짜). 설계 야간 E 의 합성 15건(PTA 4일 정지·차트 12-08 사례 포함) + 표·읽기·브리핑 연결 시험."""
import ast
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))

import brief  # noqa: E402
import output_watch as ow  # noqa: E402
import schedwatch  # noqa: E402

U = timezone.utc


def T(s):
    return datetime.fromisoformat(s).replace(tzinfo=U)


DAILY = {"id": "pta", "name": "PTA", "unit": "pta", "calendar": "daily", "slot_utc": "21:18", "grace_h": 6, "early_h": 12, "miss_k": 2}
TRADE = {"id": "chart", "name": "차트", "unit": "chart", "calendar": "us_trading", "slot_utc": "22:07", "grace_h": 6, "early_h": 12, "miss_k": 2}
EARN = {"id": "earn", "name": "실적", "unit": "earnings", "calendar": "us_trading", "slot_utc": "12:37", "grace_h": 6, "early_h": 12, "miss_k": 2}


# ---------- 야간 E 합성 15건 ----------
class Calendar(unittest.TestCase):
    def test_nyse_2026_2027(self):
        self.assertIn(T("2026-11-26T00:00").date(), ow.holidays(2026))
        self.assertIn(T("2026-12-25T00:00").date(), ow.holidays(2026))
        self.assertIn(T("2027-03-26T00:00").date(), ow.holidays(2027))  # 성금요일 2027
        self.assertIn(T("2027-07-05T00:00").date(), ow.holidays(2027))  # 독립기념일 일요일 → 월요일
        self.assertTrue(ow.is_us_trading(T("2026-11-27T00:00").date()))  # 단축 거래일은 거래일


class R1(unittest.TestCase):
    def test_pta_four_day_stall_synthetic(self):
        # 12-07~12-10 매일 산출, 그 뒤 실행은 매일 성공했지만 산출 0 (4일) → 2번째 빈 회차 기한에 정지 의심
        outs = [T(f"2026-12-{d:02d}T21:27") for d in range(7, 11)]
        self.assertIsNone(ow.r1_output_age(DAILY, outs, T("2026-12-12T12:00")))
        f = ow.r1_output_age(DAILY, outs, T("2026-12-14T21:00"))
        self.assertEqual(f["states"], ["OUTPUT_STALE"])
        self.assertEqual(f["at"], T("2026-12-13T03:18"))  # 12-12 21:18 회차 + 6h
        self.assertIn("4번", ow.r1_output_age(DAILY, outs, T("2026-12-15T04:00"))["note"])

    def test_at_is_fixed_for_dedupe(self):
        outs = [T("2026-12-10T21:27")]
        a = ow.r1_output_age(DAILY, outs, T("2026-12-13T05:00"))["at"]
        b = ow.r1_output_age(DAILY, outs, T("2026-12-15T05:00"))["at"]
        self.assertEqual(a, b)

    def test_recovers(self):
        outs = [T("2026-12-10T21:27"), T("2026-12-15T15:54")]
        self.assertIsNone(ow.r1_output_age(DAILY, outs, T("2026-12-16T12:00")))

    def test_thanksgiving_and_weekend_no_alarm(self):
        # 11-25(수) 산출 → 11-26 휴장, 11-27 단축(산출), 주말, 11-30 산출: 경보 없어야 함
        outs = [T("2026-11-25T22:11"), T("2026-11-27T22:11"), T("2026-11-30T22:11")]
        for now in (T("2026-11-27T12:00"), T("2026-11-30T12:00"), T("2026-12-01T12:00")):
            self.assertIsNone(ow.r1_output_age(TRADE, [o for o in outs if o <= now], now), now)

    def test_christmas_long_weekend(self):
        outs = [T("2026-12-24T22:11")]  # 12-25(금) 휴장, 주말 → 다음 회차 12-28(월)
        self.assertIsNone(ow.r1_output_age(TRADE, outs, T("2026-12-29T03:00")))  # 빈 회차 1개
        self.assertIsNotNone(ow.r1_output_age(TRADE, outs, T("2026-12-30T05:00")))  # 12-28·12-29 둘 다 빔

    def test_early_kick_counts(self):
        # 실적: 회차 12:37 보다 1시간 일찍 깨운 실행의 산출도 그 회차 것
        outs = [T("2026-12-14T12:39"), T("2026-12-15T11:35")]
        self.assertIsNone(ow.r1_output_age(EARN, outs, T("2026-12-16T10:00")))

    def test_pause_registry_and_table(self):
        self.assertEqual(ow.r1_output_age({**DAILY, "unit": "momentum"}, [], T("2026-12-16T00:00"), {"momentum": "paused"})["states"], ["PAUSED"])
        p = [{"id": "x", "tasks": ["pta"], "since": "2026-12-12", "until": "2026-12-14"}]
        outs = [T("2026-12-10T21:27")]
        self.assertEqual(ow.r1_output_age(DAILY, outs, T("2026-12-13T12:00"), pauses=p)["states"], ["PAUSED"])
        self.assertEqual(ow.r1_output_age(DAILY, outs, T("2026-12-15T12:00"), pauses=p)["states"], ["OUTPUT_STALE"])  # 기한 지나면 재개

    def test_no_record_is_alarm_not_zero(self):
        self.assertEqual(ow.r1_output_age(DAILY, [], T("2026-12-16T00:00"))["states"], ["OUTPUT_STALE"])


class R2(unittest.TestCase):
    def ev(self, s, key, res, reason=""):
        return {"t": T(s), "key": key, "result": res, "reason": reason}

    def test_pta_same_id_hold(self):
        evs = [self.ev("2026-12-12T11:12", "v1", "HOLD", "text runs off the frame"),
               self.ev("2026-12-13T09:09", "v2", "HOLD", "cap"),
               self.ev("2026-12-13T21:18", "v1", "HOLD", "cap"),
               self.ev("2026-12-14T09:33", "v1", "HOLD", "cap"),
               self.ev("2026-12-14T09:44", "v1", "HOLD", "cap")]  # 11분 뒤 재시도 = 1번
        f = ow.r2_repeat(DAILY, evs, T("2026-12-14T10:00"))
        self.assertEqual(len(f), 1)
        self.assertIn("v1 연속 3번", f[0]["note"])
        self.assertEqual(f[0]["at"], T("2026-12-14T09:33"))

    def test_ok_breaks(self):
        evs = [self.ev("2026-12-12T11:12", "v1", "HOLD"), self.ev("2026-12-13T21:18", "v1", "HOLD"),
               self.ev("2026-12-14T05:00", "v3", "OK"), self.ev("2026-12-14T09:33", "v1", "HOLD")]
        self.assertEqual(ow.r2_repeat(DAILY, evs, T("2026-12-15T00:00")), [])

    def test_retry_collapse_only_within_hour(self):
        evs = [self.ev("2026-12-14T09:33", "v1", "HOLD"), self.ev("2026-12-14T09:44", "v1", "FAIL"), self.ev("2026-12-14T11:00", "v1", "HOLD")]
        self.assertEqual(len(ow.collapse_retries(evs)), 2)


class ContentLimit(unittest.TestCase):
    """내용이 빈 산출물(파일은 정상 시각에 커밋, 실행 성공)은 R1·R2 로 원리상 못 잡는다 — 범위 밖 R1c 몫. 한계를 시험으로 고정."""

    def test_blank_content_not_flagged_by_r2(self):
        evs = [{"t": T("2026-12-16T12:40"), "key": "2026-12-16", "result": "OK", "reason": ""}]
        self.assertEqual(ow.r2_repeat(EARN, evs, T("2026-12-16T15:00")), [])

    def test_commit_time_rule_alone_misses_it(self):
        outs = [T("2026-12-14T12:39"), T("2026-12-15T11:35"), T("2026-12-16T12:40")]
        self.assertIsNone(ow.r1_output_age(EARN, outs, T("2026-12-16T15:00")))


class Merge(unittest.TestCase):
    def test_fold_slot_lines(self):
        # 차트 12-08 사례 모양: 같은 업무의 회차 줄(SKIPPED·MISSED)은 산출물 정지 한 줄로 접힘
        fs = [{"task": "chart", "slot": T("2026-12-08T22:07"), "states": ["SKIPPED"], "at": T("2026-12-09T00:07"), "note": ""},
              {"task": "chart", "slot": T("2026-12-09T22:07"), "states": ["MISSED"], "at": T("2026-12-10T00:07"), "note": ""},
              {"task": "chart", "slot": None, "states": ["OUTPUT_STALE"], "at": T("2026-12-10T04:07"), "note": "마지막 산출물 x"},
              {"task": "swing", "slot": T("2026-12-09T22:37"), "states": ["MISSED"], "at": T("2026-12-10T00:37"), "note": ""}]
        out = ow.merge(fs)
        self.assertEqual(len(out), 2)
        self.assertIn("MISSED 1, SKIPPED 1", out[0]["note"])


# ---------- 추가: 차트 12-08 사례·판정 줄·읽기·표·연결 ----------
class Chart1208(unittest.TestCase):
    def test_chart_1208_two_empty_slots(self):
        # 12-07(월) 회차 산출 뒤 12-08·12-09 회차가 비고 12-10 에 보충 → 12-09 회차 기한에 정지 의심, 보충 뒤 정상
        outs = [T("2026-12-08T08:44")]
        self.assertIsNone(ow.r1_output_age(TRADE, outs, T("2026-12-09T12:00")))
        f = ow.r1_output_age(TRADE, outs, T("2026-12-10T05:00"))
        self.assertEqual(f["states"], ["OUTPUT_STALE"])
        self.assertEqual(f["at"], T("2026-12-10T04:07"))
        self.assertIsNone(ow.r1_output_age(TRADE, outs + [T("2026-12-10T10:24")], T("2026-12-10T12:00")))


class Judge(unittest.TestCase):
    def test_verdicts(self):
        now = T("2026-12-14T21:00")
        outs = [T("2026-12-10T21:27")]
        self.assertEqual(ow.judge(DAILY, now, outs)["label"], "정지 의심")
        self.assertEqual(ow.judge(DAILY, T("2026-12-11T00:00"), outs)["label"], "정상")
        self.assertEqual(ow.judge({**DAILY, "unit": "m"}, now, outs, unit_status={"m": "paused"})["label"], "의도된 정지")
        u = ow.judge(DAILY, now, None, out_ok=False)
        self.assertEqual((u["verdict"], u["label"], u["last_output"]), ("unknown", "모름", None))  # 못 읽음은 0·정상 아님

    def test_r2_unreadable_is_unknown_not_ok(self):
        t = {**TRADE, "r2": {"schedwatch": "chart-daily"}}
        r = ow.judge(t, T("2026-12-09T12:00"), [T("2026-12-08T22:30")], True, None, False)
        self.assertEqual(r["verdict"], "unknown")
        r = ow.judge(t, T("2026-12-09T12:00"), [T("2026-12-08T22:30")], True, [], True)
        self.assertEqual(r["verdict"], "ok")

    def test_bound_only_flags_when_certain(self):
        # 커밋을 다 못 열어 '이 시각 이전'만 앎: 그 시각으로도 정지면 정지 의심, 아니면 모름
        self.assertEqual(ow.judge(DAILY, T("2026-12-14T21:00"), bound=T("2026-12-10T21:27"))["verdict"], "stall")
        self.assertEqual(ow.judge(DAILY, T("2026-12-11T12:00"), bound=T("2026-12-10T21:27"))["verdict"], "unknown")

    def test_expect_none_is_paused(self):
        t = {"id": "v", "name": "v", "unit": "v", "expect": "none", "why_none": "관측 불가"}
        r = ow.judge(t, T("2026-12-14T21:00"))
        self.assertEqual((r["verdict"], r["notes"]), ("paused", ["관측 불가"]))


def fake_gh(routes):
    calls = []

    def gh(path):
        calls.append(path)
        for k, v in routes.items():
            if k in path:
                return v
        return None
    gh.calls = calls
    return gh


def commit(sha, t):
    return {"sha": sha, "commit": {"committer": {"date": t}}}


class Fetch(unittest.TestCase):
    def test_path_commit_one_call(self):
        t = {**TRADE, "repo": "r", "path": "results", "ref": "main"}
        gh = fake_gh({"commits?sha=main&path=results": [commit("a", "2026-12-08T22:30:00Z")]})
        self.assertEqual(ow.fetch_outputs(t, gh), ([T("2026-12-08T22:30")], True, None))
        self.assertEqual(len(gh.calls), 1)
        self.assertIn("per_page=1", gh.calls[0])

    def test_unreadable(self):
        t = {**TRADE, "repo": "r", "path": "results"}
        self.assertEqual(ow.fetch_outputs(t, fake_gh({}))[1], False)

    def test_path_contains_finds_package(self):
        t = {**DAILY, "repo": "p", "path": "data/runs", "ref": "st", "path_contains": "/package/"}
        gh = fake_gh({"commits?sha=st": [commit("b", "2026-12-15T15:54:00Z"), commit("a", "2026-12-14T00:00:00Z")],
                      "commits/b": {"files": [{"filename": "data/runs/log-1.txt"}]},
                      "commits/a": {"files": [{"filename": "data/runs/files-1/artifacts/x/package/v.mp4"}]}})
        self.assertEqual(ow.fetch_outputs(t, gh), ([T("2026-12-14T00:00")], True, None))

    def test_path_contains_cap_gives_bound(self):
        t = {**DAILY, "repo": "p", "path": "data/runs", "ref": "st", "path_contains": "/package/"}
        cs = [commit(f"c{i}", f"2026-12-15T{23 - i:02d}:00:00Z") for i in range(ow.DETAIL_CAP)]
        routes = {"commits?sha=st": cs}
        routes.update({f"commits/c{i}": {"files": [{"filename": "data/runs/log.txt"}]} for i in range(ow.DETAIL_CAP)})
        times, ok, bound = ow.fetch_outputs(t, fake_gh(routes))
        self.assertEqual((times, ok, bound), (None, True, T(f"2026-12-15T{23 - ow.DETAIL_CAP + 1:02d}:00")))

    def test_engine_events_key_and_noop(self):
        runs = [{"id": 1, "event": "schedule", "head_branch": "main", "status": "completed", "conclusion": "failure", "created_at": "2026-12-09T22:07:00Z"},
                {"id": 2, "event": "workflow_dispatch", "head_branch": "main", "status": "completed", "conclusion": "success", "created_at": "2026-12-10T01:00:00Z"},
                {"id": 3, "event": "schedule", "head_branch": "main", "status": "completed", "conclusion": "success", "created_at": "2026-12-10T22:07:00Z"},
                {"id": 4, "event": "push", "head_branch": "main", "status": "completed", "conclusion": "failure", "created_at": "2026-12-10T23:00:00Z"}]
        jobs = {1: [{"name": "run 2026-12-09", "conclusion": "failure"}], 2: [{"name": "run 2026-12-09", "conclusion": "success"}],
                3: [{"name": "run", "conclusion": "skipped"}]}
        ev = ow.engine_events(runs, jobs)
        self.assertEqual([(e["key"], e["result"]) for e in ev], [("2026-12-09", "FAIL"), ("2026-12-09", "OK")])  # 건너뜀·push 제외

    def test_run_all_marks_unreadable_unknown(self):
        tasks = [{**TRADE, "repo": "r", "path": "results"}, {"id": "m", "name": "m", "unit": "m", "expect": "none"}]
        rows = ow.run_all(T("2026-12-10T12:00"), {}, gh=fake_gh({}), tasks=tasks, pauses=[])
        self.assertEqual([r["verdict"] for r in rows], ["unknown", "paused"])


class Table(unittest.TestCase):
    def setUp(self):
        self.tasks, self.pauses = ow.load()
        self.sw = {t["id"]: t for t in schedwatch.load()}

    def test_shape_and_slots_match_engine_cron(self):
        ids = set()
        for t in self.tasks:
            self.assertNotIn(t["id"], ids)
            ids.add(t["id"])
            if t.get("expect") == "none":
                continue
            for k in ("repo", "path", "calendar", "slot_utc", "grace_h", "miss_k", "unit"):
                self.assertIn(k, t, t["id"])
            ow.day_ok(t["calendar"], T("2026-12-14T00:00").date())
            if t.get("r2"):
                sw = self.sw[t["r2"]["schedwatch"]]
                mins, hours, _ = schedwatch.parse_cron(sw["cron"])
                hh, mm = (int(x) for x in t["slot_utc"].split(":"))
                self.assertEqual(({hh}, {mm}), (hours, mins), t["id"])  # 회차 시각은 예약 감시 cron 과 같아야 함
        self.assertIsInstance(self.pauses, list)

    def test_units_exist_in_registry(self):
        import registry
        known = {u["id"] for u in registry.units(registry.load())}
        for t in self.tasks:
            self.assertIn(t["unit"], known, t["id"])

    def test_public_table_has_no_file_names(self):
        # 공개 저장소: 디렉터리 단위 경로만 (파일 이름·열 이름 넣지 않음)
        for t in self.tasks:
            if t.get("path"):
                self.assertNotRegex(t["path"], r"\.[A-Za-z0-9]+$", t["id"])
            self.assertNotIn("fill_check", t)

    def test_schedwatch_tasks_untouched(self):
        self.assertNotIn("output_watch", json.dumps(schedwatch.load(), ensure_ascii=False))


class NotWiredToAlerts(unittest.TestCase):
    def test_alert_paths_do_not_import_output_watch(self):
        # 채팅·텔레그램·이슈 경보 경로에 연결하지 않음 (12-21 A2 판정 뒤 별도 승인)
        for f in ("schedwatch.py", "heal.py", "precheck.py", "alerts.py", "runs.py", "build.py"):
            src = (HQ / "dashboard" / f).read_text(encoding="utf-8")
            self.assertNotIn("output_watch", src, f)
        hq_core = HQ / "hq_core"
        for p in hq_core.rglob("*.py"):
            self.assertNotIn("output_watch", p.read_text(encoding="utf-8"), p.name)

    def test_not_in_frozen_files(self):
        import discover
        self.assertNotIn("dashboard/output_watch.py", discover.DET_FILES)
        for f in ("dashboard/schedwatch.py", "dashboard/schedules.json", "dashboard/brief.py"):
            self.assertNotIn(f, discover.DET_FILES)

    def test_no_send_calls(self):
        tree = ast.parse((HQ / "dashboard" / "output_watch.py").read_text(encoding="utf-8"))
        mods = {n.names[0].name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)}
        mods |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        for bad in ("subprocess", "requests", "urllib", "http", "socket", "anthropic", "openai", "heal", "alerts"):
            self.assertNotIn(bad, mods)
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        for bad in ("write_text", "write_bytes", "unlink", "round_lines"):
            self.assertNotIn(bad, attrs)


class BriefPanel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def build(self, **kw):
        fz = self.d / "fz.json"
        fz.write_text(json.dumps({"active": True, "attempt": 2, "attempt_start": "2026-12-09T00:00:00Z", "det_hash": "h" * 16}), encoding="utf-8")
        args = dict(ledger_path=self.d / "l.jsonl", watch_runner=lambda now: ([], []), freeze_path=fz, table_path=self.d / "n.json",
                    usage_path=self.d / "u.json", risk_path=self.d / "r.md", stages_path=self.d / "s.json", det_hash=lambda: "h" * 16,
                    orders_path=self.d / "o.jsonl", units_path=self.d / "nounits.yaml", roadmap_path=self.d / "rm.md", schedules_path=self.d / "sc.json")
        args.update(kw)
        return brief.build(now=T("2026-12-14T21:00"), **args)

    def rows(self, now, unit_status):
        outs = {"pta": [T("2026-12-10T21:27")], "chart": [T("2026-12-14T02:10")]}
        tasks = [DAILY, {**TRADE}, {"id": "m", "name": "모멘텀", "unit": "momentum", "expect": "none"}, {**EARN}]
        res = []
        for t in tasks:
            if t["id"] == "earn":
                res.append(ow.judge(t, now, None, out_ok=False, unit_status=unit_status))
            else:
                res.append(ow.judge(t, now, outs.get(t["id"]), unit_status=unit_status))
        return res

    def test_panel_shows_four_verdicts_and_passes_check(self):
        b = self.build(stall_runner=self.rows)
        self.assertEqual(brief.check_brief(b), [])
        p = b["panels"]["stall"]
        self.assertEqual(p["status"], "ok")
        self.assertEqual([r["label"] for r in p["rows"]], ["정지 의심", "모름", "정상", "의도된 정지"])
        top = p["rows"][0]
        self.assertEqual((top["name"], top["last_output"]), ("PTA", "2026-12-10T21:27:00Z"))
        self.assertIn("2회차 넘게 비면", top["expected"])
        self.assertIsNone(p["rows"][1]["last_output"])  # 모름은 시각을 지어내지 않음
        self.assertTrue(any("실적" in u for u in p["unknown"]))
        items = [x for x in b["items"] if x["area"] == "stall"]
        self.assertTrue(any(x["kind"] == "recommendation" for x in items))
        self.assertTrue(any(x["kind"] == "unverified" and "실적" in x["text"] for x in items))
        self.assertTrue(any(x["kind"] == "unverified" and "명부" in x["text"] for x in items))  # 명부 못 읽음도 숨기지 않음

    def test_skipped_or_failed_is_unknown(self):
        b = self.build()
        self.assertEqual(b["panels"]["stall"]["status"], "UNKNOWN")
        self.assertTrue(any(x["area"] == "stall" and x["kind"] == "unverified" for x in b["items"]))
        self.assertEqual(brief.check_brief(b), [])
        b = self.build(stall_runner=lambda now, us: 1 / 0)
        self.assertEqual(b["panels"]["stall"]["status"], "UNKNOWN")
        self.assertEqual(next(i for i in b["inputs"] if i["name"] == "output_watch")["status"], "unreadable")
        self.assertEqual(brief.check_brief(b), [])


if __name__ == "__main__":
    unittest.main()
