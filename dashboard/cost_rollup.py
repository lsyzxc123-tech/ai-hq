"""통합 비용 롤업 (12-10 사용자 승인, 시제품): 모든 부서 AI 비용 장부를 한 장으로 → 보관함 cost_rollup.json / cost_rollup.html.

**읽기 전용·결정적·비용 $0.** 새 API·Admin API 호출 없음, LLM 없음. 장부(명부 cost_ledger 칸)와 사용자가 적은 Console 수동값만 읽는다.
기존 대시보드(build.py·page.html)는 건드리지 않는다 — 연결은 별도 승인(동결 유지). 대시보드 build.costs() 와 같은 장부·같은 단가표를 쓰고,
거기에 모델별·업무 유형별·한도·월말 예상·Console 대조·잔차를 더했다.

구분(섞지 않는다): API 사용액(장부·Console 지출) / 크레딧 차감 / 실제 현금 결제 / 구독료. 값이 없으면 0 이 아니라 null(모름).
기준 시각: 모든 시각은 UTC 로 맞춘다 (`*_kst` 칸은 KST→UTC, 날짜만 있는 장부는 그날 00:00 UTC 로 보고 precision=day 로 표시).
  `--cutoff` 를 주면 그 시각까지 기록만 센다 → Console 캡처 시각과 같은 기준으로 비교할 수 있다.
Console 수동값: ai-hq-inbox `cost/console_manual.jsonl` (덧붙이기만, 한 줄 = 한 번 본 값).

실행:
  python dashboard/cost_rollup.py [--root 형제 저장소 폴더] [--inbox ../ai-hq-inbox] [--cutoff 2026-12-10T00:31:00Z]
  python dashboard/cost_rollup.py write   # 보관함 cost_rollup.json + cost_rollup.html
"""
import argparse
import calendar
import csv
import html
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ = HERE.parent
sys.path.insert(0, str(HERE))
import registry  # noqa: E402

VERSION = 1
KST = timezone(timedelta(hours=9))
UTC = timezone.utc
CFG_PATH = HERE / "cost_rollup_config.json"


def _cfg():
    return json.loads(CFG_PATH.read_text(encoding="utf-8"))


def _iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_when(s, col=""):
    """장부 시각 문자열 → (UTC datetime, 'time'|'day'). 못 읽으면 None. `*kst` 칸은 KST, 그 밖은 UTC 로 본다. 날짜만 있으면 그날 00:00."""
    s = str(s or "").strip()
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)(?::(\d\d))?)?(Z|[+-]\d\d:?\d\d)?$", s)
    if not m:
        return None
    y, mo, d, hh, mi, ss, off = m.groups()
    try:
        base = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0))
    except ValueError:
        return None
    if off and off != "Z":
        sign = 1 if off[0] == "+" else -1
        o = off[1:].replace(":", "")
        tz = timezone(sign * timedelta(hours=int(o[:2]), minutes=int(o[2:])))
    elif off == "Z" or "kst" not in col.lower():
        tz = UTC
    else:
        tz = KST
    return base.replace(tzinfo=tz).astimezone(UTC), ("time" if hh is not None else "day")


def _num(v):
    """usd 칸 → float 또는 None(모름). 빈 칸·숫자 아님·음수·NaN 은 모름."""
    try:
        x = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return None if (x != x or x < 0) else x


# ---------- 장부 읽기 ----------
def sqlite_rows(repo_dir, branch, path):
    """→ (행 목록, 읽은 커밋 SHA 또는 None). 행 = dict(t, precision, usd, model, stage). 브랜치는 refs/hq-ledger/<b> 우선, 없으면 origin/<b>."""
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch or "") or ".." in branch:
        return [], None
    sha = None
    for ref in (f"refs/hq-ledger/{branch}", f"refs/remotes/origin/{branch}"):
        p = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], capture_output=True, text=True, timeout=30)
        if p.returncode == 0:
            sha = p.stdout.strip()
            break
    if not sha:
        return [], None
    try:
        blob = subprocess.run(["git", "-C", str(repo_dir), "show", f"{sha}:{path}"], capture_output=True, timeout=60, check=True).stdout
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "l.sqlite"
            f.write_bytes(blob)
            con = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
            try:
                raw = con.execute("SELECT ts, usd, provider, note FROM cost_ledger").fetchall()
            finally:
                con.close()
    except Exception:
        return [], None
    out = []
    for ts, usd, prov, note in raw:
        w = parse_when(ts, "ts")
        if not w:
            continue
        u = _num(usd) if isinstance(usd, (int, float)) else None
        if u == 0 and prov != "anthropic":
            continue  # 무료 호출(유튜브·텔레그램 등) 줄은 비용 칸에 안 넣는다
        parts = str(note or "").split(" ", 1)
        model, stage = (parts[0], parts[1]) if prov == "anthropic" and len(parts) == 2 else (prov or "", str(note or ""))
        out.append({"t": w[0], "precision": w[1], "usd": u, "model": model, "stage": stage})
    return out, sha


