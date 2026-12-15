"""작업 기록판 — 지시·승인 하나하나의 상태·시각·근거를 변경 불가(덧붙이기만) 줄로 남긴다.

- 위치: 비공개 보관함 ai-hq-inbox 의 `ledger.jsonl` (HQ_INBOX, 없으면 ai-hq 옆 폴더). ai-hq 는 공개 저장소라 여기엔 안 둔다.
- 원본은 그대로: 지시 = 보관함 orders.jsonl, 승인 = ai-hq dashboard/decisions.csv. 기록판은 그 줄들을 헌장 상태로 옮겨 적은 사본이라
  두 원본의 흐름은 안 바뀌고, `sync` 가 새로 생긴 줄만 덧붙인다 (같은 줄은 `key` 로 한 번만 → 여러 번 돌려도 안전).
- 위·변조 확인: 줄마다 앞 줄의 해시를 품고(`prev`) 자기 해시(`hash`)를 가진다. 중간 줄을 고치거나 지우면 `verify` 가 어느 줄에서 깨졌는지 알려 줌.
  사슬이 깨진 기록판에는 `sync` 가 더 쓰지 않는다 (사람이 확인할 때까지 멈춤).
- 상태(헌장 9): RECEIVED QUEUED RUNNING VERIFYING AWAITING_APPROVAL BLOCKED COMPLETED FAILED CANCELLED. 쓴 줄은 `label`(한국어 원래 상태)을 같이 가진다.
  승인이 만료되거나 대상이 바뀐 것은 CANCELLED + label `만료`/`대상 바뀜` (expiry.py).
- 줄 모양: {seq, at, kind(지시|승인), ref, state, label, note, evidence, key, prev, hash}. 비밀값·전체 지시 글은 넣지 않음(지시는 첫 줄 40자만).

채팅 입력 경로 (P0-B, 사용자 2026-12-09 승인): 12-05 뒤 지시·승인은 채팅에서만 일어나 sync 의 두 원본(사이트·대시보드 통로)에 안 들어와
기록판이 12-04 에서 멈췄다. 그래서 채팅에서 받은 지시·승인·실행을 같은 사슬에 직접 덧붙이는 명령을 둔다 (source=chat 줄).
- 승인 줄은 기록이지 권한이 아니다. 권한은 rules/approval.md 그대로이고, 이 줄은 '사람이 이 대상·SHA·범위·비용·만료로 승인했다'는 근거를 묶는다.
- actor=ai(AI 권고) 줄은 어떤 경우에도 승인으로 세지 않는다. provenance=UNVERIFIED(확인 못 한 과거 기록) 줄도 세지 않는다. 과거 채팅 승인은 소급 기록하지 않는다.
- 승인 필요 작업은 실행 직전 `claim`(확인 + RUNNING 기록, 잠금 안) 이 통과해야 한다: 사슬 정상 + 사람 승인 줄 + 대상·SHA 일치 + 만료 전(기록 뒤 최대 72시간)
  + 이번 비용이 승인 범위 안(비용 미지정은 막음) + 같은 업무·SHA 의 완료·진행 중 실행 없음(정정해도 이 막음은 안 풀림) + 시도 id 는 한 번만.
  한 사람 원문 id 는 승인 줄 하나에만 쓴다 (두 번 쓰이면 막음 → 다시 받으려면 새 원문). 마지막 사람 결정(거절·보류 포함)이 정정되면 새 사람 승인이 있어야 한다.
  기계가 확인하는 범위 = 업무·대상·SHA·비용·만료. scope 칸은 사람이 읽는 기록이다.
  기록(쓰기·push)이 실패하면 check 에 승인이 안 보이므로 작업은 막힌다 (fail closed).
- 지난 줄은 고치거나 지우지 않는다. 잘못 쓴 줄은 `correct` 로 정정 줄을 덧붙이고, 정정된 승인 줄은 check 가 무효로 본다.
- 쓰기는 잠금 파일(같은 기계 동시 쓰기) + 임시 파일 뒤 교체(쓰다 끊겨도 반쪽 줄이 안 남음). 다른 기계와의 충돌은 git push 거절 →
  보관함을 origin 으로 되돌리고 같은 명령을 다시 (key 가 같아 두 번 써지지 않음).

실행:
  python dashboard/ledger.py sync     # 새 줄 덧붙임 (보관함 쓰기 권한 필요). 덧붙인 수 출력
  python dashboard/ledger.py order   --task T --msg cmsg_… --note "지시 요약(40자)"
  python dashboard/ledger.py approve --task T --msg cmsg_… --req REQ --decision 승인|거절|보류 --actor user|ai \
         --target repo#N --sha <40자> --scope "범위" --cost 0|UNKNOWN --expires 2026-12-12T00:00:00Z [--provenance chat_cited|UNVERIFIED]
  python dashboard/ledger.py attempt --task T --attempt ID --state RUNNING|COMPLETED|FAILED --target repo#N --sha <40자> [--result …] [--evidence https://…]
  python dashboard/ledger.py correct --seq N --why "정정 사유"
  python dashboard/ledger.py check   --task T --target repo#N --sha <40자> --cost X [--attempt ID]   # 읽기만. 통과 0, 막힘 1
  python dashboard/ledger.py claim   --task T --target repo#N --sha <40자> --cost X --attempt ID [--run <…/actions/runs/ID/attempts/N> --workflow .github/workflows/X.yml]  # 확인 + RUNNING 을 잠금 안에서 한 번에 (승인 1건당 MAX_TRIES 번)
  python dashboard/ledger.py ended   [--write]  # 열린 시도 판정: 임대 만료 ≠ 종료. --write 는 증거 있는 것(PR 머지 확인·실행 종료+미머지)만 끝 줄 기록, 재실행 안 함
  python dashboard/ledger.py anchor  [--ref origin/main] [--init-n N --init-hash H]  # push 확인 뒤: 원격 판본으로 기준점 전진 (HQ_LEDGER_ANCHOR). 뒤로 안 감·자동 재생성 없음. 설정되면 모든 쓰기가 기준점 대조
  python dashboard/ledger.py restored [--ref origin/main]  # 백업에서 복원한 직후 한 번: 원격 판본을 다 담은 원장만, restore.json 을 '복원' 줄로. 그 앞 승인 무효, 표시만 있고 줄 없으면 claim·check 막힘
  python dashboard/ledger.py verify  [--against 이전 사본]   # 사슬 확인 (+ 이전 사본 줄이 그대로 앞에 있는지 = 끝 줄 잘림 탐지). 깨졌으면 종료 코드 1
  python dashboard/ledger.py show     # 최근 줄 (JSON)
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import expiry  # noqa: E402
import orders  # noqa: E402

PATH = orders.INBOX / "ledger.jsonl"
OWNER = "lsyzxc123-tech"
GENESIS = "0" * 64
ORDER_STATE = {"대기": "RECEIVED", "처리 중": "RUNNING", "완료": "COMPLETED", "승인 필요": "AWAITING_APPROVAL",
               "막힘": "BLOCKED", "취소": "CANCELLED"}
DECISION_STATE = {"처리 대기": "QUEUED", "예약": "QUEUED", "처리됨": "COMPLETED", "막힘": "BLOCKED", "취소됨": "CANCELLED"}
URL_RE = re.compile(r"https://[^\s)>\]\"']+")
NOTE_MAX = 200


class LedgerError(RuntimeError):
    pass


def _digest(prev, row):
    body = {k: v for k, v in row.items() if k != "hash"}
    body["prev"] = prev
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _parse(text):
    rows = []
    for n, line in enumerate(text.split("\n"), 1):  # splitlines 는 U+2028 등에서도 끊음
        if line.strip():
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, RecursionError):  # 깊은 중첩도 깨진 줄로 → verify 가 '몇 번째 줄 깨짐' 으로 막음 (완화 아님)
                row = None
            rows.append(row if isinstance(row, dict) else {"_bad": n})  # 객체가 아닌 JSON 값([]·숫자·null·문자열)도 깨진 줄과 같이 취급 → verify 가 예외 대신 '몇 번째 줄 깨짐' 으로 막음
    return rows


def read(path=PATH):
    try:
        return _parse(path.read_text(encoding="utf-8")) if path.exists() else []
    except UnicodeDecodeError:  # 깨진 바이트: 예외로 터지지 않고 '1번째 줄 깨짐' 으로 돌려 모든 경로가 LedgerError·막음으로 처리 (경계 시험 L2)
        return [{"_bad": 1}]


def verify(path=PATH):
    """→ (정상 여부, 줄 수, 마지막 해시, 깨진 줄 번호 또는 0)"""
    return _verify_rows(read(path))


def _verify_rows(rows):
    prev, n = GENESIS, 0
    for i, r in enumerate(rows, 1):
        n = i
        if "_bad" in r or r.get("seq") != i or r.get("prev") != prev or r.get("hash") != _digest(prev, r):
            return False, n, prev, i
        prev = r["hash"]
    return True, n, prev, 0


def _clip(s, n=NOTE_MAX):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _pr_url(repo, number):
    return f"https://github.com/{OWNER}/{repo}/pull/{number}"


def _line_key(prefix, line):
    return f"{prefix}:" + hashlib.sha1(json.dumps(line, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def derive(order_rows, decision_rows, now=None, heads=None):
    """원본 줄 → 기록판 후보 줄 (시각순). seq·prev·hash 는 덧붙일 때 붙는다."""
    now = now or datetime.now(timezone.utc)
    out, first = [], set()
    for r in order_rows:
        oid = r.get("id")
        if not isinstance(oid, str) or not orders.ID_RE.match(oid) or not isinstance(r.get("status"), str) or r["status"] not in ORDER_STATE:
            continue
        status = r["status"]
        if oid not in first:
            first.add(oid)
            note = _clip(r.get("text"), 40)
            evid = ""
        else:
            note = _clip(r.get("answer"))
            m = URL_RE.search(str(r.get("answer") or ""))
            evid = m.group(0) if m else ""
        out.append({"at": r.get("at") or "", "kind": "지시", "ref": oid, "state": ORDER_STATE[status], "label": status,
                    "note": note, "evidence": evid, "key": _line_key("o", r)})
    for r in decision_rows:
        status = r.get("status") or ""
        if r.get("decision") not in ("승인", "보류", "취소") or status not in DECISION_STATE:
            continue
        repo, num = r.get("repo") or "", str(r.get("number") or "")
        out.append({"at": r.get("at") or "", "kind": "승인", "ref": f"{repo}#{num}", "state": DECISION_STATE[status],
                    "label": f"{r.get('decision')} · {status}", "note": _clip(r.get("note")),
                    "evidence": _pr_url(repo, num), "key": _line_key("d", r)})
    heads = heads or {}
    for (repo, num), (row, st, why) in expiry.effective_all(decision_rows, now, heads).items():
        if st not in ("만료", "대상 바뀜"):
            continue
        aid = hashlib.sha1(f"{repo}|{num}|{row.get('at')}|{row.get('decision')}".encode()).hexdigest()[:10]
        at = expiry.fmt(expiry.expires_at(row)) if st == "만료" else expiry.fmt(now)
        out.append({"at": at, "kind": "승인", "ref": f"{repo}#{num}", "state": "CANCELLED", "label": f"승인 {st}",
                    "note": _clip(why), "evidence": _pr_url(repo, num), "key": f"x:{aid}:{st}"})
    return sorted(out, key=lambda e: (e["at"], e["key"]))


def sync(path=PATH, order_rows=None, decision_rows=None, now=None, heads=None):
    """새 줄만 덧붙임 → 덧붙인 수."""
    ok, n, prev, bad = verify(path)
    if not ok:
        raise LedgerError(f"기록판 사슬이 {bad}번째 줄에서 깨짐 — 사람이 확인할 때까지 더 쓰지 않음")
    have = {r.get("key") for r in read(path)}
    cand = derive(orders.read() if order_rows is None else order_rows,
                  expiry.read() if decision_rows is None else decision_rows, now, heads)
    new = [e for e in cand if e["key"] not in have]
    if not new:
        return 0
    return _append(path, new)


LOCK_WAIT_S = 20
ORPHAN_H = 6  # RUNNING 이 이보다 오래면 고아 의심 (탐지·차단만, 자동 해제 안 함)
REAP_GRACE = timedelta(minutes=30)  # claim 뒤 이 시간 안에는 실행자 자신의 결과 기록을 기다린다 (ended 가 대신 쓰지 않음)
MAX_TRIES = 3  # 사람 승인 1건으로 claim 할 수 있는 시도 수 (실패 재시도 포함). 넘으면 재승인. 승인 금액은 시도 누적 상한
RUN_RE = re.compile(r"^https://github\.com/lsyzxc123-tech/([A-Za-z0-9_.\-]+)/actions/runs/([0-9]+)/attempts/([0-9]+)\Z")
WORKFLOW_RE = re.compile(r"^\.github/workflows/[A-Za-z0-9_.\-]+\.ya?ml\Z")


def run_title(task, attempt, target, sha):
    """실행 워크플로의 run-name 계약: `run-name: ledger <task> <attempt> <target> <sha>` (입력값으로). ended 가 이 글자로 시도·PR·SHA 를 맞춘다."""
    return f"ledger {task} {attempt} {target} {sha}"
MAX_APPROVAL_H = 72  # 승인 기본 만료 (승인처리 72시간과 같음). 더 긴 만료는 기록하지 않음
CMSG_RE = re.compile(r"^cmsg_[A-Za-z0-9]{8,80}\Z")  # \Z: 끝 줄바꿈("…\n")도 거부
SHA_RE = re.compile(r"^[0-9a-f]{40}\Z")
TARGET_RE = re.compile(r"^[A-Za-z0-9_.\-]+(#[0-9]+|:[^\s#\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]{1,200})\Z")  # 제어·방향·0폭 글자 거부 (화면에서 보는 값과 저장 값이 달라지지 않게)
PR_TARGET_RE = re.compile(r"^([A-Za-z0-9_.\-]+)#([0-9]+)\Z")
ISO_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")  # ASCII 숫자만 (strptime 은 유니코드 숫자도 받음)
SKEW = timedelta(minutes=5)  # 시계 차이 허용
TASK_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,80}\Z")
DECISIONS = {"승인": ("QUEUED", "승인"), "거절": ("CANCELLED", "거절"), "보류": ("BLOCKED", "보류")}
ATTEMPT_STATES = ("RUNNING", "COMPLETED", "FAILED")
PROVENANCE = ("chat_cited", "UNVERIFIED")
# 승인 근거 수준 (사용자 12-10 D2). 표시용 칸이고 check·claim 판정에는 쓰지 않는다 (기존 승인·실행 동작 불변).
# 지금 코드로 입증할 수 있는 값은 UNSIGNED(새 줄: 서명 없이 채팅 글자로 기록됨)·UNKNOWN(칸 없는 옛 줄: 소급하지 않음)·INVALID(형식 불량·입증 못 하는 값 주장)뿐.
# SIGNED_UNVERIFIED·VERIFIED 는 서명 검증 코드(D3, 재심사 대기)가 생기기 전에는 만들 수도 인정할 수도 없다.
ASSURANCE = ("UNKNOWN", "UNSIGNED", "SIGNED_UNVERIFIED", "VERIFIED", "INVALID")
WRITABLE_ASSURANCE = ("UNSIGNED",)
FAILED_CONCLUSIONS = ("failure", "timed_out", "startup_failure", "cancelled")  # 실행이 끝났고 실패라고 명시된 값만 FAILED 로 기록 (F4)


def classify_run(r):
    """실행 조회 결과 → SUCCESS / FAILURE / UNVERIFIED. ended()·_outcome_of() 가 같은 기준을 쓴다(F5).
    completed 가 아니면 성공도 실패도 확정하지 않는다. 결론이 success 면 SUCCESS, FAILED_CONCLUSIONS 에 있으면 FAILURE,
    비었거나 neutral·skipped·action_required·stale·모르는 값은 UNVERIFIED."""
    if not r or r.get("status") != "completed":
        return "UNVERIFIED"
    c = r.get("conclusion")
    if c == "success":
        return "SUCCESS"
    return "FAILURE" if c in FAILED_CONCLUSIONS else "UNVERIFIED"


def _lock(path):
    """운영체제 파일 잠금 (프로세스가 죽으면 저절로 풀림 → 남은 잠금 파일을 지울 일이 없다). 잠금 파일은 지우지 않는다."""
    lock = path.with_name(path.name + ".lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR)
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lock, fd
        except OSError:
            if time.monotonic() > deadline:
                os.close(fd)
                raise LedgerError("기록판 잠금 대기 시간 초과 — 다른 쓰기가 끝났는지 확인")
            time.sleep(0.02)


def _unlock(fd):
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, 0)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


ANCHOR_ENV = "HQ_LEDGER_ANCHOR"  # 실행 기계의 원장 밖 파일 (원격 push 가 확인된 줄 수·해시). 설정돼 있으면 모든 쓰기 전에 대조


def _anchor_file():
    v = os.environ.get(ANCHOR_ENV, "").strip()
    return Path(v) if v else None


def _check_anchor(rows):
    """사슬은 끝 줄 통째 잘림·통째 고쳐 쓰기를 못 잡는다 → 원장 밖에 둔 기준점(n, hash)과 대조. 설정 안 됐으면 건너뜀."""
    f = _anchor_file()
    if f is None:
        return
    try:
        a = json.loads(f.read_text(encoding="utf-8"))
        n, h = a["n"], a["hash"]
        _need(isinstance(n, int) and not isinstance(n, bool) and n >= 0 and isinstance(h, str), "형식")
    except (OSError, ValueError, KeyError, TypeError, LedgerError, RecursionError):
        raise LedgerError(f"기준점({ANCHOR_ENV}) 파일이 없거나 못 읽음 — 사람이 확인할 때까지 쓰지 않음 (처음이면 ledger.py anchor --init-n N --init-hash H)")
    at = a.get("at") if isinstance(a, dict) else None
    if at is not None:  # 기준점을 마지막으로 옮긴 시각보다 시계가 과거면 쓰지 않음 (원장 줄이 없던 기간의 시계 역행, 부분 방어 — 기준점이 최근일 때만 의미)
        try:
            if datetime.now(timezone.utc) + SKEW < _iso(at, "at"):
                raise LedgerError("시계가 기준점 갱신 시각보다 과거 — 시계 되감김 의심, 사람이 확인할 때까지 쓰지 않음")
        except LedgerError:
            raise
    if len(rows) < n:
        raise LedgerError(f"원장이 기준점보다 짧음 ({n} → {len(rows)}줄) — 끝 줄 잘림 의심, 쓰지 않음")
    if n and rows[n - 1].get("hash") != h:
        raise LedgerError(f"원장 {n}번째 줄이 기준점과 다름 — 고쳐 쓰기 의심, 쓰지 않음")


def anchor(remote_text, init_expect=None):
    """원격에서 받은 원장 내용(remote_text = push 가 확인된 원격 판본)으로 기준점을 옮긴다 → 줄 수.
    - 로컬 파일이 아니라 원격 판본만 쓴다 (push 거절된 로컬 줄은 기준점에 안 들어감)
    - 사슬이 정상이고 지금 기준점을 앞부분에 그대로 가진 판본만 (뒤로 안 감 — 짧아짐·고쳐 쓰기면 거부)
    - 기준점 파일 잠금 안에서 읽고 비교하고 교체 (동시 갱신)
    - 자동 재생성 없음: 기준점 파일이 없으면 거부. 처음 만들기는 init_expect=(n, hash) — 사람이 원장 밖 기록에서 옮긴 값이
      원격 판본과 정확히 같을 때만."""
    f = _anchor_file()
    _need(f is not None, f"{ANCHOR_ENV} 미설정")
    rows = _parse(remote_text)
    ok, n, last, bad = _verify_rows(rows)
    _need(ok, f"원격 판본 사슬 깨짐({bad}번째 줄) — 기준점 안 옮김")
    head = last if n else GENESIS
    lock, fd = _lock(f)
    try:
        if init_expect is not None:
            _need(not f.exists(), "기준점이 이미 있음 — init 은 처음 한 번만 (지우고 다시 만들지 않음)")
            _need(tuple(init_expect) == (n, head), f"init 값이 원격 판본과 다름 (원격 {n}줄·{head[:12]}) — 안 만듦")
        else:
            _need(f.exists(), "기준점 파일 없음 — 자동으로 다시 만들지 않음. 사람이 원장 밖 기록과 대조한 뒤 init")
            _check_anchor(rows)
        tmp = f.with_name(f".{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"n": n, "hash": head, "at": _now()}))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, f)
        return n
    finally:
        _unlock(fd)


REMOTE_REF_RE = re.compile(r"^origin/([A-Za-z0-9._][A-Za-z0-9._/\-]{0,99})\Z")


def remote_text(path=PATH, ref="origin/main"):
    """보관함 git 에서 원격 판본을 받는다 → 글자. 실패하면 LedgerError.
    ref 는 origin/<브랜치> 만 받고, fetch 뒤 원격 추적 ref 가 `git ls-remote` 로 본 원격 브랜치 끝과 같은 커밋일 때만 그 커밋의 원장을 읽는다
    (로컬 브랜치·HEAD·조작한 추적 ref 로 push 안 한 상태가 기준점에 섞이지 않게)."""
    path = Path(path)
    m = REMOTE_REF_RE.match(ref or "")
    _need(m and ".." not in ref, "ref 는 origin/<브랜치> 만")
    branch = m.group(1)

    def git(*args):
        return subprocess.run(["git", "-C", str(path.parent), *args], check=True, capture_output=True, timeout=120).stdout

    try:
        git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        local = git("rev-parse", "--verify", "--end-of-options", f"refs/remotes/origin/{branch}^{{commit}}").decode().strip()
        remote = git("ls-remote", "--end-of-options", "origin", f"refs/heads/{branch}").decode().split()
        _need(len(remote) == 2 and SHA_RE.match(remote[0]) and remote[0] == local,
              "원격 브랜치 끝과 받아 둔 판본이 다름 — 기준점 안 옮김")
        return git("show", f"{local}:./{path.name}").decode("utf-8")
    except (subprocess.SubprocessError, OSError, UnicodeDecodeError) as e:
        raise LedgerError(f"원격 판본을 못 받음 ({type(e).__name__}) — 기준점 안 옮김")


def _append(path, entries, guard=None, unique_msg=False):
    """잠금 안에서 사슬을 다시 읽고 확인한 뒤 덧붙인다. 전체를 임시 파일에 쓰고 교체해 반쪽 줄이 안 남는다. → 덧붙인 수.
    같은 key 가 이미 있으면 건너뜀 (같은 명령을 다시 돌려도 안전)."""
    path = Path(path)
    lock, fd = _lock(path)
    try:
        ok, n, prev, bad = verify(path)
        if not ok:
            raise LedgerError(f"기록판 사슬이 {bad}번째 줄에서 깨짐 — 사람이 확인할 때까지 더 쓰지 않음")
        _check_anchor(read(path))
        if guard is not None:
            guard(read(path))  # 잠금 안에서 확인 (claim: 확인과 RUNNING 기록 사이 틈 없음)
        have = {r.get("key") for r in read(path)}
        have_msg = {r.get("msg") for r in read(path) if r.get("msg")} if unique_msg else set()  # 잠금 안에서 원문 id 중복 확인
        try:
            old = path.read_text(encoding="utf-8") if path.exists() else ""
        except UnicodeDecodeError:
            raise LedgerError("기록판을 UTF-8 로 읽을 수 없음 — 사람이 확인할 때까지 더 쓰지 않음")
        if old and not old.endswith("\n"):
            old += "\n"
        out, added = [], 0
        for e in entries:
            if e["key"] in have or (unique_msg and e.get("msg") in have_msg):
                continue
            have.add(e["key"])
            if unique_msg and e.get("msg"):
                have_msg.add(e["msg"])
            n += 1
            row = {"seq": n, **e}
            row["prev"] = prev
            row["hash"] = _digest(prev, row)
            prev = row["hash"]
            line = json.dumps(row, ensure_ascii=False, sort_keys=True)
            if len(line.splitlines()) != 1:  # U+2028 등: 옛 코드(splitlines)가 읽으면 사슬이 깨짐 → 쓰지 않음
                raise LedgerError("줄을 끊는 글자(U+2028 등)가 들어 있음 — 기록 안 함")
            out.append(line + "\n")
            added += 1
        if not added:
            return 0
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(old + "".join(out))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
        return added
    finally:
        _unlock(fd)


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _key(prefix, *parts):
    """구분자 충돌 없는 key (자유 글 칸에 ':' 가 있어도 다른 사건이 같은 key 가 안 됨)."""
    return f"c:{prefix}:" + hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:24]


def _need(cond, why):
    if not cond:
        raise LedgerError(why)


def _iso(s, what):
    if not isinstance(s, str) or not ISO_RE.match(s):
        raise LedgerError(f"{what} 는 YYYY-MM-DDTHH:MM:SSZ (UTC)")
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        raise LedgerError(f"{what} 는 YYYY-MM-DDTHH:MM:SSZ (UTC)")


def _cost(v):
    if v in (None, "UNKNOWN"):
        return "UNKNOWN"
    if isinstance(v, bool) or (isinstance(v, str) and not re.fullmatch(r"[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?", v)):
        raise LedgerError("cost 는 0 이상 숫자 또는 UNKNOWN")  # True·'1_0'·' 1 ' 같은 파이썬 변환 관용 거부
    try:
        c = float(v)
    except (TypeError, ValueError):
        raise LedgerError("cost 는 0 이상 숫자 또는 UNKNOWN")
    _need(c >= 0 and c == c and c != float("inf"), "cost 는 0 이상 숫자 또는 UNKNOWN")
    return c


def _money_ok(v):
    """claim 이 쓰는 금액 모양: 0 이상 유한 숫자 (bool·문자열·NaN·무한 아님)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and 0 <= v != float("inf")


