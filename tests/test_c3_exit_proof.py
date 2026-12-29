"""C3 종료 4관문 증거 도구 (tools/c3_exit_proof.py) + gates.py 연결: 규칙 판정·기준 고정·원자료 재계산·서명 분리. 합성 자료만."""
import datetime
import hashlib
import itertools
import json
import shutil
import subprocess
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
        "backoff_base_s": 60, "backoff_cap_s": 3600, "escalate_after": 4, "evidence_ttl_hours": 720, "blame_window_s": 600, "fault_limit": 3,
        "evidence_sides": ["securities", "pta"]}
EPOCH = int(datetime.datetime(2026, 12, 29, 1, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)   # 시험 자료 기준 시각(ms)
D = "2026-12-29T01:%02d:00Z"
_P0 = {"n_evidence": 2, "n_blame": 2, "n_time": 1, "decided_at": "2026-12-27T12:00:00Z"}   # 시험 값(실제 값 아님)


def inj_line(lid="D-T-INJ", at="2026-12-27T00:00:00Z", lo=EPOCH - 10**6, hi=EPOCH + 10**9, resources=("sub", "inject-det", "inject-other"), **kw):
    d = {"id": lid, "at": at, "actor": "사용자(이성윤), 결정 카드 선택", "source_msg": "cmsg_test", "kind": "c3_exit_injection",
         "from_ms": lo, "to_ms": hi, "resources": list(resources)}
    d.update(kw)
    return json.dumps(d).encode()


def with_decision(body, lid="D-T-1", at=None, inj=None):
    """건수 기준 params 를 대표 결정 원장 줄(시험용)에 묶는다 + 주입 훈련 승인 줄. -> (params, ledger 함수)"""
    line = json.dumps({"id": lid, "at": at or body["decided_at"], "actor": "사용자(이성윤), 결정 카드 선택", "source_msg": "cmsg_test",
                       "c3_exit_params_sha256": hashlib.sha256(ep.canonical(body)).hexdigest()}).encode()
    extra = inj if inj is not None else inj_line()
    lines = {lid: line, json.loads(extra)["id"]: extra}
    return dict(body, decision={"id": lid, "line_sha256": hashlib.sha256(line).hexdigest()}), (lambda i: lines.get(i))


P, LEDGER = with_decision(_P0)
_n = itertools.count(1)


def run(i, m=0, ok=True, **kw):
    d = dict(id=i, at=D % m, kind="replay", model="det", runner="a1", size=10, limit=30, ok=ok, side="securities", audit_id=next(_n))
    d.update(kw)
    d.setdefault("audit_subject", d["side"])
    d.setdefault("audit_sha256", hashlib.sha256(("audit-%s-%s" % (i, d["audit_id"])).encode()).hexdigest())
    return d


def facts(kind, rows, **kw):
    if kind == "c3_blame":                                    # outcome_id 는 연속이어야 하므로 비워 둔 칸은 순서대로 채운다
        rows = [dict(r, outcome_id=i + 1 if r.get("outcome_id") is None else r["outcome_id"],
                     **({"blame_audit_id": 1000 + 10 * i} if r.get("ok") is False and r.get("blame_audit_id") is None else {})) if isinstance(r, dict) else r
                for i, r in enumerate(rows)]
    f = {"contract": ep.CONTRACT, "kind": kind, "env_fingerprint": FP, "rows": rows}
    if kind in ("c3_blame", "c3_backoff"):
        f.update(source="controlled_injection", injection_ref="D-T-INJ")
    f.update(kw)
    return f


def st(kind, rows, p=P, base=BASE, ledger=LEDGER, **kw):
    return ep.evaluate(kind, facts(kind, rows, **kw), p, base, ledger)[1]


def note(kind, rows, p=P, **kw):
    return ep.evaluate(kind, facts(kind, rows, **kw), p, BASE, LEDGER)[0][3]["note"]


# ---- BLAME 행 만들기: unit_outcomes 모양 + 실패 기록 칸
def out(i, ms=0, ok=True, unit="media", resource="sub", worker="w1", **kw):
    d = dict(id=i, outcome_id=None, at_ms=EPOCH + ms, unit=unit, resource=resource, worker=worker, ok=ok)
    if not ok:
        d.update(blame="UNKNOWN", state="failed", reason="failed", worker_lost=False, hq_refused=False, blame_audit_id=None,
                 isolated_dept=False, quarantine_audit_id=None)
    d.update(kw)
    return d


def blame_ok():
    """다른 부서가 같은 자원·실행기에서 성공 → 실패는 TASK(재시도 남음) / UNIT(최종), 처음 실패는 UNKNOWN."""
    return [out("u0", 0, ok=False, unit="media", blame="UNKNOWN"),
            out("s1", 1000, unit="securities"),
            out("t1", 2000, ok=False, unit="media", blame="TASK", state="retry_wait")]


def bk(chain, gap=0, res="inject-det", t0=EPOCH):
    """쿨다운 목록 chain=[60,120,...] → 재개방 행. 다음 재개방은 직전 해제 예정 시각 + gap 에."""
    rows, at, aid = [], t0, 100
    for n, c in enumerate(chain, 1):
        r = dict(reopen=n, resource=res, at_ms=at, until_ms=at + c * 1000, cooldown_s=c, audit_id=aid, escalate_audit_id=None)
        if n >= 4:
            r["escalate_audit_id"] = aid - 1             # 실제 Hub: circuit_escalate 감사가 circuit 감사보다 먼저 쓰임
            r["audit_id"] = aid + 1
            aid += 1
        rows.append(r)
        at += c * 1000 + gap
        aid += 2
    return rows


CHAIN = [60, 120, 240, 480]


def bill(i="i1", **kw):
    d = dict(id=i, billing_period="2027-01", cash_at="2027-02-01T00:00:00Z", reserved_at="2027-01-30T00:00:00Z", used_at="2027-01-31T00:00:00Z",
             settled_at="2027-02-01T00:00:00Z", provider="oci", account_ref="acct-1", invoice_id="inv-" + i, source_sha256=hashlib.sha256(i.encode()).hexdigest(),
             items=[{"month": "2027-01", "cents": 70}, {"month": "2027-02", "cents": 30}], invoice_total_cents=100, reconciled=True)
    d.update(kw)
    return d


def evid_ok():
    a, a2 = run("a", 0), run("a2", 1)
    b = run("b", 1, runner="gh", side="pta")
    return [a, a2, b, run("c", 2, evidence_from="a", side="pta"), run("d", 3, evidence_from="b", side="securities", runner="gh")]


class Rules(unittest.TestCase):
    def test_constants_match_hub(self):
        self.assertEqual(BASE["backoff_window_s"] * 1000, connect.BACKOFF_WINDOW_MS)
        self.assertEqual(BASE["backoff_cap_s"] * 1000, connect.BACKOFF_MAX_MS)
        self.assertEqual(BASE["escalate_after"], connect.ESCALATE_AFTER)
        self.assertEqual(BASE["blame_window_s"] * 1000, connect.BLAME_WINDOW_MS)
        self.assertEqual(BASE["fault_limit"], connect.FAULT_LIMIT)
        b = json.loads((ROOT / "registry" / "c3_exit_baseline.json").read_text(encoding="utf-8"))
        self.assertEqual(BASE["backoff_base_s"] * 1000, router.COOLDOWN_MS)
        for k in ("backoff_window_s", "backoff_cap_s", "backoff_base_s", "escalate_after", "blame_window_s", "fault_limit"):
            self.assertEqual(b[k], BASE[k])
        self.assertEqual(b["blames"], list(connect.BLAMES))

    # ---------- EVIDENCE ----------
    def test_evidence(self):
        self.assertEqual(st("c3_evidence", evid_ok()), "PASS")
        a, b = evid_ok()[0], evid_ok()[2]
        self.assertEqual(st("c3_evidence", [a]), "NOT_RUN")
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, evidence_from="a", side="pta")]), "NOT_RUN")      # 1 < 2
        r = evid_ok()
        self.assertEqual(st("c3_evidence", r[:4] + [run("d", 3, evidence_from="a", side="pta")]), "FAIL")      # 한 원본 두 번
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, runner="gh", evidence_from="a", side="pta")]), "FAIL")    # 묶음 다름
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, evidence_from="zz", side="pta")]), "FAIL")
        self.assertEqual(st("c3_evidence", [a, b, run("a", 2)]), "FAIL")                                    # id 중복
        self.assertEqual(st("c3_evidence", [a, run("x", 1, ok=False, runner="gh", side="pta"), run("c", 2, runner="gh", evidence_from="x")]), "FAIL")
        self.assertEqual(st("c3_evidence", [run("A", 0, evidence_from="A"), b]), "FAIL")                    # 자기 자신
        self.assertEqual(st("c3_evidence", [run("a", 5), b, run("c", 2, evidence_from="a", side="pta")]), "FAIL")   # 원본이 더 늦음
        self.assertEqual(st("c3_evidence", [a, b, run("c", 2, ok=0)]), "FAIL")                              # ok 가 참거짓 아님
        self.assertEqual(st("c3_evidence", r[:4] + [run("d", 3, evidence_from=0, side="pta")]), "FAIL")      # 0/빈 값을 '미사용'으로 넘기지 않음
        none_b = dict(kind=None, model=None, runner=None, size=None, limit=None)
        self.assertEqual(st("c3_evidence", [run("a", **none_b), run("b", 1, **none_b), run("c", 2, evidence_from="a", **none_b)]), "FAIL")

    def test_evidence_gpt_blocker3_unrelated_bundle_and_same_side(self):
        a, a2 = run("a", 0), run("a2", 1)
        c, d = run("c", 2, evidence_from="a", side="pta"), run("d", 3, evidence_from="a2", side="pta")
        unrelated = run("z", 4, runner="other", side="pta")
        self.assertEqual(st("c3_evidence", [a, a2, c, d]), "NOT_RUN")                 # 증거 쌍이 한 묶음뿐
        self.assertEqual(st("c3_evidence", [a, a2, c, d, unrelated]), "NOT_RUN")      # 증거와 무관한 두 번째 묶음 한 행으로는 조건을 못 채움
        self.assertEqual(st("c3_evidence", [a, a2, run("c", 2, evidence_from="a", side="securities"), run("d", 3, evidence_from="a2", side="securities")]), "FAIL")   # 같은 쪽 자기증거
        r = evid_ok()
        for k in ("side", "audit_id"):
            self.assertEqual(st("c3_evidence", [{x: y for x, y in e.items() if x != k} for e in r]), "FAIL", k)
        dup = [dict(e) for e in r]; dup[1]["audit_id"] = dup[0]["audit_id"]
        self.assertEqual(st("c3_evidence", dup), "FAIL")                                # 감사 ID 중복
        late = [dict(e) for e in r]; late[3]["audit_id"] = 0                             # 사용 기록의 감사 ID 가 원본보다 앞
        self.assertEqual(st("c3_evidence", late), "FAIL")

    # ---------- EVIDENCE: side = 같은 실행기 안의 독립 보고 주체 (GPT 2회차 직접 차단) ----------
    def _swap_sides(self, rows, mp):
        return [dict(r, side=mp.get(r["side"], r["side"]), audit_subject=mp.get(r["audit_subject"], r["audit_subject"])) for r in rows]

    def test_evidence_side_must_be_a_registered_subject_gpt_r2(self):
        r = evid_ok()
        self.assertEqual(st("c3_evidence", r), "PASS")
        # GPT 재현: 임의 문자열 made-up-a / made-up-b 는 서로 달라도 독립 출처가 아니다
        fake = self._swap_sides(r, {"securities": "made-up-a", "pta": "made-up-b"})
        self.assertEqual(st("c3_evidence", fake), "FAIL")
        self.assertIn("허용 주체", note("c3_evidence", fake))
        # 한쪽만 모르는 이름이어도 FAIL(원본·사용 어느 쪽이든)
        self.assertEqual(st("c3_evidence", self._swap_sides(r, {"pta": "made-up-b"})), "FAIL")
        self.assertEqual(st("c3_evidence", self._swap_sides(r, {"securities": "made-up-a"})), "FAIL")
        # 별칭·대소문자·옛 이름·공백·빈 값으로는 같은 주체의 두 이름을 '서로 다른 주체'로 만들 수 없다
        for alias in ("Securities", "securities ", "securities-2", "sec", "securities.chart", "", None, 7):
            rows = [dict(x) for x in r]
            rows[3]["side"] = rows[3]["audit_subject"] = alias            # c: 사용 행 (원본 a = securities, 사용 = pta 였던 것)
            self.assertEqual(st("c3_evidence", rows), "FAIL", repr(alias))
        # 별칭 두 개로 짝을 맞춰도(원본 securities, 사용 securities-x) 통과 못 함
        same_family = [dict(x) for x in r]
        same_family[3]["side"] = same_family[3]["audit_subject"] = "securities.chart"
        self.assertEqual(st("c3_evidence", same_family), "FAIL")

    def test_evidence_side_must_match_the_audit_subject_and_hash_gpt_r2(self):
        r = evid_ok()
        wrong = [dict(x) for x in r]; wrong[3]["audit_subject"] = "securities"        # 사용 행은 pta 라고 하는데 감사 줄 주체는 securities
        self.assertEqual(st("c3_evidence", wrong), "FAIL")
        self.assertIn("audit_subject", note("c3_evidence", wrong))
        for k in ("audit_subject", "audit_sha256"):
            self.assertEqual(st("c3_evidence", [{a: b for a, b in x.items() if a != k} if x["id"] == "c" else x for x in r]), "FAIL", k)
        for bad in ("", "xyz", "A" * 64, "a" * 63, 5, None):
            self.assertEqual(st("c3_evidence", [dict(x, audit_sha256=bad) if x["id"] == "c" else x for x in r]), "FAIL", repr(bad))
        dup = [dict(x) for x in r]; dup[1]["audit_sha256"] = dup[0]["audit_sha256"]     # 한 감사 줄을 두 행에 재사용
        self.assertEqual(st("c3_evidence", dup), "FAIL")

    def test_evidence_side_checks_cover_source_rows_and_missing_list_gpt_r2_review(self):
        r = evid_ok()
        src_bad_subject = [dict(x, audit_subject="pta") if x["id"] == "a" else x for x in r]       # 원본 행의 감사 주체가 side 와 다름
        self.assertEqual(st("c3_evidence", src_bad_subject), "FAIL")
        src_fake_side = [dict(x, side="made-up-a", audit_subject="made-up-a") if x["id"] == "a" else x for x in r]   # 원본만 가짜, 사용 행은 합법
        self.assertEqual(st("c3_evidence", src_fake_side), "FAIL")
        no_list = {k: v for k, v in BASE.items() if k != "evidence_sides"}
        self.assertEqual(ep.evaluate("c3_evidence", facts("c3_evidence", r), P, no_list, LEDGER)[1], "FAIL")   # 목록 없으면 닫힘
        for tail in ("\n", " ", "\t"):
            self.assertEqual(st("c3_evidence", [dict(x, audit_sha256=x["audit_sha256"] + tail) if x["id"] == "c" else x for x in r]), "FAIL", repr(tail))

    def test_evidence_side_list_in_baseline_is_validated_and_real(self):
        good = dict(BASE)
        with mock.patch.object(ep, "_git", lambda c, p: json.dumps(good).encode()):
            self.assertEqual(ep.load_baseline("x")[0]["evidence_sides"], ["securities", "pta"])
        bad_lists = [None, [], ["securities"], ["securities", "securities"], ["securities", "Securities"], ["securities", "securities.chart"],
                     ["securities.chart", "securities"], ["securities", "pta "], ["securities", 3], ["securities", ""], "securities,pta"]
        for sides in bad_lists:
            b = dict(BASE, evidence_sides=sides)
            if sides is None: b.pop("evidence_sides")
            with mock.patch.object(ep, "_git", lambda c, p, b=b: json.dumps(b).encode()):
                with self.assertRaises(ValueError, msg=repr(sides)):
                    ep.load_baseline("x")
        # 진짜 기준선 파일: 허용 주체는 명부의 정식 부서 id 이고, 별칭이 아니고, 서로 상하 관계가 아니다
        real = json.loads((ROOT / "registry" / "c3_exit_baseline.json").read_text(encoding="utf-8"))
        with mock.patch.object(ep, "_git", lambda c, p: json.dumps(real).encode()):
            ep.load_baseline("x")
        sys.path.insert(0, str(ROOT / "dashboard"))
        import registry as reg
        ids = {u["id"] for u in reg.units(reg.load())}
        aliases = {a for u in reg.units(reg.load()) for a in (u.get("aliases") or [])}
        for s in real["evidence_sides"]:
            self.assertIn(s, ids, s)
            self.assertNotIn(s, aliases, s)
        self.assertEqual(real["evidence_sides"], BASE["evidence_sides"])

    # ---------- BLAME ----------
    def test_blame(self):
        self.assertEqual(st("c3_blame", blame_ok()), "PASS")
        self.assertEqual(st("c3_blame", [out("s", 0)]), "NOT_RUN")                                        # 실패 0건
        self.assertEqual(st("c3_blame", blame_ok()[:1]), "NOT_RUN")                                       # 1 < 2
        self.assertEqual(st("c3_blame", [dict(blame_ok()[0], outcome_id=1), dict(blame_ok()[0], id="u1", outcome_id=2, blame_audit_id=1999, at_ms=EPOCH + 1)]), "NOT_RUN")   # UNKNOWN 만: 약한 증거
        r = blame_ok()
        self.assertEqual(st("c3_blame", r + [dict(r[0], id="dup")]), "FAIL")                              # 같은 outcome_id 복제로 건수 못 채움
        self.assertEqual(st("c3_blame", [dict(x, blame="DEPT") if x["id"] == "t1" else x for x in r]), "FAIL")   # 모르는 유형
        self.assertEqual(st("c3_blame", [{k: v for k, v in x.items() if k != "blame"} if x["id"] == "t1" else x for x in r]), "FAIL")
        self.assertEqual(st("c3_blame", r + [dict(out("c", 3000), blame="RESOURCE")]), "FAIL")           # 성공 기록에 귀책
        self.assertEqual(st("c3_blame", [r[0], None, r[2]]), "FAIL")                                      # 이상한 행을 버리지 않음
        for k in ("state", "reason", "worker_lost", "hq_refused", "isolated_dept"):
            self.assertEqual(st("c3_blame", [{x: y for x, y in e.items() if x != k} if e["id"] == "t1" else e for e in r]), "FAIL", k)

    def test_blame_is_recomputed_from_raw_facts_gpt_blocker2(self):
        r = blame_ok()
        self.assertIn("재계산", note("c3_blame", [r[0], r[1], dict(r[2], blame="UNIT")]))
        for fake in ("UNIT", "RESOURCE", "UNKNOWN", "EXECUTOR", "CONTROL", "QUOTA"):                      # 정답은 TASK. 신고만 바꾸면 전부 FAIL
            self.assertEqual(st("c3_blame", [r[0], r[1], dict(r[2], blame=fake)]), "FAIL", fake)
        # 최종 실패(state=failed)면 정답은 UNIT: TASK 라고 신고하면 FAIL
        fin = [r[0], r[1], dict(r[2], state="failed", blame="UNIT")]
        self.assertEqual(st("c3_blame", fin), "PASS")
        self.assertEqual(st("c3_blame", [r[0], r[1], dict(r[2], state="failed", blame="TASK")]), "FAIL")
        # 다른 부서 성공이 없으면(근거 없음) 정답은 UNKNOWN: UNIT 이라 신고하면 FAIL
        lone = [out("u0", 0, ok=False, blame="UNKNOWN"), out("u1", 500, ok=False, blame="UNIT")]
        self.assertEqual(st("c3_blame", lone), "FAIL")
        # 창(10분) 밖의 성공은 근거가 아님
        old = [out("s1", 0, unit="securities"), out("t1", 11 * 60_000, ok=False, blame="TASK", state="retry_wait")]
        self.assertEqual(st("c3_blame", old), "FAIL")
        # 다른 두 부서가 근거 없는 실패를 냈으면 자원 탓
        res = [out("a", 0, ok=False, unit="u1"), out("b", 100, ok=False, unit="u2"),
               out("c", 200, ok=False, unit="media", blame="RESOURCE")]
        self.assertEqual(st("c3_blame", res), "PASS")
        self.assertEqual(st("c3_blame", res[:2] + [dict(res[2], blame="UNIT")]), "FAIL")
        # 실행기가 잠잠(expired + lost) 이면 EXECUTOR
        exe = [out("e", 0, ok=False, blame="EXECUTOR", reason="expired", worker_lost=True),
               out("t", 100, ok=False, unit="u2", blame="UNKNOWN", reason="expired", hq_refused=True)]
        self.assertEqual(st("c3_blame", exe), "NOT_RUN")                                  # 원천 감사가 아직 없는 사건은 증거로 못 씀(서버 선행 과제)
        self.assertIn("원천 감사", note("c3_blame", exe))
        self.assertEqual(st("c3_blame", [dict(exe[0], reason="failed"), exe[1]]), "FAIL")   # expired 가 아니면 lost 신고 불가(형식 오류)
        # 제어 무결성: kill 감사 ID 필수, 경로(resource)가 없을 수 있음
        ctl = out("c", 0, ok=False, blame="CONTROL", control=True, kill_audit_id=7000, resource=None)
        k = out("k", 10, ok=False, blame="UNKNOWN")
        self.assertEqual(st("c3_blame", [ctl, k]), "PASS")
        self.assertEqual(st("c3_blame", [dict(ctl, kill_audit_id=None), k]), "FAIL")                                         # 신고만으로 CONTROL 불가
        self.assertEqual(st("c3_blame", [dict(ctl, control=False, kill_audit_id=None), k]), "FAIL")                          # CONTROL 인데 control 아님: 재계산 UNKNOWN 과 다름
        self.assertEqual(st("c3_blame", [dict(k, resource=None), ctl]), "FAIL")                                              # control 이 아닌데 resource 없음

    def test_isolation_is_recomputed(self):
        r = blame_ok()
        self.assertEqual(st("c3_blame", [dict(r[0], isolated_dept=True, quarantine_audit_id=5), r[1], r[2]]), "FAIL")      # UNKNOWN 이 격리로 이어짐
        self.assertEqual(st("c3_blame", [r[0], r[1], dict(r[2], isolated_dept=True, quarantine_audit_id=5)]), "FAIL")      # TASK 격리
        self.assertEqual(st("c3_blame", [r[0], r[1], dict(r[2], quarantine_audit_id=5)]), "FAIL")                          # 격리 안 했다면서 격리 감사 ID
        # UNIT 연속 3회면 격리가 맞다(2회에선 안 됨)
        base = [out("u0", 0, ok=False, blame="UNKNOWN"), out("s", 1, unit="securities")]
        u = lambda i, m, **kw: out(i, m, ok=False, blame="UNIT", state="failed", **kw)
        two = base + [u("f1", 10), u("f2", 20, isolated_dept=True, quarantine_audit_id=7)]
        self.assertEqual(st("c3_blame", two), "FAIL")
        three = base + [u("f1", 10), u("f2", 20), u("f3", 30, isolated_dept=True, quarantine_audit_id=7)]
        self.assertEqual(st("c3_blame", three), "PASS")
        self.assertEqual(st("c3_blame", base + [u("f1", 10), u("f2", 20), u("f3", 30, isolated_dept=True)]), "FAIL")        # 격리인데 감사 ID 없음

    def test_source_must_say_natural_or_controlled_injection(self):
        r = blame_ok()
        self.assertEqual(st("c3_blame", r, source="natural"), "PASS")
        self.assertEqual(st("c3_blame", r, source="whatever"), "FAIL")
        self.assertEqual(st("c3_blame", r, injection_ref=""), "FAIL")
        self.assertEqual(st("c3_backoff", bk(CHAIN), source=None), "FAIL")
        self.assertIn("controlled_injection", note("c3_blame", r))


    def test_blame_window_completeness_and_row_rules(self):
        r = blame_ok()
        gap = [dict(x) for x in facts("c3_blame", r)["rows"]]
        gap[2]["outcome_id"] = 50                                                    # 중간 기록 누락(1, 2, 50)
        self.assertEqual(st("c3_blame", gap), "FAIL")
        cut = [dict(x, outcome_id=x["outcome_id"] + 4) for x in facts("c3_blame", r)["rows"]]   # 앞부분이 잘림(첫 id 5, 창 10분 미충족)
        self.assertEqual(st("c3_blame", cut), "NOT_RUN")
        P1 = with_decision(dict(_P0, n_blame=1))
        late = [dict(out("s0", 0, unit="securities"), outcome_id=5), dict(out("s1", 1000, unit="securities"), outcome_id=6),
                dict(out("t1", 700_000, ok=False, blame="UNKNOWN"), outcome_id=7)]
        self.assertEqual(st("c3_blame", late, p=P1[0], ledger=P1[1]), "NOT_RUN")           # 잘렸어도 실패가 첫 기록에서 10분 넘게 뒤라 창이 채워짐(UNKNOWN 뿐이라 약한 증거)
        back = [r[0], r[1], dict(r[2], at_ms=r[0]["at_ms"] - 1)]                       # 시계가 되돌려진 기록(outcome_id 순서만 강제)
        self.assertIn(st("c3_blame", back), ("PASS", "FAIL"))
        self.assertNotIn("순서", note("c3_blame", back))

    def test_attribution_boundaries(self):
        """이식 함수의 경계: 창 경계(정확히 10분)는 포함, 1ms 더 오래된 기록은 제외, 같은 부서의 RESOURCE 실패는 근거 아님."""
        edge = lambda dt, extra=0: [out("s1", 0, unit="securities"), out("t1", 600_000 + extra, ok=False, blame="TASK", state="retry_wait")]
        P1 = with_decision(dict(_P0, n_blame=1))
        one = lambda rows: st("c3_blame", rows, p=P1[0], ledger=P1[1])
        self.assertEqual(one(edge(0)), "PASS")                                          # since = now-600000 → 정확히 경계는 창 안
        self.assertEqual(one(edge(0, 1)), "FAIL")                            # 1ms 지나면 창 밖(근거 없음 → UNKNOWN 이 정답)
        self.assertEqual(one([out("s1", 0, unit="securities"), out("t1", 600_001, ok=False, blame="UNKNOWN")]), "NOT_RUN")   # 정답 UNKNOWN 만 있으면 약한 증거
        # 같은 부서의 RESOURCE 실패는 '다른 부서가 자원 탓을 했다'는 근거가 아님
        same = [out("a", 0, ok=False, blame="UNKNOWN"), out("b", 10, ok=False, blame="RESOURCE")]
        self.assertEqual(st("c3_blame", same), "FAIL")
        own = [out("a", 500_000, ok=False, unit="u1"), out("b", 500_100, ok=False, unit="u2"),
               out("m1", 600_000, ok=False, unit="media", blame="RESOURCE"), out("m2", 1_100_050, ok=False, unit="media", blame="UNKNOWN")]
        self.assertEqual(one([x for x in own]), "PASS")      # 자기 부서의 지난 RESOURCE 기록은 근거 아님(다른 부서 실패는 창 밖) → 정답 UNKNOWN
        # 부서 연속 실패는 성공으로 끊긴다
        u = lambda i, m, **kw: out(i, m, ok=False, blame="UNIT", state="failed", **kw)
        brk = [out("u0", 0, ok=False, blame="UNKNOWN"), out("s", 1, unit="securities"), u("f1", 10), u("f2", 20), out("m", 25), u("f3", 30, isolated_dept=True, quarantine_audit_id=7)]
        self.assertEqual(st("c3_blame", brk), "FAIL")                                   # 성공이 끼어 연속 3회가 아님
        # 거부된 보고도 연속 카운터를 올린다(connect._fault): UNIT 2회 + 거부 1회 = 격리
        rf = [out("u0", 0, ok=False, blame="UNKNOWN"), out("s", 1, unit="securities"), u("f1", 10), u("f2", 20, isolated_dept=True, quarantine_audit_id=7, refused_audit_ids=[8])]
        self.assertEqual(st("c3_blame", rf), "PASS")
        self.assertEqual(st("c3_blame", [rf[0], rf[1], rf[2], dict(rf[3], refused_audit_ids=[])]), "FAIL")
        # 거부가 앞선 실패 행에 붙어 있어도 센다(어느 행에 붙는지는 정해져 있지 않음)
        rp = [rf[0], rf[1], u("f1", 10, refused_audit_ids=[8]), u("f2", 20, isolated_dept=True, quarantine_audit_id=7)]
        self.assertEqual(st("c3_blame", rp), "PASS")
        self.assertEqual(st("c3_blame", [rp[0], rp[1], dict(rp[2], refused_audit_ids=[]), rp[3]]), "FAIL")

    def test_injection_ref_must_be_a_human_decision_line(self):
        r = blame_ok()
        self.assertEqual(st("c3_blame", r, injection_ref="D-T-INJ"), "PASS")
        self.assertEqual(st("c3_blame", r, injection_ref="D-T-1"), "FAIL")                       # 대표의 다른 결정 줄(훈련 승인 아님)로는 통과 못 함
        self.assertEqual(st("c3_blame", r, injection_ref="D-NOPE"), "FAIL")                      # 원장에 없는 근거
        line = json.dumps({"id": "D-T-1", "at": P["decided_at"], "actor": "claude", "source_msg": "cmsg_x",
                           "c3_exit_params_sha256": hashlib.sha256(ep.canonical({k: v for k, v in P.items() if k != "decision"})).hexdigest()}).encode()
        bad = dict(P, decision={"id": "D-T-1", "line_sha256": hashlib.sha256(line).hexdigest()})
        self.assertEqual(st("c3_blame", r, p=bad, ledger=lambda i: line if i == "D-T-1" else None), "FAIL")   # 대표가 한 결정이 아닌 줄로는 결박 안 됨

    def test_backoff_boundaries(self):
        ok = bk(CHAIN)
        edge = [dict(x) for x in ok]                                                       # 다음 재개방이 정확히 해제 예정 시각 = 정상
        self.assertEqual(st("c3_backoff", edge), "PASS")
        early = [dict(x) for x in ok]
        early[1] = dict(early[1], at_ms=ok[0]["until_ms"] - 1, until_ms=ok[0]["until_ms"] - 1 + 120_000)        # 1ms 이르게
        self.assertEqual(st("c3_backoff", early), "FAIL")
        eq = ok[:3] + [dict(ok[3], escalate_audit_id=ok[3]["audit_id"])]                    # escalate 감사 ID = circuit 감사 ID
        self.assertEqual(st("c3_backoff", eq), "FAIL")

    # ---------- BACKOFF ----------
    def test_backoff(self):
        ok = bk(CHAIN)
        self.assertEqual(st("c3_backoff", ok), "PASS")
        self.assertEqual(st("c3_backoff", []), "NOT_RUN")
        self.assertEqual(st("c3_backoff", ok[:3]), "NOT_RUN")
        bad = lambda cds: st("c3_backoff", bk(cds))
        self.assertEqual(bad([1, 2, 3, 4]), "FAIL")                                  # 쿨다운이 60×2^k 가 아님
        self.assertEqual(bad([60, 120, 999999, 3600]), "FAIL")
        self.assertEqual(bad([60, 60]), "FAIL")
        seven = bk([60, 120, 240, 480, 960, 1920, 3600, 3600])
        self.assertEqual(st("c3_backoff", seven), "PASS")                            # 상한 도달·유지
        self.assertEqual(st("c3_backoff", [dict(x, escalate_audit_id=None) if x["reopen"] == 5 else x for x in seven]), "FAIL")   # 5번째 이후에도 감사 필요
        self.assertEqual(st("c3_backoff", [dict(ok[0], escalate_audit_id=3)] + ok[1:]), "FAIL")                        # 일찍 발생
        self.assertEqual(st("c3_backoff", ok[:3] + [dict(ok[3], escalate_audit_id=None)]), "FAIL")                      # 4번째 감사 없음
        self.assertEqual(st("c3_backoff", [ok[0], dict(ok[1], reopen=3)] + ok[2:]), "FAIL")                             # 번호 건너뜀
        self.assertEqual(st("c3_backoff", [dict(ok[0], reopen=True)] + ok[1:]), "FAIL")                                 # True 는 1 이 아님
        self.assertEqual(st("c3_backoff", ok[:3] + [dict(ok[3], escalate_audit_id="x")]), "FAIL")
        self.assertEqual(st("c3_backoff", ok[:3] + [dict(ok[3], escalate_audit_id=ok[3]["audit_id"] + 1)]), "FAIL")   # escalate 는 circuit 감사보다 먼저
        self.assertEqual(st("c3_backoff", ok[:3] + [dict(ok[3], escalate_audit_id=ok[2]["audit_id"])]), "FAIL")        # 직전 재개방 감사 뒤여야 함
        self.assertEqual(st("c3_backoff", [{k: v for k, v in x.items() if k != "resource"} for x in ok]), "FAIL")      # 자원 이름 필수
        self.assertEqual(st("c3_backoff", [{k: v for k, v in x.items() if k != "until_ms"} for x in ok]), "FAIL")
        self.assertEqual(st("c3_backoff", [dict(x, audit_id=100) for x in ok]), "FAIL")                                 # 감사 ID 중복
        self.assertEqual(st("c3_backoff", [dict(ok[0], until_ms=ok[0]["until_ms"] + 1)] + ok[1:]), "FAIL")             # 해제 예정 ≠ 시각+쿨다운
        far = bk(CHAIN, gap=0)
        far[3] = dict(far[3], at_ms=far[2]["until_ms"] + 7 * 3600_000, until_ms=far[2]["until_ms"] + 7 * 3600_000 + 480_000)
        self.assertEqual(st("c3_backoff", far), "NOT_RUN")                                                               # 6시간 창 밖
        edge = bk(CHAIN)
        edge[3] = dict(edge[3], at_ms=edge[0]["at_ms"] + 21_600_000, until_ms=edge[0]["at_ms"] + 21_600_000 + 480_000)
        self.assertEqual(st("c3_backoff", edge), "NOT_RUN")                                                              # 정확히 6시간 = 창 밖(엄격 부등호)
        other = bk([60], res="inject-other", t0=EPOCH + 50_000_000)
        other[0]["audit_id"] = 900
        self.assertEqual(st("c3_backoff", ok + other), "PASS")                                                          # 다른 자원은 따로 센다
        self.assertEqual(st("c3_backoff", ok + [dict(other[0], cooldown_s=120, until_ms=other[0]["at_ms"] + 120_000)]), "FAIL")

    def test_backoff_real_elapsed_time_gpt_blocker1(self):
        """신고값(cooldown_s)만 맞고 실제로는 기다리지 않은 자료: 480초 쿨다운 직후 60초 만에 다시 열림 → FAIL."""
        ok = bk(CHAIN)
        quick = [dict(x) for x in ok]
        quick[3]["at_ms"] = quick[2]["at_ms"] + 60_000                       # 세 번째의 쿨다운(240초)이 끝나기 전
        quick[3]["until_ms"] = quick[3]["at_ms"] + 480_000
        self.assertEqual(st("c3_backoff", quick), "FAIL")
        self.assertIn("쿨다운이 끝나기 전", note("c3_backoff", quick))
        # 모든 간격을 1분으로 둔 옛 '정상' 자료(신고값만 60·120·240·480)도 FAIL
        old = [dict(x, at_ms=EPOCH + 60_000 * i, until_ms=EPOCH + 60_000 * i + x["cooldown_s"] * 1000) for i, x in enumerate(ok)]
        self.assertEqual(st("c3_backoff", old), "FAIL")
        # 쿨다운이 끝난 뒤(기다린 뒤)면 간격이 더 길어도 정상
        self.assertEqual(st("c3_backoff", bk(CHAIN, gap=30_000)), "PASS")

    # ---------- TIME ----------
    def test_time(self):
        ok = bill()
        self.assertEqual(st("c3_time", []), "NOT_RUN")
        self.assertEqual(st("c3_time", [ok]), "PASS")
        self.assertEqual(st("c3_time", [{k: v for k, v in ok.items() if k != "reconciled"}]), "PASS")          # 신고 없어도 재계산으로 통과
        self.assertEqual(st("c3_time", [ok, bill("i2", reconciled="yes")]), "FAIL")
        same_day = bill("s", cash_at="2027-01-31T00:00:00Z", settled_at="2027-01-31T00:00:00Z", items=[{"month": "2027-01", "cents": 100}])
        self.assertEqual(st("c3_time", [same_day]), "NOT_RUN")
        self.assertEqual(st("c3_time", [dict(ok, cash_at="")]), "FAIL")
        self.assertEqual(st("c3_time", [dict(ok, reserved_at="aaaaaaa", used_at="bbbbbbb", settled_at="ccccccc", cash_at="ddddddd")]), "FAIL")
        self.assertEqual(st("c3_time", [dict(ok, billing_period="x")]), "FAIL")
        self.assertEqual(st("c3_time", [ok, dict(ok)]), "FAIL")                                                # 같은 청구서 복제
        self.assertEqual(st("c3_time", [ok, dict(bill("i3"), invoice_id=ok["invoice_id"])]), "FAIL")           # 같은 청구서 ID
        self.assertEqual(st("c3_time", [ok], p=with_decision(dict(_P0, n_time=2))[0], ledger=with_decision(dict(_P0, n_time=2))[1]), "NOT_RUN")
        self.assertEqual(st("c3_time", [dict(ok, reserved_at="2027-02-01T00:00:00Z", cash_at="2027-01-30T00:00:00Z")]), "FAIL")   # 시각 순서

    def test_time_reconciliation_is_recomputed(self):
        ok = bill()
        self.assertEqual(st("c3_time", [dict(ok, invoice_total_cents=101)]), "FAIL")                           # 항목 합 ≠ 청구 합계, reconciled=True 신고만
        self.assertEqual(st("c3_time", [dict(ok, invoice_total_cents=101, reconciled=False)]), "FAIL")         # 달이 갈렸는데 재계산 불일치
        self.assertEqual(st("c3_time", [dict(ok, items=[{"month": "2027-02", "cents": 100}])]), "FAIL")        # 사용 달(1월) 항목 없음
        self.assertEqual(st("c3_time", [{k: v for k, v in ok.items() if k not in ("items", "invoice_total_cents")}]), "FAIL")
        self.assertEqual(st("c3_time", [dict(ok, reconciled=False)]), "FAIL")                                   # 재계산은 맞는데 거짓 신고
        for k in ("provider", "account_ref", "invoice_id", "source_sha256"):
            self.assertEqual(st("c3_time", [dict(ok, **{k: ""})]), "FAIL", k)
        self.assertEqual(st("c3_time", [dict(ok, source_sha256="x" * 64)]), "FAIL")

    # ---------- 기준 숫자·결정 원장·기타 ----------
    def test_no_params_never_passes(self):
        rows = evid_ok()
        for bad in (None, {}, dict(P, n_evidence=0), dict(P, n_evidence=True), dict(P, decided_at="2026-12-29T02:00:00Z"), dict(P, decided_at="1999-01-01T00:00:00Z"),
                    {k: v for k, v in P.items() if k != "decided_at"}):
            checks, s = ep.evaluate("c3_evidence", facts("c3_evidence", rows), bad, BASE, LEDGER)
            self.assertEqual(s, "FAIL")
            self.assertEqual(checks[1]["result"], "FAIL")

    def test_params_must_be_bound_to_the_decision_ledger(self):
        rows = evid_ok()
        ev = lambda p, led: ep.evaluate("c3_evidence", facts("c3_evidence", rows), p, BASE, led)
        self.assertEqual(ev(P, LEDGER)[1], "PASS")
        self.assertEqual(ev(P, None)[1], "FAIL")                                                       # 원장 없음
        self.assertEqual(ev({k: v for k, v in P.items() if k != "decision"}, LEDGER)[1], "FAIL")      # 결정 연결 없음
        self.assertEqual(ev(dict(P, n_evidence=1), LEDGER)[1], "FAIL")                                # 건수만 바꿈: params 지문 불일치
        self.assertEqual(ev(dict(P, decision=dict(P["decision"], line_sha256="0" * 64)), LEDGER)[1], "FAIL")
        self.assertEqual(ev(dict(P, decision=dict(P["decision"], id="D-X")), LEDGER)[1], "FAIL")      # 원장에 없는 id
        p2, led2 = with_decision(_P0, at="2026-12-27T13:00:00Z")                                       # 원장 줄의 시각 ≠ decided_at
        self.assertEqual(ev(p2, led2)[1], "FAIL")
        self.assertEqual(ev(P, lambda i: None)[1], "FAIL")
        self.assertIn("원장", ev(P, None)[0][2]["note"])

    def test_ledger_loader_finds_unique_lines_only(self):
        d = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, d, True)
        (d / "a.jsonl").write_text('{"id": "D-1", "at": "x"}\n{"id": "D-2"}\n\n', encoding="utf-8")
        (d / "b.jsonl").write_text('{"id": "D-2"}\nnot json\n', encoding="utf-8")
        f = ep.ledger_from_dir(d)
        self.assertEqual(json.loads(f("D-1"))["at"], "x")
        self.assertIsNone(f("D-2"))                      # 같은 id 가 둘: 모호하면 인정 안 함
        self.assertIsNone(f("D-9"))
        self.assertIsNone(ep.ledger_from_dir(d / "none")("D-1"))

    def test_rows_before_effective_date_not_counted(self):
        rows = evid_ok(); rows[3] = dict(rows[3], at="2026-12-25T01:00:00Z")
        checks, _ = ep.evaluate("c3_evidence", facts("c3_evidence", rows), dict(P, decided_at="2026-12-26T01:00:00Z"), BASE, LEDGER)
        self.assertEqual(checks[0]["result"], "FAIL")

    def test_bad_shapes_are_fail_not_exceptions(self):
        for rows in ([{"at": "x"}], [{}], [None]):
            for k in ("c3_evidence", "c3_blame", "c3_backoff", "c3_time"):
                ep.evaluate(k, facts(k, rows), P, BASE, LEDGER)
        self.assertEqual(ep.evaluate("c3_blame", None, P, BASE, LEDGER)[1] in ("FAIL", "NOT_RUN"), True)


