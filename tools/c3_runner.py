"""C3-0 그림자 실행기 (Claude, 2026-12-17). A1 에서 hq-c3-run 계정으로 도는 실행기 — 합성 작업만, 외부 효과·네트워크·비용 0.

C3 진입 관문 4개(G-1B-SIDEFX·G-P4-SINGLE·G-P6-SIGN·G-P7-STORE)가 요구하는 '운영 사실'(운영 실행기가 접착 함수 G1~G8 을
거쳐 일하고, 장부·교훈을 서명 사슬 저장으로 남김)을 실제 호스트에서 만들기 위한 실행기다. 판정은 tools/c3_facts.py 가
결과를 보기 전에 고정한 기준(R1~R5·S1~S4)으로 한다. 이 파일은 그 기준을 바꾸지 않는다.

대표 결정 4개(2026-12-17)를 이렇게 반영했다 (docs/C3_ENTRY_RUNBOOK.md 5절):
  1 원장 claim 승인 근거 = 그림자 작업 전용 제한 승인. 대표 PC 에서 tools/approve.py sign 으로 서명한 한 줄
    (what=SHADOW-C3-0, scope=환경 이름, version=registry/c3_shadow.json 지문, until ≤ 90일)을 서버가 공개 키로 검증한다.
    그 승인은 정책 파일이 적은 작업 종류·횟수·비용 0 안에서만 claim 을 허락한다(ShadowLedger). 업무마다 채팅 승인을
    요구하는 운영 원장 규칙(dashboard/ledger.py _check_core)은 바꾸지 않았다 — 그림자 원장은 다른 파일이다.
  2 서명 키 = 대표 PC 에만. 서버에는 공개 키(registry/approver.pub)만 있다. 서명 검증은 cryptography 가 없으면
    표준 라이브러리 RFC 8032 검증으로 한다(A1 에 패키지를 더 깔지 않음).
  3 그림자 작업 = 큐 자체 점검(queue_selfcheck) + 증권사 합성 리플레이(replay_synthetic). 둘 다 결정적·입력 고정·
    외부 호출 없음. Hub 경로는 결정적 자원 하나(비용 0)·유료 모델 금지(allow_paid=False)·부서 권한 상한 0.
  4 실행기 계정 = hq-c3-run 전용(경보 계정 hq-c3 와 분리). 큐·원장·저장·머리 기록은 이 계정만 연다(0700/0600).

한계(정직하게): Hub 안 서명(HMAC: 주인·요청자·실행자)과 교훈 저장 서명 키는 서버가 만들고 서버에만 둔다(keygen). 그래서
그 서명은 '이 호스트의 실행기가 썼다'까지만 증명하고 사람의 뜻은 증명하지 않는다 — 사람의 뜻은 위 1의 Ed25519 승인 한 줄이다.
그림자 교훈은 approved_by 를 절대 달지 않는다. 운영(C4)에서 사람 서명 정정·교훈을 서버 밖 키로 받으려면 SignedLog 에
공개 키 서명 검증을 더하는 별도 설계가 필요하다.

명령:
  keygen --out PATH        서버 안 키 파일(0640, O_EXCL) 생성 — root 가 E4 에서 한 번. 키 값은 화면에 안 나옴
  version                  정책 파일 지문(서명할 version)
  check  [--root /]        승인 줄·정책·키·주인 표 점검만 (아무것도 안 씀) → 0 정상 / 3 막힘
  run    [--root /]        서비스 본체: interval_s 마다 작업 1개. 막히면 이유를 찍고 종료 코드 3(systemd 가 다시 안 띄움)
  once   [--root /]        작업 1개만(점검용)
  resume-clock --confirm restart [--root /]
                           재부팅 뒤 큐가 스스로 멈춘 것(restart)만 사람이 확인하고 푼다. 복원 의심(restore·anchor lost)·
                           시계 이상은 이 명령으로 못 풂. 실행 중이던 시도는 큐에서 blocked, 원장에선 열린 채 → 새 claim 없음(G7)
  settle --attempt ID --reason 글 [--root /]
                           결과를 모르는 시도(G7)를 사람이 확인한 뒤 원장에 FAILED 로 닫는다(다시 돌리지 않음, 큐 작업은 blocked 그대로).
                           모두 hq-c3-run 으로: sudo -u hq-c3-run python3 -I /opt/hq/ai-hq/tools/c3_runner.py <명령>
"""
import argparse
import base64
import datetime
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import stat
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "tools"))

import c3_facts  # noqa: E402  (경로 상수의 단일 원본)
import gates  # noqa: E402
import ledger  # noqa: E402

POLICY = ROOT / "registry" / "c3_shadow.json"
WHAT = "SHADOW-C3-0"
OWNER_ID, REQ_ID, EXEC_ID, STORE_ID = "c3-owner", "c3-req", "c3-exec", "c3-store"
KEY_NAMES = (OWNER_ID, REQ_ID, EXEC_ID, STORE_ID, "chain")
SHORT = {"queue_selfcheck": "q", "replay_synthetic": "r"}
TASK_KIND = "shadow_check"
RESOURCE = "local"
HALT = 3
RETRY = 4
DAY_MS = 86_400_000


class Halt(Exception):
    """A reason the runner must stop and wait for a person (exit code 3, systemd does not restart it)."""


class Retry(Halt):
    """A stop that is safe to retry by restarting the process (exit code 4): the worker signal lapsed BETWEEN jobs, so no
    job was in flight. The restart goes through open() again (counts, clock, ledger, approval), registers a NEW worker and
    the unit's own limit (3 restarts per hour, 60 s apart) ends repeated cases in a stop that a person must look at."""


# ---------------- policy and the signed approval ----------------
def policy_version(path=POLICY):
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def load_policy(path=POLICY):
    p = json.loads(Path(path).read_text(encoding="utf-8"))
    ok = isinstance(p, dict) and p.get("contract") == "hq.c3.shadow.v1" and p.get("what") == WHAT \
        and p.get("cost_usd") == 0 and p.get("paid_models") is False and p.get("network") == "none" \
        and p.get("external_effects") == "none" and isinstance(p.get("kinds"), list) and p["kinds"] \
        and set(p["kinds"]) <= set(SHORT) and len(set(p["kinds"])) == len(p["kinds"]) \
        and type(p.get("interval_s")) is int and p["interval_s"] >= 60 \
        and type(p.get("max_jobs")) is int and 1 <= p["max_jobs"] <= 100_000 \
        and type(p.get("replay_days")) is int and 1 <= p["replay_days"] <= 5_000 \
        and isinstance(p.get("approver_fp"), str) and isinstance(p.get("scope"), str) and gates.ENV_NAME.fullmatch(p["scope"]) \
        and p.get("executor") == c3_facts.EXECUTOR and isinstance(p.get("unit"), str) and isinstance(p.get("action"), str)
    if not ok:
        raise Halt("그림자 정책 파일 형식이 다름(비용 0·유료 모델 금지·네트워크 없음·작업 종류 고정이어야 함)")
    return p


_P = 2 ** 255 - 19
_D = -121665 * pow(121666, -1, _P) % _P
_Q = 2 ** 252 + 27742317777372353535851937790883648493
_SM1 = pow(2, (_P - 1) // 4, _P)


def _add(a, b):
    p = _P
    A = (a[1] - a[0]) * (b[1] - b[0]) % p
    B = (a[1] + a[0]) * (b[1] + b[0]) % p
    C = 2 * a[3] * b[3] * _D % p
    D = 2 * a[2] * b[2] % p
    E, F, G, H = B - A, D - C, D + C, B + A
    return E * F % p, G * H % p, F * G % p, E * H % p


def _mul(s, pt):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _rx(y, sign):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SM1 % _P
    if (x * x - x2) % _P:
        return None
    return _P - x if (x & 1) != sign else x


def _dec(b):
    y = int.from_bytes(b, "little")
    sg = y >> 255
    y &= (1 << 255) - 1
    x = _rx(y, sg)
    return None if x is None else (x, y, 1, x * y % _P)


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _rx(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def ed25519_ok(pub, msg, sig):
    """RFC 8032 Ed25519 verification, standard library only (the S2/S3 scripts use the same code)."""
    if len(pub) != 32 or len(sig) != 64:
        return False
    a, r = _dec(pub), _dec(sig[:32])
    s = int.from_bytes(sig[32:], "little")
    if a is None or r is None or s >= _Q:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + pub + msg).digest(), "little") % _Q
    left, right = _mul(s, _G), _add(r, _mul(h, a))
    return (left[0] * right[2] - right[0] * left[2]) % _P == 0 and (left[1] * right[2] - right[1] * left[2]) % _P == 0


def _sig_ok(pub, msg, sig):
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return ed25519_ok(pub, msg, sig)
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(sig, msg)
        return True
    except (InvalidSignature, ValueError):
        return False