def _at(at):
    at = at or _now()
    _iso(at, "at")
    return at


def order_entry(task, msg, note, at=None, provenance="chat_cited"):
    at = _at(at)
    _need(TASK_RE.match(task or ""), "task 형식 오류")
    _need(CMSG_RE.match(msg or ""), "msg 는 사용자 원문 메시지 id (cmsg_…)")
    _need(provenance in PROVENANCE, "provenance 는 chat_cited 또는 UNVERIFIED")
    return {"at": at, "kind": "지시", "ref": task, "state": "RECEIVED", "label": "채팅 지시", "note": _clip(note, 40),
            "evidence": "", "source": "chat", "task": task, "msg": msg, "provenance": provenance,
            "key": _key("o", task, msg)}


def approval_entry(task, msg, req, decision, actor, target, sha, scope, cost, expires, at=None, provenance="chat_cited", note=""):
    """사람 승인(actor=user)·AI 권고(actor=ai) 줄. AI 권고는 상태가 AWAITING_APPROVAL 이고 check 가 세지 않는다."""
    at = _at(at)
    _need(TASK_RE.match(task or ""), "task 형식 오류")
    _need(decision in DECISIONS, "decision 은 승인·거절·보류")
    _need(actor in ("user", "ai"), "actor 는 user(사람 원문) 또는 ai(권고)")
    _need(provenance in PROVENANCE, "provenance 는 chat_cited 또는 UNVERIFIED")
    _need(TARGET_RE.match(target or ""), "target 은 저장소#번호 또는 저장소:경로")
    _need(SHA_RE.match((sha or "").lower()), "sha 는 40자 커밋 해시 (짧은 해시 금지)")
    _need(bool(req) and len(str(req)) <= 120 and str(req) == _clip(req, 120), "req(승인 요청 id) 필요, 한 줄 120자 이하")
    _need(bool(scope) and len(str(scope)) <= 200, "scope(허용 범위) 필요, 200자 이하")
    if actor == "user":
        _need(CMSG_RE.match(msg or ""), "사람 승인은 사용자 원문 메시지 id(cmsg_…) 필수")
    exp, at_t = _iso(expires, "expires"), _iso(at, "at")
    _need(exp > at_t, "expires 가 기록 시각보다 이름")
    _need(exp - at_t <= timedelta(hours=MAX_APPROVAL_H), f"만료는 기록 뒤 {MAX_APPROVAL_H}시간 이내 (더 길면 다시 승인)")
    state, label = DECISIONS[decision] if actor == "user" else ("AWAITING_APPROVAL", "AI 권고")
    return {"at": at, "kind": "승인", "ref": task, "state": state, "label": label, "note": _clip(note or scope),
            "evidence": _pr_url(*PR_TARGET_RE.match(target).groups()) if PR_TARGET_RE.match(target) else "", "source": "chat", "task": task,
            "msg": msg or "", "req": str(req), "decision": decision, "actor": actor, "target": target, "sha": sha.lower(),
            "scope": _clip(scope), "cost_usd": _cost(cost), "expires": expires, "provenance": provenance, "assurance": "UNSIGNED",
            "key": _key("a", task, msg or "", str(req), decision, actor, target, sha.lower(), expires, str(_cost(cost)), provenance)}


