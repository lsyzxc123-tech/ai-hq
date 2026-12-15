"""결함 삽입(mutation) 시험: 소스 파일에 작은 결함을 하나씩 넣고, 그 파일을 덮는 시험이 잡아내는지 본다.
원본 저장소는 건드리지 않고 임시 복사본에서만 고친다. 결과: killed / survived / timeout / equivalent_skipped.
survived = 시험이 결함을 못 잡음(= 그 줄은 실제로는 보호되지 않음). 점수 = killed / (killed+survived)."""
import ast, copy, os, random, re, shutil, subprocess, sys, tempfile, time
from catalog import build

CMP = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt,
       ast.Is: ast.IsNot, ast.IsNot: ast.Is, ast.In: ast.NotIn, ast.NotIn: ast.In}
ARITH = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.FloorDiv: ast.Mult}

def sites(tree):
    """(종류, 노드 순번) 목록. 노드 순번은 ast.walk 순서."""
    out = []
    for i, n in enumerate(ast.walk(tree)):
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in CMP: out.append(('cmp', i))
        elif isinstance(n, ast.BoolOp): out.append(('bool', i))
        elif isinstance(n, ast.BinOp) and type(n.op) in ARITH: out.append(('arith', i))
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not): out.append(('not', i))
        elif isinstance(n, ast.Constant) and isinstance(n.value, bool): out.append(('bool_const', i))
        elif isinstance(n, ast.Constant) and type(n.value) is int and n.value not in (0, 1) : out.append(('int', i))
        elif isinstance(n, ast.Return) and n.value is not None and not (isinstance(n.value, ast.Constant) and n.value.value is None): out.append(('ret_none', i))
    return out

def apply(tree, kind, idx):
    t = copy.deepcopy(tree)
    n = list(ast.walk(t))[idx]
    if kind == 'cmp': n.ops[0] = CMP[type(n.ops[0])]()
    elif kind == 'bool': n.op = ast.Or() if isinstance(n.op, ast.And) else ast.And()
    elif kind == 'arith': n.op = ARITH[type(n.op)]()
    elif kind == 'not':
        # not x -> x  : 부모를 찾아 바꾼다
        for p in ast.walk(t):
            for fld, v in ast.iter_fields(p):
                if v is n: setattr(p, fld, n.operand); return ast.fix_missing_locations(t)
                if isinstance(v, list):
                    for j, e in enumerate(v):
                        if e is n: v[j] = n.operand; return ast.fix_missing_locations(t)
    elif kind == 'bool_const': n.value = not n.value
    elif kind == 'int': n.value = n.value + 1
    elif kind == 'ret_none': n.value = ast.Constant(value=None)
    return ast.fix_missing_locations(t)

SAFE_ENV = ('PATH', 'LANG', 'LC_ALL', 'SYSTEMROOT', 'TEMP', 'TMP', 'TMPDIR')
SECRET_NAME = re.compile(r'(\.env|secret|token|credential|passw|\.pem$|\.key$|id_rsa|\.netrc)', re.I)

