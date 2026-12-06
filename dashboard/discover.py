"""자율 운영 루프 A1: 기존 감지 결과 → 업무 후보 (어댑터, 읽기만, 비용 0, AI 0).

설계 docs/AUTONOMY_LOOP.md 2절. 후보 모양·검사·점수는 hq_core/agenda.py.
- 각 어댑터는 이미 있는 스크립트의 출력(또는 같은 파일)을 받아 후보 dict 목록을 돌려주는 순수 함수다.
- 후보 제목은 어댑터가 정한 틀 문장으로만 만든다. 보고서·PR·경고 원문을 지시로 옮기지 않는다(rules/agent-security.md).
  원문은 근거(evidence)에 위치(키·파일:줄)로만 남긴다.
- A1 은 출력만 한다. 원장(보관함 agenda.jsonl)에 쓰거나 실행하지 않는다. 예약에 넣는 것은 A2(승인 필요).

실행 (ai-hq 폴더):
  python dashboard/discover.py scan           # 로컬 파일 + dashboard/data/*.json(있으면) → 후보 JSON (네트워크 없음)
  python dashboard/discover.py plan           # scan → 합성 원장으로 merge·select·report 한 결과 (쓰기 없음)
"""

import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ = HERE.parent
sys.path.insert(0, str(HQ))
from hq_core import agenda  # noqa: E402

KST = timezone(timedelta(hours=9))


def _h(text, n=10):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def _key(text):
    """id 에 쓸 수 있게 공백·제어 글자를 '_' 로, 길이 제한."""
    return re.sub(r"[\s\x00-\x1f\x7f]+", "_", text)[:180] or "_"


def _cand(cid, *, now, kind, title, evidence, severity, gate, unit="hq", reversible=True,
          ai_calls=0, minutes=5, usd=0, due=None, repo=None, paths=()):
    return {"id": cid, "unit": unit, "kind": kind, "title": title, "evidence": list(evidence),
            "detected_at": agenda.iso(now), "due": due, "severity": severity, "gate": gate,
            "reversible": reversible, "est": {"ai_calls": ai_calls, "minutes": minutes, "usd": usd},
            "repo": repo, "paths": list(paths)}


# ---------- 들어온 일 (precheck count) ----------

def from_precheck(counts, now):
    """precheck.count() 결과 {orders, reports, decisions, unreadable} → 후보."""
    out = []
    spec = {"orders": ("새 지시 처리", 2), "reports": ("새 보고서 수집", 1), "decisions": ("승인 버튼 처리", 2)}
    for k, (title, calls) in spec.items():
        n = counts.get(k)
        if isinstance(n, int) and not isinstance(n, bool) and n > 0:
            out.append(_cand(f"inbox:{k}", now=now, kind="ops", title=f"{title} ({n}건)",
                             evidence=[f"precheck:{k}={n}"], severity=1, gate="pr" if k == "decisions" else "auto",
                             ai_calls=calls, minutes=15))
    lost = counts.get("unreadable") or []
    if lost:
        out.append(_cand("inbox:unreadable", now=now, kind="incident", title=f"사전 점검이 못 읽은 저장소 {len(lost)}개",
                         evidence=[f"precheck:unreadable={len(lost)}"], severity=2, gate="auto", ai_calls=1, minutes=10))
    return out


# ---------- 경고 (alerts.find 의 key) ----------

# key 앞부분 → (종류, severity, gate, AI 호출, 제목 틀). None = 할 일이 없는 알림(정보) → 후보 아님.
ALERT_MAP = {
    "actions": ("ops", 2, "pr", 2, "Actions 무료 분 경고 원인 줄이기"),
    "actions-private": ("ops", 2, "pr", 1, "비공개 저장소 Actions 재가동 원인 확인"),
    "wait": ("approval_wait", 1, "approval", 0, "승인 대기 PR — 승인 묶음에 넣기"),
    "blocked": ("ops", 2, "auto", 2, "부서 보고의 막힌 점 확인"),
    "token": ("security", 3, "approval", 0, "토큰 만료 임박 — 다시 만들기(사용자)"),
    "registry": ("docs", 2, "auto", 1, "조직 명부 오류 고치기"),
    "cost-unknown": ("money", 2, "auto", 1, "비용 모름 원인 확인(단가표·장부)"),
    "defs": ("ops", 1, "auto", 1, "성적 정의 바뀜 확인"),
    "sample": None,
}


