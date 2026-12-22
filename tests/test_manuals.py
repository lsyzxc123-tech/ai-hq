"""매뉴얼 증명 칸(prototype/followup/manuals.py) 합성 시험. 가짜 조회 함수만. gh·보관함·네트워크 접속 0.
python -m unittest tests.test_manuals
"""
import hashlib
import json
import sys
import unittest
from datetime import date
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "followup"))
import manuals as mn  # noqa: E402
import promises as pm  # noqa: E402

TODAY = date(2026, 12, 22)
SHA = "a" * 40


def fetch(merged=True, exists=True, ci=True, files=None):
    files = files or {}
    return {"merged": lambda r, n: merged, "exists": lambda r, p: exists, "ci": lambda r, s: ci,
            "read": lambda r, p: files.get((r, p), False)}


def proof_item(manual, params, only=None, due="2026-12-20"):
    pr = {"kind": "manual_proof", "manual": manual, "params": params}
    if only:
        pr["only"] = only
    return {"id": "x-" + manual[:8], "what": "w", "due": due, "probe": pr}


def fact(manual, params, only=None, **kw):
    return mn.proof_fact(manual, params, only, fetch(**kw))


class Registry(unittest.TestCase):
    def test_all_five_manuals_have_three_layers(self):
        self.assertEqual(mn.check_all(), [])
        ids = {m["id"] for m in mn.load_registry()["manuals"]}
        self.assertEqual(ids, {"order-sweep", "s3-pc-guide", "pr-close", "gpt-review-request", "night-allocation"})
        for i in ids:
            b = mn.get_block(i)
            self.assertTrue(b["process"] and b["tools"] and b["proofs"], i)

    def test_ledger_with_proof_items_valid(self):
        doc = json.loads(pm.LEDGER.read_text(encoding="utf-8"))
        self.assertEqual(pm.check(doc), [])
        self.assertTrue(any(i["probe"]["kind"] == "manual_proof" for i in doc["items"]))

    def test_block_checks_catch_breakage(self):
        text = "# t\n## 순서\n"
        good = {"manual": "x-abc", "process": "## 순서", "tools": ["tools/c2_host.py"],
                "proofs": [{"id": "p-one", "kind": "file_exists", "what": "w", "repo": "r", "path": "a/b"}]}
        self.assertEqual(mn.check_block(good, text), [])
        for patch, n in (({"process": "## 없는 제목"}, 1), ({"tools": []}, 1), ({"tools": ["tools/없음.py"]}, 1),
                         ({"tools": ["../etc/passwd"]}, 1), ({"proofs": []}, 1)):
            self.assertEqual(len(mn.check_block(dict(good, **patch), text)), n, patch)
        bad = dict(good, proofs=[{"id": "p-one", "kind": "guess", "what": "w"},
                                 {"id": "p-two", "kind": "file_exists", "what": "w", "repo": "r", "path": "../x"},
                                 {"id": "p-two", "kind": "jsonl_has", "what": "w", "repo": "r", "path": "a", "match": []}])
        self.assertGreaterEqual(len(mn.check_block(bad, text)), 4)

    def test_missing_doc_or_block_reported(self):
        reg = {"manuals": [{"id": "no-doc", "doc": "docs/없음.md"}, {"id": "no-block", "doc": "docs/manuals/PR_CLOSE.md"}]}
        out = mn.check_all(registry=reg)
        self.assertEqual(len(out), 2)
        self.assertEqual(mn.check_all(registry={"manuals": []}), ["manuals 목록 없음"])

    def test_block_with_bad_json_or_duplicate(self):
        self.assertIn("JSON", mn.read_block("```proof\n{깨짐\n```", "a-bc")[1])
        two = '```proof\n{"manual":"a-bc"}\n```\n```proof\n{"manual":"a-bc"}\n```'
        self.assertIn("둘 이상", mn.read_block(two, "a-bc")[1])