class Lineage(unittest.TestCase):
    """기준 커밋은 병합된 기준 가지 계보 안에 있어야 한다(옆 가지에서 만든 기준선·없는 커밋 거부)."""
    def test_commit_ok_follows_main_ancestry(self):
        t = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, t, True)
        g = lambda *a: subprocess.run(["git", "-C", str(t)] + list(a), capture_output=True, text=True, check=True).stdout.strip()
        g("init", "-q", "-b", "main"); g("config", "user.email", "t@example.invalid"); g("config", "user.name", "t")
        (t / "registry").mkdir()
        bf = t / "registry" / "c3_exit_baseline.json"
        bf.write_text('{"v": 1}'); (t / "f").write_text("1"); g("add", "."); g("commit", "-q", "-m", "one"); on_main = g("rev-parse", "HEAD")
        g("checkout", "-q", "-b", "side"); (t / "f").write_text("2"); g("commit", "-qam", "side"); on_side = g("rev-parse", "HEAD")
        g("checkout", "-q", "main"); (t / "f").write_text("3"); g("commit", "-qam", "three"); main_tip = g("rev-parse", "HEAD")
        bf.write_text('{"v": 2}'); g("commit", "-qam", "looser baseline merged later"); newer = g("rev-parse", "HEAD")
        with mock.patch.object(ep, "ROOT", t), mock.patch.object(ep, "LINEAGE_REFS", ("origin/main", "main")):
            self.assertFalse(ep.commit_ok(on_main))                           # 계보 안이지만 기준선 내용이 지금 main 끝과 다름(느슨한 옛 값 재사용 금지)
            self.assertTrue(ep.commit_ok(newer))
            bf.write_text('{"v": 1}'); g("commit", "-qam", "same as the older one")
            self.assertTrue(ep.commit_ok(g("rev-parse", "HEAD")))
            self.assertFalse(ep.commit_ok(on_side))                          # 옆 가지에서만 있는 커밋
            self.assertFalse(ep.commit_ok("a" * 40))                          # 없는 커밋
            self.assertFalse(ep.commit_ok("main"))                            # 40자 해시가 아님
        with mock.patch.object(ep, "ROOT", t), mock.patch.object(ep, "LINEAGE_REFS", ("nonexistent",)):
            self.assertFalse(ep.commit_ok(on_main))                           # 기준 가지를 확인할 수 없으면 거부
        with self.assertRaises(ValueError):
            with mock.patch.object(ep, "ROOT", t), mock.patch.object(ep, "LINEAGE_REFS", ("main",)):
                ep.collect("c3_blame", b"{}", P, on_side)