def check_approval(text, policy, version, today, key_path=None, window=True):
    """(approval id, until) for the one signed line that approves exactly this policy version for this environment
    today; raises Halt otherwise. The key must be the one the policy names (fingerprint), and the line must verify."""
    try:
        raw, _ = gates.approver_key(key_path)
    except (OSError, ValueError) as error:
        raise Halt("승인자 공개 키를 못 읽음: %s" % type(error).__name__)
    if hashlib.sha256(raw).hexdigest()[:16] != policy["approver_fp"]:
        raise Halt("승인자 공개 키 지문이 정책 파일과 다름")
    lines = [x for x in (text or "").splitlines() if x.strip()]
    if len(lines) != 1:
        raise Halt("그림자 승인 줄이 정확히 하나가 아님(%d줄)" % len(lines))
    try:
        x = json.loads(lines[0])
    except (ValueError, RecursionError):
        raise Halt("그림자 승인 줄이 JSON 이 아님")
    s = lambda k: isinstance(x.get(k), str)   # noqa: E731
    if not isinstance(x, dict) or x.get("v") != 2 or type(x.get("seq")) is not int or x["seq"] < 1 \
            or not (s("at") and gates.DATE.fullmatch(x["at"])) or not (s("until") and gates.DATE.fullmatch(x["until"])) \
            or not (s("ref") and gates.CMSG.fullmatch(x["ref"])) or not s("sig") or not s("what") or not s("scope") \
            or not s("version"):
        raise Halt("그림자 승인 줄 형식 오류")
    if x["what"] != WHAT or x["scope"] != policy["scope"] or x["version"] != version:
        raise Halt("승인 대상이 다름(what·환경·정책 지문 중 하나)")
    try:
        at, until = datetime.date.fromisoformat(x["at"]), datetime.date.fromisoformat(x["until"])
        sig = base64.b64decode(x["sig"], validate=True)
    except ValueError:
        raise Halt("그림자 승인 줄 날짜·서명 형식 오류")
    if not at <= until <= at + datetime.timedelta(days=gates.MAX_DAYS):
        raise Halt("승인 기간이 0~90일이 아님")
    msg = gates.approval_message(x["seq"], x["what"], x["at"], x["ref"], x["scope"], x["version"], x["until"])
    if not _sig_ok(raw, msg, sig):
        raise Halt("그림자 승인 서명이 맞지 않음")
    if window and not x["at"] <= today <= x["until"]:
        raise Halt("그림자 승인 기간 밖(%s~%s, 오늘 %s)" % (x["at"], x["until"], today))
    # id from the signed bytes, not the line text: re-spacing or re-encoding the same approval cannot reset its count
    return "%d:%s" % (x["seq"], hashlib.sha256(msg).hexdigest()[:16]), x["until"]