class Params(unittest.TestCase):
    def test_missing_and_malformed_params(self):
        self.assertTrue(mn.check_params("pr-close", {"repo": "ai-hq"}))
        self.assertTrue(mn.check_params("pr-close", {"repo": "ai-hq", "pr": "7", "sha": SHA}))        # pr 는 정수
        self.assertTrue(mn.check_params("pr-close", {"repo": "ai-hq", "pr": 7, "sha": "XYZ"}))        # sha 모양
        self.assertTrue(mn.check_params("pr-close", {"repo": "a b; rm", "pr": 7, "sha": SHA}))        # 셸 글자
        self.assertTrue(mn.check_params("pr-close", {"repo": "../x", "pr": 7, "sha": SHA}))
        self.assertEqual(mn.check_params("pr-close", {"repo": "ai-hq", "pr": 7, "sha": SHA}), [])
        self.assertTrue(mn.check_params("nope-xx", {}))

    def test_only_limits_required_params(self):
        self.assertEqual(mn.check_params("pr-close", {"repo": "ai-hq", "pr": 7}, only=["merged"]), [])
        self.assertTrue(mn.check_params("pr-close", {"repo": "ai-hq", "pr": 7}, only=["없는-증거"]))
        self.assertTrue(mn.check_params("pr-close", {"repo": "ai-hq", "pr": 7}, only=[]))

    def test_unknown_manual_or_bad_params_gives_unknown_not_pass(self):
        self.assertIsNone(fact("nope-xx", {}))
        self.assertIsNone(fact("pr-close", {"repo": "ai-hq"}))


class Verdicts(unittest.TestCase):
    P = {"repo": "ai-hq", "pr": 437, "sha": SHA}

    def verdict(self, item, **kw):
        t = pm.table({"items": [item]}, TODAY, merged=lambda r, n: kw.get("merged", True),
                     exists=lambda r, p: kw.get("exists", True), ci=lambda r, s: kw.get("ci", True),
                     read=lambda r, p: kw.get("files", {}).get((r, p), False))
        return t["rows"][0]["verdict"]

    def test_pr_close_pass_needs_both(self):
        it = proof_item("pr-close", self.P)
        self.assertEqual(self.verdict(it), "PASS")
        self.assertEqual(self.verdict(it, ci=False), "OVERDUE")          # CI 아직 없음 + 기한 지남
        self.assertEqual(self.verdict(it, merged=False), "OVERDUE")      # 머지 증거 없이 CI 만 초록은 PASS 아님
        self.assertEqual(self.verdict(proof_item("pr-close", self.P, due="2026-12-25"), merged=False), "WAIT")

    def test_contrary_evidence_fails_even_before_due(self):
        early = proof_item("pr-close", self.P, due="2026-12-30")
        self.assertEqual(self.verdict(early, ci="BAD"), "FAIL")
        self.assertEqual(self.verdict(early, ci="BAD", merged=False), "FAIL")

    def test_lookup_failure_is_unknown(self):
        it = proof_item("pr-close", self.P)
        self.assertEqual(self.verdict(it, ci=None, merged=True), "UNKNOWN")

    def test_only_subset_passes_alone(self):
        it = proof_item("pr-close", {"repo": "ai-hq", "pr": 437}, only=["merged"])
        self.assertEqual(self.verdict(it, ci="BAD"), "PASS")

    def test_closed_row_skips_probe(self):
        it = proof_item("pr-close", self.P)
        it["closed"] = {"verdict": "PASS", "at": "2026-12-21", "evidence": "docs/x.md"}
        self.assertEqual(self.verdict(it, merged=False), "PASS")


