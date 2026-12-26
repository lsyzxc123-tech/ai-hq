"""1시간 예약 작업 사전 점검 (사용량 아끼기).

공개 ai-hq 의 무료 Actions(`hq-precheck.yml`)가 예약 작업보다 먼저 돌아 처리할 것이 있는지 센다.
- 사이트 지시: 보관함 orders.jsonl 의 대기·처리 중
- 새 보고서: 명부의 비공개 저장소 + 보관함 reports/ (reports.py 와 같은 기준)
- 승인 버튼: ai-hq decisions.csv 의 PR 마다 마지막 줄이 `처리 대기` 이거나 처리일이 된 `예약`
결과는 비공개 보관함의 `precheck.json` 에 숫자만 쓴다 (내용이 바뀔 때만 커밋 → 빈 회차에는 커밋 없음).
같은 회차의 작업 기록판(ledger.py sync) 결과도 `ledger` 칸에 적는다: OK / FAIL. 하나라도 OK 가 아니면 회차 상태는
PARTIAL(숫자는 썼고 기록판 실패) 또는 FAIL(숫자·보관함 쓰기 실패)이고, 워크플로는 녹색으로 끝나지 않는다 (12-10 P5).
claude.ai 대시보드 저장 칸은 Actions 가 못 읽으므로 예약 작업이 직접 본다.

예약 작업(Claude)은 첫 단계에서 `python dashboard/precheck.py gate` 하나만 돌린다.
- 사전 점검의 가장 최근 실행이 성공으로 끝났고(진행 중·실패·PARTIAL·조회 불가면 전체 확인) 100분 안이며, 기록판 OK, 세 수가 모두 0 이면 "처리할 것 없음" (종료 코드 0)
- 아니면 "할 일 있음 …" 또는 "사전 점검 없음/오래됨 → 전체 확인" (종료 코드 10) — 원래 순서대로 전부 본다
- 사전 점검이 못 읽은 저장소(보관함 포함)가 있으면 전체 확인 (놓치지 않는 쪽)
- 도메인 지시(보관함 GitHub 이슈)는 gate 가 직접 1번 더 센다 (`with_issue_orders`). 열린 것이 있거나 조회 실패면 전체 확인

실행:
  python dashboard/precheck.py count            # 세 수 JSON 출력 (Actions)
  python dashboard/precheck.py write --ledger OK|FAIL   # 보관함 precheck.json 에 씀(같은 회차 기록판 결과 포함), 바뀌었으면 "changed" 출력
  python dashboard/precheck.py gate             # 예약 작업 첫 단계
  python dashboard/precheck.py kick             # 예약이 안 뜬 공개 엔진 정기 실행을 깨움 (gate 가 매 회차 자동으로 부름)
  python dashboard/precheck.py stale            # 대기 알림: 4일 넘게 기다린 승인 대기 PR (하루 한 번, KST 09시대 회차만)

대기 알림 (비용 0): 예약 작업이 gate 다음에 `stale` 을 돌려, 출력이 있으면 프로젝트 채팅에 올린다 (폰 푸시가 켜진 채팅).
- 승인 대기 = 열린 PR 중 제목에 「승인」이 있는 것 (대시보드와 같은 기준). 초안·pr_notes.md 의 `숨김` PR 은 뺌
- 이미 승인·보류 버튼을 누른 PR(decisions.csv 에 줄이 있는 것)도 뺌 — 사용자가 이미 답한 것. 단 승인이 만료됐으면(expiry.py) 다시 알림에 잡힘
- 마감 알림: pr_notes.md 마감 칸이 `M/D` 로 시작하는 PR 이 내일 마감이거나 이미 지났으면 같이 출력 (같은 방식, 하루 한 번)
- 하루 한 번: 상태 파일 없이 KST 09시대(09:13 회차)에만 출력한다. 다른 회차는 조용. `--force` 는 시각 무시
- PR 제목은 비공개 저장소 것일 수 있어 공개 Actions 에서 돌리지 않는다 (예약 작업 안에서만)
"""
import argparse
import csv
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import expiry  # noqa: E402
import orders  # noqa: E402
import reports  # noqa: E402

OWNER = "lsyzxc123-tech"
HQ_REPO = "ai-hq"
WORKFLOW = "hq-precheck.yml"
FLAG = "precheck.json"
DECISIONS = HERE / "decisions.csv"
FUTURE_SKEW_MIN = 5  # 시계 어긋남 허용
MAX_AGE_MIN = 100
KST = timezone(timedelta(hours=9))


