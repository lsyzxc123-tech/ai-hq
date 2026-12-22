"""C2 실제 호스트 격리 검증 도구 (Claude, 2026-12-07, 사용자 Phase 8 검토 반영).

C2 = 실제 호스트에서 실데이터·실모델·외부 연결·운영 비밀값 없이 합성 자료로만 돌려 보는 단계.
이 도구는 그 호스트가 격리돼 있는지 확인하고(preflight), 합성 자료로 정지·스냅샷·대조 훈련을 하고(drill),
환경 지문을 내고(fingerprint), 결과 파일로 stages.json 증거 기록을 만든다(record). 절차는
docs/C2_HOST_RUNBOOK.md. 네트워크에 연결하지 않고(차단 확인용 연결 시도만), 비밀값을 읽거나 출력하지 않는다
(환경 변수는 이름만 본다). 결과가 PASS 가 아니면 다음 단계로 가지 않는다 — NOT_RUN 은 PASS 가 아니다.

  python tools/c2_host.py fingerprint --data DIR
  python tools/c2_host.py preflight --data DIR --protect PATH [--protect PATH] --commit SHA --expect DIGEST --out FILE
  python tools/c2_host.py drill --data DIR --protect PATH ... --commit SHA --expect DIGEST --out FILE
  python tools/c2_host.py suite --data DIR --protect PATH ... --commit SHA --expect DIGEST --out FILE
  python tools/c2_host.py record --result ai-hq-inbox/<경로> --env-name NAME --gate G --covers V3 [--replaces N]
"""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hq_core import integrity  # noqa: E402

TOOL = "c2_host"
VERSION = 1
MARKER = ".c2-synthetic"
STOP = "STOP"
SENSITIVE = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|PRIVATE|KEY|AUTH|COOKIE|SESSION|DATABASE_URL|DSN|WEBHOOK", re.I)
TEST_PREFIX = "HQ_TEST_"            # test-only names are allowed (their values are never read)
PROXY = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
PROBES = (("1.1.1.1", 443), ("8.8.8.8", 53), ("1.1.1.1", 80), ("2606:4700:4700::1111", 443), ("github.com", 443),
          ("api.anthropic.com", 443),
          ("169.254.169.254", 80))   # IPv4·IPv6·다른 포트·이름 풀이·클라우드 메타데이터(OCI 인스턴스 자격 증명) — 하나라도 열리면 FAIL
CRED_FILES = (".git-credentials", ".config/gh/hosts.yml", ".netrc", ".pgpass", ".ssh", ".oci", ".aws", ".kube/config",
              ".docker/config.json", ".claude/.credentials.json", ".config/gcloud", ".azure", ".npmrc", ".pypirc",
              "AppData/Roaming/gh", "AppData/Roaming/gcloud")
DEFAULTS = {"max_mem_mb": 2048, "max_pids": 256, "min_free_mb": 1024, "drill_jobs": 20}
WALK_CAP = 20000
PREFLIGHT_CHECKS = ("data_dir", "protect", "network", "credentials", "separation", "account", "limits", "disk", "stop",
                    "integrity")
SCOPE = {   # result kind -> checks it must contain, all PASS (dashboard/gates.py RESULT_SCOPE is the same, by test)
    "preflight": PREFLIGHT_CHECKS,
    "keys": ("key_unreadable", "key_owner", "control_db_readonly", "signing_env_absent"),
    "drill": ("stop", "jobs", "halt", "snapshot", "claims_halted", "protect"),
    "restore": ("restored_integrity", "restored_halted", "resumed", "running_not_rerun", "pending_held", "approval_revoked",
                "protect"),
    "soak": ("duration", "jobs", "crash_recovered", "memory", "protect"),
    "reboot": ("previous_soak", "boot_changed", "restart_halted", "protect"),
    "suite": ("suite", "protect"),
    "precall": ("precall", "protect"),
    "leak": ("scanned", "findings", "protect"),
    # C3 entry kinds: the control tests of the gate run on the host (like precall) + one host/operation fact that
    # tests cannot show. A check that is not provable yet stays NOT_RUN, so the kind cannot PASS by itself.
    "sidefx": ("sidefx", "glue_in_operation", "protect"),
    "anchor": ("anchor", "hub_restore_detect", "protect"),
    "migrate": ("migrate", "disk_alarm", "protect"),
    "single": ("single", "glue_in_operation", "protect"),
    "sign": ("sign", "store_host_probe", "store_in_operation", "protect"),
    "store": ("store", "store_host_probe", "store_in_operation", "protect"),
}


def _connect(host, port):
    """True if an outbound connection succeeds (that is a failure of the isolation check)."""
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


def _limits():
    """Effective memory (bytes) and process caps from cgroup v2 or rlimits; None = unlimited/unknown."""
    mem = pids = None
    try:
        rel = Path("/proc/self/cgroup").read_text().strip().split("\n")[-1].split("::", 1)[1]
        base = Path("/sys/fs/cgroup") / rel.lstrip("/")
        m = (base / "memory.max").read_text().strip()
        p = (base / "pids.max").read_text().strip()
        mem = None if m == "max" else int(m)
        pids = None if p == "max" else int(p)
    except (OSError, IndexError, ValueError):
        pass
    try:
        import resource
        soft, _ = resource.getrlimit(resource.RLIMIT_AS)
        if soft != resource.RLIM_INFINITY:
            mem = soft if mem is None else min(mem, soft)
        soft, _ = resource.getrlimit(resource.RLIMIT_NPROC)
        if soft != resource.RLIM_INFINITY:
            pids = soft if pids is None else min(pids, soft)
    except (ImportError, OSError, ValueError):
        pass
    return {"mem": mem, "pids": pids}


# replaceable in tests (no test may reach the network or depend on the CI runner's limits)
CONNECT = _connect
LIMITS = _limits
HOME = Path.home


OPERATING_DIRS = (".claude", ".config/claude", "AppData/Roaming/Claude", ".anthropic")


def _operating_traces():
    """Signs that this account is (or shares) the operating setup: the private inbox checked out anywhere two levels
    under the home, a git checkout whose remote is the inbox, or the operating AI's session config. Names only."""
    found = set()
    for h in _homes():
        found |= {d for d in OPERATING_DIRS if (h / d).exists()}
        try:
            level1 = [x for x in h.iterdir() if x.is_dir() and not x.is_symlink()]
        except OSError:
            continue
        for d in level1 + [y for x in level1 for y in _subdirs(x)]:      # hidden folders too
            if d.resolve() == ROOT:
                continue
            inbox_remote = False
            for cfg in (d / ".git" / "config", d / "config", d / ".git"):  # normal, bare/mirror, worktree pointer
                try:
                    if cfg.is_file() and "ai-hq-inbox" in cfg.read_text(encoding="utf-8", errors="replace")[:100000]:
                        inbox_remote = True
                except OSError:
                    pass
            if "ai-hq-inbox" in d.name or inbox_remote:
                found.add(str(d.relative_to(h)))
    return sorted(found)


def _subdirs(d):
    try:
        return [y for y in d.iterdir() if y.is_dir() and not y.is_symlink()]
    except OSError:
        return []