class Gate(unittest.TestCase):
    def setUp(self):
        self.inbox = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.inbox, True)
        self.attest = mock.Mock(return_value=True)
        self.lineage = mock.Mock(return_value=True)
        (self.inbox / "decisions").mkdir()
        self.write_ledger(_P0)
        for p in (mock.patch.object(gates, "INBOX", self.inbox), mock.patch.object(gates, "TOOL_SHA_AT", lambda c, t="c2_host": t),
                  mock.patch.object(gates, "ATTEST_CHECK", self.attest), mock.patch.object(gates, "EXIT_COMMIT_OK", self.lineage),
                  mock.patch.object(ep, "commit_ok", lambda c: True),
                  mock.patch.object(gates, "EXIT_BASELINE_AT", lambda c: (BASE, "b" * 64))):
            p.start()
            self.addCleanup(p.stop)

    def write_ledger(self, body, lid="D-T-1", at=None):
        params, led = with_decision(body, lid, at)
        (self.inbox / "decisions" / "d.jsonl").write_bytes(led(lid) + b"\n" + led("D-T-INJ") + b"\n")
        return params

    def made(self, kind="c3_blame", rows=None, tamper=None, tamper_facts=None, params=None, gid="G-P5-BLAME", **fkw):
        rows = rows if rows is not None else blame_ok()
        params = params if params is not None else P
        raw = json.dumps(facts(kind, rows, **fkw)).encode()
        with mock.patch.object(ep, "load_baseline", lambda c: (BASE, "b" * 64)):
            body, _ = ep.collect(kind, raw, params, REAL["commit"], stem="x", ledger=ep.ledger_from_dir(self.inbox / "decisions"))
        body["tool_sha"] = "c3_exit_proof"
        if tamper_facts:
            raw = json.dumps(tamper_facts(facts(kind, rows, **fkw))).encode()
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
        cases = {"c3_evidence": evid_ok(), "c3_backoff": bk(CHAIN), "c3_time": [bill()], "c3_blame": blame_ok()}
        for k, rows in cases.items():
            self.assertTrue(self.met(self.made(kind=k, rows=rows)), k)

    def test_no_signature_no_pass(self):
        self.attest.return_value = False
        self.assertFalse(self.met(self.made()))

    def test_handmade_without_provenance_or_tampering_never_counts(self):
        self.assertFalse(self.met(self.made(tamper=lambda b: b.pop("provenance"))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b["provenance"].update(facts_sha256="0" * 64))))
        self.assertFalse(self.met(self.made(tamper_facts=lambda f: f["rows"].pop())))                # 원자료만 바뀜 → 해시 불일치
        self.assertFalse(self.met(self.made(tamper=lambda b: b["checks"][3].update(result="FAIL"))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b["provenance"].update(baseline_sha256="c" * 64))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b.update(criteria_version="v2"))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b.update(fingerprint="e" * 64))))
        self.assertFalse(self.met(self.made(tamper=lambda b: b.update(source="natural"))))           # 결과의 출처 표시를 사실 파일과 다르게

    def test_changed_params_must_still_be_consistent(self):
        # 결과에 적힌 params 를 바꿔 FAIL 자료를 PASS 로 만들 수 없다: 판정기는 적힌 params 로 다시 계산해 checks 와 비교한다
        p1 = self.write_ledger(dict(_P0, n_blame=1))
        weak = self.made(rows=blame_ok(), params=p1)
        self.assertTrue(self.met(weak))                       # 정직하게 N=1 로 만든 결과는 N=1 로 통과(대표가 정한 값이 결과에 남는다)
        late = self.made(params=self.write_ledger(dict(_P0, decided_at="2026-12-29T03:00:00Z")))       # 자료 뒤에 정한 기준 → 결과가 FAIL
        self.assertFalse(self.met(late))

    def test_decision_ledger_binding_is_rechecked_at_gate(self):
        self.assertTrue(self.met(self.made()))
        (self.inbox / "decisions" / "d.jsonl").write_text("")                          # 원장 줄이 없어지면(또는 다른 줄) 인정 안 함
        self.assertFalse(self.met(self.made_from_files()))

    def made_from_files(self):
        rec = dict(REAL, env="c3-exit@" + FP, covers=[], basis="ai-hq-inbox:x.json#" + hashlib.sha256((self.inbox / "x.json").read_bytes()).hexdigest())
        return gate(checks=[], ev=[rec], accepts={"c3_blame": []}, req=["C3.exit/real"]) | {"require": ["c3_blame"], "id": "G-P5-BLAME"}

    def test_commit_outside_main_lineage_never_counts(self):
        g = self.made()
        self.assertTrue(self.met(g))
        self.lineage.return_value = False
        self.assertFalse(self.met(g))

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
import random  # noqa: E402
import test_hq_blame as tb  # noqa: E402
import test_hq_connect as tc  # noqa: E402
from test_hq_connect import HubBase, MEDIA  # noqa: E402
from test_hq_router import AI  # noqa: E402


