"""고정 복사본 결정적 리플레이: 닫힌 거래 장부를 처음부터 다시 계산해 기록 값과 대조(재계산 일치 검사).
외부 호출 0·AI 0·비용 0. 증권사 저장소·판정 자료에는 쓰지 않는다. 결과는 `copy-<묶음지문12>.json`, 항상 COPY_NOT_FOR_VERDICT."""
import csv
import io
import json
import os
import re

from . import copyset

TOL = 0.02
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _num(s):
    s = (s or "").strip()
    return None if s == "" else float(s)


def replay(book_csv, equity_csv):
    """(결과 dict). 값 비교만 하고 어떤 기준도 바꾸지 않는다."""
    rows = list(csv.DictReader(io.StringIO(book_csv.decode("utf-8"))))
    eq = list(csv.DictReader(io.StringIO(equity_csv.decode("utf-8"))))
    closed = mismatched = skipped = 0
    realized = 0.0
    bad = []
    for r in rows:
        if r.get("status") != "closed":
            skipped += 1
            continue
        try:
            en, ex, sh, risk = _num(r["entry"]), _num(r["exit"]), _num(r["shares"]), _num(r["risk_usd"])
            pnl, rm, stop = _num(r["pnl_usd"]), _num(r["r_multiple"]), _num(r["stop"])
        except (ValueError, KeyError):
            mismatched += 1
            bad.append({"id": r.get("id"), "why": "숫자 칸 읽기 실패"})
            continue
        closed += 1
        why = []
        if None in (en, ex, sh, risk, pnl, rm, stop):
            why.append("빈 칸")
        else:
            if abs((ex - en) * sh - pnl) > max(TOL, 0.5 * abs(sh) * 0.01):
                why.append("손익 재계산 불일치")
            if abs((en - stop) * sh - risk) > max(TOL, 0.5 * abs(sh) * 0.01):
                why.append("위험액 재계산 불일치")
            if risk and abs(pnl / risk - rm) > 0.01 + TOL:
                why.append("R 배수 재계산 불일치")
            realized += pnl
        if why:
            mismatched += 1
            bad.append({"id": r.get("id"), "why": ",".join(why)})
    dates = [e.get("date", "") for e in eq]
    date_ok = all(DATE.fullmatch(d) for d in dates) and dates == sorted(dates) and len(set(dates)) == len(dates)
    try:
        vals = [float(e["equity"]) for e in eq]
    except (ValueError, KeyError):
        vals, date_ok = [], False
    return {"closed_rows": closed, "open_or_other_rows": skipped, "mismatched_rows": mismatched, "mismatches": bad[:50],
            "realized_pnl_sum": round(realized, 2), "equity_rows": len(vals), "equity_dates_ordered_unique": date_ok,
            "verdict": "CONSISTENT" if (mismatched == 0 and date_ok and closed > 0) else "MISMATCH"}


def run(root, dig12=None):
    """활성(또는 지정) 묶음을 다시 검증하고 리플레이, 결과를 `<root>/results/copy-<지문12>.json` 에 한 번만 쓴다(덮어쓰기 거부)."""
    dig12 = dig12 or copyset.current(root)
    if not dig12:
        raise copyset.CopyError("활성 묶음 없음")
    man, data = copyset.verify(os.path.join(root, "sets", dig12))
    out = replay(data["ledger/shadow_book.csv"], data["ledger/shadow_equity.csv"])
    res = {"label": copyset.LABEL, "manifest_digest": man["digest"], "source_commit": man["source_commit"], **out}
    res["result_digest"] = copyset._sha(json.dumps(res, sort_keys=True, separators=(",", ":")).encode())
    os.makedirs(os.path.join(root, "results"), mode=0o755, exist_ok=True)
    p = os.path.join(root, "results", f"copy-{man['digest'][:12]}.json")
    try:
        f = open(p, "x")
    except FileExistsError:
        raise copyset.CopyError("이 묶음의 결과가 이미 있음(덮어쓰기 거부)")
    with f:
        json.dump(res, f, sort_keys=True)
    os.chmod(p, 0o444)
    return res