# ---------------- server-side keys (never leave the host) ----------------
def keygen(out):
    body = json.dumps({k: os.urandom(32).hex() for k in KEY_NAMES}, sort_keys=True)
    fd = os.open(str(out), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(body + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def load_keys(path, owner_uid=0):
    """Keys the runner reads but cannot change: a plain file owned by root (owner_uid), group = the runner's own group
    (so no other account, e.g. the alarm account, can read them), no group write, nothing for others."""
    try:
        st = os.lstat(path)
    except OSError:
        raise Halt("키 파일 없음")
    if not stat.S_ISREG(st.st_mode) or st.st_uid != owner_uid or st.st_gid != os.getegid() or st.st_mode & 0o027:
        raise Halt("키 파일 주인·그룹·권한이 다름(root:hq-c3-run·0640 이하여야 함)")
    try:
        d = json.loads(Path(path).read_text(encoding="ascii"))
        keys = {k: bytes.fromhex(d[k]) for k in KEY_NAMES}
    except (OSError, ValueError, KeyError, TypeError):
        raise Halt("키 파일 형식 오류")
    if set(d) != set(KEY_NAMES) or any(len(v) != 32 for v in keys.values()):
        raise Halt("키 파일 형식 오류")
    return keys


def load_owners(path, policy, owner_uid=0):
    """The kinds this host may run: owners.json names exactly the policy kinds and every one is this executor."""
    try:
        st = os.lstat(path)
        o = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Halt("주인 표 없음·형식 오류")
    if not stat.S_ISREG(st.st_mode) or st.st_uid != owner_uid or st.st_mode & 0o022:
        raise Halt("주인 표가 root 소유가 아니거나 남이 고칠 수 있음")
    if not isinstance(o, dict) or set(o) != set(policy["kinds"]) or any(v != policy["executor"] for v in o.values()):
        raise Halt("주인 표가 정책의 작업 종류·실행기와 다름")
    return o


# ---------------- the shadow ledger (claim basis = the signed approval) ----------------
class ShadowLedger:
    """The ledger interface hq_core/glue.py needs, on the shadow ledger file. Same row format and chain as
    dashboard/ledger.py (attempt rows, `finish`, `verify`), but a claim is allowed by the one signed shadow approval
    within the policy limits instead of a per-task chat approval row. One attempt open at a time; an attempt that never
    ended (unknown outcome, G7) blocks every new claim until a person settles it."""
    LedgerError = ledger.LedgerError
    read = staticmethod(ledger.read)
    verify = staticmethod(ledger.verify)
    finish = staticmethod(ledger.finish)

    def __init__(self, approval_id, until, policy):
        self.approval_id, self.until, self.policy = approval_id, until, policy

    def used(self, rows):
        return sum(1 for r in rows if r.get("kind") == "실행" and r.get("state") == "RUNNING"
                   and r.get("shadow_approval") == self.approval_id)

    @staticmethod
    def open_attempts(rows):
        ended = {(r.get("task"), r.get("attempt")) for r in rows if r.get("kind") == "실행"
                 and r.get("state") in ("COMPLETED", "FAILED")}
        return [r for r in rows if r.get("kind") == "실행" and r.get("state") == "RUNNING"
                and (r.get("task"), r.get("attempt")) not in ended]

    def precheck(self, rows, today):
        """The refusals that do not depend on the job, checked before a Hub job is even requested (no orphan jobs)."""
        if today > self.until:
            return "그림자 승인 만료(%s)" % self.until
        if self.open_attempts(rows):
            return "끝나지 않은 시도가 있음 — 사람이 확인할 때까지 새 claim 없음"
        if self.used(rows) >= self.policy["max_jobs"]:
            return "그림자 승인 횟수 소진"
        return None

    def claim(self, task, target, sha, attempt, cost, path):
        return self.claim_at(task, target, sha, attempt, cost, datetime.datetime.now(datetime.timezone.utc), path=path)

    def claim_at(self, task, target, sha, attempt, cost, now, path):
        res = {}
        try:
            entry = ledger.attempt_entry(task, attempt, "RUNNING", target, sha, at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        except ledger.LedgerError as error:
            return False, "%s — 막음" % error

        def refuse(why):
            res["r"] = (False, why)
            raise ledger.LedgerError(why)

        def guard(rows):
            kind = next((k for k, v in SHORT.items() if task.startswith("c3s-%s-" % v)), None)
            if now.date().isoformat() > self.until:
                refuse("그림자 승인 만료")
            if cost != 0:
                refuse("그림자 작업은 비용 0 만")
            if kind not in self.policy["kinds"]:
                refuse("정책에 없는 작업 종류")
            if self.open_attempts(rows):
                refuse("끝나지 않은 시도가 있음 — 사람이 확인할 때까지 새 claim 없음")
            if self.used(rows) >= self.policy["max_jobs"]:
                refuse("그림자 승인 횟수 소진")
            if any(r.get("kind") == "실행" and r.get("task") == task and (r.get("attempt") == attempt or
                                                                         r.get("state") == "COMPLETED") for r in rows):
                refuse("같은 업무·시도가 이미 있음")
            entry.update({"via": "claim", "basis": "shadow", "shadow_approval": self.approval_id, "cost_usd": 0.0})
            res["r"] = (True, "")
        try:
            added = ledger._append(Path(path), [entry], guard=guard)
        except ledger.LedgerError as error:
            return False, res.get("r", (False, str(error)))[1]
        except OSError as error:
            return False, "기록 실패 (%s) — 막음" % type(error).__name__
        if added != 1:
            return False, "RUNNING 줄을 새로 쓰지 못함 — 막음"
        return res["r"]


# ---------------- the two shadow job kinds (deterministic, no effects) ----------------
def replay(seed, days):
    """증권사 합성 리플레이: 합성 가격(선형 합동 난수 — 실제 시세·종목 아님)을 하루씩 재생하며 가상 장부(현금·보유)를 갱신하고
    마지막 평가액(센트)을 0~999999 로 접어 돌려준다. 규칙은 장난감(내리면 1주 사고 오르면 1주 팖)이라 실제 전략·수치가 아니다.
    같은 seed·days 는 언제나 같은 값 → G5 가 결과를 대조할 수 있다."""
    x = (seed % 2 ** 31) or 1
    price = prev = 10_000
    cash, shares = 1_000_000, 0
    for _ in range(days):
        x = (1103515245 * x + 12345) % 2 ** 31
        price = max(100, price + (x >> 8) % 201 - 100)
        if price < prev and cash >= price:
            cash, shares = cash - price, shares + 1
        elif price > prev and shares:
            cash, shares = cash + price, shares - 1
        prev = price
    return (cash + shares * price) % 1_000_000


class Paths:
    def __init__(self, root="/"):
        r = Path(root)
        self.queue = r / c3_facts.QUEUE_DIR
        self.ledger = r / c3_facts.LEDGER
        self.stores = {n: r / c3_facts.BASE / "stores" / (n + ".jsonl") for n in c3_facts.STORES}
        self.heads = r / c3_facts.HEADS
        self.anchor = r / c3_facts.HEADS / "queue.anchor"
        self.owners = r / c3_facts.OWNERS
        self.approval = r / c3_facts.APPROVAL
        self.keys = r / c3_facts.KEYS


def _nonce():
    return "n" + os.urandom(12).hex()


def _evidence_ok(db, ref):
    """A lesson's evidence: the Hub job it names succeeded and its reservation is settled."""
    try:
        _, job, gen = ref.split(":")
        row = db.execute("SELECT state FROM jobs WHERE id=?", (int(job),)).fetchone()
        r = db.execute("SELECT state FROM reservations WHERE job=? AND generation=?", (int(job), int(gen))).fetchone()
    except (ValueError, sqlite3.Error):
        return False
    return bool(row and row[0] == "succeeded" and r and r[0] == "settled")


def _recover_append(ledger_path, kind, reason, before, after):
    """recover.jsonl beside the ledger. Append-only: who (the OS user and sudo origin), when, why, what changed."""
    row = {"at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "kind": kind,
           "reason": reason.strip(), "user": os.environ.get("SUDO_USER") or os.environ.get("USER") or str(os.getuid()),
           "before": before, "after": after}
    path = Path(ledger_path).with_name("recover.jsonl")
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, (json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _take_lock(queue_dir):
    """Only one process may run jobs (`run`/`once`), take or restore a backup set, or run a recovery command
    (settle/repair-reports/resume-clock, from the CLI): a second runner would register a second worker and the first
    would stop with UNVERIFIED mid-job; a settle beside a live runner could close a job that just completed.
    A kernel lock dies with its process, so a crash never leaves it stuck. check never takes it."""
    import fcntl
    try:
        fd = os.open(str(Path(queue_dir) / "runner.lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError as error:      # 다른 계정이 만든 잠금 파일·없는 폴더: 안 잡힌 오류(1, 자동 재시작) 대신 정지
        raise Halt("잠금 파일을 열 수 없음(%s) — 큐 폴더와 runner.lock 의 주인·권한 확인" % type(error).__name__)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise Halt("다른 실행기가 이미 이 큐를 쓰는 중(잠금 보유) — 둘째는 시작하지 않음")
    return fd


KILL_CARRY = "kill-carry.json"   # 머리 폴더 안: 복원·새 시작을 건너 이어받을 킬스위치(다음에 큐를 여는 쪽이 Hub 로 건다)


def _queue_file(where):
    """The queue file of a set: `where` is a root, the moved var/lib/hq-c3 folder, a queue folder or the ledger file."""
    w = Path(where)
    cand = [Paths(w).queue, w / "queue", w, w.parent.parent / "queue"] if w.is_dir() else [w.parent.parent / "queue"]
    for d in cand:
        if d.is_dir():
            q = next(iter(sorted(d.glob("*.sqlite3"))), None)
            if q is not None:
                return q
    return None


def _stop_state(where):
    """The stops a set carries in its queue: the emergency stop (kill), the queue's own halt, frozen budgets.
    None = no queue file there. "UNREADABLE" = a file that cannot be read as a queue. The set itself is never opened:
    the file (and its -wal, where a stop written just before a crash may still sit) is copied to a scratch folder first."""
    import tempfile
    q = _queue_file(where)
    if q is None:
        return None
    try:
        with tempfile.TemporaryDirectory() as t:
            for e in ("", "-wal"):
                if Path(str(q) + e).is_file():
                    shutil.copyfile(str(q) + e, str(Path(t) / (q.name + e)))
            c = sqlite3.connect(str(Path(t) / q.name))
            try:
                k = c.execute("SELECT kill_reason,kill_by,kill_at FROM control_state WHERE id=1").fetchone()
                h = c.execute("SELECT halted FROM clock_guard WHERE id=1").fetchone()
                f = [r[0] for r in c.execute("SELECT DISTINCT unit FROM unit_budgets WHERE frozen IS NOT NULL ORDER BY unit")]
            finally:
                c.close()
        return {"kill": k[2] is not None, "kill_reason": k[0], "kill_by": k[1], "halted": h[0] if h else None, "frozen": f}
    except (sqlite3.Error, OSError, TypeError, IndexError):
        return "UNREADABLE"


def _must_carry(old, new=None):
    """A restore or a fresh start must not lift an emergency stop: only the Hub's signed release does. Carry it when the
    set that was moved aside had it (or cannot be read — then nobody can say it had none) and the incoming set has not."""
    had = old == "UNREADABLE" or (isinstance(old, dict) and old["kill"])
    return had and not (isinstance(new, dict) and new["kill"])


def _write_carry(heads, source, old):
    heads = Path(heads)
    heads.mkdir(parents=True, exist_ok=True, mode=0o700)
    row = {"at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "from": str(source), "stop": old}
    tmp = heads / ("." + KILL_CARRY + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, json.dumps(row, ensure_ascii=False, sort_keys=True).encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, heads / KILL_CARRY)


class ShadowRunner:
    fresh_ok = True      # 빈 큐에서 새 큐를 만들어도 되는가. CLI 의 run/once 는 False(새 큐는 사람이 init 로만) — 시험·init 은 True

    def __init__(self, root="/", key_owner_uid=0, today=None, policy_path=POLICY, key_path=None, out=print, recovery=False):
        # recovery=True (settle/resume-clock/repair-reports): the signature and policy are still verified, only the
        # date window is skipped — a person must be able to close what an expired approval left open. Such a runner
        # can never run a job (tick refuses).
        self.recovery = recovery
        self.p, self.out = Paths(root), out
        self.today = today or (lambda: datetime.datetime.now(datetime.timezone.utc).date().isoformat())
        self.policy = load_policy(policy_path)
        self.version = policy_version(policy_path)
        try:
            text = self.p.approval.read_text(encoding="utf-8")
        except OSError:
            raise Halt("그림자 승인 파일 없음")
        self.approval_id, self.until = check_approval(text, self.policy, self.version, self.today(), key_path, window=not recovery)
        self._approval_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        self.keys = load_keys(self.p.keys, key_owner_uid)
        load_owners(self.p.owners, self.policy, key_owner_uid)
        try:
            mine = os.lstat(self.p.queue).st_uid == os.geteuid()
        except OSError:
            mine = False
        if not mine:      # run as root (or anyone else) the files would change owner and fail R3 — use sudo -u hq-c3-run
            raise Halt("실행 계정이 큐 폴더 주인이 아님 — sudo -u hq-c3-run 으로")
        self.hub = self.glue = self.worker = self.fin = self.mem = None

    boot = None          # tests only: the Hub's boot-id source (None = the real one)

    def _open_hub(self):
        from hq_core.connect import Hub
        hub_keys = {k: self.keys[k] for k in (OWNER_ID, REQ_ID, EXEC_ID)}
        self.hub = Hub(self.p.queue, keys=hub_keys, owner=OWNER_ID, anchor=self.p.anchor, boot=self.boot)
        self._carry_kill()
        return self.hub

    def _carry_kill(self):
        """An emergency stop carried over a restore or a fresh start (restore-set / init left the marker): engage it
        through the Hub like any other, then keep the marker under another name (never deleted). After that only the
        Hub's signed release lifts it — the restore itself never does."""
        m = self.p.heads / KILL_CARRY
        if not m.exists():
            return False
        if not self.hub.db.execute("SELECT count(*) FROM principals WHERE id=? AND active=1", (EXEC_ID,)).fetchone()[0]:
            return False                                 # 아직 빈 큐: 초기 설정 직후 다시 부른다
        if not self.hub.kill(EXEC_ID, "carried_over"):
            raise Halt("이어받을 킬스위치를 걸 수 없음 — 시작하지 않음(사람이 확인)")
        os.replace(m, m.with_name(KILL_CARRY + ".applied-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")))
        return True

    def init(self, reason, evidence=None):
        """A person, once: make the control plane on EMPTY places (first install, or a start without a backup after the
        live set was moved aside as evidence). `run`/`once` never do this by themselves from the CLI, so a service that
        restarts over emptied places stops instead of quietly beginning a new queue (and re-running the same job names).
        With `evidence` (where the old set went) an emergency stop it carried is engaged again here. Who/when/why goes to
        recover.jsonl — written after the setup succeeded, never before."""
        if not (isinstance(reason, str) and 3 <= len(reason.strip()) <= 100):
            raise Halt("init 은 사유(--reason 3~100자) 필요")
        old = "NOT_GIVEN"
        if evidence is not None:
            old = _stop_state(evidence)
            if old is None:
                raise Halt("증거 폴더에서 큐 파일을 찾을 수 없음: %s — 옮겨 둔 폴더를 적음(처음 설치면 --evidence 없이)" % evidence)
        self._exclusive()
        if any(self.p.queue.glob("*.sqlite3*")) or self.p.ledger.exists() or any(
                f.exists() and f.stat().st_size for f in self.p.stores.values()) or any(
                (self.p.heads / (n + ".head")).exists() for n in self.p.stores):
            raise Halt("자리가 비어 있지 않음 — init 은 빈 자리에서만(지금 자료는 증거 폴더로 옮긴 뒤, 지우지 않음)")
        carried = _must_carry(old)
        if carried:
            _write_carry(self.p.heads, evidence, old)
        self.fresh_ok = True
        self.open()
        self.p.ledger.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._recover_log("init", reason, {"evidence": "NOT_GIVEN" if evidence is None else str(evidence), "stop": old},
                          {"instance": self.hub.instance, "kill_carried": carried, "kill": self.hub._killed()})
        return {"kill_carried": carried}

    def settle(self, attempt, reason):
        """A person checked an attempt whose outcome was unknown: close it FAILED in the shadow ledger (never re-run)."""
        if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 100:
            raise Halt("확인 내용(reason)을 3~100자로")
        rows = ledger.read(self.p.ledger) if self.p.ledger.exists() else []
        mine = [r for r in ShadowLedger.open_attempts(rows) if r.get("attempt") == attempt]
        if len(mine) != 1:
            raise Halt("열린 시도 %s 없음" % attempt)
        r = mine[0]
        unit, _, num = r["target"].partition("#")
        hub = self.hub or self._open_hub()
        try:
            job = int(num)
            # After a crash without a reboot nobody has expired the dead worker's lease yet, so the job still reads
            # 'running'. Expire it here (only leases already past their time or whose worker is lost; the service
            # is stopped first), which blocks the job on the unknown cost, the state settle needs.
            hub.recover()
            st = hub.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()
            if unit == self.policy["unit"] and st is not None and st[0] == "queued":
                # The runner died after writing the RUNNING line and before the Hub took the job (two writes apart: a
                # kill, a power cut or a full disk right there). The job never ran and never will under this attempt, but
                # no other state follows 'queued' by itself, so the attempt could not be closed at all. Cancel the job
                # with the Hub's signed revoke (audited; it can never be claimed later), then close the attempt below.
                # Safe only with the service stopped: the CLI holds the run lock for settle.
                n, args = _nonce(), {"job": job}
                hub.admin(OWNER_ID, "revoke", args, n, self._sig(OWNER_ID, "revoke", args, n))
                st = hub.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()
            if unit != self.policy["unit"] or st is None or st[0] not in ("blocked", "failed", "succeeded", "cancelled"):
                raise Halt("시도 %s 의 작업이 멈춘 상태가 아님(서비스를 먼저 멈춤)" % attempt)
            # 'succeeded' = the Hub finished the job but the COMPLETED line could not be written (disk full, ...): the
            # attempt stays open in the ledger and only a person can close it (as FAILED: it is counted, never re-run).
            # The Hub froze the unit on the unknown cost; a shadow job runs only on the cost-0 deterministic resource, so
            # the confirmed cost is 0 (signed reconcile, audited). Reconcile first, then close the ledger: a failure in
            # between leaves the attempt open and settle can simply be run again. The job stays blocked: never re-run.
            for (gen,) in hub.db.execute("SELECT generation FROM reservations WHERE job=? AND state='unknown'", (job,)).fetchall():
                n, args = _nonce(), {"job": job, "generation": gen, "actual": 0}
                hub.admin(OWNER_ID, "reconcile", args, n, self._sig(OWNER_ID, "reconcile", args, n))
            ledger.finish(r["task"], attempt, "FAILED", r["target"], r["sha"], "사람 확인: " + reason.strip(), path=self.p.ledger)
        except (ValueError, PermissionError, sqlite3.Error, ledger.LedgerError, OSError) as error:
            raise Halt("닫기 실패: %s" % error)
        return r["task"]

    def repair_reports(self, reason):
        """02/04: the ledger says COMPLETED but the finance/lesson line or its head file did not get written (killed in
        between). Finish exactly what the Hub settlement of the LAST completed job says — never edit the ledger, never
        write a line for any other job, never force counts to agree. Refuses anything but 'last job, at most one line
        per store missing'. A person runs it with the service stopped; who/when/why goes to recover.jsonl."""
        if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 100:
            raise Halt("확인 내용(reason)을 3~100자로")
        rows = ledger.read(self.p.ledger) if self.p.ledger.exists() else []
        if ShadowLedger.open_attempts(rows):
            raise Halt("열린 시도가 있음 — 먼저 settle 로 닫음")
        done = [r for r in rows if r.get("kind") == "실행" and r.get("state") == "COMPLETED"]
        if not done:
            raise Halt("완료 기록이 없음 — 고칠 것 없음")
        hub = self._open_hub()
        try:
            self.fin, self.mem = self._stores()
        except Halt:
            raise
        n = len(done)
        before = {"ledger_completed": n, "finance": [self.fin.n, self._head("finance")[0]],
                  "memory": [self.mem.n, self._head("memory")[0]]}
        for st in (self.fin, self.mem):
            if st.n not in (n - 1, n):
                raise Halt("저장 줄 수(%d)가 완료 수(%d)와 한 줄 넘게 다름 — 이 명령으로 못 고침(백업 한 세트 복원 또는 증거 보관)" % (st.n, n))
        last = done[-1]
        unit, _, num = last["target"].partition("#")
        try:
            job = int(num)
            row = hub.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()
            res = hub.db.execute("SELECT generation,state FROM reservations WHERE job=? ORDER BY generation DESC", (job,)).fetchone()
        except (ValueError, sqlite3.Error):
            raise Halt("마지막 완료 작업의 큐 기록을 읽을 수 없음")
        if unit != self.policy["unit"] or row is None or row[0] != "succeeded" or res is None or res[1] != "settled":
            raise Halt("마지막 완료 작업이 큐에서 정산 끝난 상태가 아님 — 이 명령으로 못 고침")
        kind = next((k for k, v in SHORT.items() if last["task"].startswith("c3s-%s-" % v)), None)
        if kind is None:
            raise Halt("작업 종류를 알 수 없음")
        from hq_core.glue import Run
        run = Run(last["task"], job, last["target"], last["sha"], "", 0, kind=kind)
        run.claim = (job, None, res[0])
        if self.fin.n == n and self.mem.n == n:       # 줄은 다 있고 머리만 뒤처짐
            pass
        else:
            self._report(run, only_missing=True)
        for name, st in (("finance", self.fin), ("memory", self.mem)):
            if self._head(name)[0] < st.n:
                self._write_head(name, st)
        after = {"finance": [self.fin.n, self._head("finance")[0]], "memory": [self.mem.n, self._head("memory")[0]]}
        if not (self.fin.n == self.mem.n == n and self._head("finance")[0] == self._head("memory")[0] == n):
            raise Halt("고친 뒤에도 개수가 안 맞음: %s — 사람이 확인" % after)
        self._recover_log("repair-reports", reason, before, after)
        return after

    def _recover_log(self, kind, reason, before, after):
        """Append-only: who (the OS user and sudo origin), when, why, what changed. Never rewritten."""
        _recover_append(self.p.ledger, kind, reason, before, after)

    RESUMABLE = {"restart": "restart", "clock jump": "clock", "clock drift": "clock"}   # 정지 종류 → --confirm 값

    def resume_restart(self, confirm, wait_s=15, reason=None):
        """A person, after a reboot or a clock step they know about: lift the 'restart' / 'clock jump' / 'clock drift'
        halt with the Hub's own signed resume (host owner key; it needs the clock stable for 5 s, re-bases queue time,
        blocks every running lease on the unknown cost and revokes approvals issued under the suspect clock).
        'restore' and 'anchor lost' (an older copy came back) are never lifted here: the parts have to match first.
        Who/when/why goes to recover.jsonl."""
        from hq_core.queue import CLOCK_STABLE_MS
        hub = self._open_hub()
        st = hub.clock_status()
        halted = st["halted"]
        if halted not in self.RESUMABLE or confirm != self.RESUMABLE[halted]:
            raise Halt("이 명령은 재부팅(restart)·시계 변경(clock jump/drift) 정지만 풂 — 지금 상태: %s%s" % (
                halted, "" if halted not in self.RESUMABLE else " (--confirm %s)" % self.RESUMABLE[halted]))
        if halted != "restart" and not (isinstance(reason, str) and 3 <= len(reason.strip()) <= 100):
            raise Halt("시계 변경 정지는 확인 내용(--reason 3~100자) 필요")
        deadline = time.monotonic() + wait_s
        while (st["stable_ms"] or 0) < CLOCK_STABLE_MS and time.monotonic() < deadline:
            time.sleep(1)
            st = hub.clock_status()
        n, args = _nonce(), {"request": "c3-resume-" + os.urandom(6).hex()}
        if not hub.admin(OWNER_ID, "resume_clock", args, n, self._sig(OWNER_ID, "resume_clock", args, n)):
            raise Halt("재개 안 됨(시계가 아직 안정되지 않음) — 잠시 뒤 다시")
        self._recover_log("resume-clock", reason or "재부팅 확인", {"halted": halted}, {"halted": hub.clock_status()["halted"]})
        return True

    # ---- open everything; first start sets up the control plane once ----
    def _exclusive(self):
        self._lockfd = _take_lock(self.p.queue)

    def open(self, exclusive=False):
        """A queue file that cannot be read as a queue (wrong schema, not a database, cut short) is a state a person has
        to look at: leave with Halt (exit 3, no auto restart), not with a traceback (exit 1, which systemd restarts).
        A busy or momentarily unreadable file (OperationalError) keeps its old path: restart and try again."""
        try:
            return self._open(exclusive)
        except sqlite3.OperationalError:
            raise
        except (ValueError, sqlite3.DatabaseError) as error:
            raise Halt("큐 파일을 큐로 읽을 수 없음(형식·손상 의심: %s) — 사람이 확인할 때까지 재시작 안 함" % str(error)[:80])

    def _open(self, exclusive=False):
        from hq_core.glue import Glue, RunnerTable
        if exclusive:
            self._exclusive()
        EMPTY = ("큐가 비어 있음(처음 설치이거나 자료를 증거로 옮긴 뒤) — 자동으로 새 큐를 만들지 않음. 복구 중이면 restore-set, "
                 "처음이거나 백업 없이 새로 시작하는 것이면 init --reason <사유> [--evidence <옮겨 둔 폴더>]")
        if not self.fresh_ok and not any(self.p.queue.glob("*.sqlite3")):
            raise Halt(EMPTY)                            # 큐 파일을 만들기 전에(빈 파일이 복원 자리를 막지 않게)
        self._open_hub()
        halted = self.hub.clock_status()["halted"]
        if halted is not None:
            raise Halt("큐가 스스로 멈춘 상태: %s" % halted)
        if not self.hub.db.execute("SELECT count(*) FROM principals").fetchone()[0]:
            if not self.fresh_ok:
                raise Halt(EMPTY)
            self._setup()
            self._carry_kill()
        elif not self.hub.links():                        # 초기 설정의 마지막 걸음(연결 계획)이 없음 = 설정 도중 멈춘 큐
            raise Halt("초기 설정이 끝나지 않은 큐(설정 도중 멈춤) — 이 자료를 증거 폴더로 옮긴 뒤 init 을 다시(지우지 않음)")
        if not self.hub.verify_audit():
            raise Halt("큐 감사 사슬 이상")
        ok, _, _, bad = ledger.verify(self.p.ledger) if self.p.ledger.exists() else (True, 0, None, 0)
        if not ok:
            raise Halt("그림자 원장 사슬이 %d번째 줄에서 깨짐" % bad)
        n = _nonce()
        args = {"label": "c3-run", "capacity": 1}
        self.worker = self.hub.register_worker(EXEC_ID, "c3-run", 1, n, self._sig(EXEC_ID, "worker", args, n))
        table = RunnerTable()
        for kind in self.policy["kinds"]:
            table.register(kind, self.policy["executor"])
        self.glue = Glue(self.hub, ShadowLedger(self.approval_id, self.until, self.policy), self.p.ledger, table,
                         now=lambda: datetime.datetime.now(datetime.timezone.utc))
        self.fin, self.mem = self._stores()
        for name, st in (("finance", self.fin), ("memory", self.mem)):
            if self._head(name) != (st.n, st.head):   # a crash between a store line and its head: a person looks first
                raise Halt("%s 머리 기록이 저장 끝과 다름(쓰기 도중 멈춤 의심) — 사람이 확인" % name)
        led = ledger.read(self.p.ledger) if self.p.ledger.exists() else []
        done = sum(1 for r in led if r.get("kind") == "실행" and r.get("state") == "COMPLETED")
        ended = len({(r.get("task"), r.get("attempt")) for r in led if r.get("kind") == "실행"
                     and r.get("state") in ("COMPLETED", "FAILED")})
        opened = len(ShadowLedger.open_attempts(led))
        # 큐에서 이미 시작된 작업(queued 가 아닌 것) 수: 완료 수 이상, 끝난+열린 시도 이하여야 함(시계 점프로 Hub 가 안 받은
        # 작업은 FAILED 줄만 있고 큐엔 queued 로 남으므로 '끝난 수'가 아니라 '완료 수'가 아래 한계).
        # 요청만 하고 죽어 queued 로 남은 고아 작업은 정상(다음 tick 이 새 작업을 만듦) — 거짓 정지 방지.
        started = self.hub.db.execute("SELECT count(*) FROM jobs WHERE state NOT IN ('queued','authorized')").fetchone()[0]
        if not (done <= started <= ended + opened) or self.fin.n != done or self.mem.n != done:
            raise Halt("원장(%d건)·큐(%d건)·저장(%d/%d줄) 개수가 서로 다름(일부만 되돌려졌거나 쓰기 도중 멈춤 의심) — 자동 재시작 안 함. 복구(어떤 단계도 파일을 지우지 않음): ① 서비스를 멈춤 ② 지금 원장·큐·저장·머리를 한 묶음으로 증거 폴더에 옮겨 보관(이동만, 복사·삭제 아님) ③ 같은 시점 백업 한 세트를 restore-set 으로 복원(한 부분만 되돌리기 금지) ④ 복원이 실패하면 그 자리에서 멈추고 화면만 보냄(증거 폴더를 지우지 않음). 백업이 없으면 증거로 보관한 채 새 실행으로 시작(사람이 확인)"
                       % (done, started, self.fin.n, self.mem.n))

    def _sig(self, who, op, args, nonce):
        from hq_core.policy import sign
        return sign(self.keys[who], op, args, nonce, self.hub.instance)

    def _admin(self, op, **args):
        n = _nonce()
        return self.hub.admin(OWNER_ID, op, args, n, self._sig(OWNER_ID, op, args, n))

    def _setup(self):
        from hq_core.connect import links_digest, plan_links
        pol = self.policy
        self.hub.bootstrap(OWNER_ID, "hq")
        self._admin("principal", id=REQ_ID, kind="ai", unit=pol["unit"])
        self._admin("principal", id=EXEC_ID, kind="service", unit="hq")
        self._admin("grant", principal=REQ_ID, unit=pol["unit"], action=pol["action"], max_cost=0)   # 비용 상한 0
        self._admin("policy", approval_actions=[], auto_limit=0)
        self._admin("task_kind", kind=TASK_KIND, capabilities=["arith"], deterministic_ok=True, base_calls=1)
        self._admin("resource", id=RESOURCE, kind="deterministic", provider="local", model=RESOURCE, capabilities=["arith"],
                    quality=5, max_risk=1, data_max=0, cost_per_call=0, window_ms=60_000, calls_per_window=100,
                    needs_approval=False, approved=True)
        self._admin("bind", principal=EXEC_ID, resource=RESOURCE, bound=True)
        self._admin("data_floor", unit=pol["unit"], action=pol["action"], sensitivity=0, risk=1)
        self._admin("link_plan", plan=plan_links([{"id": pol["unit"], "status": "active"}], self.hub.links()),
                    registry_version="c3-0:" + self.version, base=links_digest(self.hub.links()))

    # ---- signed stores with heads kept outside the store folder ----
    def _head(self, name):
        p = self.p.heads / (name + ".head")
        store = self.p.stores[name]
        if not p.exists():
            if store.exists() and store.stat().st_size:
                raise Halt("%s 저장은 있는데 머리 기록이 없음" % name)
            return 0, ledger.GENESIS
        try:
            n, h = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            raise Halt("%s 머리 기록 형식 오류" % name)
        return n, h

    def _write_head(self, name, store):
        p = self.p.heads / (name + ".head")
        tmp = p.with_name("." + p.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps([store.n, store.head]))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)

    def _evidence(self, ref):
        return _evidence_ok(self.hub.db, ref)

    def _stores(self):
        from hq_core.finance_store import SignedStore
        from hq_core.memory_store import MemoryStore
        chain = self.keys["chain"]
        try:
            fin = SignedStore(self.p.stores["finance"], self.hub.instance, {STORE_ID: self.keys[STORE_ID]}, approvers=(),
                              expected_head=self._head("finance"), chain_key=chain, strict=True)
            mem = MemoryStore(self.p.stores["memory"], self.hub.instance, {STORE_ID: self.keys[STORE_ID]}, approvers=(),
                              verify=self._evidence, expected_head=self._head("memory"), chain_key=chain, strict=True)
        except (ValueError, PermissionError) as error:
            raise Halt("서명 저장을 열 수 없음(변조·잘림 의심): %s" % error)
        return fin, mem

    # ---- one job ----
    def selfcheck(self):
        """1 = the queue audit chain, SQLite integrity, the shadow ledger chain, the restore anchor and both store heads
        are all as they should be; 0 otherwise (then G5 refuses success and the runner halts)."""
        ok = self.hub.verify_audit() and self.hub.db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        ok = ok and ledger.verify(self.p.ledger)[0] and self.hub.clock_status()["halted"] is None
        ok = ok and all(self._head(n) == (s.n, s.head) for n, s in (("finance", self.fin), ("memory", self.mem)))
        return 1 if ok else 0

    def jobs_done(self):
        return self.hub.db.execute("SELECT count(*) FROM jobs").fetchone()[0]

    def _approval_changed(self):
        try:
            return hashlib.sha256(self.p.approval.read_text(encoding="utf-8").encode("utf-8")).hexdigest() != self._approval_sha
        except (OSError, UnicodeDecodeError):
            return True

    def tick(self):
        if self.recovery:
            raise Halt("복구 전용 실행기는 작업을 돌리지 않음")
        if self._approval_changed():
            # The approval is the claim basis: a line that was taken away must stop the next job, and a renewed line put
            # in place early must be picked up instead of halting at the old expiry. No job is in flight here, so leave
            # with the retry code: the restart re-verifies the file from scratch (missing or invalid -> Halt, exit 3).
            raise Retry("승인 파일이 시작 때와 다름(갱신·철회) — 다시 시작해 지금 파일로 확인")
        from hq_core.glue import Run
        from hq_core.router import Router
        pol = self.policy
        why = self.glue.ledger.precheck(ledger.read(self.p.ledger) if self.p.ledger.exists() else [], self.today())
        if why:
            raise Halt(why)
        self.hub.heartbeat(self.worker)
        n = self.jobs_done() + 1
        kind = pol["kinds"][(n - 1) % len(pol["kinds"])]
        key, seed = "c3s-%s-%d" % (SHORT[kind], n), n % 1_000_000
        expect = 1 if kind == "queue_selfcheck" else replay(seed, pol["replay_days"])   # fixed before the run (G5)
        task = {"kind": TASK_KIND, "difficulty": 1, "risk": 1, "quality": 1, "sensitivity": 0}
        payload = {"value": seed}
        args = Router.route_args(key, payload, pol["unit"], pol["action"], task, 0, False)
        nn = _nonce()
        try:
            job, state = self.hub.request_model(key, payload, requester=REQ_ID, unit=pol["unit"], action=pol["action"],
                                                task=task, max_cost=0, nonce=nn, signature=self._sig(REQ_ID, "route", args, nn),
                                                allow_paid=False)
        except PermissionError as error:   # 긴급 정지·동결·권한 거부: 종료 3(재시작 금지), 사람이 풀 때까지 멈춤
            raise Halt("Hub 가 작업 요청을 거부함(%s) — 사람이 확인할 때까지 재시작 안 함" % error)
        if state != "authorized":
            raise Halt("그림자 작업이 자동 허가되지 않음(%s)" % state)
        digest = self.glue.full_digest(job)
        run = Run(key, job, "%s#%d" % (pol["unit"], job), digest[:40], digest, 0, kind=kind)

        def work(c):
            out = self.selfcheck() if kind == "queue_selfcheck" else replay(c[3], pol["replay_days"])
            return out, 0, 1

        self.glue.execute(run, pol["executor"], self.worker, work)
        if run.status != "EXECUTED":
            raise Halt("작업 %s 가 실행되지 않음: %s %s" % (key, run.status, run.why))
        self.glue.finish(run, expect, self._report)
        if run.status != "REPORTED":
            raise Halt("작업 %s 검증 실패: %s %s" % (key, run.status, run.why))
        self.out("C3-0 %s %s 완료 (승인 %s)" % (key, kind, self.approval_id))
        return run

    def _report(self, run, only_missing=False):
        """After G5: the Hub settlement goes to the finance store (unsigned, MAC) and one lesson to the lesson store
        (signed by the host's store key, never approved_by). Heads are written after each line."""
        from hq_core.finance import CONTRACT as FIN
        from hq_core.memory import CONTRACT as LESSON
        job, gen = run.claim[0], run.claim[2]
        s = self.hub.db.execute("SELECT actual,state FROM reservations WHERE job=? AND generation=?", (job, gen)).fetchone()
        now = int(time.time() * 1000)
        e = {"contract": FIN, "entry_id": "c3s-fin-%d-%d" % (job, gen), "unit": self.policy["unit"], "at": now,
             "category": "model_api", "amount": s["actual"], "source": "hub_settlement", "ref": "job:%d:%d" % (job, gen),
             "corrects": None, "approved_by": None, "note": "C3-0 그림자(합성)"}
        if not (only_missing and self.fin.n >= self._done_count()):
            if self.fin.add(e) != "stored":
                raise Halt("장부 저장 거부")
        self._write_head("finance", self.fin)
        lesson = {"contract": LESSON, "lesson_id": "c3s-%d" % job, "unit": self.policy["unit"], "scope": "unit", "at": now,
                  "claim": "그림자 작업 %s 의 결과가 미리 계산한 값과 같았다(합성, 외부 효과 없음)" % run.kind,
                  "evidence": ["job:%d:%d" % (job, gen)], "source": "verified_test", "expires_at": now + 30 * DAY_MS,
                  "supersedes": None, "retracts": None, "approved_by": None}
        entry = {"op": "add", "author": STORE_ID, "lesson": lesson}
        n = _nonce()
        from hq_core.policy import sign
        if not (only_missing and self.mem.n >= self._done_count()):
            if self.mem.add(entry, nonce=n, sig=sign(self.keys[STORE_ID], self.mem.op, entry, n, self.hub.instance)) != "stored":
                raise Halt("교훈 저장 거부")
        self._write_head("memory", self.mem)

    def _done_count(self):
        rows = ledger.read(self.p.ledger) if self.p.ledger.exists() else []
        return sum(1 for r in rows if r.get("kind") == "실행" and r.get("state") == "COMPLETED")

    def close(self):
        if self.hub is not None:
            self.hub.close()
        fd, self._lockfd = getattr(self, "_lockfd", None), None
        if fd is not None:
            os.close(fd)


HEARTBEAT_S = 10   # one third of the Hub's worker TTL (30 s): two late beats in a row are still tolerated


def _beat(runner):
    # An expired worker cannot be renewed (the Hub refuses it). Never re-register it silently:
    # that would weaken the single-executor guard. Stop and let a person restart the unit.
    if not runner.hub.heartbeat(runner.worker):
        # _beat runs only between jobs (a tick is one synchronous call), so nothing was in flight: leave with the
        # retry code. The process never re-registers itself; a restart does, after every start-up check.
        try:                                   # 기록은 최선(디스크 가득이어도 종료 코드는 그대로 나가야 함)
            runner._recover_log("worker-expired", "작업자 신호 만료(작업 사이) — 재시작 시도", {}, {})
        except (AttributeError, OSError):
            pass
        raise Retry("작업자 신호가 만료됨(Hub 가 갱신을 거부, 작업 사이) — 이 프로세스는 다시 등록하지 않고 종료(코드 4), 재시작이 새로 등록")
    # The Hub renews the signal even after a wall-clock step; only the clock guard knows. Looking at it here stops the
    # shadow at the next beat (<=10 s) instead of at the next job (up to one interval). A halt leaves with Halt, not Retry:
    # a restart does not lift it, resume-clock does.
    halted = runner.hub.clock_status()["halted"]
    if halted:
        raise Halt("시계 정지 감지(작업 사이 신호 확인): %s — resume-clock 로 사람이 풂" % (halted,))


def _serve(runner, interval, stop):
    runner.tick()
    while not stop():
        end = time.monotonic() + interval
        _beat(runner)   # right after the tick: a long tick must not eat the first beat's slack
        while time.monotonic() < end and not stop():
            time.sleep(min(HEARTBEAT_S, max(0.0, end - time.monotonic())))
            if not stop():
                _beat(runner)
        if not stop():
            runner.tick()


# ---------------- a consistent backup SET: queue + ledger + stores + heads (+ anchor, recover log, /etc copies) ----------------
SET_FILES = ("ledger/ledger.jsonl", "ledger/recover.jsonl", "stores/finance.jsonl", "stores/memory.jsonl")


def _set_members(root):
    """(relative path, absolute path) of every file that must travel together; the queue DB is copied by the sqlite API."""
    r = Path(root)
    base, heads = Path(c3_facts.BASE), Path(c3_facts.HEADS)
    out = [(str(base / f).lstrip("/"), r / str(base / f).lstrip("/")) for f in SET_FILES]
    out += [(str(heads / h).lstrip("/"), r / str(heads / h).lstrip("/")) for h in ("finance.head", "memory.head", "queue.anchor")]
    return out


def backup_set(root, out, key_owner_uid=0, require_keys=False):
    """One consistent set (service stopped: the run lock must be free). Refuses an existing target. Writes a manifest of
    sha256 + counts and re-reads the copy as a runner would before saying done: counts must agree AND the chains must
    verify (_set_verify: ledger chain, queue quick_check + audit chain, signed stores when the keys are readable).
    A set open() would refuse is never left behind as a good backup. `require_keys` (the CLI sets it): no keys = no backup."""
    out = Path(out)
    if out.exists():
        raise Halt("백업 폴더가 이미 있음(덮어쓰지 않음): %s" % out)
    qdir = Paths(root).queue
    keys = _set_keys(root, key_owner_uid, require_keys)  # 잠금·폴더를 만들기 전에: 다른 계정(root)으로 돌리면 여기서 끝남
    lockfd = _take_lock(qdir)                           # 돌고 있는 실행기가 있으면 거절(서비스 멈춘 뒤)
    try:
        out.mkdir(parents=True, mode=0o700)
        manifest = {}
        for rel, src in _set_members(root):
            if src.exists():
                dst = out / rel
                dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copy2(src, dst)
                os.chmod(dst, 0o600)
                manifest[rel] = hashlib.sha256(dst.read_bytes()).hexdigest()
        qsrc = next(iter(sorted(qdir.glob("*.sqlite3"))), None)
        if qsrc is None:
            raise Halt("큐 파일 없음")
        qrel = str(qsrc.relative_to(root)).lstrip("/") if str(root) != "/" else str(qsrc).lstrip("/")
        dst = out / qrel
        dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        a, b = sqlite3.connect(str(qsrc)), sqlite3.connect(str(dst))
        try:
            a.backup(b)
        finally:
            b.close(); a.close()
        os.chmod(dst, 0o600)
        manifest[qrel] = hashlib.sha256(dst.read_bytes()).hexdigest()
        (out / "MANIFEST.json").write_text(json.dumps(manifest, sort_keys=True, indent=1), encoding="utf-8")
        # the copy must itself be a consistent set: count it like open() does (no keys needed for counting)
        counts = _set_counts(out)
        if not counts["ok"]:
            raise Halt("백업본의 개수가 서로 안 맞음(%s) — 백업 실패, 쓰지 않음" % counts)
        (out / "COUNTS.json").write_text(json.dumps(counts, sort_keys=True), encoding="utf-8")
        verify = _set_verify(out, keys)
        # 시점·해시·크기 기록: 세트 해시(= 목록 전체의 sha256)를 사람이 서명 기록에 옮겨 적을 수 있게 화면에도 찍는다
        meta = {"created_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "files": {rel: {"sha256": d, "size": (out / rel).stat().st_size} for rel, d in sorted(manifest.items())},
                "set_sha256": _set_sha(manifest), "counts": counts, "verify": verify}
        (out / "META.json").write_text(json.dumps(meta, sort_keys=True, indent=1), encoding="utf-8")
        counts = dict(counts, set_sha256=meta["set_sha256"], created_at=meta["created_at"], files=len(manifest), verify=verify)
        return counts
    except BaseException:
        # 반쯤 된 백업도 지우지 않고 이름만 바꿔 남긴다(쓸 수 없는 표시). 운영 자료는 안 건드림.
        try:
            out.rename(out.with_name(out.name + ".FAILED-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")))
        except OSError:
            pass
        raise
    finally:
        os.close(lockfd)


def _set_sha(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("utf-8")).hexdigest()


def _set_counts(root):
    p = Paths(root)
    rows = ledger.read(p.ledger) if p.ledger.exists() else []
    done = sum(1 for r in rows if r.get("kind") == "실행" and r.get("state") == "COMPLETED")
    ended = len({(r.get("task"), r.get("attempt")) for r in rows if r.get("kind") == "실행" and r.get("state") in ("COMPLETED", "FAILED")})
    opened = len(ShadowLedger.open_attempts(rows))
    q = next(iter(sorted(p.queue.glob("*.sqlite3"))), None)
    started = 0
    if q is not None:
        # immutable: 세는 동안 -wal/-shm 을 만들지 않는다(백업 폴더가 백업 뒤에 바뀌지 않고, 쓰기 금지된 백업도 읽힘).
        # 세는 대상은 늘 멈춘 세트다(백업본, 또는 잠금을 쥔 채 방금 놓은 복원본).
        c = sqlite3.connect("file:%s?mode=ro&immutable=1" % q, uri=True)
        try:
            started = c.execute("SELECT count(*) FROM jobs WHERE state NOT IN ('queued','authorized')").fetchone()[0]
        finally:
            c.close()
    lines = {n: (len(f.read_text(encoding="utf-8").splitlines()) if f.exists() else 0) for n, f in p.stores.items()}
    heads = {}
    for n in p.stores:
        hp = p.heads / (n + ".head")
        heads[n] = json.loads(hp.read_text(encoding="utf-8"))[0] if hp.exists() else 0
    ok = done <= started <= ended + opened and all(lines[n] == done == heads[n] for n in p.stores)
    return {"ok": ok, "completed": done, "jobs_started": started, "ended": ended, "open": opened, "store_lines": lines, "heads": heads}


def _set_verify(setroot, keys=None):
    """What open() would refuse, found at backup/restore time instead of at the next start. Read-only on `setroot`
    (the queue copy is opened immutable, so not even a -wal/-shm appears beside it):
    the ledger hash chain, SQLite quick_check, the queue audit chain (same code as the Hub: Controller.verify_audit) and,
    when the runner keys are given, both signed stores opened strict against their heads (chain MAC + every signature +
    lesson evidence). Without keys the stores are NOT checked and the result says so — never reported as verified."""
    import types
    from hq_core.policy import Controller
    p = Paths(setroot)
    ok, _, _, bad = ledger.verify(p.ledger) if p.ledger.exists() else (True, 0, None, 0)
    if not ok:
        raise Halt("세트의 원장 사슬이 %d번째 줄에서 깨짐" % bad)
    q = next(iter(sorted(p.queue.glob("*.sqlite3"))), None)
    if q is None:
        raise Halt("세트에 큐 파일 없음")
    level = {"ledger_chain": "ok", "queue_quick_check": "ok", "queue_audit_chain": "ok", "stores": "NOT_CHECKED(키 없음)"}
    try:
        c = sqlite3.connect("file:%s?mode=ro&immutable=1" % q, uri=True)
    except sqlite3.Error as error:
        raise Halt("세트의 큐 파일을 열 수 없음: %s" % type(error).__name__)
    try:
        c.row_factory = sqlite3.Row
        try:
            if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise Halt("세트의 큐 파일 무결성 검사 실패")
            if not Controller.verify_audit(types.SimpleNamespace(db=c)):
                raise Halt("세트의 큐 감사 사슬 이상")
            instance = c.execute("SELECT instance FROM control_state WHERE id=1").fetchone()[0]
        except (sqlite3.Error, TypeError, KeyError, IndexError) as error:
            raise Halt("세트의 큐 파일을 읽을 수 없음(형식·손상 의심): %s" % type(error).__name__)
        if keys is not None:
            from hq_core.finance_store import SignedStore
            from hq_core.memory_store import MemoryStore
            heads = {}
            for n in p.stores:
                hp = p.heads / (n + ".head")
                try:
                    heads[n] = tuple(json.loads(hp.read_text(encoding="utf-8"))) if hp.exists() else (0, ledger.GENESIS)
                except (OSError, ValueError, TypeError):
                    raise Halt("세트의 %s 머리 기록 형식 오류" % n)
            try:
                SignedStore(p.stores["finance"], instance, {STORE_ID: keys[STORE_ID]}, approvers=(),
                            expected_head=heads["finance"], chain_key=keys["chain"], strict=True)
                MemoryStore(p.stores["memory"], instance, {STORE_ID: keys[STORE_ID]}, approvers=(),
                            verify=lambda ref: _evidence_ok(c, ref), expected_head=heads["memory"],
                            chain_key=keys["chain"], strict=True)
            except (ValueError, PermissionError) as error:
                raise Halt("세트의 서명 저장을 열 수 없음(변조·잘림 의심): %s" % error)
            level["stores"] = "ok(strict)"
    finally:
        c.close()
    return level


def _set_keys(root, key_owner_uid, require):
    """The runner keys, to check the signed stores. `require` (the CLI sets it): a key file that exists but cannot be used
    by this account (run as root or as someone else) refuses the whole command before anything is created. No key file at
    all (a bare folder in a drill) means the stores are not checked, and the result and the records say NOT_CHECKED."""
    kp = Paths(root).keys
    try:
        return load_keys(kp, key_owner_uid)
    except Halt:
        if require and os.path.lexists(kp):
            raise Halt("실행기 키가 있는데 이 계정으로는 읽을 수 없음(저장 서명 검증 불가) — sudo -u hq-c3-run 으로 실행")
        return None


def restore_set(root, src, reason=None, expect_sha=None, evidence=None, key_owner_uid=0, require_keys=False,
                accept_rewind=False):
    """Into EMPTY places only (a person has moved the live set aside as evidence first — nothing is deleted here).
    Order: verify hashes (+ the set hash in META.json when present) and counts of the backup itself -> stage every file beside
    its target under a temporary name and re-verify -> rename each into place. If any step fails (a rename, the re-count) the
    files already moved are renamed back to '*.restore-failed-<UTC>' (kept, never deleted) and the places are empty again, so
    a half-restored set never exists under the live names. A set from another boot may come up halted 'restart': that is
    lifted with resume-clock, as after any reboot.
    Checks the chains like backup-set before touching anything. From the first write to the end it holds the run lock (a
    runner that starts meanwhile leaves with exit 3 instead of creating a fresh queue under the restore) and looks at each
    name again right before putting a file there, so a file that appeared meanwhile is not overwritten. Writes
    who/when/why/which set to recover.jsonl. `expect_sha` = the set hash a person wrote down at backup time.
    `evidence` = where the live set was moved: a backup that is behind it (jobs the evidence shows COMPLETED would run
    again under the same names) is refused unless `accept_rewind`."""
    src, r = Path(src), Path(root)
    keys = _set_keys(root, key_owner_uid, require_keys)  # 무엇이든 만들기 전에(다른 계정으로 돌리면 아무것도 안 남김)
    return _restore_set(r, src, reason, expect_sha, evidence, keys, accept_rewind)


def _completed(path):
    try:
        return [x.get("task") for x in ledger.read(Path(path)) if x.get("kind") == "실행" and x.get("state") == "COMPLETED"]
    except (OSError, ValueError):
        return None


def _evidence_gap(evidence, src):
    """Jobs the moved-aside live ledger shows COMPLETED that the backup does not have (they would run again)."""
    if evidence is None:
        return {"evidence": "NOT_GIVEN"}
    e = Path(evidence)
    cand = [Paths(e).ledger, e / "ledger" / "ledger.jsonl", e / "ledger.jsonl"] if e.is_dir() else [e]
    f = next((c for c in cand if c.is_file()), None)
    have, back = (_completed(f) if f is not None else None), _completed(Paths(src).ledger) or []
    if have is None:              # 경로를 잘못 적은 채 대조 없이 지나가지 않게
        raise Halt("증거 폴더에서 원장(ledger.jsonl)을 찾을 수 없음: %s — 옮겨 둔 원장 파일이나 그 폴더를 적음" % evidence)
    in_back, in_have = set(back), set(have)
    behind = [k for k in have if k not in in_back]
    return {"evidence": str(evidence), "evidence_completed": len(have), "backup_completed": len(back),
            "behind": len(behind), "behind_first": behind[:20], "not_in_evidence": len([k for k in back if k not in in_have])}


def _restore_set(r, src, reason, expect_sha, evidence, keys, accept_rewind):
    root = r
    try:
        manifest = json.loads((src / "MANIFEST.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Halt("백업 목록(MANIFEST.json)을 읽을 수 없음")
    for rel, digest in manifest.items():
        f = src / rel
        if not f.is_file() or hashlib.sha256(f.read_bytes()).hexdigest() != digest:
            raise Halt("백업 파일이 목록과 다름(변조·손상): %s" % rel)
    try:
        meta = json.loads((src / "META.json").read_text(encoding="utf-8"))
    except OSError:
        meta = None                                    # 12-28 이전 형식(META 없음)은 목록 해시만으로 복원
    except ValueError:
        raise Halt("백업 기록(META.json) 형식 오류")
    if meta is not None and meta.get("set_sha256") != _set_sha(manifest):
        raise Halt("백업 세트 해시가 기록과 다름(목록 변조 의심)")
    if expect_sha is not None and (meta is None or meta.get("set_sha256") != expect_sha):
        raise Halt("세트 해시가 적어 둔 값과 다름(다른 시점의 세트일 수 있음) — 복원하지 않음")
    pre = _set_counts(src)
    if not pre["ok"]:
        raise Halt("백업 자체의 개수가 서로 안 맞음(%s) — 복원하지 않음" % pre)
    level = _set_verify(src, keys)
    gap = _evidence_gap(evidence, src)
    stop_old = "NOT_GIVEN" if evidence is None else _stop_state(evidence)
    stop_new = _stop_state(src)
    carry = _must_carry(stop_old, stop_new)             # 옮겨 둔 세트의 킬스위치는 복원으로 풀리지 않는다
    if gap.get("behind") and not accept_rewind:
        raise Halt("백업이 증거로 옮긴 세트보다 %d건 뒤처짐(같은 시점 세트가 아님: %s … 가 같은 이름으로 다시 실행됨) — 복원하지 않음. "
                   "같은 시점 백업을 쓰거나, 되감기를 알고 하는 것이면 --accept-rewind 와 사유" % (gap["behind"], ", ".join(gap["behind_first"][:3])))
    for rel in manifest:
        if (r / rel).exists():
            raise Halt("복원할 자리가 비어 있지 않음(덮어쓰지 않음): %s — 지금 자료를 증거 폴더로 옮긴 뒤" % rel)
    p = Paths(root)
    if p.queue.exists() and any(p.queue.glob("*.sqlite3*")):
        raise Halt("큐 폴더가 비어 있지 않음(덮어쓰지 않음)")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    staged = []                                        # (임시 이름, 최종 이름)
    moved = []
    # 여기까지는 읽기만 했다(거절되면 폴더·잠금 파일도 안 남음). 여기부터 쓰므로 실행 잠금을 쥔다.
    made_dir = not p.queue.exists()
    p.queue.mkdir(parents=True, exist_ok=True, mode=0o700)
    made_lock = not (p.queue / "runner.lock").exists()
    try:
        lockfd = _take_lock(p.queue)
    except Halt:
        if made_dir:
            try:
                p.queue.rmdir()                        # 방금 만든 빈 폴더만
            except OSError:
                pass
        raise
    done = False
    try:
        for rel in manifest:                           # 잠금을 쥔 뒤 다시: 그 사이 실행기가 떠서 만든 것이 없는지
            if (r / rel).exists():
                raise Halt("복원할 자리가 비어 있지 않음(덮어쓰지 않음): %s — 지금 자료를 증거 폴더로 옮긴 뒤" % rel)
        if any(p.queue.glob("*.sqlite3*")):
            raise Halt("큐 폴더가 비어 있지 않음(덮어쓰지 않음)")
        for rel in sorted(manifest):
            dst = r / rel
            dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = dst.with_name(dst.name + ".restoring-" + stamp)
            shutil.copy2(src / rel, tmp)
            os.chmod(tmp, 0o600)
            fd = os.open(str(tmp), os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            if hashlib.sha256(tmp.read_bytes()).hexdigest() != manifest[rel]:
                raise Halt("복사 직후 해시가 다름: %s" % rel)
            staged.append((tmp, dst))
        if carry:                                      # 이름을 살리기 전에: 도중에 끊겨도 표식이 먼저 남는다
            _write_carry(p.heads, evidence, stop_old)
        for tmp, dst in staged:
            if os.path.lexists(dst):                   # 잠금을 안 쥐는 옛 실행기가 그 사이 만든 파일: 덮어쓰지 않음
                raise Halt("복원 도중 그 자리에 새 파일이 생김(다른 실행기가 떴는지 확인) — 덮어쓰지 않음: %s" % dst.name)
            os.rename(tmp, dst)                        # 같은 폴더 안 이름 바꾸기 = 원자적
            moved.append(dst)
        counts = _set_counts(root)
        if not counts["ok"]:
            raise Halt("복원 뒤 개수가 서로 안 맞음(%s) — 시작하지 말고 확인" % counts)
        after = {"set_sha256": _set_sha(manifest), "created_at": (meta or {}).get("created_at"), "meta": meta is not None,
                 "expect_sha": "matched" if expect_sha is not None else "NOT_GIVEN", "verify": level,
                 "completed": counts["completed"], "jobs_started": counts["jobs_started"], "open": counts["open"],
                 "stop": {"evidence": stop_old, "backup": stop_new, "kill_carried": carry}}
        _recover_append(p.ledger, "restore-set", reason or "(사유 미기재)", gap, after)
        done = True
        return dict(counts, verify=level, evidence=gap, kill_carried=carry)
    except BaseException:
        for dst in reversed(moved):                    # 살린 이름에서 내림 — 지우지 않고 이름만 바꿈
            try:
                os.rename(dst, dst.with_name(dst.name + ".restore-failed-" + stamp))
            except OSError:
                pass
        raise
    finally:
        if not done and made_lock:                     # 실패한 복원이 방금 만든 빈 잠금 파일은 남기지 않음(자리 = 전과 같음)
            try:
                os.unlink(p.queue / "runner.lock")
            except OSError:
                pass
        os.close(lockfd)


def _disk_full(error):
    """Out of space (ENOSPC/EDQUOT, SQLite 'database or disk is full') or a failed disk write under it ('disk I/O error').
    Restarting cannot help until a person frees space, so the CLI leaves with Halt (3) and says what to do, instead of a
    traceback (1) that systemd restarts into the same full disk."""
    import errno
    if isinstance(error, OSError) and error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        return True
    return isinstance(error, sqlite3.OperationalError) and ("is full" in str(error) or "disk I/O error" in str(error))


DISK_FULL = ("디스크에 쓸 수 없음(가득 참 의심: %s) — 자동 재시작 안 함. 자리를 비운 뒤 다시 시작하면 실행기가 스스로 대조함"
             "(열린 시도는 settle, 저장 한 줄 차이는 repair-reports, 그 밖은 화면 안내대로). 파일을 지워서 맞추지 않음")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="c3_runner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("backup-set", "restore-set"):
        sp = sub.add_parser(name)
        sp.add_argument("--root", default="/")
        sp.add_argument("--dir", required=True, help="백업 폴더(backup-set: 새로 만듦 / restore-set: 읽음)")
        if name == "restore-set":
            sp.add_argument("--reason", default=None, help="왜 복원하는지(recover.jsonl 에 남음. 꼭 적기를 권함)")
            sp.add_argument("--expect-sha", default=None, help="백업 때 적어 둔 세트 해시(set_sha256)")
            sp.add_argument("--evidence", default=None, help="지금 자료를 옮겨 둔 증거 폴더(백업이 뒤처졌는지 대조)")
            sp.add_argument("--accept-rewind", action="store_true", help="백업이 증거보다 뒤처진 것을 알고 복원")
    sp = sub.add_parser("init")
    sp.add_argument("--root", default="/")
    sp.add_argument("--reason", required=True, help="왜 새 큐를 만드는지(recover.jsonl 에 남음)")
    sp.add_argument("--evidence", default=None, help="지금까지의 자료를 옮겨 둔 증거 폴더(킬스위치가 걸려 있었으면 이어받음). 처음 설치면 생략")
    k = sub.add_parser("keygen")
    k.add_argument("--out", required=True)
    sub.add_parser("version")
    for name in ("check", "run", "once", "resume-clock", "settle", "repair-reports"):
        sp = sub.add_parser(name)
        sp.add_argument("--root", default="/")
        if name == "resume-clock":
            sp.add_argument("--confirm", required=True, help="restart(재부팅 정지) 또는 clock(시계 변경 정지)")
            sp.add_argument("--reason", default=None, help="clock 일 때 필수: 무엇을 확인했는지")
        if name == "settle":
            sp.add_argument("--attempt", required=True)
            sp.add_argument("--reason", required=True)
        if name == "repair-reports":
            sp.add_argument("--reason", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "keygen":
        keygen(a.out)
        print("키 파일 만듦(값은 표시 안 함): %s" % a.out)
        return 0
    if a.cmd == "version":
        print(policy_version())
        return 0
    if a.cmd in ("backup-set", "restore-set"):
        try:
            if a.cmd == "backup-set":
                c = backup_set(a.root, a.dir, require_keys=True)
            else:
                c = restore_set(a.root, a.dir, reason=a.reason, expect_sha=a.expect_sha, evidence=a.evidence,
                                require_keys=True, accept_rewind=a.accept_rewind)
        except Halt as why:
            print("C3-0 멈춤: %s" % why, file=sys.stderr)
            return HALT
        except (OSError, sqlite3.OperationalError) as error:
            if not _disk_full(error):
                raise
            print("C3-0 멈춤: " + DISK_FULL % type(error).__name__, file=sys.stderr)
            return HALT
        print("%s 완료: %s" % (a.cmd, c))
        return 0
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    runner = None
    try:
        runner = ShadowRunner(a.root, recovery=a.cmd in ("settle", "resume-clock", "repair-reports"))
        runner.fresh_ok = False                          # 새 큐는 init 로만
        if a.cmd == "check":
            print("점검 정상: 승인 %s(~%s) · 정책 %s" % (runner.approval_id, runner.until, runner.version))
            return 0
        if a.cmd in ("settle", "repair-reports", "resume-clock"):
            # 복구 명령도 실행 잠금을 쥔다: 도는 실행기·백업·다른 복구 명령과 겹치면 여기서 거절(종료 3).
            # (겹치면 완료된 작업이 FAILED 로 닫히거나, 실행기·복구 명령이 안 잡힌 오류로 나감 — F04-E)
            runner._exclusive()
        if a.cmd == "settle":
            print("닫음(FAILED, 다시 안 돌림): %s" % runner.settle(a.attempt, a.reason))
            return 0
        if a.cmd == "repair-reports":
            print("저장 줄·머리 마무리(원장은 안 건드림): %s" % runner.repair_reports(a.reason))
            return 0
        if a.cmd == "resume-clock":
            runner.resume_restart(a.confirm, reason=a.reason)
            print("정지 풂 — 열린 시도가 있으면 settle, 없으면 systemctl start hq-c3-runner")
            return 0
        if a.cmd == "init":
            c = runner.init(a.reason, a.evidence)
            print("새 큐를 만듦(기록 남김)%s — systemctl start hq-c3-runner" % (
                ". 옮겨 둔 세트의 킬스위치를 이어받음: 서명 해제 전에는 일이 나가지 않음" if c["kill_carried"] else ""))
            return 0
        runner.open(exclusive=True)
        if a.cmd == "once":
            runner.tick()
        else:
            _serve(runner, runner.policy["interval_s"], lambda: bool(stop))
        return 0
    except Retry as why:
        print("C3-0 재시작 필요(자동 재시도 가능): %s" % why, file=sys.stderr)
        return RETRY
    except Halt as why:
        print("C3-0 멈춤: %s" % why, file=sys.stderr)
        return HALT
    except (OSError, sqlite3.OperationalError) as error:
        if not _disk_full(error):
            raise
        print("C3-0 멈춤: " + DISK_FULL % type(error).__name__, file=sys.stderr)
        return HALT
    finally:
        if runner is not None:
            try:
                runner.close()
            except (OSError, sqlite3.OperationalError) as error:     # 가득 찬 디스크에서는 닫기(정리 쓰기)도 실패할 수 있음
                if not _disk_full(error):
                    raise


if __name__ == "__main__":
    sys.exit(main())
