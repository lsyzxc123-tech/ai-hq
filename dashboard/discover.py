"""자율 운영 루프 A1: 기존 감지 결과 → 업무 후보 (어댑터, 읽기만, 비용 0, AI 0).

설계 docs/AUTONOMY_LOOP.md 2절. 후보 모양·검사·점수는 hq_core/agenda.py.
- 각 어댑터는 이미 있는 스크립트의 출력(또는 같은 파일)을 받아 후보 dict 목록을 돌려주는 순수 함수다.
- 후보 제목은 어댑터가 정한 틀 문장으로만 만든다. 보고서·PR·경고 원문을 지시로 옮기지 않는다(rules/agent-security.md).
  원문은 근거(evidence)에 위치(키·파일:줄)로만 남긴다.
- A1 은 출력만 한다. 원장(보관함 agenda.jsonl)에 쓰거나 실행하지 않는다. 예약에 넣는 것은 A2(승인 필요).

실행 (ai-hq 폴더):
  python dashboard/discover.py scan           # 로컬 파일 + dashboard/data/*.json(있으면) → 후보 JSON (네트워크 없음)
  python dashboard/discover.py plan           # scan → 합성 원장으로 merge·select·report 한 결과 (쓰기 없음)
  python dashboard/discover.py shadow ../ai-hq-inbox [회차id]
      # A2 그림자 회차 (사용자 승인 12-07): 보관함 agenda.jsonl 에 감지 줄만, agenda_shadow.jsonl 에 판단 한 줄 덧붙임.
      # 실행·복구·머지·AI 호출·네트워크 없음. 같은 회차 id 는 다시 안 씀. 커밋·푸시는 예약 회차가 한다.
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


def _cand(cid, *, now, kind, title, evidence, severity, gate, risk=1, unit="hq", reversible=True,
          ai_calls=0, minutes=5, usd=0, due=None, repo=None, paths=()):
    # usd: 0 = 추가 API 비용 없음 (AI 호출은 기존 예약 회차 = 구독 안에서). 종량 API 가 필요한 후보는 None(모름) → 자동 선택 안 됨.
    return {"id": cid, "unit": unit, "kind": kind, "title": title, "evidence": list(evidence),
            "detected_at": agenda.iso(now), "due": due, "severity": severity, "gate": gate, "risk": risk,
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

# key 앞부분 → (종류, severity, gate, risk, AI 호출, 제목 틀). None = 할 일이 없는 알림(정보) → 후보 아님.
# gate = 어떤 승인이 필요한가, risk = 잘못되면 피해 범위. 모르는 종류는 승인(애매하면 승인).
ALERT_MAP = {
    "actions": ("ops", 2, "pr", 2, 2, "Actions 무료 분 경고 원인 줄이기"),
    "actions-private": ("ops", 2, "pr", 2, 1, "비공개 저장소 Actions 재가동 원인 확인"),
    "wait": ("approval_wait", 1, "approval", 1, 0, "승인 대기 PR — 승인 묶음에 넣기"),
    "blocked": ("ops", 2, "auto", 1, 2, "부서 보고의 막힌 점 확인"),
    "token": ("security", 2, "approval", 2, 0, "토큰 만료 임박 — 다시 만들기(사용자)"),
    "registry": ("docs", 2, "auto", 2, 1, "조직 명부 오류 고치기"),
    "cost-unknown": ("money", 2, "auto", 2, 1, "비용 모름 원인 확인(단가표·장부)"),
    "defs": ("ops", 1, "auto", 1, 1, "성적 정의 바뀜 확인"),
    "sample": None,
}
UNKNOWN_ALERT = ("ops", 2, "approval", 2, 1, "새 종류 경고 확인")
# 사건을 가리키는 key 칸 수 (건수·보고 시각처럼 바뀌는 칸은 빼서, 같은 사건이 새 id 가 되지 않게)
ALERT_SPAN = {"actions": 3, "actions-private": 3, "wait": 2, "blocked": 2, "token": 3, "registry": 1,
              "cost-unknown": 2, "defs": 2}
PREFIX_RE = re.compile(r"^[a-z][a-z0-9\-]{0,31}$")


def from_alerts(found, now):
    """alerts.find() 결과 [(key, 줄)] → 후보. 줄 원문·key 원문은 쓰지 않는다: id·근거는 알려진 접두어 + key 해시."""
    out = []
    for key, _line in found:
        if not isinstance(key, str):
            continue
        prefix = key.split(":", 1)[0]
        spec = ALERT_MAP.get(prefix, UNKNOWN_ALERT) if PREFIX_RE.fullmatch(prefix) else UNKNOWN_ALERT
        if spec is None:
            continue
        name = prefix.replace("-", "_") if prefix in ALERT_MAP else "unknown"
        kind, sev, gate, risk, calls, title = spec
        span = ALERT_SPAN.get(prefix)
        incident = ":".join(key.split(":")[:span]) if span else key
        ref = f"alerts:{name}:{_h(incident, 16)}"
        out.append(_cand(ref, now=now, kind=kind, title=title, evidence=[ref], severity=sev, gate=gate, risk=risk,
                         ai_calls=calls, minutes=10 + 10 * calls))
    return out


# ---------- 신호등 (runs.json) ----------

def from_lamps(rows, now):
    """runs.collect() 결과 → 빨강·노랑·모름만 후보. 막힘(무료 한도)은 매달 풀려서 제외, 초록·— 제외."""
    out = []
    for r in rows or []:
        state, repo = r.get("state"), r.get("repo")
        if not isinstance(repo, str) or not agenda.NAME_RE.fullmatch(repo):
            continue
        if state in ("빨강", "노랑"):
            out.append(_cand(f"lamps:{repo}", now=now, kind="incident", title=f"{repo} 실행 {state} — 자동 복구 뒤에도 남음",
                             evidence=[f"runs:{repo}:{state}"], severity=2, gate="pr", risk=2, ai_calls=2, minutes=20,
                             repo=repo))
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
    """'## 일정' 표에서 날짜가 하루 넘게 지난 줄들 → 파일당 '지난 일정 줄 정리' 후보 하나 (규칙: 지난 줄은 지운다).
    줄마다 후보를 만들면 같은 파일 일이 한 회차에 하나씩만 돌아 기아 지표가 시작 전 정리 여부로 정해짐 (검증 6차) → 묶음.
    다 지우면 닫히고, 다시 지난 줄이 생기면 새 세대로 다시 열림."""
    lines, inside = [], False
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
        lines.append(f"{path}:{n}")
    if not lines:
        return []
    return [_cand("roadmap:schedule", now=now, kind="docs", title=f"지난 일정 줄 정리 ({len(lines)}줄)",
                  evidence=lines[:10], severity=0, gate="auto", ai_calls=0, minutes=5, repo="ai-hq", paths=[path])]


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
                         evidence=[f"{path}:{n}"], severity=1, gate=gate, risk=2, ai_calls=3, minutes=45,
                         reversible=gate != "approval"))
    return out


# ---------- 할 일 (dashboard/todos.md) ----------

PR_RE = re.compile(r"https://github\.com/lsyzxc123-tech/([\w.-]+)/pull/(\d+)")


def from_todos(text, now, pr_state=None, path="dashboard/todos.md"):
    """날짜(YYYY-MM-DD)가 지난 줄 → 낡았는지 확인 후보. pr_state(저장소, 번호) → 'open'|'closed'|None.
    근거 PR 이 이미 닫혔으면 '닫힌 PR 할 일 줄 정리'(사람에게 묻지 않고 정리).
    같은 파일 일이라 줄마다가 아니라 종류별로 묶는다(최대 2개: 닫힌 PR 줄·지난 줄). 지난 일정 줄과 같은 이유 (검증 7차)."""
    groups = {}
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
        groups.setdefault(st == "closed", []).append(f"{path}:{n}")
    out = []
    for closed in (True, False):
        if closed in groups:
            out.append(_cand("todos:closed-pr" if closed else "todos:stale", now=now, kind="docs",
                             title="닫힌 PR 할 일 줄 정리" if closed else "지난 할 일 줄 확인",
                             evidence=groups[closed][:10], severity=0, gate="auto", ai_calls=0 if closed else 1,
                             minutes=5, repo="ai-hq", paths=[path]))
    return out


# ---------- 정체 PR (dashboard/data/prs.json, build.py 가 만든 열린 PR 목록) ----------

def from_prs(prs, now, stale_days=7):
    """열린 지 stale_days 넘은 PR → '정체 PR 확인'. 승인 대기 PR 은 alerts 의 wait 가 맡으므로 뺀다(중복 방지). 초안 제외."""
    out = []
    for pr in prs or []:
        repo, num, opened = pr.get("repo"), pr.get("number"), pr.get("opened")
        if not (isinstance(repo, str) and agenda.NAME_RE.fullmatch(repo)) or type(num) is not int:
            continue
        if pr.get("waiting_approval") or pr.get("draft") or not isinstance(opened, str):
            continue
        try:
            age = (now.astimezone(KST).date() - datetime.strptime(opened[:10], "%Y-%m-%d").date()).days
        except ValueError:
            continue
        if age > stale_days:
            out.append(_cand(f"prs:{repo}#{num}", now=now, kind="ops", title=f"{repo} PR #{num} {age}일째 열림 — 정체 확인",
                             evidence=[f"prs:{repo}#{num}"], severity=1, gate="auto", ai_calls=1, minutes=10, repo=repo))
    return out


# ---------- 모으기 ----------

# 돌아야 하는 감지기 전부. scan 이 못 돌린 것(아직 연결 안 된 것 포함)은 missing 으로 넘겨 보고가 빠지지 않게 한다.
# 설계 2절 표의 9개와 같아야 한다 (tests 가 확인). A1 은 네트워크·보관함을 안 읽어 inbox·approvals·security 는 A2 에서 연결.
EXPECTED = ("inbox", "lamps", "alerts", "approvals", "prs", "roadmap", "issues", "todos", "security")
STALE_HOURS = 26  # dashboard/data 는 하루 2번 만든다 → 이보다 오래되면 오래된 정보로 보고 감지기 실패 처리


def scan(now=None, root=HQ):
    """로컬 파일과 dashboard/data/*.json 만 읽는다 (네트워크 없음).
    → (후보, 정상으로 돈 감지기 집합, 못 돈 감지기 목록). 못 돈 감지기의 열린 후보는 merge 가 닫지 않는다."""
    now = now or datetime.now(timezone.utc)
    cands, ran, missing = [], set(), []

    def built_age():
        """build.py 가 적은 만든 시각(built_kst) 기준 나이(시간). 못 읽으면 None."""
        try:
            b = json.loads((root / "dashboard" / "data" / "built.json").read_text(encoding="utf-8"))[0]
            t = datetime.strptime(b["built_kst"], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
            return (now - t).total_seconds() / 3600, b
        except Exception:
            return None, {}

    def read(rel, name, max_age_h=None):
        """max_age_h 가 있으면 파일 mtime 과 built.json 의 만든 시각 중 더 오래된 쪽으로 신선도를 본다."""
        p = root / rel
        try:
            if max_age_h is not None:
                age = (now - datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)).total_seconds() / 3600
                bage, _ = built_age()
                if bage is None or max(age, bage) > max_age_h or bage < -1:
                    missing.append(f"{name}(오래됨)")
                    return None
            return p.read_text(encoding="utf-8")
        except OSError:
            missing.append(f"{name}(없음)")
            return None

    for rel, name, fn in (("roadmap.md", "roadmap", from_schedule), ("docs/KNOWN_ISSUES.md", "issues", from_known_issues),
                          ("dashboard/todos.md", "todos", from_todos)):
        t = read(rel, name)
        if t is not None:
            cands += fn(t, now)
            ran.add(name)
    _, built = built_age()
    for rel, name, fn in (("dashboard/data/runs.json", "lamps", from_lamps),
                          ("dashboard/data/prs.json", "prs", from_prs)):
        if name == "prs" and built.get("prs_known") is not True and (root / rel).exists():
            missing.append("prs(모름)")  # build 가 PR 목록을 못 받으면 [] 를 씀 → 돈 것으로 보면 열린 후보가 다 닫힘
            continue
        t = read(rel, name, STALE_HOURS)
        if t is not None:
            try:
                rows = json.loads(t)
                if name == "lamps" and not rows:  # 명부가 깨져도 build 는 빈 목록을 씀 → 램프가 하나도 없으면 못 본 것
                    missing.append("lamps(빈 자료)")
                    continue
                if name == "lamps" and any(not isinstance(r, dict) or not isinstance(r.get("repo"), str)
                                           or not isinstance(r.get("state"), str) for r in rows):
                    raise ValueError("lamps 줄 모양")
                if name == "prs" and (not isinstance(rows, list) or any(
                        not isinstance(r, dict) or not isinstance(r.get("repo"), str) or type(r.get("number")) is not int
                        or not isinstance(r.get("opened"), str) for r in rows)):
                    raise ValueError("prs 줄 모양")
                cands += fn(rows, now)
                ran.add(name)
            except (ValueError, TypeError, AttributeError):
                missing.append(f"{name}(형식)")
    # alerts: build.py 가 만든 dashboard/data 를 alerts.find 로 (네트워크 없음). 자료 묶음이 오래됐으면 못 돈 것으로.
    if read("dashboard/data/built.json", "alerts", STALE_HOURS) is not None:
        try:
            import alerts as alerts_mod
            data_dir = root / "dashboard" / "data"
            # 8개 전부: 없거나 깨지거나 목록이 아니면 경고가 '없음'으로 보임 → 못 돈 것 (alerts._load 는 깨진 파일을 [] 로 바꿈)
            need = ("actions_usage", "prs", "project_status", "tokens", "decisions", "todos", "scorecard", "cost_unknown")
            if built.get("prs_known") is not True:
                raise ValueError("alerts 자료 빠짐")
            for n in need:  # alerts._load 는 깨진 파일을 [] 로 바꾸므로 여기서 먼저 확인 (검증 4차)
                v = json.loads((data_dir / f"{n}.json").read_text(encoding="utf-8"))
                if not isinstance(v, list) or (n in ("project_status", "tokens", "actions_usage") and not v):
                    raise ValueError(f"alerts 자료 {n} 비었음")
            data = {n: alerts_mod._load(n, data_dir) for n in ("actions_usage", "decisions", "prs", "project_status",
                                                               "tokens", "todos", "scorecard", "cost_unknown")}
            data["defs_prev"] = None  # 성적 정의 비교는 보관함 기록이 필요 → A2
            cands += from_alerts(alerts_mod.find(data, now.astimezone(KST).date()), now)
            ran.add("alerts")
        except Exception:
            missing.append("alerts(형식)")
    told = {m.split("(")[0] for m in missing}
    # A1 scan 은 네트워크·보관함을 안 읽는다: inbox·approvals·security 는 A2 에서 연결. 그 전까지는 '연결 안 됨'(요약 숫자에만).
    missing += [f"{n}(연결 안 됨)" for n in EXPECTED if n not in ran and n not in told]
    return cands, ran, missing


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else "scan"
    now = datetime.now(timezone.utc)
    cands, ran, missing = scan(now)
    if cmd == "scan":
        print(json.dumps({"candidates": cands, "ran": sorted(ran), "missing": missing}, ensure_ascii=False, indent=1))
        return 0
    if cmd == "plan":
        lines, rejected = agenda.merge(agenda.replay([], now), cands, now, ran=ran)
        book = agenda.replay(lines, now)
        picked, skipped = agenda.select(book, now)
        rep = agenda.report(book, now, missing=missing)
        print(json.dumps({"candidates": len(cands), "rejected": rejected, "missing": missing, "picked": picked,
                          "skipped": skipped, "report": rep}, ensure_ascii=False, indent=1))
        return 0
    if cmd == "shadow" and len(argv) in (2, 3):
        return shadow(Path(argv[1]), now, cands, ran, missing, argv[2] if len(argv) == 3 else None)
    if cmd == "judge" and len(argv) in (2, 3):
        return judge(Path(argv[1]), int(argv[2]) if len(argv) == 3 else None)
    print(__doc__)
    return 2


def _read_jsonl(p):
    if not p.exists():
        return []
    out = []
    for n, raw in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if raw.strip():
            out.append(json.loads(raw))  # 깨진 줄이면 멈춤 (fail closed, 고치지 않고 사람에게)
    return out


# 감지 결과를 정하는 코드 전부: 후보 어댑터·경고 규칙·자료 생성(build 와 그것이 부르는 신호등·사용량·토큰·한 줄 보고·성적표·명부)·정책
DET_FILES = ("dashboard/discover.py", "dashboard/alerts.py", "dashboard/build.py", "dashboard/runs.py",
             "dashboard/usage.py", "dashboard/expiry.py", "dashboard/status.py", "dashboard/scorecard.py",
             "dashboard/registry.py", "hq_core/agenda.py")


def det_hash():
    """감지·정책 코드 해시 (DET_FILES, 줄바꿈 LF 로 맞춤 → Windows 체크아웃에서도 같음).
    바뀌면 새 시도(attempt): 그 전 기록은 판정에서 빼고, 새 시도 시작 뒤에 옛 해시 기록이 끼면 섞인 기록."""
    h = hashlib.sha256()
    for rel in DET_FILES:
        h.update(rel.encode("utf-8") + b"\0" + (HQ / rel).read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()[:16]


FREEZE = HQ / "registry" / "a2_freeze.json"


def freeze():
    """A2 고정 정보 (registry/a2_freeze.json): 이번 시도 번호·시작 시각·고정 해시·지난 시도 기록."""
    return json.loads(FREEZE.read_text(encoding="utf-8"))


def judge(inbox, attempt=None):
    """A2 공식 판정: 보관함 agenda_shadow.jsonl 전체 + agenda_labels.json 을 직접 읽는다 (골라 넘기기 불가).
    시도 번호로 가른다(같은 해시가 다시 와도 옛 시도 기록은 안 섞임). 지난 시도는 그 시도의 고정 해시로 다시 잰다."""
    fz = freeze()
    attempt = attempt or fz["attempt"]
    h = [x for x in fz["history"] if x["attempt"] == attempt]
    if attempt == fz["attempt"] and not h:   # 돌고 있는 시도: 지금 코드 해시로
        want, start, frm = det_hash(), fz["attempt_start"], fz["attempt_start"]
    elif attempt == fz["attempt"]:
        # 판정이 끝난 이번 시도(active=false, 결과가 history 에 있음): 그때 고정했던 해시로 다시 잰다
        # (고정이 풀린 뒤 감지 코드가 바뀌어도 끝난 판정 숫자는 그대로)
        want, start, frm = h[0]["det_hash"], fz["attempt_start"], fz["attempt_start"]
    else:
        if not h:
            print("모르는 시도")
            return 2
        want, start, frm = h[0]["det_hash"], h[0]["to"], h[0]["from"]
    recs = _read_jsonl(inbox / "agenda_shadow.jsonl")
    after_close = 0
    if h:
        # 끝난 시도: 종료 시각(to) 뒤에 같은 번호로 붙은 줄은 판정 밖 (고정이 꺼진 뒤에도 회차는 같은 번호로 계속 기록한다).
        # 숨기지 않고 개수를 after_close_ignored 로 보여 준다
        keep = [r for r in recs if not (isinstance(r, dict) and r.get("attempt") == attempt
                                        and isinstance(r.get("at"), str) and r["at"] >= h[0]["to"])]
        after_close, recs = len(recs) - len(keep), keep
    lp = inbox / "agenda_labels.json"
    labels = json.loads(lp.read_text(encoding="utf-8")) if lp.exists() else None
    m = agenda.metrics(recs, labels=labels, det_hash=want, attempt=attempt, attempt_start=start, attempt_from=frm)
    res, ok = agenda.judge(m)
    out = {"pass": ok, "attempt": attempt, "criteria_version": agenda.A2_CRITERIA["version"], "result": res, "metrics": m}
    if after_close:
        out["after_close_ignored"] = after_close  # 종료 뒤에 붙은 줄 수 (판정에 안 넣음, 숨기지 않고 표시)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if ok else 1


def shadow(inbox, now, cands, ran, missing, round_id=None):
    """A2 그림자 회차 한 번. 덧붙이기만 하고 지난 줄은 고치지 않는다.
    두 회차 경쟁: 예약 절차가 시작 전 보관함을 원격과 맞추고, 푸시가 거부되면 로컬 커밋을 버리고(원격으로 reset) 다시 돈다."""
    if not (inbox / "CLAUDE.md").exists():
        print("보관함 폴더 아님")
        return 2
    round_id = round_id or "s" + now.astimezone(KST).strftime("%Y%m%d-%H")
    led, shp = inbox / "agenda.jsonl", inbox / "agenda_shadow.jsonl"
    prev = _read_jsonl(shp)
    if any(r.get("round") == round_id for r in prev):
        print(f"그림자 {round_id}: 이미 기록됨 (건너뜀)")
        return 0
    cur, fz = det_hash(), freeze()
    if fz.get("active") and cur != fz["det_hash"]:
        # 고정 파일이 바뀜 → 기록하지 않는다(쓰면 이번 시도가 섞인 기록으로 영구 불합격). 예약 회차가 한 줄 알림
        print(f"A2 고정 파일 바뀜: 감지 코드 해시 {cur} ≠ 고정 {fz['det_hash']} — 그림자 기록 안 함 (되돌리거나 재시작 승인)")
        return 3
    att = fz["attempt"]
    if fz.get("attempt_start") and agenda.iso(now) < fz["attempt_start"]:
        print(f"A2 {att}차 시도 시작 전 ({fz['attempt_start']}) — 그림자 기록 안 함")
        return 0
    served = {x["effect"] for r in prev if r.get("mode") == "shadow" and r.get("attempt") == att
              and r.get("det_hash") == cur and r.get("cfg_hash") == agenda.cfg_hash()
              for x in r.get("picked", []) if "effect" in x}  # 이번 시도 것만 (같은 해시라도 옛 시도 선택은 안 씀)
    new, rec = agenda.shadow_round(_read_jsonl(led), cands, now, ran=ran, missing=missing, round_id=round_id,
                                   served=served, attempt=att)
    rec["det_hash"] = cur
    for p, rows in ((led, new), (shp, [rec])):
        if rows:
            with p.open("a", encoding="utf-8", newline="\n") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    a = rec["alerts"]
    print(f"그림자 {round_id}: 감지 줄 {len(new)} · 선택 {len(rec['picked'])} · 못 돈 감지기 {len(rec['missing'])} · "
          f"원장 오류 {rec['ledger_errors']} · 즉시 {len(a['immediate'])} · 하루 {len(a['daily'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