def goal_entry(task, target, sha, evidence, at=None, via="ended"):
    """업무 목표 완료 줄 (GPT 12-11 #212 3번: 목표 완료 ≠ 시도 성공). 증거 = 대상 PR 이 승인 SHA 로 머지된 주소.
    이 줄은 같은 업무·SHA 재실행을 막을 뿐, 어느 시도가 해냈는지는 말하지 않는다 (시도 성공은 실행 결론 증거로 따로)."""
    at = _at(at)
    _need(TASK_RE.match(task or ""), "task 형식 오류")
    _need(TARGET_RE.match(target or ""), "target 형식 오류")
    _need(SHA_RE.match((sha or "").lower()), "sha 는 40자 커밋 해시")
    _need(bool(evidence) and URL_RE.fullmatch(evidence), "목표 완료 증거는 https 주소 하나 (머지된 PR)")
    return {"at": at, "kind": "목표", "ref": task, "state": "COMPLETED", "label": "목표 완료", "note": "대상이 승인 SHA 로 머지됨",
            "evidence": evidence, "source": "chat", "task": task, "target": target, "sha": sha.lower(), "via": via,
            "key": _key("g", task, target, sha.lower())}


def attempt_entry(task, attempt, state, target, sha, result="", evidence="", at=None, extra=None):
    at = _at(at)
    _need(TASK_RE.match(task or ""), "task 형식 오류")
    _need(TASK_RE.match(attempt or ""), "attempt(실행 시도 id) 형식 오류")
    _need(state in ATTEMPT_STATES, "state 는 RUNNING·COMPLETED·FAILED")
    _need(TARGET_RE.match(target or ""), "target 형식 오류")
    _need(SHA_RE.match((sha or "").lower()), "sha 는 40자 커밋 해시")
    _need(not evidence or URL_RE.fullmatch(evidence), "evidence 는 공백 없는 https 주소 하나")
    row = {"at": at, "kind": "실행", "ref": task, "state": state, "label": f"실행 {state}", "note": _clip(result),
           "evidence": evidence, "source": "chat", "task": task, "attempt": attempt, "target": target, "sha": sha.lower(),
           "key": _key("x", task, attempt, state, target, sha.lower())}
    row.update(extra or {})
    return row


def correction_entry(seq, why, path=PATH, at=None):
    at = _at(at)
    rows = [r for r in read(path) if "_bad" not in r]
    _need(any(r.get("seq") == seq for r in rows), f"{seq}번째 줄이 없음")
    _need(bool(why), "정정 사유 필요")
    return {"at": at, "kind": "정정", "ref": f"seq:{seq}", "state": "CANCELLED", "label": "정정", "note": _clip(why),
            "evidence": "", "source": "chat", "of": seq, "key": _key("c", seq)}


def record(entry, path=PATH):
    """한 줄 덧붙임 → 1(새로 씀) 또는 0(같은 key 가 이미 있음). 실패하면 LedgerError/OSError — 호출자는 작업을 멈춘다."""
    return _append(path, [entry])


