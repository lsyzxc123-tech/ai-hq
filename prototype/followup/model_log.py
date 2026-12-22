"""모델 선택 기록(model-select/log.jsonl) 기록·검사 도구 (격리 시제품, 덧붙이기만, effect=none).

12-17 이후 기록이 끊기고(마지막 줄 12-17T12:28Z), 종료 줄에 id 줄임·칸 누락·시작 때 미리 적은 종료 시각이 섞여 있었다.
이 도구는 줄을 만들 때 틀리기 어렵게 하고, 파일을 읽어 결함을 찾는다. 지난 줄은 고치지 않는다(정정은 새 줄 `correction_of`).

- start: thread(전체 id)·kind·risk(A/B/C)·model 필수. ts 는 지금(UTC) 자동.
- end:   thread(전체 id)·result(PASS|FAIL|HOLD|UNKNOWN) 필수. rework·gpt_hold 는 모르면 null(0 이 아니다). ts 자동.
- 전체 id = `cmsg_` 뒤 영숫자 40자 이상. 줄임표(…)는 거부한다.
- check: 읽기 전용. 짧은 id · 칸 없는 종료 줄 · start 없는 end · 닫히지 않은 start · 종료가 시작보다 빠름 · 마지막 기록이 N일 넘게 오래됨.

실행: python prototype/followup/model_log.py check [로그경로] [--stale-days N]
      python prototype/followup/model_log.py start|end 로그경로 --thread ID ...
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone

ID_RE = re.compile(r"^cmsg_[0-9A-Za-z]{40,}$")
RISKS = ("A", "B", "C")
RESULTS = ("PASS", "FAIL", "HOLD", "UNKNOWN")


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _ts(v):
    try:
        return datetime.strptime(str(v), "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def make_start(thread, kind, risk, model, now=None, note=None):
    if not ID_RE.match(thread or ""):
        raise ValueError("thread 는 줄임 없는 전체 id")
    if risk not in RISKS:
        raise ValueError("risk 는 A·B·C")
    if not kind or not model:
        raise ValueError("kind·model 필수")
    row = {"ts": now or _now(), "event": "start", "thread": thread, "kind": kind, "risk": risk, "model": model}
    if note:
        row["note"] = note
    return row


def make_end(thread, result, rework=None, gpt_hold=None, now=None, note=None):
    if not ID_RE.match(thread or ""):
        raise ValueError("thread 는 줄임 없는 전체 id")
    if result not in RESULTS:
        raise ValueError("result 는 " + "·".join(RESULTS))
    for k, v in (("rework", rework), ("gpt_hold", gpt_hold)):
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
            raise ValueError(k + " 는 0 이상 정수 또는 null(모름)")
    row = {"ts": now or _now(), "event": "end", "thread": thread, "result": result, "rework": rework, "gpt_hold": gpt_hold}
    if note:
        row["note"] = note
    return row


def append(path, row):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def check(rows, now=None, stale_days=3):
    """결함 목록(문자열). 빈 목록 = 결함 없음. 정정 줄(correction_of)은 원 줄의 칸 결함을 덮는다."""
    now = now or datetime.now(timezone.utc)
    bad, starts, ends, fixed = [], {}, {}, set()
    for i, r in enumerate(rows, 1):
        if r.get("correction_of"):
            fixed.add(r["correction_of"])
    for i, r in enumerate(rows, 1):
        t, ev = r.get("thread", ""), r.get("event")
        tag = f"줄 {i}"
        if ev not in ("start", "end"):
            bad.append(f"{tag}: event 가 start·end 아님")
            continue
        if not ID_RE.match(t):
            if t not in fixed and r.get("ts") not in fixed:
                bad.append(f"{tag}: thread id 가 줄임/잘못됨 ({t[:20]})")
        if ev == "start":
            starts.setdefault(t, r)
        else:
            ends.setdefault(t, r)
            if "rework" not in r or "gpt_hold" not in r:
                if t not in fixed and r.get("ts") not in fixed:
                    bad.append(f"{tag}: 종료 줄에 rework·gpt_hold 칸 없음 (모르면 null)")
            if r.get("result") not in RESULTS:
                bad.append(f"{tag}: result 값 없음/목록 밖")
    for t, e in ends.items():
        s = starts.get(t)
        if s is None:
            if ID_RE.match(t):
                bad.append(f"end 에 짝 start 없음: {t[-8:]}")
        elif _ts(e.get("ts")) and _ts(s.get("ts")) and _ts(e["ts"]) < _ts(s["ts"]):
            bad.append(f"종료가 시작보다 빠름: {t[-8:]}")
    for t in starts:
        if t not in ends:
            bad.append(f"닫히지 않은 start: {t[-8:]}")
    last = max((_ts(r.get("ts")) for r in rows if _ts(r.get("ts"))), default=None)
    if last is None:
        bad.append("기록 없음")
    elif (now - last).days > stale_days:
        bad.append(f"마지막 기록 {last.strftime('%Y-%m-%dT%H:%MZ')} — {(now - last).days}일 전 (기록이 끊김)")
    return bad


def load(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    rows.append({"event": "?", "thread": "", "_bad_line": n})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("check", "start", "end"))
    ap.add_argument("path", nargs="?", default="/mnt/project-files/model-select/log.jsonl")
    ap.add_argument("--thread")
    ap.add_argument("--kind")
    ap.add_argument("--risk")
    ap.add_argument("--model")
    ap.add_argument("--result")
    ap.add_argument("--rework", type=int)
    ap.add_argument("--gpt-hold", type=int)
    ap.add_argument("--note")
    ap.add_argument("--stale-days", type=int, default=3)
    a = ap.parse_args(argv)
    if a.cmd == "check":
        bad = check(load(a.path), stale_days=a.stale_days)
        print("\n".join(bad) if bad else "OK")
        return 1 if bad else 0
    row = (make_start(a.thread, a.kind, a.risk, a.model, note=a.note) if a.cmd == "start"
           else make_end(a.thread, a.result, a.rework, a.gpt_hold, note=a.note))
    append(a.path, row)
    print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
