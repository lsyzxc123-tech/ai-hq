"""C3 종료 4관문 증거 도구 (Claude, 2026-12-26): G-P5-EVIDENCE·G-P5-BLAME·G-P5-BACKOFF·G-P6-TIME.

입력 = 사실 파일(JSON, 행 목록): 그림자 실행기·Hub 감사 기록 또는 청구서에서 뽑은 것. 이 도구는 네트워크·비밀값을 쓰지 않는다.
기준 = registry/c3_exit_baseline.json (커밋에서 읽음, 명령줄 값 아님). 건수(N)는 이 저장소에 없다: --params 파일(비공개)에서 받아
결과에 그대로 적고, decided_at 이 자료보다 늦으면 PASS 가 안 된다(결과 보기 전 고정).
판정: PASS / FAIL / NOT_RUN. NOT_RUN(자료 부족·사건 0건)은 파일을 만들지 않고 종료 3. 값이 없으면 PASS 가 안 된다.
  python tools/c3_exit_proof.py collect --kind blame --facts F.json --params P.json --commit SHA --out FILE [--decisions 결정원장폴더]
  python tools/c3_exit_proof.py record --result ai-hq-inbox/<경로> --env-name NAME --gate G
"""
import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = "c3_exit_proof"
VERSION = 2
CONTRACT = "hq.c3.exit.facts.v2"
LINEAGE_REFS = ("origin/main", "main")   # 판정 기준 커밋은 이 중 하나의 계보 안에 있어야 한다(옆 가지에서 만든 기준선 금지)
BASELINE = "registry/c3_exit_baseline.json"
KINDS = {"c3_evidence": "G-P5-EVIDENCE", "c3_blame": "G-P5-BLAME", "c3_backoff": "G-P5-BACKOFF", "c3_time": "G-P6-TIME"}
CHECKS = ("baseline_window", "params", "decision", "rule")
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")
_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
NEED = {"c3_evidence": "n_evidence", "c3_blame": "n_blame", "c3_time": "n_time", "c3_backoff": None}
LIMITS = ("이 도구는 사실 파일의 내용만 판정한다. 사실 파일이 실제 실행기·청구서에서 나왔다는 것은 사람이 attest 서명으로 확인한다.",
          "사실 파일 안의 감사 ID·원본 해시는 추적용 결박이다. 이 도구는 서버의 감사 DB 나 청구서 원본을 직접 열어 보지 않는다(그림자 실행기가 이 칸을 실제로 채우는지는 서버 종단 시험 NOT_RUN).",
          "EVIDENCE 의 side 는 '같은 실행기 안에서 같은 묶음을 따로 관측·보고한 인증된 Hub 부서'다(실행 위치가 아님). 도구는 side 가 기준선의 허용 주체이고 행의 audit_subject 와 같고 audit_sha256 이 있는지만 본다. 그 값이 실제 감사 줄(주체·해시)과 같은지는 수집기가 옮긴 값을 대표 attest 가 원본 감사 줄과 대조해 확인한다.",
          "BLAME 은 사실 파일의 실패 기록·직전 10분 기록으로 hq_core/connect.py 의 분류를 다시 계산해 신고값과 대조한다. 창 안의 기록이 빠짐없이 들어 있는지는 수집기와 attest 가 보증한다.",
          "BACKOFF 는 재개방 시각·해제 예정 시각의 간격을 검사하므로, 동시 실행 중이던 일이 쿨다운 안에 실패해 다시 연 경우는 증거로 쓰지 않는다(FAIL).",
          "주입 훈련(source=controlled_injection)과 자연 장애는 결과에 구분해 적힌다. 주입 증거를 실제 증거로 칠지는 GPT 1회차 판정: Hub 를 실제로 통과하고 통제 훈련임이 명시되면 인정.")


def _t(s):
    if not isinstance(s, str) or not _ISO.fullmatch(s):
        raise ValueError("time")
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def _git(commit, path):
    out = subprocess.run(["git", "-C", str(ROOT), "show", commit + ":" + path], capture_output=True, timeout=30)
    if out.returncode != 0:
        raise ValueError("file not found at commit: " + path)
    return out.stdout.replace(b"\r\n", b"\n")


