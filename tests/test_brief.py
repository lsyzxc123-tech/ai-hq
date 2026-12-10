"""비서실장 브리핑(PAR-C) 시험: python -m unittest tests.test_brief
네트워크·LLM 없음. 사실·추정·미검증·권고가 섞이지 않는지, 입력 없음·낡음이 '모름'인지, 읽기 전용인지 본다."""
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
import ledger  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)
SHA = "a" * 40
MSG = "cmsg_011KNf4YMzqt3h8gs45bJ8CPQ58B1VFtUqWXaHQbvdC4wx"
FZ = {"active": True, "attempt": 2, "attempt_start": "2026-12-09T00:00:00Z", "det_hash": "h" * 16}


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def w(self, name, obj):
        p = self.d / name
        p.write_text(json.dumps(obj), encoding="utf-8")
        return p

    def ledger(self, at=NOW - timedelta(hours=1), extra=()):
        p = self.d / "ledger.jsonl"
        ledger.record(ledger.order_entry("T1", MSG, "시험 지시", at=iso(at)), p)
        for e in extra:
            ledger.record(e, p)
        return p

    def build(self, **kw):
        kw.setdefault("ledger_path", self.d / "ledger.jsonl")
        kw.setdefault("watch_runner", lambda now: ([], []))
        kw.setdefault("freeze_path", self.w("fz.json", FZ))
        kw.setdefault("table_path", self.d / "none.json")
        kw.setdefault("usage_path", self.d / "nouse.json")
        kw.setdefault("risk_path", self.d / "norisk.md")
        kw.setdefault("stages_path", self.d / "nostages.json")
        kw.setdefault("det_hash", lambda: "h" * 16)
        kw.setdefault("orders_path", self.d / "noorders.jsonl")
        kw.setdefault("units_path", self.d / "nounits.yaml")
        kw.setdefault("roadmap_path", self.d / "noroadmap.md")
        kw.setdefault("schedules_path", self.d / "nosched.json")
        kw.setdefault("shadow_path", self.d / "noshadow.jsonl")
        return brief.build(now=NOW, **kw)

    def texts(self, b, kind):
        return [x["text"] for x in b["items"] if x["kind"] == kind]


class Separation(Base):
    def test_all_kinds_pass_check_and_never_mix(self):
        self.ledger(at=NOW - timedelta(hours=100))
        b = self.build()
        self.assertEqual(brief.check_brief(b), [])
        self.assertTrue(self.texts(b, "estimate"))  # 낡은 기록판 → 추정
        self.assertTrue(self.texts(b, "recommendation"))
        for x in b["items"]:
            self.assertEqual(x["label"], brief.LABEL[x["kind"]])
            if x["kind"] == "fact":
                self.assertTrue(x["evidence"])
                self.assertNotIn("basis", x)
            if x["kind"] in ("estimate", "recommendation"):
                self.assertNotIn("evidence", x)

    def test_estimate_basis_is_fact_and_recommendation_has_no_action(self):
        self.ledger(at=NOW - timedelta(hours=100))
        b = self.build()
        kind = {x["id"]: x["kind"] for x in b["items"]}
        for x in b["items"]:
            if x["kind"] == "estimate":
                self.assertTrue(all(kind[t] == "fact" for t in x["basis"]))
            if x["kind"] == "recommendation":
                self.assertEqual(x["action"], "none")
                self.assertTrue(all(kind[t] != "recommendation" for t in x["basis"]))

    def test_check_catches_violations(self):
        b = self.build()
        bad = json.loads(json.dumps(b))
        bad["items"][0]["evidence"] = []
        self.assertTrue(brief.check_brief(bad))
        bad = json.loads(json.dumps(b))
        bad["items"].append({"id": "x-1", "kind": "recommendation", "label": "AI 권고", "area": "x", "text": "t", "basis": ["없음"], "action": "run"})
        errs = " ".join(brief.check_brief(bad))
        self.assertIn("없는 근거", errs)
        self.assertIn("실행을 담음", errs)
        bad = json.loads(json.dumps(b))
        bad["items"].append({"id": "x-2", "kind": "estimate", "label": "추정", "area": "x", "text": "t", "basis": [b["items"][0]["id"]]})
        bad["items"][0]["kind"], bad["items"][0]["label"] = "unverified", "미검증"
        self.assertIn("추정은 사실만", " ".join(brief.check_brief(bad)))
        bad = json.loads(json.dumps(b))
        bad["llm"] = True
        self.assertTrue(brief.check_brief(bad))


class Unknowns(Base):
    def test_missing_inputs_are_unverified_not_zero(self):
        b = self.build(ledger_path=self.d / "no.jsonl", watch_runner=None)
        un = self.texts(b, "unverified")
        self.assertTrue(any("기록판" in t for t in un))
        self.assertTrue(any("예약 감시" in t for t in un))
        self.assertTrue(any("동결 통합표" in t for t in un))
        facts = " ".join(self.texts(b, "fact"))
        self.assertNotIn("승인 대기 0건", facts)
        self.assertNotIn("0건", facts)
        self.assertEqual(brief.check_brief(b), [])

    def test_unreadable_inputs(self):
        p = self.d / "bad.json"
        p.write_text("{not json", encoding="utf-8")
        b = self.build(freeze_path=p, table_path=p, watch_runner=lambda now: 1 / 0)
        st = {i["name"]: i["status"] for i in b["inputs"]}
        self.assertEqual((st["a2_freeze"], st["freezes"], st["schedwatch"]), ("unreadable", "unreadable", "unreadable"))
        self.assertTrue(any("못 읽" in t for t in self.texts(b, "unverified")))

    def test_unreadable_repo_is_unverified(self):
        self.ledger()
        b = self.build(watch_runner=lambda now: ([], ["some-repo"]))
        self.assertTrue(any("some-repo" in t for t in self.texts(b, "unverified")))

    def test_hash_failure_is_unverified(self):
        self.ledger()
        b = self.build(det_hash=lambda: 1 / 0)
        self.assertTrue(any("해시를 계산하지 못함" in t for t in self.texts(b, "unverified")))


