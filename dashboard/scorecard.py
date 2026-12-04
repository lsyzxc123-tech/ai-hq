"""매매 부서 주간 성적표 (읽기만, 돈·비밀값 없음).

부서 목록은 조직 명부(registry/units.yaml)에서 읽는다 — 부서 항목에 `scorecard:` 칸이 있는 곳만 성적표에 오른다.
  scorecard:
    dept:   신호 기록(증권사 ledger/scores.csv)에서 이 부서를 부르는 이름
    source: 이 부서 자체 거래 기록을 읽는 방법 — shadow_all(본사 섀도 계좌 전체) · shadow_dept(섀도 계좌 중 이 부서 신호로 들어간 거래)
            · chart_live(차트 실전 신호 기록) · earnings_eval(실적 평가표) · none
    key:    shadow_dept 일 때 섀도 장부의 depts 칸에 적힌 이름 (생략하면 dept)
새 매매 부서는 명부에 이 칸만 넣으면 따라온다. 새 기록 모양이면 아래 ADAPTERS 에 읽는 법 하나를 더한다.

읽는 곳: 옆 폴더에 받아 둔 각 부서의 핵심(비공개) 저장소. 공개 저장소에는 숫자를 올리지 않는다
(dashboard/data/*.json 은 gitignore, 사이트에는 암호문으로만, 주간 보고서는 비공개 보관함에만).

실행 (ai-hq 폴더에서):
  python dashboard/scorecard.py show                 # 글로 보기
  python dashboard/scorecard.py write                # dashboard/data/scorecard.json (build.py 가 부름)
  python dashboard/scorecard.py report --inbox ../ai-hq-inbox   # 지난 완료 주 보고서를 보관함 reports/ 에 (이미 있으면 건너뜀)
"""
import argparse
import csv
import hashlib
import json
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import registry  # noqa: E402

HQ = HERE.parent
ROOT = HQ.parent
KST = timezone(timedelta(hours=9))
WEEKS = 4            # 화면에 보이는 주 수
SKEW_GAP = 2.0       # 평균과 중앙값이 이 %p 이상 다르면 쏠림
MIN_SKEW_N = 3       # 쏠림 검사는 이 건수부터
MIN_N = 30           # 이보다 적으면 '표본 적음'
START_EQUITY_FALLBACK = 100000.0


# ---------- 읽기 ----------
def rows(path):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    except Exception:
        return None


