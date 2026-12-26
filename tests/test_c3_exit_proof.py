"""C3 종료 4관문 증거 도구 (tools/c3_exit_proof.py) + gates.py 연결: 규칙 판정·기준 고정·원자료 재계산·서명 분리. 합성 자료만."""
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))
import c3_exit_proof as ep  # noqa: E402
import gates  # noqa: E402
from hq_core import connect  # noqa: E402
from test_hq_c2_gates import FP, NEVER, REAL, gate  # noqa: E402

ENVS = {"c3-exit": {"fingerprint": FP}}
BASE = {"criteria_version": "v1", "effective_at": "2026-12-28T00:00:00Z", "blames": list(connect.BLAMES), "backoff_window_s": 21600,
        "backoff_cap_s": 3600, "escalate_after": 4, "evidence_ttl_hours": 720}
P = {"n_evidence": 2, "n_blame": 2, "n_time": 1, "decided_at": "2026-12-27T12:00:00Z"}   # 시험 값(실제 값 아님)
D = "2026-12-29T01:%02d:00Z"


def run(i, m=0, ok=True, **kw):
    d = dict(id=i, at=D % m, kind="replay", model="det", runner="a1", size=10, limit=30, ok=ok)
    d.update(kw)
    return d


def facts(kind, rows):
    return {"contract": "hq.c3.exit.facts.v1", "kind": kind, "env_fingerprint": FP, "rows": rows}


def st(kind, rows, p=P, base=BASE):
    return ep.evaluate(kind, facts(kind, rows), p, base)[1]


class Rules(unittest.TestCase):
    def test_constants_match_hub(self):
        self.assertEqual(BASE["backoff_window_s"] * 1000, connect.BACKOFF_WINDOW_MS)
        self.assertEqual(BASE["backoff_cap_s"] * 1000, connect.BACKOFF_MAX_MS)
        self.assertEqual(BASE["escalate_after"], connect.ESCALATE_AFTER)
        b = json.loads((ROOT / "registry" / "c3_exit_baseline.json").read_text(encoding="utf-8"))
        for k in ("backoff_window_s", "backoff_cap_s", "escalate_after"):
            self.assertEqual(b[k], BASE[k])
        self.assertEqual(b["blames"], list(connect.BLAMES))

    def test_evidence(self):
        a, b = run("a"), run("b", 1, runner="gh")
        self.assertEqual(st("c3_evidence", [a]), "NOT_RUN")
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, evidence_from="a")]), "NOT_RUN")      # 1 < 2
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, evidence_from="a"), run("d", 3, evidence_from="a")]), "PASS")
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, runner="gh", evidence_from="a")]), "FAIL")    # 묶음 다름
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, evidence_from="zz")]), "FAIL")
        self.assertEqual(st("c3_evidence", [a, b, run("a", 2)]), "FAIL")                                    # id 중복
        self.assertEqual(st("c3_evidence", [a, run("x", 1, ok=False, runner="gh"), run("c", 2, runner="gh", evidence_from="x")]), "FAIL")

    def test_blame(self):
        f = lambda i, **kw: run(i, ok=False, **kw)
        self.assertEqual(st("c3_blame", [run("a")]), "NOT_RUN")
        self.assertEqual(st("c3_blame", [f("a", blame="UNKNOWN", isolated_dept=False)]), "NOT_RUN")     # 1 < 2
        self.assertEqual(st("c3_blame", [f("a", blame="UNKNOWN", isolated_dept=False), f("b", blame="TASK", isolated_dept=False)]), "PASS")
        self.assertEqual(st("c3_blame", [f("a", blame="UNKNOWN", isolated_dept=True), f("b", blame="TASK")]), "FAIL")
        self.assertEqual(st("c3_blame", [f("a", blame="UNKNOWN"), f("b", blame="TASK")]), "FAIL")      # 격리 여부 미기록 = 통과 아님
        self.assertEqual(st("c3_blame", [f("a", blame="DEPT", isolated_dept=False), f("b", blame="TASK")]), "FAIL")
        self.assertEqual(st("c3_blame", [f("a"), f("b", blame="TASK")]), "FAIL")

    def test_backoff(self):
        e = lambda n, c, m, a=(): dict(reopen=n, cooldown_s=c, at=D % m, audit=list(a))
        ok = [e(1, 60, 0), e(2, 120, 1), e(3, 240, 2), e(4, 480, 3, ["circuit_escalate"])]
        self.assertEqual(st("c3_backoff", ok), "PASS")
        self.assertEqual(st("c3_backoff", []), "NOT_RUN")
        self.assertEqual(st("c3_backoff", ok[:3]), "NOT_RUN")
        self.assertEqual(st("c3_backoff", [e(1, 60, 0), e(2, 60, 1)]), "FAIL")
        self.assertEqual(st("c3_backoff", ok[:3] + [e(4, 480, 3)]), "FAIL")                                  # 4번째 감사 없음
        self.assertEqual(st("c3_backoff", [e(1, 60, 0, ["circuit_escalate"])] + ok[1:]), "FAIL")           # 일찍 발생
        capped = [e(1, 60, 0), e(2, 3600, 1), e(3, 3600, 2), e(4, 3600, 3, ["circuit_escalate"])]
        self.assertEqual(st("c3_backoff", capped), "PASS")                                                   # 상한에서는 같아도 됨
        self.assertEqual(st("c3_backoff", [e(1, 60, 0), e(2, 3600, 1), e(3, 120, 2), e(4, 480, 3, ["circuit_escalate"])]), "FAIL")
        far = ok[:3] + [dict(e(4, 480, 3, ["circuit_escalate"]), at="2026-12-29T09:00:00Z")]
        self.assertEqual(st("c3_backoff", far), "NOT_RUN")                                                   # 6시간 창 밖
        self.assertEqual(st("c3_backoff", [e(1, 60, 0), e(3, 240, 1)]), "FAIL")                              # 번호 건너뜀

    def test_time(self):
        b = dict(billing_period="2027-01", cash_at="2027-02-01", reserved_at="2027-01-30", used_at="2027-01-31", settled_at="2027-02-01")
        self.assertEqual(st("c3_time", []), "NOT_RUN")
        self.assertEqual(st("c3_time", [b]), "FAIL")
        self.assertEqual(st("c3_time", [dict(b, reconciled=True)]), "PASS")
        self.assertEqual(st("c3_time", [dict(b, reconciled=True), dict(b, reconciled="yes")]), "FAIL")      # True 만 인정
        self.assertEqual(st("c3_time", [dict(b, cash_at="2027-01-31", settled_at="2027-01-31")]), "NOT_RUN")
        self.assertEqual(st("c3_time", [dict(b, cash_at="")]), "FAIL")
        self.assertEqual(st("c3_time", [dict(b, reconciled=True)], p=dict(P, n_time=2)), "NOT_RUN")

    def test_no_params_never_passes(self):
        rows = [run("a"), run("b", 1, runner="gh"), run("c", 2, evidence_from="a"), run("d", 3, evidence_from="a")]
        for bad in (None, {}, dict(P, n_evidence=0), dict(P, n_evidence=True), dict(P, decided_at="2026-12-29T02:00:00Z"), {k: v for k, v in P.items() if k != "decided_at"}):
            checks, s = ep.evaluate("c3_evidence", facts("c3_evidence", rows), bad, BASE)
            self.assertEqual(s, "FAIL")
            self.assertEqual(checks[1]["result"], "FAIL")

    def test_rows_before_effective_date_not_counted(self):
        rows = [run("a"), run("b", 1, runner="gh"), run("c", 2, evidence_from="a", at="2026-12-27T01:00:00Z"), run("d", 3, evidence_from="a")]
        checks, _ = ep.evaluate("c3_evidence", facts("c3_evidence", rows), dict(P, decided_at="2026-12-26T00:00:00Z"), BASE)
        self.assertEqual(checks[0]["result"], "FAIL")

    def test_bad_shapes_are_fail_not_exceptions(self):
        for rows in ([{"at": "x"}], [{}], [None]):
            for k in ("c3_evidence", "c3_blame", "c3_backoff", "c3_time"):
                ep.evaluate(k, facts(k, rows), P, BASE)
        self.assertEqual(ep.evaluate("c3_blame", None, P, BASE)[1] in ("FAIL", "NOT_RUN"), True)