class Facts(Base):
    def test_fresh_ledger_no_stale_estimate(self):
        self.ledger()
        b = self.build()
        self.assertFalse(self.texts(b, "estimate"))
        self.assertTrue(any("승인 대기 0건" in t for t in self.texts(b, "fact")))

    def test_broken_chain(self):
        p = self.ledger()
        p.write_text(p.read_text(encoding="utf-8").replace("시험 지시", "고침"), encoding="utf-8")
        b = self.build()
        self.assertTrue(any("깨짐" in t for t in self.texts(b, "fact")))
        self.assertTrue(any("더 쓰지 말" in t for t in self.texts(b, "recommendation")))
        self.assertEqual(brief.check_brief(b), [])

    def test_awaiting_approval_listed(self):
        e = ledger.approval_entry("T2", "", "REQ1", "승인", "ai", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=1)))
        self.ledger(extra=[e])
        b = self.build()
        self.assertTrue(any("승인 대기 1건" in t for t in self.texts(b, "fact")))

    def test_orphan_detected(self):
        e = ledger.attempt_entry("T3", "A1", "RUNNING", "ai-hq#1", SHA, at=iso(NOW - timedelta(hours=10)))
        self.ledger(at=NOW - timedelta(hours=11), extra=[e])
        b = self.build()
        self.assertTrue(any("고아 의심" in t for t in self.texts(b, "fact")))

    def test_watch_findings(self):
        self.ledger()
        f = {"task": "t", "name": "대시보드", "slot": NOW - timedelta(hours=3), "states": ["MISSED"], "at": NOW, "note": ""}
        b = self.build(watch_runner=lambda now: ([f], []))
        self.assertTrue(any("대시보드" in t and "예약 미실행" in t for t in self.texts(b, "fact")))
        self.assertTrue(any("자동 복구 확대 X" in t for t in self.texts(b, "recommendation")))

    def test_late_only_gets_no_recommendation(self):
        self.ledger()
        f = {"task": "t", "name": "n", "slot": None, "states": ["LATE"], "at": NOW, "note": ""}
        b = self.build(watch_runner=lambda now: ([f], []))
        self.assertFalse([t for t in self.texts(b, "recommendation") if "자동 복구" in t])

    def test_freeze_hash_mismatch(self):
        self.ledger()
        b = self.build(det_hash=lambda: "x" * 16)
        self.assertTrue(any("동결 위반" in t for t in self.texts(b, "fact")))
        self.assertTrue(any("되돌릴 것" in t for t in self.texts(b, "recommendation")))

    def test_freeze_table(self):
        self.ledger()
        tb = {"version": 1, "updated": "2026-12-09", "items": [
            {"id": "a2", "name": "A2", "until": "2026-12-12", "verified_by": "checked"},
            {"id": "sec", "name": "증권사", "until": None, "verified_by": "unchecked"}]}
        b = self.build(table_path=self.w("tb.json", tb))
        self.assertTrue(any("2곳" in t for t in self.texts(b, "fact")))
        self.assertTrue(any("sec" in t for t in self.texts(b, "unverified")))
        self.assertTrue(any("7일 안" in t for t in self.texts(b, "fact")))

    def test_headline_and_coverage(self):
        self.ledger()
        b = self.build()
        n = b["counts"]
        self.assertEqual(sum(n.values()), len(b["items"]))
        self.assertIn(f"사실 {n['fact']}", b["headline"])
        num, den = b["evidence_coverage"].split("/")
        self.assertEqual(num, den)


class Cost(Base):
    def usage(self, measured, state="초과"):
        return self.w("u.json", [{"month": "2026-12", "used": 2029, "included": 2000, "state": state,
                                  "by_repo": [{"repo": "r", "measured_kst": measured}]}])

    def test_stale_usage_is_unknown(self):
        self.ledger()
        b = self.build(usage_path=self.usage("2026-12-03 09:15"))
        self.assertTrue(any("낡았" in t for t in self.texts(b, "unverified")))
        self.assertFalse([t for t in self.texts(b, "fact") if "Actions" in t])
        self.assertEqual(brief.check_brief(b), [])

    def test_fresh_usage_over_limit(self):
        self.ledger()
        b = self.build(usage_path=self.usage("2026-12-09 20:00"))
        self.assertTrue(any("2029/2000" in t for t in self.texts(b, "fact")))
        self.assertTrue(any("Actions 실행 금지" in t for t in self.texts(b, "recommendation")))

    def test_missing_usage(self):
        self.ledger()
        b = self.build()
        self.assertTrue(any("Actions 사용량" in t for t in self.texts(b, "unverified")))

    def test_user_decisions_listed_or_unknown(self):
        self.ledger()
        self.assertTrue(any("사용자 결정 줄이 없음" in t for t in self.texts(self.build(), "unverified")))
        e = ledger.approval_entry("T2", MSG, "REQ1", "승인", "user", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=2)))
        self.ledger(extra=[e])
        self.assertTrue(any("사용자 결정 기록" in t for t in self.texts(self.build(), "fact")))