def _row_problem(r):
    """승인 줄이 approval_entry 가 만들 수 있는 모양인지 다시 확인 → 문제 설명 또는 None.
    사슬 해시는 다시 계산해 쓰면 맞출 수 있으므로, 손으로 쓴 줄(비용 NaN·음수, 72시간 초과, key 불일치 등)은 여기서 걸린다."""
    try:
        _need(r.get("decision") in DECISIONS and r.get("actor") in ("user", "ai") and r.get("provenance") in PROVENANCE, "decision·actor·provenance")
        for k in ("task", "req", "scope", "target", "sha", "expires", "at", "key", "msg"):
            _need(isinstance(r.get(k), str), f"{k} 칸")
        _need(TASK_RE.match(r["task"]) and TARGET_RE.match(r["target"]) and SHA_RE.match(r["sha"]), "task·target·sha 형식")
        if r["actor"] == "user":
            _need(CMSG_RE.match(r["msg"]), "사람 승인 원문 id")
        raw = r.get("cost_usd")
        _need(raw == "UNKNOWN" or (isinstance(raw, (int, float)) and not isinstance(raw, bool)), "cost_usd 칸")
        c = _cost(raw)
        at, exp = _iso(r["at"], "at"), _iso(r["expires"], "expires")
        _need(at < exp <= at + timedelta(hours=MAX_APPROVAL_H), "만료가 기록+72시간 범위 밖")
        want = _key("a", r["task"], r["msg"], r["req"], r["decision"], r["actor"], r["target"], r["sha"], r["expires"], str(c), r["provenance"])
        _need(r["key"] == want, "key 가 내용과 다름(손으로 쓴 줄 의심)")
    except LedgerError as e:
        return str(e)
    except Exception as e:  # noqa: BLE001 — 모르는 모양은 전부 불량
        return f"읽기 오류 {type(e).__name__}"
    return None


def assurance_of(r):
    """승인 줄의 근거 수준 → ASSURANCE 중 하나. 줄에 적힌 글자를 믿지 않고 지금 입증되는 것만 돌려준다 (읽기만).
    칸 없음=UNKNOWN(옛 줄, UNSIGNED 로 소급 안 함) · 형식 불량=INVALID · 적힌 값이 UNSIGNED 뿐 허용 · 서명 상태를 주장하는 값은 입증 못 하므로 INVALID."""
    if not isinstance(r, dict) or r.get("kind") != "승인" or r.get("source") != "chat":
        return "UNKNOWN"
    if _row_problem(r):
        return "INVALID"
    if "assurance" not in r:
        return "UNKNOWN"
    return "UNSIGNED" if r["assurance"] in WRITABLE_ASSURANCE else "INVALID"


def assurance_counts(rows):
    """채팅 승인 줄(사람·AI 권고 모두)의 근거 수준 개수 → {상태: 수}. 5개 상태를 항상 다 적는다."""
    c = dict.fromkeys(ASSURANCE, 0)
    for r in rows:
        if isinstance(r, dict) and r.get("kind") == "승인" and r.get("source") == "chat":
            c[assurance_of(r)] += 1
    return c


def check_rows(all_rows, task, target, sha, now, cost=None, attempt=None):
    """기록판 줄들로 승인 필요 작업 실행 가능 여부 → (통과, 이유). 하나라도 모르거나 이상하면 막는다."""
    ok, why, _ = _check_core(all_rows, task, target, sha, now, cost, attempt)
    return ok, why


def _check_core(all_rows, task, target, sha, now, cost=None, attempt=None):
    """→ (통과, 이유, 근거가 된 승인 줄 또는 None)"""
    try:
        res = _check_rows(all_rows, task, target, sha, now, cost, attempt)
    except Exception as e:  # 형식이 이상한 줄 등 → 막음 (fail closed)
        return False, f"확인 중 오류 ({type(e).__name__}) — 막음", None
    return res if len(res) == 3 else (res[0], res[1], None)


def _check_rows(all_rows, task, target, sha, now, cost=None, attempt=None):
    sha = (sha or "").lower()
    if not SHA_RE.match(sha):
        return False, "sha 는 40자 커밋 해시 — 막음"
    if cost is None:
        return False, "이번 실행 비용(--cost, 0 또는 예상 $) 미지정 — 막음"
    try:
        c = _cost(cost)
    except LedgerError as e:
        return False, f"{e} — 막음"
    rows = [r for r in all_rows if r.get("source") == "chat"]
    for r in rows:  # 시계 되감기: 이 시스템이 now 로 적은 줄(실행·목표·복원)보다 시계가 과거면 만료 승인이 되살아남 → 막음 (경계 시험 L1)
        if r.get("kind") in ("실행", "목표", "복원"):
            try:
                if _iso(r.get("at"), "at") > now + SKEW:
                    return False, f"시계가 원장 {r.get('seq')}번째 줄({r.get('at')})보다 과거 — 시계 되감김 의심, 막음"
            except LedgerError:
                return False, f"원장 {r.get('seq')}번째 줄 시각 형식 불량 — 막음"
    voided = {r.get("of") for r in rows if r.get("kind") == "정정"}
    for r in rows:  # 같은 업무의 형식 불량 승인 줄 → 무시하지 않고 막음 (손조작 의심)
        if r.get("kind") == "승인" and r.get("task") == task and r.get("seq") not in voided:
            why = _row_problem(r)
            if why:
                return False, f"승인 줄 {r.get('seq')}번이 형식 불량({why}) — 막음"
    human = [r for r in rows if r.get("kind") == "승인" and r.get("actor") == "user" and r.get("provenance") == "chat_cited"
             and CMSG_RE.match(r.get("msg") or "")]
    uses = {}
    for r in rows:  # 행위자·출처 상관없이 같은 원문 id 를 쓴 승인 줄은 전부 셈
        if r.get("kind") == "승인" and r.get("msg"):
            uses[r["msg"]] = uses.get(r["msg"], 0) + 1
    mine = [r for r in human if r.get("task") == task]
    live = [r for r in mine if r["seq"] not in voided]
    if not live:
        ai = any(r.get("kind") == "승인" and r.get("task") == task and r.get("actor") == "ai" for r in rows)
        return False, "사람 승인 기록 없음" + (" (AI 권고만 있음 — 승인 아님)" if ai else "") + " — 막음"
    last = max(live, key=lambda r: r["seq"])
    epochs = [r["seq"] for r in rows if r.get("kind") == "복원"]
    if epochs and last["seq"] < max(epochs):  # 재난 복구 R1: 복원 앞 승인은 이미 쓰였을 수 있음 (백업 뒤 기록이 사라졌을 수 있다)
        return False, f"근거 승인 {last['seq']}번째 줄이 복원 줄({max(epochs)}) 앞 — 복원 전 승인은 다시 쓰지 않음, 새 사람 원문 필요"
    if any(r["seq"] in voided and r["seq"] > last["seq"] for r in mine):
        return False, "마지막 사람 결정이 정정됨 — 새 사람 승인 필요"
    if uses[last["msg"]] > 1:
        return False, f"같은 원문({last['msg']})이 승인 줄 여러 개에 쓰임 — 한 원문은 한 결정만, 새 사람 원문 필요"
    try:
        exp = min(_iso(last.get("expires"), "expires"), _iso(last.get("at"), "at") + timedelta(hours=MAX_APPROVAL_H))
    except LedgerError:
        return False, "승인 만료 시각 못 읽음 — 막음"
    if last.get("decision") != "승인":
        return False, f"마지막 사람 결정이 '{last.get('decision')}' — 막음"
    if last.get("target") != target:
        return False, f"승인 대상({last.get('target')})과 실행 대상({target})이 다름 — 재승인 필요"
    if last.get("sha") != sha:
        return False, f"승인 뒤 SHA 바뀜 (승인 {last.get('sha', '')[:12]} ≠ 지금 {sha[:12]}) — 재승인 필요"
    if _iso(last.get("at"), "at") > now + SKEW:
        return False, "승인 기록 시각이 미래 — 막음"
    if now >= exp:
        return False, f"승인 만료 ({exp.strftime('%Y-%m-%dT%H:%M:%SZ')}) — 재승인 필요"
    ap = last.get("cost_usd")
    if c == "UNKNOWN" or (ap == "UNKNOWN" and c > 0) or (ap != "UNKNOWN" and c > ap):
        return False, f"비용 범위 밖 (승인 {ap}, 이번 {c}) — 재승인 필요"
    runs = [r for r in rows if r.get("kind") == "실행" and r.get("task") == task and r.get("sha") == sha]  # 정정해도 중복 실행 막음은 그대로
    if any(r.get("kind") == "목표" and r.get("task") == task and r.get("sha") == sha and r.get("state") == "COMPLETED" for r in rows):
        return False, "같은 업무·SHA 의 목표가 이미 완료됨(대상 머지) — 중복 실행 막음"
    if any(r.get("state") == "COMPLETED" for r in runs):  # 옛 줄·사람 기록: 시도 COMPLETED 도 보수적으로 막음
        return False, "같은 업무·SHA 가 이미 완료됨 — 중복 실행 막음"
    # F6(GPT 12-11): FAILED 를 이 장치가 종료 조회로 추정해 적었다면(via=ended) 외부 부수 효과는 확인된 적이 없다 → 같은 승인으로 다시 열지 않음,
    # 새 사람 승인(그 줄보다 뒤)이 있어야 재시도. 사람이 확인해 직접 적은 FAILED 는 기존 규칙(승인 1건당 MAX_TRIES)대로.
    if any(r.get("kind") == "실행" and r.get("task") == task and r.get("state") == "FAILED" and r.get("via") == "ended" and r["seq"] > last["seq"]
           for r in rows):
        return False, "실행 종료 조회로 기록된 실패(부수 효과 확인 안 됨) 뒤라 같은 승인으로 다시 실행하지 않음 — 외부 효과 확인 뒤 새 사람 승인 필요"
    tries = sum(1 for r in rows if r.get("kind") == "실행" and r.get("via") == "claim" and r.get("state") == "RUNNING"
                and r.get("approval_seq") == last["seq"])
    if tries >= MAX_TRIES:
        return False, f"승인 {last['seq']}번째 줄로 이미 {tries}번 시도함 (승인 1건당 {MAX_TRIES}번) — 재승인 필요"
    mine_runs = [r for r in rows if r.get("kind") == "실행" and r.get("via") == "claim" and r.get("state") == "RUNNING"
                 and r.get("approval_seq") == last["seq"]]
    if any(not _money_ok(r.get("cost_usd")) for r in mine_runs):
        return False, f"승인 {last['seq']}번째 줄을 쓴 claim 줄에 금액 형식 불량 — 손조작 의심, 막음"
    if ap != "UNKNOWN":  # 승인 금액 = 그 승인으로 나갈 수 있는 최대 금액 (시도 누적, 실패한 시도도 셈 — 실제 청구 여부를 모름)
        used = sum(r.get("cost_usd") for r in rows if r.get("kind") == "실행" and r.get("via") == "claim" and r.get("state") == "RUNNING"
                   and r.get("approval_seq") == last["seq"] and isinstance(r.get("cost_usd"), (int, float)) and not isinstance(r.get("cost_usd"), bool))
        if used + c > ap + 1e-9:
            return False, f"승인 금액 누적 초과 (승인 {ap}, 앞선 시도 합 {round(used, 6)}, 이번 {c}) — 재승인 필요"
    open_ = {o["attempt"]: o for o in _open_runs(runs, now)}
    if set(open_) - {attempt}:
        old = sorted(a for a, o in open_.items() if o["orphan"] and a != attempt)
        hint = (f" · 고아 의심 {', '.join(old)} ({ORPHAN_H}시간 넘게 RUNNING) — 자동 해제 안 함: 사람이 실제 결과를 확인하고 "
                f"attempt --state COMPLETED/FAILED 로 기록") if old else ""
        return False, f"같은 업무·SHA 가 실행 중 ({', '.join(sorted(open_))}) — 중복 실행 막음{hint}"
    return True, f"통과: 승인 {last['seq']}번째 줄 (원문 {last.get('msg')}, 만료 {exp.strftime('%Y-%m-%dT%H:%M:%SZ')})", last