def csv_rows(path, src, prices, cache_x):
    """CSV 장부 → 행 목록. kind=tokens 는 단가표로 계산(단가표에 없는 모델은 모름). 모델은 model 칸, 업무는 job/kind 칸이 있으면 씀."""
    if not path.exists():
        return None
    out = []
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            w = parse_when(r.get(src["when"]), src["when"])
            if not w:
                continue
            model = (r.get(src.get("model", "model")) or "").strip()
            usd = None
            if src["kind"] == "tokens":
                p = prices.get(model)
                try:
                    if p:
                        usd = int(r[src.get("input", "input_tokens")]) * p[0] / 1e6 + int(r[src.get("output", "output_tokens")]) * p[1] / 1e6
                        if src.get("cache_write") or src.get("cache_read"):
                            wx, rx = cache_x.get(model, (1.25, 0.1))
                            usd += (int(r.get(src.get("cache_write", ""), 0) or 0) * wx + int(r.get(src.get("cache_read", ""), 0) or 0) * rx) * p[0] / 1e6
                except (ValueError, KeyError, TypeError):
                    usd = None
            else:
                usd = _num(r.get(src["usd"]))
            stage = (r.get("job") or r.get("kind") or Path(src["path"]).stem).strip()
            out.append({"t": w[0], "precision": w[1], "usd": usd, "model": model or "(장부에 모델 칸 없음)", "stage": stage})
    return out


def collect(root, reg):
    """명부 cost_ledger 칸의 장부를 전부 읽어 (행 목록, 장부별 읽기 상태). 행에 repo·group 을 붙인다."""
    prices = registry.model_prices(reg)
    cache_x = registry.cache_multipliers(reg)
    rows, sources = [], []
    for r in registry.repos(reg):
        if not r["read"] or not r["cost_ledger"]:
            continue
        grp = budget_group(reg, r["unit"])
        for src in registry.cost_sources(r):
            if src["kind"] == "sqlite":
                got, sha = sqlite_rows(Path(root) / r["name"], src["branch"], src["path"])
                ok = sha is not None
                where = f"{src['branch']}:{src['path']}"
            else:
                got = csv_rows(Path(root) / r["name"] / src["path"], src, prices, cache_x)
                ok, sha = got is not None, None
                got = got or []
                where = src["path"]
            for x in got:
                x["repo"], x["group"] = r["name"], grp
            rows += got
            sources.append({"repo": r["name"], "ledger": where, "kind": src["kind"], "read": ok, "commit": sha[:12] if sha else None,
                            "rows": len(got), "last_record": _iso(max(x["t"] for x in got)) if got else None,
                            "precision": "day" if got and all(x["precision"] == "day" for x in got) else "time"})
    return rows, sources


def budget_group(reg, unit_id):
    """월 한도를 가진 가장 가까운 위 부서(자기 포함). 한도가 하나도 없으면 자기 자신(기본 한도를 씀). 한도 0 도 '정해진 한도'다."""
    by = registry.by_id(reg)
    uid = unit_id
    while uid:
        u = by.get(uid) or {}
        if (u.get("budget") or {}).get("monthly_usd") is not None:
            return uid
        uid = u.get("parent")
    return unit_id


def group_limit(reg, gid):
    lim = ((registry.by_id(reg).get(gid) or {}).get("budget") or {}).get("monthly_usd")
    if lim is not None:
        return float(lim), "부서 한도"
    d = ((registry.by_id(reg).get("hq") or {}).get("budget") or {}).get("default_unit_monthly_usd")
    return (float(d), "기본 한도(본사 규칙)") if d is not None else (None, "한도 모름")