class Malformed(Base):
    """깨진 입력: 죽지 않고, 거짓 사실을 만들지 않고, '모름'으로 남는다 (독립 검증 결함 1~13·15)."""

    def assert_ok(self, b):
        self.assertEqual(brief.check_brief(b), [])

    def test_freeze_shapes(self):
        self.ledger()
        for bad in (None, {}, {"active": "false"}, [], "x", {"active": True}, {"active": True, "det_hash": 5}):
            b = self.build(freeze_path=self.w("f.json", bad))
            self.assert_ok(b)
            facts = " ".join(self.texts(b, "fact"))
            self.assertNotIn("고정 꺼짐", facts)
            self.assertNotIn("동결 위반", facts)
            self.assertTrue(any(x["area"] == "freeze" for x in b["items"] if x["kind"] == "unverified" or "동결" in x["text"]))

    def test_all_repos_lost_is_not_zero(self):
        self.ledger()
        b = self.build(watch_runner=lambda now: ([], ["a", "b"]))
        self.assertFalse([t for t in self.texts(b, "fact") if "이상 0건" in t])
        self.assertTrue([t for t in self.texts(b, "unverified") if "이상 0건" in t])

    def test_odd_ledger_rows_and_offsets_and_future(self):
        p = self.d / "ledger.jsonl"
        e = ledger.order_entry("T1", MSG, "x", at="2026-12-09T10:00:00Z")
        e["ref"] = ["list"]
        e["kind"] = ["l"]
        ledger.record(e, p)
        self.assert_ok(self.build())
        self.assertIsNone(brief._parse("2026-12-09T10:00:00+09:00"))
        self.assertIsNone(brief._parse("2026-12-09"))
        self.assertIsNotNone(brief._parse("2026-12-09T10:00:00Z"))
        q = self.d / "l2.jsonl"
        ledger.record(ledger.order_entry("T1", MSG, "x", at=iso(NOW + timedelta(days=365))), q)
        b = self.build(ledger_path=q)
        self.assertTrue(any("미래 시각" in t for t in self.texts(b, "unverified")))
        self.assertFalse([t for t in self.texts(b, "fact") if "시간 전" in t])

    def test_other_shapes_never_crash(self):
        self.ledger()
        bad_usage = [[{"month": "2026-12", "by_repo": None}], {"x": 1}, [{"month": "2026-12", "by_repo": [{"measured_kst": "x"}]}], [None]]
        for u in bad_usage:
            self.assert_ok(self.build(usage_path=self.w("u.json", u)))
        for tb in ({"items": [1, None, {"id": "a", "until": 5}]}, {"items": "x"}, [], {"items": [{"id": "a", "until": "bad"}]}):
            self.assert_ok(self.build(table_path=self.w("t.json", tb)))
        weird = {"task": "t", "slot": None, "at": NOW}  # states·name 없음
        self.assert_ok(self.build(watch_runner=lambda now: ([weird], [])))
        self.assert_ok(self.build(watch_runner=lambda now: ([{**weird, "states": ["NEW_STATE"]}], [])))

    def test_section_crash_becomes_unverified(self):
        self.ledger()
        b = self.build(watch_runner=lambda now: ([5], []))  # 항목이 dict 아님
        self.assert_ok(b)
        self.assertTrue(any("모양이 예상과 달라" in t for t in self.texts(b, "unverified")))

    def test_pending_not_hidden_by_later_human_row_and_expired_dropped(self):
        ai = ledger.approval_entry("T2", "", "REQ-A", "승인", "ai", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=1)))
        human = ledger.approval_entry("T2", MSG, "REQ-B", "승인", "user", "ai-hq#2", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(minutes=30)))
        self.ledger(extra=[ai, human])
        self.assertTrue(any("승인 대기 1건" in t for t in self.texts(self.build(), "fact")))
        old = ledger.approval_entry("T4", "", "REQ-C", "승인", "ai", "ai-hq#3", SHA, "범위", "0", iso(NOW - timedelta(hours=5)), at=iso(NOW - timedelta(hours=9)))
        p = self.d / "l3.jsonl"
        ledger.record(ledger.order_entry("T1", MSG, "x", at=iso(NOW - timedelta(hours=1))), p)
        ledger.record(old, p)
        self.assertTrue(any("승인 대기 0건" in t for t in self.texts(self.build(ledger_path=p), "fact")))

    def test_corrected_ai_pending_not_counted(self):
        ai = ledger.approval_entry("T2", "", "REQ-A", "승인", "ai", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=1)))
        p = self.ledger(extra=[ai])
        seq = [r["seq"] for r in ledger.read(p) if r.get("kind") == "승인"][0]
        self.assertTrue(any("승인 대기 1건" in t for t in self.texts(self.build(), "fact")))
        ledger.record(ledger.correction_entry(seq, "잘못 씀", path=p, at=iso(NOW - timedelta(minutes=10))), p)
        self.assertTrue(any("승인 대기 0건" in t for t in self.texts(self.build(), "fact")))

    def test_ai_pending_cleared_by_human_on_same_task_target_even_if_req_differs(self):
        ai = ledger.approval_entry("T2", "", "REQ-A", "승인", "ai", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=1)))
        hu = ledger.approval_entry("T2", MSG, "REQ-B", "승인", "user", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(minutes=5)))
        self.ledger(extra=[ai, hu])
        self.assertTrue(any("승인 대기 0건" in t for t in self.texts(self.build(), "fact")))

    def test_expiry_boundary_matches_ledger(self):
        ai = ledger.approval_entry("T2", "", "REQ-A", "승인", "ai", "ai-hq#1", SHA, "범위", "0", iso(NOW), at=iso(NOW - timedelta(hours=1)))
        self.ledger(extra=[ai])
        self.assertTrue(any("승인 대기 0건" in t for t in self.texts(self.build(), "fact")))

    def test_table_counts_and_datetime_until(self):
        self.ledger()
        tb = {"items": [{"id": "a", "until": "2026-12-12T00:00:00Z", "verified_by": "checked"}, "x", None]}
        b = self.build(table_path=self.w("t.json", tb))
        self.assertTrue(any("1곳" in t for t in self.texts(b, "fact")))
        self.assertTrue(any("모양이 이상한 항목 2개" in t for t in self.texts(b, "unverified")))
        self.assertTrue(any("7일 안" in t and "a (" in t for t in self.texts(b, "fact")))

    def test_usage_one_old_repo_makes_it_unknown(self):
        self.ledger()
        u = [{"month": "2026-12", "used": 1, "included": 2, "state": "정상", "by_repo": [
            {"measured_kst": "2026-12-09 20:00"}, {"measured_kst": "2026-11-01 00:00"}]}]
        b = self.build(usage_path=self.w("u.json", u))
        self.assertTrue(any("낡았" in t for t in self.texts(b, "unverified")))

    def test_check_brief_stricter(self):
        b = self.build()
        for mut in (lambda x: x["items"][0].update(evidence=[""]), lambda x: x["items"][0].update(action="none"),
                    lambda x: x["counts"].update(fact=99), lambda x: x.update(items="x")):
            bad = json.loads(json.dumps(b))
            mut(bad)
            self.assertTrue(brief.check_brief(bad))
        bad = json.loads(json.dumps(b))
        bad["items"].append({"id": "z-1", "kind": "estimate", "label": "추정", "area": "z", "text": "t", "basis": [["x"]]})
        self.assertTrue(brief.check_brief(bad))  # 죽지 않고 문제로 보고


REG = """# 위험 장부 (합성)
| 위험 | 대상 | 발생 조건 | 가능성 | 영향 | 등급 | 예방 | 탐지 | 대응·복구 | 담당 | 상태 (근거) | 잔여 위험 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| SECRET-NAME-ONE | 가상대상 | 조건 | 관측됨 | 1 | 상 | 비밀 예방 문구 | — | — | 본사 | PROTECTED (근거 비밀) | — |
| SECRET-NAME-TWO | 가상대상 | 조건 | 관측됨 | 1 | **상** | 예방 | — | — | 본사 | NOT_VERIFIED (근거) | — |
| SECRET-NAME-THREE | 가상대상 | 조건 | 조건 있음 | 3 | 하 | 예방 | — | — | 본사 | PARTIAL | — |
| SECRET-NAME-FOUR | 가상대상 | 조건 | 조건 있음 | 2 | 중 | 예방 | — | — | 본사 | UNPROTECTED (계획만) | — |
"""
STAGES = {"stages": [{"id": "S1", "name": "가상 단계", "state": "active", "synthetic": True, "evidence": ["ai-hq#1"]},
                     {"id": "S2", "name": "끝난 단계", "state": "done", "evidence": []}]}