def _homes():
    """Home directories to look in: $HOME and the account's real home (an emptied $HOME must not hide files)."""
    homes = {Path(HOME())}
    try:
        import pwd
        homes.add(Path(pwd.getpwuid(os.getuid()).pw_dir))
    except (ImportError, KeyError, OSError):
        for k in ("USERPROFILE",):
            if os.environ.get(k):
                homes.add(Path(os.environ[k]))
    return homes


def _is_admin():
    try:
        if os.name == "nt":
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        return os.geteuid() == 0
    except (AttributeError, OSError):
        return None


IS_ADMIN = _is_admin


def _fstype(path):
    if platform.system() != "Linux":
        return platform.system().lower()
    try:
        from hq_core.queue import _mount_of
        return _mount_of(Path(path).resolve())[2]
    except (OSError, ValueError):
        return "unknown"


def fingerprint(data):
    """Environment outside the code: OS, runtime, database engine, file system, runtime file manifest."""
    env = {"os": platform.system(), "release": platform.release(), "machine": platform.machine(),
           "python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "fs": _fstype(data),
           "runtime": integrity.manifest_digest(integrity.manifest(ROOT))}
    return env, hashlib.sha256(json.dumps(env, sort_keys=True).encode()).hexdigest()


def _inside(a, b):
    a, b = Path(a).resolve(), Path(b).resolve()
    return a == b or b in a.parents


def _snapshot(path):
    """Digest of a protected path's metadata (names, sizes, times, modes, the root itself) without reading contents."""
    p = Path(path)
    if not p.exists() and not p.is_symlink():
        return {"exists": False}
    h = hashlib.sha256()
    n = 0
    truncated = False
    items = [p] if not p.is_dir() or p.is_symlink() else [p, *sorted(p.rglob("*"))]
    for x in items:
        if n > WALK_CAP:
            truncated = True   # too large to compare: the protect check fails (name a narrower path)
            break
        try:
            st = x.lstat()
        except OSError:
            continue
        n += 1
        rel = x.relative_to(p).as_posix() if x != p else "."
        h.update(("%s\0%d\0%d\0%d\0%o\n" % (rel, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)).encode(
            "utf-8", "surrogateescape"))
    return {"exists": True, "entries": n, "digest": h.hexdigest(), "truncated": truncated}


def _git(*args):
    try:
        out = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=30)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _check(cid, ok, detail):
    return {"id": cid, "result": "PASS" if ok is True else "FAIL" if ok is False else "NOT_RUN", "detail": detail}