def decisions_due(path=DECISIONS, today=None):
    """PR 마다 마지막 줄이 처리 대기이거나, 처리일(note 의 '처리일 YYYY-MM-DD')이 오늘(KST) 이전인 예약."""
    today_given = today is not None
    today = today or datetime.now(KST).strftime("%Y-%m-%d")
    last = {}
    if path.exists():
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                last[(r.get("repo"), r.get("number"))] = r
    now = datetime.strptime(today, "%Y-%m-%d").replace(tzinfo=KST) if today_given else datetime.now(timezone.utc)
    n = 0
    for r in last.values():
        st = (r.get("status") or "").strip()
        if expiry.effective(r, now)[0] in ("만료", "대상 바뀜"):
            continue  # 만료된 승인은 처리하지 않음 (expiry.py) — 사용자가 다시 눌러야 함
        if st == "처리 대기":
            n += 1
        elif st == "예약":
            note = r.get("note") or ""
            i = note.find("처리일 ")
            day = note[i + 4:i + 14] if i >= 0 else ""
            if not day or day <= today:  # 처리일을 못 읽으면 사람이 보게 센다
                n += 1
    return n


def count():
    """{orders, reports, decisions, unreadable}. 보관함을 못 받았으면 unreadable 에 보관함이 들어간다."""
    lost = []
    if (orders.INBOX / ".git").exists() or orders.PATH.exists():
        pend = sum(o["status"] in orders.OPEN for o in orders.current())
    else:
        pend, lost = 0, [reports.INBOX_REPO]
    listing = {}
    for repo, is_public in reports.targets():
        if is_public or repo in lost:  # 공개 저장소의 보고서는 공개 점검이 잡는다
            continue
        files = reports.list_reports(repo)
        if files is None:
            lost.append(repo)
        else:
            listing[repo] = files
    new = reports.find_new(listing, reports.seen())
    return {"orders": pend, "reports": len(new), "decisions": decisions_due(), "unreadable": sorted(lost)}


LEDGER_STATES = ("OK", "FAIL")


def write(ledger=None):
    """ledger = 같은 회차 기록판 동기화 결과(OK/FAIL). 빠지면 기록하지 않음 → gate 가 '모름' 으로 전체 확인."""
    data = count()
    if ledger is not None:
        if ledger not in LEDGER_STATES:
            raise ValueError(f"ledger 는 {'/'.join(LEDGER_STATES)} 중 하나")
        data["ledger"] = ledger
    p = orders.INBOX / FLAG
    text = json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n"
    old = p.read_text(encoding="utf-8") if p.exists() else ""
    if old != text:
        p.write_text(text, encoding="utf-8")
        print("changed")