class Panels(Base):
    def p(self, **kw):
        return self.build(**kw)["panels"]

    def test_all_five_panels_and_check(self):
        self.ledger()
        b = self.build()
        self.assertEqual(set(b["panels"]), set(brief.PANELS))
        self.assertEqual(brief.check_panels(b["panels"]), [])
        self.assertEqual(brief.check_brief(b), [])

    def test_everything_missing_is_unknown_with_reason(self):
        b = self.build(ledger_path=self.d / "no.jsonl")
        for name in ("decisions", "done", "projects", "cost", "risk"):
            pn = b["panels"][name]
            self.assertEqual(pn["status"], "UNKNOWN", name)
            self.assertTrue(pn["why"] and pn["unknown"] and not pn["rows"])
        self.assertEqual(brief.check_brief(b), [])

    def test_risk_counts_only_no_names(self):
        self.ledger()
        r = self.d / "reg.md"
        r.write_text(REG, encoding="utf-8")
        b = self.build(risk_path=r)
        pn = b["panels"]["risk"]
        self.assertEqual(pn["status"], "ok")
        c = pn["rows"][0]["counts"]
        self.assertEqual((c["total"], c["states"]["PROTECTED"], c["states"]["NOT_VERIFIED"], c["high_not_protected"]), (4, 1, 1, 1))
        dump = json.dumps(b, ensure_ascii=False)
        for secret in ("SECRET-NAME", "가상대상", "비밀 예방", "근거 비밀"):
            self.assertNotIn(secret, dump)
        self.assertTrue(any(i["name"] == "risk_register" and i["status"] == "ok" for i in b["inputs"]))

    def test_risk_garbage_is_unknown(self):
        self.ledger()
        r = self.d / "reg.md"
        r.write_text("그냥 글\n| a | b |\n", encoding="utf-8")
        self.assertEqual(self.p(risk_path=r)["risk"]["status"], "UNKNOWN")

    def test_projects_panel(self):
        self.ledger()
        pn = self.p(stages_path=self.w("st.json", STAGES))["projects"]
        self.assertEqual(pn["status"], "ok")
        texts = " ".join(x["text"] for x in pn["rows"])
        self.assertIn("active 1", texts)
        self.assertIn("합성 시험 단계", texts)
        self.assertEqual(self.p(stages_path=self.w("bad.json", {"stages": "x"}))["projects"]["status"], "UNKNOWN")

    def test_decisions_and_done(self):
        ai = ledger.approval_entry("T2", "", "REQ-A", "승인", "ai", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=1)))
        hu = ledger.approval_entry("T5", MSG, "REQ-B", "승인", "user", "ai-hq#5", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=2)))
        ok = ledger.attempt_entry("T5", "A9", "COMPLETED", "ai-hq#5", SHA, "끝", "https://github.com/x/y/pull/5", at=iso(NOW - timedelta(minutes=30)))
        self.ledger(extra=[ai, hu, ok])
        pn = self.p()
        kinds = [r["kind"] for r in pn["decisions"]["rows"]]
        self.assertIn("pending", kinds)
        self.assertIn("decided", kinds)
        for r in pn["decisions"]["rows"]:
            self.assertTrue(r["evidence"][0].startswith("ledger#"))
        self.assertEqual(pn["done"]["status"], "ok")
        self.assertIn("https://github.com/x/y/pull/5", pn["done"]["rows"][0]["evidence"])

    def test_empty_is_not_ok_and_not_hidden(self):
        self.ledger()
        pn = self.p()
        self.assertEqual(pn["done"]["status"], "empty")
        self.assertTrue(pn["done"]["unknown"])

    def test_cost_stale_unknown_and_fresh(self):
        self.ledger()
        old = self.w("u1.json", [{"month": "2026-12", "used": 1, "included": 2, "state": "정상", "by_repo": [{"measured_kst": "2026-12-03 09:00"}]}])
        self.assertEqual(self.p(usage_path=old)["cost"]["status"], "UNKNOWN")
        new = self.w("u2.json", [{"month": "2026-12", "used": 1, "included": 2, "state": "정상", "by_repo": [{"measured_kst": "2026-12-09 20:00"}]}])
        pn = self.p(usage_path=new)["cost"]
        self.assertEqual(pn["status"], "ok")
        self.assertIn("AI API 지출", pn["unknown"])  # 지출 원장 없음은 0 이 아니라 모름

    def test_check_panels_catches(self):
        self.ledger()
        b = self.build()
        pn = json.loads(json.dumps(b["panels"]))
        pn["decisions"] = {"status": "ok", "asof": "x", "source": [], "rows": [{"text": "근거 없음", "evidence": []}], "total": 1, "unknown": [], "why": ""}
        self.assertTrue(brief.check_panels(pn))
        pn = json.loads(json.dumps(b["panels"]))
        pn["cost"] = {"status": "UNKNOWN", "asof": None, "source": [], "rows": [], "total": 0, "unknown": [], "why": ""}
        self.assertTrue(brief.check_panels(pn))
        pn = json.loads(json.dumps(b["panels"]))
        del pn["risk"]
        self.assertTrue(brief.check_panels(pn))

    def test_panel_crash_isolated(self):
        self.ledger()
        b = self.build(stages_path=self.w("s.json", {"stages": [{"id": 1, "state": ["x"], "evidence": 5}, {"state": "active", "evidence": 5}]}))
        self.assertEqual(brief.check_brief(b), [])


class Review2(Base):
    """독립 검토 지적 회귀: 등급 유출, 열 위치 상속, 건너뛴 행, 승인 자격·만료가 ledger 와 같게."""

    def risk(self, text):
        self.ledger()
        r = self.d / "r.md"
        r.write_text(text, encoding="utf-8")
        return self.build(risk_path=r)

    def test_free_text_grade_not_leaked(self):
        txt = REG.replace("| 하 |", "| SECRET-GRADE-TEXT |")
        b = self.risk(txt)
        self.assertNotIn("SECRET-GRADE-TEXT", json.dumps(b, ensure_ascii=False))
        self.assertEqual(b["panels"]["risk"]["rows"][0]["counts"]["grades"].get("기타"), 1)

    def test_next_table_does_not_inherit_columns(self):
        txt = REG + "\n다른 표\n| 이름 | 메모 | 점수 | 값 | 비고 | 한줄 | 한줄2 | 한줄3 | 한줄4 | 한줄5 | PARTIAL | 끝 |\n|---|---|---|---|---|---|---|---|---|---|---|---|\n| LEAK-A | LEAK-B | LEAK-C | x | x | LEAK-D | x | x | x | x | PARTIAL | - |\n"
        b = self.risk(txt)
        dump = json.dumps(b, ensure_ascii=False)
        for w in ("LEAK-A", "LEAK-B", "LEAK-C", "LEAK-D"):
            self.assertNotIn(w, dump)
        self.assertEqual(b["panels"]["risk"]["rows"][0]["counts"]["total"], 4)

    def test_skipped_rows_counted(self):
        txt = REG + "| 이름|안에 | 파이프 | 조건 | 관측됨 | 1 | 상 | 예 | — | — | 본사 | PROTECTED | — |\n| 모름 | 대 | 조 | 가 | 1 | 상 | 예 | — | — | 본사 | WEIRD | — |\n"
        b = self.risk(txt)
        pn = b["panels"]["risk"]
        self.assertEqual(pn["rows"][0]["counts"]["skipped_rows"], 2)
        self.assertTrue(any("못 읽은 위험 행 2개" in u for u in pn["unknown"]))

    def test_expiry_uses_72h_cap_and_unreadable_not_pending(self):
        long = ledger.approval_entry("T2", "", "R", "승인", "ai", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=50)), at=iso(NOW - timedelta(hours=20)))
        p = self.ledger(extra=[long])
        self.assertTrue(any("승인 대기 1건" in t for t in self.texts(self.build(), "fact")))
        # 72시간 상한: 기록 80시간 전, 만료는 아직 안 지난 것으로 적혀 있어도 대기 아님
        q = self.d / "q.jsonl"
        ledger.record(ledger.order_entry("T1", MSG, "x", at=iso(NOW - timedelta(hours=1))), q)
        row = ledger.approval_entry("T2", "", "R", "승인", "ai", "ai-hq#1", SHA, "범위", "0", iso(NOW - timedelta(hours=9)), at=iso(NOW - timedelta(hours=80)))
        row["expires"] = iso(NOW + timedelta(days=30))  # 기록 뒤 72시간을 넘긴 만료(손으로 고친 줄)
        row = {k: v for k, v in row.items() if k != "key"}
        row["key"] = "k-long"
        ledger.record(row, q)
        self.assertTrue(any("승인 대기 0건" in t for t in self.texts(self.build(ledger_path=q), "fact")))
        bad = dict(row, key="k-bad", expires="2026-12-12T00:00:00+09:00")
        r2 = self.d / "r2.jsonl"
        ledger.record(ledger.order_entry("T1", MSG, "x", at=iso(NOW - timedelta(hours=1))), r2)
        ledger.record(dict(bad, at=iso(NOW - timedelta(hours=2))), r2)
        self.assertTrue(any("승인 대기 0건" in t for t in self.texts(self.build(ledger_path=r2), "fact")))

    def test_unqualified_user_row_is_not_a_decision(self):
        ai = ledger.approval_entry("T2", "", "R", "승인", "ai", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=3)))
        hu = ledger.approval_entry("T2", MSG, "R2", "승인", "user", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=2)), provenance="UNVERIFIED")
        self.ledger(extra=[ai, hu])
        b = self.build()
        self.assertFalse([t for t in self.texts(b, "fact") if "사용자 결정 기록" in t])
        self.assertTrue(any("승인 대기 1건" in t for t in self.texts(b, "fact")))  # UNVERIFIED 사람 줄은 권고를 처리하지 못함
        self.assertEqual(b["panels"]["decisions"]["rows"][0]["kind"], "pending")

    def test_reused_message_id_is_not_a_decision(self):
        a = ledger.approval_entry("T2", MSG, "R1", "승인", "user", "ai-hq#1", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=3)))
        c = ledger.approval_entry("T3", MSG, "R2", "승인", "user", "ai-hq#2", SHA, "범위", "0", iso(NOW + timedelta(hours=10)), at=iso(NOW - timedelta(hours=2)))
        self.ledger(extra=[a, c])
        self.assertFalse([r for r in self.build()["panels"]["decisions"]["rows"] if r["kind"] == "decided"])

    def test_done_total_counts_all_and_stage_evidence_string(self):
        extra = [ledger.attempt_entry(f"T{i}", f"A{i}", "COMPLETED", "ai-hq#1", SHA, at=iso(NOW - timedelta(minutes=i + 1))) for i in range(7)]
        self.ledger(extra=extra)
        pn = self.build(stages_path=self.w("s.json", {"stages": [{"id": "S", "name": "n", "state": "active", "evidence": "abc"}]}))["panels"]
        self.assertEqual(pn["done"]["total"], 7)
        self.assertEqual(len(pn["done"]["rows"]), brief.PANEL_ROWS)
        self.assertEqual(pn["projects"]["rows"][1]["evidence"], ["stages.json"])


