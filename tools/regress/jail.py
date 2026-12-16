"""시험 실행 격리 (Linux 전용, 표준 라이브러리만). `unshare -rnm` 안에서 임시 루트를 만들고 chroot 한다.
보이는 것: 시스템 폴더(/usr /lib /lib64 /bin /sbin)와 파이썬 설치 폴더(모두 읽기 전용), 시험용 복사본(/w, 쓰기 가능),
빈 /tmp·/home, /dev/null·/dev/urandom. 안 보이는 것: 호스트의 나머지 전부(/home /root /etc /var /tmp 의 다른 파일, 토큰·SSH 설정).
네트워크 없음. 만들 수 없으면 실행하지 않는다(대체 경로 없음). 같은 커널을 쓰므로 커널 취약점 탈출·CPU/메모리 소모는 못 막는다."""
import os, shlex, signal, subprocess, sys, tempfile, time

SYSTEM_DIRS = ('/usr', '/lib', '/lib64', '/bin', '/sbin')
RO_MARK = 'RO_FAIL'

def _py_dirs():
    """파이썬 실행·pytest 임포트에 필요한 설치 폴더 중 시스템 폴더 밖에 있는 것."""
    cands = {os.path.realpath(p) for p in (sys.prefix, sys.base_prefix, sys.exec_prefix)}
    try:
        import importlib.util
        sp = importlib.util.find_spec('pytest')
        if sp and sp.origin: cands.add(os.path.dirname(os.path.dirname(os.path.realpath(sp.origin))))
    except Exception: pass
    out = []
    for d in sorted(cands):
        if d == '/' or any(d == s or d.startswith(s + '/') for s in SYSTEM_DIRS): continue
        out.append(d)
    return out

def _script(root, work, argv):
    ro = [d for d in (*SYSTEM_DIRS, *_py_dirs()) if os.path.isdir(d)]
    lines = ['set -e', f'R={shlex.quote(root)}']
    for d in ro:
        q = shlex.quote(d)
        lines += [f'mkdir -p "$R"{q}', f'mount --rbind {q} "$R"{q}', f'mount -o remount,ro,bind "$R"{q} || echo {RO_MARK} >&2']
    lines += ['mkdir -p "$R/w" "$R/tmp" "$R/home" "$R/dev"',
              f'mount --bind {shlex.quote(work)} "$R/w"',
              'touch "$R/dev/null" "$R/dev/urandom"', 'mount --bind /dev/null "$R/dev/null"', 'mount --bind /dev/urandom "$R/dev/urandom"',
              'export -n R']
    inner = ['/usr/bin/env', '-i', 'PATH=/usr/local/bin:/usr/bin:/bin', 'HOME=/home', 'TMPDIR=/tmp',
             'PYTHONDONTWRITEBYTECODE=1', 'LANG=C.UTF-8', sys.executable, *argv]
    lines.append('exec chroot "$R" ' + ' '.join(shlex.quote(a) for a in inner))
    return '\n'.join(lines)

def run(work, argv, timeout):
    """work(시험용 복사본 폴더)를 /w 로 보이게 하고 argv(파이썬 인자)를 격리 안에서 실행. (종료코드|'timeout'|'jail_fail', 출력) 반환.
    파이썬 코드는 /w 를 현재 폴더로 시작해야 하므로 호출자가 -c 로 chdir 한다."""
    tmp = tempfile.mkdtemp(prefix='jail_')
    root = os.path.join(tmp, 'root'); os.makedirs(root)
    try:
        p = subprocess.Popen(['unshare', '-rnm', '--propagation', 'private', 'bash', '-c', _script(root, work, argv)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try: os.killpg(p.pid, signal.SIGKILL)
            except Exception: pass
            p.communicate(); return 'timeout', ''
        if RO_MARK in err: return 'jail_fail', 'read-only remount failed'
        return p.returncode, out + err
    except Exception as e:
        return 'jail_fail', type(e).__name__
    finally:
        subprocess.run(['rm', '-rf', tmp], capture_output=True)

_OK = None
def available(refresh=False):
    """격리가 실제로 성립하는지 한 번 확인한다: 호스트 파일이 안 보이고, 시스템 폴더에 쓸 수 없고, 네트워크가 없고, 복사본만 쓸 수 있어야 통과."""
    global _OK
    if _OK is not None and not refresh: return _OK
    if sys.platform != 'linux': _OK = (False, 'linux 아님'); return _OK
    outside = tempfile.mkdtemp(prefix='jail_out_'); work = tempfile.mkdtemp(prefix='jail_w_')
    secret = os.path.join(outside, 'host_secret.txt'); open(secret, 'w').write('x')
    code = ('import os, socket, sys\n'
            'os.chdir("/w")\n'
            f'bad = []\n'
            f'if os.path.exists({secret!r}): bad.append("host_file_visible")\n'
            'for p in ("/home/user", "/root", "/etc/passwd"):\n'
            '    if os.path.exists(p): bad.append("visible:" + p)\n'
            'try:\n    open("/usr/jail_write_probe", "w").close(); bad.append("usr_writable")\nexcept OSError: pass\n'
            'try:\n    s = socket.socket(); s.settimeout(1)\n    if s.connect_ex(("1.1.1.1", 53)) == 0: bad.append("network")\nexcept OSError: pass\n'
            'open("/w/ok.txt", "w").write("1")\n'
            'print("BAD:" + ",".join(bad) if bad else "JAIL_OK")\n')
    try:
        rc, out = run(work, ['-c', code], 30)
        ok = rc == 0 and 'JAIL_OK' in out and os.path.exists(os.path.join(work, 'ok.txt'))
        _OK = (ok, 'ok' if ok else f'probe 실패: {str(out).strip()[-200:] or rc}')
    finally:
        for d in (outside, work): subprocess.run(['rm', '-rf', d], capture_output=True)
    return _OK

def pytest_argv(tests):
    return ['-c', 'import os, sys\nos.chdir("/w")\nimport pytest\nsys.exit(pytest.main(%r))' % (
        ['-x', '-q', '-p', 'no:cacheprovider', '--no-header', *tests],)]