def _open_runs(runs, now):
    """시도마다 가장 나중 줄 상태가 RUNNING 인 것 (끝 줄이 먼저 와도 속지 않음) → [{task, attempt, sha, target, at, seq, orphan}]."""
    latest = {}
    for r in sorted(runs, key=lambda r: r["seq"]):
        latest[(r.get("task"), r.get("attempt"))] = r
    out = []
    for r in latest.values():
        if r.get("state") != "RUNNING":
            continue
        first = min((x for x in runs if x.get("task") == r.get("task") and x.get("attempt") == r.get("attempt")
                     and x.get("state") == "RUNNING"), key=lambda x: x["seq"])
        try:
            orphan = now - _iso(first.get("at"), "at") > timedelta(hours=ORPHAN_H)
        except LedgerError:
            orphan = True
        out.append({"task": r.get("task"), "attempt": r.get("attempt"), "sha": r.get("sha"), "target": r.get("target"),
                    "at": first.get("at"), "seq": r["seq"], "orphan": orphan})
    return out


def orphans(path=PATH, now=None):
    """읽기만: ORPHAN_H 넘게 RUNNING 인 시도 목록 (claim 뒤 죽었거나 결과 기록이 실패한 경우). 해제는 사람이 결과 확인 뒤 기록."""
    now = now or datetime.now(timezone.utc)
    runs = [r for r in read(path) if r.get("source") == "chat" and r.get("kind") == "실행" and "seq" in r]
    return [o for o in _open_runs(runs, now) if o["orphan"]]


def _ops_anchor():
    """운영 경로(claim·check·CLI)는 원장 밖 기준점이 필수 (GPT 12-11 #212 3번). 기준점이 없으면 '옛 백업 복원 + 복원 표시 없음'
    때 이미 쓴 승인이 다시 통과한다 — 막을 근거가 원장 안에 없기 때문. 시험 전용 *_at 함수만 기준점 없이 돈다."""
    if _anchor_file() is None:
        raise LedgerError(f"운영 경로는 기준점({ANCHOR_ENV}) 필수 — 설정 전엔 claim·check 가 막힘 (배치 때 anchor --init-n N --init-hash H)")


def check(task, target, sha, path=PATH, cost=None, attempt=None):
    """승인 필요 작업 실행 직전 확인(읽기만) → (통과 여부, 이유). 시계는 시스템 시계만 (시각 주입 없음). 기준점 필수."""
    try:
        _ops_anchor()
    except LedgerError as e:
        return False, f"{e} — 막음"
    return check_at(task, target, sha, datetime.now(timezone.utc), path=path, cost=cost, attempt=attempt)


def check_at(task, target, sha, now, path=PATH, cost=None, attempt=None):
    """시험 전용: 시각을 넘겨 확인. 운영 경로(CLI·check·claim)는 부르지 않는다."""
    ok, _, _, bad = verify(path)
    if not ok:
        return False, f"기록판 사슬 깨짐({bad}번째 줄) — 막음"
    if not path.exists():
        return False, "기록판 없음 — 막음"
    rows = read(path)
    try:  # 재난 복구 R2: 읽기 전용 확인도 쓰기와 같은 기준점·복원 표시 대조 (check 만 '통과'로 보이는 오판 제거)
        _check_anchor(rows)
        _check_restore(path, rows)
    except LedgerError as e:
        return False, f"{e} — 막음"
    return check_rows(rows, task, target, sha, now, cost, attempt)


RESTORE_NAME = "restore.json"  # 복원 절차가 원장 옆에 두는 표시 {manifest_sha256, backup_created_at}


def _restore_marker(path):
    f = Path(path).with_name(RESTORE_NAME)
    if not f.exists():
        return None
    try:
        m = json.loads(f.read_text(encoding="utf-8"))
        _need(isinstance(m, dict) and re.fullmatch(r"[0-9a-f]{64}", str(m.get("manifest_sha256") or "")), "형식")
        _iso(m.get("backup_created_at"), "backup_created_at")
    except (OSError, ValueError, LedgerError, RecursionError):
        raise LedgerError("복원 표시(restore.json)를 못 읽음 — 사람 확인 전까지 막음")
    return m


def _check_restore(path, rows):
    """재난 복구 R1: 복원 표시가 있으면 원장에 같은 manifest 의 '복원' 줄이 있어야 한다. 없으면 막음."""
    m = _restore_marker(path)
    if m and not any(r.get("kind") == "복원" and r.get("manifest_sha256") == m["manifest_sha256"] for r in rows):
        raise LedgerError("복원 표시는 있는데 원장에 복원 줄 없음 — `ledger.py restored` 로 복원 줄을 먼저 기록")


def restored(path=PATH, at=None, remote=None):
    """복원 직후 사람이 한 번: restore.json 의 백업 정보를 '복원' 줄로 남긴다. 이 줄 앞의 승인은 다시 쓰지 않는다 → 덧붙인 수.
    복원 절차 강제 (GPT 12-11 #212 3번): remote = push 가 확인된 원격 판본(remote_text). 복원한 원장이 원격의 모든 줄을 앞부분에
    그대로 갖고 있을 때만 쓴다 — 원격보다 짧은 옛 백업이면 원격 판본으로 먼저 바꾸라고 막는다 (복원으로 지워진 완료·시도 기록 되살림)."""
    m = _restore_marker(path)
    _need(m is not None, "복원 표시(restore.json) 없음 — 복원 줄 안 씀")
    _need(isinstance(remote, str), "원격 판본(remote_text) 대조 없이 복원 줄 안 씀 — ledger.py restored --ref origin/<브랜치>")
    ok, why = extends(remote, path)
    _need(ok, f"복원한 원장이 원격 판본을 다 담고 있지 않음({why}) — 원격 판본으로 먼저 맞춘 뒤 다시")
    at = _at(at)
    entry = {"at": at, "kind": "복원", "ref": "restore", "state": "BLOCKED", "label": "복원 표시",
             "note": _clip(f"백업 {m['backup_created_at']} 에서 복원 — 이 줄 앞 승인은 무효"), "evidence": "", "source": "chat",
             "manifest_sha256": m["manifest_sha256"], "backup_created_at": m["backup_created_at"],
             "key": _key("r", m["manifest_sha256"], m["backup_created_at"])}
    return _append(path, [entry])


def claim(task, target, sha, attempt, cost, path=PATH, run=None, workflow=None):
    """확인 + RUNNING 기록을 잠금 안에서 한 번에 → (통과, 이유). 통과해도 보관함 push 가 성공한 뒤에만 실행한다
    (다른 기계와 겹치면 push 가 거절되고, 되돌린 뒤 다시 claim 하면 앞 실행의 RUNNING 이 보여 막힌다).
    시계는 시스템 시계만 쓴다: 과거 시각을 넘겨 만료를 피할 수 없다. 기준점(HQ_LEDGER_ANCHOR) 필수."""
    try:
        _ops_anchor()
    except LedgerError as e:
        return False, f"{e} — 막음"
    return claim_at(task, target, sha, attempt, cost, datetime.now(timezone.utc), path=path, run=run, workflow=workflow)


def claim_at(task, target, sha, attempt, cost, now, path=PATH, run=None, workflow=None):
    """시험 전용: 시각을 넘겨 claim. 운영 경로는 claim() 만 쓴다.
    run: 이 시도를 실행하는 GitHub Actions 실행 주소(선택). 있으면 `ended` 가 실행 종료를 확인할 수 있다."""
    res = {}
    try:
        entry = attempt_entry(task, attempt, "RUNNING", target, sha, at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                              extra={"run": run, "workflow": workflow} if run else None)
        _need(not run or RUN_RE.match(run), "run 은 https://github.com/lsyzxc123-tech/<저장소>/actions/runs/<번호>/attempts/<회차>")
        _need(bool(run) == bool(workflow), "run 과 workflow 는 같이 적음")
        _need(not workflow or WORKFLOW_RE.match(workflow), "workflow 는 .github/workflows/<파일>.yml")
    except LedgerError as e:
        return False, f"{e} — 막음"

    def guard(rows):
        try:
            _check_restore(path, rows)
        except LedgerError as e:
            res["r"] = (False, str(e))
            raise
        if any(r.get("kind") == "실행" and r.get("task") == task and r.get("attempt") == attempt for r in rows):
            res["r"] = (False, f"시도 id {attempt} 는 이미 쓰임 — 새 시도 id 로")
            raise LedgerError(res["r"][1])
        ok, why, last = _check_core(rows, task, target, sha, now, cost, None)
        res["r"] = (ok, why)
        if not ok:
            raise LedgerError(why)
        # 승인 근거를 claim 줄에 남긴다 → audit 가 나중에 같은 확인을 다시 해 볼 수 있음 (assurance 칸은 D2 승인 범위라 여기서 쓰지 않음)
        entry.update({"via": "claim", "approval_seq": last["seq"], "approval_msg": last.get("msg"), "cost_usd": _cost(cost)})
    try:
        added = _append(path, [entry], guard=guard)
    except LedgerError as e:
        return False, res.get("r", (False, str(e)))[1]
    except OSError as e:
        return False, f"기록 실패 ({e}) — 막음"
    if added != 1:
        return False, "RUNNING 줄을 새로 쓰지 못함 — 막음"
    return res["r"]


def finish(task, attempt, state, target, sha, result="", evidence="", path=PATH, at=None, extra=None):
    """실행 끝 기록 (COMPLETED·FAILED 만). 같은 task·attempt·target·sha 의 claim 줄이 있고 아직 안 끝났을 때만 쓴다.
    RUNNING 은 claim 만 기록한다 → claim 을 안 거친 실행 줄을 이 명령으로 만들 수 없다."""
    _need(state in ("COMPLETED", "FAILED"), "attempt 명령은 COMPLETED·FAILED 만 기록 — RUNNING 은 claim 만 쓴다")
    _need(set(extra or {}) <= {"via", "verdict"} and (extra or {}).get("via") in (None, "ended"), "끝 줄 추가 칸은 via(ended)·verdict 만")
    entry = attempt_entry(task, attempt, state, target, sha, result, evidence, at=at, extra=extra)

    def guard(rows):
        mine = [r for r in rows if r.get("source") == "chat" and r.get("kind") == "실행" and r.get("task") == task and r.get("attempt") == attempt]
        _need(any(r.get("state") == "RUNNING" and r.get("via") == "claim" and r.get("target") == target and r.get("sha") == sha.lower()
                  for r in mine), "이 업무·시도·대상·SHA 의 claim 줄이 없음 — 끝 기록 거부")
        _need(not any(r.get("state") in ("COMPLETED", "FAILED") for r in mine), "이미 끝난 시도 — 새 시도 id 로 claim")
    return _append(path, [entry], guard=guard)


