"""C2 실제 호스트 격리 검증 도구 (Claude, 2026-12-07, 사용자 Phase 8 검토 반영).

C2 = 실제 호스트에서 실데이터·실모델·외부 연결·운영 비밀값 없이 합성 자료로만 돌려 보는 단계.
이 도구는 그 호스트가 격리돼 있는지 확인하고(preflight), 합성 자료로 정지·스냅샷·대조 훈련을 하고(drill),
환경 지문을 내고(fingerprint), 결과 파일로 stages.json 증거 기록을 만든다(record). 절차는
docs/C2_HOST_RUNBOOK.md. 네트워크에 연결하지 않고(차단 확인용 연결 시도만), 비밀값을 읽거나 출력하지 않는다
(환경 변수는 이름만 본다). 결과가 PASS 가 아니면 다음 단계로 가지 않는다 — NOT_RUN 은 PASS 가 아니다.

  python tools/c2_host.py fingerprint --data DIR
  python tools/c2_host.py preflight --data DIR --protect PATH [--protect PATH] --commit SHA --expect DIGEST --out FILE
  python tools/c2_host.py drill --data DIR --preflight FILE --out FILE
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
SENSITIVE = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|PRIVATE|API_?KEY|ACCESS_?KEY|AUTH|COOKIE|SESSION", re.I)
TEST_PREFIX = "HQ_TEST_"            # test-only names are allowed (their values are never read)
PROXY = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
PROBES = (("1.1.1.1", 443), ("8.8.8.8", 53), ("github.com", 443), ("api.anthropic.com", 443))
CRED_FILES = (".git-credentials", ".config/gh/hosts.yml", ".netrc", ".ssh/id_rsa", ".ssh/id_ed25519",
              ".ssh/id_ecdsa", ".oci/config", ".aws/credentials", ".docker/config.json")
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
    """Shape of a protected path (count, bytes, newest mtime) without reading contents."""
    p = Path(path)
    if not p.exists():
        return {"exists": False}
    n = size = newest = 0
    items = [p] if p.is_file() else (x for x in p.rglob("*"))
    for x in items:
        if n >= WALK_CAP:
            break
        try:
            st = x.lstat()
        except OSError:
            continue
        n += 1
        size += st.st_size
        newest = max(newest, st.st_mtime_ns)
    return {"exists": True, "files": n, "bytes": size, "newest": newest}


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
        extra = sorted(x.name for x in data.iterdir() if x.name not in (MARKER,))
        marker = (data / MARKER).is_file()
        fresh = not extra and (marker or not any(data.iterdir()))
        out.append(_check("data_dir", fresh, "전용 빈 폴더" if fresh else "다른 파일 있음: %d개" % len(extra)))
    # 2 existing operations are out of reach
    bad = [str(p) for p in protect if _inside(data, p) or _inside(p, data)] + \
          ([str(ROOT)] if data.exists() and _inside(data, ROOT) else [])
    out.append(_check("protect", bool(protect) and not bad,
                      "보호 경로 %d개와 분리" % len(protect) if protect and not bad else
                      "보호 경로를 하나 이상 지정" if not protect else "겹침: " + ", ".join(bad)))
    # 3 outbound network blocked (connection attempts only; nothing is sent)
    proxies = [k for k in PROXY if os.environ.get(k)]
    reached = ["%s:%d" % hp for hp in PROBES if CONNECT(*hp)]
    out.append(_check("network", not proxies and not reached,
                      "외부 연결 차단" if not proxies and not reached else
                      "열림: " + ", ".join(proxies + reached)))
    # 4 no operating credentials on the host (names only; values never read)
    names = sorted(k for k in os.environ if SENSITIVE.search(k) and not k.startswith(TEST_PREFIX))
    files = [f for f in CRED_FILES if (HOME() / f).exists()]
    out.append(_check("credentials", not names and not files,
                      "운영 비밀값 없음 (시험 키는 도구가 매번 새로 만듦)" if not names and not files else
                      "있음: " + ", ".join(names + files)))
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
    dirty = _git("status", "--porcelain", "--", "hq_core", "tools")
    digest = integrity.manifest_digest(integrity.manifest(ROOT))
    out.append(_check("integrity", head == commit and dirty == "" and digest == expect,
                      "커밋 %s · 변경 %s · 지문 %s" % ("일치" if head == commit else "다름",
                                                   "없음" if dirty == "" else "있음", "일치" if digest == expect else "다름")))
    env, fp = fingerprint(data)
    results = {c["result"] for c in out}
    result = "FAIL" if "FAIL" in results else "NOT_RUN" if "NOT_RUN" in results else "PASS"
    return {"tool": TOOL, "version": VERSION, "kind": "preflight", "commit": head, "env": env, "fingerprint": fp,
            "checks": out, "protected": {str(p): _snapshot(p) for p in protect}, "result": result}


def drill(data, pre, cfg=None):
    """Synthetic-only drill on the isolated host: jobs → stop check → halt → snapshot → compare → protected
    paths untouched. Refuses unless the preflight on this host passed with the same fingerprint."""
    cfg = dict(DEFAULTS, **(cfg or {}))
    data = Path(data)
    env, fp = fingerprint(data)
    if pre.get("result") != "PASS" or pre.get("fingerprint") != fp or pre.get("tool") != TOOL:
        return {"tool": TOOL, "version": VERSION, "kind": "drill", "result": "NOT_RUN", "fingerprint": fp,
                "checks": [_check("preflight", False, "같은 환경의 사전 점검 PASS 없음")]}
    from hq_core.queue import Queue
    out = []
    (data / MARKER).write_text(TOOL, encoding="utf-8")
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
    moved = [p for p, s in pre.get("protected", {}).items() if _snapshot(p) != s]
    out.append(_check("protect", not moved, "기존 운영 경로 변화 없음" if not moved else "바뀜: " + ", ".join(moved)))
    results = {c["result"] for c in out}
    return {"tool": TOOL, "version": VERSION, "kind": "drill", "commit": pre.get("commit"), "env": env,
            "fingerprint": fp, "checks": out, "result": "FAIL" if "FAIL" in results else "PASS"}


def record(result_path, env_name, gate, covers, replaces=None, inbox=None, verifier="claude + 사용자 호스트"):
    """An evidence record for stages.json from a result file stored in the private inbox."""
    inbox = Path(inbox or ROOT.parent / "ai-hq-inbox").resolve()
    p = Path(result_path).resolve()
    if inbox not in p.parents:
        raise ValueError("result file must be stored in ai-hq-inbox")
    raw = p.read_bytes()
    res = json.loads(raw)
    if res.get("tool") != TOOL or res.get("result") not in ("PASS", "FAIL", "NOT_RUN"):
        raise ValueError("not a c2_host result")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", env_name):
        raise ValueError("environment name")
    return {"level": "real", "result": res["result"], "commit": res.get("commit"),
            "env": "%s@%s" % (env_name, res["fingerprint"]), "method": "tools/c2_host.py",
            "basis": "ai-hq-inbox:%s#%s" % (p.relative_to(inbox).as_posix(), hashlib.sha256(raw).hexdigest()),
            "verifier": verifier, "recheck": ["hq_core/*.py", "tools/c2_host.py"], "covers": list(covers),
            "replaces": replaces}


def _write(obj, out):
    raw = (json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()
    Path(out).write_bytes(raw)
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
    d = sub.add_parser("drill")
    d.add_argument("--data", required=True)
    d.add_argument("--preflight", required=True)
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
        return _write(preflight(a.data, a.protect, a.commit, a.expect), a.out)
    if a.cmd == "drill":
        return _write(drill(a.data, json.loads(Path(a.preflight).read_text(encoding="utf-8"))), a.out)
    rec = record(a.result, a.env_name, a.gate, a.covers, a.replaces)
    print(json.dumps({"gate": a.gate, "record": rec}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