class ReadOnly(Base):
    def test_inputs_unchanged(self):
        p = self.ledger()
        fz, tb = self.w("fz2.json", FZ), self.w("tb2.json", {"items": []})
        before = {x: (x.read_bytes(), x.stat().st_mtime_ns) for x in (p, fz, tb)}
        self.build(freeze_path=fz, table_path=tb)
        self.assertEqual(before, {x: (x.read_bytes(), x.stat().st_mtime_ns) for x in (p, fz, tb)})

    def test_source_has_no_write_or_llm_calls(self):
        src = (HQ / "dashboard" / "brief.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        mods = {n.names[0].name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)}
        mods |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        for bad in ("anthropic", "openai", "requests", "urllib", "http", "subprocess", "socket"):
            self.assertNotIn(bad, mods)
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        for bad in ("record", "claim", "sync", "_append", "attempt_entry", "approval_entry", "order_entry", "correction_entry"):
            self.assertNotIn(bad, attrs)  # 기록판에 쓰는 함수는 부르지 않는다
        # 파일 쓰기는 write() 안의 임시 파일 한 곳뿐
        writes = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in ("write_text", "write_bytes", "unlink", "rename")]
        fn = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == "write"][0]
        inside = {id(n) for n in ast.walk(fn)}
        self.assertTrue(all(id(w) in inside for w in writes), "write() 밖에서 파일을 씀")
        self.assertNotIn("shutil", mods)
        self.assertFalse([n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "open"])

    def test_does_not_touch_frozen_files(self):
        import discover
        import subprocess
        out = subprocess.run(["git", "diff", "--name-only", "origin/main", "--", *discover.DET_FILES], cwd=HQ, capture_output=True, text=True)
        if out.returncode != 0:
            self.skipTest("origin/main 이 없어 고정 파일 대조를 못 함 (CI 에서는 PR 시험 tests/test_a2_freeze.py 가 대신 봄)")
        self.assertEqual(out.stdout.strip(), "")


UNITS = """version: 1
units:
  - {id: hq, name: 본부, type: hq, parent: null, status: active, roadmap_section: 가상A, repos: []}
  - {id: p1, name: 가상B, type: project, parent: hq, status: paused, roadmap_section: 가상B, repos: []}
  - {id: p2, name: 가상C, type: project, parent: hq, status: idea, repos: []}
"""
ROAD = """# 로드맵
- 마지막 갱신: **2026-12-09 22:55 KST** (시험)

## 가상A
### 1. 첫 단계
- [x] 하나
- [~] 둘
- [ ] 셋
## 가상B
- 목표: 항목 없음
"""
SCHED = {"tasks": [{"id": "t1", "name": "금요일 일", "cron": "30 1 * * 5"}, {"id": "t2", "name": "매일", "cron": "0 3,9 * * *"},
                   {"id": "w", "name": "감시", "kind": "fresh"}, {"id": "bad", "name": "이상", "cron": "0 3 5 * *"}]}
GSTAGES = {"updated": "2026-12-08", "stages": [{"id": "S1", "name": "가상", "state": "active", "synthetic": True, "evidence": ["x"], "verify": {"tests": 7}}],
           "gates": [{"id": "G1", "kind": "blocker", "status": "open", "title": "막는 것", "required_for": ["C2"], "evidence": [{"level": "synthetic", "result": "PASS"}]},
                     {"id": "G2", "kind": "approval", "status": "open", "title": "승인 건", "evidence": []},
                     {"id": "G3", "kind": "verify", "status": "closed", "title": "끝", "evidence": [{"level": "synthetic", "result": "PASS"}]}]}