class RealHub(HubBase):
    """실제 hq_core Hub 가 만든 기록에서 사실 행을 뽑아 이 도구의 규칙·이식된 분류 함수가 같은 결과를 내는지 대조한다(합성 Hub, 외부 접속 0)."""
    run_job = tb.Blame.run_job
    strikes = tb.Blame.strikes
    view = tc.FailureIsolation.view

    def open_until(self):
        return self.q.db.execute("SELECT open_until FROM resource_health WHERE resource='sub'").fetchone()[0]

    def test_real_hub_reopens_pass_the_backoff_rule(self):
        for i in range(connect.FAULT_LIMIT):
            self.run_job("media", "m%d" % i, MEDIA, "fail")
        for i in range(6):
            self.wait(self.open_until() - self.c.wall + 1_000)
            who, unit = (AI, "securities") if i % 2 else (MEDIA, "media")
            self.run_job(unit, "p%d" % i, who, "fail")
        audit = self.q.db.execute("SELECT id,at,op,detail FROM audit WHERE op IN ('circuit','circuit_escalate') ORDER BY id").fetchall()
        rows, esc = [], None
        for aid, at, op, detail in audit:
            d = json.loads(detail)
            if op == "circuit_escalate":
                esc = aid
                continue
            n = len(rows) + 1
            rows.append(dict(reopen=n, resource=d["resource"], at_ms=at, until_ms=d["until"], cooldown_s=(d["until"] - at) // 1000, audit_id=aid, escalate_audit_id=esc))
            esc = None
        self.assertEqual(len(rows), 7)
        base = dict(BASE, effective_at="2026-10-01T00:00:00Z")
        p, led = with_decision(dict(_P0, decided_at="2026-11-01T00:00:00Z"), inj=inj_line(at="2026-10-15T00:00:00Z", lo=0, hi=4 * 10**12, resources=("sub",)))
        checks, status = ep.evaluate("c3_backoff", facts("c3_backoff", rows), p, base, led)
        self.assertEqual(status, "PASS", checks)

    def test_ported_attribution_matches_real_hub(self):
        """실제 Hub 가 낸 귀책(unit_outcomes.blame)을 이식한 attribute() 가 같은 입력(앞선 기록·상태·사유)으로 똑같이 재계산한다."""
        captured = {}
        real = connect.Hub._attribute

        def spy(hub, row, state, now, reason):
            res = real(hub, row, state, now, reason)
            captured.setdefault(row["id"], []).append((state, reason, now))
            return res
        with mock.patch.object(connect.Hub, "_attribute", spy):
            rng = random.Random(1226)
            plan = [("media", MEDIA), ("securities", AI)]
            n = 0
            for step in range(140):
                unit, who = rng.choice(plan)
                if self.q.links().get(unit) == "quarantined":
                    self.admin("reconnect", unit=unit, registry_version="v1")
                ou = self.q.db.execute("SELECT open_until FROM resource_health WHERE resource='sub'").fetchone()
                if ou and ou[0] > self.c.wall:
                    self.wait(ou[0] - self.c.wall + 1_000)                         # 열린 회로는 기다려 넘김
                act = rng.choices(["complete", "fail", "retry"], [4, 4, 2])[0]
                job, _ = self.req_unit(unit, "r%d" % step, who)
                c = self.q.claim(self.w)
                if c is None:
                    continue
                if act == "complete":
                    self.q.act(c, "complete", 1, cost=0, calls=2)
                else:
                    self.q.act(c, "fail" if act == "fail" else "retry", None, cost=0)
                n += 1
                self.wait(rng.choice([500, 2_000, 90_000, 700_000]))             # 창(10분) 안팎을 섞음
        rows_db = self.q.db.execute("SELECT id,at,job,unit,resource,worker,ok,blame FROM unit_outcomes ORDER BY id").fetchall()
        self.assertGreater(len(rows_db), 30)
        facts_rows, fails = [], 0
        for oid, at, job, unit, res, worker, ok, blame in rows_db:
            r = dict(id="o%d" % oid, outcome_id=oid, at_ms=at, unit=unit, resource=res or "-", worker=worker or "-", ok=bool(ok))
            if not ok:
                state, reason, now = captured[job].pop(0)                       # 한 일이 재시도되면 기록이 여러 개: 순서대로
                r.update(blame=blame, state=state, reason=reason, worker_lost=False, hq_refused=False, blame_audit_id=oid, isolated_dept=False, quarantine_audit_id=None)
                fails += 1
            facts_rows.append(r)
        self.assertGreater(fails, 8)
        kinds = set()
        for i, r in enumerate(facts_rows):
            if not r["ok"]:
                self.assertEqual(ep.attribute(facts_rows[:i], r, BASE), r["blame"], (i, r))
                kinds.add(r["blame"])
        self.assertTrue({"UNKNOWN", "TASK", "UNIT"} <= kinds, kinds)         # 한 가지 귀책만 나오는 헛시험이 아님


class Cli(unittest.TestCase):
    def test_not_run_makes_no_file_and_never_overwrites(self):
        t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, t, True)
        (t / "decisions").mkdir()
        (t / "decisions" / "d.jsonl").write_bytes(LEDGER("D-T-1") + b"\n" + LEDGER("D-T-INJ") + b"\n")
        (t / "f.json").write_text(json.dumps(facts("c3_blame", [out("s", 0)])))
        (t / "p.json").write_text(json.dumps(P))
        argv = ["collect", "--kind", "blame", "--facts", str(t / "f.json"), "--params", str(t / "p.json"), "--commit", "x" * 40, "--out", str(t / "out.json"),
                "--decisions", str(t / "decisions")]
        with mock.patch.object(ep, "load_baseline", lambda c: (BASE, "b" * 64)), mock.patch.object(ep, "commit_ok", lambda c: True):
            self.assertEqual(ep.main(argv), 3)
            self.assertFalse((t / "out.json").exists())
            (t / "f.json").write_text(json.dumps(facts("c3_blame", blame_ok())))
            self.assertEqual(ep.main(argv), 0)
            self.assertTrue((t / "out.json").exists() and (t / "out.facts.json").exists())
            with self.assertRaises(SystemExit):
                ep.main(argv)


if __name__ == "__main__":
    unittest.main()
