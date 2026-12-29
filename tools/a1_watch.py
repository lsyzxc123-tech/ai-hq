#!/usr/bin/env python3
"""GitHub 쪽 감지(제안): 박동 댓글을 읽어 '오래됨/이상 있음/못 읽음'이면 실패(종료 1)로 끝낸다 → Actions 실패 메일 길.
공개 실행 로그에는 '정상'/'실패' 한 줄만(서버 상태·코드·시각·내용 출력 금지). 토큰은 환경변수 GH_TOKEN, 읽기만."""
import calendar, json, os, re, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from a1_beat import stale

def _fetch(api, comment_id, token):
    req = urllib.request.Request("%s/issues/comments/%s" % (api, comment_id), headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"})
    return json.load(urllib.request.urlopen(req, timeout=20))


def _ok(c, now=None, limit_s=1800):
    """한 번 읽은 댓글 하나로 정상 여부 판정(진단과 검사가 서로 다른 응답을 보지 않게 한 번만 읽는다)."""
    try:
        if stale(c["updated_at"], now or time.time(), limit_s): return False
        t_upd = calendar.timegm(time.strptime(c["updated_at"], "%Y-%m-%dT%H:%M:%SZ"))
        mm = re.fullmatch(r"박동 \S+ 점검 until (\S+)", c["body"])
        if mm:       # 점검 표시는 만료 전이고 갱신 시각+2시간 이내일 때만 정상
            until = calendar.timegm(time.strptime(mm.group(1), "%Y-%m-%dT%H:%M:%SZ")); n = now or time.time()
            return n < until <= t_upd + 7200
        m = re.search(r"이상 (\d+)건", c["body"]); return bool(m) and m.group(1) == "0"
    except Exception:           # 못 읽음·모양 이상은 모두 '실패' — 모르면 알린다
        return False


def check(api, comment_id, token, now=None, limit_s=1800):
    try:
        return _ok(_fetch(api, comment_id, token), now, limit_s)
    except Exception:
        return False


def diagnose(api, comment_id, token, now=None):
    """-> None(정상) | 'fault'(이상 보고 또는 점검 표시 위반) | 'stale'(오래됨·못 읽음)"""
    try:
        c = _fetch(api, comment_id, token)
    except Exception:
        return "stale"
    if _ok(c, now): return None
    try:
        return "stale" if stale(c["updated_at"], now or time.time()) else "fault"
    except Exception:
        return "stale"


STEP_CLASS = {"실패 — 박동 오래됨": "stale", "실패 — 이상 보고": "fault"}


def history_from_jobs(runs_json, jobs_by_run):
    """직전 실행들 [(결론, 분류)] 최신순. 분류는 실패한 단계 이름으로 읽음. 장애 지속 중 초록(메일 줄임) 실행은 ('suppressed', 분류)로 남겨 streak 계산에 이어 붙임."""
    out = []
    for r in runs_json.get("workflow_runs", []):
        if r.get("status") != "completed": continue
        cls, supp = None, False
        for j in jobs_by_run.get(r["id"], []):
            for s in j.get("steps", []):
                if s.get("conclusion") == "failure" and s["name"] in STEP_CLASS: cls = STEP_CLASS[s["name"]]
                if s.get("conclusion") == "success" and s["name"].startswith("장애 계속 중(메일 줄임)"): cls = s["name"].rsplit(":", 1)[-1] if ":" in s["name"] else cls; supp = True
        out.append(("failure" if cls and not supp else ("suppressed" if supp else r.get("conclusion")), STEP_CLASS.get(cls, cls) if cls else None))
    return out


def decide(bad_class, history, repeat_every=6):
    """-> 'ok'|'fail'|'suppressed'. 이력은 최신순이고 창이 짧아도(8개) 되게, 앞쪽 억제 초록(같은 분류) 개수와 그 바로 뒤 실패만 본다.
    첫 실패·분류 변경·앞에 정상·못 읽음 = 즉시 fail. 같은 분류의 최근 실패 뒤 억제 초록이 repeat_every-1 번 쌓이면 다시 fail(약 90분).
    창 안의 절대 연속 횟수에 modulo 를 쓰지 않는다(창이 같은 분류로 가득 차도 재실패가 사라지지 않게)."""
    if not bad_class: return "ok"
    sup = 0
    while sup < len(history) and history[sup] == ("suppressed", bad_class): sup += 1
    if sup >= repeat_every - 1: return "fail"
    anchor = history[sup] if sup < len(history) else None
    if anchor and anchor[0] == "failure" and anchor[1] == bad_class: return "suppressed"
    return "fail"


def label(decision):
    """공개 로그·단계 이름에 쓰는 한 줄. 억제 실행은 '정상'이 아니다."""
    return {"ok": "정상", "fail": "실패", "suppressed": "장애 계속 중(메일 줄임)"}[decision]


def counts_as_normal(label_text):
    """G-P8-ALERT-A1 증거·정상 집계에는 정확히 '정상' 한 줄만 센다. 억제된 초록은 절대 안 센다."""
    return label_text.strip() == "정상"


def should_fail(bad_class, history, repeat_every=6):
    """decide 와 같은 규칙(실패해야 하면 True)."""
    return decide(bad_class, history, repeat_every) == "fail"


def main():
    api, cid, tok = os.environ["A1_API"], os.environ["A1_COMMENT_ID"], os.environ.get("GH_TOKEN", "")
    cls = diagnose(api, cid, tok)
    hist = []
    try:                    # 직전 실행 이력(같은 저장소 actions:read). 못 읽으면 억제하지 않음 = 실패 쪽으로(안전)
        base = os.environ["A1_RUNS_API"]; h = {"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github+json"}
        get = lambda u: json.load(urllib.request.urlopen(urllib.request.Request(u, headers=h), timeout=20))
        runs = get(base + "/runs?per_page=8&status=completed"); jobs = {r["id"]: get(base + "/runs/%s/jobs" % r["id"]).get("jobs", []) for r in runs.get("workflow_runs", [])}
        hist = history_from_jobs(runs, jobs)
    except Exception:
        hist = []
    d = decide(cls, hist)
    if os.environ.get("GITHUB_OUTPUT"):
        open(os.environ["GITHUB_OUTPUT"], "a").write("decision=%s\nclass=%s\n" % (d, cls or ""))
    print(label(d))
    sys.exit(0)             # 실패 표시는 다음 단계(단계 이름이 분류를 남김)가 한다


if __name__ == "__main__":
    main()
