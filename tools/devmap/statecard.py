"""인수인계 상태 카드 시제품 (읽기 전용, 운영 연결·비용 0).
생성: python -I statecard.py [--notes handoff_notes.json] owner/repo [owner/repo ...]
검증: python -I statecard.py --verify card.md
      종료코드 0 FRESH / 1 STALE(HEAD·PR 추가·종료·head·draft 변경, 승인 원장·결정 기록 원본 변경, 유효기간 24시간 초과) / 2 UNKNOWN(조회 실패·불완전 카드) / 3 CORRUPT(없음·손상·확인 0건)
생성 종료코드: 0 완전 / 2 불완전(필수 조회 실패가 있어 UNKNOWN 표시)
- 자동 칸(사실): 기본 브랜치 HEAD, 열린 PR head·draft·갱신 시각, 보관함 결정 기록 최근 N줄(원문 인용)
- 사람 칸(notes 파일): 다음 작업·주요 미해결 결함·HOLD 메모. 작성자·작성 시각·기준 SHA 없으면 '미기재', 기준 SHA가 지금과 다르면 낡음 표시
- 카드는 승인·권한의 근거가 아니다. 원본 = 결정 기록 파일·PR. 저장소에는 아무것도 쓰지 않는다."""
import json, re, subprocess, sys, datetime

DECISIONS = ('lsyzxc123-tech/ai-hq-inbox', 'decisions/2026-12.jsonl')
SECRET = re.compile(r"gh[pousr]_\w{20,}|github_pat_\w{20,}|sk-[\w-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY|(?:password|secret|token|api[_-]?key|비밀번호|토큰)\s*[:=]\s*\S{4,}|[A-Fa-f0-9]{32,}", re.I)

def gh(path, raw=False):
    a = ['gh', 'api', path] + (['-H', 'Accept: application/vnd.github.raw'] if raw else [])
    out = subprocess.check_output(a, text=True, encoding='utf-8')
    return out if raw else json.loads(out)

def clean(t, n):
    t = ' '.join(str(t).split())
    return '[가림]' if SECRET.search(t) else (t[:n] + ('…' if len(t) > n else ''))

def now(): return datetime.datetime.now(datetime.timezone.utc)

FULL = re.compile(r'[0-9a-f]{40}')

def open_prs(repo):
    prs = gh(f'repos/{repo}/pulls?state=open&per_page=100')
    return prs, len(prs) < 100   # 100개면 잘렸을 수 있어 '완전하지 않음'

def repo_block(repo):
    out = []
    meta = gh(f'repos/{repo}'); br = meta['default_branch']
    head = gh(f'repos/{repo}/commits/{br}'); prs, complete = open_prs(repo)
    out.append(f"\n## {repo}")
    out.append(f"- {br} HEAD `{head['sha']}` ({head['commit']['committer']['date']}) {clean(head['commit']['message'].splitlines()[0], 70)}")
    out.append(f"- 열린 PR {len(prs)}개 · 목록 {'완전' if complete else '불완전(100개 이상 — 검증 불가)'}")
    for p in prs:
        out.append(f"  - PR#{p['number']} {'draft ' if p['draft'] else 'ready '}head `{p['head']['sha']}` 갱신 {p['updated_at']} {clean(p['title'], 60)}")
    return out

LEDGER = ('lsyzxc123-tech/ai-hq-inbox', 'ledger.jsonl')
DONE = ('COMPLETED', 'RUNNING', 'EXECUTED')   # HOLD 메모와 모순되는 원장 상태
OPEN = ('QUEUED', 'BLOCKED')

def load_source(src):
    """원본 파일을 한 번의 API 응답으로 읽어 (행 목록, blob SHA) 를 돌려준다. 내용과 지문이 같은 응답에서 나와 읽는 사이 바뀌는 틈이 없다.
    1MB 를 넘어 내용이 안 오면 예외(UNKNOWN 처리)."""
    import base64
    r = gh(f'repos/{src[0]}/contents/{src[1]}')
    if r.get('encoding') != 'base64' or 'content' not in r: raise ValueError('내용을 받지 못함(크기 초과 등)')
    txt = base64.b64decode(r['content']).decode('utf-8')
    if not FULL.fullmatch(str(r.get('sha', ''))): raise ValueError('blob SHA 없음')
    return [json.loads(l) for l in txt.splitlines() if l.strip()], r['sha']

