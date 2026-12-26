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
          "건수 기준은 대표 결정이며 이 도구가 정하지 않는다.")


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
        and isinstance(b.get("blames"), list) and all(type(b.get(k)) is int and b[k] > 0 for k in ("backoff_window_s", "backoff_cap_s", "escalate_after", "evidence_ttl_hours"))
    if not ok:
        raise ValueError("bad baseline")
    _t(b["effective_at"])
    return b, hashlib.sha256(json.dumps(b, sort_keys=True).encode()).hexdigest()


def _bundle(r):
    return tuple(r.get(k) for k in ("kind", "model", "runner", "size", "limit"))


def _rule(kind, rows, p, base):
    """-> (PASS|FAIL|NOT_RUN, note). Never raises on a bad shape (FAIL)."""
    n = p.get(NEED[kind]) if NEED[kind] else 0
    if kind == "c3_evidence":
        by = {r.get("id"): r for r in rows}
        if len(by) != len(rows):
            return "FAIL", "같은 기록 id 가 두 번 이상"
        used = [r for r in rows if r.get("evidence_from")]
        if len({_bundle(r) for r in rows}) < 2:
            return "NOT_RUN", "묶음이 1개뿐 = 비교 불가"
        for r in used:
            s = by.get(r["evidence_from"])
            if s is None or s.get("ok") is not True:
                return "FAIL", "증거 원본이 없거나 성공 기록이 아님: %s" % r.get("id")
            if _bundle(s) != _bundle(r):
                return "FAIL", "묶음이 다른 쌍이 증거로 쓰임: %s" % r.get("id")
        return ("PASS", "같은 묶음 증거 %d건(기준 %d), 다른 묶음 사용 0" % (len(used), n)) if len(used) >= n else ("NOT_RUN", "증거로 쓰인 기록 %d < %d" % (len(used), n))
    if kind == "c3_blame":
        fails = [r for r in rows if r.get("ok") is False]
        if not fails:
            return "NOT_RUN", "실패 사건 0건"
        for r in fails:
            if r.get("blame") not in base["blames"]:
                return "FAIL", "분류 없음/모르는 유형: %s" % r.get("id")
            if r["blame"] in ("RESOURCE", "UNKNOWN") and r.get("isolated_dept") is not False:
                return "FAIL", "RESOURCE/UNKNOWN 이 부서 격리로 이어졌거나 격리 여부 미기록: %s" % r.get("id")
        return ("PASS", "실패 %d건(기준 %d) 전부 분류, 잘못된 격리 0" % (len(fails), n)) if len(fails) >= n else ("NOT_RUN", "실패 %d < %d" % (len(fails), n))
    if kind == "c3_backoff":
        ev = sorted(rows, key=lambda e: e.get("reopen", 0))
        if not ev:
            return "NOT_RUN", "재개방 사건 0건"
        if [e.get("reopen") for e in ev] != list(range(1, len(ev) + 1)):
            return "FAIL", "재개방 번호가 1부터 이어지지 않음"
        cap, prev = base["backoff_cap_s"], None
        for e in ev:
            c = e.get("cooldown_s")
            if type(c) is not int or c <= 0:
                return "FAIL", "쿨다운 값 오류"
            if prev is not None and ((prev < cap and c <= prev) or (prev >= cap and c != cap)):
                return "FAIL", "쿨다운이 규칙대로 늘지 않음 reopen=%d" % e["reopen"]
            prev = c
        if (_t(ev[-1]["at"]) - _t(ev[0]["at"])).total_seconds() > base["backoff_window_s"]:
            return "NOT_RUN", "재개방이 6시간 창 밖에 퍼져 있음"
        esc = [e for e in ev if "circuit_escalate" in (e.get("audit") or [])]
        k = base["escalate_after"]
        if len(ev) < k:
            return "NOT_RUN", "%d번째 재개방까지 안 감(%d회)" % (k, len(ev))
        if not esc or min(e["reopen"] for e in esc) != k:
            return "FAIL", "%d번째에 circuit_escalate 감사가 없거나 다른 때 발생" % k
        return "PASS", "쿨다운 규칙대로 증가 %d회, %d번째에 escalate" % (len(ev), k)
    if kind == "c3_time":
        if not rows:
            return "NOT_RUN", "청구서 0건"
        diverged = 0
        for b in rows:
            ts = [b.get(k) for k in ("reserved_at", "used_at", "settled_at", "cash_at")]
            if not b.get("billing_period") or not isinstance(b.get("cash_at"), str) or not b["cash_at"] or any(not isinstance(t, str) or len(t) < 7 for t in ts):
                return "FAIL", "billing_period/cash_at 또는 시각 누락"
            if len({t[:7] for t in ts}) > 1:
                diverged += 1
                if b.get("reconciled") is not True:
                    return "FAIL", "달이 갈렸는데 대조 결과 없음: %s" % b["billing_period"]
        if len(rows) < n:
            return "NOT_RUN", "청구서 %d < %d" % (len(rows), n)
        return ("PASS", "청구서 %d건(기준 %d), 달이 갈린 사례 %d건 대조 확인" % (len(rows), n, diverged)) if diverged else ("NOT_RUN", "달이 갈리는 사례 없음(보존만 확인)")
    return "FAIL", "모르는 종류"


def evaluate(kind, facts, params, base):
    """-> (checks, status). checks ids = CHECKS; status = PASS/FAIL/NOT_RUN of the rule. A bad shape is FAIL."""
    def chk(i, ok, note):
        return {"id": i, "result": "PASS" if ok else "FAIL", "note": note}
    rows = facts.get("rows") if isinstance(facts, dict) else None
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    p = params if isinstance(params, dict) else {}
    need = NEED.get(kind)
    ok_p = isinstance(p.get("decided_at"), str) and _ISO.fullmatch(p["decided_at"]) is not None \
        and (need is None or (type(p.get(need)) is int and p[need] >= 1))
    try:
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
        status, note = _rule(kind, rows, p, base) if ok_p else ("FAIL", "기준 숫자(params)가 없거나 자료보다 늦게 정함")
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
