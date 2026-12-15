"""자원·사용량을 어디까지 모을 수 있는지(수집 가능 범위) + 수동 입력 검증.

원칙 (기존 결론 유지): 구독 사용량의 공식 조회 API 없음, 쿠키·세션·토큰 수집 금지 → 사람이 읽어 적은 값만 받는다.
모르는 값은 UNKNOWN 이다. 0 이 아니다.
"""
import json
import re

UNKNOWN = "UNKNOWN"
MICRO = 1_000_000

# method: ledger(우리 장부에서 읽음) · manual(사람이 화면을 읽어 적음) · record(기존 점검 기록만 읽음) · none(수집 안 함)
SOURCES = {
    "api_spend": {"label": "API 지출(우리 호출분)", "official_api": "UNKNOWN", "method": "ledger",
                  "note": "응답 usage 로 장부 기록. Console 값과 대조는 수동(잔차 존재)"},
    "console_balance": {"label": "Console 프로모·현금 잔액", "official_api": "UNKNOWN", "method": "manual",
                        "note": "사용자 캡처를 읽어 적음. 지출은 잔액 변화로 유도(유도값 표시)"},
    "subscription_window": {"label": "구독(Max·Plus) 창 사용량", "official_api": "NO", "method": "manual",
                            "note": "공식 조회 수단 없음. 쿠키·토큰 수집 금지. 수동 입력 %·시각만"},
    "subscription_model_split": {"label": "스레드별 실제 모델·토큰", "official_api": "NO", "method": "none",
                                 "note": "측정 수단 없음(UNKNOWN 유지)"},
    "server_a1": {"label": "A1 서버 CPU·메모리·디스크", "official_api": "YES", "method": "record",
                  "note": "기존 점검 기록(읽기 전용 점검 결과)만. 이 모듈은 접속하지 않음"},
    "actions_minutes": {"label": "GitHub Actions 분", "official_api": "PARTIAL", "method": "ledger",
                        "note": "job 단위 합산 추정(dashboard/usage.py). 계정 결제 API 는 토큰 권한 밖"},
    "task_duration": {"label": "작업별 소요 시간", "official_api": "YES", "method": "ledger",
                      "note": "큐·워크플로 실행 기록에서 계산"},
}

_FORBIDDEN_KEY = re.compile(r"cookie|token|session|secret|passw|api[_-]?key|authorization|bearer|credential", re.I)
_FORBIDDEN_VALUE = re.compile(r"sk-ant-|ghp_|github_pat_|xox[bap]-|eyJ[A-Za-z0-9_-]{20,}|[A-Za-z0-9+/_-]{40,}={0,2}")
ENTRY_KEYS = {"at", "source", "metric", "value", "unit", "note"}
UNITS = {"pct", "usd", "count", "mb", "gb", "ms"}


def coverage():
    """수집 방식별 개수와 '자동 수집 불가' 목록."""
    by = {}
    for sid, s in SOURCES.items():
        by.setdefault(s["method"], []).append(sid)
    return {"by_method": by, "no_official_api": sorted(k for k, s in SOURCES.items() if s["official_api"] == "NO")}


def validate_manual(entry):
    """수동 입력 한 줄을 검증해 정규화한다. 잘못되면 ValueError. value=None 은 UNKNOWN(0 아님)."""
    if not isinstance(entry, dict):
        raise ValueError("entry must be an object")
    extra = set(entry) - ENTRY_KEYS
    if extra:
        raise ValueError("unknown field(s): %s" % ", ".join(sorted(extra)))
    for key in entry:
        if _FORBIDDEN_KEY.search(key):
            raise ValueError("credential-like field name")
    for k in ("at", "source", "metric"):
        if not isinstance(entry.get(k), str) or not entry[k]:
            raise ValueError("%s required" % k)
    if entry["source"] not in SOURCES:
        raise ValueError("unknown source")
    if SOURCES[entry["source"]]["method"] not in ("manual", "record"):
        raise ValueError("source is not manually enterable")
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?Z", entry["at"]):
        raise ValueError("at must be UTC ISO like 2026-12-15T13:00Z")
    value = entry.get("value")
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value != value
                              or value in (float("inf"), float("-inf")) or value < 0):
        raise ValueError("value must be a non-negative number or null")
    unit = entry.get("unit", "")
    if unit not in UNITS and unit != "":
        raise ValueError("unit not allowed")
    if unit == "pct" and value is not None and value > 100:
        raise ValueError("pct above 100")
    for k in ("metric", "note"):
        text = entry.get(k, "")
        if not isinstance(text, str) or len(text) > 200 or not text.isprintable():
            raise ValueError("%s invalid" % k)
        if _FORBIDDEN_VALUE.search(text):
            raise ValueError("secret-like text in %s" % k)
    out = {"at": entry["at"], "source": entry["source"], "metric": entry["metric"],
           "value": UNKNOWN if value is None else value, "unit": unit, "note": entry.get("note", "")}
    return out


def parse_lines(text):
    """jsonl 한 덩어리 → (정상 줄 목록, 거부 사유 목록). 한 줄이 나빠도 나머지는 받는다."""
    good, bad = [], []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            good.append(validate_manual(json.loads(line)))
        except (ValueError, TypeError) as e:
            bad.append((n, str(e)))
    return good, bad


def _epoch(at):
    import calendar
    import time
    fmt = "%Y-%m-%dT%H:%M:%SZ" if at.count(":") == 2 else "%Y-%m-%dT%H:%MZ"
    return calendar.timegm(time.strptime(at, fmt))


def latest(entries, source, metric, now_epoch, max_age_s):
    """가장 최근 값. 너무 오래됐거나 없거나 UNKNOWN 이면 UNKNOWN (오래된 값을 현재처럼 쓰지 않는다)."""
    best = None
    for e in entries:
        if e["source"] == source and e["metric"] == metric:
            t = _epoch(e["at"])
            if t <= now_epoch and (best is None or t > best[0]):
                best = (t, e)
    if best is None or now_epoch - best[0] > max_age_s:
        return UNKNOWN
    return best[1]["value"]