class Expanded(Base):
    def orders(self, rows):
        p = self.d / "orders.jsonl"
        p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        return p

    def test_new_panels_exist_and_pass_check(self):
        b = self.build()
        for n in ("units", "now", "orders", "progress", "blocked", "next", "verify", "freshness", "metrics"):
            self.assertIn(n, b["panels"])
        self.assertEqual(brief.check_brief(b), [])

    def test_missing_inputs_are_unknown_not_zero(self):
        pn = self.build()["panels"]
        for n in ("units", "orders", "progress", "next"):
            self.assertEqual(pn[n]["status"], "UNKNOWN", n)
            self.assertTrue(pn[n]["why"])
        self.assertEqual(pn["verify"]["status"], "UNKNOWN")

    def test_progress_has_basis_and_unknown_without_items(self):
        pn = self.build(units_path=self._yaml(UNITS), roadmap_path=self._road())["panels"]["progress"]
        a, bb = pn["rows"][0], pn["rows"][1]
        self.assertEqual((a["done"], a["total"], a["pct"]), (1, 3, 33))
        self.assertIn("항목 수 비율", a["basis"])
        self.assertIsNone(bb["pct"])
        self.assertIn("UNKNOWN", bb["text"])
        self.assertIn("가상B 진행률(근거 항목 없음)", " ".join(pn["unknown"]))
        self.assertEqual(pn["asof"], "2026-12-09T13:55:00Z")  # 자료 안의 갱신 줄, 읽은 시각 아님

    def _yaml(self, text):
        p = self.d / "u.yaml"
        p.write_text(text, encoding="utf-8")
        return p

    def _road(self):
        p = self.d / "road.md"
        p.write_text(ROAD, encoding="utf-8")
        return p

    def test_units_shows_declared_status_only(self):
        pn = self.build(units_path=self._yaml(UNITS))["panels"]["units"]
        self.assertEqual([r["status"] for r in pn["rows"][1:]], ["active", "paused", "idea"])
        self.assertTrue(any("실행 증거가 아님" in u for u in pn["unknown"]))

    def test_orders_and_now_and_blocked_reasons(self):
        recent = iso(NOW - timedelta(minutes=5))
        old = iso(NOW - timedelta(minutes=50))
        rows = [{"id": "o20261209235500aaaa", "at": old, "status": "대기", "text": "첫째\n지시", "answer": "", "source": "사이트"},
                {"id": "o20261209235500aaaa", "at": old, "status": "처리 중", "text": "", "answer": "", "source": "Claude"},
                {"id": "o20261209235900bbbb", "at": recent, "status": "대기", "text": "둘째", "answer": "", "source": "사이트"},
                {"id": "o20261209235900bbbb", "at": recent, "status": "승인 필요", "text": "", "answer": "답: 비용 승인이 필요", "source": "Claude"}]
        pn = self.build(orders_path=self.orders(rows))["panels"]
        self.assertEqual(pn["orders"]["status"], "ok")
        self.assertTrue(any("죽은 회차 의심" in r["text"] for r in pn["now"]["rows"]))
        self.assertTrue(any("비용 승인이 필요" in r["text"] for r in pn["blocked"]["rows"]))
        self.assertNotIn("\n", " ".join(r["text"] for r in pn["orders"]["rows"]))
        self.assertTrue(any("채팅 스레드" in u for u in pn["now"]["unknown"]))
        for r in pn["blocked"]["rows"]:
            self.assertTrue(r["evidence"])

    def test_blocked_and_verify_from_stages(self):
        pn = self.build(stages_path=self.w("g.json", GSTAGES))["panels"]
        txt = " ".join(r["text"] for r in pn["blocked"]["rows"])
        self.assertIn("차단 조건 G1", txt)
        self.assertIn("승인 필요 G2", txt)
        self.assertNotIn("G3", txt)  # 닫힌 관문·verify 종류는 차단 아님
        v = pn["verify"]["rows"][0]["text"]
        self.assertIn("합성 PASS 2건", v)
        self.assertIn("실제 운영 PASS 0건", v)
        self.assertTrue(any("운영 관측 기록 입력 없음" in u for u in pn["verify"]["unknown"]))

    def test_next_cron_math_and_unsupported(self):
        t = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)  # 목요일
        self.assertEqual(brief.next_cron("30 1 * * 5", t), datetime(2026, 12, 11, 1, 30, tzinfo=UTC))
        self.assertEqual(brief.next_cron("0 3,9 * * *", t), datetime(2026, 12, 10, 3, 0, tzinfo=UTC))
        self.assertEqual(brief.next_cron("0 0 * * 4", t), datetime(2026, 12, 17, 0, 0, tzinfo=UTC))  # 같은 시각은 다음 회차로
        self.assertEqual(brief.next_cron("0 1 * * 1-5", datetime(2026, 12, 11, 2, 0, tzinfo=UTC)), datetime(2026, 12, 14, 1, 0, tzinfo=UTC))
        with self.assertRaises(ValueError):
            brief.next_cron("0 3 5 * *", t)

    def test_next_panel_sorted_and_honest(self):
        pn = self.build(schedules_path=self.w("s.json", SCHED))["panels"]["next"]
        self.assertEqual([r["evidence"][0] for r in pn["rows"]], ["schedules.json#t2", "schedules.json#t1"])
        self.assertTrue(any("w:" in u for u in pn["unknown"]))
        self.assertTrue(any("bad:" in u for u in pn["unknown"]))
        self.assertTrue(any("보장 아님" in u for u in pn["unknown"]))

    def test_freshness_uses_data_time_not_read_time(self):
        self.ledger(at=NOW - timedelta(hours=100))
        pn = self.build(stages_path=self.w("g.json", GSTAGES))["panels"]["freshness"]
        led = next(r for r in pn["rows"] if r["input"] == "ledger")
        self.assertEqual(led["at"], iso(NOW - timedelta(hours=100)))
        self.assertTrue(led["stale"])
        self.assertIsNone(next(r for r in pn["rows"] if r["input"] == "orders")["at"])
        self.assertIn("모름", next(r for r in pn["rows"] if r["input"] == "orders")["text"])

    def test_future_times_are_not_trusted(self):
        self.ledger(at=NOW + timedelta(days=3))
        led = next(r for r in self.build()["panels"]["freshness"]["rows"] if r["input"] == "ledger")
        self.assertIsNone(led["at"])

    def test_fresh_running_job_is_shown_not_empty(self):
        self.ledger(extra=[ledger.attempt_entry("T1", "A1", "RUNNING", "ai-hq#1", SHA, at=iso(NOW - timedelta(minutes=10)))])
        pn = self.build(orders_path=self.orders([]))["panels"]["now"]
        self.assertEqual(pn["status"], "ok")
        self.assertIn("RUNNING", pn["rows"][0]["text"])
        self.assertNotIn("고아", pn["rows"][0]["text"])

    def test_partial_input_failure_is_unknown_not_zero(self):
        self.ledger()  # 기록판은 정상·승인 대기 0, 지시·관문 입력은 없음
        pn = self.build()["panels"]
        self.assertEqual(pn["now"]["status"], "UNKNOWN")
        self.assertEqual(pn["blocked"]["status"], "UNKNOWN")

    def test_progress_pct_matches_shown_basis_and_skips_empty_phases(self):
        road = self.d / "r.md"
        road.write_text(ROAD.replace("## 가상B\n- 목표: 항목 없음", "### 2. 빈 단계\n## 가상B\n- 목표: 항목 없음"), encoding="utf-8")
        a = self.build(units_path=self._yaml(UNITS), roadmap_path=road)["panels"]["progress"]["rows"][0]
        self.assertEqual((a["pct"], a["flat_pct"]), (33, 33))
        self.assertIn("전체 33%", a["basis"])

    def test_unit_without_roadmap_section_is_listed_unknown(self):
        y = self._yaml("version: 1\nunits:\n  - {id: solo, name: 혼자, type: hq, parent: null, status: active, repos: []}\n")
        pn = self.build(units_path=y, roadmap_path=self._road())["panels"]["progress"]
        self.assertTrue(any("solo" in u and "UNKNOWN" in u for u in pn["unknown"]))

    def test_future_or_bad_order_time_is_suspect(self):
        rows = [{"id": "o20261209235500aaaa", "at": iso(NOW + timedelta(days=30)), "status": "처리 중", "text": "미래", "answer": "", "source": "Claude"}]
        pn = self.build(orders_path=self.orders(rows))["panels"]["now"]
        self.assertTrue(any("의심" in r["text"] for r in pn["rows"]))

    def test_risk_register_time_not_trusted(self):
        r = self.d / "reg.md"
        r.write_text(REG, encoding="utf-8")
        led = next(x for x in self.build(risk_path=r)["panels"]["freshness"]["rows"] if x["input"] == "risk_register")
        self.assertIsNone(led["at"])

    def test_metrics_six_indicators_separate_and_workload_unknown(self):
        self.ledger(at=NOW - timedelta(hours=100))
        pn = self.build(units_path=self._yaml(UNITS), roadmap_path=self._road(), stages_path=self.w("g.json", GSTAGES), orders_path=self.orders([]))["panels"]["metrics"]
        ids = [r["id"] for r in pn["rows"]]
        self.assertEqual(ids, ["checklist", "stage_state", "real_verified", "blocked_unverified", "waiting_user", "last_data", "workload_progress"])
        by = {r["id"]: r for r in pn["rows"]}
        self.assertEqual(by["real_verified"]["value"], [0, 3])  # 합성 PASS 는 실제 검증률에 안 들어감
        self.assertIn("합성 PASS 관문 2개", by["real_verified"]["text"])
        self.assertIn("UNKNOWN", by["workload_progress"]["text"])
        self.assertIn("완성도·작업량 아님", by["checklist"]["text"])
        self.assertIn("'없음'이라는 뜻은 아님", by["waiting_user"]["text"])  # 기록판이 낡으면 0건을 '없음'으로 읽지 않게
        self.assertTrue(all(r["evidence"] for r in pn["rows"]))

    def test_metrics_real_needs_pass_without_fail_and_readable_evidence(self):
        def gs(gates):
            return self.w("gx.json", {"stages": [], "gates": gates})
        mixed = [{"id": "A", "kind": "blocker", "status": "open", "evidence": [{"level": "real", "result": "PASS"}, {"level": "real", "result": "FAIL"}]},
                 {"id": "B", "kind": "blocker", "status": "open", "evidence": [{"level": "real", "result": "PASS"}]}]
        r = next(x for x in self.build(stages_path=gs(mixed))["panels"]["metrics"]["rows"] if x["id"] == "real_verified")
        self.assertEqual(r["value"], [1, 2])  # FAIL 이 남은 관문은 안 셈
        self.assertIn("gates.py 미적용", r["text"])  # 기록 형식 기준임을 밝힘
        for bad in ([], [{"id": "C", "evidence": ["문자열"]}]):
            r = next(x for x in self.build(stages_path=gs(bad))["panels"]["metrics"]["rows"] if x["id"] == "real_verified")
            self.assertIsNone(r["value"])
            self.assertIn("UNKNOWN", r["text"])

    def test_metrics_old_approval_needed_order_still_counted(self):
        rows = [{"id": "o20261101000000aaaa", "at": "2026-11-01T00:00:00Z", "status": "승인 필요", "text": "오래된", "answer": "", "source": "Claude"}]
        r = next(x for x in self.build(orders_path=self.orders(rows))["panels"]["metrics"]["rows"] if x["id"] == "waiting_user")
        self.assertIn("지시 승인 필요 1건", r["text"])

    def test_metrics_checklist_keeps_counts_when_pct_none(self):
        pn = {"progress": {"status": "ok", "rows": [{"project": "P", "pct": None, "done": 2, "total": 4}, {"project": "Q", "pct": None, "text": "x"}]}}
        r = brief.panel_metrics(NOW, pn, None, {"status": "missing"}, None, {"status": "missing"}, {"status": "missing"}, [], None, {}, {})["rows"][0]
        self.assertIn("P 2/4", r["text"])
        self.assertIn("항목 없음 1곳", r["text"])

    def test_metrics_missing_inputs_say_unknown(self):
        pn = self.build()["panels"]["metrics"]
        txt = " ".join(r["text"] for r in pn["rows"])
        for k in ("① 체크리스트 완료율: UNKNOWN", "② 개발 단계 상태: UNKNOWN", "③ 실제 운영 검증률: UNKNOWN"):
            self.assertIn(k, txt)

    def test_broken_input_does_not_kill_other_panels(self):
        b = self.build(stages_path=self.w("g.json", {"gates": "x", "stages": 3}), schedules_path=self.w("s.json", {"tasks": [5, None, {"id": "x", "cron": "bad"}]}))
        self.assertEqual(brief.check_brief(b), [])
        self.assertEqual(b["panels"]["verify"]["status"], "UNKNOWN")