# ---------- 집계 ----------
def aggregate(rows, month, cutoff):
    """month('YYYY-MM') 의 cutoff 까지 기록 → 합계·구분별 표. 비용 모름 줄은 0원으로 더하지 않고 센다."""
    tot, known, unknown = 0.0, 0, 0
    acc = {k: defaultdict(float) for k in ("repo", "group", "model", "stage", "day")}
    gday = defaultdict(lambda: defaultdict(float))
    unk_by_repo = defaultdict(int)
    for x in rows:
        if x["t"] > cutoff or x["t"].strftime("%Y-%m") != month:
            continue
        if x["usd"] is None:
            unknown += 1
            unk_by_repo[x["repo"]] += 1
            continue
        if x["usd"] == 0:
            continue
        known += 1
        tot += x["usd"]
        day = x["t"].strftime("%Y-%m-%d")
        acc["repo"][x["repo"]] += x["usd"]
        acc["group"][x["group"]] += x["usd"]
        acc["model"][x["model"]] += x["usd"]
        acc["stage"][f"{x['repo']} / {x['stage']}"] += x["usd"]
        acc["day"][day] += x["usd"]
        gday[x["group"]][day] += x["usd"]
    return {"total": tot, "records": known, "unknown_records": unknown, "unknown_by_repo": dict(unk_by_repo),
            **{k: dict(v) for k, v in acc.items()}, "group_day": {g: dict(d) for g, d in gday.items()}}


def project(day_costs, month, cutoff, trailing):
    """월말 예상(추정). 현재까지 합계 + 남은 날수 × 하루 평균. 하루 평균 두 가지를 같이 보인다 — 최근 N일(오늘 제외, 완전한 날만)과 이번 달 평균.
    남은 날수 = 이 달 마지막 날 − 기준일 (기준일은 이미 일부가 합계에 들어 있어 더하지 않음)."""
    y, m = map(int, month.split("-"))
    dim = calendar.monthrange(y, m)[1]
    today = cutoff.astimezone(UTC).date()
    first = today.replace(day=1)
    spent = sum(v for k, v in day_costs.items() if k <= today.isoformat())
    full_days = (today - first).days  # 오늘 앞의 완전한 날 수
    left = dim - today.day
    if full_days <= 0:
        return {"method": "완전한 날 없음 — 예상 불가", "spent": round(spent, 4), "future_days": left, "projected_low": None, "projected_high": None}
    t_days = min(trailing, full_days)
    t_sum = sum(day_costs.get((today - timedelta(days=i)).isoformat(), 0.0) for i in range(1, t_days + 1))
    m_sum = sum(v for k, v in day_costs.items() if k < today.isoformat())
    r_t, r_m = t_sum / t_days, m_sum / full_days
    lo, hi = sorted((spent + r_t * left, spent + r_m * left))
    return {"method": f"합계 + 남은 {left}일 × 하루 평균 (최근 {t_days}일 평균 ${r_t:.2f} · 이번 달 평균 ${r_m:.2f}, 기준일 {today} 은 제외한 완전한 날만)",
            "spent": round(spent, 4), "future_days": left, "daily_trailing": round(r_t, 4), "daily_month_avg": round(r_m, 4),
            "projected_low": round(lo, 2), "projected_high": round(hi, 2)}


def read_console(inbox):
    """보관함 cost/console_manual.jsonl → 항목 목록 (읽기만). 줄이 깨져도 나머지는 읽는다."""
    p = Path(inbox) / "cost" / "console_manual.jsonl" if inbox else None
    if not p or not p.exists():
        return []
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(ln)
        except (ValueError, RecursionError):
            continue
        if isinstance(e, dict) and _num(e.get("spend_usd")) is not None:
            out.append(e)
    return out


