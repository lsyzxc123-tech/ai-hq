"""고정 복사본 결정적 리플레이: 닫힌 거래 장부를 처음부터 다시 계산해 기록 값과 대조(재계산 일치 검사).
외부 호출 0·AI 0·비용 0. 증권사 저장소·판정 자료에는 쓰지 않는다. 결과는 `copy-<묶음지문12>.json`, 항상 COPY_NOT_FOR_VERDICT."""
import csv
import io
import json
import math
import os
import re

from . import copyset

TOL = 0.05   # 센트 반올림·4자리 가격 곱 오차만 허용(수량에 비례해 키우지 않음)
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
NUM = re.compile(r"-?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?")


def _num(s):
    s = (s or "").strip()
    if s == "":
        return None
    if not NUM.fullmatch(s):
        raise ValueError("숫자 형식 아님")   # 밑줄·유니코드 숫자·nan·inf 거부
    return float(s)


def replay(book_csv, equity_csv):
    """(결과 dict). 값 비교만 하고 어떤 기준도 바꾸지 않는다."""
    rows = list(csv.DictReader(io.StringIO(book_csv.decode("utf-8"))))
    eq = list(csv.DictReader(io.StringIO(equity_csv.decode("utf-8"))))
    closed = mismatched = skipped = 0
    seen = set()
    realized = 0.0
    bad = []
    for r in rows:
        if r.get("id") in seen:
            mismatched += 1
            bad.append({"id": r.get("id"), "why": "중복 id"})
            continue
        seen.add(r.get("id"))
        if r.get("status") not in ("open", "pending", "closed"):
            mismatched += 1
            bad.append({"id": r.get("id"), "why": "알 수 없는 상태"})
            continue
        if r.get("status") in ("open", "pending"):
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
        elif not all(math.isfinite(x) for x in (en, ex, sh, risk, pnl, rm, stop)) or sh <= 0 or risk <= 0 or en <= 0 or ex <= 0 or stop <= 0:
            why.append("유한하지 않거나 범위 밖 값")
        else:
            if not abs((ex - en) * sh - pnl) <= TOL:
                why.append("손익 재계산 불일치")
            if not abs((en - stop) * sh - risk) <= TOL:
                why.append("위험액 재계산 불일치")
            if not abs(pnl / risk - rm) <= 0.01 + 0.005:
                why.append("R 배수 재계산 불일치")
            realized += pnl
        if why:
            mismatched += 1
            bad.append({"id": r.get("id"), "why": ",".join(why)})
    dates = [e.get("date", "") for e in eq]
    date_ok = bool(dates) and all(DATE.fullmatch(d) for d in dates) and dates == sorted(dates) and len(set(dates)) == len(dates)
    try:
        vals = [_num(e["equity"]) for e in eq]
        if None in vals:
            raise ValueError("빈 값")
    except (ValueError, KeyError, TypeError):
        vals, date_ok = [], False
    if not vals or not all(math.isfinite(v) and v > 0 for v in vals):
        date_ok = False   # 빈 곡선·NaN·음수 곡선은 일치로 보지 않는다
    return {"closed_rows": closed, "open_or_other_rows": skipped, "mismatched_rows": mismatched, "mismatches": bad[:50],
            "realized_pnl_sum": round(realized, 2), "equity_rows": len(vals), "equity_dates_ordered_unique": date_ok,
            "verdict": "CONSISTENT" if (mismatched == 0 and date_ok and closed > 0 and math.isfinite(realized)) else "MISMATCH"}


def run(root, dig12=None):
    """활성 묶음만 다시 검증하고 리플레이, 결과를 `<root>/results/copy-<지문12>.json` 에 원자적으로 한 번만 쓴다(덮어쓰기 거부)."""
    with copyset._lock(root, shared=True):   # 활성 묶음이 바뀌는 중에 결과를 쓰지 않도록 activate·rollback 과 같은 잠금
        return _run_locked(root, dig12)


def _run_locked(root, dig12):
    cur = copyset.current(root)
    if not cur:
        raise copyset.CopyError("활성 묶음 없음")
    if dig12 is not None and dig12 != cur:
        raise copyset.CopyError("활성 묶음이 아닌 지문은 실행하지 않음")
    dig12 = cur
    man, data = copyset.verify(os.path.join(root, "sets", dig12))
    out = replay(data["ledger/shadow_book.csv"], data["ledger/shadow_equity.csv"])
    res = {"label": copyset.LABEL, "manifest_digest": man["digest"], "source_commit": man["source_commit"], **out}
    res["result_digest"] = copyset._sha(json.dumps(res, sort_keys=True, separators=(",", ":")).encode())
    d = os.path.join(root, "results")
    if not os.path.isdir(d):
        raise copyset.CopyError("results 폴더 없음(운영자가 미리 만들어 둔다)")
    p = os.path.join(d, f"copy-{man['digest'][:12]}.json")
    tmp = os.path.join(d, f".tmp-{os.getpid()}")
    try:
        with open(tmp, "x") as f:
            json.dump(res, f, sort_keys=True, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o444)
        try:
            os.link(tmp, p)   # 이미 있으면 실패 — 덮어쓰기 거부, 반쪽 파일은 최종 이름으로 안 보임
        except FileExistsError:
            raise copyset.CopyError("이 묶음의 결과가 이미 있음(덮어쓰기 거부)")
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    return res
