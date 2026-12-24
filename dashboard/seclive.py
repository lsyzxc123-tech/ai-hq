"""증권사 실시간 화면 자료 (읽기만, 모의 매매 전용, 비용 0).

비공개 저장소 ai-securities 의 장부(ledger/)를 읽어 화면용 요약 1개를 만든다 (데이터 계약 sec-live/v1).
숫자 가림 규칙: 가격·진입·손절·목표·수량·위험 금액·계좌 금액은 자료에 넣지 않는다.
넣는 것: 단계별 건수, 차단 사유 건수, 종목 이름과 상태, 퍼센트(수익률·낙폭), 판단 이유 글.
이 파일은 A2 고정 파일(build.py·scorecard.py 등)을 건드리지 않는다. publish.py 가 불러 암호문에만 넣는다.

  python dashboard/seclive.py show [ai-securities 폴더]
"""
import csv
import json
import sys
from collections import Counter
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = HQ.parent / "ai-securities"
EVENTS = 40
FORBIDDEN_KEYS = {"entry", "stop", "target", "last", "shares", "risk_usd", "pnl_usd", "equity", "v", "entry_plan", "stop_plan",
                  "target_plan", "shares_plan", "size_shares"}


def _rows(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _reason(fails, warns):
    return (fails or warns or "조건 충족").strip()


def build(root=DEFAULT_ROOT):
    root = Path(root)
    book = _rows(root / "ledger" / "shadow_book.csv")
    gate = _rows(root / "ledger" / "gate_log.csv")
    st = json.loads((root / "ledger" / "gate_state.json").read_text(encoding="utf-8"))
    sd = st.get("signal_date") or (gate[-1]["signal_date"] if gate else "")
    today = [g for g in gate if g["signal_date"] == sd]
    passed = [g for g in today if g["decision"] == "통과"]
    reasons = Counter()
    for g in gate:
        if g["decision"] == "거절":
            for r in (g["fails"] or "").split(" | "):
                r = r.split(" (")[0].split(":")[0].strip()
                if r:
                    reasons[r] += 1
    opn = [b for b in book if b["status"] == "open"]
    pend = [b for b in book if b["status"] == "pending"]
    closed = [b for b in book if b["status"] == "closed"]
    wins = [b for b in closed if (_num(b["pnl_usd"]) or 0) > 0]
    ev = []
    for g in gate[-60:]:
        ev.append({"date": g["signal_date"], "stage": "CHECK", "ticker": g["ticker"], "dept": g["depts"],
                   "result": "PASS" if g["decision"] == "통과" else "BLOCK", "reason": _reason(g["fails"], g["warns"])})
    for b in book[-40:]:
        if b["entry_date"]:
            ev.append({"date": b["entry_date"], "stage": "EXEC", "ticker": b["ticker"], "dept": b["depts"], "result": "ENTER",
                       "reason": "다음날 시가로 모의 진입"})
        if b["exit_date"]:
            r = _num(b["r_multiple"])
            ev.append({"date": b["exit_date"], "stage": "EXEC", "ticker": b["ticker"], "dept": b["depts"], "result": "EXIT",
                       "reason": b["exit_reason"], "win": (_num(b["pnl_usd"]) or 0) > 0, "r": None if r is None else round(r, 2)})
    ev.sort(key=lambda e: (e["date"], e["stage"]))
    perf = st.get("perf", {})
    pos = []
    for b in opn + pend:
        e, l = _num(b["entry"]), _num(b["last"])
        pos.append({"ticker": b["ticker"], "status": b["status"], "dept": b["depts"],
                    "pl_pct": round((l / e - 1) * 100, 2) if e and l else None})
    return {
        "schema": "sec-live/v1", "mode": "shadow", "simulated": True, "source_updated_utc": st.get("updated_utc", ""), "signal_date": sd,
        "account": {"ret_pct": st.get("account_ret_pct"), "spy_ret_pct": st.get("spy_ret_pct"), "dd_pct": st.get("dd_pct"),
                    "day_pct": st.get("day_pct"), "week_pct": st.get("week_pct"), "days": perf.get("days")},
        "regime": (st.get("regime") or {}).get("label", ""), "halted": bool(st.get("halted")), "halt_reasons": st.get("reasons", []),
        "stages": [
            {"id": "SCAN", "title": "스캐너", "desc": "부서가 낸 후보 수집", "state": "done", "n": len(today), "note": "기준일 후보"},
            {"id": "CHECK", "title": "위험 점검", "desc": "한도·실적·킬스위치 검사", "state": "done", "n": len(today) - len(passed), "note": f"차단 · 통과 {len(passed)}"},
            {"id": "SIZE", "title": "크기 계산", "desc": "손절 거리로 수량 산정", "state": "done", "n": len(passed), "note": "산정 완료"},
            {"id": "EXEC", "title": "모의 실행", "desc": "다음날 시가로 모의 체결", "state": "waiting" if pend else "idle", "n": len(opn), "note": f"보유 · 대기 {len(pend)}"},
            {"id": "LOG", "title": "기록", "desc": "이유와 함께 장부에 저장", "state": "done", "n": len(book), "note": "장부 건수"}],
        "counters": {"blocked_total": sum(reasons.values()), "gate_checked": len(gate), "closed": len(closed), "wins": len(wins), "losses": len(closed) - len(wins)},
        "block_reasons": [[k, v] for k, v in reasons.most_common(6)],
        "positions": pos, "events": ev[-EVENTS:],
    }


def leaked_keys(obj, path=""):
    """자료 안에 가림 대상 칸 이름이 있으면 경로를 돌려준다 (시험·게시 직전 검사용)."""
    bad = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in FORBIDDEN_KEYS:
                bad.append(f"{path}/{k}")
            bad += leaked_keys(v, f"{path}/{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            bad += leaked_keys(v, f"{path}[{i}]")
    return bad


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "show":
        m = build(sys.argv[2] if len(sys.argv) > 2 else DEFAULT_ROOT)
        print(json.dumps(m, ensure_ascii=False, indent=1))
        sys.exit(1 if leaked_keys(m) else 0)
    print(__doc__)