def reconcile(entries, rows, month, cfg):
    """Console 수동값 ↔ 장부. 각 값은 '그 값을 본 시각까지' 장부와 비교한다(시각 없는 값은 사람이 적은 그때 장부 합계 ledger_snapshot_usd 를 씀).
    잔차 = Console − 장부. 직전 값과의 변화가 기준(residual_stable_usd) 안이면 안정."""
    pts = []
    for e in entries:
        if (e.get("month") or "") != month:
            continue
        at = parse_when(e.get("at"), "") if e.get("at") else None
        if at:
            led = aggregate(rows, month, at[0])["total"]
            basis = f"장부 {_iso(at[0])} 까지"
        elif _num(e.get("ledger_snapshot_usd")) is not None:
            led, basis = float(e["ledger_snapshot_usd"]), "기록된 당시 장부 합계(시각 UNKNOWN)"
        else:
            continue
        spend = float(e["spend_usd"])
        pts.append({"seen": e.get("at") or e.get("date"), "console_usd": spend, "ledger_usd": round(led, 4), "residual_usd": round(spend - led, 4),
                    "ratio": round(led / spend, 4) if spend else None, "basis": basis, "source": e.get("source", ""),
                    "_sort": (e.get("at") or e.get("date") or "")})
    pts.sort(key=lambda x: x["_sort"])
    for x in pts:
        x.pop("_sort")
    if not pts:
        return {"history": [], "status": "미검증", "note": "Console 수동값이 없음 — 사용자 캡처 필요"}
    if len(pts) == 1:
        status, note = "기준선", "값이 하나뿐 — 다음 값과 비교해야 안정 여부를 알 수 있음"
    else:
        d = pts[-1]["residual_usd"] - pts[-2]["residual_usd"]
        thr = cfg["residual_stable_usd"]
        status = "안정" if abs(d) <= thr else ("증가" if d > 0 else "감소")
        note = (f"직전 값 대비 잔차 변화 ${d:+.2f} (기준 ±${thr:.2f}). "
                + ("증가면 집계 지연·누락·중복·미등록 호출 순서로 조사." if status == "증가" else "감소는 장부 지연·중복 기록 가능성부터 확인." if status == "감소" else "과거 미확인 잔차로 기록 가능."))
    return {"history": pts, "status": status, "note": note, "latest": pts[-1]}


def build(root, inbox, now=None, cutoff=None, month=None):
    cfg = _cfg()
    reg = registry.load()
    now = now or datetime.now(UTC)
    cutoff = cutoff or now
    month = month or cutoff.strftime("%Y-%m")
    rows, sources = collect(root, reg)
    agg = aggregate(rows, month, cutoff)
    groups = []
    for g, spent in sorted(agg["group"].items(), key=lambda kv: -kv[1]):
        lim, lim_src = group_limit(reg, g)
        pr = project(agg["group_day"].get(g, {}), month, cutoff, cfg["trailing_days"])
        hi = pr.get("projected_high")
        groups.append({"group": g, "name": (registry.by_id(reg).get(g) or {}).get("name", g), "spent_usd": round(spent, 4),
                       "limit_usd": lim, "limit_source": lim_src, "remaining_usd": round(lim - spent, 4) if lim is not None else None,
                       "pct_of_limit": round(100 * spent / lim, 1) if lim else None, "projection": pr,
                       "projected_over_limit": (hi is not None and lim is not None and hi > lim),
                       "repos": sorted(r for r in agg["repo"] if next((x["group"] for x in rows if x["repo"] == r), None) == g)})
    con = reconcile(read_console(inbox), rows, month, cfg)
    latest = con.get("latest")
    entries = [e for e in read_console(inbox) if e.get("month") == month]
    last_e = entries[-1] if entries else {}
    data = {
        "version": VERSION, "generated_at": _iso(now), "cutoff": _iso(cutoff), "month": month, "timezone": "UTC",
        "total_ledger_usd": round(agg["total"], 4), "records": agg["records"], "unknown_records": agg["unknown_records"],
        "unknown_by_repo": agg["unknown_by_repo"],
        "by_repo": [{"repo": k, "usd": round(v, 4)} for k, v in sorted(agg["repo"].items(), key=lambda kv: -kv[1])],
        "by_model": [{"model": k, "usd": round(v, 4)} for k, v in sorted(agg["model"].items(), key=lambda kv: -kv[1])],
        "by_stage": [{"stage": k, "usd": round(v, 4)} for k, v in sorted(agg["stage"].items(), key=lambda kv: -kv[1])],
        "by_day": [{"day": k, "usd": round(v, 4)} for k, v in sorted(agg["day"].items())],
        "groups": groups, "sources": sources,
        "console": {"entries": entries, "reconcile": con},
        "categories": {
            "api_usage": {"ledger_usd": round(agg["total"], 4), "console_usd": latest["console_usd"] if latest else None,
                          "note": "Console '이번 달 지출' 과 장부는 둘 다 API 사용액"},
            "credit_deduction": {"usd": last_e.get("credit_deducted_usd"), "credit_balance_usd": last_e.get("credit_balance_usd"),
                                 "promo_credit_usd": last_e.get("promo_credit_usd"), "auto_recharge": last_e.get("auto_recharge"),
                                 "note": "잔액은 Console 캡처 값. 차감액(크레딧에서 빠진 금액)은 값이 없으면 null=모름"},
            "cash_paid": {"usd": last_e.get("cash_paid_usd"), "note": "Console '결제 관리' 청구 내역에서만 확인 — 값이 없으면 null=모름 (0 아님)"},
            "subscription": {"usd": last_e.get("subscription_usd"), "note": "Claude 구독료는 Console 과 별도 청구 — 값이 없으면 null=모름 (0 아님)"},
        },
        "notes": [],
    }
    n = data["notes"]
    n.append({"kind": "fact", "text": f"장부 합계 ${agg['total']:.2f} ({agg['records']}건, {month}, {_iso(cutoff)} 까지)", "basis": "sources"})
    for s in sources:
        if not s["read"]:
            n.append({"kind": "unverified", "text": f"{s['repo']} 장부 못 읽음 ({s['ledger']}) — 합계에서 빠졌고 0원이 아님", "basis": "sources"})
    if agg["unknown_records"]:
        n.append({"kind": "unverified", "text": f"비용을 모르는 {agg['unknown_records']}건은 합계에서 빠짐 (0원 아님)", "basis": "unknown_by_repo"})
    for g in groups:
        if g["projected_over_limit"]:
            n.append({"kind": "estimate", "text": f"{g['name']} 월말 예상 ${g['projection']['projected_low']}~${g['projection']['projected_high']} 가 한도 ${g['limit_usd']:.0f} 를 넘을 수 있음", "basis": "groups"})
    if con["status"] in ("증가", "감소"):
        n.append({"kind": "recommendation", "text": f"Console 잔차 {con['status']}: {con['note']}", "basis": "console.reconcile", "action": "none"})
    return data