class ProofKinds(unittest.TestCase):
    def test_order_sweep_last_line_status(self):
        rows = [{"id": "o1", "status": "처리 중"}, {"id": "o2", "status": "완료"}, {"id": "o1", "status": "완료"}]
        raw = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows).encode("utf-8") + "\n{깨짐\n".encode("utf-8")
        files = {("ai-hq-inbox", "orders.jsonl"): raw}
        P = {"order": "o1", "status": "완료"}
        self.assertTrue(fact("order-sweep", P, ["order-closed"], files=files))
        self.assertEqual(fact("order-sweep", {"order": "o1", "status": "막힘"}, ["order-closed"], files=files), "BAD")
        self.assertFalse(fact("order-sweep", {"order": "o9", "status": "완료"}, ["order-closed"], files=files))
        self.assertIsNone(mn.proof_fact("order-sweep", P, ["order-closed"], dict(fetch(), read=lambda r, p: None)))

    def test_jsonl_has_any_line(self):
        files = {("ai-hq-inbox", "reports_seen.jsonl"): json.dumps({"path": "reports/r.md"}).encode() + b"\n"}
        self.assertTrue(fact("order-sweep", {"report": "reports/r.md"}, ["report-marked"], files=files))
        self.assertFalse(fact("order-sweep", {"report": "reports/z.md"}, ["report-marked"], files=files))

    def test_s3_result_pass_fail_notrun(self):
        P = {"result_path": "c2/s3a.result.json"}
        key = ("ai-hq-inbox", "c2/s3a.result.json")
        for body, want in (({"result": "PASS"}, True), ({"result": "FAIL"}, "BAD"), ({"result": "NOT_RUN"}, False), ({"x": 1}, "BAD")):
            self.assertEqual(fact("s3-pc-guide", P, ["step-result"], files={key: json.dumps(body).encode()}), want, body)
        self.assertEqual(fact("s3-pc-guide", P, ["step-result"], files={key: b"not json"}), "BAD")
        self.assertFalse(fact("s3-pc-guide", P, ["step-result"]))     # 파일 없음 = 아직

    def test_sha_pin_match_and_mismatch(self):
        body = b"script body"
        key = ("ai-hq", "tools/c2_host.py")
        ok = hashlib.sha256(body).hexdigest()
        self.assertTrue(fact("s3-pc-guide", {"c2_sha256": ok}, ["host-script-pin"], files={key: body}))
        self.assertEqual(fact("s3-pc-guide", {"c2_sha256": "0" * 64}, ["host-script-pin"], files={key: body}), "BAD")
        self.assertTrue(mn.check_params("s3-pc-guide", {"c2_sha256": "abc"}, ["host-script-pin"]))

    def test_gpt_request_reply_chain(self):
        P = {"request": "a.md", "reply": "b.md"}
        seen = ("ai-hq-inbox", "reports_seen.jsonl")
        marked = json.dumps({"path": "reports/b.md"}).encode()
        self.assertTrue(fact("gpt-review-request", P, files={seen: marked}))
        self.assertFalse(fact("gpt-review-request", P, exists=False, files={seen: marked}))
        self.assertFalse(fact("gpt-review-request", P))                # 수집 기록 없음

    def test_night_allocation_all_three(self):
        P = {"spec": "s.md", "repo": "ai-hq", "pr": 1, "sha": SHA}
        self.assertTrue(fact("night-allocation", P))
        self.assertEqual(fact("night-allocation", P, ci="BAD"), "BAD")
        self.assertFalse(fact("night-allocation", P, exists=False))

    def test_ci_runs_judgement(self):
        runs = lambda *c: json.dumps({"check_runs": [{"status": s, "conclusion": k} for s, k in c]})
        orig = pm.subprocess.run

        class R:
            def __init__(self, out, rc=0):
                self.stdout, self.returncode = out, rc
        try:
            for body, want in ((runs(("completed", "success"), ("completed", "success")), True),
                               (runs(("completed", "success"), ("completed", "failure")), "BAD"),
                               (runs(("completed", "success"), ("in_progress", None)), False),
                               (runs(), False), ("not json", None)):
                pm.subprocess.run = lambda *a, _b=body, **k: R(_b)
                self.assertEqual(pm.gh_ci("ai-hq", SHA), want, body)
            pm.subprocess.run = lambda *a, **k: R("", 1)
            self.assertIsNone(pm.gh_ci("ai-hq", SHA))
        finally:
            pm.subprocess.run = orig

    def test_file_read_stays_inside_repo(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "r").mkdir()
            (Path(d) / "r" / "a.txt").write_bytes(b"hi")
            (Path(d) / "secret.txt").write_bytes(b"no")
            self.assertEqual(pm.file_read("r", "a.txt", root=d), b"hi")
            self.assertIs(pm.file_read("r", "없음.txt", root=d), False)
            self.assertIsNone(pm.file_read("r", "../secret.txt", root=d))
            self.assertIsNone(pm.file_read("저장소-없음", "a", root=d))


class Isolation(unittest.TestCase):
    def test_module_is_read_only_and_not_wired(self):
        src = (HQ / "prototype" / "followup" / "manuals.py").read_text(encoding="utf-8")
        for word in ("write_text", "open(", ".unlink", "subprocess", "push", "POST"):
            self.assertNotIn(word, src, word)
        for f in list((HQ / ".github" / "workflows").glob("*.yml")) + list((HQ / "dashboard").glob("*.py")):
            if f.name == "brief.py":     # 브리핑 지표 칸이 읽기만 한다 (대표 12-22 승인)
                continue
            self.assertNotIn("manuals", f.read_text(encoding="utf-8"), f.name)

    def test_proof_sections_do_not_name_frozen_files_as_targets(self):
        """증명 칸 도구·경로에 동결 파일이 들어가지 않는다."""
        for m in mn.load_registry()["manuals"]:
            b = mn.get_block(m["id"])
            names = json.dumps(b, ensure_ascii=False)
            self.assertNotIn("agenda.py", names)
            self.assertNotIn("discover.py", names)


if __name__ == "__main__":
    unittest.main()
