"""사업 점수표 자료 (화면 '성적표' 보기의 '사업 점수표' 칸). 규칙 원본 rules/evaluation.md.

- 읽는 곳: 비공개 보관함 `scorecard/latest.json` (밤 채점이 끝날 때마다 새로 쓴 한 파일) + 보관함 `decisions/*.jsonl` (대표 개입 주간 건수).
- 공개 사이트로 내보내는 것은 **화이트리스트 칸만**: 사업 이름(명부)·보정점수·등급·태그·근거 커버리지·관문 3개·채점 시각. 항목별 근거·수익·비용·표본 숫자는 보관함 보고서에만 있고 여기엔 안 나온다.
- 읽기만 한다. 파일이 없거나 틀리면 `exists: false` 로 두고 게시는 계속한다. 점수는 참고 계량이며 승인·판정의 근거가 아니다.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
INBOX = "ai-hq-inbox"
KST = timezone(timedelta(hours=9))
GRADES = ("최우선 육성", "적극 개발", "소규모 검증", "개선 후 재평가", "보류")
TAGS = ("근거 확보 우선",)
GATES = ("PASS", "UNKNOWN", "FAIL")
GATE_KEYS = ("G1", "G2", "G3")


def _num(v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not (lo <= v <= hi):
        return None
    return round(float(v), 1)


def _units(raw, names):
    out = []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict) or r.get("unit") not in names:
            continue
        gates = r.get("gates") if isinstance(r.get("gates"), dict) else {}
        out.append({
            "unit": r["unit"], "name": names[r["unit"]],
            "score": _num(r.get("score_adj"), -20, 100),
            "grade": r.get("grade") if r.get("grade") in GRADES else "UNKNOWN",
            "tags": [t for t in (r.get("tags") or []) if t in TAGS] if isinstance(r.get("tags"), list) else [],
            "coverage_pct": _num(r.get("coverage_pct"), 0, 100),
            "gates": {k: (gates.get(k) if gates.get(k) in GATES else "UNKNOWN") for k in GATE_KEYS},
        })
    return out


def _weeks(inbox):
    """보관함 결정 기록(decisions/*.jsonl) → 주(월요일, KST)별 결정 건수·카드·정정. 건수만 센다."""
    d = inbox / "decisions"
    if not d.is_dir():
        return []
    weeks = {}
    for f in sorted(d.glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                at = datetime.fromisoformat(str(r["at"]).replace("Z", "+00:00")).astimezone(KST).date()
            except (ValueError, KeyError, TypeError):
                continue
            wk = (at - timedelta(days=at.weekday())).isoformat()
            w = weeks.setdefault(wk, {"week": wk, "decisions": 0, "cards": 0, "corrections": 0})
            if r.get("correction_of"):
                w["corrections"] += 1
                continue
            w["decisions"] += 1
            if str(r.get("card") or "").strip():
                w["cards"] += 1
    return [weeks[k] for k in sorted(weeks)][-6:]


def build(registry_units, root=ROOT):
    """registry_units: 명부 units 목록 (사업 이름은 명부에서만 가져옴)."""
    names = {u["id"]: u.get("name", u["id"]) for u in registry_units}
    inbox = Path(root) / INBOX
    out = {"exists": False, "scored_kst": "", "rubric": "rules/evaluation.md", "units": [], "weeks": []}
    p = inbox / "scorecard" / "latest.json"
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            out["scored_kst"] = str(raw.get("scored_kst", ""))[:16]
            out["units"] = _units(raw.get("units"), names)
            out["exists"] = bool(out["units"])
        except (ValueError, OSError, AttributeError):
            pass
    try:
        out["weeks"] = _weeks(inbox)
    except Exception:  # 개입 추이는 덤. 실패해도 점수 칸은 보여 줌
        out["weeks"] = []
    return out
