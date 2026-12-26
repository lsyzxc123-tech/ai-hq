"""G-P8-ALERT 증거 도구: 예약 연결·알림 전달을 GitHub Actions 공개 기록으로 확인한다 (Claude, 2026-12-26).

기계가 확인하는 것 (결과 파일 checks)
  schedule_recent  hq-watcher 최근 예약 실행 N회가 전부 성공이고 간격이 기한 안
  schedule_owner   그 예약 실행의 실행 계정이 지정한 소유자 (GitHub 는 예약 실패 메일을 이 계정에 보낸다)
  drill_failed     수동 훈련 실행이 '일부러 실패' 로 끝났다 (앞 단계 성공, 훈련 단계만 실패)
기계가 모르는 것 = 대표가 메일을 실제로 받았는가. 결과 파일은 이를 human_receipt 에 "attest_signature" 로만 적고,
받았다는 사실은 대표가 이 파일에 attest 서명할 때만 증거가 된다 (서명이 없으면 gates.py 가 인정하지 않음).
한계(limits)는 결과 파일에 항상 적는다: 이 경로는 GitHub 작업 실패만 다루고, A1 서버 자체 경보는 다루지 않는다.
네트워크·비밀값 없음: 입력은 `gh api` 로 받아 둔 공개 JSON 파일 (실행 목록, 훈련 실행의 작업 목록).

  python tools/alert_proof.py collect --runs R.json --jobs J.json --drill-run ID --owner LOGIN --commit SHA --out FILE
  python tools/alert_proof.py record --result ai-hq-inbox/<경로> --env-name NAME --gate G --covers V7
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
TOOL = "alert_proof"
VERSION = 1
WORKFLOW = ".github/workflows/hq-watcher.yml"
OK_STEP = "예약 작업 회차 기록 확인"
DRILL_STEP = "알림 전달 훈련"
MIN_RUNS = 6
MAX_GAP_H = 13       # cron 31 2,8,14: 가장 긴 간격 12시간 + 여유
LIMITS = ("이 경로는 GitHub 작업 실패 알림만 증명한다. A1 서버 자체 경보(디스크·실행기 정지)는 외부로 안 나가며 이 증거에 포함되지 않는다.",
          "메일 수신은 기계가 모른다: 대표의 attest 서명만이 수신 확인이다.")


def _t(s):
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def workflow_fingerprint(commit):
    out = subprocess.run(["git", "-C", str(ROOT), "show", commit + ":" + WORKFLOW], capture_output=True, timeout=30)
    if out.returncode != 0:
        raise ValueError("workflow file not found at commit")
    return hashlib.sha256(out.stdout.replace(b"\r\n", b"\n")).hexdigest()


def evaluate(runs, jobs, drill_run, owner):
    """-> list of {id, result, note}. Never raises on odd input: a bad shape is a FAIL."""
    def chk(i, ok, note):
        return {"id": i, "result": "PASS" if ok else "FAIL", "note": note}
    items = runs.get("workflow_runs") if isinstance(runs, dict) else None
    items = [r for r in items if isinstance(r, dict)] if isinstance(items, list) else []
    sched = sorted((r for r in items if r.get("event") == "schedule"), key=lambda r: r.get("created_at", ""), reverse=True)[:MIN_RUNS]
    ok_sched, note = False, "예약 실행 %d회 (최소 %d)" % (len(sched), MIN_RUNS)
    try:
        if len(sched) >= MIN_RUNS and all(r.get("conclusion") == "success" and r.get("status") == "completed" for r in sched):
            ts = sorted(_t(r["created_at"]) for r in sched)
            gaps = [(b - a).total_seconds() / 3600 for a, b in zip(ts, ts[1:])]
            ok_sched, note = max(gaps) <= MAX_GAP_H, "최근 %d회 전부 성공, 가장 긴 간격 %.1f시간" % (len(sched), max(gaps))
        elif len(sched) >= MIN_RUNS:
            note = "실패·미완료 실행이 있음"
    except (KeyError, ValueError, TypeError):
        note = "시각을 읽지 못함"
    own = bool(sched) and bool(owner) and all((r.get("actor") or {}).get("login") == owner for r in sched)
    d = next((r for r in items if r.get("id") == drill_run), None)
    steps = {}
    for j in (jobs.get("jobs", []) if isinstance(jobs, dict) else []):
        for s in (j.get("steps", []) if isinstance(j, dict) else []):
            if isinstance(s, dict) and isinstance(s.get("name"), str):
                steps[s["name"]] = s.get("conclusion")
    okk = [c for n, c in steps.items() if n.startswith(OK_STEP)]
    drl = [c for n, c in steps.items() if n.startswith(DRILL_STEP)]
    drill = bool(d) and d.get("event") == "workflow_dispatch" and d.get("conclusion") == "failure" \
        and okk == ["success"] and drl == ["failure"]
    return [chk("schedule_recent", ok_sched, note),
            chk("schedule_owner", own, "예약 실행 계정이 소유자와 같음" if own else "소유자와 다르거나 확인 못 함"),
            chk("drill_failed", drill, "훈련 실행이 일부러 실패로 끝남" if drill else "훈련 실행 조건 불충분")]


def collect(runs, jobs, drill_run, owner, commit):
    checks = evaluate(runs, jobs, drill_run, owner)
    return {"tool": TOOL, "version": VERSION, "kind": "alert", "commit": commit, "env": "github-actions-hq",
            "fingerprint": workflow_fingerprint(commit), "drill_run": drill_run, "checks": checks,
            "result": "PASS" if all(c["result"] == "PASS" for c in checks) else "FAIL",
            "human_receipt": "attest_signature", "limits": list(LIMITS), "tool_sha": tool_sha()}


def tool_sha():
    return hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def record(result_path, env_name, gate, covers, register=None, inbox=None, verifier="user", replaces=None):
    inbox = Path(inbox or ROOT.parent / "ai-hq-inbox").resolve()
    p = Path(result_path).resolve()
    if inbox not in p.parents:
        raise ValueError("result file must be stored in ai-hq-inbox")
    raw = p.read_bytes()
    res = json.loads(raw)
    if not isinstance(res, dict) or res.get("tool") != TOOL or res.get("kind") != "alert" \
            or res.get("result") not in ("PASS", "FAIL") or not re.fullmatch(r"[0-9a-f]{64}", str(res.get("fingerprint"))) \
            or not re.fullmatch(r"[0-9a-f]{40}", str(res.get("commit"))):
        raise ValueError("not an alert_proof result")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", env_name):
        raise ValueError("environment name")
    reg = register if register is not None else json.loads((ROOT / "registry" / "stages.json").read_text(encoding="utf-8"))
    g = next((x for x in reg.get("gates", []) if x.get("id") == gate), None)
    allowed = (g or {}).get("accepts", {}).get("alert")
    if not isinstance(allowed, list) or set(covers) - set(allowed):
        raise ValueError("gate %s does not accept an alert result for %s" % (gate, ",".join(covers) or "-"))
    return {"level": "real", "result": res["result"], "commit": res["commit"], "env": "%s@%s" % (env_name, res["fingerprint"]),
            "method": "tools/alert_proof.py", "basis": "ai-hq-inbox:%s#%s" % (p.relative_to(inbox).as_posix(), hashlib.sha256(raw).hexdigest()),
            "verifier": verifier, "recheck": [WORKFLOW, "tools/alert_proof.py"], "covers": list(covers), "replaces": replaces}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="alert_proof")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    for a in ("--runs", "--jobs", "--owner", "--commit", "--out"):
        c.add_argument(a, required=True)
    c.add_argument("--drill-run", type=int, required=True)
    r = sub.add_parser("record")
    r.add_argument("--result", required=True)
    r.add_argument("--env-name", required=True)
    r.add_argument("--gate", required=True)
    r.add_argument("--covers", nargs="*", default=[])
    a = ap.parse_args(argv)
    if a.cmd == "collect":
        out = Path(a.out)
        if out.exists():
            sys.exit("결과 파일은 새 파일로 (--out)")
        obj = collect(json.loads(Path(a.runs).read_text("utf-8")), json.loads(Path(a.jobs).read_text("utf-8")),
                      a.drill_run, a.owner, a.commit)
        raw = (json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()
        out.write_bytes(raw)
        print("alert %s sha256=%s" % (obj["result"], hashlib.sha256(raw).hexdigest()))
        return 0 if obj["result"] == "PASS" else 1
    print(json.dumps({"gate": a.gate, "record": record(a.result, a.env_name, a.gate, a.covers)}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