def check(data):
    """쓰기 전 검사: 구분별 합이 총합과 맞고 NaN 이 없다. 어긋나면 쓰지 않는다 → 문제 목록."""
    bad = []
    t = data["total_ledger_usd"]
    for k, f in (("by_repo", "usd"), ("by_model", "usd"), ("by_stage", "usd"), ("by_day", "usd")):
        s = sum(x[f] for x in data[k])
        if abs(s - t) > 0.01:
            bad.append(f"{k} 합 {s:.4f} ≠ 총합 {t:.4f}")
    if abs(sum(g["spent_usd"] for g in data["groups"]) - t) > 0.01:
        bad.append("groups 합 ≠ 총합")
    if json.dumps(data, allow_nan=False, default=str) is None:
        bad.append("NaN")
    return bad


# ---------- 화면 시제품 (단독 HTML, 스크립트 없음) ----------
def render_html(d):
    e = html.escape

    def money(v):
        return "모름" if v is None else f"${v:,.2f}"

    def table(head, body):
        return "<table><tr>" + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr>" + "".join(
            "<tr>" + "".join(f"<td>{e(str(c))}</td>" for c in r) + "</tr>" for r in body) + "</table>"
    rc = d["console"]["reconcile"]
    cat = d["categories"]
    parts = [f"<h1>AI 비용 통합 ({e(d['month'])})</h1>",
             f"<p>장부 합계 <b>{money(d['total_ledger_usd'])}</b> · 기준 시각(UTC) {e(d['cutoff'])} · 생성 {e(d['generated_at'])} · 비용 모름 {d['unknown_records']}건(합계 제외)</p>",
             "<h2>한도·월말 예상</h2>" + table(["부서", "사용", "한도", "잔여", "%", "월말 예상 [확인 필요]", "한도 초과 가능"],
                                          [[g["name"], money(g["spent_usd"]), money(g["limit_usd"]), money(g["remaining_usd"]), g["pct_of_limit"] if g["pct_of_limit"] is not None else "모름",
                                            "모름" if g["projection"]["projected_high"] is None else f"${g['projection']['projected_low']:.0f}~${g['projection']['projected_high']:.0f}",
                                            "예" if g["projected_over_limit"] else "아니오"] for g in d["groups"]]),
             "<p class=m>" + e(d["groups"][0]["projection"]["method"] if d["groups"] else "") + "</p>",
             "<h2>구분 (섞지 않음)</h2>" + table(["구분", "값", "비고"], [
                 ["API 사용액 (장부)", money(cat["api_usage"]["ledger_usd"]), cat["api_usage"]["note"]],
                 ["API 사용액 (Console 수동값)", money(cat["api_usage"]["console_usd"]), ""],
                 ["크레딧 잔액 / 프로모", f"{money(cat['credit_deduction']['credit_balance_usd'])} / {money(cat['credit_deduction']['promo_credit_usd'])}", f"자동 충전 {cat['credit_deduction']['auto_recharge']}"],
                 ["크레딧 차감액", money(cat["credit_deduction"]["usd"]), cat["credit_deduction"]["note"]],
                 ["실제 현금 결제", money(cat["cash_paid"]["usd"]), cat["cash_paid"]["note"]],
                 ["구독료", money(cat["subscription"]["usd"]), cat["subscription"]["note"]]]),
             "<h2>Console 대조·잔차</h2><p>상태: <b>" + e(rc["status"]) + "</b> — " + e(rc["note"]) + "</p>" + table(
                 ["본 시각", "Console", "장부", "잔차", "장부 비율", "장부 기준"],
                 [[h["seen"], money(h["console_usd"]), money(h["ledger_usd"]), money(h["residual_usd"]), h["ratio"], h["basis"]] for h in rc["history"]]),
             "<h2>프로젝트별</h2>" + table(["저장소", "USD"], [[x["repo"], money(x["usd"])] for x in d["by_repo"]]),
             "<h2>모델별</h2>" + table(["모델", "USD"], [[x["model"], money(x["usd"])] for x in d["by_model"]]),
             "<h2>업무 유형별</h2>" + table(["저장소 / 업무", "USD"], [[x["stage"], money(x["usd"])] for x in d["by_stage"]]),
             "<h2>날짜별 (UTC)</h2>" + table(["날짜", "USD"], [[x["day"], money(x["usd"])] for x in d["by_day"]]),
             "<h2>장부 읽기 상태</h2>" + table(["저장소", "장부", "읽음", "건수", "마지막 기록(UTC)", "정밀도"],
                                         [[s["repo"], s["ledger"], "예" if s["read"] else "못 읽음", s["rows"], s["last_record"] or "-", s["precision"]] for s in d["sources"]]),
             "<h2>메모</h2><ul>" + "".join(f"<li>[{e(n['kind'])}] {e(n['text'])}</li>" for n in d["notes"]) + "</ul>"]
    css = ("body{font:14px system-ui,sans-serif;max-width:920px;margin:1rem auto;padding:0 1rem}table{border-collapse:collapse;width:100%;margin:.5rem 0}"
           "th,td{border:1px solid #8885;padding:4px 8px;text-align:left}th{background:#8882}.m{color:#888;font-size:12px}")
    return f"<!DOCTYPE html><html lang=ko><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>AI 비용 통합</title><style>{css}</style><body>" + "".join(parts) + "</body></html>"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="show", choices=["show", "write"])
    ap.add_argument("--root", default=str(HQ.parent))
    ap.add_argument("--inbox", default=str(HQ.parent / "ai-hq-inbox"))
    ap.add_argument("--cutoff")
    ap.add_argument("--month")
    a = ap.parse_args(argv)
    cut = parse_when(a.cutoff, "")[0] if a.cutoff else None
    if a.cutoff and not cut:
        print("cutoff 형식 오류 (예: 2026-12-10T00:31:00Z)", file=sys.stderr)
        return 2
    data = build(a.root, a.inbox, cutoff=cut, month=a.month)
    bad = check(data)
    if bad:
        print("검사 실패 — 쓰지 않음: " + "; ".join(bad), file=sys.stderr)
        return 1
    if a.cmd == "write":
        out = Path(a.inbox)
        out.mkdir(parents=True, exist_ok=True)
        (out / "cost_rollup.json").write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        (out / "cost_rollup.html").write_text(render_html(data), encoding="utf-8")
        print(f"cost_rollup 기록: 합계 ${data['total_ledger_usd']:.2f}, 잔차 상태 {data['console']['reconcile']['status']}")
    else:
        print(json.dumps(data, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