class Gate(unittest.TestCase):
    def setUp(self):
        self.inbox = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.inbox, True)
        self.attest = mock.Mock(return_value=True)
        for p in (mock.patch.object(gates, "INBOX", self.inbox), mock.patch.object(gates, "TOOL_SHA_AT", lambda c, t="c2_host": t),
                  mock.patch.object(gates, "ATTEST_CHECK", self.attest),
                  mock.patch.object(gates, "EXIT_BASELINE_AT", lambda c: (BASE, "b" * 64))):
            p.start()
            self.addCleanup(p.stop)

    def made(self, kind="c3_blame", rows=None, tamper=None, tamper_facts=None, params=P, gid="G-P5-BLAME"):
        rows = rows if rows is not None else [run("a", ok=False, blame="UNKNOWN", isolated_dept=False), run("b", 1, ok=False, blame="TASK", isolated_dept=False)]
        raw = json.dumps(facts(kind, rows)).encode()
        with mock.patch.object(ep, "load_baseline", lambda c: (BASE, "b" * 64)):
            body, _ = ep.collect(kind, raw, params, REAL["commit"], stem="x")
        body["tool_sha"] = "c3_exit_proof"
        if tamper_facts:
            raw = json.dumps(tamper_facts(facts(kind, rows))).encode()
        (self.inbox / "x.facts.json").write_bytes(raw)
        if tamper:
            tamper(body)
        (self.inbox / "x.json").write_text(json.dumps(body))
        rec = dict(REAL, env="c3-exit@" + FP, covers=[], basis="ai-hq-inbox:x.json#" + hashlib.sha256((self.inbox / "x.json").read_bytes()).hexdigest())
        return gate(checks=[], ev=[rec], accepts={kind: []}, req=["C3.exit/real"]) | {"require": [kind], "id": gid}

    def met(self, g):
        return gates.gate_view(g, NEVER, ENVS)["met"]["real"]

    def test_signed_result_closes_gate(self):
        self.assertTrue(self.met(self.made()))

    def test_every_kind_end_to_end(self):
        b = dict(billing_period="2027-01", cash_at="2027-02-01", reserved_at="2027-01-30", used_at="2027-01-31", settled_at="2027-02-01", reconciled=True)
        e = lambda n, c, m, a=(): dict(reopen=n, cooldown_s=c, at=D % m, audit=list(a))
        cases = {"c3_evidence": [run("a"), run("b", 1, runner="gh"), run("c", 2, evidence_from="a"), run("d", 3, evidence_from="a")],
                 "c3_backoff": [e(1, 60, 0), e(2, 120, 1), e(3, 240, 2), e(4, 480, 3, ["circuit_escalate"])], "c3_time": [b]}
        for k, rows in cases.items():
            self.assertTrue(self.met(self.made(kind=k, rows=rows)), k)

    def test_no_signature_no_pass(self):
        self.attest.return_value = False
        self.assertFalse(self.met(self.made()))

    def test_handmade_without_provenance_or_tampering_never_counts(self):
        self.assertFalse(self.met(self.made(tamper=lambda b: b.pop("provenance"))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b["provenance"].update(facts_sha256="0" * 64))))
        self.assertFalse(self.met(self.made(tamper_facts=lambda f: f["rows"].pop())))                # 원자료만 바뀜 → 해시 불일치
        self.assertFalse(self.met(self.made(tamper=lambda b: b["checks"][2].update(result="FAIL"))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b["provenance"].update(baseline_sha256="c" * 64))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b.update(criteria_version="v2"))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b.update(fingerprint="e" * 64))))

    def test_changed_params_must_still_be_consistent(self):
        # 결과에 적힌 params 를 바꿔 FAIL 자료를 PASS 로 만들 수 없다: 판정기는 적힌 params 로 다시 계산해 checks 와 비교한다
        weak = self.made(rows=[run("a", ok=False, blame="UNKNOWN", isolated_dept=False)], params=dict(P, n_blame=1))
        self.assertTrue(self.met(weak))                       # 정직하게 N=1 로 만든 결과는 N=1 로 통과(대표가 정한 값이 결과에 남는다)
        late = self.made(params=dict(P, decided_at="2026-12-29T03:00:00Z"))       # 자료 뒤에 정한 기준 → 결과가 FAIL
        self.assertFalse(self.met(late))

    def test_wrong_kind_for_gate_or_tool(self):
        g = self.made()
        g["accepts"] = {"c3_evidence": []}; g["require"] = ["c3_evidence"]
        self.assertFalse(self.met(g))                         # 이 관문이 안 받는 종류
        self.assertFalse(self.met(self.made(tamper=lambda b: b.update(tool="c2_host"))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b.update(tool_sha="0" * 64))))        # 다른 도구 파일이 만든 결과

    def test_registry_wires_the_four_gates(self):
        d = json.loads((ROOT / "registry" / "stages.json").read_text(encoding="utf-8"))
        want = {"G-P5-EVIDENCE": "c3_evidence", "G-P5-BLAME": "c3_blame", "G-P5-BACKOFF": "c3_backoff", "G-P6-TIME": "c3_time"}
        for g in d["gates"]:
            if g["id"] in want:
                self.assertEqual(g["accepts"], {want[g["id"]]: []})
                self.assertEqual(g["require"], [want[g["id"]]])
        self.assertEqual(ep.KINDS, {v: k for k, v in want.items()})


class Cli(unittest.TestCase):
    def test_not_run_makes_no_file_and_never_overwrites(self):
        t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, t, True)
        (t / "f.json").write_text(json.dumps(facts("c3_blame", [run("a")])))
        (t / "p.json").write_text(json.dumps(P))
        argv = ["collect", "--kind", "blame", "--facts", str(t / "f.json"), "--params", str(t / "p.json"), "--commit", "x" * 40, "--out", str(t / "out.json")]
        with mock.patch.object(ep, "load_baseline", lambda c: (BASE, "b" * 64)):
            self.assertEqual(ep.main(argv), 3)
            self.assertFalse((t / "out.json").exists())
            (t / "f.json").write_text(json.dumps(facts("c3_blame", [run("a", ok=False, blame="TASK", isolated_dept=False), run("b", 1, ok=False, blame="UNKNOWN", isolated_dept=False)])))
            self.assertEqual(ep.main(argv), 0)
            self.assertTrue((t / "out.json").exists() and (t / "out.facts.json").exists())
            with self.assertRaises(SystemExit):
                ep.main(argv)


if __name__ == "__main__":
    unittest.main()
