"""후속 확인·계량 시제품(prototype/followup) 합성 시험. 가짜 자료·주입 시계만. gh·보관함·네트워크 접속 0.
python -m unittest tests.test_followup
"""
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "followup"))
import canary as cn  # noqa: E402
import gpt_roundtrip as gr  # noqa: E402
import intervention as iv  # noqa: E402
import pr_aging as pa  # noqa: E402
import promises as pm  # noqa: E402

NOW = datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 22)


def item(**kw):
    base = {"id": "abc-1", "what": "무엇", "due": "2026-12-20", "probe": {"kind": "manual"}}
    base.update(kw)
    return base


class Promises(unittest.TestCase):
    def test_real_ledger_is_valid(self):
        doc = json.loads(pm.LEDGER.read_text(encoding="utf-8"))
        self.assertEqual(pm.check(doc), [])

    def test_check_catches_bad_rows(self):
        bad = pm.check({"items": [
            item(id="A B"), item(id="dup-1"), item(id="dup-1"), item(id="d-2", due="12-20"),
            item(id="d-3", probe={"kind": "guess"}), item(id="d-4", probe={"kind": "pr_merged", "repo": "x", "number": "7"}),
            item(id="d-5", probe={"kind": "file_exists", "repo": "x", "path": "../secret"}),
            item(id="d-6", closed={"verdict": "PASS", "at": "2026-12-21", "evidence": " "}), "글"]})
        self.assertEqual(len(bad), 8)
        self.assertEqual(pm.check([]), ["items 목록 없음"])

    def test_pass_needs_evidence(self):
        pr = item(probe={"kind": "pr_merged", "repo": "r", "number": 1})
        self.assertEqual(pm.judge(pr, True, TODAY)[0], "PASS")
        self.assertEqual(pm.judge(pr, False, TODAY)[0], "OVERDUE")
        self.assertEqual(pm.judge(pr, None, TODAY)[0], "UNKNOWN")   # 조회 실패는 FAIL 도 PASS 도 아님
        self.assertEqual(pm.judge(item(due="2026-12-25", probe=pr["probe"]), False, TODAY)[0], "WAIT")
        self.assertEqual(pm.judge(item(due="2026-12-25", probe=pr["probe"]), True, TODAY)[0], "PASS")

    def test_manual_never_passes_by_fact(self):
        self.assertEqual(pm.judge(item(), True, TODAY)[0], "OVERDUE")
        self.assertEqual(pm.judge(item(due="2026-12-22"), None, TODAY)[0], "WAIT")   # 기한 당일은 아직 기한 안
        closed = item(closed={"verdict": "FAIL", "at": "2026-12-21", "evidence": "docs/x.md"})
        self.assertEqual(pm.judge(closed, None, TODAY)[0], "FAIL")
        self.assertEqual(pm.judge(item(closed={"verdict": "PASS", "at": "2026-12-21", "evidence": ""}), None, TODAY)[0], "OVERDUE")

    def test_table_skips_probe_for_closed_and_sorts(self):
        calls = []

        def merged(repo, n):
            calls.append(n)
            return n == 2

        doc = {"items": [
            item(id="p-1", probe={"kind": "pr_merged", "repo": "r", "number": 1}),
            item(id="p-2", probe={"kind": "pr_merged", "repo": "r", "number": 2}),
            item(id="p-3", probe={"kind": "pr_merged", "repo": "r", "number": 3},
                 closed={"verdict": "PASS", "at": "2026-12-21", "evidence": "PR 3"})]}
        t = pm.table(doc, TODAY, merged=merged)
        self.assertEqual(calls, [1, 2])
        self.assertEqual([r["id"] for r in t["rows"]], ["p-1", "p-2", "p-3"])
        self.assertEqual(t["counts"]["OVERDUE"], 1)
        self.assertEqual(t["counts"]["PASS"], 2)
        self.assertEqual(t["effect"], "none")

    def test_file_probe_stays_inside_repo(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "repo").mkdir()
            (Path(d) / "repo" / "a.json").write_text("{}", encoding="utf-8")
            (Path(d) / "out.txt").write_text("x", encoding="utf-8")
            self.assertIs(pm.file_there("repo", "a.json", d), True)
            self.assertIs(pm.file_there("repo", "b.json", d), False)
            self.assertIsNone(pm.file_there("none", "a.json", d))
            self.assertIsNone(pm.file_there("repo", "../out.txt", d))

    def test_scan_finds_unregistered_only(self):
        text = "\n".join([
            "## AI 본사", "### 2. 대시보드",
            "- [ ] 사전 점검 첫 회차 확인 — 파일이 생기는지",
            "- [ ] 성적표 첫 보고서가 생기는지 확인",
            "- [x] 끝난 일 확인",
            "- [ ] 본체 일정 정하기 [확인 필요]",
            "- [~] 진행 중 확인"])
        doc = {"items": [item(source="roadmap:사전 점검 첫 회차 확인")]}
        got = pm.scan(text, doc)
        self.assertEqual([(g["line"], g["section"]) for g in got], [(4, "2. 대시보드")])
        self.assertEqual(len(pm.scan(text)), 2)


