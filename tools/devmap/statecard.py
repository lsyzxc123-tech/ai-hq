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
            stale = '' if cur.get(r.get('repo')) in (None, r['base_sha']) else ' ⚠낡음(기준 SHA가 현재와 다름)'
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
    lines += notes_block(notes, cur)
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
