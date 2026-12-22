"""대표 개입 계량 (격리 시제품, 읽기 전용).

평가 기준의 '개입 시간'을 재는 수단이 없어서, 이미 있는 결정 기록(보관함 decisions/*.jsonl)만으로 셀 수 있는 것만 센다.

- 주별(월요일 시작, KST): 결정 건수 · 정정 줄 수 · 결정 카드로 받은 건수 · 근무시간(평일 09~18 KST) 안 결정 건수 · 기록 지연(결정 → 기록) 중앙값.
- 결정 대기 시간(요청 → 결정)은 요청 시각이 기록에 없어 UNKNOWN 으로 둔다. 추정으로 채우지 않는다.
- 주제·판정 글은 읽지 않는다(건수와 시각만). 출력에 원문·수치를 싣지 않는다.
- 승인·실행의 근거가 아니다 (effect=none). 예약·워크플로·대시보드에 연결돼 있지 않다.

실행: python prototype/followup/intervention.py [보관함 폴더]     (기본: 옆 폴더 ai-hq-inbox, JSON 출력)
"""
import json
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ = HERE.parent.parent
KST = timezone(timedelta(hours=9))
WORK_START, WORK_END = 9, 18


def _ts(v):
    try:
        x = datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return x if x.tzinfo else x.replace(tzinfo=timezone.utc)


def read(path):
    """jsonl → (줄 목록, 못 읽은 줄 수). 객체가 아닌 줄·깨진 줄은 세기만 하고 버린다."""
    rows, bad = [], 0
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            r = json.loads(ln)
        except ValueError:
            bad += 1
            continue
        if isinstance(r, dict):
            rows.append(r)
        else:
            bad += 1
    return rows, bad


def work_hours(dt):
    """평일 09:00~18:00 KST 안인가. 공휴일·추가 복무시간은 모른다(평일 낮만 본다)."""
    k = dt.astimezone(KST)
    return k.weekday() < 5 and WORK_START <= k.hour < WORK_END


def week_of(dt):
    k = dt.astimezone(KST).date()
    return (k - timedelta(days=k.weekday())).isoformat()


def weekly(rows):
    """결정 줄 → 주별 집계. 시각(at)을 못 읽는 줄은 no_time 에만 센다."""
    weeks, no_time = {}, 0
    for r in rows:
        at = _ts(r.get("at"))
        if at is None:
            no_time += 1
            continue
        w = weeks.setdefault(week_of(at), {"decisions": 0, "corrections": 0, "cards": 0, "work_hours": 0, "delays": []})
        if r.get("correction_of"):
            w["corrections"] += 1
            continue
        w["decisions"] += 1
        if str(r.get("card") or "").strip():
            w["cards"] += 1
        if work_hours(at):
            w["work_hours"] += 1
        rec = _ts(r.get("recorded_at"))
        if rec is not None and rec >= at:
            w["delays"].append((rec - at).total_seconds() / 60)
    out = []
    for wk in sorted(weeks):
        w = weeks[wk]
        d = w.pop("delays")
        w["record_delay_min_median"] = round(statistics.median(d), 1) if d else None
        w["record_delay_samples"] = len(d)
        out.append({"week": wk, **w})
    return out, no_time


def report(rows, bad=0):
    weeks, no_time = weekly(rows)
    return {"weeks": weeks, "rows": len(rows), "unreadable_lines": bad, "no_time": no_time,
            "decision_wait": {"value": "UNKNOWN", "why": "요청 시각이 결정 기록에 없음"},
            "limits": ["채팅에서 한 결정 중 기록에 안 옮겨진 것은 안 세짐", "공휴일·추가 복무시간 구분 없음(평일 09~18 KST 만)"],
            "effect": "none"}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    inbox = Path(argv[0]) if argv else HQ.parent / "ai-hq-inbox"
    d = inbox / "decisions"
    if not d.is_dir():
        print(json.dumps({"weeks": None, "why": "결정 기록 폴더 없음(미수집)", "effect": "none"}, ensure_ascii=False))
        return 2
    rows, bad = [], 0
    for f in sorted(d.glob("*.jsonl")):
        r, b = read(f)
        rows += r
        bad += b
    print(json.dumps(report(rows, bad), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
