"""경고 알림: 대시보드 자료(dashboard/data/*.json)에서 오너가 알아야 할 것만 뽑아 프로젝트 채팅용 줄로 낸다.

하루 2번 자동 갱신(dashboard/자동갱신.md)이 build.py 다음에 돌린다. 출력이 없으면 채팅에 아무것도 안 올린다.

경고 종류 (key 는 같은 문제를 다시 알리지 않으려는 이름):
  - Actions 무료 분: 쓴 분이 경고선(usage_config warn_ratio, 기본 2,000분의 80% = 1,600분)을 넘음 → 단계(경고·초과)가 바뀔 때 1번
  - 비공개 저장소 Actions 재가동: 공개로 옮긴 뒤 비공개 저장소가 또 분을 씀
  - 승인 대기 4일 넘음 (이미 승인·보류 누른 PR·숨김 PR 제외)
  - 프로젝트 막힘: 한 줄 보고의 '막힌 점' 이 '없음' 이 아님 (보고가 새로 올 때마다)
  - 토큰 만료 14일 안
  - 조직 명부 오류
  - 성적 정의 바뀜: 성적 기록 종류·읽는 법·건수 기준이 지난번과 다름 (보관함 scorecard_defs.json 과 비교, 처음엔 알림 없이 기록만)
  - 비용 모름: 단가표에 없는 모델·빈 금액·못 읽은 장부 (0원으로 더하지 않음, build.py cost_unknown)
  - 성적 점검(표본·쏠림·합): 매매 부서 성적의 건수가 30건 미만이거나 0건 (scorecard.py 의 sample_warn) → 결론 아님 표시. 오래 가므로 SAMPLE_REPEAT_DAYS(7일)마다
같은 key 는 처음 1번 보내고, 계속 남아 있으면 REPEAT_DAYS 마다 한 번 더. 풀린 key 는 기록에서 지운다.
보낸 기록 = 비공개 보관함 ai-hq-inbox `alerts_sent.json` (공개 ai-hq 에는 안 씀).

실행 (ai-hq 폴더, build.py 다음):
  python dashboard/alerts.py            # 보낼 줄만 출력 (기록 안 바꿈)
  python dashboard/alerts.py --commit   # 출력 + 보낸 기록 갱신 (그 뒤 보관함 커밋·푸시)
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
STATE = HERE.parent.parent / "ai-hq-inbox" / "alerts_sent.json"
DEFS = HERE.parent.parent / "ai-hq-inbox" / "scorecard_defs.json"  # 마지막으로 본 성적 정의 지문
KST = timezone(timedelta(hours=9))
WAIT_DAYS = 4
TOKEN_DAYS = 14
REPEAT_DAYS = 3
SAMPLE_REPEAT_DAYS = 7  # 표본 경고는 건수가 쌓일 때까지 오래 가므로 일주일에 한 번


def _load(name, data_dir=DATA):
    try:
        return json.loads((data_dir / f"{name}.json").read_text(encoding="utf-8"))
    except Exception:
        return []


def find(data, today):
    """data = {이름: 자료} → [(key, 줄)]. 순서 = 급한 것부터."""
    out = []
    u = (data.get("actions_usage") or [None])[0]
    if u and u.get("used") is not None and u.get("warn_at") is not None and u["used"] >= u["warn_at"]:
        top = " · ".join(f"{r['repo']} {r['minutes']:,}분" for r in u.get("by_repo", [])[:2] if r.get("minutes"))
        out.append((f"actions:{u['month']}:{u['state']}",
                    f"⚠️ GitHub Actions 무료 분 {u['used']:,}/{u['included']:,}분 ({u['pct']}%, {u['state']}) — 많이 쓴 곳 {top}. "
                    f"{u.get('resets', '')} KST 초기화"))
    for r in (u or {}).get("by_repo", []):
        if r.get("minutes_since", 0) > 0:
            out.append((f"actions-private:{u['month']}:{r['repo']}",
                        f"⚠️ 비공개 저장소 {r['repo']} 에서 Actions 가 다시 돎 ({r['minutes_since']:,}분) — 실행은 공개 실행 저장소에서만"))
    decided = {(d["repo"], int(d["number"])) for d in data.get("decisions") or []}
    for p in data.get("prs") or []:
        if not p.get("waiting_approval") or p.get("no_button") or p.get("draft") or (p["repo"], int(p["number"])) in decided:
            continue
        try:
            age = (today - datetime.strptime(p["opened"], "%Y-%m-%d").date()).days
        except (KeyError, ValueError):
            continue
        if age >= WAIT_DAYS:
            out.append((f"wait:{p['repo']}#{p['number']}", f"⏳ 승인 {age}일째 대기: {p['repo']} #{p['number']} {p['title'][:60]} {p['url']}"))
    for s in data.get("project_status") or []:
        if s.get("state") == "막힘":
            out.append((f"blocked:{s['unit']}:{s['at_kst']}", f"⛔ {s['name']} 막힘 ({s['at_kst']} 보고): {s['blocked']}"))
    for t in data.get("tokens") or []:
        if t.get("left") is not None and t["left"] <= TOKEN_DAYS:
            when = f"{t['left']}일 남음" if t["left"] >= 0 else f"{-t['left']}일 지남"
            out.append((f"token:{t['name']}:{t['secret_in']}", f"🔑 토큰 {t['name']} ({t['secret_in']}) 만료 {t['expires']} ({when})"))
    for td in data.get("todos") or []:
        if td.get("ref") == "registry/units.yaml" and td.get("task", "").startswith("조직 명부 오류"):
            out.append(("registry", f"📋 {td['task']}"))
    for g in data.get("cost_unknown") or []:
        if g.get("unknown_records") or g.get("unreadable_ledgers"):
            out.append((f"cost-unknown:{g['repo']}:{g.get('unknown_records', 0)}:{len(g.get('unreadable_ledgers') or [])}",
                        f"💸 {g['repo']} " + _cost_text(g)))
    sc = (data.get("scorecard") or [{}])[0] or {}
    for w in sc.get("sample_warn") or []:
        out.append((f"sample:{w['key']}", f"📉 성적 점검 경고 — {w['text']}. 결론 내리지 말 것"))
    prev = data.get("defs_prev")  # 지난번에 본 정의 지문 (없으면 처음이라 알림 없음)
    for k, v in (sc.get("defs") or {}).items():
        if prev and k in prev and prev[k] != v:
            name = "성적 기준(건수·주·설명)" if k == "_global" else k
            out.append((f"defs:{k}:{v}", f"🔀 성적 정의 바뀜 — {name}. 바뀌기 전 성적과 직접 비교하지 말 것 (기간·기준을 중간에 바꾸면 비교가 틀어짐)"))
    return out


def _cost_text(g):
    parts = []
    if g.get("unknown_records"):
        parts.append(f"비용 모름 {g['unknown_records']}건")
    if g.get("unreadable_ledgers"):
        parts.append(f"못 읽은 장부 {len(g['unreadable_ledgers'])}개")
    return " · ".join(parts) + " — 비용 합계가 실제보다 작을 수 있음 (단가표·장부 확인)"


def due(found, sent, now, repeat_days=REPEAT_DAYS):
    """보낼 것만. sent = {key: 마지막으로 보낸 ISO 시각}."""
    out = []
    for key, line in found:
        last = sent.get(key)
        if last is None:
            out.append((key, line))
            continue
        try:
            then = datetime.fromisoformat(last)
        except ValueError:
            out.append((key, line))
            continue
        days = SAMPLE_REPEAT_DAYS if key.startswith("sample:") else repeat_days
        if now - then >= timedelta(days=days):
            out.append((key, line + " (계속)"))
    return out


def next_state(found, sent, sent_now, now):
    """풀린 key 는 지우고, 이번에 보낸 key 는 지금 시각으로."""
    keep = {k: v for k, v in sent.items() if k in {k for k, _ in found}}
    for k, _ in sent_now:
        keep[k] = now.isoformat(timespec="minutes")
    return keep


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    now = datetime.now(KST)
    data = {n: _load(n) for n in ("actions_usage", "decisions", "prs", "project_status", "tokens", "todos", "scorecard", "cost_unknown")}
    try:
        sent = json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        sent = {}
    try:
        data["defs_prev"] = json.loads(DEFS.read_text(encoding="utf-8"))
    except Exception:
        data["defs_prev"] = None
    found = find(data, now.date())
    send = due(found, sent, now)
    for _, line in send:
        print(line)
    if "--commit" in argv:
        if not STATE.parent.exists():
            sys.exit("보관함(ai-hq-inbox)이 옆 폴더에 없음 — 기록 못 함")
        cur = ((data.get("scorecard") or [{}])[0] or {}).get("defs")
        if cur:
            DEFS.write_text(json.dumps(cur, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        STATE.write_text(json.dumps(next_state(found, sent, send, now), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
