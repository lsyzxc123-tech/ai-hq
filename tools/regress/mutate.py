"""결함 삽입(mutation) 시험: 소스 파일에 작은 결함을 하나씩 넣고, 그 파일을 덮는 시험이 잡아내는지 본다.
원본 저장소는 건드리지 않고 임시 복사본에서만 고친다. 결과: killed / survived / timeout / equivalent_skipped.
survived = 시험이 결함을 못 잡음(= 그 줄은 실제로는 보호되지 않음). 점수 = killed / (killed+survived)."""
import ast, copy, os, random, re, shutil, subprocess, sys, tempfile, time
import jail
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

SECRET_NAME = re.compile(r'(\.env|secret|token|credential|passw|\.pem$|\.key$|id_rsa|\.netrc)', re.I)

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

class IsolationFailed(Exception):
    pass

class RunnerError(Exception):
    pass

COLLECT_MARK = re.compile(r'(error during collection|ERROR collecting|Interrupted: \d+ errors? during collection)')

def classify(rc, out):
    """pytest 종료 코드를 시험 결과와 실행기 문제로 가른다.
    pass(0) · fail(1: 시험 실패) · collect_error(2 + 수집 오류 문구: 변이가 import·수집을 깨뜨림 = 잡힌 것으로 세되 따로 표시) ·
    timeout · runner_error(3 내부 오류, 4 사용법 오류, 5 수집 0건, 수집 문구 없는 2, 그 밖의 코드 = 점수에 넣지 않음)."""
    if rc == 'timeout': return 'timeout'
    if rc == 0: return 'pass'
    if rc == 1: return 'fail'
    if rc == 2 and COLLECT_MARK.search(out or ''): return 'collect_error'
    return 'runner_error'

def run_tests(work, tests, timeout):
    """시험은 항상 jail(파일·네트워크 격리) 안에서만 돈다. 격리가 안 되면 run() 이 시작 전에 멈춘다. (분류, 걸린 시간)"""
    t0 = time.time()
    argv, token = jail.pytest_argv(tests)
    rc, out = jail.run(work, argv, timeout, require=token)
    if rc == 'jail_fail': raise IsolationFailed(str(out))      # 격리 오류는 시험 결과가 아니다: 점수에 섞지 않고 전체를 중단
    return classify(rc, out), time.time() - t0

def run(root, target, max_mutants=20, seed=1, timeout=60, tests=None, c=None):
    c = c or build(root)
    if target not in c['by_source']: return {'target': target, 'status': 'NOT_A_SOURCE'}
    if not tests:
        stem = os.path.splitext(os.path.basename(target))[0]
        pool = c['direct'].get(target) or c['by_source'][target]
        # 파일 이름이 겹치는 시험(test_<이름>)을 먼저: 가나다순 앞쪽 8개만 쓰면 정작 그 모듈 시험이 빠진다
        pool = sorted(pool, key=lambda t: (stem not in t, t))
        tests = pool[:10]
    if not tests: return {'target': target, 'status': 'NO_TESTS'}
    ok, why = jail.available()
    if not ok:
        return {'target': target, 'status': 'ISOLATION_UNAVAILABLE', 'why': why}   # 격리 없이 실행하는 경로는 없다
    tmp = tempfile.mkdtemp(prefix='mut_')
    work = os.path.join(tmp, 'w')
    os.makedirs(work)
    try: copy_tracked(root, work)
    except TrackedListUnavailable as e:
        shutil.rmtree(tmp, ignore_errors=True)
        return {'target': target, 'status': 'TRACKED_LIST_UNAVAILABLE', 'why': str(e)}
    try:
        # 기준선: 시험 파일마다 따로 돌려, 원본에서 이미 실패하는 파일(예: 의존 패키지 없음)은 빼고 알린다
        good, env_fail, secs = [], [], 0.0
        for tf in tests:
            kind, sec = run_tests(work, [tf], timeout * 3)
            (good if kind == 'pass' else env_fail).append(tf); secs += sec
        if not good: return {'target': target, 'status': 'BASELINE_FAIL', 'tests': tests, 'baseline_failed': env_fail}
        tests = good
        path = os.path.join(work, target)
        with open(path, encoding='utf-8') as fh: orig = fh.read()
        tree = ast.parse(orig)
        ss = sites(tree)
        random.Random(seed).shuffle(ss)
        res = {'killed': 0, 'killed_collect': 0, 'survived': 0, 'timeout': 0, 'skipped': 0, 'survivors': []}
        tmo = max(10, min(timeout, int(secs * 4) + 5))
        for kind, i in ss[:max_mutants]:
            try: src = ast.unparse(apply(tree, kind, i))
            except Exception: res['skipped'] += 1; continue
            if ast.unparse(tree) == src: res['skipped'] += 1; continue
            node = list(ast.walk(tree))[i]
            with open(path, 'w', encoding='utf-8') as fh: fh.write(src)
            outcome, _ = run_tests(work, tests, tmo)
            if outcome == 'runner_error': raise RunnerError(f'{kind}@L{getattr(node, "lineno", "?")}')   # 실행기 문제는 killed 가 아니다
            if outcome == 'timeout': res['timeout'] += 1       # 무한 루프 = 잡힌 것으로 보지만 따로 센다
            elif outcome == 'pass':
                res['survived'] += 1; res['survivors'].append(f'{kind}@L{getattr(node, "lineno", "?")}')
            else:
                res['killed'] += 1
                if outcome == 'collect_error': res['killed_collect'] += 1   # 변이가 수집·import 를 깨뜨린 경우(killed 에 포함, 별도 표시)
        with open(path, 'w', encoding='utf-8') as fh: fh.write(orig)
        tot = res['killed'] + res['survived']
        res.update(target=target, status='OK', isolation='chroot+mount ns+net ns (jail.available() 확인)', tests=tests, baseline_failed=env_fail, sites=len(ss), tried=min(len(ss), max_mutants),
                   score=(res['killed'] / tot) if tot else None)
        return res
    except RunnerError as e:
        return {'target': target, 'status': 'RUNNER_ERROR', 'why': f'기준선 통과 뒤 실행기 오류(종료 코드 3·4·5 또는 수집 문구 없는 2): {e}'}
    except IsolationFailed as e:
        # 격리 설정이 실패한 실행의 부분 결과는 버린다(killed/survived 를 하나도 내지 않음)
        return {'target': target, 'status': 'ISOLATION_FAILED', 'why': str(e)[:200]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
