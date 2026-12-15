"""전사 회귀 검증 공통 함수 (표준 라이브러리만, 읽기 전용·비용 0·운영 연결 없음).
저장소 안의 .py 파일을 정적으로(ast) 읽어 import 그래프를 만든다. 코드를 실행하지 않는다."""
import ast, os, re, subprocess

SKIP_DIRS = {'.git', '__pycache__', 'node_modules', '.venv', 'venv', '.engine'}

def py_files(root):
    out = []
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for f in fn:
            if f.endswith('.py'):
                out.append(os.path.relpath(os.path.join(dp, f), root).replace(os.sep, '/'))
    return sorted(out)

def is_test(rel):
    b = os.path.basename(rel)
    if b in ('conftest.py', '__init__.py') or b.endswith('helpers.py'): return False
    return b.startswith('test_') or b.endswith('_test.py') or rel.startswith('tests/') or '/tests/' in rel

def read(root, rel):
    with open(os.path.join(root, rel), encoding='utf-8', errors='replace') as fh:
        return fh.read()

def module_index(files):
    """모듈 이름(마지막 조각 포함) -> 파일. 같은 이름이 둘이면 모호하므로 목록으로 둔다."""
    idx = {}
    for f in files:
        m = f[:-3].replace('/', '.')
        if m.endswith('.__init__'): m = m[:-9]
        parts = m.split('.')
        for i in range(len(parts)):
            idx.setdefault('.'.join(parts[i:]), set()).add(f)
    return idx

def direct_imports(root, rel, idx, files):
    """rel 이 import 하는 저장소 안 파일 집합. sys.path.insert 로 붙는 형제 폴더 모듈도 이름으로 찾는다."""
    try: tree = ast.parse(read(root, rel))
    except Exception: return None
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names: names.add(a.name)
        elif isinstance(n, ast.ImportFrom):
            if n.level:
                base = os.path.dirname(rel).replace('/', '.')
                for _ in range(n.level - 1): base = base.rpartition('.')[0]
                mod = (base + '.' + n.module).strip('.') if n.module else base
            else: mod = n.module or ''
            if mod: names.add(mod)
            for a in n.names: names.add((mod + '.' + a.name).strip('.'))
    deps = set()
    for nm in names:
        cands = idx.get(nm) or idx.get(nm.rpartition('.')[2] if '.' in nm and nm not in idx else nm)
        if cands:
            if len(cands) == 1: deps |= cands
            else:
                near = [c for c in cands if os.path.dirname(c) == os.path.dirname(rel)]
                deps |= set(near) if near else cands
    deps.discard(rel)
    return deps

def graph(root):
    files = py_files(root); idx = module_index(files)
    g, bad = {}, []
    for f in files:
        d = direct_imports(root, f, idx, files)
        if d is None: bad.append(f); d = set()
        g[f] = d
    return files, g, bad

def closure(g, start):
    seen, st = set(), [start]
    while st:
        x = st.pop()
        for y in g.get(x, ()):
            if y not in seen: seen.add(y); st.append(y)
    return seen

def git(root, *a):
    return subprocess.check_output(['git', '-C', root, *a], text=True, encoding='utf-8', stderr=subprocess.STDOUT).strip()

def changed_files(root, base, head='HEAD'):
    out = git(root, '-c', 'core.quotepath=false', 'diff', '--name-only', '-z', f'{base}...{head}')
    return [l for l in out.split('\0') if l]