def source_blob_sha(src):
    r = gh(f'repos/{src[0]}/contents/{src[1]}'); sha = str(r.get('sha', ''))
    if not FULL.fullmatch(sha): raise ValueError('blob SHA 없음')
    return sha

def latest_by_key(rows):
    last = {}
    for r in rows:
        k = r.get('key') or r.get('task') or r.get('seq')
        if k not in last or int(r.get('seq', 0)) >= int(last[k].get('seq', 0)): last[k] = r
    return last

def reconcile(items, decisions, ledger, pr_state):
    """사람 칸의 ref 를 원본과 대조해 경고 목록을 낸다. ref 형식: 결정 id(D-…) · 원장 task/target · owner/repo#N(PR).
    HOLD 메모가 원장·PR 의 실제 상태와 어긋나면 경고. 경고는 '확인하라'는 뜻일 뿐 자동으로 고치지 않는다."""
    warns = []
    dec_ids = {d.get('id') for d in decisions}
    last = latest_by_key(ledger)
    for kind in ('next', 'defects', 'holds'):
        for r in items.get(kind, []):
            ref = r.get('ref'); who = f"{kind}:{str(r.get('text',''))[:30]}"
            if not ref:
                if kind == 'holds': warns.append(f'{who} — ref 없음: HOLD 는 근거(결정 id·원장·PR)를 달아야 대조 가능')
                continue
            if ref.startswith('D-'):
                if ref not in dec_ids: warns.append(f'{who} — 결정 기록에 {ref} 없음')
            elif '#' in ref:
                rows = [x for x in last.values() if x.get('target') == ref]
                st = pr_state(ref)
                if st is None: warns.append(f'{who} — {ref} 조회 실패(UNKNOWN)')
                elif kind == 'holds' and st['state'] != 'open':
                    warns.append(f"{who} — HOLD 인데 {ref} 는 이미 {'merged' if st.get('merged') else st['state']}")
                elif not FULL.fullmatch(str(r.get('base_sha'))):
                    warns.append(f"{who} — base_sha 가 전체 SHA(40자)가 아님: 축약 비교는 하지 않는다")
                elif st['head'] != r.get('base_sha'):
                    warns.append(f"{who} — {ref} head 가 메모 기준과 다름(메모 {str(r.get('base_sha'))[:7]} / 현재 {st['head'][:7]})")
                if kind == 'holds':
                    for x in rows:
                        if x.get('state') in DONE: warns.append(f"{who} — 원장은 {ref} 를 {x.get('state')}(seq {x.get('seq')}) 로 기록: HOLD 와 모순 가능")
            else:
                rows = [x for x in last.values() if x.get('task') == ref or x.get('ref') == ref]
                if not rows: warns.append(f'{who} — 원장에 {ref} 없음')
                elif kind == 'holds' and any(x.get('state') in DONE for x in rows):
                    warns.append(f"{who} — 원장 상태 {sorted({x.get('state') for x in rows})}: HOLD 와 모순 가능")
    return warns

def ledger_block(rows):
    last = latest_by_key(rows)
    closed = {}   # 같은 task 가 나중에 끝났으면(COMPLETED·FAILED·CANCELLED) 열린 항목에서 뺀다 (키가 종류마다 달라 생기는 오탐 방지)
    for x in rows:
        if x.get('task') and x.get('state') in ('COMPLETED', 'FAILED', 'CANCELLED'): closed[x['task']] = max(closed.get(x['task'], 0), int(x.get('seq', 0)))
    op = [x for x in last.values() if x.get('state') in OPEN and not (x.get('task') and closed.get(x['task'], -1) > int(x.get('seq', 0)))]
    out = [f"\n## 승인 원장 열린 항목 (ledger.jsonl 키별 최신 상태가 QUEUED·BLOCKED — 정본은 원장, 카드는 대체 못 함)"]
    if not op: return out + ['- 없음']
    out.append(f'- 열린 {len(op)}건 중 최근 8건 (오래된 항목이 정리 안 된 것일 수 있음 — 원장 확인)')
    for x in sorted(op, key=lambda x: int(x.get('seq', 0)))[-8:]:
        out.append(f"- seq {x.get('seq')} {x.get('at')} {x.get('kind')} {x.get('state')} · {clean(x.get('task') or x.get('target') or '', 40)}")
    return out

def pr_state_live(ref):
    repo, n = ref.rsplit('#', 1)
    try:
        p = gh(f'repos/{repo}/pulls/{n}'); return {'state': p['state'], 'merged': bool(p.get('merged')), 'head': p['head']['sha']}
    except Exception: return None

