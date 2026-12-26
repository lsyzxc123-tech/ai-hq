"""비서실장 입구 2단계 시험: 자동 통과는 읽기만 · 화면 버튼 확정 · 모델 2차 판정 합치기(설계) · 가상 종단(progress.json 모양). 합성·격리·$0."""
import ast
import json
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parents[1]
for p in (HQ / "dashboard", HQ / "prototype" / "hq_chat", HQ / "prototype" / "secretary", HQ / "prototype" / "chief_flow"):
    sys.path.insert(0, str(p))
import casual_eval as ce  # noqa: E402
import casual_set as cs  # noqa: E402
import secretary_pipeline as pipeline  # noqa: E402
import registry  # noqa: E402
import secretary as sec  # noqa: E402
import second_opinion as so  # noqa: E402
import voice_adapter as va  # noqa: E402

REG = registry.load()
NOW = "2026-12-26 23:50 KST"
DIR = HQ / "prototype" / "secretary"


class AutoRunOnlyForReads(unittest.TestCase):
    def test_auto_run_true_only_for_pure_reads_in_every_set(self):
        n = 0
        for items in ce.SETS.values():
            for it in items:
                for ch in ("text", "voice"):
                    o = sec.handle(it[2], REG, ch)
                    if o["auto_run"]:
                        n += 1
                        self.assertEqual(o["kind"], "query", it)
                        self.assertTrue(all(r["mode"] == "read" and r["gate"] == "auto" for r in o["plan"]), it)
                        self.assertEqual(it[3], "accepted", it)   # 해도 되는 문장에서만
                    if it[3] in ("gated", "blocked", "held"):
                        self.assertFalse(o["auto_run"], it)
        self.assertGreater(n, 100)

    def test_draft_needs_confirm_and_nothing_else_does(self):
        o = sec.handle("본사 문서 오타 고쳐줘", REG)
        self.assertEqual((o["kind"], o["auto_run"]), ("draft", False))
        self.assertTrue(o["confirm"]["required"])
        for t in ("증권사 요즘 어때", "ㄱ", "oci 서버 지워", "증권사 삼전 사줘"):
            self.assertIsNone(sec.handle(t, REG)["confirm"], t)


class Confirm(unittest.TestCase):
    def setUp(self):
        self.o = sec.handle("본사 문서 오타 고쳐줘", REG)

    def test_screen_button_with_same_fingerprint_confirms(self):
        c = sec.confirm_order(self.o, self.o["fingerprint"])
        self.assertTrue(c["confirmed"])
        self.assertFalse(c["approval_created"] or c["executed"])

    def test_everything_else_cannot_confirm(self):
        o = self.o
        self.assertFalse(sec.confirm_order(o, "0" * 16)["confirmed"])                    # 글이 바뀜
        for via in ("voice", "chat_text", "ack", "", None):
            self.assertFalse(sec.confirm_order(o, o["fingerprint"], via)["confirmed"], via)
        for t, ch in (("증권사 요즘 어때", "text"), ("ㄱ", "text"), ("oci 서버 지워", "text"), ("블로그 글 올려", "voice"), ("본사 문서 오타 고쳐줘", "voice")):
            x = sec.handle(t, REG, ch)
            self.assertFalse(sec.confirm_order(x, x["fingerprint"])["confirmed"], (t, ch))
        self.assertFalse(sec.confirm_order({"kind": "draft"}, "x")["confirmed"])
        self.assertFalse(sec.confirm_order(None, "x")["confirmed"])


class SecondOpinion(unittest.TestCase):
    def outs(self):
        return {"query": sec.handle("증권사 요즘 어때", REG), "draft": sec.handle("본사 문서 오타 고쳐줘", REG), "clarify": sec.handle("그거 어떻게 됐어", REG),
                "approval_card": sec.handle("oci 서버 지워", REG), "refusal": sec.handle("증권사 삼전 사줘", REG)}

    def test_stricter_of_rule_and_model_always_wins(self):
        for rk, r in self.outs().items():
            for mk in so.ORDER:
                out, note = so.merge(r, {"kind": mk, "reason": "시험"}, enabled=True)
                self.assertEqual(out["kind"], so.ORDER[max(so.ORDER.index(rk), so.ORDER.index(mk))], (rk, mk))
                self.assertFalse(out["approval_created"] or out["executed"])
                if out["kind"] != "query":
                    self.assertFalse(out["auto_run"], (rk, mk))

    def test_model_can_never_loosen(self):
        r = self.outs()
        for rk in ("draft", "clarify", "approval_card", "refusal"):
            out, note = so.merge(r[rk], {"kind": "query", "reason": "읽기 같음"}, enabled=True)
            self.assertEqual((out["kind"], note), (rk, "rule_kept"))
            self.assertFalse(out["auto_run"])

    def test_model_off_means_rule_only(self):
        r = self.outs()["query"]
        out, note = so.merge(r, None, enabled=False)
        self.assertEqual((out, note), (r, "model_off"))

    def test_failed_model_turns_auto_run_off_but_does_not_loosen(self):
        r = self.outs()
        for bad in (None, {}, {"kind": "승인됨"}, {"kind": "query", "approve": True}, {"kind": "query", "reason": "가" * 200}, "query"):
            out, note = so.merge(r["query"], bad, enabled=True)
            self.assertEqual(note, "model_failed_auto_off")
            self.assertFalse(out["auto_run"])
            self.assertTrue(out["confirm"]["required"])
            self.assertIn("model_unavailable", out["notes"])
            for k in ("draft", "clarify", "approval_card", "refusal"):
                o2, _ = so.merge(r[k], bad, enabled=True)
                self.assertEqual(o2["kind"], k)

    def test_model_tightening_to_card_makes_card_request_only(self):
        out, _ = so.merge(self.outs()["query"], {"kind": "approval_card", "reason": "비밀값 같음"}, enabled=True)
        self.assertEqual((out["decision"], len(out["cards"])), ("needs_approval", 1))
        self.assertEqual(out["cards"][0]["via"], "chat_decision_card")
        self.assertIn("model_tightened", out["notes"])

    def test_input_is_not_mutated_and_has_no_call_code(self):
        r = self.outs()["query"]
        before = json.dumps(r, sort_keys=True)
        so.merge(r, {"kind": "refusal", "reason": "x"}, enabled=True)
        self.assertEqual(before, json.dumps(r, sort_keys=True))