class GhProbe:
    """ended 가 쓰는 조회 (읽기만). 못 읽으면 None → 판정 UNKNOWN, 아무것도 안 씀."""

    @staticmethod
    def pr(repo, number):
        d = expiry._gh_json(f"repos/{OWNER}/{repo}/pulls/{number}") if re.fullmatch(r"[A-Za-z0-9._-]+", repo or "") else None
        if not isinstance(d, dict) or not isinstance(d.get("head"), dict):
            return None
        return {"head": str(d["head"].get("sha") or "").lower(), "state": d.get("state"), "merged": bool(d.get("merged")),
                "url": d.get("html_url") or ""}

    @staticmethod
    def run(url):
        m = RUN_RE.match(url or "")
        d = expiry._gh_json(f"repos/{OWNER}/{m.group(1)}/actions/runs/{m.group(2)}/attempts/{m.group(3)}") if m else None
        if not isinstance(d, dict):
            return None
        return {"id": d.get("id"), "run_attempt": d.get("run_attempt"), "path": str(d.get("path") or "").split("@")[0],
                "repo": (d.get("repository") or {}).get("name"), "display_title": d.get("display_title"),
                "started_at": d.get("run_started_at"), "status": d.get("status"), "conclusion": d.get("conclusion")}


def _run_mismatch(r, claim_row, o, url_m, target_m):
    """실행 증거가 이 시도의 것인지 → 안 맞는 칸 목록 (빈 목록 = 연결됨). 하나라도 모르면 안 맞음으로 셈."""
    bad = []
    if not target_m or r.get("repo") != target_m.group(1) or url_m.group(1) != target_m.group(1):
        bad.append("저장소")
    if str(r.get("id")) != url_m.group(2):
        bad.append("run ID")
    if str(r.get("run_attempt")) != url_m.group(3):
        bad.append("run_attempt")
    if r.get("path") != claim_row.get("workflow"):
        bad.append("workflow")
    if r.get("display_title") != run_title(o["task"], o["attempt"], o["target"], o["sha"]):
        bad.append("시도·PR·SHA(run-name)")
    try:
        if _iso(r.get("started_at"), "started_at") < _iso(o["at"], "at") - SKEW:
            bad.append("시작 시각")
    except LedgerError:
        bad.append("시작 시각")
    return bad


# ended 판정 (RUNNING 시도마다). 임대(ORPHAN_H) 만료는 '실행 종료'가 아니다 — 종료는 증거로만 본다.
# 목표(goal)와 시도(attempt)는 따로 판정한다 (GPT 12-11 #212 3번):
#   goal    DONE = 대상 PR 이 승인 SHA 로 머지됨 → '목표' 줄 (재실행 막음). 누가 머지했는지는 말하지 않는다
#   attempt SUCCESS/FAILURE = 이 시도에 묶인 실행(run ID·회차·workflow·run-name 일치)의 결론. 묶인 실행 증거가 없으면 UNVERIFIED
#           → 시도 끝 줄은 SUCCESS(+목표 DONE)=COMPLETED, FAILURE=FAILED 일 때만. UNVERIFIED 는 열린 채 사람 확인
#   LIVE           claim 뒤 ORPHAN_H 안 (실행 중으로 본다)
#   LEASE_EXPIRED  ORPHAN_H 넘음, 종료 증거 없음 → 막힌 채 사람 확인 (자동 해제 없음)
#   ENDED_DONE     대상 PR 이 그 SHA 로 머지됨 → COMPLETED 기록 가능 (재실행을 더 단단히 막는 쪽)
#   ENDED_NOT_DONE 실행(run) 종료 확인 + 대상 PR 미머지 → FAILED 기록 가능 (잠금만 풀림, 재실행은 새 claim·승인 범위 확인 뒤)
#   ENDED_UNVERIFIED 실행 종료는 확인했지만 결과를 확인할 방법이 없음 (PR 이 아닌 대상) → 사람 확인
#   CONFLICT       PR 이 다른 SHA 로 머지됐거나 닫힘 → 사람 확인
#   UNKNOWN        조회 실패 → 아무것도 안 함
WRITABLE_ENDED = {"ENDED_DONE": "COMPLETED", "ENDED_NOT_DONE": "FAILED"}


def ended(path=PATH, now=None, probe=GhProbe):
    """읽기만: 열린 시도마다 판정 → [{task, attempt, target, sha, at, run, verdict, why, evidence}]."""
    now = now or datetime.now(timezone.utc)
    rows = [r for r in read(path) if r.get("source") == "chat" and r.get("kind") == "실행"]
    out = []
    for o in _open_runs(rows, now):
        claim_row = next((r for r in rows if r["seq"] == o["seq"]), {})
        run = claim_row.get("run") if RUN_RE.match(str(claim_row.get("run") or "")) else None
        try:
            age = now - _iso(o["at"], "at")
        except LedgerError:
            age = timedelta(hours=ORPHAN_H + 1)
        item = {**{k: o[k] for k in ("task", "attempt", "target", "sha", "at")}, "run": run, "evidence": ""}
        out.append(item)
        if age < REAP_GRACE:
            item.update(verdict="LIVE", why="claim 직후 — 실행자 결과 기록을 기다림")
            continue
        m = PR_TARGET_RE.match(o["target"] or "")
        pr = probe.pr(m.group(1), int(m.group(2))) if m else None
        if m and pr is None:
            item.update(verdict="UNKNOWN", why="PR 조회 실패 — 판정 안 함")
            continue
        if pr and pr["merged"]:
            if pr["head"] == o["sha"]:
                item.update(verdict="ENDED_DONE", why="대상 PR 이 승인 SHA 로 머지됨", evidence=pr.get("url") or "",
                            goal="DONE", goal_evidence=pr.get("url") or "", **_attempt_outcome(probe, run, claim_row, o, m))
            else:
                item.update(verdict="CONFLICT", why=f"대상 PR 이 다른 SHA({pr['head'][:12]})로 머지됨 — 사람 확인")
            continue
        if pr and pr["state"] != "open":
            item.update(verdict="CONFLICT", why="대상 PR 이 머지 없이 닫힘 — 사람 확인")
            continue
        r = probe.run(run) if run else None
        if r is not None:  # 주소는 claim 쪽이 적는 값 → 시도·실행 ID·회차·workflow·PR·SHA 가 모두 맞아야 증거. 아니면 기록 안 함
            bad = _run_mismatch(r, claim_row, o, RUN_RE.match(run), m)
            if bad:
                item.update(verdict="ENDED_UNVERIFIED", why=f"실행이 이 시도와 연결 안 됨({', '.join(bad)}) — 사람 확인", evidence=run)
                continue
        done = bool(r) and r.get("status") == "completed"
        if done and pr:  # 종료 확인 뒤 PR 을 다시 본다 (두 조회 사이에 머지됐으면 FAILED 를 쓰지 않게)
            pr = probe.pr(m.group(1), int(m.group(2)))
            if pr is None:
                item.update(verdict="UNKNOWN", why="PR 재조회 실패 — 판정 안 함")
                continue
            if pr["merged"] or pr["state"] != "open":
                ok_done = pr["merged"] and pr["head"] == o["sha"]
                item.update(verdict="ENDED_DONE" if ok_done else "CONFLICT",
                            why="대상 PR 이 승인 SHA 로 머지됨" if ok_done else "재조회 때 PR 이 다른 SHA 로 머지됐거나 닫힘 — 사람 확인",
                            evidence=(pr.get("url") or "") if ok_done else "")
                if ok_done:
                    item.update(goal="DONE", goal_evidence=pr.get("url") or "", **_outcome_of(r, run))
                continue
            cls = classify_run(r)
            if cls == "SUCCESS":  # 실행은 성공이라는데 대상은 그대로 — 모순, 기록하지 않음
                item.update(verdict="ENDED_UNVERIFIED", why="실행 결론 success 인데 대상 PR 미머지 — 사람 확인", evidence=run)
                continue
            if cls != "FAILURE":  # F4(Codex 12-11): 결론이 비었거나 모르는 값이면 실패로 단정하지 않음 — FAILED 줄은 재 claim 을 연다
                item.update(verdict="ENDED_UNVERIFIED", why=f"실행은 끝났지만 결론이 실패로 확인되지 않음({r.get('conclusion')!r}) — 사람 확인", evidence=run)
                continue
            item.update(verdict="ENDED_NOT_DONE", why=f"이 시도의 실행 종료({r.get('conclusion')}) 확인 · 대상 PR 미머지", evidence=run,
                        goal="NOT_DONE", attempt_outcome="FAILURE", attempt_evidence=run)
        elif done:
            item.update(verdict="ENDED_UNVERIFIED", why="실행 종료는 확인, 결과 확인 방법 없음 — 사람 확인", evidence=run)
        elif run and r is None:
            item.update(verdict="UNKNOWN", why="실행 조회 실패 — 판정 안 함")
        elif age > timedelta(hours=ORPHAN_H):
            item.update(verdict="LEASE_EXPIRED", why=f"{ORPHAN_H}시간 넘게 RUNNING, 종료 증거 없음 — 실행 중일 수도 있음, 사람 확인")
        else:
            item.update(verdict="LIVE", why="실행 중으로 봄")
    return out


def _outcome_of(r, run):
    """묶임이 확인된 실행 r 의 결론 → 시도 결과. 끝나지 않았거나 결론이 없으면 UNVERIFIED."""
    oc = classify_run(r)
    if oc == "UNVERIFIED":
        return {"attempt_outcome": "UNVERIFIED", "attempt_evidence": ""}
    return {"attempt_outcome": oc, "attempt_evidence": run}


def _attempt_outcome(probe, run, claim_row, o, target_m):
    """목표 완료가 보인 시도의 시도 결과: 이 시도에 묶인 실행이 있고 일치할 때만 그 결론. 아니면 UNVERIFIED."""
    if not run:
        return {"attempt_outcome": "UNVERIFIED", "attempt_evidence": ""}
    r = probe.run(run)
    if r is None or _run_mismatch(r, claim_row, o, RUN_RE.match(run), target_m):
        return {"attempt_outcome": "UNVERIFIED", "attempt_evidence": ""}
    return _outcome_of(r, run)


