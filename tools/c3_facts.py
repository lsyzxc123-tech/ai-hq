"""C3 진입 관문의 '운영 사실' 수집·판정 (Claude, 2026-12-17). 서버 연결·운영 연결 없음 — 도구만.

tools/c2_host.py 의 C3 진입 종류(sidefx·single·migrate·sign·store)는 통제 시험을 호스트에서 돌린 뒤, 시험으로는
못 보이는 운영 사실 1개를 NOT_RUN 으로 남긴다. 이 파일은 그 사실을 무엇으로 증명하는지 결과를 보기 전에 고정한다.

  collect  운영 서비스 계정으로 읽기만 해서 사실 파일(JSON)을 만든다. SQLite 는 mode=ro, 비밀값(키 파일)은 열지 않는다.
  evaluate 사실 파일을 같은 커밋·같은 부팅·1시간 안·파일 주인 = 서비스 계정 조건으로 받아 세 사실을 PASS/FAIL/NOT_RUN 으로 판정한다
           (c2_host 의 종류가 --facts 로 부름).

판정 기준 (docs/C3_ENTRY_RUNBOOK.md 2절과 같음. 결과를 보고 바꾸지 않는다):
  glue_in_operation (G-1B-SIDEFX·G-P4-SINGLE)
    R1 실행기 유닛 파일 = 이 커밋의 deploy/a1/hq-c3-runner.service, systemd 가 그 파일을 그대로 씀(덮어쓰기 drop-in 없음)
       (템플릿이 없으면 NOT_RUN)
    R2 유닛이 돌고 있음(active/running, MainPID>0, User = 실행기 전용 계정 hq-c3-run)
    R3 큐 폴더·원장 파일 주인 = hq-c3-run, 그룹·기타 권한 없음(다른 계정 프로세스가 같은 DB 를 못 엶 = G8 갭을 호스트에서 닫음.
       경보 유닛은 hq-c3 로 따로 돈다 — 대표 결정 4, 12-17)
    R4 주인 표(/etc/hq-c3/owners.json): root 소유·그룹/기타 쓰기 없음, 작업 종류마다 실행기 하나, 전부 'a1'
    R5 큐의 모든 claim(events.state='running')마다 같은 지문(authorizations.digest 앞 40자)의 원장 RUNNING 줄이 하나씩
       (n번째 claim ↔ n번째 줄, 재시도도 자기 줄) claim 시각 이전에 있음(G1·G2) · 위반 0 · claim 3회 이상 · 원장 사슬 정상
  disk_alarm (G-P2-MIGRATE)
    A1 deploy/a1/hq-c3-disk.service·.timer·hq-c3-disk-drill.service 와 설치본이 같고 drop-in 없음
    A2 타이머 enabled·active, 마지막 발화(busctl 로 읽은 LastTriggerUSec 원값)가 수집 시각 2시간 안(예약 주기 1시간)
    A3 서비스 마지막 결과 success
    A4 경보 기록(alerts/disk.log)에 훈련 경보 줄('< 기준 99999999MB', 훈련 유닛만 쓰는 기준)이 있음 — 채팅 전달은 G-P8-ALERT(따로)
  store_in_operation (G-P6-SIGN·G-P7-STORE)
    S1 R1·R2 가 PASS(저장을 실제로 쓰는 운영 실행기가 있어야 함)
    S2 저장 파일 2개(stores/finance.jsonl·memory.jsonl): 주인 = 서비스 계정, 그룹·기타 쓰기 없음, 1줄 이상
    S3 줄마다 seq 연속·prev 연결·hash 재계산 일치·mac 있음(strict 저장), 서명이 필요한 줄(memory 전부·finance 의
       approved_by 줄)과 nonce 가 있는 줄은 nonce·sig 있음
    S4 머리 기록(/var/lib/hq-c3-heads/<이름>.head = [줄 수, 마지막 hash])이 파일 끝과 같음(잘린 꼬리 탐지)
  MAC·서명 자체의 검증은 키가 필요해 여기서 하지 않는다(키를 읽지 않음). 그 약속은 같은 종류의 store_host_probe 가
  이 호스트에서 실측한다.

경로는 아래 상수로 고정(입력으로 받지 않음 → 고칠 수 있는 자리 하나 줄임). 시험은 --root 로 가짜 뿌리를 준다.
"""
import argparse
import calendar
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TOOL = "c3_facts"
VERSION = 1
SERVICE_USER = "hq-c3-run"   # 실행기·수집 계정 (대표 결정 4, 12-17). 경보 유닛은 따로 hq-c3
EXECUTOR = "a1"
UNITS_DIR = "etc/systemd/system"
RUNNER = "hq-c3-runner.service"
DISK = ("hq-c3-disk.service", "hq-c3-disk.timer", "hq-c3-disk-drill.service")
BASE = "var/lib/hq-c3"
QUEUE_DIR = BASE + "/queue"
QUEUE_FILE = "synthetic-queue.sqlite3"   # hq_core/queue.py 가 쓰는 파일 이름
LEDGER = BASE + "/ledger/ledger.jsonl"   # 잠금·임시 파일이 같은 폴더에 생기므로 실행기 전용 폴더 안
SPOOL = BASE + "/alerts/disk.log"
STORES = ("finance", "memory")
HEADS = "var/lib/hq-c3-heads"
OWNERS = "etc/hq-c3/owners.json"
APPROVAL = "etc/hq-c3/shadow-approval.json"   # 그림자 제한 승인 한 줄 (tools/c3_runner.py 가 검증, 여기선 안 읽음)
KEYS = "etc/hq-c3-run/keys.json"              # 서버 안 키 (여기선 절대 안 읽음)
MIN_CLAIMS = 3
MAX_AGE_S = 3600          # 사실 파일은 1시간 안에 만든 것만
TIMER_MAX_AGE_S = 7200    # 예약 주기 1시간의 2배
DRILL_MARK = re.compile(r"디스크 여유 \d+MB < 기준 99999999MB")  # 훈련 유닛(deploy/a1/hq-c3-disk-drill.service)이 일부러 넘긴 기준 줄만
SHOW = {"runner": ("ActiveState", "SubState", "MainPID", "User", "UnitFileState", "FragmentPath", "DropInPaths"),
        "timer": ("ActiveState", "UnitFileState", "FragmentPath", "DropInPaths"),
        "service": ("Result", "ExecMainStatus", "UnitFileState", "FragmentPath", "DropInPaths")}