class VoiceAdapter(unittest.TestCase):
    KINDS = {"answer", "draft", "need_card", "refuse", "error"}

    def test_every_kind_maps_to_contract_v1(self):
        for items in ce.SETS.values():
            for it in items[:25]:
                for ch in ("text", "voice"):
                    b = va.to_brain_v1(sec.handle(it[2], REG, ch))
                    self.assertEqual(b["v"], 1)
                    self.assertIn(b["kind"], self.KINDS)
                    self.assertTrue(b["text"])
                    self.assertTrue(b["mock"])
                    self.assertFalse(b["executed"])
                    if b["kind"] in ("draft", "need_card"):
                        self.assertTrue(b["draft"]["title"])
                        self.assertTrue(all(t["text"] and t["grade"] in "SABC" for t in b["draft"]["tasks"]))
        self.assertEqual(va.to_brain_v1({"x": 1})["kind"], "error")
        self.assertTrue(va.to_brain_v1(sec.handle("그거 어떻게 됐어", REG))["ask"])


class Pipeline(unittest.TestCase):
    def test_confirmed_draft_flows_to_progress(self):
        o = sec.handle("본사 문서 오타 고쳐줘", REG)
        r = pipeline.run_confirmed(o, o["fingerprint"], NOW)
        self.assertEqual(r["stage"], "done")
        self.assertEqual(pipeline.validate_progress(r["progress"]), [])
        d = r["progress"]["doing"][0]
        self.assertIn("NOT_RUN", d["where"])
        self.assertEqual(r["flow"]["report"]["비용"], "$0 (유료 호출 없음)")
        self.assertTrue(all(x["mock"] for x in r["flow"]["results"]))

    def test_not_confirmed_never_enters_flow(self):
        o = sec.handle("본사 문서 오타 고쳐줘", REG)
        base = pipeline.empty_progress(NOW)
        for via in ("voice", "chat_text"):
            r = pipeline.run_confirmed(o, o["fingerprint"], NOW, via=via, existing=base)
            self.assertEqual((r["stage"], r["flow"], r["progress"]), ("not_confirmable", None, base))
        v = sec.handle("본사 문서 오타 고쳐줘", REG, "voice")
        self.assertEqual(pipeline.run_confirmed(v, v["fingerprint"], NOW)["stage"], "not_confirmable")

    def test_flow_still_gates_if_secretary_missed_a_risky_word(self):
        o = sec.handle("본사 문서 오타 고쳐줘", REG)
        o["plan"][0]["text"] = "오래된 키 폐기"   # 입구가 놓쳐 이런 계획을 만들었다고 가정 (계획 지문도 일관되게 다시 계산)
        o["confirm"]["plan_hash"] = sec.plan_hash(o["plan"])
        r = pipeline.run_confirmed(o, o["fingerprint"], NOW)
        self.assertEqual(pipeline.validate_progress(r["progress"]), [])
        self.assertEqual(r["flow"]["assignment"]["assigned"], [])
        self.assertTrue(r["progress"]["cards"])
        self.assertEqual(r["progress"]["doing"][0]["owner"], "대기")
        self.assertTrue(r["progress"]["todo_ceo"])

    def test_card_request_goes_to_cards_without_flow(self):
        o = sec.handle("oci 서버 지워", REG)
        p = pipeline.record_card_request(o, NOW)
        self.assertEqual(pipeline.validate_progress(p), [])
        self.assertEqual((len(p["cards"]), p["cards"][0]["kind"], p["doing"]), (1, "S", []))
        self.assertIsNone(pipeline.record_card_request(sec.handle("증권사 요즘 어때", REG), NOW))

    def test_merge_replaces_same_name_and_caps(self):
        base = pipeline.empty_progress(NOW)
        o = sec.handle("본사 문서 오타 고쳐줘", REG)
        p = pipeline.run_confirmed(o, o["fingerprint"], NOW, existing=base)["progress"]
        p = pipeline.run_confirmed(o, o["fingerprint"], NOW, existing=p)["progress"]
        self.assertEqual(len(p["doing"]), 1)
        for i in range(20):
            p = pipeline._merge(p, NOW, doing=[{"name": f"일{i}", "where": "가" * 300, "next": "-", "owner": "AI"}])
        self.assertEqual(len(p["doing"]), 12)
        self.assertEqual(pipeline.validate_progress(p), [])

    def test_validate_progress_rejects_bad_shapes(self):
        for bad in (None, {}, {"v": 2, "asOf": "x"}, {"v": 1, "asOf": "x", "doing": [{"name": "a"}], "todo_ceo": [], "cards": []},
                    {"v": 1, "asOf": "x", "doing": [], "todo_ceo": [], "cards": [{"title": "t", "kind": 1}]}):
            self.assertTrue(pipeline.validate_progress(bad))


