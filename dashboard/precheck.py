"""3시간 예약 작업 사전 점검 (사용량 아끼기).

공개 ai-hq 의 무료 Actions(`hq-precheck.yml`)가 예약 작업보다 먼저 돌아 처리할 것이 있는지 센다.
- 사이트 지시: 보관함 orders.jsonl 의 대기·처리 중
- 새 보고서: 명부의 비공개 저장소 + 보관함 reports/ (reports.py 와 같은 기준)
- 승인 버튼: ai-hq decisions.csv 의 PR 마다 마지막 줄이 `처리 대기` 이거나 처리일이 된 `예약`
결과는 비공개 보관함의 `precheck.json` 에 숫자만 쓴다 (내용이 바뀔 때만 커밋 → 빈 회차에는 커밋 없음).
claude.ai 대시보드 저장 칸은 Actions 가 못 읽으므로 예약 작업이 직접 본다.

예약 작업(Claude)은 첫 단계에서 `python dashboard/precheck.py gate` 하나만 돌린다.
- 최근 100분 안에 성공한 사전 점검 실행이 있고 세 수가 모두 0 이면 "처리할 것 없음" (종료 코드 0)
- 아니면 "할 일 있음 …" 또는 "사전 점검 없음/오래됨 → 전체 확인" (종료 코드 10) — 원래 순서대로 전부 본다
- 사전 점검이 못 읽은 저장소(보관함 포함)가 있으면 전체 확인 (놓치지 않는 쪽)

실행:
  python dashboard/precheck.py count            # 세 수 JSON 출력 (Actions)
  python dashboard/precheck.py write            # 보관함 precheck.json 에 씀, 바뀌었으면 "changed" 출력
  python dashboard/precheck.py gate             # 예약 작업 첫 단계
"""
import argparse
import csv
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import orders  # noqa: E402
import reports  # noqa: E402

OWNER = "lsyzxc123-tech"
HQ_REPO = "ai-hq"
WORKFLOW = "hq-precheck.yml"
FLAG = "precheck.json"
DECISIONS = HERE / "decisions.csv"
MAX_AGE_MIN = 100
KST = timezone(timedelta(hours=9))


def decisions_due(path=DECISIONS, today=None):
    """PR 마다 마지막 줄이 처리 대기이거나, 처리일(note 의 '처리일 YYYY-MM-DD')이 오늘(KST) 이전인 예약."""
    today = today or datetime.now(KST).strftime("%Y-%m-%d")
    last = {}
    if path.exists():
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                last[(r.get("repo"), r.get("number"))] = r
    n = 0
    for r in last.values():
        st = (r.get("status") or "").strip()
        if st == "처리 대기":
            n += 1
        elif st == "예약":
            note = r.get("note") or ""
            i = note.find("처리일 ")
            day = note[i + 4:i + 14] if i >= 0 else ""
            if not day or day <= today:  # 처리일을 못 읽으면 사람이 보게 센다
                n += 1
    return n


def count():
    """{orders, reports, decisions, unreadable}. 보관함을 못 받았으면 unreadable 에 보관함이 들어간다."""
    lost = []
    if (orders.INBOX / ".git").exists() or orders.PATH.exists():
        pend = sum(o["status"] in orders.OPEN for o in orders.current())
    else:
        pend, lost = 0, [reports.INBOX_REPO]
    listing = {}
    for repo, is_public in reports.targets():
        if is_public or repo in lost:  # 공개 저장소의 보고서는 공개 점검이 잡는다
            continue
        files = reports.list_reports(repo)
        if files is None:
            lost.append(repo)
        else:
            listing[repo] = files
    new = reports.find_new(listing, reports.seen())
    return {"orders": pend, "reports": len(new), "decisions": decisions_due(), "unreadable": sorted(lost)}


def write():
    data = count()
    p = orders.INBOX / FLAG
    text = json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n"
    old = p.read_text(encoding="utf-8") if p.exists() else ""
    if old != text:
        p.write_text(text, encoding="utf-8")
        print("changed")


def _gh(path, raw=False):
    cmd = ["gh", "api", "-X", "GET", path]
    if raw:
        cmd += ["-H", "Accept: application/vnd.github.raw"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        return None
    return out.stdout if raw else json.loads(out.stdout)


def decide(flag, run, now=None):
    """→ (끝내도 되는지, 한 줄). run = 최근 성공한 사전 점검 실행 {updated_at}."""
    now = now or datetime.now(timezone.utc)
    if not run:
        return False, "사전 점검 없음 → 전체 확인"
    at = datetime.strptime(run["updated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if now - at > timedelta(minutes=MAX_AGE_MIN):
        return False, f"사전 점검 오래됨 ({int((now - at).total_seconds() // 60)}분 전) → 전체 확인"
    if not isinstance(flag, dict) or not all(isinstance(flag.get(k), int) for k in ("orders", "reports", "decisions")):
        return False, "사전 점검 결과 못 읽음 → 전체 확인"
    lost = flag.get("unreadable")
    if lost is None or lost:
        return False, f"사전 점검이 못 읽은 저장소 {','.join(lost or ['?'])} → 전체 확인"
    total = flag["orders"] + flag["reports"] + flag["decisions"]
    if total == 0:
        return True, "처리할 것 없음"
    return False, f"할 일 있음: 지시 {flag['orders']} · 보고서 {flag['reports']} · 승인 {flag['decisions']}"


def gate():
    runs = _gh(f"repos/{OWNER}/{HQ_REPO}/actions/workflows/{WORKFLOW}/runs?status=success&per_page=1")
    run = ((runs or {}).get("workflow_runs") or [None])[0]
    flag = None
    raw = _gh(f"repos/{OWNER}/{reports.INBOX_REPO}/contents/{FLAG}", raw=True)
    if raw:
        try:
            flag = json.loads(raw)
        except json.JSONDecodeError:
            flag = None
    ok, line = decide(flag, run)
    print(line)
    return 0 if ok else 10


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["count", "write", "gate"])
    a = ap.parse_args(argv)
    if a.cmd == "count":
        print(json.dumps(count(), ensure_ascii=False))
    elif a.cmd == "write":
        write()
    else:
        try:
            code = gate()
        except Exception as e:  # 어떤 오류든 놓치지 않는 쪽 = 전체 확인
            print(f"사전 점검 확인 오류 ({type(e).__name__}) → 전체 확인")
            code = 10
        sys.exit(code)


if __name__ == "__main__":
    main()