def commit_ok(commit):
    """기준 커밋이 실제로 있고, 병합된 기준 가지(LINEAGE_REFS 중 처음 있는 것)의 계보 안에 있으며, 그 커밋의 기준선 파일이
    그 가지 끝의 기준선과 바이트 단위로 같은지(같은 criteria_version 이라고 옛 커밋의 느슨한 값을 못 씀). 확인 불가면 False."""
    if not re.fullmatch(r"[0-9a-f]{40}", str(commit)):
        return False
    git = lambda *a: subprocess.run(["git", "-C", str(ROOT)] + list(a), capture_output=True, timeout=30)
    if git("cat-file", "-e", commit + "^{commit}").returncode != 0:
        return False
    for ref in LINEAGE_REFS:
        if git("rev-parse", "--verify", "--quiet", ref + "^{commit}").returncode == 0:
            if git("merge-base", "--is-ancestor", commit, ref).returncode != 0:
                return False
            try:
                return _git(commit, BASELINE) == _git(ref, BASELINE)
            except ValueError:
                return False
    return False


def load_baseline(commit):
    b = json.loads(_git(commit, BASELINE))
    ok = isinstance(b, dict) and b.get("criteria_version") == "v1" and isinstance(b.get("effective_at"), str) \
        and isinstance(b.get("blames"), list) and all(type(b.get(k)) is int and b[k] > 0 for k in (
            "backoff_window_s", "backoff_cap_s", "backoff_base_s", "escalate_after", "evidence_ttl_hours", "blame_window_s", "fault_limit"))
    sides = b.get("evidence_sides")
    ok = ok and isinstance(sides, list) and len(sides) >= 2 and len(set(sides)) == len(sides) \
        and all(isinstance(x, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}(\.[a-z][a-z0-9_-]{0,31})*", x) for x in sides) \
        and not any(x != y and (y + ".").startswith(x + ".") for x in sides for y in sides)      # 상하 관계 부서는 서로 독립이 아님
    if not ok:
        raise ValueError("bad baseline")
    _t(b["effective_at"])
    return b, hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def ledger_from_dir(d):
    """결정 원장(append-only jsonl)에서 id 로 한 줄(바이트)을 찾는 함수. 같은 id 가 둘이면 None(모호)."""
    d = Path(d)

    def find(did):
        hits = []
        for f in sorted(d.glob("*.jsonl")) if d.is_dir() else []:
            for ln in f.read_bytes().split(b"\n"):
                try:
                    o = json.loads(ln) if ln.strip() else None
                    if isinstance(o, dict) and o.get("id") == did:
                        hits.append(ln.strip())
                except ValueError:
                    pass
        return hits[0] if len(hits) == 1 else None
    return find


def _bundle(r):
    return tuple(r.get(k) for k in ("kind", "model", "runner", "size", "limit"))


def _is_int(x):
    return type(x) is int


def _nn(x):
    return type(x) is int and x >= 0


def _bundle_ok(r):
    return all(isinstance(r.get(k), str) and r[k] for k in ("kind", "model", "runner")) and all(_is_int(r.get(k)) and r[k] > 0 for k in ("size", "limit"))


def _unique_ids(rows):
    ids = [r.get("id") for r in rows]
    return all(type(i) is str and i for i in ids) and len(set(ids)) == len(ids)


def _unique_ints(vals):
    return all(_nn(v) for v in vals) and len(set(vals)) == len(vals)


def _row_ts(kind, r):
    """행 시각(초). BLAME·BACKOFF 는 정수 밀리초 at_ms, 나머지는 ISO at."""
    if kind in ("c3_blame", "c3_backoff"):
        if not _nn(r.get("at_ms")):
            raise ValueError("at_ms")
        return r["at_ms"] / 1000.0
    return _t(r.get("at")).timestamp()


def _backoff_one(ev, base, res=""):
    """한 자원의 재개방 목록(번호순). 창 가장자리는 hq_core/connect.py 와 같이: 창 안에 엄격히 들어온 것만 센다."""
    if [e["reopen"] for e in ev] != list(range(1, len(ev) + 1)):
        return "FAIL", "재개방 번호가 1부터 이어지지 않음"
    k = base["escalate_after"]
    for e in ev:
        want = min(base["backoff_base_s"] * 2 ** (e["reopen"] - 1), base["backoff_cap_s"])
        if not _is_int(e.get("cooldown_s")) or e["cooldown_s"] != want:
            return "FAIL", "쿨다운이 규칙(첫 쿨다운×2^k, 상한)과 다름 reopen=%d" % e["reopen"]
        if not (_nn(e.get("at_ms")) and _nn(e.get("until_ms")) and _nn(e.get("audit_id"))):
            return "FAIL", "재개방 시각(at_ms)·해제 예정(until_ms)·감사 ID(audit_id)가 정수가 아님 reopen=%d" % e["reopen"]
        if e["until_ms"] != e["at_ms"] + e["cooldown_s"] * 1000:
            return "FAIL", "해제 예정 시각이 재개방 시각+쿨다운과 다름 reopen=%d" % e["reopen"]
        esc = e.get("escalate_audit_id")
        if (e["reopen"] >= k) != (esc is not None) or (esc is not None and (not _nn(esc) or esc >= e["audit_id"])):   # connect: circuit_escalate 는 쿨다운 계산 중(circuit 감사 직전)에 쓰임
            return "FAIL", "circuit_escalate 감사가 %d번째부터 매번 있어야 하고(감사 ID) 그 전엔 없어야 함 reopen=%d" % (k, e["reopen"])
    for a, b in zip(ev, ev[1:]):
        if b["at_ms"] <= a["at_ms"] or b["audit_id"] <= a["audit_id"]:
            return "FAIL", "재개방 시각/감사 ID 가 번호 순서대로 늘지 않음"
        if b.get("escalate_audit_id") is not None and b["escalate_audit_id"] <= a["audit_id"]:
            return "FAIL", "escalate 감사 ID 가 직전 재개방 감사보다 앞섬"
        if b["at_ms"] < a["until_ms"]:
            return "FAIL", "쿨다운이 끝나기 전에 다시 열림 reopen=%d (실제 경과 %d초 < 쿨다운 %d초)" % (b["reopen"], (b["at_ms"] - a["at_ms"]) // 1000, a["cooldown_s"])
    if ev[-1]["at_ms"] - ev[0]["at_ms"] >= base["backoff_window_s"] * 1000:
        return "NOT_RUN", "재개방이 6시간 창 밖에 퍼져 있음(창 안에서 연속 1~n 번만 인정)"
    if len(ev) < k:
        return "NOT_RUN", "%d번째 재개방까지 안 감(%d회)" % (k, len(ev))
    return "PASS", "자원 %s: 쿨다운 규칙대로 %d회(실제 경과 확인), %d번째부터 escalate" % (res, len(ev), k)


def attribute(hist, f, base):
    """hq_core/connect.py Hub._attribute 의 순수 함수 이식(동기 시험이 실제 Hub 와 대조). hist = 이 행보다 앞선 unit_outcomes 행들."""
    if f.get("control") is True:
        return "CONTROL"
    unit, res, worker, state, reason, now = f["unit"], f["resource"], f["worker"], f["state"], f["reason"], f["at_ms"]
    if reason == "expired":
        if f["worker_lost"]:
            return "EXECUTOR"
        if f["hq_refused"]:
            return "UNKNOWN"
    H = [h for h in hist if h["at_ms"] >= now - base["blame_window_s"] * 1000]

    def last(pred):
        ids = [h["outcome_id"] for h in H if pred(h)]
        return max(ids) if ids else -1
    res_fail = lambda h: not h["ok"] and (h.get("blame") or "") in ("RESOURCE", "UNKNOWN")
    exe_fail = lambda h: not h["ok"] and (h.get("blame") or "") in ("EXECUTOR", "RESOURCE", "UNKNOWN")
    ok_res = last(lambda h: h["resource"] == res and h["ok"])
    if last(lambda h: h["resource"] == res and h["unit"] != unit and not h["ok"] and h.get("blame") == "RESOURCE") > ok_res:
        return "RESOURCE"
    others = {h["unit"] for h in H if h["outcome_id"] > ok_res and h["resource"] == res and h["unit"] != unit and res_fail(h)}
    if len(others) >= 2:
        return "RESOURCE"
    worker_fail = last(lambda h: h["worker"] == worker and h["unit"] != unit and exe_fail(h))
    if worker_fail >= 0 and last(lambda h: h["resource"] == res and h["worker"] != worker and h["ok"]) >= 0 \
            and last(lambda h: h["worker"] == worker and h["ok"]) < worker_fail:
        return "EXECUTOR"
    res_ok = last(lambda h: h["resource"] == res and h["unit"] != unit and h["ok"])
    exe_ok = last(lambda h: h["worker"] == worker and h["ok"])
    if res_ok >= 0 and exe_ok >= 0 and res_ok >= last(lambda h: h["resource"] == res and h["unit"] != unit and res_fail(h)) \
            and exe_ok >= last(lambda h: h["worker"] == worker and h["unit"] != unit and exe_fail(h)):
        return "UNIT" if state in ("failed", "blocked") else "TASK"
    return "UNKNOWN"


def _blame_rows_ok(rows):
    for r in rows:
        control = r.get("control", False)
        if not (_nn(r.get("outcome_id")) and _nn(r.get("at_ms")) and type(r.get("ok")) is bool and type(control) is bool
                and all(isinstance(r.get(k), str) and r[k] for k in ("unit", "worker"))
                and ((isinstance(r.get("resource"), str) and r["resource"]) or (control is True and r.get("resource") is None))):
            return False
        if r["ok"]:
            if r.get("blame") is not None or control:
                return False
            continue
        refused = r.get("refused_audit_ids", [])
        if not (isinstance(r.get("reason"), str) and r["reason"] and r.get("state") in ("failed", "retry_wait", "blocked")
                and type(r.get("worker_lost")) is bool and type(r.get("hq_refused")) is bool and _nn(r.get("blame_audit_id"))
                and type(r.get("isolated_dept")) is bool and (r.get("quarantine_audit_id") is None or _nn(r["quarantine_audit_id"]))
                and isinstance(refused, list) and _unique_ints(refused)):
            return False
        # 자기 신고 불리언은 감사 ID 에 묶는다: 제어 무결성 정지(kill)·실행기 상태·HQ 의 갱신 거부
        bind = lambda flag, aid: (flag is True and _nn(aid)) or (flag is False and aid is None)
        if not bind(control, r.get("kill_audit_id")):          # CONTROL 은 hq_core 가 kill 감사를 씀 → 그 ID 에 묶는다
            return False
        if (r["worker_lost"] or r["hq_refused"]) and r["reason"] != "expired":
            return False
    oid = [r["outcome_id"] for r in rows]
    ids = [r[k] for r in rows if not r["ok"] for k in ("blame_audit_id", "kill_audit_id", "quarantine_audit_id")
           if r.get(k) is not None] + [x for r in rows if not r["ok"] for x in r.get("refused_audit_ids", [])]
    return all(b == a + 1 for a, b in zip(oid, oid[1:])) and _unique_ints(ids)     # outcome_id 연속(중간 누락 없음), 모든 감사 ID 유일


def _rule(kind, rows, p, base, facts=None, ledger=None):
    """-> (PASS|FAIL|NOT_RUN, note). Rows are already known to be dicts. Anything malformed is FAIL, never skipped."""
    n = p.get(NEED[kind]) if NEED[kind] else 0
    src = (facts or {}).get("source")
    if kind in ("c3_blame", "c3_backoff"):
        if src not in ("natural", "controlled_injection") or (src == "controlled_injection" and not (isinstance((facts or {}).get("injection_ref"), str) and facts["injection_ref"])):
            return "FAIL", "source 는 natural 또는 controlled_injection(+injection_ref 필수)이어야 함"
        if src == "controlled_injection" and rows and not _injection_ok(ledger, facts["injection_ref"], kind, rows):
            return "FAIL", "주입 훈련 근거(injection_ref)가 대표 결정 원장의 c3_exit_injection 줄이 아니거나 자료가 그 줄의 시간·자원 범위 밖"
    if kind == "c3_evidence":
        if not _unique_ids(rows) or not all(type(r.get("ok")) is bool and _bundle_ok(r) and isinstance(r.get("side"), str) and r["side"] for r in rows) \
                or not _unique_ints([r.get("audit_id") for r in rows]):
            return "FAIL", "기록 id 없음/중복, ok 가 참거짓이 아님, 묶음 칸 형식 오류, side(실행 주체)·감사 ID 없음/중복"
        sides = base.get("evidence_sides") or []
        bad = [r["id"] for r in rows if r["side"] not in sides]
        if bad:
            return "FAIL", "side 가 기준선의 허용 주체 목록(evidence_sides)에 없음(임의 문자열·별칭·옛 이름 불가): %s" % bad[0]
        if any(r.get("audit_subject") != r["side"] for r in rows):
            return "FAIL", "side 가 감사 줄이 가리키는 주체(audit_subject)와 다름 또는 없음"
        shas = [r.get("audit_sha256") for r in rows]
        if not all(isinstance(x, str) and re.fullmatch(r"[0-9a-f]{64}", x) for x in shas) or len(set(shas)) != len(shas):
            return "FAIL", "감사 줄 원본 해시(audit_sha256)가 없거나 형식 오류/중복"
        by = {r["id"]: r for r in rows}
        if any("evidence_from" in r and r["evidence_from"] is not None and not (isinstance(r["evidence_from"], str) and r["evidence_from"]) for r in rows):
            return "FAIL", "evidence_from 은 기록 id 문자열이어야 함"
        used = [r for r in rows if r.get("evidence_from") is not None]
        for r in used:
            s = by.get(r["evidence_from"])
            if s is None or s["id"] == r["id"] or s["ok"] is not True:
                return "FAIL", "증거 원본이 없거나 자기 자신이거나 성공 기록이 아님: %s" % r["id"]
            if _bundle(s) != _bundle(r):
                return "FAIL", "묶음이 다른 쌍이 증거로 쓰임: %s" % r["id"]
            if s["side"] == r["side"]:
                return "FAIL", "같은 쪽(side) 성공을 '다른 쪽 성공' 증거로 씀: %s" % r["id"]
            if _t(s["at"]) >= _t(r["at"]) or s["audit_id"] >= r["audit_id"]:
                return "FAIL", "증거 원본이 사용 기록보다 늦음: %s" % r["id"]
        srcs = [r["evidence_from"] for r in used]
        if len(set(srcs)) != len(srcs):
            return "FAIL", "한 원본을 여러 번 증거로 씀(원본 1건 = 증거 1건)"
        if len({_bundle(r) for r in used}) < 2:
            return "NOT_RUN", "증거 쌍이 쓰인 묶음이 2개 미만(증거와 무관한 묶음은 세지 않음)"
        return ("PASS", "같은 묶음·다른 주체(side) 증거 %d건(기준 %d), 다른 묶음 사용 0, 쓰인 묶음 %d개, 쓰인 주체 %s — 감사 줄 대조는 대표 attest" % (len(used), n, len({_bundle(r) for r in used}), "·".join(sorted({r["side"] for r in used} | {by[x]["side"] for x in srcs})))) if len(used) >= n \
            else ("NOT_RUN", "증거로 쓰인 기록 %d < %d" % (len(used), n))
    if kind == "c3_blame":
        if not _blame_rows_ok(rows):
            return "FAIL", "기록 형식 오류(결과 id/감사 ID 중복, 시각·번호 순서, 실패 기록 필수 칸 누락, 성공 기록에 귀책 등)"
        if not _unique_ids(rows):
            return "FAIL", "기록 id 없음/중복"
        fails = [r for r in rows if r["ok"] is False]
        if not fails:
            return "NOT_RUN", "실패 사건 0건"
        if any(r["worker_lost"] or r["hq_refused"] for r in fails):
            return "NOT_RUN", "실행기 정지(worker_lost)·HQ 갱신 거부(hq_refused) 행은 현재 hq_core 에 원천 감사가 없어 증거로 못 씀(서버 선행 과제): 그런 행 없이 다시 수집"
        for i, r in enumerate(rows):
            if r["ok"]:
                continue
            if rows[0]["outcome_id"] != 1 and r["at_ms"] - rows[0]["at_ms"] < base["blame_window_s"] * 1000:
                return "NOT_RUN", "기록 앞부분이 잘렸을 수 있음(첫 기록이 outcome_id 1 이 아니고 창 10분이 안 채워짐): 창 앞 10분을 포함해 다시 수집 %s" % r["id"]
            if r["blame"] not in base["blames"]:
                return "FAIL", "분류 없음/모르는 유형: %s" % r["id"]
            want = attribute(rows[:i], r, base)
            if r["blame"] != want:
                return "FAIL", "신고한 귀책(%s)이 원자료 재계산 결과(%s)와 다름: %s" % (r["blame"], want, r["id"])
            streak = 0
            for h in reversed(rows[:i]):
                if h["unit"] != r["unit"]:
                    continue
                if h["ok"]:
                    break
                streak += (h.get("blame") == "UNIT") + len(h.get("refused_audit_ids", []))
            streak += (r["blame"] == "UNIT") + len(r.get("refused_audit_ids", []))      # 거부된 보고도 연속 카운터를 올림(connect._fault)
            if r["isolated_dept"] and not (r["blame"] == "UNIT" and streak >= base["fault_limit"] and r["quarantine_audit_id"] is not None):
                return "FAIL", "부서 격리가 재계산 기준(UNIT 연속 %d회 이상)에 안 맞음: %s" % (base["fault_limit"], r["id"])
            if not r["isolated_dept"] and r["quarantine_audit_id"] is not None:
                return "FAIL", "격리 안 했다면서 격리 감사 ID 가 있음: %s" % r["id"]
        weak = sum(r["blame"] == "UNKNOWN" for r in fails)
        if len(fails) - weak < 1:
            return "NOT_RUN", "UNKNOWN 만 있음: 약한 증거로 보존만 하고 UNKNOWN 외 실제 분류가 1건 이상 있어야 PASS"
        return ("PASS", "실패 %d건(기준 %d, 그중 UNKNOWN %d건=약한 증거) 귀책 원자료 재계산 일치, 잘못된 격리 0, 출처 %s" % (len(fails), n, weak, src)) if len(fails) >= n \
            else ("NOT_RUN", "실패 %d < %d" % (len(fails), n))
    if kind == "c3_backoff":
        if not all(_is_int(e.get("reopen")) and isinstance(e.get("resource"), str) and e["resource"] for e in rows):
            return "FAIL", "재개방 번호가 정수가 아니거나 자원 이름이 없음"
        if not rows:
            return "NOT_RUN", "재개방 사건 0건"
        if not _unique_ints([e.get("audit_id") for e in rows]) or not _unique_ints([e["escalate_audit_id"] for e in rows if e.get("escalate_audit_id") is not None]):
            return "FAIL", "감사 ID 가 정수가 아니거나 중복"
        verdicts = []
        for res in sorted({e["resource"] for e in rows}):        # 재개방 횟수·쿨다운은 자원별로 센다(hq_core/connect.py)
            verdicts.append(_backoff_one(sorted((e for e in rows if e["resource"] == res), key=lambda e: e["reopen"]), base, res))
        for v, note in verdicts:
            if v == "FAIL":
                return v, note
        passed = [m for v, m in verdicts if v == "PASS"]
        return ("PASS", passed[0] + ", 출처 " + src) if passed else verdicts[0]
    if kind == "c3_time":
        if not rows:
            return "NOT_RUN", "청구서 0건"
        if not _unique_ids(rows):
            return "FAIL", "청구서 id 없음/중복"
        invs = [(b.get("provider"), b.get("account_ref"), b.get("invoice_id")) for b in rows]
        if not all(isinstance(x, str) and x.strip() for t in invs for x in t) or len(set(invs)) != len(invs):
            return "FAIL", "공급자·계정·청구서 ID 가 없거나 같은 청구서가 중복"
        if len({b.get("source_sha256") for b in rows}) != len(rows) or not all(re.fullmatch(r"[0-9a-f]{64}", str(b.get("source_sha256"))) for b in rows):
            return "FAIL", "청구서 원본 해시(source_sha256)가 없거나 형식 오류/중복"
        diverged = 0
        for b in rows:
            if not isinstance(b.get("billing_period"), str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}", b["billing_period"]):
                return "FAIL", "billing_period 형식 오류/누락"
            ts = [_t(b.get(k)) for k in ("reserved_at", "used_at", "settled_at", "cash_at")]       # 형식 오류는 ValueError → 호출부에서 FAIL
            if any(y < x for x, y in zip(ts, ts[1:])):
                return "FAIL", "예약·사용·정산·결제 시각이 순서대로가 아님: %s" % b["billing_period"]
            items = b.get("items")
            if not (isinstance(items, list) and items and all(isinstance(i, dict) and isinstance(i.get("month"), str)
                                                              and re.fullmatch(r"[0-9]{4}-[0-9]{2}", i["month"]) and _is_int(i.get("cents")) for i in items)
                    and _is_int(b.get("invoice_total_cents"))):
                return "FAIL", "청구서 항목(items: month·cents)과 합계(invoice_total_cents)가 없거나 형식 오류: %s" % b["billing_period"]
            recon = sum(i["cents"] for i in items) == b["invoice_total_cents"] and ts[1].strftime("%Y-%m") in {i["month"] for i in items}
            if "reconciled" in b and b["reconciled"] is not recon:
                return "FAIL", "신고한 reconciled 가 항목 재계산(합계 일치·사용 달 항목 있음) 결과와 다름: %s" % b["billing_period"]
            if len({t.strftime("%Y-%m") for t in ts}) > 1:
                diverged += 1
                if not recon:
                    return "FAIL", "달이 갈렸는데 항목 재계산이 안 맞음(합계 불일치 또는 사용 달 항목 없음): %s" % b["billing_period"]
        if len(rows) < n:
            return "NOT_RUN", "청구서 %d < %d" % (len(rows), n)
        return ("PASS", "청구서 %d건(기준 %d), 달이 갈린 사례 %d건 항목 재계산 일치" % (len(rows), n, diverged)) if diverged else ("NOT_RUN", "달이 갈리는 사례 없음(보존만 확인)")
    return "FAIL", "모르는 종류"


def _human_line(ledger, did):
    """결정 원장 줄이 있고 대표 본인의 선택이며 근거 메시지 id 가 있나(Claude 가 수동 기록한 줄이라도 actor 는 대표 선택을 가리켜야 함)."""
    if ledger is None or not isinstance(did, str):
        return False
    raw = ledger(did)
    try:
        line = json.loads(raw) if raw is not None else None
    except ValueError:
        return False
    return isinstance(line, dict) and isinstance(line.get("actor"), str) and line["actor"].startswith("사용자") \
        and isinstance(line.get("source_msg"), str) and line["source_msg"].startswith("cmsg_")


def _injection_ok(ledger, did, kind, rows):
    """주입 훈련 승인 줄: kind=c3_exit_injection, 허용 시간 범위[from_ms,to_ms]·자원 목록. 자료가 전부 그 안이어야 하고 줄의 시각이 첫 행보다 앞."""
    if not _human_line(ledger, did):
        return False
    line = json.loads(ledger(did))
    res, lo, hi = line.get("resources"), line.get("from_ms"), line.get("to_ms")
    if line.get("kind") != "c3_exit_injection" or not (isinstance(res, list) and res and all(isinstance(x, str) and x for x in res)) \
            or not (_nn(lo) and _nn(hi) and lo < hi) or not isinstance(line.get("at"), str):
        return False
    if not rows or _t(line["at"]).timestamp() > min(r["at_ms"] for r in rows) / 1000.0:
        return False
    return all(lo <= r["at_ms"] <= hi and (r.get("resource") in res or (kind == "c3_blame" and r.get("resource") is None)) for r in rows)


def _decision_ok(p, ledger):
    """대표 결정 원장의 한 줄에 params 가 묶여 있나: 줄 해시·시각·params 지문."""
    d = p.get("decision")
    if ledger is None or not (isinstance(d, dict) and isinstance(d.get("id"), str) and re.fullmatch(r"[0-9a-f]{64}", str(d.get("line_sha256")))):
        return False
    raw = ledger(d["id"])
    if raw is None or hashlib.sha256(raw).hexdigest() != d["line_sha256"]:
        return False
    line = json.loads(raw)
    body = {k: v for k, v in p.items() if k != "decision"}
    return _human_line(ledger, d["id"]) and isinstance(line, dict) and line.get("at") == p.get("decided_at") \
        and line.get("c3_exit_params_sha256") == hashlib.sha256(canonical(body)).hexdigest()


def evaluate(kind, facts, params, base, ledger=None):
    """-> (checks, status). checks ids = CHECKS; status = PASS/FAIL/NOT_RUN of the rule. A bad shape is FAIL."""
    def chk(i, ok, note):
        return {"id": i, "result": "PASS" if ok else "FAIL", "note": note}
    rows = facts.get("rows") if isinstance(facts, dict) else None
    shape_ok = isinstance(rows, list) and all(isinstance(r, dict) for r in rows)
    rows = rows if shape_ok else []
    p = params if isinstance(params, dict) else {}
    need = NEED.get(kind)
    ok_p = isinstance(p.get("decided_at"), str) and _ISO.fullmatch(p["decided_at"]) is not None \
        and (need is None or (type(p.get(need)) is int and p[need] >= 1))
    try:
        if ok_p:
            ok_p = _t(p["decided_at"]) >= _t(base["effective_at"])                  # 기준선 고정 뒤에 정한 값
        if ok_p and kind != "c3_time" and rows:
            ok_p = p["decided_at"] and _t(p["decided_at"]).timestamp() <= min(_row_ts(kind, r) for r in rows)      # 기준 숫자를 자료보다 먼저 정했나
    except (ValueError, TypeError):
        ok_p = False
    try:
        dec = bool(ok_p) and _decision_ok(p, ledger)
    except (ValueError, TypeError, OSError, AttributeError):
        dec = False
    try:
        since = _t(base["effective_at"]).timestamp()
        win = kind == "c3_time" or (bool(rows) and all(_row_ts(kind, r) >= since for r in rows))
    except (ValueError, TypeError):
        win = False
    try:
        status, note = ("FAIL", "자료 모양 오류(행이 객체가 아님)") if not shape_ok else \
            _rule(kind, rows, p, base, facts, ledger) if ok_p and dec else ("FAIL", "기준 숫자(params)가 없거나 형식 오류/기준선 고정 전/자료보다 늦게 정함/대표 결정 원장에 안 묶임")
    except (ValueError, TypeError, KeyError):
        status, note = "FAIL", "자료 모양 오류"
    return [chk("baseline_window", win, "모든 행이 기준 고정(effective_at) 뒤" if win else "기준 고정 전 행이 섞였거나 행이 없음"),
            chk("params", ok_p, "건수 기준이 있고 자료보다 먼저 정함" if ok_p else "건수 기준 없음/형식 오류/자료보다 늦음"),
            chk("decision", dec, "건수 기준이 대표 결정 원장 줄(줄 해시·시각·params 지문)에 묶임" if dec else "대표 결정 원장 줄과 안 맞거나 원장 없음"),
            chk("rule", status == "PASS", note)], status


def tool_sha():
    return hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def collect(kind, facts_raw, params, commit, stem="c3exit", ledger=None):
    if not commit_ok(commit):
        raise ValueError("기준 커밋이 없거나 병합된 기준 가지의 계보 밖")
    base, base_sha = load_baseline(commit)
    facts = json.loads(facts_raw)
    if not isinstance(facts, dict) or facts.get("contract") != CONTRACT or facts.get("kind") != kind \
            or not re.fullmatch(r"[0-9a-f]{64}", str(facts.get("env_fingerprint"))):
        raise ValueError("bad facts file")
    checks, status = evaluate(kind, facts, params, base, ledger)
    if status == "NOT_RUN":
        return None, checks[2]["note"]
    return {"tool": TOOL, "version": VERSION, "kind": kind, "commit": commit, "env": "c3-exit",
            "fingerprint": facts["env_fingerprint"], "source": facts.get("source"), "criteria_version": base["criteria_version"], "params": params,
            "checks": checks, "result": "PASS" if all(c["result"] == "PASS" for c in checks) else "FAIL",
            "provenance": {"baseline_sha256": base_sha, "facts_file": stem + ".facts.json", "facts_sha256": hashlib.sha256(facts_raw).hexdigest()},
            "human_receipt": "attest_signature", "limits": list(LIMITS), "tool_sha": tool_sha()}, checks[2]["note"]


def record(result_path, env_name, gate, register=None, inbox=None, verifier="user", replaces=None):
    inbox = Path(inbox or ROOT.parent / "ai-hq-inbox").resolve()
    p = Path(result_path).resolve()
    if inbox not in p.parents:
        raise ValueError("result file must be stored in ai-hq-inbox")
    raw = p.read_bytes()
    res = json.loads(raw)
    if not isinstance(res, dict) or res.get("tool") != TOOL or res.get("kind") not in KINDS or KINDS[res["kind"]] != gate \
            or res.get("result") not in ("PASS", "FAIL") or not re.fullmatch(r"[0-9a-f]{64}", str(res.get("fingerprint"))) \
            or not re.fullmatch(r"[0-9a-f]{40}", str(res.get("commit"))):
        raise ValueError("not a c3_exit_proof result for this gate")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", env_name):
        raise ValueError("environment name")
    reg = register if register is not None else json.loads((ROOT / "registry" / "stages.json").read_text(encoding="utf-8"))
    g = next((x for x in reg.get("gates", []) if x.get("id") == gate), None)
    if not isinstance((g or {}).get("accepts", {}).get(res["kind"]), list):
        raise ValueError("gate %s does not accept a %s result" % (gate, res["kind"]))
    return {"level": "real", "result": res["result"], "commit": res["commit"], "env": "%s@%s" % (env_name, res["fingerprint"]),
            "method": "tools/c3_exit_proof.py", "basis": "ai-hq-inbox:%s#%s" % (p.relative_to(inbox).as_posix(), hashlib.sha256(raw).hexdigest()),
            "verifier": verifier, "recheck": [BASELINE, "tools/c3_exit_proof.py"], "covers": [], "replaces": replaces}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="c3_exit_proof")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--kind", required=True, choices=sorted(k[3:] for k in KINDS))
    for a in ("--facts", "--params", "--commit", "--out"):
        c.add_argument(a, required=True)
    c.add_argument("--decisions", default=str(ROOT.parent / "ai-hq-inbox" / "decisions"))
    r = sub.add_parser("record")
    for a in ("--result", "--env-name", "--gate"):
        r.add_argument(a, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "collect":
        out = Path(a.out)
        if out.exists() or not SAFE_NAME.fullmatch(out.stem) or out.with_name(out.stem + ".facts.json").exists():
            sys.exit("결과 파일은 새 파일로, 이름은 영문·숫자·.-_ 만")
        facts_raw = Path(a.facts).read_bytes()
        obj, note = collect("c3_" + a.kind, facts_raw, json.loads(Path(a.params).read_text(encoding="utf-8")), a.commit, stem=out.stem, ledger=ledger_from_dir(a.decisions))
        if obj is None:
            print("NOT_RUN: %s — 파일을 만들지 않음" % note)
            return 3
        raw = (json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()
        files = [(out.with_name(out.stem + ".facts.json"), facts_raw), (out, raw)]
        for path, data in files:
            path.with_name(path.name + ".tmp").write_bytes(data)
        for path, _ in files:
            path.with_name(path.name + ".tmp").replace(path)
        print("%s %s sha256=%s (%s)" % (obj["kind"], obj["result"], hashlib.sha256(raw).hexdigest(), note))
        return 0 if obj["result"] == "PASS" else 1
    print(json.dumps({"gate": a.gate, "record": record(a.result, a.env_name, a.gate)}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