class Write(Base):
    def test_write_roundtrip_and_refuses_bad(self):
        self.ledger()
        b = self.build()
        out = brief.write(b, self.d / "brief.json")
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["items"], b["items"])
        self.assertFalse(list(self.d.glob("*.tmp*")))
        b["items"][0]["evidence"] = []
        with self.assertRaises(ValueError):
            brief.write(b, self.d / "brief2.json")
        self.assertFalse((self.d / "brief2.json").exists())

    def test_main_no_net_show(self):
        import io
        import contextlib
        import orders
        from unittest import mock
        buf = io.StringIO()
        with mock.patch.object(orders, "INBOX", self.d), contextlib.redirect_stdout(buf):
            brief.main(["--no-net"])
        self.assertEqual(json.loads(buf.getvalue())["mode"], "read_only")


class RealFreezeTable(unittest.TestCase):
    def test_real_table_is_readable_by_brief(self):
        """PAR-D 가 만든 실제 registry/freezes.json 을 브리핑이 읽을 수 있다 (표 모양 호환)."""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            led = Path(d) / "l.jsonl"
            ledger.record(ledger.order_entry("T1", MSG, "x", at=iso(NOW - timedelta(hours=1))), led)
            b = brief.build(now=NOW, ledger_path=led, watch_runner=None, usage_path=Path(d) / "n.json", det_hash=lambda: "h" * 16)
        self.assertEqual(brief.check_brief(b), [])
        self.assertEqual(next(i for i in b["inputs"] if i["name"] == "freezes")["status"], "ok")
        self.assertTrue(any("동결 통합표" in x["text"] and x["kind"] == "fact" for x in b["items"]))


if __name__ == "__main__":
    unittest.main()