def dec(at, **kw):
    return {"at": at, "recorded_at": at, **kw}


class Intervention(unittest.TestCase):
    def test_weekly_counts(self):
        rows = [
            dec("2026-12-14T01:00:00Z", card="카드"),                               # 월 10:00 KST → 근무시간
            dec("2026-12-14T10:00:00Z", recorded_at="2026-12-14T10:30:00Z"),      # 월 19:00 KST
            dec("2026-12-19T02:00:00Z"),                                          # 토 11:00 KST → 주말
            dec("2026-12-15T02:00:00Z", correction_of="D-1"),
            dec("2026-12-20T16:00:00Z"),                                          # 월 01:00 KST → 다음 주
            {"at": "언제"}]
        weeks, no_time = iv.weekly(rows)
        self.assertEqual(no_time, 1)
        self.assertEqual([w["week"] for w in weeks], ["2026-12-14", "2026-12-21"])
        w = weeks[0]
        self.assertEqual((w["decisions"], w["corrections"], w["cards"], w["work_hours"]), (3, 1, 1, 1))
        self.assertEqual(w["record_delay_min_median"], 0.0)
        self.assertEqual(w["record_delay_samples"], 3)

    def test_work_hours_edges(self):
        self.assertTrue(iv.work_hours(datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc)))     # 월 09:00
        self.assertFalse(iv.work_hours(datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)))    # 월 18:00
        self.assertFalse(iv.work_hours(datetime(2026, 12, 13, 23, 59, tzinfo=timezone.utc)))  # 월 08:59
        self.assertFalse(iv.work_hours(datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc)))    # 토

    def test_report_keeps_unknown_and_no_text(self):
        r = iv.report([dec("2026-12-14T01:00:00Z", subject="비공개 주제", ruling="비공개 판정")], bad=2)
        self.assertEqual(r["decision_wait"]["value"], "UNKNOWN")
        self.assertEqual(r["unreadable_lines"], 2)
        self.assertNotIn("비공개", json.dumps(r, ensure_ascii=False))

    def test_read_skips_broken_lines(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.jsonl"
            f.write_text('{"at": "2026-12-14T01:00:00Z"}\n\n{깨짐\n[1]\n', encoding="utf-8")
            rows, bad = iv.read(f)
            self.assertEqual((len(rows), bad), (1, 2))

    def test_wait_uses_only_rows_with_request_time(self):
        rows = [dec("2026-12-14T10:00:00Z", requested_at="2026-12-14T04:00:00Z"),      # 6시간
                dec("2026-12-15T10:00:00Z", requested_at="2026-12-15T08:00:00Z"),      # 2시간
                dec("2026-12-16T10:00:00Z"),                                           # 칸 없음 → 안 셈
                dec("2026-12-16T11:00:00Z", requested_at=""),                          # 빈 칸 → 안 셈
                dec("2026-12-17T10:00:00Z", requested_at="2026-12-17T11:00:00Z"),      # 결정보다 뒤 → 버림
                dec("2026-12-17T12:00:00Z", requested_at="언제"),
                dec("2026-12-18T10:00:00Z", requested_at="2026-12-18T09:00:00Z", correction_of="D-1")]  # 정정 줄은 안 셈
        r = iv.report(rows)
        self.assertEqual(r["decision_wait"], {"value": 4.0, "unit": "hours_median", "max": 6.0, "samples": 2,
                                              "coverage": round(2 / 6, 3)})
        w = r["weeks"][0]
        self.assertEqual((w["wait_hours_median"], w["wait_samples"], w["bad_request_time"]), (4.0, 2, 2))
        self.assertNotIn("_waits", w)

    def test_wait_unknown_without_request_time(self):
        r = iv.report([dec("2026-12-14T10:00:00Z")])
        self.assertEqual(r["decision_wait"]["value"], "UNKNOWN")
        self.assertIsNone(r["weeks"][0]["wait_hours_median"])

    def test_negative_delay_is_dropped(self):
        weeks, _ = iv.weekly([dec("2026-12-14T01:00:00Z", recorded_at="2026-12-14T00:00:00Z")])
        self.assertIsNone(weeks[0]["record_delay_min_median"])


def pr(n, created, updated, title="", body="", draft=False):
    f = lambda d: (NOW - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    return {"number": n, "title": title, "body": body, "draft": draft, "created_at": f(created), "updated_at": f(updated)}


class PrAging(unittest.TestCase):
    def rec(self, prs, **kw):
        return {r["number"]: r for r in pa.judge(prs, NOW, **kw)}

    def test_stale_and_fresh(self):
        got = self.rec([pr(1, 30, 20), pr(2, 5, 1), pr(3, 10, 8), pr(4, 25, 2, draft=True), pr(5, 25, 2)])
        self.assertEqual((got[1]["recommend"], got[1]["bucket"]), ("review", "stale"))
        self.assertEqual((got[2]["recommend"], got[2]["bucket"]), ("keep", "fresh"))
        self.assertEqual((got[3]["recommend"], got[3]["bucket"]), ("keep", "aging"))
        self.assertEqual(got[4]["recommend"], "review")    # 초안은 만든 날 기준도 봄
        self.assertEqual(got[5]["recommend"], "keep")

    def test_superseded_patterns(self):
        prs = [pr(10, 9, 1), pr(11, 9, 1), pr(12, 9, 1), pr(13, 2, 1, body="이 PR 은 #10 을 대체한다. Supersedes #11"),
               pr(14, 2, 1, title="#12를 대체")]
        got = self.rec(prs)
        self.assertEqual([got[n]["superseded_by"] for n in (10, 11, 12)], [13, 13, 14])
        self.assertEqual(got[10]["recommend"], "close_candidate")
        self.assertEqual(got[13]["recommend"], "keep")

    def test_plain_mention_is_not_superseded(self):
        got = self.rec([pr(20, 9, 1), pr(21, 2, 1, body="#20 위에 쌓음. #20 참고. 대체 아님")])
        self.assertIsNone(got[20]["superseded_by"])

    def test_merged_pr_can_supersede(self):
        got = self.rec([pr(30, 9, 1)], extra=[pr(31, 2, 1, body="supersedes #30")])
        self.assertEqual(got[30]["recommend"], "close_candidate")
        self.assertNotIn(31, got)

    def test_stack_and_held_wait(self):
        got = self.rec([pr(40, 30, 20, title="입력 검사"), pr(41, 30, 20, title="경계 시험 (#40 위)"),
                        pr(42, 30, 20), pr(43, 30, 20, title="(#99 위)")], held={42})
        self.assertEqual(got[41]["recommend"], "wait")
        self.assertEqual(got[41]["waiting_on"], [40])
        self.assertEqual(got[42]["recommend"], "wait")
        self.assertEqual(got[43]["recommend"], "review")   # 선행이 이미 닫혔으면 대기 아님
        self.assertEqual(got[40]["recommend"], "review")

    def test_unknown_time_is_not_stale(self):
        got = self.rec([{"number": 50, "title": "", "created_at": "?", "updated_at": None}])
        self.assertEqual((got[50]["recommend"], got[50]["bucket"], got[50]["idle_days"]), ("keep", "unknown", None))

    def test_summary_counts(self):
        rows = pa.judge([pr(1, 30, 20), pr(2, 5, 1)], NOW)
        self.assertEqual(pa.summary(rows), {"close_candidate": 0, "review": 1, "wait": 0, "keep": 1})


def blk(**kw):
    return "머리\n\n```hq-bridge\n" + "\n".join(f"{k}: {v}" for k, v in kw.items()) + "\n```\n본문"


def req(rid, **kw):
    return {"id": rid, "from": "claude", "to": "gpt", "kind": "task", **kw}


def rep(rid, to):
    return {"id": rid, "from": "gpt", "to": "claude", "kind": "reply", "reply_to": to}


class GptRoundtrip(unittest.TestCase):
    def test_fields_parses_first_block(self):
        self.assertEqual(gr.fields(blk(id="X-1", expires="2026-12-22T21:00+09:00"))["expires"], "2026-12-22T21:00+09:00")
        self.assertIsNone(gr.fields("블록 없음"))
        self.assertEqual(gr.fields(blk(id="X-1").replace("\n", "\r\n"))["id"], "X-1")

    def test_states(self):
        blocks = [
            ("a.md", req("R1", expires="2026-12-25T00:00+09:00")), ("a2.md", rep("P1", "R1")),
            ("b.md", req("R2", expires="2026-12-25T00:00+09:00")),
            ("c.md", req("R3", expires="2026-12-20T00:00+09:00")),
            ("d.md", req("R4")),
            ("e.md", req("R5", expires="2026-12-25T00:00+09:00", supersedes="R4")),
            ("f.md", req("R6", expires="모름")),
            ("g.md", {"id": "N1", "from": "claude", "to": "gpt", "kind": "note"})]
        got = {r["id"]: r["state"] for r in gr.pair(blocks, NOW)}
        self.assertEqual(got, {"R1": "answered", "R2": "pending", "R3": "no_reply", "R4": "superseded",
                               "R5": "pending", "R6": "pending"})

    def test_no_expires_is_flagged(self):
        got = gr.pair([("d.md", req("R4"))], NOW)
        self.assertEqual(got[0]["state"], "no_expires")

    def test_hours_use_earliest_reply_and_skip_unknown(self):
        t = lambda h: NOW + timedelta(hours=h)  # noqa: E731
        blocks = [("a.md", req("R1")), ("a2.md", rep("P1", "R1")), ("a3.md", rep("P2", "R1")),
                  ("b.md", req("R2")), ("b2.md", rep("P3", "R2")),
                  ("c.md", req("R3")), ("c2.md", rep("P4", "R3"))]
        added = {"a.md": t(0), "a2.md": t(6), "a3.md": t(2), "b.md": t(0), "c.md": t(5), "c2.md": t(1)}
        rows = {r["id"]: r for r in gr.pair(blocks, NOW, added)}
        self.assertEqual(rows["R1"]["hours"], 2.0)
        self.assertIsNone(rows["R2"]["hours"])       # 회신 시각 모름
        self.assertIsNone(rows["R3"]["hours"])       # 회신이 요청보다 앞 → 시간으로 안 씀
        rpt = gr.report(list(rows.values()))
        self.assertEqual((rpt["timed"], rpt["unknown_time"], rpt["hours_median"]), (1, 2, 2.0))

    def test_report_rates(self):
        rows = [{"id": "a", "state": "answered", "hours": 0.01}, {"id": "b", "state": "answered", "hours": 4.0},
                {"id": "c", "state": "no_reply", "hours": None}, {"id": "d", "state": "pending", "hours": None}]
        rpt = gr.report(rows)
        self.assertEqual(rpt["no_reply_rate"], round(1 / 3, 3))
        self.assertEqual(rpt["under_3min"], 1)
        self.assertEqual(rpt["hours_max"], 4.0)
        self.assertIsNone(gr.report([])["no_reply_rate"])

    def test_load_reads_only_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.md").write_text(blk(id="R1", **{"from": "claude", "to": "gpt", "kind": "task"}), encoding="utf-8")
            (Path(d) / "b.md").write_text("블록 없는 글", encoding="utf-8")
            (Path(d) / "c.txt").write_text(blk(id="R9"), encoding="utf-8")
            got = gr.load(d)
            self.assertEqual([n for n, _ in got], ["a.md"])
            self.assertEqual(gr.pair(got, NOW)[0]["state"], "no_expires")

    def test_git_added_unknown_outside_repo(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(gr.git_added(d), {})


def orow(oid, hours, status, text=""):
    return {"id": oid, "at": (NOW + timedelta(hours=hours)).strftime(cn.FMT), "status": status, "text": text, "answer": ""}


def canary(n, start, end=None, status="완료"):
    oid = f"o202612{n:02d}000000cnry"
    rows = [orow(oid, start, "대기", cn.TEXT)]
    if end is not None:
        rows.append(orow(oid, end, status))
    return rows


class Canary(unittest.TestCase):
    def test_make_id_matches_order_rule(self):
        import importlib
        sys.path.insert(0, str(HQ / "dashboard"))
        orders = importlib.import_module("orders")
        oid = cn.make_id(NOW)
        self.assertTrue(orders.ID_RE.match(oid))
        self.assertEqual(oid, "o20261222030000cnry")
        self.assertIn("완료", orders.STATES)
        self.assertEqual(set(cn.OPEN + cn.ENDED), orders.STATES)

    def test_verdicts(self):
        rows = (canary(1, -100, -99) + canary(2, -80, -60) + canary(3, -50) + canary(4, -40, -39, "막힘")
                + canary(5, -2))
        got = {r["id"][7:9]: r["verdict"] for r in cn.judge(rows, NOW)["rows"]}
        self.assertEqual(got, {"01": "PASS", "02": "LATE", "03": "MISSING", "04": "WRONG", "05": "WAIT"})

    def test_limit_edge(self):
        self.assertEqual(cn.judge_one(canary(1, -20, -20 + cn.LIMIT_HOURS), NOW)[0], "PASS")
        self.assertEqual(cn.judge_one(canary(1, -cn.LIMIT_HOURS), NOW)[0], "WAIT")
        self.assertEqual(cn.judge_one(canary(1, -cn.LIMIT_HOURS - 0.1), NOW)[0], "MISSING")
        self.assertEqual(cn.judge_one(canary(1, -5, -4), NOW), ("PASS", 60.0))

    def test_alert_needs_two_in_a_row(self):
        one = cn.judge(canary(1, -100, -99) + canary(2, -50), NOW)
        self.assertEqual((one["bad_streak"], one["alert"]), (1, False))
        two = cn.judge(canary(1, -100) + canary(2, -50) + canary(3, -1), NOW)   # 마지막 WAIT 는 건너뜀
        self.assertEqual((two["bad_streak"], two["alert"]), (2, True))
        ok = cn.judge(canary(1, -100) + canary(2, -50) + canary(3, -5, -4), NOW)
        self.assertEqual((ok["bad_streak"], ok["alert"], ok["last"]), (0, False, "PASS"))

    def test_same_tail_other_text_is_not_canary(self):
        fake = [orow("o20261201000000cnry", -10, "대기", "진짜 지시를 숨김")]
        cancel_first = [orow("o20261202000000cnry", -9, "완료", cn.TEXT)]
        r = cn.judge(fake + cancel_first + [orow("o20261203000000abcd", -8, "대기", cn.TEXT)], NOW)
        self.assertEqual(r["rows"], [])
        self.assertEqual(r["impostors"], ["o20261201000000cnry", "o20261202000000cnry"])
        self.assertIsNone(r["last"])

    def test_plan_once_a_day_and_never_stacks(self):
        self.assertTrue(cn.plan([], NOW)["emit"])
        row = cn.plan([], NOW)["row"]
        self.assertEqual((row["text"], row["status"], row["id"][-4:]), (cn.TEXT, "대기", "cnry"))
        self.assertEqual(cn.plan(canary(1, -100), NOW)["why"], "앞 시험이 아직 열려 있음")
        self.assertEqual(cn.plan(canary(1, -2, -1), NOW)["why"], "오늘 이미 1건")
        self.assertTrue(cn.plan(canary(1, -30, -29), NOW)["emit"])                # 어제(KST) 것만 있으면 만듦
        self.assertFalse(cn.plan([orow(cn.make_id(NOW), 0, "대기", "다른 글")], NOW)["emit"])

    def test_plan_day_boundary_is_kst(self):
        late = datetime(2026, 12, 22, 14, 59, tzinfo=timezone.utc)                  # 23:59 KST
        nxt = datetime(2026, 12, 22, 15, 1, tzinfo=timezone.utc)                   # 다음 날 00:01 KST
        oid = cn.make_id(late)
        rows = [{"id": oid, "at": late.strftime(cn.FMT), "status": "대기", "text": cn.TEXT},
                {"id": oid, "at": late.strftime(cn.FMT), "status": "완료", "text": ""}]
        self.assertFalse(cn.plan(rows, late + timedelta(seconds=30))["emit"])
        self.assertTrue(cn.plan(rows, nxt)["emit"])

    def test_broken_times_do_not_pass(self):
        oid = "o20261201000000cnry"
        rows = [{"id": oid, "at": "언제", "status": "대기", "text": cn.TEXT}, {"id": oid, "at": "언제", "status": "완료"}]
        self.assertEqual(cn.judge(rows, NOW)["rows"][0]["verdict"], "MISSING")
        back = canary(1, -5, -6)                                                    # 끝이 시작보다 앞
        self.assertEqual(cn.judge_one(back, NOW), ("LATE", None))

    def test_read_skips_broken_lines(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "orders.jsonl"
            f.write_text(json.dumps(canary(1, -5, -4)[0], ensure_ascii=False) + "\n{깨짐\n[1]\n", encoding="utf-8")
            self.assertEqual(len(cn.read(f)), 1)


class Isolation(unittest.TestCase):
    def test_not_wired_into_ops(self):
        """운영 연결 0: 워크플로·대시보드 코드가 이 시제품을 부르지 않는다."""
        for f in list((HQ / ".github" / "workflows").glob("*.yml")) + list((HQ / "dashboard").glob("*.py")):
            if f.name == "brief.py":     # 브리핑 지표 칸이 매뉴얼 증명 현황을 읽기만 한다 (대표 12-22 승인)
                continue
            self.assertNotIn("followup", f.read_text(encoding="utf-8"), f.name)

    def test_modules_write_nothing(self):
        for name in ("promises.py", "intervention.py", "pr_aging.py", "gpt_roundtrip.py", "canary.py"):
            src = (HQ / "prototype" / "followup" / name).read_text(encoding="utf-8")
            for word in ("write_text", "open(", ".unlink", "-X\", \"POST", "-X\", \"PATCH", "-X\", \"PUT", "-X\", \"DELETE", "push"):
                self.assertNotIn(word, src, f"{name}: {word}")

    def test_canary_rule_not_in_ops_docs(self):
        """카나리아 처리 규칙은 아직 운영 문서·지시 코드에 없다 (연결은 승인 뒤)."""
        for rel in ("dashboard/지시처리.md", "dashboard/orders.py", "dashboard/page.html"):
            self.assertNotIn("cnry", (HQ / rel).read_text(encoding="utf-8"), rel)


if __name__ == "__main__":
    unittest.main()


class ModelLog(unittest.TestCase):
    TID = "cmsg_011KNf4YMzqt3h8gs45bJ8CP11V8driBohgvesYeWNAkus"

    def test_rejects_short_id_and_bad_values(self):
        import model_log as ml
        with self.assertRaises(ValueError):
            ml.make_end("cmsg_…11V8d", "PASS")
        with self.assertRaises(ValueError):
            ml.make_start(self.TID, "doc", "Z", "sonnet")
        with self.assertRaises(ValueError):
            ml.make_end(self.TID, "PASS", rework=-1)
        r = ml.make_end(self.TID, "PASS")
        self.assertIsNone(r["rework"])  # 모르면 null, 0 아님

    def test_check_finds_known_defects(self):
        import model_log as ml
        rows = [
            {"ts": "2026-12-17T11:00Z", "event": "start", "thread": self.TID, "kind": "k", "risk": "A", "model": "opus"},
            {"ts": "2026-12-17T12:28Z", "event": "end", "thread": "cmsg_…11V8d", "result": "PASS"},
        ]
        bad = "\n".join(ml.check(rows, now=datetime(2026, 12, 22, tzinfo=timezone.utc)))
        self.assertIn("줄임", bad)
        self.assertIn("칸 없음", bad)
        self.assertIn("닫히지 않은 start", bad)
        self.assertIn("끊김", bad)

    def test_clean_log_ok_and_correction_covers(self):
        import model_log as ml
        now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
        rows = [ml.make_start(self.TID, "doc", "C", "sonnet", now="2026-12-22T10:00Z"),
                ml.make_end(self.TID, "PASS", rework=0, gpt_hold=None, now="2026-12-22T11:00Z")]
        self.assertEqual(ml.check(rows, now=now), [])