def clean_env(home):
    """호출자 환경을 넘기지 않는다: 허용 목록 변수만, HOME 은 빈 임시 폴더. (비밀값·gh 토큰·SSH 설정이 시험 코드에 닿지 않게)"""
    env = {k: os.environ[k] for k in SAFE_ENV if k in os.environ}
    env.update(HOME=home, USERPROFILE=home, PYTHONDONTWRITEBYTECODE='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return env

class TrackedListUnavailable(Exception):
    pass

def copy_tracked(root, work):
    """git 이 추적하는 파일만 복제한다. 추적 목록을 못 얻으면(git 저장소 아님·git 실패) 일반 파일 순회로 대체하지 않고 중단한다
    (대체하면 미추적 파일·비밀이 복사본에 들어가 '추적 파일만' 약속이 깨진다)."""
    try:
        out = subprocess.run(['git', '-C', root, '-c', 'core.quotepath=false', 'ls-files', '-z'],
                             capture_output=True, text=True, check=True, timeout=60).stdout
    except Exception as e:
        raise TrackedListUnavailable(type(e).__name__)
    n_skip = 0
    for f in (x for x in out.split('\0') if x):
        if SECRET_NAME.search(f): n_skip += 1; continue
        src = os.path.join(root, f)
        if not os.path.isfile(src) or os.path.islink(src): continue
        dst = os.path.join(work, f); os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    return n_skip

_NETNS = None
def netns_available():
    """네트워크 없는 사용자 네임스페이스(unshare -rn)로 명령을 돌릴 수 있는지 한 번 확인."""
    global _NETNS
    if _NETNS is None:
        try: _NETNS = subprocess.run(['unshare', '-rn', 'true'], capture_output=True, timeout=10).returncode == 0
        except Exception: _NETNS = False
    return _NETNS

def run_tests(root, tests, timeout):
    env = clean_env(os.path.join(os.path.dirname(root), 'home'))
    t0 = time.time()
    try:
        pre = ['unshare', '-rn'] if netns_available() else []     # 시험 실행은 네트워크 없이(가능할 때)
        r = subprocess.run([*pre, sys.executable, '-m', 'pytest', '-x', '-q', '-p', 'no:cacheprovider', '--no-header', *tests],
                           cwd=root, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, time.time() - t0
    except subprocess.TimeoutExpired:
        return 'timeout', time.time() - t0

def run(root, target, max_mutants=20, seed=1, timeout=60, tests=None, c=None, allow_no_netns=False):
    c = c or build(root)
    if target not in c['by_source']: return {'target': target, 'status': 'NOT_A_SOURCE'}
    if not tests:
        stem = os.path.splitext(os.path.basename(target))[0]
        pool = c['direct'].get(target) or c['by_source'][target]
        # 파일 이름이 겹치는 시험(test_<이름>)을 먼저: 가나다순 앞쪽 8개만 쓰면 정작 그 모듈 시험이 빠진다
        pool = sorted(pool, key=lambda t: (stem not in t, t))
        tests = pool[:10]
    if not tests: return {'target': target, 'status': 'NO_TESTS'}
    if not netns_available() and not allow_no_netns:
        return {'target': target, 'status': 'ISOLATION_UNAVAILABLE', 'why': '네트워크 차단(unshare -rn) 불가 — allow_no_netns=True 로 명시해야 격리 없이 실행'}
    tmp = tempfile.mkdtemp(prefix='mut_')
    work = os.path.join(tmp, 'w')
    os.makedirs(work); os.makedirs(os.path.join(tmp, 'home'))
    try: copy_tracked(root, work)
    except TrackedListUnavailable as e:
        shutil.rmtree(tmp, ignore_errors=True)
        return {'target': target, 'status': 'TRACKED_LIST_UNAVAILABLE', 'why': str(e)}
    try:
        # 기준선: 시험 파일마다 따로 돌려, 원본에서 이미 실패하는 파일(예: 의존 패키지 없음)은 빼고 알린다
        good, env_fail, secs = [], [], 0.0
        for tf in tests:
            rc, sec = run_tests(work, [tf], timeout * 3)
            (good if rc == 0 else env_fail).append(tf); secs += sec
        if not good: return {'target': target, 'status': 'BASELINE_FAIL', 'tests': tests, 'baseline_failed': env_fail}
        tests = good
        path = os.path.join(work, target)
        orig = open(path, encoding='utf-8').read()
        tree = ast.parse(orig)
        ss = sites(tree)
        random.Random(seed).shuffle(ss)
        res = {'killed': 0, 'survived': 0, 'timeout': 0, 'skipped': 0, 'survivors': []}
        tmo = max(10, min(timeout, int(secs * 4) + 5))
        for kind, i in ss[:max_mutants]:
            try: src = ast.unparse(apply(tree, kind, i))
            except Exception: res['skipped'] += 1; continue
            if ast.unparse(tree) == src: res['skipped'] += 1; continue
            node = list(ast.walk(tree))[i]
            open(path, 'w', encoding='utf-8').write(src)
            rc, _ = run_tests(work, tests, tmo)
            if rc == 'timeout': res['timeout'] += 1       # 무한 루프 = 잡힌 것으로 보지만 따로 센다
            elif rc == 0:
                res['survived'] += 1; res['survivors'].append(f'{kind}@L{getattr(node, "lineno", "?")}')
            else: res['killed'] += 1
        open(path, 'w', encoding='utf-8').write(orig)
        tot = res['killed'] + res['survived']
        res.update(target=target, status='OK', network_isolated=netns_available(),
                   file_boundary='추적 파일 복사본+빈 HOME (복사본 밖 절대경로 읽기는 막지 못함)', tests=tests, baseline_failed=env_fail, sites=len(ss), tried=min(len(ss), max_mutants),
                   score=(res['killed'] / tot) if tot else None)
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
