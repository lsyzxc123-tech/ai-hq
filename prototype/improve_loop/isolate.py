"""샌드박스 시험 실행 격리 (Linux 전용, 비루트 사용자 네임스페이스): 네트워크 없음 + 파일 경계(필요한 시스템 경로 읽기 전용 + 작업 폴더 + 빈 /tmp 만 보임).
호스트의 홈·저장소·자격증명 파일·/etc 는 보이지 않고, /proc 은 새 PID 네임스페이스 것만 보인다. 경계를 만들 수 없으면 **실행하지 않는다**(available() 거짓 → 호출자가 중단).
한계: 같은 커널을 쓰는 네임스페이스라 커널 취약점·CPU/메모리 소비는 못 막는다(rlimit 으로 일부만). 신뢰 못 할 코드를 돌리는 보증이 아니라
'실수로 호스트 파일·네트워크를 만지지 않게' 하는 층이다."""
import os
import subprocess
import sys

try:                      # 유닉스 전용 모듈. 윈도에선 없어도 가져올 수 있어야 한다(그 환경에선 available() 가 거짓)
    import resource
except ImportError:
    resource = None

_OK = None
SYSTEM_DIRS = ("bin", "sbin", "lib", "lib64", "lib32")


def _under_usr(p):
    return os.path.realpath(p).startswith("/usr/")


def available():
    global _OK
    if _OK is None:
        _OK = False
        if sys.platform.startswith("linux") and _under_usr(sys.executable):
            try:
                with __import__("tempfile").TemporaryDirectory() as d:
                    r = run(d, ["python3", "-I", "-c", "import os,sys; sys.exit(0 if not os.path.exists('/home') and not os.path.exists('/etc') else 3)"], timeout=20, _probe=True)
                    _OK = r.returncode == 0
            except Exception:
                _OK = False
    return _OK


def run(workdir, argv, timeout=120, env=None, ro_binds=None, _probe=False):
    """workdir 를 /work 로 보이게 하고 argv 를 격리 안에서 실행. ro_binds={"/안쪽경로": 호스트경로} 는 읽기 전용으로 추가 노출.
    안 되면 예외(대체 실행 없음)."""
    if not _probe and not available():
        raise RuntimeError("ISOLATION_UNAVAILABLE")
    if not str(workdir).startswith("/"):
        raise ValueError("절대 경로만")
    me = os.path.abspath(__file__)
    ro = [f"{k}={v}" for k, v in (ro_binds or {}).items()]
    for k in (ro_binds or {}):
        if not k.startswith("/") or k.split("/")[1] in ("usr", "work", "tmp", "dev", "bin", "sbin", "lib", "lib64", "lib32"):
            raise ValueError("ro_binds 안쪽 경로가 시스템·작업 경로와 겹침")
    import shutil
    import tempfile
    root = tempfile.mkdtemp(prefix="iso-root.")      # 마운트는 네임스페이스 안에서만 생김. 호스트에는 빈 디렉터리만 남으므로 끝나면 지움
    cmd = ["unshare", "-rnmpf", "--propagation", "private", sys.executable, "-I", me, "--enter", str(workdir), "--root", root,
           *sum([["--ro", x] for x in ro], []), "--", *argv]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env or {"PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
                              preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)) if resource else None)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _mount(*a):
    subprocess.run(["mount", *a], check=True, capture_output=True)


def _enter(workdir, argv, root, ro=()):
    _mount("-t", "tmpfs", "-o", "mode=755", "tmpfs", root)
    for d in ("usr", "work", "tmp", "dev", "old", "proc"):
        os.makedirs(f"{root}/{d}")
    _mount("--rbind", "/usr", f"{root}/usr"); _mount("-o", "remount,bind,ro,nosuid", f"{root}/usr")
    for d in SYSTEM_DIRS:
        if os.path.islink(f"/{d}"):
            os.symlink(os.readlink(f"/{d}"), f"{root}/{d}")
        elif os.path.isdir(f"/{d}"):
            os.makedirs(f"{root}/{d}"); _mount("--rbind", f"/{d}", f"{root}/{d}"); _mount("-o", "remount,bind,ro,nosuid", f"{root}/{d}")
    _mount("--bind", workdir, f"{root}/work")
    for x in ro:
        inner, host = x.split("=", 1)
        os.makedirs(f"{root}{inner}"); _mount("--bind", host, f"{root}{inner}"); _mount("-o", "remount,bind,ro,nosuid", f"{root}{inner}")
    _mount("-t", "tmpfs", "-o", "size=64m", "tmpfs", f"{root}/tmp")
    for n in ("null", "urandom"):
        open(f"{root}/dev/{n}", "w").close(); _mount("--bind", f"/dev/{n}", f"{root}/dev/{n}")
    _mount("-t", "proc", "-o", "nosuid,nodev,noexec", "proc", f"{root}/proc")        # 새 PID 네임스페이스의 /proc (호스트 프로세스는 안 보임; 도구가 중첩 unshare 를 쓰려면 필요)
    os.chdir(root)
    subprocess.run(["pivot_root", ".", "old"], check=True)
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.umount2(b"/old", 2) != 0:
        raise OSError(ctypes.get_errno(), "umount old root")
    os.rmdir("/old")
    os.chdir("/work")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NPROC, (512, 512))
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
    os.execvpe(argv[0], argv, env)


if __name__ == "__main__" and len(sys.argv) > 3 and sys.argv[1] == "--enter":
    i = sys.argv.index("--")
    _enter(sys.argv[2], sys.argv[i + 1:], sys.argv[sys.argv.index("--root") + 1], [sys.argv[k + 1] for k in range(3, i) if sys.argv[k] == "--ro"])
