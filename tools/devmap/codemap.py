"""읽기 전용 코드 지도 생성기(표준 라이브러리만, 운영 연결·비용 0).
생성: python -I codemap.py <저장소경로> > map.txt
검증: python -I codemap.py <저장소경로> --check map.txt [--max-age-hours 24] [--ref origin/main]   (낡음·SHA 불일치면 종료코드 1)
원칙: 저장소에 쓰지 않음 / 헤더에 기준 SHA·생성 시각 / 누락·파싱 오류·가림 건수 표시 / 문서줄의 시크릿·수치 의심은 가림."""
import ast, os, re, subprocess, sys, datetime, collections

def read(path):
    with open(path, encoding='utf-8') as fh: return fh.read()

def git(root, *a): return subprocess.check_output(['git','-C',root,*a],text=True,encoding='utf-8').strip()

def build(root):
    files = [f for f in git(root,'ls-files','*.py').split('\n') if f]
    mods = {}
    for f in files:
        m = os.path.splitext(f)[0].replace('/','.')
        if m.endswith('.__init__'): m = m[:-9]
        mods[m] = f
    info = {}
    for f in files:
        try: t = ast.parse(read(os.path.join(root,f)))
        except Exception: info[f] = None; continue
        pkg = os.path.dirname(f).replace('/','.')
        isinit = os.path.basename(f) == '__init__.py'
        deps = set()
        for n in ast.walk(t):
            names = []
            if isinstance(n, ast.Import):
                names = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom):
                base = n.module or ''
                if n.level:
                    parts = pkg.split('.') if pkg else []
                    up = n.level - 1 - (0 if isinit else 0)
                    parts = parts[:len(parts)-up] if up else parts
                    base = '.'.join(parts + ([base] if base else []))
                names = [base] + [f'{base}.{a.name}' if base else a.name for a in n.names]
            for nm in names:
                if nm in mods: deps.add(mods[nm])
                else:
                    # 같은 폴더 스크립트(import foo) 해석
                    cand = (pkg + '.' + nm) if pkg else nm
                    if cand in mods: deps.add(mods[cand])
        doc = (ast.get_docstring(t) or '').strip().split('\n')[0][:80]
        defs = [x.name for x in t.body if isinstance(x,(ast.FunctionDef,ast.ClassDef)) and not x.name.startswith('_')]
        info[f] = dict(doc=doc, defs=defs, deps=sorted(deps - {f}), loose=[])
    # sys.path 방식 import(스크립트 폴더 밖에서 `import registry`): 저장소 안에서 이름이 하나뿐일 때만 '느슨한 간선'으로 따로 표시
    base = collections.defaultdict(list)
    for f in files: base[os.path.splitext(os.path.basename(f))[0]].append(f)
    for f in files:
        i = info[f]
        if not i: continue
        try: t = ast.parse(read(os.path.join(root,f)))
        except Exception: continue
        for n in ast.walk(t):
            top = []
            if isinstance(n, ast.Import): top = [a.name.split('.')[0] for a in n.names]
            elif isinstance(n, ast.ImportFrom) and not n.level and n.module: top = [n.module.split('.')[0]]
            for nm in top:
                c = base.get(nm, [])
                if len(c) == 1 and c[0] != f and c[0] not in i['deps'] and c[0] not in i['loose']:
                    i['loose'].append(c[0])
    rev = collections.defaultdict(set)
    for f,i in info.items():
        if i:
            for d in i['deps'] + i['loose']: rev[d].add(f)
    return info, rev


LEAK = [re.compile(p, re.I) for p in (
    r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pat_\w{20,}", r"\bsk-[A-Za-z0-9_-]{16,}", r"\bAKIA[0-9A-Z]{16}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY", r"\beyJ[\w-]{8,}\.[\w-]{8,}", r"\b\d{8,10}:[A-Za-z0-9_-]{30,}",
    r"(?:password|secret|token|api[_-]?key|비밀번호|토큰)\s*[:=]\s*\S{4,}", r"[A-Fa-f0-9]{32,}", r"[A-Za-z0-9+/_-]{40,}={0,2}",
    r"ocid1\.\w+\.", r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+(?:\.\d+)?\b",
    r"\$\s?(?!0\b)\d", r"\d\s?%", r"[−-]?\d+\.\d{2,}", r"\d{1,3}(?:,\d{3})+", r"(?<![\w.])\d{6,}(?![\w.])")]  # 수치·금액·비율(공개 엔진 규칙: 수치 금지) 의심도 가림