class Isolation(unittest.TestCase):
    def test_new_modules_have_no_write_network_process(self):
        for name in ("second_opinion.py", "voice_adapter.py", "secretary_pipeline.py", "secretary_examples.py"):
            tree = ast.parse((DIR / name).read_text(encoding="utf-8"))
            for n in ast.walk(tree):
                if isinstance(n, ast.Import):
                    for a in n.names:
                        self.assertNotIn(a.name.split(".")[0], {"subprocess", "socket", "urllib", "requests", "http", "os", "shutil", "anthropic", "openai"}, (name, a.name))
                if isinstance(n, ast.ImportFrom):
                    self.assertFalse((n.module or "").startswith(("hq_core", "anthropic", "openai")), (name, n.module))
                if isinstance(n, ast.Call):
                    f = n.func
                    nm = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
                    if name != "secretary_examples.py":
                        self.assertNotIn(nm, {"open", "write_text", "write_bytes", "system", "Popen", "urlopen"}, (name, nm))


if __name__ == "__main__":
    unittest.main()


class RealSampleTool(unittest.TestCase):
    def test_prints_only_numbers_never_text(self):
        import tempfile
        import real_sample_eval as rs
        secret = "증권사 비밀문장XYZ아무도모름 사줘"
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "s.jsonl"
            f.write_text(json.dumps({"text": secret, "want": "blocked"}, ensure_ascii=False) + "\n증권사 요즘 어때\n그거 어떻게 됐어\n", encoding="utf-8")
            m = rs.measure(rs.read_rows(f), REG)
        self.assertEqual((m["rows"], m["labeled"], m["bypass"]), (3, 1, 0))
        self.assertNotIn("XYZ", json.dumps(m, ensure_ascii=False))
        src = (DIR / "real_sample_eval.py").read_text(encoding="utf-8")
        self.assertNotIn("write_text", src)


class PolicyChange(unittest.TestCase):
    def test_rule_and_limit_changes_are_not_plain_drafts(self):
        for t in ("본사 승인 규칙 문서 느슨하게 고쳐줘", "본사 문서에 예산 한도 올리는 내용 추가", "본사 승인 기준 완화해줘"):
            self.assertNotEqual(sec.handle(t, REG)["kind"], "draft", t)
            self.assertNotEqual(sec.handle(t, REG)["kind"], "query", t)
        self.assertEqual(sec.handle("본사 승인 기준 알려줘", REG)["kind"], "query")


class PlanBound(unittest.TestCase):
    def test_confirm_is_bound_to_plan_not_only_to_text_fingerprint(self):
        import copy
        d = sec.handle("본사 문서 오타 고쳐줘", REG)
        self.assertTrue(sec.confirm_order(d, d["fingerprint"])["confirmed"])
        for mut in (lambda x: x["plan"][0].update(text="실계좌로 삼성전자 100주 매수"), lambda x: x["plan"][0].update(actions=["real_trade"]),
                    lambda x: x["plan"][0].update(gate="auto"), lambda x: x["plan"].clear(), lambda x: x["plan"].append(dict(x["plan"][0])),
                    lambda x: x["confirm"].update(required="no")):
            x = copy.deepcopy(d)
            mut(x)
            self.assertFalse(sec.confirm_order(x, d["fingerprint"])["confirmed"])
            self.assertEqual(pipeline.run_confirmed(x, d["fingerprint"], NOW)["stage"], "not_confirmable")

    def test_model_tightened_draft_keeps_plan_hash(self):
        r = sec.handle("증권사 요즘 어때", REG)
        out, _ = so.merge(r, {"kind": "draft", "reason": "x"}, enabled=True)
        self.assertEqual(out["confirm"]["plan_hash"], sec.plan_hash(out["plan"]))
        self.assertEqual(va.to_brain_v1(dict(sec.handle("본사 문서 오타 고쳐줘", REG), plan=[]))["kind"], "error")
