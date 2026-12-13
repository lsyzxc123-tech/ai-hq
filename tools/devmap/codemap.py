"""읽기 전용 코드 지도 생성기(표준 라이브러리만, 운영 연결·비용 0).
생성: python -I codemap.py <저장소경로> > map.txt
검증: python -I codemap.py <저장소경로> --check map.txt [--max-age-hours 24] [--ref <로컬ref> | --remote origin:main]
      종료코드 0 FRESH / 1 STALE / 2 UNKNOWN(원격 확인 실패) / 3 CORRUPT(헤더 누락·손상·미래 시각)
원칙: 저장소에 쓰지 않음 / 기준 커밋의 내용만 분석(작업트리 아님) / 헤더에 기준 SHA·생성 시각 / 누락·파싱 오류·가림 건수 표시 / 문서줄의 시크릿·수치 의심은 가림."""
import ast, hashlib, os, re, subprocess, sys, datetime, collections

def read(path):
    with open(path, encoding='utf-8') as fh: return fh.read()

def git(root, *a): return subprocess.check_output(['git','-C',root,*a],text=True,encoding='utf-8').strip()

def blobs(root, rev, files):
    """커밋 rev 의 파일 내용을 그대로 읽는다(작업트리 아님). 못 읽으면 None."""
    out = {}
    if not files: return out
    req = ''.join(f'{rev}:{f}\n' for f in files).encode('utf-8')
    pr = subprocess.run(['git', '-C', root, 'cat-file', '--batch'], input=req, capture_output=True, check=True)
    buf, pos = pr.stdout, 0
    for f in files:
        nl = buf.index(b'\n', pos); head = buf[pos:nl].decode('utf-8', 'replace').split(); pos = nl + 1
        if len(head) == 3 and head[1] == 'blob':
            size = int(head[2]); out[f] = buf[pos:pos + size]; pos += size + 1
        else: out[f] = None
    return out

FULLSHA = re.compile(r'[0-9a-f]{40}')

def resolve(root, rev):
    """rev 를 커밋의 전체 SHA 로 확정한다. 이후 모든 분석은 이 SHA 만 쓴다(HEAD 같은 움직이는 이름 금지)."""
    sha = git(root, 'rev-parse', '--verify', f'{rev}^{{commit}}')
    if not FULLSHA.fullmatch(sha): raise ValueError(f'전체 SHA 확정 실패: {rev}')
    return sha

def build(root, rev='HEAD'):
    rev = rev if FULLSHA.fullmatch(rev) else resolve(root, rev)   # 직접 호출돼도 먼저 고정
    """기준 커밋 rev 의 내용만 분석한다. 작업트리 변경·추적 안 된 파일은 반영되지 않는다."""
    files = [f for f in git(root, 'ls-tree', '-r', '--name-only', rev).split('\n') if f.endswith('.py')]
    data = blobs(root, rev, files)
    trees = {}
    for f in files:
        try: trees[f] = ast.parse(data[f].decode('utf-8')) if data[f] is not None else None
        except Exception: trees[f] = None
    mods = {}
    for f in files:
        m = os.path.splitext(f)[0].replace('/','.')
        if m.endswith('.__init__'): m = m[:-9]
        mods[m] = f
    info = {}
    for f in files:
        t = trees[f]
        if t is None: info[f] = None; continue
        pkg = os.path.dirname(f).replace('/','.')
        deps = set()
        for n in ast.walk(t):
            names = []
            if isinstance(n, ast.Import):
                names = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom):
                base = n.module or ''
                if n.level:
                    parts = pkg.split('.') if pkg else []
                    up = n.level - 1
                    parts = parts[:len(parts)-up] if up else parts
                    base = '.'.join(parts + ([base] if base else []))
                names = [base] + [f'{base}.{a.name}' if base else a.name for a in n.names]
            for nm in names:
                if nm in mods: deps.add(mods[nm])
                else:
                    cand = (pkg + '.' + nm) if pkg else nm   # 같은 폴더 스크립트(import foo) 해석
                    if cand in mods: deps.add(mods[cand])
        doc = (ast.get_docstring(t) or '').strip().split('\n')[0][:80]
        defs = [x.name for x in t.body if isinstance(x,(ast.FunctionDef,ast.ClassDef)) and not x.name.startswith('_')]
        info[f] = dict(doc=doc, defs=defs, deps=sorted(deps - {f}), loose=[])
    # sys.path 방식 import: 저장소 안에서 이름이 하나뿐일 때만 '추정 간선(loose)'으로 따로 표시
    base = collections.defaultdict(list)
    for f in files: base[os.path.splitext(os.path.basename(f))[0]].append(f)
    for f in files:
        i, t = info[f], trees[f]
        if not i: continue
        for n in ast.walk(t):
            top = []
            if isinstance(n, ast.Import): top = [a.name.split('.')[0] for a in n.names]
            elif isinstance(n, ast.ImportFrom) and not n.level and n.module: top = [n.module.split('.')[0]]
            for nm in top:
                cands = base.get(nm, [])
                if len(cands) == 1 and cands[0] != f and cands[0] not in i['deps'] and cands[0] not in i['loose']:
                    i['loose'].append(cands[0])
    rev_map = collections.defaultdict(set)
    for f,i in info.items():
        if i:
            for d in i['deps'] + i['loose']: rev_map[d].add(f)
    return info, rev_map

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