def decisions_block(rows, n=5):
    repo, path = DECISIONS
    out = [f"\n## 승인·HOLD 원본 기록 (최근 {n}줄 인용 — 원본 {repo}/{path} 가 정본, 이 카드는 대체 못 함)"]
    for r in rows[-n:]:
        out.append(f"- {r.get('id')} {r.get('at')} · {clean(r.get('subject',''), 70)} · 결정: {clean(r.get('ruling',''), 90)}")
    return out

def notes_block(path, cur):
    out = ["\n## 다음 작업·미해결 결함·HOLD 메모 (사람 입력 — 자동 아님)"]
    if not path:
        return out + ["- 미기재 (notes 파일 없음)"]
    with open(path, encoding='utf-8') as fh: items = json.load(fh)
    for kind in ('next', 'defects', 'holds'):
        label = {'next': '다음 작업', 'defects': '주요 미해결 결함', 'holds': 'HOLD'}[kind]
        rows = items.get(kind, [])
        if not rows: out.append(f"- {label}: 미기재"); continue
        for r in rows:
            miss = [k for k in ('text', 'author', 'at', 'base_sha') if not r.get(k)]
            if r.get('base_sha') and not FULL.fullmatch(str(r['base_sha'])): miss.append('base_sha(전체 40자 아님)')
            if miss: out.append(f"- {label}: [무효: {','.join(miss)}] {clean(r.get('text',''), 80)}"); continue
            is_pr = '#' in str(r.get('ref', ''))   # PR 대상 메모는 main HEAD 가 아니라 reconcile 이 PR head 와 대조
            stale = '' if is_pr or cur.get(r.get('repo')) in (None, r['base_sha']) else ' ⚠낡음(기준 SHA가 현재와 다름)'
            out.append(f"- {label}: {clean(r['text'], 120)} — {r['author']} {r['at']} 기준 `{r['base_sha'][:7]}`{stale}")
    return out

STRUCT = (re.compile(r'^(- \S+ HEAD `)([0-9a-f]{40})(` )'),                         # 저장소 기본 브랜치 HEAD 줄(API 값)
          re.compile(r'^(  - PR#\d+ (?:draft|ready) head `)([0-9a-f]{40})(` )'),       # 열린 PR head 줄(API 값)
          re.compile(r'^(- (?:decisions|ledger) \S+ blob `)([0-9a-f]{40})(`)$'))         # 원본 지문 줄(API 값)

def redact(text):
    """카드 전체에서 시크릿 모양을 지운다. 40자 16진수를 통째로 예외 처리하지 않는다:
    예외는 API 에서 받은 **구조 필드**(HEAD·PR head·원본 지문) 줄의 SHA 한 칸뿐이고, 사람 메모·경고·제목·문서에 있는 40자 16진수는 가린다."""
    out = []
    for line in text.split('\n'):
        keep = None
        for rx in STRUCT:
            m = rx.match(line)
            if m: keep = m; break
        if keep:
            a, sha, z = keep.group(1), keep.group(2), line[keep.end(2):]
            out.append(redact_plain(a) + sha + redact_plain(z))
        else: out.append(redact_plain(line))
    return '\n'.join(out)

def redact_plain(t): return SECRET.sub('[가림]', t)