def from_alerts(found, now):
    """alerts.find() 결과 [(key, 줄)] → 후보. 줄 원문은 쓰지 않는다(키만 근거)."""
    out = []
    for key, _line in found:
        prefix = key.split(":", 1)[0]
        spec = ALERT_MAP.get(prefix, ("ops", 1, "auto", 1, "새 종류 경고 확인"))
        if spec is None:
            continue
        kind, sev, gate, calls, title = spec
        out.append(_cand(f"alerts:{_key(key)}", now=now, kind=kind, title=title, evidence=[f"alerts:{_key(key)}"],
                         severity=sev, gate=gate, ai_calls=calls, minutes=10 + 10 * calls,
                         reversible=gate != "approval"))
    return out


# ---------- 신호등 (runs.json) ----------

def from_lamps(rows, now):
    """runs.collect() 결과 → 빨강·노랑·모름만 후보. 막힘(무료 한도)은 매달 풀려서 제외, 초록·— 제외."""
    out = []
    for r in rows or []:
        state, repo = r.get("state"), r.get("repo")
        if not isinstance(repo, str) or not agenda.NAME_RE.match(repo):
            continue
        if state in ("빨강", "노랑"):
            out.append(_cand(f"lamps:{repo}", now=now, kind="incident", title=f"{repo} 실행 {state} — 자동 복구 뒤에도 남음",
                             evidence=[f"runs:{repo}:{state}"], severity=2, gate="pr", ai_calls=2, minutes=20, repo=repo))
        elif state == "모름":
            out.append(_cand(f"lamps:{repo}", now=now, kind="ops", title=f"{repo} 실행 기록 못 읽음",
                             evidence=[f"runs:{repo}:모름"], severity=1, gate="auto", ai_calls=1, minutes=10))
    return out


# ---------- 로드맵 일정 (roadmap.md '## 일정') ----------

DATE_RE = re.compile(r"^(?:(\d{4})-)?(\d{1,2})-(\d{1,2})")


def _date(cell, now):
    """'12-03 07:00' · '2027-01-19' · '12-07 ~ 12-18'(끝 날짜) · '12-09 뒤' → KST 그날 끝(UTC). 모르면 None."""
    cell = cell.strip()
    if "~" in cell:
        cell = cell.split("~", 1)[1].strip()
    m = DATE_RE.match(cell)
    if not m or "뒤" in cell or cell.endswith("~"):
        return None
    y = int(m.group(1)) if m.group(1) else now.astimezone(KST).year
    try:
        d = datetime(y, int(m.group(2)), int(m.group(3)), 23, 59, tzinfo=KST)
    except ValueError:
        return None
    if not m.group(1) and d - now > timedelta(days=180):  # 연도 없는 날짜가 반년 넘게 미래면 작년 것
        d = d.replace(year=y - 1)
    return d.astimezone(timezone.utc)


def from_schedule(text, now, path="roadmap.md"):
    """'## 일정' 표에서 날짜가 하루 넘게 지난 줄 → '지난 일정 줄 정리' 후보 (규칙: 지난 줄은 지운다)."""
    out, inside = [], False
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            inside = line.strip() == "## 일정"
            continue
        if not inside or not line.startswith("|") or set(line) <= set("|- "):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or cells[0] == "날짜":
            continue
        d = _date(cells[0], now)
        if d is None or now - d < timedelta(days=1):
            continue
        out.append(_cand(f"roadmap:schedule:{_h(line)}", now=now, kind="docs", title="지난 일정 줄 정리",
                         evidence=[f"{path}:{n}"], severity=0, gate="auto", ai_calls=0, minutes=5,
                         repo="ai-hq", paths=[path]))
    return out