def render(root, rev='HEAD'):
    sha = resolve(root, rev)               # 1) 전체 SHA 확정 — ls-tree·cat-file·나머지 분석·헤더 표시가 전부 이 값만 쓴다
    info, rev_map = build(root, sha)
    try: again = resolve(root, rev)
    except Exception: again = None
    now = datetime.datetime.now(datetime.timezone.utc)
    pys = len(info); fail = sorted(f for f, i in info.items() if not i)
    tree = git(root, 'rev-parse', f'{sha}^{{tree}}')
    allf = [f for f in git(root, 'ls-tree', '-r', '--name-only', sha).split('\n') if f]
    nonpy = len([f for f in allf if not f.endswith('.py')])
    if pys != len(allf) - nonpy: raise RuntimeError('표시 SHA 의 .py 수와 분석한 수가 다름')
    dirty_files = [l for l in git(root, 'status', '--porcelain', '-uno', '--', '*.py').split('\n') if l]
    untracked = [l for l in git(root, 'ls-files', '--others', '--exclude-standard', '--', '*.py').split('\n') if l]
    rows = []; masked = trunc = dtrunc = loose_n = 0
    for f in sorted(info):
        i = info[f]
        if not i: rows.append(f'{f}|PARSE_FAIL|-|-|-|-'); continue
        doc, hit = scrub(i['doc']); masked += hit
        if len(i['defs']) > 8: trunc += 1
        du, lo = i['deps'], i['loose']; loose_n += len(lo)
        if len(du) > 6 or len(lo) > 4: dtrunc += 1
        uses = ','.join(du[:6]) + (f',+{len(du)-6}개 더' if len(du) > 6 else '')
        loose = ','.join(lo[:4]) + (f',+{len(lo)-4}개 더' if len(lo) > 4 else '')
        rows.append(f"{f}|{doc}|{','.join(i['defs'][:8])}{'…' if len(i['defs'])>8 else ''}|uses:{uses}|loose~추정:{loose}|usedby:{len(rev_map.get(f,()))}")
    hdr = [f"# codemap {os.path.basename(root)} commit={sha} short={sha[:7]} generated={now.strftime('%Y-%m-%dT%H:%MZ')} source=commit-content",
           f"# 범위: 커밋 {sha[:7]} 에 있는 .py {pys}개 (파싱 실패 {len(fail)}{': '+','.join(fail[:5]) if fail else ''}) · .py 아님 {nonpy}개는 지도에 없음",
           (f"# 작업트리: 이 지도는 커밋 {sha[:7]} 의 내용이다. 작업트리에 변경된 .py {len(dirty_files)}개·추적 안 된 .py {len(untracked)}개는 반영되지 않았다 → 지금 작업트리의 지도가 아님"
            if dirty_files or untracked else f"# 작업트리: .py 변경·추적 안 된 .py 없음 (커밋 {sha[:7]} 과 같음)"),
           f"# 가림(시크릿·수치 의심 문서줄) {masked}건 · 함수 목록 8개 초과로 잘린 파일 {trunc}개 · 의존성 목록이 잘려 '+N개 더' 로 줄인 파일 {dtrunc}개",
           f"# 간선: uses=확실한 import, loose~추정=sys.path 식 import 를 파일 이름이 저장소에서 유일할 때만 짐작한 것 ({loose_n}개, 정확도 미검증)",
           f"# 원본 확인: 각 줄의 경로를 `git show {sha[:7]}:<경로>` 로 열어 확인. 지도는 길잡이일 뿐 근거가 아님.",
           "# 낡음 경고: `--check` (로컬 ref)와 `--remote` (실제 원격 확인)를 구분해서 쓴다. SHA 불일치·24시간 초과·시각 이상이면 사용 금지."]
    if again != sha:
        hdr.insert(1, f"# 주의: 생성 중 {rev} 가 {(again or '확인불가')[:7]} 로 바뀜 — 분석은 처음 고정한 {sha[:7]}(tree {tree[:7]}) 기준")
    body = '\n'.join(rows) + '\n'
    hdr.append(f"# 무결성: 본문 {len(rows)}줄 body-sha256={hashlib.sha256(body.encode('utf-8')).hexdigest()} tree={tree[:12]} — 우발적 절단·편집 탐지용이며 헤더 일치만으로 본문을 보증하지 않는다(악의적 재생성은 못 막음)")
    return '\n'.join(hdr) + '\n' + body + f'# END rows={len(rows)}\n'