class ReconcileStatus(Base):
    """12-10 R2 브리핑: 조회 상태·완전성·마지막 성공·누락/복구/미복구·실패 사유, 조회 못 하면 0건으로 안 보임."""

    def state(self, rc):
        p = self.ledger()
        (self.d / ledger.SYNC_STATE).write_text(json.dumps({"reconcile": rc}), encoding="utf-8")
        return p

    def all_text(self, b):
        return " | ".join(x["text"] for x in b["items"])

    def test_no_state_is_unknown_not_zero(self):
        self.ledger()
        b = self.build()
        self.assertIn("원문 대조(reconcile) 상태 없음", " | ".join(self.texts(b, "unverified")))
        self.assertEqual(brief.check_brief(b), [])

    def test_full_success_shows_all_counts_without_stale(self):
        ok = iso(NOW - timedelta(hours=2))
        self.state({"status": "OK", "at": ok, "since": "2026-12-09T00:00:00Z", "complete": True, "checked": 7, "missing": 3,
                    "recovered": 2, "unrecovered": 1, "skipped": 1, "last_success_at": ok})
        b = self.build()
        t = " | ".join(self.texts(b, "fact"))
        for frag in ("전체 조회", "7건 조회", "누락 발견 3건", "복구 2건", "미복구 1건", "마지막 성공"):
            self.assertIn(frag, t)
        self.assertFalse(any("전체 조회 성공이 없음" in x for x in self.texts(b, "estimate")))

    def test_partial_is_lower_bound_estimate(self):
        ok = iso(NOW - timedelta(hours=2))
        self.state({"status": "PARTIAL", "at": ok, "since": "s", "complete": False, "checked": 1, "missing": 0, "recovered": 0,
                    "unrecovered": 0, "skipped": 0, "last_success_at": None})
        b = self.build()
        self.assertTrue(any("하한" in x for x in self.texts(b, "estimate")))
        self.assertTrue(any("전체 조회 성공이 없음" in x for x in self.texts(b, "estimate")))  # 성공 기록이 없어 13h 경고

    def test_not_run_and_stale_success(self):
        old = iso(NOW - timedelta(hours=20))
        self.state({"status": "NOT_RUN", "at": iso(NOW), "error": "조회 도구 오류", "last_success_at": old})
        b = self.build()
        self.assertIn("NOT_RUN", " | ".join(self.texts(b, "unverified")))
        self.assertIn("조회 도구 오류", " | ".join(self.texts(b, "unverified")))
        self.assertTrue(any("13시간 넘게" in x for x in self.texts(b, "estimate")))

    def test_garbage_state_does_not_crash_and_future_success_not_trusted(self):
        self.ledger()
        (self.d / ledger.SYNC_STATE).write_text(json.dumps({"reconcile": "망가짐"}), encoding="utf-8")
        b = self.build()
        self.assertIn("형식 오류", " | ".join(self.texts(b, "unverified")))
        self.state({"status": "OK", "at": iso(NOW), "since": "s", "complete": True, "checked": 1, "missing": 0, "recovered": 0,
                    "unrecovered": 0, "skipped": 0, "last_success_at": iso(NOW + timedelta(days=3))})
        b = self.build()
        self.assertTrue(any("13시간 넘게" in x for x in self.texts(b, "estimate")))


class Autonomy(Base):
    """자율 운영 칸 (12-11): 그림자 회차 기록을 읽기만. 없음·낡음은 UNKNOWN·의심 표시, 0 이나 정상으로 적지 않음."""

    def shadow(self, rows, raw=()):
        p = self.d / "shadow.jsonl"
        p.write_text("".join(json.dumps(r) + "\n" for r in rows) + "".join(x + "\n" for x in raw), encoding="utf-8")
        return p

    def row(self, h_ago, rnd, attempt=2, executed=False, picked=None, missing=("security(연결 안 됨)",)):
        return {"at": iso(NOW - timedelta(hours=h_ago)), "attempt": attempt, "round": rnd, "mode": "shadow",
                "executed": executed, "picked": picked if picked is not None else [], "missing": list(missing)}

    def panel(self, **kw):
        b = self.build(**kw)
        self.assertEqual(brief.check_brief(b), [])
        return b["panels"]["autonomy"]

    def test_missing_file_is_unknown(self):
        p = self.panel()
        self.assertEqual(p["status"], "UNKNOWN")
        self.assertEqual(p["rows"], [])

    def test_empty_file_is_unknown_not_zero(self):
        p = self.panel(shadow_path=self.shadow([]))
        self.assertEqual(p["status"], "UNKNOWN")

    def test_normal_rounds_and_picked_reason(self):
        pk = [{"id": "lamps:repo-x", "layer": 2, "score": 300, "gate": "auto", "starving": True}]
        p = self.panel(shadow_path=self.shadow([self.row(20, "a"), self.row(14, "b"), self.row(2, "c", picked=pk)]))
        texts = [r["text"] for r in p["rows"]]
        self.assertEqual(p["status"], "ok")
        self.assertIn("지난 24시간 회차 3/3", texts)
        self.assertTrue(any("lamps:repo-x" in t and "감지기 'lamps'" in t and "기아 방지" in t for t in texts))
        self.assertTrue(any("security" in t for t in texts))
        self.assertFalse(p["rows"][0]["late"])
        self.assertFalse(any(r["kind"] == "alarm" for r in p["rows"]))

    def test_late_round_flagged(self):
        p = self.panel(shadow_path=self.shadow([self.row(30, "a")]))
        self.assertEqual(p["status"], "UNKNOWN")
        self.assertEqual(p["rows"], [])
        self.assertIn("회차 빠짐 의심", p["why"])

    def test_executed_in_shadow_raises_alarm(self):
        p = self.panel(shadow_path=self.shadow([self.row(3, "a", executed=True)]))
        self.assertTrue(any(r["kind"] == "alarm" for r in p["rows"]))

    def test_missing_executed_field_is_alarm_not_ok(self):
        r = self.row(3, "a")
        del r["executed"]
        p = self.panel(shadow_path=self.shadow([r]))
        self.assertTrue(any(x["kind"] == "alarm" for x in p["rows"]))

    def test_other_attempt_not_counted(self):
        p = self.panel(shadow_path=self.shadow([self.row(2, "old", attempt=1)]))
        self.assertEqual(p["status"], "UNKNOWN")

    def test_bad_and_future_lines_skipped_and_counted(self):
        fut = self.row(0, "f")
        fut["at"] = iso(NOW + timedelta(hours=3))
        p = self.panel(shadow_path=self.shadow([self.row(2, "a"), fut], raw=["{not json"]))
        self.assertEqual(p["status"], "ok")
        self.assertTrue(any("모양이 틀린 줄 2개" in u for u in p["unknown"]))
        self.assertIn("지난 24시간 회차 1/3", [r["text"] for r in p["rows"]])

    def test_no_picked_says_zero_not_invented(self):
        p = self.panel(shadow_path=self.shadow([self.row(2, "a", picked=[])]))
        self.assertTrue(any("0건" in r["text"] and "억지로" in r["text"] for r in p["rows"]))

    def test_odd_shapes_never_crash(self):
        r = self.row(2, "a", picked=["x", {"id": 5}, None])
        r["mode"] = 7
        r["missing"] = "notalist"
        p = self.panel(shadow_path=self.shadow([r]))
        self.assertEqual(p["status"], "ok")

    def test_night_gap_is_not_late(self):
        p = self.panel(shadow_path=self.shadow([self.row(12, "night")]))
        self.assertFalse(p["rows"][0]["late"])
        self.assertEqual(p["status"], "ok")

    def test_round_jitter_not_double_counted(self):
        rows = [self.row(24 - 1 / 60, "y21"), self.row(18, "a"), self.row(12, "b"), self.row(0.01, "c")]
        p = self.panel(shadow_path=self.shadow(rows))
        self.assertIn("지난 24시간 회차 3/3", [r["text"] for r in p["rows"]])

    def test_non_utf8_file_does_not_kill_brief(self):
        p = self.d / "bin.jsonl"
        p.write_bytes(b"\xff\xfe\x00garbage\n")
        self.assertEqual(self.panel(shadow_path=p)["status"], "UNKNOWN")

    def test_deeply_nested_line_skipped(self):
        p = self.shadow([self.row(2, "a")], raw=["[" * 100000 + "]" * 100000])
        pn = self.panel(shadow_path=p)
        self.assertEqual(pn["status"], "ok")
        self.assertTrue(any("모양이 틀린 줄 1개" in u for u in pn["unknown"]))
