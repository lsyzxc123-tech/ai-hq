"""시험 실행 격리 (Linux 전용, 표준 라이브러리만). `unshare -rnm` 안에서 임시 루트를 만들고 chroot 한다.
보이는 것: 고정된 시스템 폴더(/usr /lib /lib64 /bin /sbin, 읽기 전용·비재귀 바인드; 실행 환경에 따라 늘어나지 않음), 시험용 복사본(/w, 쓰기 가능),
빈 /tmp·/home, /dev/null·/dev/urandom. 안 보이는 것: 호스트의 나머지 전부(/home /root /etc /var /tmp 의 다른 파일, 토큰·SSH 설정).
네트워크 없음. 만들 수 없으면 실행하지 않는다(대체 경로 없음). 같은 커널을 쓰므로 커널 취약점 탈출·CPU/메모리 소모는 못 막는다."""
import os, shlex, signal, subprocess, sys, tempfile, time

SYSTEM_DIRS = ('/usr', '/lib', '/lib64', '/bin', '/sbin')
RO_MARK = 'RO_FAIL'

def _runtime_ok():
    """노출 경로는 실행 환경과 무관하게 SYSTEM_DIRS 로 고정한다. 파이썬 실행 파일과 pytest 가 그 안에 없으면
    (가상환경·홈 폴더 설치 등) 폴더를 더 노출하지 않고 격리를 쓸 수 없다고 답한다."""
    import importlib.util
    paths = [os.path.realpath(sys.executable)]
    try:
        sp = importlib.util.find_spec('pytest')
        if sp and sp.origin: paths.append(os.path.realpath(sp.origin))
    except Exception: return False, 'pytest 없음'
    if len(paths) < 2: return False, 'pytest 없음'
    for p in paths:
        if not any(p == d or p.startswith(d + '/') for d in SYSTEM_DIRS):
            return False, f'실행 환경이 고정 노출 폴더 밖: {p}'
    return True, 'ok'

READY = 'JAIL_READY'

def _script(root, work, argv):
    ro = [d for d in SYSTEM_DIRS if os.path.isdir(d)]
    lines = ['set -e', f'R={shlex.quote(root)}']
    for d in ro:
        q = shlex.quote(d)
        # 하위 마운트를 끌고 오지 않도록 비재귀 바인드 + 읽기 전용 재마운트. 어느 단계든 실패하면 set -e 로 시험 시작 전에 끝난다.
        lines += [f'mkdir -p "$R"{q}', f'mount --bind {q} "$R"{q}', f'mount -o remount,ro,bind "$R"{q}',
                  f'if touch "$R"{q}/.jail_write_probe 2>/dev/null; then echo {RO_MARK} >&2; exit 97; fi']
    lines += ['mkdir -p "$R/w" "$R/tmp" "$R/home" "$R/dev"',
              f'mount --bind {shlex.quote(work)} "$R/w"',
              'touch "$R/dev/null" "$R/dev/urandom"', 'mount --bind /dev/null "$R/dev/null"', 'mount --bind /dev/urandom "$R/dev/urandom"',
              f'echo {READY} >&2']          # 여기까지 오지 못하면 시험 코드는 한 줄도 실행되지 않은 것
    inner = ['/usr/bin/env', '-i', 'PATH=/usr/local/bin:/usr/bin:/bin', 'HOME=/home', 'TMPDIR=/tmp',
             'PYTHONDONTWRITEBYTECODE=1', 'LANG=C.UTF-8', sys.executable, *argv]
    lines.append('exec chroot "$R" ' + ' '.join(shlex.quote(a) for a in inner))
    return '\n'.join(lines)

def run(work, argv, timeout, require=None):
    """work(시험용 복사본 폴더)를 /w 로 보이게 하고 argv(파이썬 인자)를 격리 안에서 실행. (종료코드|'timeout'|'jail_fail', 출력) 반환.
    파이썬 코드는 /w 를 현재 폴더로 시작해야 하므로 호출자가 -c 로 chdir 한다.
    require: 실행기가 초기화를 마쳤다는 일회용 표식. 출력에 없으면 실행기·pytest 초기화 실패이므로 jail_fail (시험 결과가 아님)."""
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
            out, err = p.communicate()
            if require is not None and require not in (out or '') + (err or ''):
                return 'jail_fail', 'runner init timeout'          # 초기화 도중 멈춘 것은 시험이 아니라 실행기 문제
            return 'timeout', ''
        if READY not in err or RO_MARK in err:       # 격리 설정이 끝나지 않았다 = 시험은 시작되지 않았다
            return 'jail_fail', err.strip()[-200:] or f'rc={p.returncode}'
        err = err.replace(READY + '\n', '')
        if require is not None and require not in out + err:    # 표식 이후라도 실행기 시작·pytest 초기화가 실패하면 시험 결과로 세지 않는다
            return 'jail_fail', ('runner init failed: ' + (out + err).strip()[-200:])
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
    ok, why = _runtime_ok()
    if not ok: _OK = (False, why); return _OK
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
    """(파이썬 인자, 일회용 표식). 표식은 pytest 세션이 실제로 시작됐을 때(pytest_sessionstart)만 stderr 에 찍힌다.
    이 표식이 없으면 chroot·파이썬 실행·pytest 임포트·설정 중 하나가 실패한 것이다."""
    import secrets
    token = 'RUNNER_INIT_' + secrets.token_hex(8)
    code = ('import os, sys\nos.chdir("/w")\nimport pytest\n'
            'class _Probe:\n    def pytest_sessionstart(self, session):\n        sys.stderr.write(%r + "\\n"); sys.stderr.flush()\n'
            'sys.exit(pytest.main(%r, plugins=[_Probe()]))' % (token, ['-x', '-q', '-p', 'no:cacheprovider', '--no-header', *tests]))
    return ['-c', code], token