def make(repos, notes):
    failures = []
    lines = []
    cur = {}
    for r in repos:
        try:
            blk = repo_block(r); lines += blk
            cur[r] = re.search(r'HEAD `([0-9a-f]{40})`', blk[1]).group(1)
            if '불완전' in blk[2]: failures.append(f'{r} PR 목록 불완전')
        except Exception as e:
            failures.append(f'{r} 조회 실패'); lines += [f"\n## {r}", f"- 조회 실패(UNKNOWN): {type(e).__name__}"]
    decs = ledger = None; fp = []
    try:
        decs, dsha = load_source(DECISIONS); lines += decisions_block(decs); fp.append(('decisions', DECISIONS, dsha))
    except Exception as e: failures.append('결정 기록 조회 실패'); lines += ["\n## 승인·HOLD 원본 기록", f"- 조회 실패(UNKNOWN): {type(e).__name__}"]
    try:
        ledger, lsha = load_source(LEDGER); lines += ledger_block(ledger); fp.append(('ledger', LEDGER, lsha))
    except Exception as e: failures.append('승인 원장 조회 실패'); lines += ["\n## 승인 원장 열린 항목", f"- 조회 실패(UNKNOWN): {type(e).__name__}"]
    if fp:
        lines += ["\n## 원본 기록 지문 (verify 가 원본과 다시 대조 — 원장·결정 기록이 카드 생성 뒤 바뀌면 STALE)"]
        lines += [f"- {name} {src[0]}/{src[1]} blob `{sha}`" for name, src, sha in fp]
    lines += notes_block(notes, cur)
    if notes:
        with open(notes, encoding='utf-8') as fh: items = json.load(fh)
        try:
            w = reconcile(items, decs, ledger, pr_state_live) if (ledger is not None and decs is not None) else ['원장·결정 기록을 못 읽어 대조 불가(UNKNOWN)']
        except Exception as e: w = [f'대조 실패(UNKNOWN): {type(e).__name__}']; failures.append('대조 실패')
        lines += ['\n## 원장·결정 기록 대조 (사람 칸 ↔ 원본)'] + ([f'- ⚠ {x}' for x in w] if w else ['- 불일치 없음 (대조한 ref 기준)'])
    head = [f"# 상태 카드 — 생성 {now().strftime('%Y-%m-%dT%H:%MZ')} (자동 칸=사실, 사람 칸=표시된 것만. 원본 승인 기록·결정 기록·원장을 대체하지 않으며 승인·권한 근거 아님. 실행 직전 `--verify` 필수)",
            "# 완전성: " + ('완전' if not failures else '불완전 — UNKNOWN: ' + '; '.join(failures) + ' (이 카드로 상태를 단정하지 말 것)')]
    return redact('\n'.join(head + lines) + '\n'), (2 if failures else 0)

def parse_card(txt):
    """카드 텍스트 → {repo: {'main': sha40, 'prs': {번호: (head40, draft)}, 'complete': bool}}. 손상이면 ValueError."""
    lines = txt.splitlines()
    m = re.match(r'# 상태 카드 — 생성 (\d{4}-\d\d-\d\dT\d\d:\d\dZ)', lines[0]) if lines else None
    if not m: raise ValueError('헤더(생성 시각)가 없다')
    when = datetime.datetime.strptime(m.group(1), '%Y-%m-%dT%H:%MZ').replace(tzinfo=datetime.timezone.utc)
    if when > now() + datetime.timedelta(minutes=5): raise ValueError(f'생성 시각이 미래({m.group(1)})')
    if len(lines) < 2 or not lines[1].startswith('# 완전성:'): raise ValueError('완전성 줄이 없다')
    complete = lines[1].startswith('# 완전성: 완전')
    repos, repo, sources = {}, None, {}
    for line in lines[2:]:
        m = re.match(r'## (\S+/\S+)$', line)
        if m: repo = m.group(1); repos[repo] = {'main': None, 'prs': {}, 'listed_complete': True}; continue
        m = re.match(r'- (decisions|ledger) ([^/\s]+/[^/\s]+)/(\S+) blob `([0-9a-f]+)`$', line)
        if m:
            if not FULL.fullmatch(m.group(4)): raise ValueError('원본 지문이 전체 SHA 가 아니다')
            sources[m.group(1)] = ((m.group(2), m.group(3)), m.group(4)); continue
        if repo is None: continue
        m = re.search(r'- (\S+) HEAD `([0-9a-f]+)`', line)
        if m:
            if not FULL.fullmatch(m.group(2)): raise ValueError(f'{repo} main HEAD 가 전체 SHA 가 아니다(축약 SHA 금지)')
            repos[repo]['main'] = (m.group(1), m.group(2)); continue
        if '목록 불완전' in line: repos[repo]['listed_complete'] = False
        m = re.match(r'\s+- PR#(\d+) (draft|ready) head `([0-9a-f]+)`', line)
        if m:
            if not FULL.fullmatch(m.group(3)): raise ValueError(f'{repo} PR#{m.group(1)} head 가 전체 SHA 가 아니다(축약 SHA 금지)')
            repos[repo]['prs'][int(m.group(1))] = (m.group(3), m.group(2) == 'draft')
    return repos, complete, sources, when