def reap(path=PATH, now=None, probe=GhProbe):
    """ended 판정 중 증거가 있는 것만 기록 → 기록한 판정 목록. 새 claim·재실행은 하지 않는다.
    목표 DONE → '목표' 줄 (같은 업무·SHA 한 줄). 시도 끝 줄은 묶인 실행 결론이 있을 때만: SUCCESS+목표 DONE = COMPLETED,
    FAILURE = FAILED. 시도 결과 UNVERIFIED 는 열린 채 사람 확인 (목표 줄이 재실행은 이미 막음).
    LEASE_EXPIRED·UNKNOWN·CONFLICT·ENDED_UNVERIFIED 는 아무것도 안 쓴다."""
    now = now or datetime.now(timezone.utc)
    at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    done = []
    for it in ended(path, now, probe):
        if it["verdict"] not in WRITABLE_ENDED:
            continue
        wrote = 0
        if it.get("goal") == "DONE":
            try:
                wrote += _append(path, [goal_entry(it["task"], it["target"], it["sha"], it["goal_evidence"], at=at)])
            except LedgerError:
                pass
        oc = it.get("attempt_outcome")
        state = "COMPLETED" if oc == "SUCCESS" and it.get("goal") == "DONE" else "FAILED" if oc == "FAILURE" else None
        if state:
            try:
                wrote += finish(it["task"], it["attempt"], state, it["target"], it["sha"], result=f"ended: {it['why']}",
                                evidence=it["attempt_evidence"], path=path, at=at,
                                extra={"via": "ended", "verdict": it["verdict"]})
            except LedgerError:
                pass  # 실행자가 그새 기록했으면 건너뜀
        if wrote:
            done.append(it)
    return done


def extends(older_text, path=PATH):
    """앞서 받아 둔 사본(older_text)의 모든 줄이 지금 원장 앞부분에 그대로 있는지 → (참/거짓, 이유).
    사슬 검사는 끝 줄 몇 개가 통째로 잘린 것을 못 잡는다 (남은 줄끼리는 맞음). 이전 사본(예: 보관함 이전 커밋)과 비교해 잡는다."""
    old = [x for x in older_text.split("\n") if x.strip()]
    try:
        cur = [x for x in (Path(path).read_text(encoding="utf-8") if Path(path).exists() else "").split("\n") if x.strip()]
    except UnicodeDecodeError:
        return False, "원장을 UTF-8 로 읽을 수 없음 — 막음"
    if len(cur) < len(old):
        return False, f"줄 수가 줄었음 ({len(old)} → {len(cur)}) — 끝 줄 잘림 의심"
    for i, (a, b) in enumerate(zip(old, cur), 1):
        if a != b:
            return False, f"{i}번째 줄이 이전 사본과 다름"
    return True, f"이전 사본 {len(old)}줄이 그대로 앞에 있음"


def audit(path=PATH):
    """읽기만: claim 줄마다 그 시각 기준으로 확인을 다시 해 보고, claim 을 안 거친 실행 줄(UNCLAIMED)을 센다.
    → {chain_ok, claims, replayed, violations[…], unclaimed[seq…]}. 위반이나 UNCLAIMED 가 있으면 통과가 아니다."""
    ok, _, _, bad = verify(path)
    out = {"chain_ok": ok, "claims": 0, "replayed": 0, "violations": [], "unclaimed": []}
    if not ok:
        out["violations"].append({"seq": bad, "why": "사슬 깨짐"})
        return out
    allrows = read(path)
    last_at = None  # 실행 줄 시각은 앞 줄보다 거꾸로 갈 수 없다 (과거 시각을 적어 만료를 피하는 손조작 탐지)
    for i, r in enumerate(allrows):
        if r.get("kind") != "실행":  # source 와 무관하게 실행 줄은 전부 본다
            continue
        try:
            if r.get("source") != "chat":
                out["unclaimed"].append(r["seq"])
                continue
            at_t = _iso(r.get("at"), "at")
            if last_at is not None and at_t < last_at - SKEW:
                out["violations"].append({"seq": r["seq"], "why": "실행 줄 시각이 앞 줄보다 과거 — 손조작 의심"})
            last_at = at_t if last_at is None else max(last_at, at_t)
            same = [x for x in allrows[:i] if x.get("source") == "chat" and x.get("kind") == "실행" and x.get("task") == r.get("task")
                    and x.get("attempt") == r.get("attempt") and x.get("state") == "RUNNING" and x.get("via") == "claim"
                    and x.get("target") == r.get("target") and x.get("sha") == r.get("sha")]
            if r.get("state") != "RUNNING":
                if not same:
                    out["unclaimed"].append(r["seq"])
                elif any(x.get("kind") == "실행" and x.get("task") == r.get("task") and x.get("attempt") == r.get("attempt")
                         and x.get("state") in ("COMPLETED", "FAILED") for x in allrows[:i]):
                    out["violations"].append({"seq": r["seq"], "why": "같은 시도에 종료 줄이 두 번"})
                continue
            if r.get("via") != "claim":
                out["unclaimed"].append(r["seq"])
                continue
            out["claims"] += 1
            if "approval_seq" not in r or "cost_usd" not in r:  # 옛 형식 예외 없음 (운영 기록판에 claim 0건): 근거 없는 claim 줄 = 위반
                out["violations"].append({"seq": r["seq"], "why": "claim 줄에 승인 근거 칸이 없음"})
                continue
            if not _money_ok(r["cost_usd"]):
                out["violations"].append({"seq": r["seq"], "why": "claim 줄 금액이 0 이상 유한 숫자가 아님"})
                continue
            good, why, last = _check_core(allrows[:i], r["task"], r["target"], r["sha"], _iso(r["at"], "at"), r["cost_usd"], None)
            out["replayed"] += 1
            if not good:
                out["violations"].append({"seq": r["seq"], "why": why})
            elif last["seq"] != r["approval_seq"] or last.get("msg") != r.get("approval_msg"):
                out["violations"].append({"seq": r["seq"], "why": f"claim 이 적은 승인({r['approval_seq']})과 다시 확인한 승인({last['seq']})이 다름"})
        except Exception as e:  # noqa: BLE001 — 읽을 수 없으면 위반으로 센다
            out["violations"].append({"seq": r.get("seq"), "why": f"확인 중 오류 ({type(e).__name__})"})
    return out


def view(path=PATH, limit=80):
    """대시보드용: (최근 줄 최신순, 사슬 상태 한 칸)."""
    ok, n, last, bad = verify(path)
    rows = [r for r in read(path) if "_bad" not in r]
    ev = [{**{k: r.get(k, "") for k in ("seq", "at", "kind", "ref", "state", "label", "note", "evidence")},  # 기존 칸 그대로
           **({"assurance": assurance_of(r)} if r.get("kind") == "승인" and r.get("source") == "chat" else {})} for r in rows[-limit:]][::-1]
    a = audit(path) if ok else {"violations": [], "unclaimed": []}
    chain = {"ok": ok, "events": n, "head": (last or "")[:12], "broken_at": bad, "exists": path.exists(),
             "claim_violations": len(a["violations"]), "unclaimed": len(a["unclaimed"]),
             "assurance": assurance_counts(rows)}
    return ev, [chain]


def intake(items, path=PATH):
    """사용자 원문 목록(서버가 복사한 cited: id·author·at)을 지시 줄로 한 번에 덧붙임 (멱등: 업무 id 가 원문 id 에서 정해져 같은 원문은 1줄).
    주의: 같은 원문을 `order --task X` 로도 쓰면 key 가 달라 두 줄 — 한 원문은 한 경로로만. AI 가 요약·해석을 쓰지 않는다 (note 빈칸). author 가 user 가 아닌 항목·형식 오류 항목은 쓰지 않고 이유를 돌려준다 → (덧붙임 수, [(id, 이유)])."""
    _need(isinstance(items, list), "원문 목록은 JSON 배열이어야 함")
    new, skipped = [], []
    for it in items:
        mid = it.get("id") if isinstance(it, dict) else None
        try:
            _need(isinstance(it, dict), "항목이 객체가 아님")
            _need(it.get("author") == "user", "작성자가 user 가 아님 (AI·다른 세션 글은 지시로 안 적음)")
            new.append(order_entry("msg-" + (mid or "")[-16:], mid, "", at=it.get("at")))
        except LedgerError as e:
            skipped.append((mid, str(e)))
    seen, uniq = set(), []
    for e in new:
        if e["key"] not in seen:
            seen.add(e["key"])
            uniq.append(e)
    return (_append(path, uniq) if uniq else 0), skipped


SYNC_STATE = "ledger_sync.json"