def num(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def day(v):
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def mon(d):
    return d - timedelta(days=d.weekday())


def avg(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 2) if xs else None


def skewed(mean, median, n):
    """평균과 중앙값이 크게 다르거나 부호가 반대면 True (한두 건에 쏠림)."""
    if mean is None or median is None or n < MIN_SKEW_N:
        return False
    return abs(mean - median) >= SKEW_GAP or (abs(mean) >= 0.5 and abs(median) >= 0.5 and mean * median < 0)


def pct(a, b):
    return round(100 * a / b, 1) if b else None


def core_repo(unit):
    for r in unit.get("repos") or []:
        if r.get("kind") == "핵심":
            return r["name"]
    return None


def jload(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None


# ---------- 신호 후 초과수익 (모든 부서 같은 잣대: 증권사 ledger/scores.csv) ----------
def signal_stats(score_rows, dept, lo, hi):
    """신호일이 lo~hi 인 신호: 수, 5·10일 초과수익(SPY 대비 %p) 평균과 10일 적중률. 거래 비용·체결은 반영 안 됨."""
    sel = [r for r in score_rows if r.get("dept") == dept and (d := day(r.get("date"))) and lo <= d <= hi]
    e5 = [num(r.get("ex_5")) for r in sel]
    e10 = [num(r.get("ex_10")) for r in sel]
    m10 = [x for x in e10 if x is not None]
    return {"n": len(sel), "n_done10": len(m10), "ex5": avg(e5), "ex10": avg(e10), "ex10_med": med(m10),
            "hit10": pct(sum(1 for x in m10 if x > 0), len(m10))}


# ---------- 부서 자체 거래 기록 (읽는 법 = 어댑터) ----------
def _trade_stats(items, ret_key=None, ex_key=None, pnl_key=None):
    """items: [(청산일, 값 묶음)] → 건수·승률·평균 수익·평균 초과·손익."""
    n = len(items)
    rets = [i.get(ret_key) for i in items] if ret_key else []
    wins = sum(1 for x in (rets if ret_key else [i.get(pnl_key) for i in items]) if x is not None and x > 0)
    out = {"n": n, "win": pct(wins, n), "ret": avg(rets) if ret_key else None,
           "ex": avg([i.get(ex_key) for i in items]) if ex_key else None,
           "ret_med": med(rets) if ret_key else None}
    if pnl_key:
        v = [i.get(pnl_key) for i in items if i.get(pnl_key) is not None]
        out["pnl"] = round(sum(v), 2) if v else None
    return out


def _within(items, lo, hi):
    return [i for i in items if i["d"] and lo <= i["d"] <= hi]


SHADOW_UNIT = [None]  # 섀도 계좌 장부를 가진 부서 (build 가 정함). 다른 부서의 shadow_dept 도 이 장부를 읽는다


def load_shadow(unit, key=None):
    """본사 섀도 계좌 장부 → 청산된 거래. key 가 있으면 그 부서 신호로 들어간 거래만."""
    base = ROOT / core_repo(SHADOW_UNIT[0] or unit)
    book = rows(base / "ledger" / "shadow_book.csv")
    if book is None:
        return None
    out = []
    for r in book:
        if r.get("status") != "closed":
            continue
        if key and key not in [x.strip() for x in (r.get("depts") or "").split(",")]:
            continue
        entry, ex = num(r.get("entry")), num(r.get("exit"))
        out.append({"d": day(r.get("exit_date")), "pnl": num(r.get("pnl_usd")),
                    "ret": round(100 * (ex / entry - 1), 2) if entry and ex else None})
    return out


def load_chart_live(unit, key=None):
    sig = rows(ROOT / core_repo(unit) / "results" / "signals.csv")
    if sig is None:
        return None
    closed = ("목표1 도달", "손절", "기간 만료")
    return [{"d": day(r.get("exit_date")), "ret": num(r.get("return_pct")),
             "ex": None if num(r.get("return_pct")) is None or num(r.get("spy_return_pct")) is None
             else round(num(r["return_pct"]) - num(r["spy_return_pct"]), 2)}
            for r in sig if (r.get("source") or "live") != "backtest" and r.get("status") in closed]


def load_earnings_eval(unit, key=None):
    ev = rows(ROOT / core_repo(unit) / "data" / "evaluation.csv")
    if ev is None:
        return None
    return [{"d": day(r.get("exit_date")), "ret": num(r.get("stock_ret%")), "ex": num(r.get("excess%"))}
            for r in ev if r.get("status") == "완료"]


ADAPTERS = {
    "shadow_all": (lambda u, k: load_shadow(u), dict(ret_key="ret", pnl_key="pnl"), "섀도 계좌 청산 거래 (장부 기준)"),
    "shadow_dept": (load_shadow, dict(ret_key="ret", pnl_key="pnl"), "본사 섀도 계좌 중 이 부서 신호로 들어간 청산 거래"),
    "chart_live": (load_chart_live, dict(ret_key="ret", ex_key="ex"), "실전(비백테스트) 신호 청산 거래, SPY 대비"),
    "earnings_eval": (load_earnings_eval, dict(ret_key="ret", ex_key="ex"), "20거래일 보유 가상매매 완료분, SPY 대비"),
}


# ---------- 본사 섀도 계좌 (증권사만) ----------
def account(unit, lo, hi):
    base = ROOT / core_repo(unit) / "ledger"
    state = jload(base / "gate_state.json")
    eq = rows(base / "shadow_equity.csv")
    out = {"total": None, "week": None, "spy_total": None, "mdd": None, "spy_mdd": None, "days": None,
           "trades": None, "halted": None}
    if state:
        p = state.get("perf") or {}
        out.update(total=state.get("account_ret_pct"), spy_total=state.get("spy_ret_pct"),
                   mdd=(p.get("account") or {}).get("mdd_pct"), spy_mdd=(p.get("spy") or {}).get("mdd_pct"),
                   days=p.get("days"), trades=p.get("trades"), halted=state.get("halted"))
    if eq and state:
        pts = [(day(r["date"]), num(r["equity"])) for r in eq if day(r.get("date")) and num(r.get("equity"))]
        pts.sort()
        base_eq = START_EQUITY_FALLBACK
        if state.get("equity") and state.get("account_ret_pct") is not None:
            base_eq = state["equity"] / (1 + state["account_ret_pct"] / 100)
        prev = [v for d, v in pts if d < lo]
        inside = [v for d, v in pts if lo <= d <= hi]
        if inside and lo > date(2001, 1, 1):
            out["week"] = round(100 * (inside[-1] / (prev[-1] if prev else base_eq) - 1), 2)
    return out



# ---------- 모델별 (비용 대비 성과) ----------
def _models_earnings(unit):
    base = ROOT / core_repo(unit) / "data"
    ev = rows(base / "evaluation.csv")
    if ev is None:
        return None
    by = {}
    for r in ev:
        m = r.get("model") or "모름"
        b = by.setdefault(m, {"scored": 0, "cost": 0.0, "done": [], "first": None, "last": None})
        b["scored"] += 1
        b["cost"] += num(r.get("cost_usd")) or 0.0
        d = r.get("entry_date")
        b["first"] = min(filter(None, [b["first"], d]), default=None)
        b["last"] = max(filter(None, [b["last"], d]), default=None)
        if r.get("status") == "완료" and num(r.get("excess%")) is not None:
            b["done"].append(num(r["excess%"]))
    return by


def _models_chart(unit):
    base = ROOT / core_repo(unit) / "results"
    fw, us = rows(base / "forward.csv"), rows(base / "api_usage.csv")
    if fw is None and us is None:
        return None
    by = {}
    for r in fw or []:
        m = r.get("model")
        if not m:  # 모델 기록 없는 줄 = 백테스트 판단
            continue
        b = by.setdefault(m, {"scored": 0, "cost": 0.0, "done": [], "first": None, "last": None})
        b["scored"] += 1
        a, c = num(r.get("ret_10d")), num(r.get("spy_10d"))
        if a is not None and c is not None and r.get("judgment") == "Long":
            b["done"].append(round(a - c, 2))
        d = r.get("date")
        b["first"] = min(filter(None, [b["first"], d]), default=None)
        b["last"] = max(filter(None, [b["last"], d]), default=None)
    for r in us or []:
        m = r.get("model")
        if m:
            by.setdefault(m, {"scored": 0, "cost": 0.0, "done": [], "first": None, "last": None})["cost"] += num(r.get("cost_usd")) or 0.0
    return by


MODEL_ADAPTERS = {"earnings_eval": (_models_earnings, "채점 1건당 비용, 20일 가상매매 SPY 대비 초과(%)"),
                  "chart_live": (_models_chart, "실전 판단 수(롱만 성과 집계), 비용 = 백테스트 포함 누적")}


def model_rows(units):
    """모델 기록이 있는 부서만: 모델별 채점 수·비용·성과. 모델 기록이 없는 부서는 gaps 로."""
    out, gaps = [], []
    sample = model_rows.sample = []
    for u in units:
        src = u["scorecard"].get("source")
        ad = MODEL_ADAPTERS.get(src)
        if not ad:
            gaps.append(f"{u.get('name', u['id'])}: 모델별 기록 없음 (모델 칸이 있는 기록을 안 남김)")
            continue
        try:
            by = ad[0](u)
        except Exception:
            by = None
        if not by:
            gaps.append(f"{u.get('name', u['id'])}: 모델별 기록을 못 읽음")
            continue
        rs = []
        for m, b in sorted(by.items(), key=lambda kv: kv[1]["first"] or ""):
            d = b["done"]
            rs.append({"model": m, "scored": b["scored"], "cost": round(b["cost"], 4),
                       "cost_per": round(b["cost"] / b["scored"], 4) if b["scored"] else None,
                       "done": len(d), "ex": avg(d), "win": pct(sum(1 for x in d if x > 0), len(d)),
                       "first": b["first"], "last": b["last"]})
        for r in rs:
            if r["done"] < MIN_N:
                t = f"{u.get('name', u['id'])} {r['model']}: 성과가 나온 건 {r['done']}건 — 표본 적음({MIN_N}건 미만)"
                gaps.append(t)
                sample.append({"key": f"model:{u['id']}:{r['model']}", "text": t})
        if len(rs) > 1 and any(r["scored"] < MIN_N for r in rs):
            gaps.append(f"{u.get('name', u['id'])}: 모델별 채점 수 차이가 커서 직접 비교는 참고용")
        out.append({"id": u["id"], "name": u.get("name", u["id"]), "note": ad[1], "rows": rs})
    return out, gaps


# ---------- 같은 발표 모델 비교 시험 (엔진 model_compare.py 가 남기는 data/model_compare.csv) ----------
def compare_rows(units):
    """같은 발표를 두 모델로 채점한 시험: 점수↔20일 초과수익 순위상관, 점수>0 고른 것의 평균 초과·적중, 건당 비용."""
    out = []
    for u in units:
        if u["scorecard"].get("source") != "earnings_eval":
            continue
        rs = rows(ROOT / core_repo(u) / "data" / "model_compare.csv")
        if not rs:
            continue
        pairs = [(num(r.get("score")), num(r.get("haiku_score")), num(r.get("excess%")), num(r.get("cost_usd")), num(r.get("haiku_cost_usd"))) for r in rs]
        pairs = [p for p in pairs if None not in p[:3]]
        if not pairs:
            continue

        def stats(model, si, ci):
            sc, ex = [p[si] for p in pairs], [p[2] for p in pairs]
            pick = [e for s_, e in zip(sc, ex) if s_ > 0]
            return {"model": model, "n": len(pairs), "rank_corr": _spearman(sc, ex), "picks": len(pick),
                    "pick_ex": avg(pick), "pick_hit": pct(sum(1 for e in pick if e > 0), len(pick)),
                    "cost_per": round(sum(p[ci] for p in pairs if p[ci] is not None) / len(pairs), 4)}
        out.append({"id": u["id"], "name": u.get("name", u["id"]),
                    "rows": [stats(rs[0].get("model") or "sonnet", 0, 3), stats("claude-haiku-5-5", 1, 4)]})
    return out


def _spearman(a, b):
    n = len(a)
    if n < 3:
        return None

    def rank(v):
        order = sorted(range(n), key=lambda i: v[i])
        r = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2 + 1
            i = j + 1
        return r
    ra, rb = rank(a), rank(b)
    ma, mb = sum(ra) / n, sum(rb) / n
    num_ = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = (sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb)) ** 0.5
    return round(num_ / den, 3) if den else None


# ---------- 조립 ----------
def trading_units(reg):
    return [u for u in registry.units(reg) if isinstance(u.get("scorecard"), dict) and u.get("status") in registry.LIVE]


def definitions(units, notes):
    """성적을 어떻게 재는지(정의) 지문. 부서별 = 기록 종류·이름·읽는 법 설명, _global = 건수 기준·주 수·설명 글.
    지문이 바뀌면 alerts.py 가 '정의 바뀜' 으로 알린다 (바뀐 뒤 성적을 바뀌기 전과 직접 비교하지 않도록, 검수 항목 3)."""
    def sig(x):
        return hashlib.sha1(json.dumps(x, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:8]
    out = {"_global": sig([MIN_N, SKEW_GAP, MIN_SKEW_N, WEEKS, notes])}
    for u in units:
        s = u["scorecard"]
        spec = ADAPTERS.get(s.get("source"))
        out[u["id"]] = sig([s.get("source"), s.get("dept"), s.get("key"), spec[2] if spec else None])
    return out


def build(reg=None, today=None):
    reg = reg or registry.load()
    today = today or datetime.now(KST).date()
    units = trading_units(reg)
    sc_unit = next((u for u in units if u["scorecard"].get("source") == "shadow_all"), units[0] if units else None)
    scores = rows(ROOT / core_repo(sc_unit) / "ledger" / "scores.csv") if sc_unit else None
    SHADOW_UNIT[0] = sc_unit
    this_mon = mon(today)
    weeks = []
    for i in range(WEEKS):
        lo = this_mon - timedelta(days=7 * i)
        hi = lo + timedelta(days=6)
        weeks.append({"start": lo.isoformat(), "end": hi.isoformat(), "partial": hi >= today, "rows": []})
    cum_lo, cum_hi = date(2000, 1, 1), today
    cum = []
    gaps = []
    sample = []  # 표본 수 경고 (key = 같은 문제를 다시 알리지 않으려는 이름). 알림은 alerts.py 가 읽음
    loaded = {}
    for u in units:
        s = u["scorecard"]
        name, dept = u.get("name", u["id"]), s.get("dept")
        spec = ADAPTERS.get(s.get("source"))
        items = None
        if spec:
            try:
                items = spec[0](u, s.get("key") or dept)
            except Exception:
                items = None
            if items is None:
                gaps.append(f"{name}: 자체 거래 기록을 못 읽음 ({s.get('source')})")
        elif s.get("source") not in (None, "none"):
            gaps.append(f"{name}: 알 수 없는 기록 종류 '{s.get('source')}' (dashboard/scorecard.py ADAPTERS)")
        loaded[u["id"]] = items
        for span, bucket in [(None, cum)] + [((w["start"], w["end"]), w["rows"]) for w in weeks]:
            lo, hi = (cum_lo, cum_hi) if span is None else (date.fromisoformat(span[0]), date.fromisoformat(span[1]))
            row = {"id": u["id"], "name": name, "signal": signal_stats(scores, dept, lo, hi) if scores is not None and dept else None,
                   "trades": None, "note": spec[2] if spec else "자체 거래 기록 없음 (신호만 평가)"}
            if items is not None and spec:
                row["trades"] = _trade_stats(_within(items, lo, hi), **spec[1])
            if s.get("source") == "shadow_all":
                row["account"] = account(u, lo, hi)
            bucket.append(row)
    if scores is None:
        gaps.append("신호 기록(ledger/scores.csv)을 못 읽음 — 신호 후 초과수익 칸이 빔")
    for r in cum:
        t, sg = r["trades"], r["signal"]
        if sg and 0 < sg["n_done10"] < MIN_N:
            sample.append({"key": f"signal:{r['id']}", "text": f"{r['name']}: 10일 뒤 성적이 나온 신호 {sg['n_done10']}건 — 표본 적음({MIN_N}건 미만)"})
        if sg and sg["n"] and not sg["n_done10"]:
            sample.append({"key": f"signal0:{r['id']}", "text": f"{r['name']}: 신호는 {sg['n']}건이지만 10일이 지난 것이 없음 — 표본 0건"})
        if r["trades"] is None:
            gaps.append(f"{r['name']}: 자체 거래(페이퍼) 기록 없음")
        elif t["n"] < MIN_N:
            sample.append({"key": f"trade:{r['id']}", "text": f"{r['name']}: 청산된 거래 {t['n']}건 — 표본 적음({MIN_N}건 미만)"})
    for r in cum:  # 평균·중앙값 쏠림, 주별 합 검산 (검수 항목 4·5)
        sg, t = r["signal"], r["trades"]
        if sg and skewed(sg["ex10"], sg["ex10_med"], sg["n_done10"]):
            sample.append({"key": f"skew-signal:{r['id']}", "text": f"{r['name']}: 신호 10일 초과 평균 {sg['ex10']:+.2f}%p 와 중앙값 {sg['ex10_med']:+.2f}%p 가 크게 다름 — 한쪽으로 쏠림, 평균만 믿지 말 것"})
        if t and t["n"] and skewed(t["ret"], t["ret_med"], t["n"]):
            sample.append({"key": f"skew-trade:{r['id']}", "text": f"{r['name']}: 거래 평균 수익 {t['ret']:+.2f}% 와 중앙값 {t['ret_med']:+.2f}% 가 크게 다름 — 한쪽으로 쏠림, 평균만 믿지 말 것"})
        for label, get in (("신호", lambda x: (x["signal"] or {}).get("n")), ("거래", lambda x: (x["trades"] or {}).get("n"))):
            ws = sum(get(next(c for c in w["rows"] if c["id"] == r["id"])) or 0 for w in weeks)
            total = get(r) or 0
            if ws > total:
                sample.append({"key": f"sum-{label}:{r['id']}", "text": f"{r['name']}: 최근 {WEEKS}주 {label} 건수 합 {ws} 이 누적 {total} 보다 큼 — 합 안 맞음, 자료 확인"})
    models, mgaps = model_rows(units)
    gaps += mgaps
    sample += model_rows.sample
    gaps = [x["text"] for x in sample if x["text"] not in gaps] + gaps
    compare = compare_rows(units)
    if any(u["scorecard"].get("source") == "earnings_eval" for u in units) and not compare:
        gaps.append("실적 발표: 같은 발표 모델 비교 시험 결과 아직 없음")
    notes = ["신호 후 초과수익 = 신호 다음 거래일부터 5·10거래일 뒤 수익률 − SPY (%p). 체결·비용·손절 반영 안 된 신호 품질 지표",
             "거래 = 각 부서 장부에서 청산된 가상 거래만. 백테스트 구간은 뺌",
             "주 = 월~일 (KST 날짜, 신호일·청산일 기준). 이번 주는 진행 중"]
    return {"defs": definitions(units, notes), "compare": compare, "models": models, "built_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "today": today.isoformat(),
            "min_n": MIN_N, "weeks": weeks, "cumulative": cum, "gaps": gaps, "sample_warn": sample,
            "notes": notes}


# ---------- 글 ----------
def _f(v, suf="", plus=False):
    if v is None:
        return "—"
    return (f"{v:+.2f}" if plus else f"{v:.1f}") + suf


def _small(n):
    """건수 옆에 * (표본 MIN_N 미만 = 참고용)."""
    return f"{n}*" if n < MIN_N else str(n)


def week_table(w):
    out = ["| 부서 | 신호 | 10일 초과(%p) | 적중 | 거래 | 승률 | 평균 수익 |", "|---|---|---|---|---|---|---|"]
    for r in w["rows"]:
        s, t = r["signal"] or {}, r["trades"]
        out.append("| {} | {} | {} | {} | {} | {} | {} |".format(
            r["name"], s.get("n", "—"), _f(s.get("ex10"), plus=True), _f(s.get("hit10"), "%"),
            "—" if t is None else _small(t["n"]), "—" if t is None else _f(t["win"], "%"), "—" if t is None else _f(t["ret"], "%", True)))
    return "\n".join(out)


def report_md(data, w):
    """w = 보고할 주 (data['weeks'] 의 한 칸)."""
    lines = [f"# 매매 부서 주간 성적표 {w['start']} ~ {w['end']} ({data['built_kst']} KST)",
             "- 저장소: ai-hq (dashboard/scorecard.py) · 읽은 곳: 매매 부서 핵심 저장소 (읽기만)",
             f"- 한 일: 주간 성적표 자동 생성 ({len(w['rows'])}개 부서)",
             "- 남은 일: 없음 (표본 부족·빈 칸은 아래)",
             "- 막힌 점: " + ("; ".join(data["gaps"][:6]) if data["gaps"] else "없음"),
             f"- 표본 경고: {len(data.get('sample_warn') or [])}건 (건수 {data['min_n']} 미만은 결론 아님, 아래 '빈 곳·주의')",
             "- 대략 쓴 비용: $0 (AI 호출 없음, 무료 Actions)",
             "- 사용자 할 일: 없음", "- 승인 필요: 없음", "- 로드맵: AI 본사 매매 부서 주간 성적표 → 완료", "- 명부: 없음", "",
             "## 이번 주", week_table(w), ""]
    acct = next((r.get("account") for r in w["rows"] if r.get("account")), None)
    if acct and acct.get("total") is not None:
        lines += ["## 본사 섀도 계좌 (처음부터 지금까지)",
                  f"- 계좌 {acct['total']:+.2f}% · SPY {acct['spy_total']:+.2f}% · 이번 주 {_f(acct['week'], '%', True)}",
                  f"- 최대 낙폭 {_f(acct['mdd'], '%')} (SPY {_f(acct['spy_mdd'], '%')}) · {acct['days']}거래일", ""]
    lines += ["## 처음부터 지금까지", week_table({"rows": data["cumulative"]}), ""]
    for m in data.get("models") or []:
        lines += [f"## 모델별: {m['name']} ({m['note']})", "| 모델 | 채점 | 비용($) | 건당($) | 성과 건수 | 평균 초과 | 승률 |", "|---|---|---|---|---|---|---|"]
        lines += [f"| {r['model']} | {r['scored']} | {r['cost']:.2f} | {_f(r['cost_per'])} | {r['done']} | {_f(r['ex'], '', True)} | {_f(r['win'], '%')} |" for r in m["rows"]]
        lines.append("")
    for c in data.get("compare") or []:
        lines += [f"## 같은 발표 모델 비교: {c['name']} (20일 완료분, 같은 기준·같은 발표문)", "| 모델 | 건수 | 순위상관 | 점수>0 고른 수 | 평균 초과 | 적중 | 건당($) |", "|---|---|---|---|---|---|---|"]
        lines += [f"| {r['model']} | {r['n']} | {_f(r['rank_corr'])} | {r['picks']} | {_f(r['pick_ex'], '', True)} | {_f(r['pick_hit'], '%')} | {r['cost_per']:.4f} |" for r in c["rows"]]
        lines.append("")
    lines += ["## 빈 곳·주의"]
    lines += [f"- {g}" for g in data["gaps"]] or ["- 없음"]
    lines += [""] + [f"- {n}" for n in data["notes"]] + [f"- * = 건수 {data['min_n']} 미만, 결론 아님(참고용)"]
    return "\n".join(lines) + "\n"


def last_complete_week(data):
    return next((w for w in data["weeks"] if not w["partial"]), None)


def write_report(inbox, data):
    w = last_complete_week(data)
    if not w:
        return None
    d = Path(inbox) / "reports"
    d.mkdir(parents=True, exist_ok=True)
    # 같은 주는 한 번만 (이미 있으면 건너뜀). 이름 날짜 = 그 주 마지막 날(일요일)
    path = d / f"{w['end']}-weekly-scorecard.md"
    if path.exists():
        return None
    path.write_text(report_md(data, w), encoding="utf-8")
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["show", "write", "report"])
    ap.add_argument("--inbox")
    a = ap.parse_args()
    data = build()
    if a.cmd == "show":
        w = data["weeks"][0]
        print(f"[이번 주 {w['start']}~{w['end']}]\n" + week_table(w) + "\n\n[누적]\n" + week_table({"rows": data["cumulative"]}))
        print("\n".join(["", *["빈 곳: " + g for g in data["gaps"]]]))
    elif a.cmd == "write":
        out = HERE / "data"
        out.mkdir(exist_ok=True)
        (out / "scorecard.json").write_text(json.dumps([data], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print("scorecard.json: 부서", len(data["cumulative"]), "개")
    else:
        if not a.inbox:
            sys.exit("--inbox 폴더가 필요함")
        p = write_report(a.inbox, data)
        print(f"새 보고서: {p.name}" if p else "보고서 만들 것 없음 (이미 있거나 완료된 주 없음)")


if __name__ == "__main__":
    main()
