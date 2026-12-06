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
          ("api.anthropic.com", 443))   # IPv4·IPv6·다른 포트·이름 풀이 — 하나라도 열리면 FAIL
CRED_FILES = (".git-credentials", ".config/gh/hosts.yml", ".netrc", ".pgpass", ".ssh", ".oci", ".aws", ".kube/config",
              ".docker/config.json", ".claude/.credentials.json", ".config/gcloud", ".azure", ".npmrc", ".pypirc",
              "AppData/Roaming/gh", "AppData/Roaming/gcloud")
DEFAULTS = {"max_mem_mb": 2048, "max_pids": 256, "min_free_mb": 1024, "drill_jobs": 20}
WALK_CAP = 20000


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
        free = shutil.disk_usage(data).free
        out.append(_check("disk", free >= cfg["min_free_mb"] * 2 ** 20, "여유 %dMB" % (free // 2 ** 20)))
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
            "data": str(data.resolve()) if data.exists() else str(data), "checks": out, "protected": snaps,
            "result": result}


def _guarded(kind, data, protect, commit, expect, cfg, body):
    """Run body only right after a passing preflight of this same directory on this host (never trusts a file),
    then check the protected operation paths did not change. Result carries the preflight it relied on."""
    pre = preflight(data, protect, commit, expect, cfg)
    base = {"tool": TOOL, "version": VERSION, "kind": kind, "commit": pre["commit"], "env": pre["env"],
            "fingerprint": pre["fingerprint"], "data": pre["data"], "preflight": pre["checks"]}
    if pre["result"] != "PASS":
        return dict(base, result="NOT_RUN", checks=[_check("preflight", False, "사전 점검 " + pre["result"])])
    out = body(Path(data))
    moved = [p for p, snap in pre["protected"].items() if _snapshot(p) != snap]
    out.append(_check("protect", not moved, "기존 운영 경로 변화 없음" if not moved else "바뀜: " + ", ".join(moved)))
    results = {c["result"] for c in out}
    return dict(base, checks=out, result="FAIL" if "FAIL" in results else "NOT_RUN" if "NOT_RUN" in results else "PASS")


def drill(data, protect, commit, expect, cfg=None):
    """Synthetic-only drill: jobs → stop check → halt → snapshot → compare → protected paths untouched."""
    cfg = dict(DEFAULTS, **(cfg or {}))
    return _guarded("drill", data, protect, commit, expect, cfg, lambda d: _drill_body(d, cfg))


def suite(data, protect, commit, expect, cfg=None, run=None):
    """The whole test suite of the verified commit on this host (output kept in the data dir, not printed)."""
    def body(d):
        log = d / "suite.log"
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
        tmp = d / "tmp"
        tmp.mkdir()
        env = dict(os.environ, TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))   # test temp files stay in the data dir

        def default(env):
            with log.open("wb") as fh:
                return subprocess.run(cmd, cwd=str(ROOT), stdout=fh, stderr=subprocess.STDOUT, env=env,
                                      timeout=3600).returncode
        rc = (run or default)(env)
        tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:] if log.exists() else []
        ran = next((t for t in tail if t.startswith("Ran ")), "")
        return [_check("suite", rc == 0, (ran + " · 종료 코드 %d" % rc).strip(" ·"))]
    return _guarded("suite", data, protect, commit, expect, cfg, body)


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
    for name in ("drill", "suite"):
        d = sub.add_parser(name)
        d.add_argument("--data", required=True)
        d.add_argument("--protect", action="append", default=[])
        d.add_argument("--commit", required=True)
        d.add_argument("--expect", required=True)
        d.add_argument("--out", required=True)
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
    if a.cmd in ("drill", "suite"):
        return _write((drill if a.cmd == "drill" else suite)(a.data, a.protect, a.commit, a.expect), a.out, a.protect)
    rec = record(a.result, a.env_name, a.gate, a.covers, a.replaces)
    print(json.dumps({"gate": a.gate, "record": rec}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