def _disk_check(data, min_free_mb):
    free = shutil.disk_usage(data).free
    return _check("disk", free >= min_free_mb * 2 ** 20, "여유 %dMB" % (free // 2 ** 20))


def preflight(data, protect, commit, expect, cfg=None):
    cfg = dict(DEFAULTS, **(cfg or {}))
    data = Path(data)
    out = []
    # 1 dedicated fresh data directory with synthetic data only
    if not data.is_dir():
        out.append(_check("data_dir", False, "자료 폴더 없음"))
    else:
        entries = list(data.iterdir())
        extra = sorted(x.name for x in entries if x.name != MARKER)
        links = data.is_symlink() or any(x.is_symlink() for x in entries)
        marker = (data / MARKER).is_file() and not (data / MARKER).is_symlink()
        fresh = not links and not extra and (marker or not entries)
        out.append(_check("data_dir", fresh, "전용 빈 폴더" if fresh else "다른 파일 있음: %d개" % len(extra)))
    # 2 existing operations are out of reach
    snaps = {str(p): _snapshot(p) for p in protect}
    bad = [str(p) for p in protect if _inside(data, p) or _inside(p, data)] + \
          ([str(ROOT)] if data.exists() and _inside(data, ROOT) else []) + \
          ["없음 " + k for k, v in snaps.items() if not v["exists"]] + \
          ["너무 큼 " + k for k, v in snaps.items() if v.get("truncated")]
    out.append(_check("protect", bool(protect) and not bad,
                      "보호 경로 %d개와 분리" % len(protect) if protect and not bad else
                      "보호 경로를 하나 이상 지정" if not protect else "문제: " + ", ".join(bad)))
    # 3 outbound network blocked (connection attempts only; nothing is sent)
    proxies = [k for k in PROXY if os.environ.get(k)]
    reached = ["%s:%d" % hp for hp in PROBES if CONNECT(*hp)]
    out.append(_check("network", not proxies and not reached,
                      "외부 연결 차단" if not proxies and not reached else
                      "열림: " + ", ".join(proxies + reached)))
    # 4 no operating credentials on the host (names only; values never read)
    names = sorted(k for k in os.environ if SENSITIVE.search(k) and not k.startswith(TEST_PREFIX))
    files = sorted({f for h in _homes() for f in CRED_FILES if (h / f).exists()})
    out.append(_check("credentials", not names and not files,
                      "운영 비밀값 없음 (시험 키는 도구가 매번 새로 만듦)" if not names and not files else
                      "있음: " + ", ".join(names + files)))
    # 4b separate from the existing operating system: no private inbox checkout, no operating AI session config
    traces = _operating_traces()
    out.append(_check("separation", not traces, "기존 운영과 분리 (보관함·운영 AI 설정 없음)" if not traces else
                      "운영 흔적: " + ", ".join(traces)))
    admin = IS_ADMIN()
    out.append(_check("account", admin is False, "일반 계정" if admin is False else
                      "관리자·root 계정 (한도·경로 제한을 무시할 수 있음)" if admin else "계정 권한 확인 못 함"))
    # 5 resource limits
    lim = LIMITS()
    max_mem, max_pids = cfg["max_mem_mb"] * 2 ** 20, cfg["max_pids"]
    ok = lim["mem"] is not None and lim["pids"] is not None and lim["mem"] <= max_mem and lim["pids"] <= max_pids
    out.append(_check("limits", ok if lim["mem"] is not None or lim["pids"] is not None else None,
                      "메모리 %s · 프로세스 %s (상한 %dMB · %d)" % (lim["mem"], lim["pids"], cfg["max_mem_mb"], max_pids)))
    if data.is_dir():
        out.append(_disk_check(data, cfg["min_free_mb"]))
    # 6 safe stop
    out.append(_check("stop", data.is_dir() and not (data / STOP).exists() and os.access(data, os.W_OK),
                      "중지 파일 %s 로 멈춤" % (data / STOP)))
    # 7 integrity: the verified commit and runtime files are what runs here
    head = _git("rev-parse", "HEAD")
    dirty = _git("status", "--porcelain")
    digest = integrity.manifest_digest(integrity.manifest(ROOT))
    out.append(_check("integrity", head == commit and dirty == "" and digest == expect,
                      "커밋 %s · 변경 %s · 지문 %s" % ("일치" if head == commit else "다름",
                                                   "없음" if dirty == "" else "있음", "일치" if digest == expect else "다름")))
    env, fp = fingerprint(data)
    results = {c["result"] for c in out}
    result = "FAIL" if "FAIL" in results else "NOT_RUN" if "NOT_RUN" in results else "PASS"
    return {"tool": TOOL, "version": VERSION, "kind": "preflight", "commit": head, "env": env, "fingerprint": fp,
            "tool_sha": tool_sha(),
            "data": str(data.resolve()) if data.exists() else str(data), "checks": out, "protected": snaps,
            "result": result}


def norm_sha(raw):
    """sha256 with CRLF -> LF, so a Windows checkout (autocrlf) hashes like the committed file."""
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def tool_sha():
    """Detects a result made by another or a changed tool by mistake. Not proof against forgery: anyone can write
    this value — real results count only with the user's signed attestation (dashboard/gates.py)."""
    return norm_sha(Path(__file__).read_bytes())


class RealClock:
    """Real time for the host runs; tests give a fake one (no real waiting in CI)."""
    def now(self):
        return time.time_ns() // 1_000_000

    def mono(self):
        from hq_core.queue import _default_monotonic
        return _default_monotonic()

    def boot(self):
        from hq_core.queue import _default_boot
        return _default_boot()

    def sleep(self, ms):
        time.sleep(ms / 1000)


def _queue(path, clk, anchor=None):
    from hq_core.queue import Queue
    Path(path).mkdir(exist_ok=True)
    return Queue(path, clock=clk.now, monotonic=clk.mono, boot=clk.boot, anchor=anchor)


def _boot_hash(clk):
    b = clk.boot()
    return hashlib.sha256(b.encode()).hexdigest() if b else None


def _guarded(kind, data, protect, commit, expect, cfg, body):
    """Run body only right after a passing preflight of this same directory on this host (never trusts a file),
    then check the protected operation paths did not change. Result carries the preflight it relied on."""
    pre = preflight(data, protect, commit, expect, cfg)
    base = {"tool": TOOL, "version": VERSION, "kind": kind, "commit": pre["commit"], "env": pre["env"],
            "fingerprint": pre["fingerprint"], "data": pre["data"], "preflight": pre["checks"], "tool_sha": tool_sha()}
    if pre["result"] != "PASS":
        return dict(base, result="NOT_RUN", checks=[_check("preflight", False, "사전 점검 " + pre["result"])])
    out, extra = body(Path(data)), {}
    if isinstance(out, tuple):
        out, extra = out
    moved = [p for p, snap in pre["protected"].items() if _snapshot(p) != snap]
    out.append(_check("protect", not moved, "기존 운영 경로 변화 없음" if not moved else "바뀜: " + ", ".join(moved)))
    results = {c["result"] for c in out}
    return dict(base, **extra, checks=out,
                result="FAIL" if "FAIL" in results else "NOT_RUN" if "NOT_RUN" in results else "PASS")


def drill(data, protect, commit, expect, cfg=None):
    """Synthetic-only drill: jobs → stop check → halt → snapshot → compare → protected paths untouched."""
    cfg = dict(DEFAULTS, **(cfg or {}))
    return _guarded("drill", data, protect, commit, expect, cfg, lambda d: _drill_body(d, cfg))


def suite(data, protect, commit, expect, cfg=None, run=None):
    """The whole test suite of the verified commit on this host: synthetic regression on real hardware, NOT a
    check of real operating controls (those are keys·restore·soak·reboot·leak). Output stays in the data dir."""
    return _unittest("suite", None, data, protect, commit, expect, cfg, run)


def _readable(path):
    """True/False whether this process can read the file; None when it does not exist."""
    try:
        with Path(path).open("rb"):
            return True
    except PermissionError:
        return False
    except OSError:
        return None


def _other_owner(path):
    if not hasattr(os, "getuid") or not Path(path).exists():
        return None
    return Path(path).stat().st_uid != os.getuid()


def _writable(path):
    return os.access(path, os.W_OK)


READABLE, OTHER_OWNER, WRITABLE = _readable, _other_owner, _writable   # replaceable in tests


def _replaceable(path):
    """This account could rename or swap the file through any folder above it (sticky folders such as /tmp only
    let the owner rename, so they do not count)."""
    for d in Path(path).resolve().parents:
        try:
            sticky = bool(d.stat().st_mode & 0o1000)
        except OSError:
            return True
        if WRITABLE(d) and not sticky:
            return True
    return False


def keys(data, protect, commit, expect, approval_key, control_db, cfg=None):
    """Static check, allowed before the first run (C2.first_run): the AI execution account (this process) cannot
    read the approval key or write the control DB, the key belongs to another OS account, no signing key in env."""
    def body(d):
        k, db = Path(approval_key), Path(control_db)
        readable = READABLE(k)
        if readable is False and _replaceable(k):
            readable = True                        # a key this account can swap is as good as readable
        own = OTHER_OWNER(k)
        # the file, its folder (could be replaced) and SQLite side files must all be read-only for this account
        side = [Path(str(db) + x) for x in ("-wal", "-journal", "-shm")]
        db_ro = db.is_file() and not WRITABLE(db) and not _replaceable(db) and \
            not any(f.exists() and WRITABLE(f) for f in side)
        names = sorted(n for n in os.environ if n.startswith("HQ_") and not n.startswith(TEST_PREFIX)
                       and re.search(r"KEY|SIGN|SECRET|TOKEN", n))
        return [_check("key_unreadable", None if readable is None else not readable,
                       "승인 키를 실행 계정이 못 읽음" if readable is False else "읽힘" if readable else "승인 키 없음"),
                _check("key_owner", own, "다른 OS 계정 소유" if own else "같은 계정 소유" if own is False else "확인 못 함"),
                _check("control_db_readonly", db_ro, "통제 DB·폴더·저널 쓰기 불가" if db_ro else "쓰기 가능 또는 없음"),
                _check("signing_env_absent", not names, "서명 키 환경 변수 없음" if not names else "있음: " + ", ".join(names))], \
            {"targets": {"approval_key": str(k.resolve()), "control_db": str(db.resolve())}}   # user checks these
    return _guarded("keys", data, protect, commit, expect, cfg, body)


def restore(data, protect, commit, expect, cfg=None):
    """Real restore of a snapshot of a LIVE (not halted) queue, then the runbook procedure: the operator halts the
    restored copy before any worker (hq_core cannot yet detect a same-boot restore by itself: G-P2-RESTORE, C3 —
    recorded as self_detected). Checks that the halt holds, the job running at the snapshot is not run again, and
    an approval issued before the snapshot cannot be used after resume."""
    cfg = dict(DEFAULTS, **(cfg or {}))
    clk = cfg.get("clock") or RealClock()

    def body(d):
        from hq_core.queue import CLOCK_STABLE_MS
        (d / MARKER).write_text(TOOL, encoding="utf-8")
        q = _queue(d / "live", clk)
        try:
            w = q.register("c2-restore", capacity=4)
            for i in range(4):
                q.submit("r-%d" % i, {"value": i})
            running = q.claim(w)
            held = q.claim(w)
            q.act(held, "block")
            q.issue_approval("c2-appr", held[0], held[2], clk.now() + 3_600_000)
            snap = d / "snapshot.sqlite3"
            dst = sqlite3.connect(str(snap))
            try:
                q.db.backup(dst)
            finally:
                dst.close()
        finally:
            q.close()
        (d / "restored").mkdir()
        shutil.copyfile(snap, d / "restored" / "synthetic-queue.sqlite3")
        r = _queue(d / "restored", clk)
        try:
            okay = r.db.execute("PRAGMA integrity_check").fetchone()[0]
            self_detected = r.clock_status()["halted"] is not None          # informational until G-P2-RESTORE
            # runbook: declare the restore before any worker. mark_restore (not halt_clock): the copy may already be halted
            # (restart), and only a recorded restore makes the approved resume hold the waiting jobs (06, GPT r2 조건)
            r.mark_restore("c2-restored")
            out = [_check("restored_integrity", okay == "ok", "무결성 " + okay),
                   _check("restored_halted", r.claim(w) is None and r.clock_status()["halted"] is not None,
                          "복원 뒤 운영자 정지가 유지됨 (새 작업 안 받음, 자체 감지 %s)" % ("됨" if self_detected else "안 됨"))]
            resumed = False
            for _ in range(int(CLOCK_STABLE_MS * 4 / 500)):
                r.clock_status()
                if r.resume_clock("c2-restore-ok"):
                    resumed = True
                    break
                clk.sleep(500)
            out.append(_check("resumed", resumed, "안정 뒤 승인된 재개"))
            st = r.db.execute("SELECT state FROM jobs WHERE id=?", (running[0],)).fetchone()[0]
            out.append(_check("running_not_rerun", st == "blocked", "스냅샷 때 실행 중이던 작업 → %s" % st))
            waiting = r.db.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','retry_wait')").fetchone()[0]
            held_n = r.db.execute("SELECT count(*) FROM jobs WHERE request_key IN ('r-2','r-3') AND state='blocked'").fetchone()[0]
            out.append(_check("pending_held", resumed and waiting == 0 and held_n == 2,
                              "복원 뒤 대기 작업 %d건 보류(자동 실행 0, 남은 대기 %d)" % (held_n, waiting)))
            out.append(_check("approval_revoked", not r.resume("c2-appr", held[0], held[2]),
                              "복원 전 승인 재사용 거부"))
        finally:
            r.close()
        return out, {"self_detected": self_detected}
    return _guarded("restore", data, protect, commit, expect, cfg, body)


def _peak_rss():
    """Peak memory of this process in bytes; None where it cannot be measured (Windows: soak is NOT_RUN there)."""
    try:
        import resource
    except ImportError:
        return None
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)


PEAK_RSS = _peak_rss   # replaceable in tests


def soak(data, protect, commit, expect, minutes, cfg=None):
    """Long run under the host's limits: steady synthetic work, an abandoned lease recovered, peak memory."""
    cfg = dict(DEFAULTS, **(cfg or {}))
    clk = cfg.get("clock") or RealClock()

    def body(d):
        (d / MARKER).write_text(TOOL, encoding="utf-8")
        q = _queue(d / "q", clk)
        start, done, recovered, lost = clk.mono(), 0, False, None    # monotonic: a wall clock jump adds no time
        try:
            w = q.register("c2-soak", capacity=4)
            n = 0
            while clk.mono() - start < minutes * 60_000:
                if (d / STOP).exists():
                    break
                for _ in range(4):
                    q.submit("s-%d" % n, {"value": n})
                    n += 1
                if lost is None:                                   # a worker that dies holding a lease
                    dead = q.register("c2-dead")
                    c = q.claim(dead)
                    lost = c[0] if c else None
                done += q.run_synthetic(w, limit=8)
                q.recover()
                if lost is not None and not recovered:
                    recovered = q.db.execute("SELECT state FROM jobs WHERE id=?", (lost,)).fetchone()[0] in \
                        ("succeeded", "retry_wait", "queued")
                clk.sleep(1_000)
        finally:
            q.close()
        peak = PEAK_RSS()
        elapsed = clk.mono() - start
        return [_check("duration", elapsed >= minutes * 60_000 and minutes >= cfg.get("min_soak_minutes", 60),
                       "%d분 실행 (최소 %d분)" % (elapsed // 60_000, cfg.get("min_soak_minutes", 60))),
                _check("jobs", done > 0, "완료 %d건" % done),
                _check("crash_recovered", recovered, "멈춘 실행기 작업 회수"),
                _check("memory", None if peak is None else peak <= cfg["max_mem_mb"] * 2 ** 20,
                       "최대 메모리 %s" % ("모름" if peak is None else "%dMB" % (peak // 2 ** 20)))]
    res = _guarded("soak", data, protect, commit, expect, cfg, body)
    res["boot"] = _boot_hash(clk)
    res["queue_dir"] = str((Path(data) / "q").resolve())
    return res


def reboot(data, protect, commit, expect, previous, cfg=None):
    """After a host restart: the soak queue from before must notice the restart and stay halted."""
    cfg = dict(DEFAULTS, **(cfg or {}))
    clk = cfg.get("clock") or RealClock()

    def body(d):
        raw = b""
        try:
            raw = Path(previous).read_bytes()
            prev = json.loads(raw)
        except (OSError, ValueError, TypeError):
            prev = {}
        prev = prev if isinstance(prev, dict) else {}
        qd = prev.get("queue_dir")
        # the soak's own queue, inside the soak's own data folder (not any halted queue the operator points at)
        ok_prev = prev.get("tool") == TOOL and prev.get("kind") == "soak" and prev.get("result") == "PASS" \
            and prev.get("commit") == commit and isinstance(qd, str) and isinstance(prev.get("data"), str) \
            and Path(qd).resolve() == (Path(prev["data"]) / "q").resolve() and (Path(qd) / "synthetic-queue.sqlite3").is_file()
        out = [_check("previous_soak", ok_prev, "같은 커밋의 장시간 실행 PASS (그 실행의 큐)")]
        stored, halted, reason = None, False, None
        if ok_prev:
            # the boot id the soak queue itself last saw, read before this run observes the clock
            ro = sqlite3.connect("file:%s?mode=ro" % (Path(qd) / "synthetic-queue.sqlite3").resolve().as_posix(), uri=True)
            try:
                row = ro.execute("SELECT boot, mono_ms FROM clock_guard WHERE id=1").fetchone()
                jobs = ro.execute("SELECT count(*) FROM jobs WHERE request_key LIKE 's-%'").fetchone()[0]
            except sqlite3.Error:
                row, jobs = None, 0
            finally:
                ro.close()
            stored, last_mono = row if row else (None, None)
            # the stored boot id must be the one the signed soak result recorded (the queue file alone is writable
            # by the account that ran the soak), and the monotonic clock must have restarted since
            ok_prev = jobs > 0 and isinstance(stored, str) and \
                hashlib.sha256(stored.encode()).hexdigest() == prev.get("boot") and \
                type(last_mono) is int and clk.mono() < last_mono
        now = clk.boot()
        out.append(_check("boot_changed", ok_prev and stored is not None and now is not None and now != stored,
                          "재부팅 확인 (큐에 남은 부팅 식별자와 다름)" if ok_prev and stored and now != stored else "재부팅 안 됨"))
        if ok_prev:
            from hq_core.queue import Queue
            q = Queue(qd, clock=clk.now, monotonic=clk.mono, boot=clk.boot)
            try:
                reason = q.clock_status()["halted"]
                halted = reason == "restart" and q.claim(q.register("c2-after-reboot")) is None
            finally:
                q.close()
        out.append(_check("restart_halted", halted, "재시작 자체 감지 → 정지 (사유 %s)" % reason))
        return out, {"previous_sha256": hashlib.sha256(raw).hexdigest() if raw else None}
    return _guarded("reboot", data, protect, commit, expect, cfg, body)


def precall(data, protect, commit, expect, cfg=None, run=None):
    """Mock-call control on this host (model router tests): limits are enforced before a call. Not the real-model
    pre-call check, which is a separate gate before real models are switched on."""
    return _unittest("precall", PRECALL_TESTS, data, protect, commit, expect, cfg, run)


# only the pre-call control cases (approved resource, cost/limit before the call, sensitivity floor, bounded retry):
# a targeted run, not the whole synthetic suite (that is `suite`, which proves only G-C2-SUITE)
PRECALL_TESTS = ["tests.test_hq_router.UnapprovedModel", "tests.test_hq_router.ApiCost",
                 "tests.test_hq_router.Sensitivity", "tests.test_hq_router.NoInfiniteRetry"]


CRED_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
                     r"|sk-[A-Za-z0-9_-]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}"
                     r"|glpat-[A-Za-z0-9_-]{20,}|\d{8,10}:[A-Za-z0-9_-]{35}")


def leak(data, protect, commit, expect, scan, cfg=None):
    """Logs, backups and data directories on this host hold no credentials (counts only, never the match)."""
    def body(d):
        files = hits = 0
        roots = {}
        for root in scan:
            rp = Path(root)
            n = 0
            for f in ([rp] if rp.is_file() else rp.rglob("*") if rp.is_dir() else []):
                if not f.is_file() or f.is_symlink():
                    continue
                n += 1
                try:
                    with f.open("rb") as fh:                     # bounded read: never the whole of a large backup
                        if CRED_RE.search(fh.read(20_000_000).decode("utf-8", "replace")):
                            hits += 1
                except OSError:
                    hits += 1                                   # unreadable counts as not shown clean
            roots[str(rp.resolve())] = n
            files += n
        every = bool(roots) and all(roots.values())          # each named place really had files to look at
        return [_check("scanned", every, "점검 파일 %d개 (경로 %d곳, 빈 경로 %d곳)" %
                       (files, len(roots), sum(1 for v in roots.values() if not v))),
                _check("findings", every and hits == 0, "걸린 파일 %d개" % hits)], {"scanned_roots": roots}
    return _guarded("leak", data, protect, commit, expect, cfg, body)


RESULT_FIELDS = ("run", "failures", "errors", "skipped", "expectedFailures", "unexpectedSuccesses")


def _unittest_runner(result_path, args):
    """Child side: run the tests and write the verdict to a SEPARATE result file (never parsed out of the shared log).
    The file is written once, after the run, with the counts of the real unittest result object; test stdout/stderr
    (late prints, fake `Ran N tests` / `OK` lines) go to the log only and cannot make a PASS."""
    import unittest
    sys.path.insert(0, str(ROOT))                 # `python -m unittest` puts the working directory first; keep that
    prog = unittest.main(module=None, argv=["unittest"] + list(args), exit=False)
    r = prog.result
    data = {"run": r.testsRun, "failures": len(r.failures), "errors": len(r.errors), "skipped": len(r.skipped),
            "expectedFailures": len(r.expectedFailures), "unexpectedSuccesses": len(r.unexpectedSuccesses),
            "ok": bool(r.wasSuccessful())}
    tmp = result_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, sort_keys=True)
    os.replace(tmp, result_path)
    return 0 if data["ok"] else 1


def _unittest_result(path):
    """Parent side: the structured verdict, or None when the file is missing/malformed (-> not a PASS)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool) \
            or any(type(data.get(k)) is not int or data[k] < 0 for k in RESULT_FIELDS):
        return None
    return data


def _unittest(kind, args, data, protect, commit, expect, cfg, run, extra=None):
    cfg = dict(cfg or {}, commit=commit)          # a facts file (--facts) is judged against this commit only
    def body(d):
        log = d / (kind + ".log")
        result = d / (kind + ".result.json")
        cmd = [sys.executable, str(Path(__file__).resolve()), "_unittest_runner", str(result), "--",
               *(args or ["discover", "-s", "tests"])]
        tmp = d / "tmp"
        tmp.mkdir()
        env = dict(os.environ, TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp), HQ_UNITTEST_RESULT=str(result))   # test temp files stay in the data dir
        if extra is not None:        # the C3 entry kinds import sibling test modules by bare name
            env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "tests")] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))

        def default(env):
            with log.open("wb") as fh:
                return subprocess.run(cmd, cwd=str(ROOT), stdout=fh, stderr=subprocess.STDOUT, env=env,
                                      timeout=3600).returncode
        rc = (run or default)(env)
        res = _unittest_result(result)
        ok = rc == 0 and res is not None and res["ok"] and res["run"] > 0 and res["failures"] == 0 \
            and res["errors"] == 0 and res["unexpectedSuccesses"] == 0
        if ok and extra is not None and res["skipped"] > 0:
            ok = False         # C3 entry kinds: a skipped control test did not run on this host → not a PASS
        ran = "시험 %d개 · 건너뜀 %d" % (res["run"], res["skipped"]) if res is not None else "결과 파일 없음/형식 오류"
        out = [_check(kind, ok, (ran + " · 종료 코드 %d" % rc).strip(" ·"))]     # 0 tests run is not a PASS
        if extra:
            try:
                out += extra(d, cfg)
            except Exception as error:      # a measurement that crashes is a FAIL (the protect re-check and the result file still happen)
                out.append(_check(kind + "_extra", False, "측정 중 예외: %s" % type(error).__name__))
        return out
    return _guarded(kind, data, protect, commit, expect, cfg, body)


# ---- C3 entry kinds (dashboard/gates.py RESULT_SCOPE has the same names). Same pattern as `precall`: the control
# tests of the gate, run on this host; plus a check for what a test cannot show. Not-yet-provable = NOT_RUN. ----
SIDEFX_TESTS = ["tests.test_hq_phase8.V5EmergencyStop", "tests.test_hq_router.VerifierRound2.test_unsigned_submit_refused_and_conflict_audited",
                "tests.test_dr_integration.DrEngine.test_server_stop_mid_job_is_not_rerun_and_unit_frozen_until_signed_reconcile",
                "tests.test_hq_glue_ops"]
ANCHOR_TESTS = ["tests.test_ledger_faults.Anchor", "tests.test_ledger_faults.DisasterRestore", "tests.test_ledger_faults.TailDamage",
                "tests.test_dr_recovery.LedgerRecovery"]
MIGRATE_TESTS = ["tests.test_hq_tasks.TaskManagement.test_migration_atomicity",
                 "tests.test_hq_workers.WorkerTests.test_v2_migration_failure_reopen", "tests.test_dr_recovery.BackupRestoreTool",
                 "tests.test_ledger_faults.DiskFull",
                 "tests.test_dr_integration.DrEngine.test_corrupted_queue_file_fails_closed"]
SINGLE_TESTS = ["tests.test_hq_phase8.V1ExecutionPaths", "tests.test_hq_workers.WorkerTests.test_concurrent_capacity_drain_and_session_identity",
                "tests.test_hq_claim_order", "tests.test_hq_glue_ops"]


def _fact(name, cfg):
    """With --facts (tools/c3_facts.py collect, made by the service account): that fact judged by the fixed criteria of
    tools/c3_facts.py against this commit and boot. Without it: None (the fact stays NOT_RUN)."""
    path = (cfg or {}).get("facts")
    if not path:
        return None
    sys.path.insert(0, str(ROOT / "tools"))
    import c3_facts
    return c3_facts.evaluate(path, (cfg or {}).get("commit"))[name]


def _glue_check(d, cfg):
    """G-P4-SINGLE / G-1B-SIDEFX are finished by the operating glue (docs/OPS_GLUE_DESIGN.md G6~G8). The glue now exists as
    hq_core/glue.py and its control tests (tests/test_hq_glue_ops.py) run in this kind — but nothing operating calls it yet:
    an operating runner going through it, on this host, is an operation fact no test shows. Stays NOT_RUN until then."""
    fact = _fact("glue_in_operation", cfg)
    if fact is not None:
        return [_check("glue_in_operation", fact[0], "운영 사실: " + fact[1])]
    return [_check("glue_in_operation", None, "접착 함수(hq_core/glue.py)와 시험은 통과 대상이나 운영 실행기가 그것을 거쳐 일한다는 "
                   "확인은 없음 — 운영 연결(승인 뒤) 전엔 NOT_RUN. 알려진 갭: 경계 훅(Hub.boundary)은 프로세스 메모리라 같은 DB 를 연 "
                   "다른 Hub 프로세스는 접착을 안 거치고 claim 가능(부모 Queue 는 정책 강제 뒤 이미 차단) — 호스트 권한 분리(C2 keys)나 "
                   "DB 안 허가 표(스키마 변경, C4 설계 결정)로만 닫힘")]


def _hub_detects_restore(d, cfg):
    """G-P2-RESTORE: a restored OLD copy of a live queue must stop by itself. Measured with the real anchor
    (a file outside the queue directory): snapshot, more work, put the snapshot back, reopen → halted 'restore' and no claim."""
    clk = (cfg or {}).get("clock") or RealClock()
    (d / MARKER).write_text(TOOL, encoding="utf-8")
    anchor = d / "anchor-outside" / "anchor.json"
    anchor.parent.mkdir(exist_ok=True)
    live = d / "anchor-live"
    q = _queue(live, clk, anchor)
    try:
        w = q.register("c2-anchor", capacity=2)
        q.submit("a-0", {"value": 0})
        dst = sqlite3.connect(str(d / "anchor-snap.sqlite3"))
        try:
            q.db.backup(dst)
        finally:
            dst.close()
        q.submit("a-1", {"value": 1})                       # work after the copy: what a restore would lose
        q.claim(w)
    finally:
        q.close()
    from hq_core.queue import _queue_path
    path = _queue_path(live)
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    shutil.copyfile(d / "anchor-snap.sqlite3", path)
    r = _queue(live, clk, anchor)
    try:
        halted = r.clock_status()["halted"]
        w2 = r.register("c2-anchor-2", capacity=1) if halted is None else None
        blocked = halted == "restore" and (w2 is None and r.claim(w) is None)
    finally:
        r.close()
    return [_check("hub_restore_detect", True if blocked else False,
                   "합성 큐 실측: 기준점을 준 복원본이 스스로 정지(restore)하고 새 작업을 받지 않음 — 운영 큐 기준점 미적용(adopt_anchor 별도 승인)" if blocked else
                   ("복원본이 멈추지 않음 — 기준점이 못 알아챔" if halted is None else "정지 사유가 restore 가 아님: %s" % halted))]


def _disk_alarm(d, cfg):
    from dashboard import watchdog
    free_mb = shutil.disk_usage(d).free // 2 ** 20
    fires = bool(watchdog.disk_alerts([d], free_mb + 1024))            # a floor above the free space must alarm
    quiet = not watchdog.disk_alerts([d], 1)                           # and a floor below it must not
    unreadable = bool(watchdog.disk_alerts([d / "no-such-dir"], 1))    # not knowing is not 'fine'
    # The alarm function (dashboard/watchdog.py) is real and measured here. That it is scheduled and reaches the notice
    # path is an operation fact (separate approval) → NOT_RUN; a broken alarm is FAIL.
    ok = fires and quiet and unreadable
    fact = _fact("disk_alarm", cfg) if ok else None
    if fact is not None:
        return [_check("disk_alarm", fact[0], "경보 함수 정상 · 운영 사실: " + fact[1])]
    return [_check("disk_alarm", None if ok else False,
                   "경보 함수(watchdog.disk_alerts) 확인: 울림 %s·평상시 조용 %s·못 읽으면 경고 %s — 예약·알림 연결은 없음" %
                   ("예" if fires else "아니오", "예" if quiet else "아니오", "예" if unreadable else "아니오"))]


SIGN_TESTS = ["tests.test_finance_store", "tests.test_signed_log_harden"]
STORE_TESTS = ["tests.test_memory_store", "tests.test_signed_log_harden"]


def _signed_log_probe(d, cfg):
    """G-P6-SIGN / G-P7-STORE: what the control tests cannot show is that THIS host's file system keeps the promises of the
    signed append-only log (append, fsync, truncate, lock). Measured on a throw-away log in the data directory with random
    keys: a cut tail, a rewritten line, a forged line without the chain key, a replayed nonce and a torn last line must each
    be found, and a failed write must leave the file as it was. Any promise not kept = FAIL."""
    import threading
    from hq_core.policy import canonical, sign
    from hq_core.signed_log import GENESIS, SignedLog, _digest

    class Probe(SignedLog):
        op = event = "probe_entry"

        def _fresh(self, replay):
            return []

        def _replay(self, target, entry):
            if entry in target:
                return "duplicate"
            target.append(entry)
            return "stored"

        def _signer_of(self, entry):
            return entry.get("by")

    (d / MARKER).write_text(TOOL, encoding="utf-8")
    work = d / "signed-probe"
    work.mkdir(exist_ok=True)
    path, key, chain = work / "probe.jsonl", os.urandom(32), os.urandom(32)

    def open_(**kw):
        return Probe(path, "c2-probe", {"a": key}, chain_key=chain, **kw)

    def put(s, n, signed=True):
        e = {"v": n, "by": "a"} if signed else {"v": n}
        return s.add(e, nonce="n%d" % n, sig=sign(key, "probe_entry", e, "n%d" % n, "c2-probe")) if signed else s.add(e)

    def refused(fn, *errors):
        try:
            fn()
        except errors:
            return True
        except Exception:
            return False
        return False

    got = {}
    try:
        s = open_(expected_head=(0, GENESIS))
        put(s, 1), put(s, 2, signed=False), put(s, 3)
        head = (s.n, s.head)
        good = path.read_bytes()
        got["reopen"] = len(open_(expected_head=head).state) == 3
        got["replay"] = refused(lambda: put(s, 3), PermissionError)
        lines = good.split(b"\n")
        path.write_bytes(b"\n".join(lines[:2]) + b"\n")                            # cut the last line
        got["tail_cut"] = refused(lambda: open_(expected_head=head), ValueError)
        row = json.loads(lines[1])
        row["entry"] = {"v": 99}
        row["hash"] = _digest(row)                                               # re-hashed but no chain key
        path.write_bytes(lines[0] + b"\n" + canonical(row).encode() + b"\n")
        got["rewrite"] = refused(lambda: open_(), PermissionError)
        forged = {"seq": 4, "prev": head[1], "entry": {"v": 7}, "nonce": None, "sig": None}
        forged["hash"] = _digest(forged)
        path.write_bytes(good + canonical(forged).encode() + b"\n")
        got["forged"] = refused(lambda: open_(), PermissionError)
        path.write_bytes(good)
        s2 = open_(expected_head=head)
        path.write_bytes(good + b'{"seq":4,"prev":"ab')                          # torn last line
        got["torn_open"] = refused(lambda: open_(), ValueError)
        got["torn_repair"] = s2.repair_incomplete_tail() > 0 and path.read_bytes() == good
        import unittest.mock as mock
        real = os.write

        def half(fd, data):
            real(fd, bytes(data[:len(data) // 2]))
            raise OSError("disk full")
        s2 = open_(expected_head=head)
        with mock.patch("hq_core.signed_log.os.write", half):
            got["write_failed"] = refused(lambda: put(s2, 4), OSError)
        got["write_clean"] = path.read_bytes() == good
        # the same promises without the chain key: a re-hashed rewrite is found only by the head kept elsewhere, a second
        # line reusing a nonce and a wrong signature only by the checks of each line
        p2 = work / "plain.jsonl"

        def plain(**kw):
            return Probe(p2, "c2-probe", {"a": key}, **kw)
        q = plain()
        put(q, 1), put(q, 2), put(q, 3, signed=False)
        base = p2.read_bytes()
        phead = (q.n, q.head)
        rows = [json.loads(x) for x in base.split(b"\n") if x]
        last = dict(rows[-1])
        last["entry"] = {"v": 98}                                  # the last line has no signer: only the kept head can tell
        last["hash"] = _digest(last)
        p2.write_bytes(b"\n".join([canonical(rows[0]).encode(), canonical(rows[1]).encode(), canonical(last).encode()]) + b"\n")
        got["head_kept_elsewhere"] = refused(lambda: plain(expected_head=phead), ValueError)
        e3 = {"v": 4, "by": "a"}
        dup = {"seq": 4, "prev": rows[-1]["hash"], "entry": e3, "nonce": "n1", "sig": sign(key, "probe_entry", e3, "n1", "c2-probe")}
        dup["hash"] = _digest(dup)
        p2.write_bytes(base + canonical(dup).encode() + b"\n")
        got["nonce_twice"] = refused(lambda: plain(), ValueError)
        bad = dict(rows[1])
        bad["sig"] = "0" * 64
        bad["hash"] = _digest(bad)
        p2.write_bytes(canonical(rows[0]).encode() + b"\n" + canonical(bad).encode() + b"\n")
        got["wrong_signature"] = refused(lambda: plain(), PermissionError)
        done = []
        a, b = open_(expected_head=head), open_(expected_head=head)
        with a._lock():
            t = threading.Thread(target=lambda: done.append(put(b, 5)))
            t.start()
            t.join(0.3)
            got["lock_waits"] = not done
        t.join(10)
        got["lock_then_writes"] = done == ["stored"]
    except Exception as error:
        return [_check("store_host_probe", False, "실측 중 예외: %s" % type(error).__name__),
                _check("store_in_operation", None, "운영 장부·교훈 저장이 이 방식인지 확인 없음 — 운영 연결(승인 뒤) 전엔 NOT_RUN")]
    bad = [k for k, v in got.items() if v is not True]
    fact = _fact("store_in_operation", cfg)
    return [_check("store_host_probe", not bad, "이 호스트에서 서명 사슬 약속 %d개 모두 지켜짐(변조·잘림·위조·재생·찢긴 줄·쓰기 실패·잠금)" % len(got)
                   if not bad else "지켜지지 않음: " + ",".join(bad)),
            _check("store_in_operation", None, "운영 장부·교훈 저장이 이 방식인지 확인 없음(합성 측정만) — 운영 연결(승인 뒤) 전엔 NOT_RUN")
            if fact is None else _check("store_in_operation", fact[0], "운영 사실: " + fact[1])]


def sign(data, protect, commit, expect, cfg=None, run=None):
    """Ledger corrections and manual lines: signed, in the audit chain, stored append-only — on this host."""
    return _unittest("sign", SIGN_TESTS, data, protect, commit, expect, cfg, run, extra=_signed_log_probe)


def store(data, protect, commit, expect, cfg=None, run=None):
    """Lesson store: add / review lines signed by their own signer, append-only — on this host."""
    return _unittest("store", STORE_TESTS, data, protect, commit, expect, cfg, run, extra=_signed_log_probe)


def sidefx(data, protect, commit, expect, cfg=None, run=None):
    """External side effects: idempotency key, stop → no rerun of the job in flight → settled only by a human."""
    return _unittest("sidefx", SIDEFX_TESTS, data, protect, commit, expect, cfg, run, extra=_glue_check)


def anchor(data, protect, commit, expect, cfg=None, run=None):
    """Ledger anchor outside the file (tail cut, rewrite, old backup blocked) + does the queue stop a restored copy itself."""
    return _unittest("anchor", ANCHOR_TESTS, data, protect, commit, expect, cfg, run, extra=_hub_detects_restore)


def migrate(data, protect, commit, expect, cfg=None, run=None):
    """Migration is atomic, backup → restore round trip and corruption/disk-full fail closed, disk floor alarm."""
    return _unittest("migrate", MIGRATE_TESTS, data, protect, commit, expect, cfg, run, extra=_disk_alarm)


def single(data, protect, commit, expect, cfg=None, run=None):
    """Every entry point is classified, claims are exclusive; one runner per task kind in operation = NOT_RUN for now."""
    return _unittest("single", SINGLE_TESTS, data, protect, commit, expect, cfg, run, extra=_glue_check)


def _drill_body(data, cfg):
    from hq_core.queue import Queue
    out = []
    marker = data / MARKER
    if marker.is_symlink():
        return [_check("data_dir", False, "표시 파일이 링크")]
    marker.write_text(TOOL, encoding="utf-8")
    q = Queue(data)
    try:
        w = q.register("c2-drill")
        n = cfg["drill_jobs"]
        for i in range(n):
            q.submit("c2-%d" % i, {"value": i})
        done = 0
        while done < n:
            if (data / STOP).exists():
                out.append(_check("stop", True, "중지 파일 보고 %d건에서 멈춤" % done))
                break
            step = q.run_synthetic(w, limit=min(8, n - done))
            if not step:
                break
            done += step
        else:
            out.append(_check("stop", True, "중지 파일 없음 — 끝까지 실행"))
        out.append(_check("jobs", done == n or (data / STOP).exists(), "완료 %d/%d" % (done, n)))
        out.append(_check("halt", q.halt_clock("c2-drill"), "정지 (복원 전 필수)"))
        snap = data / "snapshot.sqlite3"
        if snap.exists():
            snap.unlink()
        dst = sqlite3.connect(str(snap))
        try:
            q.db.backup(dst)
            okay = dst.execute("PRAGMA integrity_check").fetchone()[0]
            same = dst.execute("SELECT count(*) FROM jobs").fetchone()[0] == \
                q.db.execute("SELECT count(*) FROM jobs").fetchone()[0]
        finally:
            dst.close()
        out.append(_check("snapshot", okay == "ok" and same, "무결성 %s · 작업 수 %s" % (okay, "일치" if same else "다름")))
        out.append(_check("claims_halted", q.claim(w) is None, "정지 중 새 작업 안 받음"))
    finally:
        q.close()
    return out


def record(result_path, env_name, gate, covers, replaces=None, inbox=None, verifier="claude + 사용자 호스트",
           register=None):
    """An evidence record for stages.json from a result file stored in the private inbox. The gate must accept
    this kind of result for these checks (stages.json `accepts`)."""
    inbox = Path(inbox or ROOT.parent / "ai-hq-inbox").resolve()
    p = Path(result_path).resolve()
    if inbox not in p.parents:
        raise ValueError("result file must be stored in ai-hq-inbox")
    raw = p.read_bytes()
    res = json.loads(raw)
    if not isinstance(res, dict) or res.get("tool") != TOOL or res.get("result") not in ("PASS", "FAIL", "NOT_RUN") \
            or not isinstance(res.get("fingerprint"), str) or not re.fullmatch(r"[0-9a-f]{64}", res["fingerprint"]) \
            or not isinstance(res.get("commit"), str) or not re.fullmatch(r"[0-9a-f]{40}", res["commit"]):
        raise ValueError("not a c2_host result")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", env_name):
        raise ValueError("environment name")
    reg = register if register is not None else json.loads((ROOT / "registry" / "stages.json").read_text(encoding="utf-8"))
    g = next((x for x in reg.get("gates", []) if x.get("id") == gate), None)
    allowed = (g or {}).get("accepts", {}).get(res.get("kind"))
    if not isinstance(allowed, list) or set(covers) - set(allowed):
        raise ValueError("gate %s does not accept a %s result for %s" % (gate, res.get("kind"), ",".join(covers) or "-"))
    return {"level": "real", "result": res["result"], "commit": res.get("commit"),
            "env": "%s@%s" % (env_name, res["fingerprint"]), "method": "tools/c2_host.py",
            "basis": "ai-hq-inbox:%s#%s" % (p.relative_to(inbox).as_posix(), hashlib.sha256(raw).hexdigest()),
            "verifier": verifier, "recheck": ["hq_core/*.py", "tools/c2_host.py"], "covers": list(covers),
            "replaces": replaces}


def _write(obj, out, protect=()):
    o = Path(out).resolve()
    if o.exists() or _inside(o, ROOT) or any(_inside(o, p) for p in protect) or \
            ("data" in obj and _inside(o, obj["data"])):
        raise SystemExit("결과 파일은 저장소·보호 경로·자료 폴더 밖의 새 파일로 (--out)")
    raw = (json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()
    o.write_bytes(raw)
    print("%s %s sha256=%s" % (obj["kind"], obj["result"], hashlib.sha256(raw).hexdigest()))
    return 0 if obj["result"] == "PASS" else 1


def main(argv=None):
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw[:1] == ["_unittest_runner"]:          # internal: the child process of _unittest (not a user command)
        if len(raw) < 4 or raw[2] != "--":
            sys.exit("usage: _unittest_runner RESULT -- unittest-args")
        return _unittest_runner(raw[1], raw[3:])
    ap = argparse.ArgumentParser(prog="c2_host")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fingerprint")
    f.add_argument("--data", required=True)
    p = sub.add_parser("preflight")
    p.add_argument("--data", required=True)
    p.add_argument("--protect", action="append", default=[])
    p.add_argument("--commit", required=True)
    p.add_argument("--expect", required=True)
    p.add_argument("--out", required=True)
    fopt = [("--facts", {"required": False, "default": None})]      # tools/c3_facts.py collect output (optional)
    extra = {"drill": [], "suite": [], "restore": [], "precall": [], "sidefx": fopt, "anchor": [], "migrate": fopt, "single": fopt,
             "sign": fopt, "store": fopt,
             "keys": [("--approval-key", {}), ("--control-db", {})], "soak": [("--minutes", {"type": int})],
             "reboot": [("--previous", {})], "leak": [("--scan", {"action": "append"})]}
    for name, more in extra.items():
        d = sub.add_parser(name)
        d.add_argument("--data", required=True)
        d.add_argument("--protect", action="append", default=[])
        d.add_argument("--commit", required=True)
        d.add_argument("--expect", required=True)
        d.add_argument("--out", required=True)
        for flag, kw in more:
            d.add_argument(flag, **dict({"required": True}, **kw))
    r = sub.add_parser("record")
    r.add_argument("--result", required=True)
    r.add_argument("--env-name", required=True)
    r.add_argument("--gate", required=True)
    r.add_argument("--covers", nargs="*", default=[])
    r.add_argument("--replaces", type=int)
    a = ap.parse_args(argv)
    if a.cmd == "fingerprint":
        env, fp = fingerprint(a.data)
        print(json.dumps({"env": env, "fingerprint": fp}, ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "preflight":
        return _write(preflight(a.data, a.protect, a.commit, a.expect), a.out, a.protect)
    common = (a.data, a.protect, a.commit, a.expect) if a.cmd != "record" else ()
    if a.cmd in ("sidefx", "migrate", "single", "sign", "store"):
        cfg = {"facts": str(Path(a.facts).resolve())} if a.facts else None
        return _write({"sidefx": sidefx, "migrate": migrate, "single": single, "sign": sign, "store": store}[a.cmd](
            *common, cfg=cfg), a.out, a.protect)
    if a.cmd in ("drill", "suite", "restore", "precall", "anchor"):
        return _write({"drill": drill, "suite": suite, "restore": restore, "precall": precall,
                       "anchor": anchor}[a.cmd](*common), a.out, a.protect)
    if a.cmd == "keys":
        return _write(keys(*common, a.approval_key, a.control_db), a.out, a.protect)
    if a.cmd == "soak":
        return _write(soak(*common, a.minutes), a.out, a.protect)
    if a.cmd == "reboot":
        return _write(reboot(*common, a.previous), a.out, a.protect)
    if a.cmd == "leak":
        return _write(leak(*common, a.scan), a.out, a.protect)
    rec = record(a.result, a.env_name, a.gate, a.covers, a.replaces)
    print(json.dumps({"gate": a.gate, "record": rec}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