def verify(path, max_age_h=24):
    """종료코드: 0 FRESH / 1 STALE(바뀐 것 있음) / 2 UNKNOWN(조회 실패·불완전 카드) / 3 CORRUPT(없음·손상·확인 0건). 확인 0건은 절대 FRESH 가 아니다."""
    try:
        with open(path, encoding='utf-8') as fh: txt = fh.read()
        repos, complete, sources, when = parse_card(txt)
    except (OSError, ValueError) as e:
        print(f'CORRUPT — 카드를 검증할 수 없음: {e}'); return 3
    if not repos: print('CORRUPT — 확인한 항목이 0건(저장소 섹션 없음)'); return 3
    if complete and set(sources) != {'decisions', 'ledger'}: print('CORRUPT — 완전하다고 표시된 카드에 원본 기록 지문(decisions·ledger)이 없다'); return 3
    checked = bad = unknown = 0
    age_h = (now() - when).total_seconds() / 3600
    if age_h > max_age_h: bad += 1; print(f'EXPIRED 카드 유효기간 초과({age_h:.1f}시간 > {max_age_h}시간, 미래 허용 오차 5분)')
    for name, (src, sha) in sorted(sources.items()):
        try:
            cur = source_blob_sha(src); checked += 1
            if cur != sha: bad += 1; print(f'ORIGINAL-CHANGED {name} {src[0]}/{src[1]}: 카드 {sha[:7]} / 현재 {cur[:7]} (원본이 카드 생성 뒤 바뀜)')
        except Exception as e: unknown += 1; print(f'UNKNOWN {name} 원본 조회 실패: {type(e).__name__}')
    if not complete: unknown += 1; print('UNKNOWN 이 카드는 생성 때 이미 불완전(조회 실패)')
    for repo, c in repos.items():
        if c['main'] is None: print(f'CORRUPT 카드에 {repo} main HEAD 가 없다'); return 3
        if not c['listed_complete']: unknown += 1; print(f'UNKNOWN {repo} PR 목록이 불완전(100개 이상)')
        try:
            br = c['main'][0]
            sha = gh(f'repos/{repo}/commits/{br}')['sha']; checked += 1
            if sha != c['main'][1]: bad += 1; print(f'MISMATCH {repo} {br}: 카드 {c["main"][1][:7]} / 현재 {sha[:7]}')
            prs, ok = open_prs(repo)
            if not ok: unknown += 1; print(f'UNKNOWN {repo} 현재 PR 목록이 100개 이상이라 완전 비교 불가')
        except Exception as e:
            unknown += 1; print(f'UNKNOWN {repo} 조회 실패: {type(e).__name__}'); continue
        now_map = {p['number']: (p['head']['sha'], p['draft']) for p in prs}
        for n in sorted(set(now_map) - set(c['prs'])): bad += 1; print(f'NEW-PR {repo} PR#{n} 이 카드 생성 뒤에 생김')
        for n, (head, draft) in sorted(c['prs'].items()):
            checked += 1
            if n not in now_map:
                try: st = gh(f'repos/{repo}/pulls/{n}'); why = 'merged' if st.get('merged') else st['state']
                except Exception as e: why = f'조회 실패({type(e).__name__})'
                bad += 1; print(f'CLOSED {repo} PR#{n}: 이제 열려 있지 않음({why})'); continue
            if now_map[n][0] != head: bad += 1; print(f'MISMATCH {repo} PR#{n} head: 카드 {head[:7]} / 현재 {now_map[n][0][:7]}')
            if now_map[n][1] != draft: bad += 1; print(f"MISMATCH {repo} PR#{n} draft 상태: 카드 {'draft' if draft else 'ready'} / 현재 {'draft' if now_map[n][1] else 'ready'}")
    if checked == 0 and not unknown: print('CORRUPT — 확인한 항목이 0건'); return 3   # 조회 실패면 CORRUPT 가 아니라 UNKNOWN
    if bad: print(f'STALE — 확인 {checked}건, 불일치 {bad}건' + (f', UNKNOWN {unknown}건' if unknown else '')); return 1
    if unknown: print(f'UNKNOWN — 확인 {checked}건 중 불일치 없음이지만 UNKNOWN {unknown}건(FRESH 아님)'); return 2
    print(f'FRESH — 확인 {checked}건, 불일치 0건'); return 0

if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    a = sys.argv[1:]
    if a and a[0] == '--verify':
        age = int(a[a.index('--max-age-hours') + 1]) if '--max-age-hours' in a else 24
        sys.exit(verify(a[1], age))
    notes = None
    if '--notes' in a: i = a.index('--notes'); notes = a[i + 1]; del a[i:i + 2]
    text, code = make(a, notes)
    sys.stdout.write(text); sys.exit(code)
