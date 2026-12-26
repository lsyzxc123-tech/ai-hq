"""C3 종료 4관문 증거 도구 (Claude, 2026-12-26): G-P5-EVIDENCE·G-P5-BLAME·G-P5-BACKOFF·G-P6-TIME.

입력 = 사실 파일(JSON, 행 목록): 그림자 실행기·Hub 감사 기록 또는 청구서에서 뽑은 것. 이 도구는 네트워크·비밀값을 쓰지 않는다.
기준 = registry/c3_exit_baseline.json (커밋에서 읽음, 명령줄 값 아님). 건수(N)는 이 저장소에 없다: --params 파일(비공개)에서 받아
결과에 그대로 적고, decided_at 이 자료보다 늦으면 PASS 가 안 된다(결과 보기 전 고정).
판정: PASS / FAIL / NOT_RUN. NOT_RUN(자료 부족·사건 0건)은 파일을 만들지 않고 종료 3. 값이 없으면 PASS 가 안 된다.
  python tools/c3_exit_proof.py collect --kind blame --facts F.json --params P.json --commit SHA --out FILE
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
VERSION = 1
BASELINE = "registry/c3_exit_baseline.json"
KINDS = {"c3_evidence": "G-P5-EVIDENCE", "c3_blame": "G-P5-BLAME", "c3_backoff": "G-P5-BACKOFF", "c3_time": "G-P6-TIME"}
CHECKS = ("baseline_window", "params", "rule")
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")
_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
NEED = {"c3_evidence": "n_evidence", "c3_blame": "n_blame", "c3_time": "n_time", "c3_backoff": None}
LIMITS = ("이 도구는 사실 파일의 내용만 판정한다. 사실 파일이 실제 실행기·청구서에서 나왔다는 것은 사람이 attest 서명으로 확인한다.",
          "재개방 사이 시간 간격(쿨다운 경과)은 검사하지 않는다: 사실 파일의 실물 여부는 대표 attest 서명이 보증한다.",
          "건수 기준과 params.decided_at 은 자기 신고다: 이 도구는 시각 순서만 확인하고, 실제로 결과 전에 정했는지는 대표 서명·결정 기록이 보증한다.")


def _t(s):
    if not isinstance(s, str) or not _ISO.fullmatch(s):
        raise ValueError("time")
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def _git(commit, path):
    out = subprocess.run(["git", "-C", str(ROOT), "show", commit + ":" + path], capture_output=True, timeout=30)
    if out.returncode != 0:
        raise ValueError("file not found at commit: " + path)
    return out.stdout.replace(b"\r\n", b"\n")


def load_baseline(commit):
    b = json.loads(_git(commit, BASELINE))
    ok = isinstance(b, dict) and b.get("criteria_version") == "v1" and isinstance(b.get("effective_at"), str) \
        and isinstance(b.get("blames"), list) and all(type(b.get(k)) is int and b[k] > 0 for k in ("backoff_window_s", "backoff_cap_s", "backoff_base_s", "escalate_after", "evidence_ttl_hours"))
    if not ok:
        raise ValueError("bad baseline")
    _t(b["effective_at"])
    return b, hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest()


def _bundle(r):
    return tuple(r.get(k) for k in ("kind", "model", "runner", "size", "limit"))


def _is_int(x):
    return type(x) is int


def _bundle_ok(r):
    return all(isinstance(r.get(k), str) and r[k] for k in ("kind", "model", "runner")) and all(_is_int(r.get(k)) and r[k] > 0 for k in ("size", "limit"))


def _unique_ids(rows):
    ids = [r.get("id") for r in rows]
    return all(type(i) is str and i for i in ids) and len(set(ids)) == len(ids)


def _backoff_one(ev, base, res=""):
    """One resource's reopen list (sorted by number). Window edge as hq_core/connect.py: a reopen counts only if strictly inside the window."""
    if [e["reopen"] for e in ev] != list(range(1, len(ev) + 1)):
        return "FAIL", "재개방 번호가 1부터 이어지지 않음"
    k = base["escalate_after"]
    for e in ev:
        want = min(base["backoff_base_s"] * 2 ** (e["reopen"] - 1), base["backoff_cap_s"])
        if type(e.get("cooldown_s")) is not int or e["cooldown_s"] != want:
            return "FAIL", "쿨다운이 규칙(첫 쿨다운×2^k, 상한)과 다름 reopen=%d" % e["reopen"]
        if ("circuit_escalate" in e["audit"]) != (e["reopen"] >= k):
            return "FAIL", "circuit_escalate 감사가 %d번째부터 매번 있어야 하고 그 전엔 없어야 함 reopen=%d" % (k, e["reopen"])
    ts = [_t(e["at"]) for e in ev]
    if any(b <= a for a, b in zip(ts, ts[1:])):
        return "FAIL", "재개방 시각이 번호 순서대로 늘지 않음"
    if (ts[-1] - ts[0]).total_seconds() >= base["backoff_window_s"]:
        return "NOT_RUN", "재개방이 6시간 창 밖에 퍼져 있음(창 안에서 연속 1~n 번만 인정)"
    if len(ev) < k:
        return "NOT_RUN", "%d번째 재개방까지 안 감(%d회)" % (k, len(ev))
    return "PASS", "자원 %s: 쿨다운 규칙대로 %d회, %d번째부터 escalate" % (res, len(ev), k)


