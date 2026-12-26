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
from hq_core import connect, router  # noqa: E402
from test_hq_c2_gates import FP, NEVER, REAL, gate  # noqa: E402

ENVS = {"c3-exit": {"fingerprint": FP}}
BASE = {"criteria_version": "v1", "effective_at": "2026-12-26T00:00:00Z", "blames": list(connect.BLAMES), "backoff_window_s": 21600,
        "backoff_base_s": 60, "backoff_cap_s": 3600, "escalate_after": 4, "evidence_ttl_hours": 720}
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
        self.assertEqual(BASE["backoff_base_s"] * 1000, router.COOLDOWN_MS)
        for k in ("backoff_window_s", "backoff_cap_s", "backoff_base_s", "escalate_after"):
            self.assertEqual(b[k], BASE[k])
        self.assertEqual(b["blames"], list(connect.BLAMES))

    def test_evidence(self):
        a, a2, b = run("a"), run("a2", 1), run("b", 1, runner="gh")
        self.assertEqual(st("c3_evidence", [a]), "NOT_RUN")
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, evidence_from="a")]), "NOT_RUN")      # 1 < 2
        self.assertEqual(st("c3_evidence", [a, a2, b, run("c", 2, evidence_from="a"), run("d", 3, evidence_from="a2")]), "PASS")
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, evidence_from="a"), run("d", 3, evidence_from="a")]), "FAIL")   # 한 원본 두 번
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, runner="gh", evidence_from="a")]), "FAIL")    # 묶음 다름
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, evidence_from="zz")]), "FAIL")
        self.assertEqual(st("c3_evidence", [a, b, run("a", 2)]), "FAIL")                                    # id 중복
        self.assertEqual(st("c3_evidence", [a, run("x", 1, ok=False, runner="gh"), run("c", 2, runner="gh", evidence_from="x")]), "FAIL")
        self.assertEqual(st("c3_evidence", [run("A", 0, evidence_from="A"), b]), "FAIL")                    # 자기 자신
        self.assertEqual(st("c3_evidence", [run("a", 5), b, run("c", 2, evidence_from="a")]), "FAIL")       # 원본이 더 늦음
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, ok=0)]), "FAIL")                              # ok 가 참거짓 아님
        self.assertEqual(st("c3_evidence", [a, a2, b, run("c", 2, evidence_from="a"), run("d", 3, evidence_from=0)]), "FAIL")   # 0/빈 값을 '미사용'으로 넘기지 않음
        none_b = dict(kind=None, model=None, runner=None, size=None, limit=None)
        self.assertEqual(st("c3_evidence", [run("a", **none_b), run("b", 1, **none_b), run("c", 2, evidence_from="a", **none_b)]), "FAIL")
    def test_blame(self):
        f = lambda i, m=0, **kw: run(i, m, ok=False, **kw)
        self.assertEqual(st("c3_blame", [run("a")]), "NOT_RUN")
        self.assertEqual(st("c3_blame", [f("a", blame="UNKNOWN", isolated_dept=False)]), "NOT_RUN")     # 1 < 2
        self.assertEqual(st("c3_blame", [f("a", blame="UNKNOWN", isolated_dept=False), f("b", blame="TASK", isolated_dept=False)]), "PASS")
        self.assertEqual(st("c3_blame", [f("a", blame="UNKNOWN", isolated_dept=True), f("b", blame="TASK")]), "FAIL")
        self.assertEqual(st("c3_blame", [f("a", blame="UNKNOWN"), f("b", blame="TASK")]), "FAIL")      # 격리 여부 미기록 = 통과 아님
        self.assertEqual(st("c3_blame", [f("a", blame="DEPT", isolated_dept=False), f("b", blame="TASK")]), "FAIL")
        self.assertEqual(st("c3_blame", [f("a"), f("b", blame="TASK")]), "FAIL")
        dup = f("a", blame="UNKNOWN", isolated_dept=False)
        self.assertEqual(st("c3_blame", [dup, dict(dup), dict(dup)]), "FAIL")                           # 같은 행 복제로 건수 못 채움
        self.assertEqual(st("c3_blame", [f("a", blame="TASK", isolated_dept=False), f("b", blame="TASK", isolated_dept=False), run("c", ok=0)]), "FAIL")
        self.assertEqual(st("c3_blame", [f("a", blame="TASK", isolated_dept=False), None, f("b", blame="TASK", isolated_dept=False)]), "FAIL")   # 이상한 행을 버리지 않음
        self.assertEqual(st("c3_blame", [f("a", blame="EXECUTOR"), f("b", blame="TASK", isolated_dept=False)]), "FAIL")                   # EXECUTOR 도 격리 여부 기록 필요
        self.assertEqual(st("c3_blame", [f("a", blame="TASK", isolated_dept=False), f("b", blame="TASK", isolated_dept=False), run("c", 2, blame="RESOURCE")]), "FAIL")   # 성공 기록에 귀책
    def test_backoff(self):
        e = lambda n, c, m, a=None: dict(reopen=n, cooldown_s=c, at=D % m, resource="inject-det", audit=["circuit_escalate"] if (a if a is not None else n >= 4) else [])
        ok = [e(1, 60, 0), e(2, 120, 1), e(3, 240, 2), e(4, 480, 3)]
        self.assertEqual(st("c3_backoff", ok), "PASS")
        self.assertEqual(st("c3_backoff", []), "NOT_RUN")
        self.assertEqual(st("c3_backoff", ok[:3]), "NOT_RUN")
        self.assertEqual(st("c3_backoff", [e(1, 1, 0), e(2, 2, 1), e(3, 3, 2), e(4, 4, 3)]), "FAIL")      # 쿨다운이 60×2^k 가 아님
        self.assertEqual(st("c3_backoff", [e(1, 60, 0), e(2, 120, 1), e(3, 999999, 2), e(4, 3600, 3)]), "FAIL")
        self.assertEqual(st("c3_backoff", [e(1, 60, 0), e(2, 60, 1)]), "FAIL")
        self.assertEqual(st("c3_backoff", ok[:3] + [e(4, 480, 3, False)]), "FAIL")                          # 4번째 감사 없음
        self.assertEqual(st("c3_backoff", [e(1, 60, 0, True)] + ok[1:]), "FAIL")                            # 일찍 발생
        seven = [e(1, 60, 0), e(2, 120, 1), e(3, 240, 2), e(4, 480, 3), e(5, 960, 4), e(6, 1920, 5), e(7, 3600, 6), e(8, 3600, 7)]
        self.assertEqual(st("c3_backoff", seven), "PASS")                                                   # 상한 도달·유지
        self.assertEqual(st("c3_backoff", seven[:4] + [e(5, 960, 4, False)]), "FAIL")                      # 5번째 이후에도 감사 필요
        far = ok[:3] + [dict(e(4, 480, 3), at="2026-12-29T09:00:00Z")]
        self.assertEqual(st("c3_backoff", far), "NOT_RUN")                                                   # 6시간 창 밖
        self.assertEqual(st("c3_backoff", [e(1, 60, 0), e(3, 240, 1)]), "FAIL")                              # 번호 건너뜀
        self.assertEqual(st("c3_backoff", [dict(ok[0], reopen=True)] + ok[1:]), "FAIL")                     # True 는 1 이 아님
        self.assertEqual(st("c3_backoff", ok[:3] + [dict(ok[3], audit="circuit_escalate")]), "FAIL")       # 문자열 audit
        self.assertEqual(st("c3_backoff", [e(1, 60, 3), e(2, 120, 2), e(3, 240, 1), e(4, 480, 0)]), "FAIL")   # 시각이 거꾸로
        edge = [dict(e(1, 60, 0), at="2026-12-29T01:00:00Z"), dict(e(2, 120, 1), at="2026-12-29T01:10:00Z"), dict(e(3, 240, 2), at="2026-12-29T01:20:00Z"),
                dict(e(4, 480, 3), at="2026-12-29T07:00:00Z")]
        self.assertEqual(st("c3_backoff", edge), "NOT_RUN")                                                  # 정확히 6시간 = 창 밖(connect 는 엄격 부등호)
        other = dict(e(1, 60, 50), resource="inject-other")
        self.assertEqual(st("c3_backoff", ok + [other]), "PASS")                                             # 다른 자원은 따로 센다
        self.assertEqual(st("c3_backoff", ok + [dict(other, cooldown_s=120)]), "FAIL")
        self.assertEqual(st("c3_backoff", [{k: v for k, v in x.items() if k != "resource"} for x in ok]), "FAIL")   # 자원 이름 필수
    def test_time(self):
        b = dict(id="i1", billing_period="2027-01", cash_at="2027-02-01T00:00:00Z", reserved_at="2027-01-30T00:00:00Z", used_at="2027-01-31T00:00:00Z", settled_at="2027-02-01T00:00:00Z")
        ok = dict(b, reconciled=True, reconciled_note="월말 사용분이 다음 달에 정산됨")
        self.assertEqual(st("c3_time", []), "NOT_RUN")
        self.assertEqual(st("c3_time", [b]), "FAIL")
        self.assertEqual(st("c3_time", [dict(b, reconciled=True)]), "FAIL")                                  # 대조 내용 없음
        self.assertEqual(st("c3_time", [ok]), "PASS")
        self.assertEqual(st("c3_time", [ok, dict(ok, id="i2", reconciled="yes")]), "FAIL")                 # True 만 인정
        self.assertEqual(st("c3_time", [dict(b, id="s", cash_at="2027-01-31T00:00:00Z", settled_at="2027-01-31T00:00:00Z")]), "NOT_RUN")
        self.assertEqual(st("c3_time", [dict(ok, cash_at="")]), "FAIL")
        self.assertEqual(st("c3_time", [dict(ok, reserved_at="aaaaaaa", used_at="bbbbbbb", settled_at="ccccccc", cash_at="ddddddd")]), "FAIL")   # 시각 형식 강제
        self.assertEqual(st("c3_time", [dict(ok, billing_period="x")]), "FAIL")
        self.assertEqual(st("c3_time", [ok, dict(ok)]), "FAIL")                                              # 같은 청구서 복제
        self.assertEqual(st("c3_time", [ok], p=dict(P, n_time=2)), "NOT_RUN")
        self.assertEqual(st("c3_time", [dict(ok, reconciled_note="  ")]), "FAIL")
        self.assertEqual(st("c3_time", [dict(ok, reserved_at="2027-02-01T00:00:00Z", cash_at="2027-01-30T00:00:00Z")]), "FAIL")   # 시각 순서
    def test_no_params_never_passes(self):
        rows = [run("a"), run("a2", 1), run("b", 1, runner="gh"), run("c", 2, evidence_from="a"), run("d", 3, evidence_from="a2")]
        for bad in (None, {}, dict(P, n_evidence=0), dict(P, n_evidence=True), dict(P, decided_at="2026-12-29T02:00:00Z"), dict(P, decided_at="1999-01-01T00:00:00Z"), {k: v for k, v in P.items() if k != "decided_at"}):
            checks, s = ep.evaluate("c3_evidence", facts("c3_evidence", rows), bad, BASE)
            self.assertEqual(s, "FAIL")
            self.assertEqual(checks[1]["result"], "FAIL")

    def test_rows_before_effective_date_not_counted(self):
        rows = [run("a"), run("a2", 1), run("b", 1, runner="gh"), run("c", 2, evidence_from="a", at="2026-12-25T01:00:00Z"), run("d", 3, evidence_from="a2")]
        checks, _ = ep.evaluate("c3_evidence", facts("c3_evidence", rows), dict(P, decided_at="2026-12-26T01:00:00Z"), BASE)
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
        b = dict(id="i1", billing_period="2027-01", cash_at="2027-02-01T00:00:00Z", reserved_at="2027-01-30T00:00:00Z", used_at="2027-01-31T00:00:00Z",
                 settled_at="2027-02-01T00:00:00Z", reconciled=True, reconciled_note="대조함")
        e = lambda n, c, m, a=(): dict(reopen=n, cooldown_s=c, at=D % m, resource="inject-det", audit=list(a))
        cases = {"c3_evidence": [run("a"), run("a2", 1), run("b", 1, runner="gh"), run("c", 2, evidence_from="a"), run("d", 3, evidence_from="a2")],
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


import datetime as _dt  # noqa: E402
import test_hq_blame as tb  # noqa: E402
import test_hq_connect as tc  # noqa: E402
from test_hq_connect import HubBase, MEDIA  # noqa: E402
from test_hq_router import AI  # noqa: E402


class RealHub(HubBase):
    """실제 hq_core Hub 가 만든 재개방·쿨다운·감사 기록에서 사실 행을 뽑아 이 도구의 규칙이 정상 데이터를 통과시키는지 대조한다(합성 Hub, 외부 접속 0)."""
    run_job = tb.Blame.run_job
    strikes = tb.Blame.strikes
    view = tc.FailureIsolation.view

    def open_until(self):
        return self.q.db.execute("SELECT open_until FROM resource_health WHERE resource='sub'").fetchone()[0]

    def iso(self, ms):
        return (_dt.datetime(2026, 12, 29, tzinfo=_dt.timezone.utc) + _dt.timedelta(milliseconds=ms - self.base)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_real_hub_reopens_pass_the_backoff_rule(self):
        self.base = self.c.wall
        rows = []
        for i in range(connect.FAULT_LIMIT):
            self.run_job("media", "m%d" % i, MEDIA, "fail")
        rows.append((self.c.wall, self.open_until() - self.c.wall))
        for i in range(6):
            self.wait(self.open_until() - self.c.wall + 1_000)
            who, unit = (AI, "securities") if i % 2 else (MEDIA, "media")
            self.run_job(unit, "p%d" % i, who, "fail")
            rows.append((self.c.wall, self.open_until() - self.c.wall))
        esc_at = {a for (a,) in self.q.db.execute("SELECT at FROM audit WHERE op='circuit_escalate'")}
        circ = [a for (a,) in self.q.db.execute("SELECT at FROM audit WHERE op='circuit' ORDER BY id")]
        self.assertEqual(len(circ), len(rows))
        out = [dict(reopen=n, at=self.iso(at), cooldown_s=cd // 1000, resource="sub",
                    audit=["circuit_escalate"] if circ[n - 1] in esc_at else []) for n, ((at, cd), _) in enumerate(zip(rows, circ), 1)]
        checks, status = ep.evaluate("c3_backoff", facts("c3_backoff", out), P, dict(BASE, effective_at="2026-12-26T00:00:00Z"))
        self.assertEqual(status, "PASS", (checks, out))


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