# ---------- 미해결 문제 (docs/KNOWN_ISSUES.md) ----------

def from_known_issues(text, now, path="docs/KNOWN_ISSUES.md"):
    """해결 칸이 비었고 담당에 Claude 가 있는 줄 → 부채 후보. 운영 전환 차단 조건·승인 필요 줄은 approval."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.startswith("| 20"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 5 or cells[4]:
            continue
        owner = cells[3]
        if "Claude" not in owner:
            continue
        gate = "approval" if ("승인" in owner or "차단 조건" in owner) else "pr"
        out.append(_cand(f"issues:{_h(cells[1])}", now=now, kind="debt", title="담당 Claude 미해결 문제",
                         evidence=[f"{path}:{n}"], severity=1, gate=gate, ai_calls=3, minutes=45,
                         reversible=gate != "approval"))
    return out


# ---------- 할 일 (dashboard/todos.md) ----------

PR_RE = re.compile(r"https://github\.com/lsyzxc123-tech/([\w.-]+)/pull/(\d+)")


def from_todos(text, now, pr_state=None, path="dashboard/todos.md"):
    """날짜(YYYY-MM-DD)가 지난 줄 → 낡았는지 확인 후보. pr_state(저장소, 번호) → 'open'|'closed'|None.
    근거 PR 이 이미 닫혔으면 '닫힌 PR 할 일 줄 정리'(사람에게 묻지 않고 정리)."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.startswith("| 20"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        try:
            d = datetime.strptime(cells[0], "%Y-%m-%d").replace(hour=23, minute=59, tzinfo=KST)
        except ValueError:
            continue
        if now - d.astimezone(timezone.utc) < timedelta(days=1):
            continue
        m = PR_RE.search(line)
        st = pr_state(m.group(1), int(m.group(2))) if (m and pr_state) else None
        title = "닫힌 PR 할 일 줄 정리" if st == "closed" else "지난 할 일 줄 확인"
        out.append(_cand(f"todos:{_h(line)}", now=now, kind="docs", title=title, evidence=[f"{path}:{n}"],
                         severity=0, gate="auto", ai_calls=0 if st == "closed" else 1, minutes=5,
                         repo="ai-hq", paths=[path]))
    return out


# ---------- 모으기 ----------

def scan(now=None, root=HQ):
    """로컬 파일과 dashboard/data/*.json 만 읽는다 (네트워크 없음). 못 읽은 원천은 건너뛰고 이름을 남긴다."""
    now = now or datetime.now(timezone.utc)
    cands, missing = [], []

    def read(rel):
        try:
            return (root / rel).read_text(encoding="utf-8")
        except OSError:
            missing.append(rel)
            return None

    t = read("roadmap.md")
    if t is not None:
        cands += from_schedule(t, now)
    t = read("docs/KNOWN_ISSUES.md")
    if t is not None:
        cands += from_known_issues(t, now)
    t = read("dashboard/todos.md")
    if t is not None:
        cands += from_todos(t, now)
    runs = read("dashboard/data/runs.json")
    if runs is not None:
        try:
            cands += from_lamps(json.loads(runs), now)
        except ValueError:
            missing.append("dashboard/data/runs.json(형식)")
    return cands, missing


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else "scan"
    now = datetime.now(timezone.utc)
    cands, missing = scan(now)
    if cmd == "scan":
        print(json.dumps({"candidates": cands, "missing": missing}, ensure_ascii=False, indent=1))
        return 0
    if cmd == "plan":
        st, err = agenda.replay([])
        lines, rejected = agenda.merge(st, cands, now)
        st, err = agenda.replay(lines)
        picked, skipped = agenda.select(st, now, errors=err)
        rep = agenda.report(st, now, errors=err)
        print(json.dumps({"candidates": len(cands), "rejected": rejected, "missing": missing, "picked": picked,
                          "skipped": skipped, "report": rep}, ensure_ascii=False, indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