def _rule(kind, rows, p, base):
    """-> (PASS|FAIL|NOT_RUN, note). Rows are already known to be dicts. Anything malformed is FAIL, never skipped."""
    n = p.get(NEED[kind]) if NEED[kind] else 0
    if kind == "c3_evidence":
        if not _unique_ids(rows) or not all(type(r.get("ok")) is bool and _bundle_ok(r) for r in rows):
            return "FAIL", "기록 id 없음/중복, ok 가 참거짓이 아님, 묶음 칸 형식 오류"
        by = {r["id"]: r for r in rows}
        if any("evidence_from" in r and r["evidence_from"] is not None and not (isinstance(r["evidence_from"], str) and r["evidence_from"]) for r in rows):
            return "FAIL", "evidence_from 은 기록 id 문자열이어야 함"
        used = [r for r in rows if r.get("evidence_from") is not None]
        if len({_bundle(r) for r in rows}) < 2:
            return "NOT_RUN", "묶음이 1개뿐 = 비교 불가"
        for r in used:
            s = by.get(r["evidence_from"])
            if s is None or s["id"] == r["id"] or s["ok"] is not True:
                return "FAIL", "증거 원본이 없거나 자기 자신이거나 성공 기록이 아님: %s" % r["id"]
            if _bundle(s) != _bundle(r):
                return "FAIL", "묶음이 다른 쌍이 증거로 쓰임: %s" % r["id"]
            if _t(s["at"]) >= _t(r["at"]):
                return "FAIL", "증거 원본이 사용 기록보다 늦음: %s" % r["id"]
        srcs = [r["evidence_from"] for r in used]
        if len(set(srcs)) != len(srcs):
            return "FAIL", "한 원본을 여러 번 증거로 씀(원본 1건 = 증거 1건)"
        return ("PASS", "같은 묶음 증거 %d건(기준 %d), 다른 묶음 사용 0" % (len(used), n)) if len(used) >= n else ("NOT_RUN", "증거로 쓰인 기록 %d < %d" % (len(used), n))
    if kind == "c3_blame":
        if not _unique_ids(rows) or not all(type(r.get("ok")) is bool for r in rows):
            return "FAIL", "기록 id 없음/중복, ok 가 참거짓이 아님"
        if any(r["ok"] is True and r.get("blame") is not None for r in rows):
            return "FAIL", "성공 기록에 귀책이 붙어 있음"
        fails = [r for r in rows if r["ok"] is False]
        if not fails:
            return "NOT_RUN", "실패 사건 0건"
        for r in fails:
            if r.get("blame") not in base["blames"]:
                return "FAIL", "분류 없음/모르는 유형: %s" % r["id"]
            if r["blame"] in ("RESOURCE", "UNKNOWN", "EXECUTOR") and r.get("isolated_dept") is not False:
                return "FAIL", "RESOURCE/UNKNOWN/EXECUTOR 이 부서 격리로 이어졌거나 격리 여부 미기록: %s" % r["id"]
        return ("PASS", "실패 %d건(기준 %d) 전부 분류, 잘못된 격리 0" % (len(fails), n)) if len(fails) >= n else ("NOT_RUN", "실패 %d < %d" % (len(fails), n))
    if kind == "c3_backoff":
        if not all(_is_int(e.get("reopen")) and isinstance(e.get("audit"), list) and all(isinstance(a, str) for a in e["audit"])
                   and isinstance(e.get("resource"), str) and e["resource"] for e in rows):
            return "FAIL", "재개방 번호가 정수가 아니거나 감사 칸이 목록이 아니거나 자원 이름이 없음"
        if not rows:
            return "NOT_RUN", "재개방 사건 0건"
        verdicts = []
        for res in sorted({e["resource"] for e in rows}):        # 재개방 횟수·쿨다운은 자원별로 센다(hq_core/connect.py)
            verdicts.append(_backoff_one(sorted((e for e in rows if e["resource"] == res), key=lambda e: e["reopen"]), base, res))
        for v, note in verdicts:
            if v == "FAIL":
                return v, note
        passed = [n for v, n in verdicts if v == "PASS"]
        return ("PASS", passed[0]) if passed else verdicts[0]
    if kind == "c3_time":
        if not rows:
            return "NOT_RUN", "청구서 0건"
        if not _unique_ids(rows):
            return "FAIL", "청구서 id 없음/중복"
        diverged = 0
        for b in rows:
            if not isinstance(b.get("billing_period"), str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}", b["billing_period"]):
                return "FAIL", "billing_period 형식 오류/누락"
            ts = [_t(b.get(k)) for k in ("reserved_at", "used_at", "settled_at", "cash_at")]       # 형식 오류는 ValueError → 호출부에서 FAIL
            if any(y < x for x, y in zip(ts, ts[1:])):
                return "FAIL", "예약·사용·정산·결제 시각이 순서대로가 아님: %s" % b["billing_period"]
            if len({t.strftime("%Y-%m") for t in ts}) > 1:
                diverged += 1
                if b.get("reconciled") is not True or not isinstance(b.get("reconciled_note"), str) or not b["reconciled_note"].strip():
                    return "FAIL", "달이 갈렸는데 대조 결과(reconciled·reconciled_note)가 없음: %s" % b["billing_period"]
        if len(rows) < n:
            return "NOT_RUN", "청구서 %d < %d" % (len(rows), n)
        return ("PASS", "청구서 %d건(기준 %d), 달이 갈린 사례 %d건 대조 확인" % (len(rows), n, diverged)) if diverged else ("NOT_RUN", "달이 갈리는 사례 없음(보존만 확인)")
    return "FAIL", "모르는 종류"