def _gh(path, raw=False):
    cmd = ["gh", "api", "-X", "GET", path]
    if raw:
        cmd += ["-H", "Accept: application/vnd.github.raw"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        return None
    return out.stdout if raw else json.loads(out.stdout)


def decide(flag, run, now=None):
    """→ (끝내도 되는지, 한 줄). run = 사전 점검의 **가장 최근 실행**(상태 무관) {status, conclusion, updated_at}.
    최근 '성공' 실행만 보면, 최신 실행이 실패(PARTIAL·FAIL)했는데 이전 회차의 OK 파일이 남아 조용히 끝날 수 있다 (12-10 검토).
    그래서 최신 실행이 완료·성공이 아니면(진행 중·실패·취소·모름) 파일 내용과 상관없이 전체 확인."""
    now = now or datetime.now(timezone.utc)
    if run is None:
        return False, "사전 점검 실행 조회 불가 → 전체 확인"
    if not run:
        return False, "사전 점검 없음 → 전체 확인"
    if run.get("status") != "completed":
        return False, f"최신 사전 점검 실행이 끝나지 않음({run.get('status') or '모름'}) → 전체 확인"
    if run.get("conclusion") != "success":
        return False, (f"최신 사전 점검 실행 {run.get('conclusion') or '결과 모름'} (PARTIAL·FAIL 포함) "
                       "→ 이전 결과 파일은 안 믿고 전체 확인")
    try:
        at = datetime.strptime(run["updated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return False, "사전 점검 실행 시각 모름 → 전체 확인"
    if at - now > timedelta(minutes=FUTURE_SKEW_MIN):  # 미래 시각은 '방금' 으로 통과시키지 않음 (시계 이상·손상)
        return False, "사전 점검 실행 시각이 미래 → 전체 확인"
    if now - at > timedelta(minutes=MAX_AGE_MIN):
        return False, f"사전 점검 오래됨 ({int((now - at).total_seconds() // 60)}분 전) → 전체 확인"
    if not isinstance(flag, dict) or not all(type(flag.get(k)) is int and flag[k] >= 0 for k in ("orders", "reports", "decisions")):
        return False, "사전 점검 결과 못 읽음(숫자 아님·음수) → 전체 확인"  # bool·음수가 합계를 0 으로 만들어 '처리할 것 없음' 이 되는 것 방지
    lost = flag.get("unreadable")
    if not isinstance(lost, list) or not all(isinstance(x, str) for x in lost):
        return False, "사전 점검 못 읽은 저장소 칸 형식 이상 → 전체 확인"
    if lost:
        return False, f"사전 점검이 못 읽은 저장소 {','.join(lost or ['?'])} → 전체 확인"
    led = flag.get("ledger")
    if led == "FAIL":
        return False, "사전 점검 PARTIAL: 작업 기록판 동기화 실패 → 전체 확인 (ledger.py verify 로 사슬 대조)"
    if led != "OK":
        return False, "사전 점검 기록판 상태 모름 → 전체 확인"
    total = flag["orders"] + flag["reports"] + flag["decisions"]
    if total == 0:
        return True, "처리할 것 없음"
    return False, f"할 일 있음: 지시 {flag['orders']} · 보고서 {flag['reports']} · 승인 {flag['decisions']}"


def issue_order_count(iss, page=100):
    """열린 이슈 첫 쪽 → 도메인 지시 수. 목록이 꽉 찼는데(page 개) 지시가 0이면 뒷 쪽에 있을 수 있어 셀 수 없음(None = 전체 확인).
    조회 실패(목록이 아님)도 None. 지시가 1개라도 보이면 어차피 전체 확인이라 그 수를 그대로 쓴다."""
    if not isinstance(iss, list):
        return None
    n = orders.open_issue_orders(iss)
    return None if n == 0 and len(iss) >= page else n


def with_issue_orders(ok, line, n):
    """도메인 지시(보관함 GitHub 이슈, 계정 주인 것) 수를 gate 판정에 합친다. n=None(조회 실패)이면 전체 확인 (놓치지 않는 쪽).
    Actions 사전 점검은 이슈를 세지 않으므로(공개 로그에 비공개 이슈 수를 남기지 않음) 예약 작업 gate 가 직접 1번 GET 한다."""
    if n is None:
        return False, (f"{line} · " if not ok else "") + "도메인 지시(이슈) 조회 불가 → 전체 확인"
    if n == 0:
        return ok, line
    if ok:
        return False, f"할 일 있음: 도메인 지시 {n}"
    return False, f"{line} · 도메인 지시 {n}"


def gate():
    try:  # 신호등 빨강·노랑 자동 복구 (heal.py). 실패해도 아래 점검은 계속
        heal_round()
    except Exception as e:
        print(f"복구 확인 오류 ({type(e).__name__})")
    try:  # 예약 감시 (schedwatch.py, 읽기 전용): 업무별 예정 회차·기한으로 미실행·지연·실패·건너뜀·결과물 누락·오래된 자료·감시 자체 미실행
        watch_round()
    except Exception as e:
        _ALERTED.append(1)
        print(f"감시 경보: 예약 감시가 못 돌았음 ({type(e).__name__}) → 이번 회차 예약·실행 이상을 판정 못 함")
    try:  # 대기 알림도 여기서 같이 (예약 작업 프롬프트는 gate 한 줄만 돌리므로). 하루 한 번 KST 09시대 회차에만 출력
        stale()
        if _alerted():
            print("(위 '복구 알림'·'감시 경보'·'대기 알림'·'숫자 유출 경보' 내용을 프로젝트 채팅에 올린 뒤 아래 결과를 따른다)")
    except Exception:
        pass
    try:  # 숫자 유출 점검 (비공개 값 대조, 무료). 새로 생긴 곳이 있을 때만 출력. 비공개 폴더를 못 읽으면 '못 돌았음' 경보(하루 한 번)
        numleak_round()
    except Exception:
        pass
    try:  # 예약이 안 뜨는 공개 저장소 실행 깨우기 (실패해도 아래 점검은 계속)
        kick()
    except Exception:
        pass
    # 최신 실행 1건(상태 무관, main). 조회 실패 = None → 전체 확인. 실행 0건 = {} → '사전 점검 없음'
    try:  # 최신 실행·상태 파일 조회의 어떤 예외(시간 초과·깨진 JSON·이상한 응답)든 조용히 끝내지 않고 전체 확인 (12-10 검토)
        runs = _gh(f"repos/{OWNER}/{HQ_REPO}/actions/workflows/{WORKFLOW}/runs?branch=main&per_page=1")
        wr = runs.get("workflow_runs") if isinstance(runs, dict) else None
        run = None if not isinstance(wr, list) else (wr[0] if wr and isinstance(wr[0], dict) else {})
        flag = None
        raw = _gh(f"repos/{OWNER}/{reports.INBOX_REPO}/contents/{FLAG}", raw=True)
        if raw:
            try:
                flag = json.loads(raw)
            except json.JSONDecodeError:
                flag = None
        ok, line = decide(flag, run)
        iss = _gh(f"repos/{OWNER}/{reports.INBOX_REPO}/issues?state=open&per_page=100")
        ok, line = with_issue_orders(ok, line, issue_order_count(iss))
    except Exception as e:  # noqa: BLE001
        ok, line = False, f"사전 점검 조회 오류 ({type(e).__name__}) → 전체 확인"
    print(line)
    return 0 if ok else 10


# GitHub 가 공개 저장소의 예약(cron)을 안 띄우는 문제 우회 (2026-12-03 조사): 예약 시각이 지났는데 그날 실행이 없으면
# workflow_dispatch(via=external)로 깨운다. 엔진 쪽 gate 가 AUTORUN 꺼짐·같은 날 중복을 막으므로 여러 번 불러도 안전.
# (12-10 조사) heal 의 실패 작업 재실행과 달리 여기서는 '새 실행' 을 만든다 → gate 작업이 처음부터 다시 돌아 AUTORUN·미국 거래일·
# 회차·회차 완료(저장 성공 표시)를 판정한다 (chart·swing #11/#12, earnings #12). 깨우기 전에 그 워크플로 실행 기록을 먼저
# 읽고(대조), 못 읽음·0건·결과 불명(호출 시간 초과)이면 이번 회차에 다시 부르지 않는다. 다음 회차는 실행 기록을 다시 읽고서만 판단.
# (저장소, 워크플로, UTC 예약 시각 HH:MM, 요일 0=월..6=일). 사전 점검 자신은 50분 넘게 안 돌았으면 깨운다.
KICKS = [
    ("swing-lab-engine", "screener.yml", "22:37", range(0, 5)),
    ("chart-ai-engine", "chart-ai.yml", "22:07", range(0, 5)),
    ("earnings-ai-engine", "daily.yml", "12:37", range(0, 5)),
    ("ai-securities-engine", "score.yml", "23:47", range(0, 5)),  # 엔진 외부 호출 문 머지 전엔 호출이 거절됨(실행 안 됨)
]
KICK_GRACE_MIN = 20
# 사전 점검은 cron(매시 47분)이 떴으면 그대로 두고, 50분 넘게 안 돌았으면 이번 회차가 깨운다 → 다음 회차(1시간 뒤)가 100분 기준 안의 새 결과를 봄
PRECHECK_KICK_MIN = 50


KICK_TAIL_END_HOUR = 2  # 자정을 넘는 예약(예: 23:47 + 유예 → 다음 날 00:07)을 놓쳤을 때 다음 날 이 UTC 시(미만)까지만 깨움


def kick_due(now, last_run_at, hm, days, grace=KICK_GRACE_MIN):
    """예약 시각 + grace 가 지났고, 그 예약 시각 이후 실행이 없으면 True.
    기본은 오늘 몫(같은 UTC 날). 예약 시각 + grace 가 자정을 넘는 예약(23:47 같은 것)은 어제 몫이 다음 날 새벽(KICK_TAIL_END_HOUR 시 전)에
    남아 있을 때만 어제 몫으로 판정한다 — 그때까지 오늘 몫은 아직 오지 않았고 요일은 '어제' 가 예약 요일인지로 본다(금→토 포함). 더 오래된 회차는 안 깨움."""
    h, m = (int(x) for x in hm.split(":"))
    today_due = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if today_due <= now:  # 오늘 몫이 이미 시작됨
        if now.weekday() not in days:
            return False
        due = today_due
    else:  # 오늘 몫 전 = 자정 넘는 어제 몫만 후보
        due = today_due - timedelta(days=1)
        crosses = (due + timedelta(minutes=grace)).date() > due.date()
        if not crosses or due.weekday() not in days or now.hour >= KICK_TAIL_END_HOUR:
            return False
    if now < due + timedelta(minutes=grace):
        return False
    return not (last_run_at and last_run_at >= due)


def _parse(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if ts else None


def _dispatch(repo, wf, via=True):
    cmd = ["gh", "api", "-X", "POST", f"repos/{OWNER}/{repo}/actions/workflows/{wf}/dispatches", "-f", "ref=main"]
    if via:
        cmd += ["-f", "inputs[via]=external"]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60).returncode == 0


def kick(now=None):
    """빠진 정기 실행을 깨우고 한 줄씩 출력. 공개 저장소 Actions 만 건드림(무료).
    저장소마다 따로 판정: 조회 실패·시간 초과·깨진 응답은 그 저장소만 UNKNOWN(깨우지 않음)으로 두고 나머지는 계속 (12-10 사용자 판정)."""
    now = now or datetime.now(timezone.utc)
    for repo, wf, hm, days in KICKS:
        line = _isolated(f"{repo}/{wf}", lambda: _kick_engine(repo, wf, hm, days, now))
        if line:
            print(line)
    line = _isolated(f"{HQ_REPO}/{DASHBOARD_WF}", lambda: _kick_dashboard(now))
    if line:
        print(line)
    line = _isolated(f"{HQ_REPO}/{WORKFLOW}", lambda: _kick_self(now))
    if line:
        print(line)


# 대시보드 게시(hq-dashboard.yml, cron 7 0,9) 누락 우회 (12-13: 두 칸 연속 안 떠 18시간 멈춤). 입력이 없는 워크플로라 via 를 안 붙인다.
# 두 예약 시각 중 지난 칸 이후 실행이 없으면 깨운다. 게시는 같은 내용 덮어쓰기라 중복돼도 안전(동시 실행 그룹 직렬화).
DASHBOARD_WF = "hq-dashboard.yml"
DASHBOARD_SLOTS = ("00:07", "09:07")
DASHBOARD_GRACE_MIN = 5


def _kick_dashboard(now):
    runs = _gh(f"repos/{OWNER}/{HQ_REPO}/actions/workflows/{DASHBOARD_WF}/runs?per_page=1")
    if runs is None:
        return f"깨우기 확인 못 함(UNKNOWN, 조회 실패): {HQ_REPO}/{DASHBOARD_WF} — 이번 회차 안 깨움"
    if not isinstance(runs, dict) or not isinstance(runs.get("workflow_runs", []), list):
        raise TypeError("응답 모양이 다름")
    wr = runs.get("workflow_runs")
    if not wr:
        return f"깨우기 건너뜀: 실행 기록 0건 — {HQ_REPO}/{DASHBOARD_WF} (사람이 확인)"
    if not isinstance(wr[0], dict):
        raise TypeError("실행 기록이 객체가 아님")
    last = _created(wr[0])
    # 매일(요일 제한 없음). 지난 칸 중 가장 늦은 것 하나만 본다 (그 칸 이후 실행이 있으면 앞 칸도 채워진 것)
    for hm in sorted(DASHBOARD_SLOTS, reverse=True):
        h, m = (int(x) for x in hm.split(":"))
        due = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if now >= due + timedelta(minutes=DASHBOARD_GRACE_MIN):
            if last >= due:
                return None
            return f"깨우기 {HQ_REPO}/{DASHBOARD_WF}: " + _kick_once(HQ_REPO, DASHBOARD_WF, via=False)
    # 오늘 첫 칸 전: 어제 09:07 칸 이후 실행이 없으면 깨움
    h, m = (int(x) for x in max(DASHBOARD_SLOTS).split(":"))
    due = (now - timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0)
    if last >= due:
        return None
    return f"깨우기 {HQ_REPO}/{DASHBOARD_WF}: " + _kick_once(HQ_REPO, DASHBOARD_WF, via=False)


def _isolated(label, fn):
    """한 저장소 판정을 감싸 예외를 그 저장소 UNKNOWN 한 줄로 바꿈. 깨우기 호출 뒤 예외여도 다시 부르지 않음(결과 불명)."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 — 어떤 예외든 그 저장소만 멈추고 나머지는 계속
        return f"깨우기 확인 못 함(UNKNOWN): {label} ({type(e).__name__}) — 이번 회차 안 깨움, 자동 재시도 안 함"


def _kick_engine(repo, wf, hm, days, now):
    runs = _gh(f"repos/{OWNER}/{repo}/actions/workflows/{wf}/runs?per_page=1")
    if runs is None:
        return f"깨우기 확인 못 함(UNKNOWN, 조회 실패): {repo}/{wf} — 이번 회차 안 깨움"
    wr = runs["workflow_runs"] if isinstance(runs, dict) and "workflow_runs" in runs else None
    if wr is not None and not isinstance(wr, list):
        raise TypeError("workflow_runs 가 목록이 아님")
    if not wr:  # 읽기는 됐는데 실행이 0건 = 새 워크플로·조회 이상·가짜 응답 → 깨우지 않고 알림만 (12-09: 시험이 빈 응답으로 진짜 dispatch 를 보냄)
        if not isinstance(runs, dict):
            raise TypeError("응답이 객체가 아님")
        return f"깨우기 건너뜀: 실행 기록 0건 — {repo}/{wf} (사람이 확인)"
    if not isinstance(wr[0], dict):
        raise TypeError("실행 기록이 객체가 아님")
    last = _created(wr[0])
    if kick_due(now, last, hm, days):
        return f"깨우기 {repo}/{wf}: " + _kick_once(repo, wf)
    return None


def _created(r):
    """실행 기록 시각. 누락·null·빈 값·형식 오류 = 시각 불명 → 예외(그 저장소 UNKNOWN, 깨우지 않음).
    '예약이 안 돎(실행 없음)' 과 '실행은 있는데 시각을 모름' 을 섞지 않는다 (12-10 검토)."""
    ts = r.get("created_at")
    if not isinstance(ts, str) or not ts.strip():
        raise ValueError("실행 기록 시각(created_at) 불명")
    return _parse(ts)


def _kick_self(now):
    runs = _gh(f"repos/{OWNER}/{HQ_REPO}/actions/workflows/{WORKFLOW}/runs?per_page=1")
    if runs is None:
        return f"깨우기 확인 못 함(UNKNOWN, 조회 실패): {HQ_REPO}/{WORKFLOW} — 이번 회차 안 깨움"
    if not isinstance(runs, dict) or not isinstance(runs.get("workflow_runs", []), list):
        raise TypeError("응답 모양이 다름")
    wr = runs.get("workflow_runs")
    if not wr:
        return f"깨우기 건너뜀: 실행 기록 0건 — {HQ_REPO}/{WORKFLOW} (사람이 확인)"
    if not isinstance(wr[0], dict):
        raise TypeError("실행 기록이 객체가 아님")
    last = _created(wr[0])
    if now - last > timedelta(minutes=PRECHECK_KICK_MIN):
        return "깨우기 사전 점검: " + _kick_once(HQ_REPO, WORKFLOW, via=False)
    return None


def _kick_once(repo, wf, via=True):
    """한 번만 호출. 시간 초과 = 결과 불명 → 같은 회차에 다시 부르지 않고(다음 회차가 실행 기록부터 대조) 나머지 깨우기는 계속."""
    try:
        return "호출함" if _dispatch(repo, wf, via) else "호출 실패"
    except subprocess.TimeoutExpired:
        return "결과 불명 (호출 시간 초과) — 자동 재호출 안 함, 다음 회차가 실행 기록을 먼저 대조"


def _post(path):
    cmd = ["gh", "api", "-X", "POST", path.split("?")[0]]
    for kv in path.split("?")[1:]:
        cmd += ["-f", kv]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60).returncode == 0


def heal_round(now=None):
    """빨강·노랑 자동 복구 (heal.py). 로그 줄은 그대로 출력, 알림은 '복구 알림' 아래에 (채팅에 올릴 것)."""
    import build_names
    import heal
    log, alerts = heal.run_round(build_names.read_repos() + [HQ_REPO], build_names.private_repos(), lambda p: _gh(p), _post, now)
    for line in log:
        print(line)
    if alerts:
        _ALERTED.append(1)
        print(f"복구 알림: 자동으로 못 고친 신호등 문제 {len(alerts)}개")
        print("\n".join(alerts))
    return log, alerts


def watch_round(now=None):
    """예약 감시 경보 줄 출력 (schedwatch.py). 읽기만 하고 깨우기·재실행은 하지 않는다 (heal·kick 정책 그대로)."""
    import schedwatch
    out = schedwatch.round_lines(now)
    if out:
        _ALERTED.append(1)
        print("\n".join(out))
    return out


def numleak_blind_lines(lines, now):
    """비공개 폴더를 못 읽어 점검이 못 돌았으면(lines 가 None) 경보 한 줄. 하루 한 번(KST 09시대 회차)만 — 조용히 건너뛰면 점검이 꺼진 걸 모른다."""
    if lines is None and now.hour in ALERT_HOURS:
        return ["숫자 점검 못 돌았음: 비공개 저장소를 옆 폴더에서 못 읽음 → 공개 저장소 숫자 유출을 이번에 못 봄 (이 예약 작업의 읽기 범위 확인)"]
    return []


def numleak_round():
    """공개 저장소에 비공개 장부·한도·설정 숫자가 새로 생겼는지 (numleak.py --alert 와 같음). 값은 출력하지 않는다.
    허용 목록·알고 있음 목록(leak_config.json allow_num · numleak_seen.json)에 없는 곳만 경보."""
    import numleak
    lines = numleak.alert_lines()
    out = numleak_blind_lines(lines, datetime.now(KST))
    if out:
        _ALERTED.append(1)
        print("\n".join(out))
    if lines:
        _ALERTED.append(1)
        print(f"숫자 유출 경보: 공개 저장소에 비공개 숫자와 같은 값이 새로 {len(lines)}곳 (값은 안 적음)")
        print("\n".join(lines))
        print("(고치거나, 일반 값이면 leak_config.json allow_num 에 이유와 함께 올린다. 허용은 점검을 끄는 변경이라 사용자 확인 뒤)")


STALE_DAYS = 4
ALERT_HOURS = (9, 10, 11)  # KST. 09:13 회차 하나만 걸리게 (12시 이후 회차는 조용)


def hidden_prs(path=HERE / "pr_notes.md"):
    """pr_notes.md 의 버튼 칸이 `숨김` 인 (저장소, 번호)."""
    out = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            c = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(c) in (4, 5) and c[1].isdigit() and c[3] == "숨김":
                out.add((c[0], c[1]))
    return out


def due_notes(path=HERE / "pr_notes.md"):
    """pr_notes.md 의 마감 칸 → {(저장소, 번호): 문구}. 비면 '급하지 않음'."""
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            c = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(c) in (4, 5) and c[1].isdigit():
                out[(c[0], c[1])] = (c[4] if len(c) == 5 else "") or "급하지 않음"
    return out


def due_date(text, today):
    """마감 문구 맨 앞의 `M/D` 를 날짜로. 없으면 None. 연도는 today 기준 (6개월 넘게 지난 날짜면 내년으로 봄)."""
    import re
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})", text or "")
    if not m:
        return None
    t = datetime.strptime(today, "%Y-%m-%d").date()
    try:
        d = t.replace(month=int(m.group(1)), day=int(m.group(2)))
    except ValueError:
        return None
    if (t - d).days > 180:
        d = d.replace(year=d.year + 1)
    return d


def due_soon(items, today, dues, skip=frozenset()):
    """열린 PR 중 마감이 오늘·내일이거나 이미 지난 것. → [(남은 날수(음수=지남), 저장소, 번호, 제목, 마감 문구, 주소)]"""
    t = datetime.strptime(today, "%Y-%m-%d").date()
    rows = []
    for i in items:
        repo = i["repository_url"].rsplit("/", 1)[-1]
        key = (repo, str(i["number"]))
        if key in skip or i.get("draft"):
            continue
        text = dues.get(key, "")
        d = due_date(text, today)
        if d is not None and (d - t).days <= 1:
            rows.append(((d - t).days, repo, i["number"], i["title"], text, i["html_url"]))
    return sorted(rows)


def decided_prs(path=DECISIONS):
    """decisions.csv 에 줄이 있는 (저장소, 번호) — 사용자가 버튼으로 이미 답한 PR."""
    out = set()
    for key, (r, st, _) in expiry.effective_all(expiry.read(path)).items():
        if st not in ("만료", "대상 바뀜"):  # 만료된 승인은 다시 물어야 하므로 대기 알림에 다시 잡힘
            out.add(key)
    return out


def stale_waiting(items, today, skip=frozenset(), days=STALE_DAYS):
    """items = search/issues 항목. → [(기다린 날수, 저장소, 번호, 제목, 주소)] 오래된 순."""
    t = datetime.strptime(today, "%Y-%m-%d").date()
    rows = []
    for i in items:
        if "승인" not in i["title"] or i.get("draft"):
            continue
        repo = i["repository_url"].rsplit("/", 1)[-1]
        if (repo, str(i["number"])) in skip:
            continue
        age = (t - datetime.strptime(i["created_at"][:10], "%Y-%m-%d").date()).days
        if age >= days:
            rows.append((age, repo, i["number"], i["title"], i["html_url"]))
    return sorted(rows, key=lambda r: (-r[0], r[1], r[2]))


_ALERTED = []


def lamp_lines(rows):
    """runs.collect 결과 → 경보 줄 (빨강·노랑·막힘만. 모름은 경보가 아니라 따로 한 줄). 저장소 이름·워크플로 이름·상태만, 실패 로그는 읽지 않음."""
    out = [f"- {r['state']} · {r['repo']} · {r['note']}" for r in rows if r["state"] in ("빨강", "노랑", "막힘")]
    unk = [r["repo"] for r in rows if r["state"] == "모름"]
    return out, unk


def lamps(now, force=False):
    if not force and now.hour not in ALERT_HOURS:
        return
    import build_names  # 명부의 읽는 저장소 이름만 (자료 모으기 없이)
    import runs as actions_runs
    out, unk = lamp_lines(actions_runs.collect(build_names.read_repos(), build_names.private_repos()))
    if out:
        _ALERTED.append(1)
        print(f"신호등 경보: 실행이 안 돌거나 실패한 저장소 {len(out)}개")
        print("\n".join(out))
    if unk:
        print(f"(신호등 못 읽은 저장소 {len(unk)}개: {', '.join(unk)} — 이 예약 작업의 읽기 범위 밖이면 정상. 사이트 신호등에서 확인)")


def _alerted():
    return bool(_ALERTED)


def stale(force=False, now=None):
    now = now or datetime.now(KST)
    if not force and now.hour not in ALERT_HOURS:
        return 0
    data = _gh(f"search/issues?q=is:pr+is:open+user:{OWNER}&per_page=100")
    if data is None:
        print("대기 알림 확인 못 함 (GitHub 읽기 실패)")
        return 10
    rows = stale_waiting(data.get("items", []), now.strftime("%Y-%m-%d"), hidden_prs() | decided_prs())
    if rows:
        _ALERTED.append(1)
        print(f"대기 알림: {STALE_DAYS}일 넘게 승인을 기다리는 PR {len(rows)}개")
        dues = due_notes()
        for age, repo, num, title, url in rows:
            print(f"- {age}일째 · {repo} #{num} · {title} · 언제까지: {dues.get((repo, str(num)), '급하지 않음')} · {url}")
    soon = due_soon(data.get("items", []), now.strftime("%Y-%m-%d"), due_notes(), hidden_prs() | decided_prs())
    if soon:
        _ALERTED.append(1)
        print(f"마감 알림: 마감이 내일이거나 지난 PR {len(soon)}개")
        for left, repo, num, title, text, url in soon:
            when = "마감 지남" if left < 0 else "오늘 마감" if left == 0 else "내일 마감"
            print(f"- {when} · {repo} #{num} · {title} · 언제까지: {text} · {url}")
    try:
        lamps(now, force)
    except Exception as e:
        print(f"신호등 확인 오류 ({type(e).__name__})")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["count", "write", "gate", "stale", "kick"])
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--ledger", choices=LEDGER_STATES)
    a = ap.parse_args(argv)
    if a.cmd == "count":
        print(json.dumps(count(), ensure_ascii=False))
    elif a.cmd == "write":
        write(a.ledger)
    elif a.cmd == "kick":
        kick()
    elif a.cmd == "stale":
        try:
            sys.exit(stale(a.force))
        except Exception as e:
            print(f"대기 알림 확인 오류 ({type(e).__name__})")
            sys.exit(10)
    else:
        try:
            code = gate()
        except Exception as e:  # 어떤 오류든 놓치지 않는 쪽 = 전체 확인
            print(f"사전 점검 확인 오류 ({type(e).__name__}) → 전체 확인")
            code = 10
        sys.exit(code)


if __name__ == "__main__":
    main()