def norm_sha(raw):
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def tool_sha():
    return norm_sha(Path(__file__).read_bytes())


def _git_head():
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _systemctl_show(unit, props):
    """{prop: value} from `systemctl show` (read only). Missing systemd = {}."""
    try:
        out = subprocess.run(["systemctl", "show", unit, "--property=" + ",".join(props)], capture_output=True,
                             text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return {}
    if out.returncode != 0:
        return {}
    return dict(line.split("=", 1) for line in out.stdout.splitlines() if "=" in line)


def _bus_path(unit):
    """systemd D-Bus object path of a unit: every byte outside [A-Za-z0-9] becomes _xx (sd_bus_path_encode)."""
    return "/org/freedesktop/systemd1/unit/" + "".join(
        c if c.isascii() and c.isalnum() else "".join("_%02x" % b for b in c.encode()) for c in unit)


def _last_trigger_us(unit):
    """Raw LastTriggerUSec (µs since the epoch, 0 = never) via busctl: `systemctl show` prints this property
    as a local date on systemd < 259 whatever --timestamp says, so it is read from the bus. None = unknown."""
    try:
        out = subprocess.run(["busctl", "get-property", "org.freedesktop.systemd1", _bus_path(unit),
                              "org.freedesktop.systemd1.Timer", "LastTriggerUSec"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.fullmatch(r"t (\d+)\s*", out.stdout) if out.returncode == 0 else None
    return int(m.group(1)) if m else None


def _boot():
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip() or None
    except OSError:
        return None


def _uptime_us():
    try:
        return int(float(Path("/proc/uptime").read_text().split()[0]) * 1_000_000)
    except (OSError, ValueError, IndexError):
        return None


def _uid_of(name):
    try:
        import pwd
        return pwd.getpwnam(name).pw_uid
    except (ImportError, KeyError):
        return None


# replaceable in tests (no test may touch the real systemd, users or boot id)
SHOW_UNIT = _systemctl_show
LAST_TRIGGER_US = _last_trigger_us
BOOT = _boot
UPTIME_US = _uptime_us
UID_OF = _uid_of
NOW = time.time


def _stat(p):
    p = Path(p)
    try:
        st = p.lstat()
    except OSError:
        return {"exists": False}
    return {"exists": True, "link": stat.S_ISLNK(st.st_mode), "dir": stat.S_ISDIR(st.st_mode), "uid": st.st_uid,
            "mode": stat.S_IMODE(st.st_mode)}


def _file_sha(p):
    p = Path(p)
    try:
        if p.is_symlink() or not p.is_file():
            return None
        return norm_sha(p.read_bytes())
    except OSError:
        return None


def _trace(root):
    """G1·G2 from files: every claim of the operating queue has the ledger RUNNING line of the same fingerprint first."""
    from dashboard import ledger
    out = {"claims": 0, "violations": [], "ledger_ok": False, "error": None}
    qdir = root / QUEUE_DIR
    qfile = qdir / QUEUE_FILE
    lpath = root / LEDGER
    try:
        if qfile.is_symlink() or lpath.is_symlink():
            raise ValueError("symlink")
        ok, n, _, bad = ledger.verify(lpath)
        out["ledger_ok"] = bool(ok and n > 0)
        rows = ledger.read(lpath)
        lines = {}                       # digest[:40] -> RUNNING line times in ledger order (one line per claim)
        for r in rows:
            if r.get("kind") == "실행" and r.get("state") == "RUNNING" and isinstance(r.get("sha"), str):
                try:
                    at = calendar.timegm(time.strptime(r.get("at", ""), "%Y-%m-%dT%H:%M:%SZ")) * 1000
                except (ValueError, OverflowError):
                    at = None            # an unreadable time cannot vouch for a claim
                lines.setdefault(r["sha"], []).append(at)
        db = sqlite3.connect(qfile.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            claims = db.execute("SELECT e.job, e.at, a.digest FROM events e LEFT JOIN authorizations a ON a.job=e.job "
                                "WHERE e.state='running' ORDER BY e.id").fetchall()
        finally:
            db.close()
        out["claims"] = len(claims)
        used = {}
        for job, at, digest in claims:   # the n-th claim of a digest needs the n-th RUNNING line (a retry needs its own)
            key = digest[:40] if isinstance(digest, str) else None
            n = used.get(key, 0)
            used[key] = n + 1
            have = lines.get(key, [])
            seen = have[n] if n < len(have) else None
            if seen is None or seen > at:
                out["violations"].append({"job": job, "why": "no ledger line" if seen is None else "ledger after claim"})
        out["violations"] = out["violations"][:20]
    except (OSError, ValueError, sqlite3.Error) as error:
        out["error"] = type(error).__name__
    return out


def _needs_sig(name, entry):
    """memory: every line is signed by its own signer · finance: lines with an approver (corrections, manual lines)."""
    return True if name == "memory" else isinstance(entry, dict) and entry.get("approved_by") is not None


def _store(root, name):
    from hq_core.signed_log import GENESIS, _digest
    p = root / BASE / "stores" / (name + ".jsonl")
    head = root / HEADS / (name + ".head")
    out = {"stat": _stat(p), "lines": 0, "chain_ok": False, "mac_all": False, "sig_ok": False, "head_match": False,
           "error": None}
    try:
        if p.is_symlink() or head.is_symlink():
            raise ValueError("symlink")
        prev, n, macs, sigs = GENESIS, 0, True, True
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("seq") != n or row.get("prev") != prev or row.get("hash") != _digest(row):
                prev = None
                break
            macs = macs and isinstance(row.get("mac"), str) and bool(row["mac"])
            if _needs_sig(name, row.get("entry")) or row.get("nonce") is not None:
                sigs = sigs and isinstance(row.get("nonce"), str) and isinstance(row.get("sig"), str) and bool(row["sig"])
            prev = row["hash"]
        out["lines"] = n
        out["chain_ok"] = prev is not None and n > 0
        out["mac_all"], out["sig_ok"] = macs and n > 0, sigs
        want = json.loads(head.read_text(encoding="utf-8"))
        out["head_match"] = prev is not None and isinstance(want, list) and want == [n, prev]
    except (OSError, ValueError, RecursionError) as error:
        out["error"] = type(error).__name__
    return out


def collect(root="/"):
    """Facts of the operating setup, read only. Run as the service account (the queue folder is closed to others)."""
    root = Path(root)
    units = {}
    for name in (RUNNER,) + DISK:
        role = "runner" if name == RUNNER else "timer" if name.endswith(".timer") else "service"
        units[name] = {"sha256": _file_sha(root / UNITS_DIR / name), "show": SHOW_UNIT(name, SHOW[role])}
        if role == "timer":
            units[name]["last_trigger_us"] = LAST_TRIGGER_US(name)
    owners_raw, owners = root / OWNERS, None
    try:
        owners = None if owners_raw.is_symlink() else json.loads(owners_raw.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        owners = None
    spool = root / SPOOL
    try:
        text = "" if spool.is_symlink() else spool.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = None
    return {"tool": TOOL, "version": VERSION, "commit": _git_head(), "tool_sha": tool_sha(), "collected_at": int(NOW()),
            "boot": BOOT(), "uptime_us": UPTIME_US(), "uid": os.getuid() if hasattr(os, "getuid") else None,
            "service_uid": UID_OF(SERVICE_USER), "units": units,
            "paths": {k: _stat(root / k) for k in (QUEUE_DIR, LEDGER, OWNERS)},
            "owners": owners, "trace": _trace(root),
            "spool": None if text is None else {"lines": len(text.splitlines()), "drill": DRILL_MARK.search(text) is not None},
            "stores": {n: _store(root, n) for n in STORES}}


def _template(name):
    p = ROOT / "deploy" / "a1" / name
    return norm_sha(p.read_bytes()) if p.is_file() else None


def _private(st, uid, no_group_write_only=False):
    if not st.get("exists") or st.get("link") or st.get("uid") != uid:
        return False
    return not (st["mode"] & (0o022 if no_group_write_only else 0o077))


def _unit_plain(f, name):
    """The unit systemd runs is exactly the installed file: loaded from /etc/systemd/system/<name>, no drop-in overrides."""
    show = f["units"].get(name, {}).get("show") or {}
    return show.get("FragmentPath") == "/" + UNITS_DIR + "/" + name and show.get("DropInPaths", "") == ""


def _runner(f):
    """(R1 ok/None, R2 ok, detail list) — shared by glue_in_operation and store_in_operation."""
    want = _template(RUNNER)
    u = f["units"].get(RUNNER, {})
    if want is None:
        return None, False, ["R1 실행기 템플릿 deploy/a1/%s 없음(C3-0 그림자 실행기 작업 전)" % RUNNER]
    r1 = u.get("sha256") == want and _unit_plain(f, RUNNER)
    show = u.get("show") or {}
    r2 = show.get("ActiveState") == "active" and show.get("SubState") == "running" and \
        show.get("MainPID", "0").isdigit() and int(show.get("MainPID", "0")) > 0 and show.get("User") == SERVICE_USER
    return r1, r2, ["R1 설치본=템플릿 %s" % ("예" if r1 else "아니오"), "R2 실행 중 %s" % ("예" if r2 else "아니오")]


def judge_glue(f):
    r1, r2, why = _runner(f)
    if r1 is None:
        return None, " · ".join(why)
    uid = f.get("service_uid")
    r3 = uid is not None and _private(f["paths"].get(QUEUE_DIR, {}), uid) and _private(f["paths"].get(LEDGER, {}), uid)
    o = f.get("owners")
    r4 = _private(f["paths"].get(OWNERS, {}), 0, no_group_write_only=True) and isinstance(o, dict) and bool(o) and \
        all(isinstance(k, str) and v == EXECUTOR for k, v in o.items())
    t = f.get("trace") or {}
    r5 = t.get("error") is None and t.get("ledger_ok") is True and t.get("claims", 0) >= MIN_CLAIMS and not t.get("violations")
    why += ["R3 큐·원장 전용 권한 %s" % ("예" if r3 else "아니오"), "R4 주인 표 %s" % ("예" if r4 else "아니오"),
            "R5 claim %s회·위반 %d·원장 %s%s" % (t.get("claims"), len(t.get("violations") or []),
                                            "정상" if t.get("ledger_ok") else "이상",
                                            " · 오류 " + t["error"] if t.get("error") else "")]
    return r1 and r2 and r3 and r4 and r5, " · ".join(why)


def judge_disk(f):
    want = {n: _template(n) for n in DISK}
    if any(v is None for v in want.values()):
        return None, "경보 템플릿 deploy/a1 없음"
    a1 = all(f["units"].get(n, {}).get("sha256") == want[n] for n in DISK)
    a1 = a1 and all(_unit_plain(f, n) for n in DISK)
    t = f["units"].get("hq-c3-disk.timer", {}).get("show") or {}
    s = f["units"].get("hq-c3-disk.service", {}).get("show") or {}
    last = f["units"].get("hq-c3-disk.timer", {}).get("last_trigger_us")     # busctl 원값 µs, 0 = 발화 없음
    fresh = type(last) is int and last > 0 and -300 <= f["collected_at"] - last // 1_000_000 <= TIMER_MAX_AGE_S
    a2 = t.get("ActiveState") == "active" and t.get("UnitFileState") == "enabled" and fresh
    a3 = s.get("Result") == "success"
    sp = f.get("spool") or {}
    a4 = sp.get("drill") is True
    return a1 and a2 and a3 and a4, " · ".join([
        "A1 설치본=템플릿 %s" % ("예" if a1 else "아니오"), "A2 예약 동작(2시간 안 발화) %s" % ("예" if a2 else "아니오"),
        "A3 마지막 결과 %s" % (s.get("Result") or "모름"), "A4 훈련 경보 기록 %s" % ("있음" if a4 else "없음")])


def judge_store(f):
    r1, r2, why = _runner(f)
    if r1 is None:
        return None, " · ".join(why)
    uid = f.get("service_uid")
    parts, ok = [], r1 and r2
    for n in STORES:
        s = (f.get("stores") or {}).get(n) or {}
        good = uid is not None and _private(s.get("stat", {}), uid, no_group_write_only=True) and s.get("lines", 0) > 0 \
            and s.get("chain_ok") is True and s.get("mac_all") is True and s.get("sig_ok") is True \
            and s.get("head_match") is True and s.get("error") is None
        ok = ok and good
        parts.append("%s %s(줄 %s%s)" % (n, "정상" if good else "이상", s.get("lines"),
                                       " · 오류 " + s["error"] if s.get("error") else ""))
    return ok, " · ".join(why + parts)


def evaluate(path, commit, now=None, boot=None):
    """{fact: (True/False/None, detail)} for a facts file. A wrong, stale or foreign file is FAIL for every fact
    (a facts file was given, so 'not provable' is not the honest answer)."""
    now = NOW() if now is None else now
    boot = BOOT() if boot is None else boot
    try:
        raw = Path(path).read_bytes()
        f = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        f, raw = None, b""
    digest = hashlib.sha256(raw).hexdigest()[:16]
    bad = None
    disk = _stat(path)
    svc = UID_OF(SERVICE_USER)
    if not isinstance(f, dict) or f.get("tool") != TOOL or f.get("version") != VERSION:
        bad = "사실 파일 형식 아님"
    elif f.get("commit") != commit or not re.fullmatch(r"[0-9a-f]{40}", str(commit)):
        bad = "다른 커밋에서 만든 사실 파일"
    elif f.get("tool_sha") != tool_sha():
        bad = "다른 수집 도구가 만든 사실 파일"
    elif not isinstance(f.get("collected_at"), int) or not 0 <= now - f["collected_at"] <= MAX_AGE_S:
        bad = "사실 파일이 1시간보다 오래됐거나 미래"
    elif boot is None or f.get("boot") != boot:
        bad = "다른 부팅에서 만든 사실 파일"
    elif f.get("uid") != f.get("service_uid") or f.get("service_uid") is None or f.get("service_uid") != svc \
            or not disk.get("exists") or disk.get("link") or disk.get("uid") != svc or disk.get("mode", 0o777) & 0o022:
        bad = "서비스 계정(%s)으로 수집하지 않음(또는 파일 주인·권한이 다름)" % SERVICE_USER
    if bad:
        return {k: (False, bad + " (사실 %s)" % digest) for k in ("glue_in_operation", "disk_alarm", "store_in_operation")}
    try:
        out = {"glue_in_operation": judge_glue(f), "disk_alarm": judge_disk(f), "store_in_operation": judge_store(f)}
    except (KeyError, TypeError, AttributeError, ValueError):
        return {k: (False, "사실 파일 내용 형식 오류 (사실 %s)" % digest) for k in ("glue_in_operation", "disk_alarm", "store_in_operation")}
    return {k: (ok, detail + " (사실 %s)" % digest) for k, (ok, detail) in out.items()}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="c3_facts")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--out", required=True)
    c.add_argument("--root", default="/")
    e = sub.add_parser("evaluate")
    e.add_argument("--facts", required=True)
    e.add_argument("--commit", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "collect":
        o = Path(a.out)
        if o.exists() or o.is_symlink():
            raise SystemExit("사실 파일은 새 파일로 (--out)")
        raw = (json.dumps(collect(a.root), ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()
        fd = os.open(str(o), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        print("facts sha256=%s" % hashlib.sha256(raw).hexdigest())
        return 0
    res = evaluate(a.facts, a.commit)
    print(json.dumps({k: {"result": "PASS" if v[0] is True else "FAIL" if v[0] is False else "NOT_RUN", "detail": v[1]}
                      for k, v in res.items()}, ensure_ascii=False, indent=1))
    return 0 if all(v[0] is True for v in res.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