def evaluate(kind, facts, params, base):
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
            ok_p = _t(p["decided_at"]) <= min(_t(r.get("at")) for r in rows)      # 기준 숫자를 자료보다 먼저 정했나
    except (ValueError, TypeError):
        ok_p = False
    try:
        since = _t(base["effective_at"])
        win = kind == "c3_time" or (bool(rows) and all(_t(r.get("at")) >= since for r in rows))
    except (ValueError, TypeError):
        win = False
    try:
        status, note = ("FAIL", "자료 모양 오류(행이 객체가 아님)") if not shape_ok else \
            _rule(kind, rows, p, base) if ok_p else ("FAIL", "기준 숫자(params)가 없거나 형식 오류/기준선 고정 전/자료보다 늦게 정함")
    except (ValueError, TypeError, KeyError):
        status, note = "FAIL", "자료 모양 오류"
    return [chk("baseline_window", win, "모든 행이 기준 고정(effective_at) 뒤" if win else "기준 고정 전 행이 섞였거나 행이 없음"),
            chk("params", ok_p, "건수 기준이 있고 자료보다 먼저 정함" if ok_p else "건수 기준 없음/형식 오류/자료보다 늦음"),
            chk("rule", status == "PASS", note)], status


def tool_sha():
    return hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def collect(kind, facts_raw, params, commit, stem="c3exit"):
    base, base_sha = load_baseline(commit)
    facts = json.loads(facts_raw)
    if not isinstance(facts, dict) or facts.get("contract") != "hq.c3.exit.facts.v1" or facts.get("kind") != kind \
            or not re.fullmatch(r"[0-9a-f]{64}", str(facts.get("env_fingerprint"))):
        raise ValueError("bad facts file")
    checks, status = evaluate(kind, facts, params, base)
    if status == "NOT_RUN":
        return None, checks[2]["note"]
    return {"tool": TOOL, "version": VERSION, "kind": kind, "commit": commit, "env": "c3-exit",
            "fingerprint": facts["env_fingerprint"], "criteria_version": base["criteria_version"], "params": params,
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
    r = sub.add_parser("record")
    for a in ("--result", "--env-name", "--gate"):
        r.add_argument(a, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "collect":
        out = Path(a.out)
        if out.exists() or not SAFE_NAME.fullmatch(out.stem) or out.with_name(out.stem + ".facts.json").exists():
            sys.exit("결과 파일은 새 파일로, 이름은 영문·숫자·.-_ 만")
        facts_raw = Path(a.facts).read_bytes()
        obj, note = collect("c3_" + a.kind, facts_raw, json.loads(Path(a.params).read_text(encoding="utf-8")), a.commit, stem=out.stem)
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