def scrub(text):
    for p in LEAK:
        if p.search(text): return "[가림:시크릿·수치 의심 — 원본 확인]", True
    return text, False

def render(root):
    info, rev = build(root)
    sha = git(root, 'rev-parse', 'HEAD')
    now = datetime.datetime.now(datetime.timezone.utc)
    pys = len(info); fail = sorted(f for f, i in info.items() if not i)
    nonpy = len([f for f in git(root, 'ls-files').split('\n') if f and not f.endswith('.py')])
    dirty = bool(git(root, 'status', '--porcelain', '--', '*.py'))
    rows = []; masked = 0; trunc = 0
    for f in sorted(info):
        i = info[f]
        if not i: rows.append(f'{f}|PARSE_FAIL|-|-|-'); continue
        doc, hit = scrub(i['doc']); masked += hit
        if len(i['defs']) > 8: trunc += 1
        rows.append(f"{f}|{doc}|{','.join(i['defs'][:8])}{'…' if len(i['defs'])>8 else ''}|uses:{','.join(i['deps'][:6])}|loose:{','.join(i['loose'][:4])}|usedby:{len(rev.get(f,()))}")
    hdr = [f"# codemap {os.path.basename(root)} commit={sha} short={sha[:7]} generated={now.strftime('%Y-%m-%dT%H:%MZ')}",
           f"# 범위: 추적 .py {pys}개 (파싱 실패 {len(fail)}{': '+','.join(fail[:5]) if fail else ''}) · .py 아님 {nonpy}개는 지도에 없음 · 작업트리 .py 변경 {'있음(지도≠작업트리)' if dirty else '없음'}",
           f"# 가림(시크릿·수치 의심 문서줄) {masked}건 · 함수 목록 8개 초과로 잘린 파일 {trunc}개 · uses=확실한 import, loose=이름이 저장소에서 유일할 때만 추정한 sys.path 식 import",
           f"# 원본 확인: 각 줄의 경로를 `git show {sha[:7]}:<경로>` 또는 작업트리에서 열어 확인. 지도는 길잡이일 뿐 근거가 아님.",
           "# 낡음 경고: `--check` 로 HEAD·시각 확인. SHA가 현재 HEAD와 다르거나 24시간이 지나면 사용 금지."]
    return '\n'.join(hdr + rows) + '\n'

def check(root, path, max_age_h=24, ref='HEAD'):
    with open(path, encoding='utf-8') as fh: txt = fh.readline()
    m = re.search(r'commit=([0-9a-f]{40}) .*generated=(\S+)', txt)
    if not m: return 1, 'STALE: 헤더를 읽을 수 없음'
    cur = git(root, 'rev-parse', ref)
    when = datetime.datetime.strptime(m.group(2), '%Y-%m-%dT%H:%MZ').replace(tzinfo=datetime.timezone.utc)
    age = (datetime.datetime.now(datetime.timezone.utc) - when).total_seconds() / 3600
    probs = []
    if m.group(1) != cur: probs.append(f'SHA 불일치(지도 {m.group(1)[:7]} / {ref} {cur[:7]})')
    if age > max_age_h: probs.append(f'{age:.1f}시간 지남(기준 {max_age_h})')
    return (1, 'STALE: ' + '; '.join(probs)) if probs else (0, f'FRESH: {cur[:7]}, {age:.1f}시간 전')

if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    a = sys.argv[1:]
    root = a[0]
    if '--check' in a:
        age = int(a[a.index('--max-age-hours') + 1]) if '--max-age-hours' in a else 24
        ref = a[a.index('--ref') + 1] if '--ref' in a else 'HEAD'
        code, msg = check(root, a[a.index('--check') + 1], age, ref); print(msg); sys.exit(code)
    sys.stdout.write(render(root))