def write_sync_state(path, appended, error=None, order_rows=None, decision_rows=None, now=None):
    """sync 결과를 사슬 밖 상태 파일에 남김 — '입력 없음(appended 0, source_ok true)' 과 '수집 실패(source_ok false)' 를 가르기 위함.
    source_ok = '원본을 예외 없이 읽음' (orders.read 는 없는 파일·깨진 줄을 건너뛰어 원본 소실은 못 잡음 — 한계).
    last_input_at = 두 원본(지시·승인)에서 읽은 가장 늦은 시각 (읽지 못했으면 null). 사슬 줄이 아니라 권한 근거가 아니다."""
    ok_src = error is None
    last_in = None
    try:
        for r in list(orders.read() if order_rows is None else order_rows) + list(expiry.read() if decision_rows is None else decision_rows):
            at = r.get("at") if isinstance(r, dict) else None
            if isinstance(at, str) and ISO_RE.match(at) and (last_in is None or at > last_in):
                last_in = at
    except Exception:  # noqa: BLE001 — 원본을 못 읽음 = 수집 실패로 기록
        ok_src, error = False, error or "원본 읽기 실패"
    st = {"last_sync_at": now or _now(), "appended": appended, "source_ok": ok_src, "error": error, "last_input_at": last_in}
    target = Path(path).parent / SYNC_STATE
    tmp = target.with_name(f".{SYNC_STATE}.tmp")
    try:
        old = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(old, dict) and isinstance(old.get("reconcile"), dict):
            st["reconcile"] = old["reconcile"]  # reconcile 상태는 sync 가 지우지 않음
    except (OSError, ValueError):
        pass
    try:
        tmp.write_text(json.dumps(st, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass  # 상태 파일은 보조 — 못 써도 사슬·사전 점검은 계속
    return st


SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")


def reconcile(payload, since, path=PATH, now=None):
    """예약 대조(R2): 서버가 채운 사용자 원문 목록과 기록판을 원문 id 로 대조해 누락 지시만 intake 식 줄로 보충한다.
    payload = {"items":[{id,author,at,body_sha256?}], "complete":bool, "pages":int, "has_more":bool} 또는 목록만(완전성 미확인 = PARTIAL).
    complete 가 True 이고 has_more 가 False 일 때만 '전체 조회 성공'. 부분 조회는 찾은 누락만 보충하되 상태는 PARTIAL (전체 성공으로 안 침).
    since(ISO UTC) 이후만 다룬다 — 그 전 구간은 소급 안 함(UNKNOWN). 원문 id 가 어느 지시·승인 줄에든 있으면 건너뜀(잠금 안에서도 확인).
    author 가 user 가 아니면 건너뜀. 본문은 받지도 쓰지도 않는다(정해진 칸만 읽음 → body_sha256 만 보관). 승인으로 해석하지 않는다.
    기존 줄은 안 건드린다 (덧붙이기만). 결과는 사슬 밖 상태 파일에. 실패(예외)는 호출자가 NOT_RUN 으로 기록."""
    if isinstance(payload, list):
        items, complete = payload, False
    else:
        _need(isinstance(payload, dict) and isinstance(payload.get("items"), list), "원문 목록은 JSON 배열이거나 items 배열을 가진 객체")
        items = payload["items"]
        pg = payload.get("pages")
        complete = payload.get("complete") is True and payload.get("has_more") is False and type(pg) is int and pg >= 1  # 페이지 수 없으면 완전성 미확인
    _need(items or complete, "원문 목록이 비어 있고 전체 조회 완료 표시도 없음 — 조회 실패일 수 있어 '0건 확인'으로 기록하지 않음")
    since_dt = _iso(since, "since")
    have = {r.get("msg") for r in read(path) if isinstance(r, dict) and r.get("msg")}
    out = {"checked": 0, "already": 0, "missing": 0, "appended": 0, "skipped": [], "invalid": 0, "complete": complete,
           "pages": payload.get("pages") if isinstance(payload, dict) and type(payload.get("pages")) is int else None,
           "last_checked_at": None}
    fresh, seen = [], set()
    for it in items:
        mid = it.get("id") if isinstance(it, dict) else None
        try:
            _need(isinstance(it, dict), "항목이 객체가 아님")
            _need(it.get("author") == "user", "작성자가 user 가 아님")
            at = _iso(it.get("at"), "at")
            if at < since_dt:
                continue  # since 이전 = 대조 범위 밖 (소급 안 함)
            out["checked"] += 1
            if out["last_checked_at"] is None or it["at"] > out["last_checked_at"]:
                out["last_checked_at"] = it["at"]
            if mid in have or mid in seen:
                out["already"] += 1
                continue
            out["missing"] += 1
            sha = it.get("body_sha256")
            _need(sha is None or (isinstance(sha, str) and SHA256_RE.match(sha)), "body_sha256 는 64자 hex")
            e = order_entry("msg-" + (mid or "")[-16:], mid, "", at=it.get("at"))
            if sha:
                e["body_sha256"] = sha
            seen.add(mid)
            fresh.append(e)
        except LedgerError as ex:
            out["skipped"].append((mid, str(ex)))
            if "작성자가 user 가 아님" not in str(ex):
                out["invalid"] += 1  # 형식 불량 = 확인하지 못한 항목 → 전체 성공으로 안 침 (user 아닌 글은 정상 제외)
    out["appended"] = _append(path, fresh, unique_msg=True) if fresh else 0
    if out["invalid"]:
        out["complete"] = False
    write_reconcile_state(path, out, since, now=now)
    return out


def write_reconcile_state(path, result, since=None, now=None, error=None):
    """reconcile 결과를 ledger_sync.json 에 합쳐 씀. result=None → 조회·대조 실패 NOT_RUN (다른 값은 0건이 아님, 마지막 성공 시각은 유지).
    status: OK(전체 조회 성공) · PARTIAL(부분·완전성 미확인) · NOT_RUN. last_success_at 은 OK 일 때만 갱신."""
    target = Path(path).parent / SYNC_STATE
    try:
        st = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(st, dict):
            st = {}
    except (OSError, ValueError):
        st = {}
    prev = st.get("reconcile") if isinstance(st.get("reconcile"), dict) else {}
    at = now or _now()
    if result is None:
        rec = {"status": "NOT_RUN", "at": at, "error": (error or "조회 실패")[:120]}
    else:
        rec = {"status": "OK" if result["complete"] else "PARTIAL", "at": at, "since": since, "complete": result["complete"],
               "pages": result.get("pages"), "checked": result["checked"], "already": result["already"],
               "missing": result["missing"], "recovered": result["appended"],
               "unrecovered": result["missing"] - result["appended"], "skipped": len(result["skipped"]),
               "last_checked_at": result["last_checked_at"]}
    rec["last_success_at"] = at if rec["status"] == "OK" else prev.get("last_success_at")
    st["reconcile"] = rec
    tmp = target.with_name(f".{SYNC_STATE}.tmp")
    try:
        tmp.write_text(json.dumps(st, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["sync", "verify", "show", "order", "approve", "attempt", "correct", "check", "claim", "orphans", "ended", "anchor", "restored", "audit",
                                   "intake", "reconcile"])
    for k in ("task", "msg", "note", "req", "decision", "actor", "target", "sha", "scope", "cost", "expires", "attempt",
              "state", "result", "evidence", "why", "run", "against"):
        ap.add_argument(f"--{k}")
    ap.add_argument("--provenance", default="chat_cited")
    ap.add_argument("--file")
    ap.add_argument("--since")
    ap.add_argument("--seq", type=int)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--init-n", type=int)
    ap.add_argument("--init-hash")
    ap.add_argument("--ref", default="origin/main")
    ap.add_argument("--workflow")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "reconcile":
            _need(a.file and a.since, "--file 과 --since 필요")
            try:
                data = json.loads(Path(a.file).read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                write_reconcile_state(PATH, None, error="원문 목록 파일을 못 읽음")
                raise LedgerError("원문 목록을 못 읽음 — 대조 NOT_RUN")
            try:
                r = reconcile(data, a.since)
            except Exception as e:  # noqa: BLE001 — 어떤 실패든 이전 OK 가 남지 않게 NOT_RUN 기록
                write_reconcile_state(PATH, None, error=(str(e) or type(e).__name__))
                raise LedgerError(f"대조 실패 — NOT_RUN: {str(e) or type(e).__name__}")
            for mid, why in r["skipped"]:
                print(f"건너뜀 {mid}: {why}")
            print(f"대조 {r['checked']} · 이미 있음 {r['already']} · 새로 기록 {r['appended']} · 건너뜀 {len(r['skipped'])}")
            return
        if a.cmd == "intake":
            _need(a.file, "--file 필요")
            try:
                data = json.loads(Path(a.file).read_text(encoding="utf-8"))
            except (ValueError, RecursionError):
                raise LedgerError("--file 이 JSON 이 아님")
            n_new, skipped = intake(data)
            for mid, why in skipped:
                print(f"건너뜀 {mid}: {why}")
            print(f"덧붙임 {n_new} · 건너뜀 {len(skipped)}")
            return
        if a.cmd == "order":
            print(f"덧붙임 {record(order_entry(a.task, a.msg, a.note, provenance=a.provenance))}")
            return
        if a.cmd == "approve":
            print(f"덧붙임 {record(approval_entry(a.task, a.msg, a.req, a.decision, a.actor, a.target, a.sha, a.scope, a.cost, a.expires, provenance=a.provenance, note=a.note or ''))}")
            return
        if a.cmd == "attempt":
            print(f"덧붙임 {finish(a.task, a.attempt, a.state, a.target, a.sha, a.result or '', a.evidence or '')}")
            return
        if a.cmd == "correct":
            print(f"덧붙임 {record(correction_entry(a.seq, a.why))}")
            return
        if a.cmd == "claim":
            ok, why = claim(a.task, a.target, a.sha, a.attempt, a.cost, run=a.run, workflow=a.workflow)
            print(why)
            sys.exit(0 if ok else 1)
        if a.cmd == "check":
            ok, why = check(a.task, a.target, a.sha, cost=a.cost, attempt=a.attempt)
            print(why)
            sys.exit(0 if ok else 1)
    except (LedgerError, OSError) as e:
        sys.exit(f"기록 실패: {e} — 승인 필요 작업은 하지 않는다")
    if a.cmd == "audit":
        r = audit()
        print(json.dumps(r, ensure_ascii=False))
        bad_n = len(r["violations"]) + len(r["unclaimed"])
        print(f"claim {r['claims']}건(다시 확인 {r['replayed']}) · 위반 {len(r['violations'])} · claim 안 거친 실행 줄 {len(r['unclaimed'])}")
        sys.exit(1 if bad_n else 0)
    if a.cmd == "restored":
        try:
            print(f"덧붙임 {restored(remote=remote_text(PATH, a.ref))} (복원 줄 — 그 앞 승인은 다시 안 씀)")
        except (LedgerError, OSError) as e:
            sys.exit(f"복원 줄 실패: {e}")
        return
    if a.cmd == "anchor":
        try:
            init = (a.init_n, a.init_hash) if a.init_n is not None or a.init_hash else None
            print(f"기준점 {anchor(remote_text(ref=a.ref), init_expect=init)}줄 (원격 {a.ref} 판본)")
        except (LedgerError, OSError) as e:
            sys.exit(f"기준점 실패: {e}")
        return
    if a.cmd == "ended":
        try:
            found = ended()
            wrote = {(w["task"], w["attempt"]) for w in reap()} if a.write else set()
        except (LedgerError, OSError) as e:
            sys.exit(f"판정 실패: {e}")
        for it in found:
            tag = " → 기록함" if (it["task"], it["attempt"]) in wrote else ""
            print(f"{it['verdict']}: {it['task']} · 시도 {it['attempt']} · {it['target']} · {it['sha'][:12]} · {it['why']}{tag}")
        left = [it for it in found if (it["task"], it["attempt"]) not in wrote and it["verdict"] != "LIVE"]
        print(f"열린 시도 {len(found)} · 기록 {len(wrote)} · 사람 확인 필요 {len(left)} (새 실행·재시도 안 함)")
        sys.exit(1 if left else 0)
    if a.cmd == "orphans":
        found = orphans()
        for o in found:
            print(f"고아 의심: {o['task']} · 시도 {o['attempt']} · {o['target']} · {o['sha'][:12]} · {o['at']} 부터 RUNNING")
        print(f"고아 의심 {len(found)}건 (자동 해제 안 함)")
        sys.exit(1 if found else 0)
    if a.cmd == "sync":
        heads = {}
        for (repo, num), (r, st, _) in expiry.effective_all().items():
            if r.get("decision") == "승인" and (r.get("status") or "") in expiry.OPEN_STATES:
                h = expiry.live_head(repo, num)
                if h:
                    heads[(repo, int(num))] = h
        try:
            n_new = sync(heads=heads)
        except Exception as e:  # noqa: BLE001 — 어떤 실패든 '정상' 상태가 남지 않게 실패로 기록
            write_sync_state(PATH, 0, error=(str(e) or type(e).__name__)[:120])
            sys.exit(str(e) or type(e).__name__)
        write_sync_state(PATH, n_new)
        print(f"덧붙임 {n_new}")
    elif a.cmd == "verify":
        ok, n, last, bad = verify()
        print(f"{'정상' if ok else '깨짐'} · {n}줄 · 마지막 해시 {last[:12]}" + (f" · {bad}번째 줄" if bad else ""))
        if a.against:
            same, why = extends(Path(a.against).read_text(encoding="utf-8"))
            print(f"이전 사본 대조: {why}")
            ok = ok and same
        sys.exit(0 if ok else 1)
    else:
        print(json.dumps(view()[0], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