def body_ok(full):
    """본문 줄 수·sha256·END 표식을 대조해 절단·누락·우발적 편집을 잡는다. (헤더가 맞아도 본문이 잘렸을 수 있다.)"""
    lines = full.split('\n')
    if lines and lines[-1] == '': lines = lines[:-1]
    m = next((re.match(r'# 무결성: 본문 (\d+)줄 body-sha256=([0-9a-f]{64})', l) for l in lines if l.startswith('# 무결성:')), None)
    if not m: return False, '무결성 줄 없음'
    if not lines or not re.fullmatch(r'# END rows=\d+', lines[-1]): return False, 'END 표식 없음(절단 의심)'
    n, digest = int(m.group(1)), m.group(2)
    if int(lines[-1].split('=')[1]) != n: return False, 'END 줄 수와 무결성 줄 수가 다름'
    rows = [l for l in lines[:-1] if not l.startswith('# ')]
    if len(rows) != n: return False, f'본문 {len(rows)}줄 / 기록 {n}줄'
    if hashlib.sha256(('\n'.join(rows) + '\n').encode('utf-8')).hexdigest() != digest: return False, '본문 해시 불일치(편집·손상)'
    return True, ''

def check(root, path, max_age_h=24, ref='HEAD', remote=None):
    """종료코드: 0 FRESH / 1 STALE / 2 UNKNOWN(원격 확인 실패) / 3 CORRUPT(헤더 누락·손상·시각 이상)"""
    try:
        with open(path, encoding='utf-8') as fh: full = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        return 3, f'CORRUPT: 지도 파일을 읽을 수 없음({type(e).__name__})'
    txt = full.split('\n', 1)[0]
    m = re.match(r'# codemap \S+ commit=([0-9a-f]{40}) short=[0-9a-f]{7} generated=(\d{4}-\d\d-\d\dT\d\d:\d\dZ)', txt)
    if not m: return 3, 'CORRUPT: 헤더에 commit(40자)·generated 가 없거나 모양이 다름'
    try: when = datetime.datetime.strptime(m.group(2), '%Y-%m-%dT%H:%MZ').replace(tzinfo=datetime.timezone.utc)
    except ValueError: return 3, 'CORRUPT: generated 시각을 읽을 수 없음'
    ok, why = body_ok(full)
    if not ok: return 3, f'CORRUPT: 본문 무결성 실패 — {why}'
    now = datetime.datetime.now(datetime.timezone.utc)
    if when > now + datetime.timedelta(minutes=5): return 3, f'CORRUPT: 생성 시각이 미래({m.group(2)})'
    age = (now - when).total_seconds() / 3600
    if remote:
        rm, br = remote.split(':', 1)
        try:
            out = subprocess.run(['git', '-C', root, 'ls-remote', rm, f'refs/heads/{br}'], capture_output=True, text=True, timeout=30)
            cur = out.stdout.split()[0] if out.returncode == 0 and out.stdout.split() else None
        except (OSError, subprocess.SubprocessError): cur = None
        if not cur: return 2, f'UNKNOWN: 원격 {remote} 를 확인하지 못함(실제 원격 최신성 미검증)'
        label = f'원격 {remote}(ls-remote 확인)'
    else:
        cur = git(root, 'rev-parse', ref); label = f'로컬 ref {ref}(원격 최신성은 확인하지 않음 — --remote 로 확인)'
    probs = []
    if m.group(1) != cur: probs.append(f'SHA 불일치(지도 {m.group(1)[:7]} / {label} {cur[:7]})')
    if age > max_age_h: probs.append(f'{age:.1f}시간 지남(기준 {max_age_h})')
    return (1, 'STALE: ' + '; '.join(probs)) if probs else (0, f'FRESH: {cur[:7]} · 대조 대상 = {label}, {age:.1f}시간 전')

if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    a = sys.argv[1:]
    root = a[0]
    if '--check' in a:
        age = int(a[a.index('--max-age-hours') + 1]) if '--max-age-hours' in a else 24
        ref = a[a.index('--ref') + 1] if '--ref' in a else 'HEAD'
        remote = a[a.index('--remote') + 1] if '--remote' in a else None
        code, msg = check(root, a[a.index('--check') + 1], age, ref, remote); print(msg); sys.exit(code)
    sys.stdout.write(render(root, a[a.index('--rev') + 1] if '--rev' in a else 'HEAD'))
