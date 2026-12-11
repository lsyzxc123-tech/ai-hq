"""인수인계 상태 카드 시제품 (읽기 전용, 운영 연결·비용 0).
생성: python -I statecard.py [--notes handoff_notes.json] owner/repo [owner/repo ...]
검증: python -I statecard.py --verify card.md      (실행 직전 실제 HEAD 재확인. 하나라도 다르면 종료코드 1)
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

def repo_block(repo):
    out = []
    meta = gh(f'repos/{repo}'); br = meta['default_branch']
    head = gh(f'repos/{repo}/commits/{br}'); prs = gh(f'repos/{repo}/pulls?state=open&per_page=100')
    out.append(f"\n## {repo}")
    out.append(f"- {br} HEAD `{head['sha']}` ({head['commit']['committer']['date']}) {clean(head['commit']['message'].splitlines()[0], 70)}")
    out.append(f"- 열린 PR {len(prs)}개" + (' (100개 넘으면 잘림)' if len(prs) == 100 else ''))
    for p in prs[:15]:
        out.append(f"  - PR#{p['number']} {'draft ' if p['draft'] else 'ready '}head `{p['head']['sha']}` 갱신 {p['updated_at']} {clean(p['title'], 60)}")
    return out

LEDGER = ('lsyzxc123-tech/ai-hq-inbox', 'ledger.jsonl')
DONE = ('COMPLETED', 'RUNNING', 'EXECUTED')   # HOLD 메모와 모순되는 원장 상태
OPEN = ('QUEUED', 'BLOCKED')

def load_rows(src, raw=None):
    txt = raw if raw is not None else gh(f'repos/{src[0]}/contents/{src[1]}', raw=True)
    return [json.loads(l) for l in txt.splitlines() if l.strip()]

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
                elif st['head'] != r.get('base_sha') and st['head'][:7] != str(r.get('base_sha'))[:7]:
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

def decisions_block(n=5):
    repo, path = DECISIONS
    rows = [json.loads(l) for l in gh(f'repos/{repo}/contents/{path}', raw=True).splitlines() if l.strip()]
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
            if miss: out.append(f"- {label}: [무효: {','.join(miss)} 없음] {clean(r.get('text',''), 80)}"); continue
            is_pr = '#' in str(r.get('ref', ''))   # PR 대상 메모는 main HEAD 가 아니라 reconcile 이 PR head 와 대조
            stale = '' if is_pr or cur.get(r.get('repo')) in (None, r['base_sha']) else ' ⚠낡음(기준 SHA가 현재와 다름)'
            out.append(f"- {label}: {clean(r['text'], 120)} — {r['author']} {r['at']} 기준 `{r['base_sha'][:7]}`{stale}")
    return out

def make(repos, notes):
    lines = [f"# 상태 카드 — 생성 {now().strftime('%Y-%m-%dT%H:%MZ')} (자동 칸=사실, 사람 칸=표시된 것만. 승인·권한 근거 아님. 실행 직전 `--verify` 필수)"]
    cur = {}
    for r in repos:
        try:
            blk = repo_block(r); lines += blk
            cur[r] = re.search(r'HEAD `([0-9a-f]{40})`', blk[1]).group(1)
        except Exception as e:
            lines += [f"\n## {r}", f"- 조회 실패(UNKNOWN): {type(e).__name__}"]
    try: lines += decisions_block()
    except Exception as e: lines += ["\n## 승인·HOLD 원본 기록", f"- 조회 실패(UNKNOWN): {type(e).__name__}"]
    try: ledger = load_rows(LEDGER); lines += ledger_block(ledger)
    except Exception as e: ledger = None; lines += ["\n## 승인 원장 열린 항목", f"- 조회 실패(UNKNOWN): {type(e).__name__}"]
    lines += notes_block(notes, cur)
    if notes:
        with open(notes, encoding='utf-8') as fh: items = json.load(fh)
        try:
            decs = load_rows(DECISIONS)
            w = reconcile(items, decs, ledger or [], pr_state_live) if ledger is not None else ['원장을 못 읽어 대조 불가(UNKNOWN)']
        except Exception as e: w = [f'대조 실패(UNKNOWN): {type(e).__name__}']
        lines += ['\n## 원장·결정 기록 대조 (사람 칸 ↔ 원본)'] + ([f'- ⚠ {x}' for x in w] if w else ['- 불일치 없음 (대조한 ref 기준)'])
    return '\n'.join(lines) + '\n'

def verify(path):
    with open(path, encoding='utf-8') as fh: txt = fh.read()
    bad = 0; repo = None; checked = 0
    for line in txt.splitlines():
        m = re.match(r'## (\S+/\S+)$', line)
        if m: repo = m.group(1); continue
        m = re.search(r'HEAD `([0-9a-f]{40})`', line)
        if m and repo:
            now_sha = gh(f'repos/{repo}/commits/' + gh(f'repos/{repo}')['default_branch'])['sha']; checked += 1
            if now_sha != m.group(1): bad += 1; print(f'MISMATCH {repo} main: 카드 {m.group(1)[:7]} / 현재 {now_sha[:7]}')
        m = re.search(r'PR#(\d+) .*head `([0-9a-f]{40})`', line)
        if m and repo:
            p = gh(f'repos/{repo}/pulls/{m.group(1)}'); checked += 1
            if p['head']['sha'] != m.group(2) or p['state'] != 'open':
                bad += 1; print(f"MISMATCH {repo} PR#{m.group(1)}: 카드 {m.group(2)[:7]} / 현재 {p['head']['sha'][:7]} state={p['state']}")
    print(('STALE' if bad else 'FRESH') + f' — 확인 {checked}건, 불일치 {bad}건')
    return 1 if bad else 0

if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    a = sys.argv[1:]
    if a and a[0] == '--verify': sys.exit(verify(a[1]))
    notes = None
    if '--notes' in a: i = a.index('--notes'); notes = a[i + 1]; del a[i:i + 2]
    sys.stdout.write(make(a, notes))
