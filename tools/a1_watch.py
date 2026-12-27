#!/usr/bin/env python3
"""GitHub 쪽 감지(제안): 박동 댓글을 읽어 '오래됨/이상 있음/못 읽음'이면 실패(종료 1)로 끝낸다 → Actions 실패 메일 길.
공개 실행 로그에는 '정상'/'실패' 한 줄만(서버 상태·코드·시각·내용 출력 금지). 토큰은 환경변수 GH_TOKEN, 읽기만."""
import calendar, json, os, re, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from a1_beat import stale

def check(api, comment_id, token, now=None, limit_s=1800):
    try:
        req = urllib.request.Request("%s/issues/comments/%s" % (api, comment_id), headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"})
        c = json.load(urllib.request.urlopen(req, timeout=20))
        if stale(c["updated_at"], now or time.time(), limit_s): return False
        t_upd = calendar.timegm(time.strptime(c["updated_at"], "%Y-%m-%dT%H:%M:%SZ"))
        mm = re.fullmatch(r"박동 \S+ 점검 until (\S+)", c["body"])
        if mm:       # 점검 표시는 만료 전이고 갱신 시각+2시간 이내일 때만 정상
            until = calendar.timegm(time.strptime(mm.group(1), "%Y-%m-%dT%H:%M:%SZ")); n = now or time.time()
            return n < until <= t_upd + 7200
        m = re.search(r"이상 (\d+)건", c["body"]); return bool(m) and m.group(1) == "0"
    except Exception:           # 못 읽음(네트워크·토큰 만료·삭제)은 모두 '실패' — 모르면 알린다
        return False



def diagnose(api, comment_id, token, now=None):
    """-> None(정상) | 'fault'(이상 보고 또는 점검 표시 위반) | 'stale'(오래됨·못 읽음)"""
    try:
        req = urllib.request.Request("%s/issues/comments/%s" % (api, comment_id), headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"})
        c = json.load(urllib.request.urlopen(req, timeout=20))
    except Exception:
        return "stale"
    if check(api, comment_id, token, now): return None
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
    """-> 'ok'|'fail'|'suppressed'. 억제된 초록 실행도 장애 지속 횟수에 센다(그래야 6번째에 다시 실패)."""
    if not bad_class: return "ok"
    streak = 0
    for concl, cls in history:
        if concl in ("failure", "suppressed") and cls == bad_class: streak += 1
        else: break
    if streak == 0 or streak % repeat_every == 0: return "fail"
    return "suppressed"


def label(decision):
    """공개 로그·단계 이름에 쓰는 한 줄. 억제 실행은 '정상'이 아니다."""
    return {"ok": "정상", "fail": "실패", "suppressed": "장애 계속 중(메일 줄임)"}[decision]


def counts_as_normal(label_text):
    """G-P8-ALERT-A1 증거·정상 집계에는 정확히 '정상' 한 줄만 센다. 억제된 초록은 절대 안 센다."""
    return label_text.strip() == "정상"


def should_fail(bad_class, history, repeat_every=6):
    """메일 폭주 방지(제안, 연결 전): bad_class 는 'stale'|'fault'|None, history 는 이 감지의 직전 실행들 [(결론, 분류)] 최신순.
    정상이면 False. 이상이면: 직전이 정상이거나 분류가 바뀌면 즉시 True(새 장애는 가리지 않음), 같은 분류가 이어지면 repeat_every 번째 실행마다 한 번만 True(15분 주기 기준 약 90분)."""
    if not bad_class: return False
    streak = 0
    for concl, cls in history:
        if concl == "failure" and cls == bad_class: streak += 1
        else: break
    if not history or streak == 0: return True
    return streak % repeat_every == 0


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
