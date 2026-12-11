"""tools/devmap (코드 지도·인수인계 카드) 시험. 임시 저장소·가짜 gh 만 쓴다(네트워크 없음).
자격증명 모양 문자열은 저장소 유출 검사(test_hq_phase8)에 걸리므로 실행 시 조합한다."""
import base64, contextlib, datetime, io, json, os, re, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools', 'devmap'))
import codemap, statecard

def G(d, *a):
    return subprocess.check_output(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', *a], text=True, encoding='utf-8').strip()

def mkrepo(files):
    d = tempfile.mkdtemp(); G(d, 'init', '-q')
    for n, t in files.items():
        os.makedirs(os.path.dirname(os.path.join(d, n)) or d, exist_ok=True)
        with open(os.path.join(d, n), 'w', encoding='utf-8') as fh: fh.write(t)
    G(d, 'add', '-A'); G(d, 'commit', '-qm', 'x')
    return d

def write(path, text):
    with open(path, 'w', encoding='utf-8') as fh: fh.write(text)

def tmpfile(name, text):
    p = os.path.join(tempfile.mkdtemp(), name); write(p, text); return p

class CodeMap(unittest.TestCase):
    def test_header_sha_time_and_parse_error_shown(self):
        d = mkrepo({'a.py': '"""A 모듈."""\nimport b\n', 'b.py': 'def f(:\n', 'n.txt': 'x'})
        out = codemap.render(d); sha = G(d, 'rev-parse', 'HEAD')
        self.assertIn(f'commit={sha}', out.splitlines()[0]); self.assertIn('generated=', out.splitlines()[0])
        self.assertIn('파싱 실패 1: b.py', out); self.assertIn('b.py|PARSE_FAIL', out); self.assertIn('.py 아님 1개', out)
    def test_import_edge_and_usedby(self):
        d = mkrepo({'a.py': 'import b\n', 'b.py': 'X=1\n'}); out = codemap.render(d)
        self.assertIn('uses:b.py', out); self.assertIn('usedby:1', [l for l in out.splitlines() if l.startswith('b.py|')][0])
    def test_secret_and_number_docstrings_masked(self):
        d = mkrepo({'s.py': '"""tok' + 'en = abcd1234efgh"""\n', 'p.py': '"""수익률 12.5% 달성"""\n', 'ok.py': '"""평범한 설명"""\n'})
        out = codemap.render(d)
        self.assertNotIn('abcd1234efgh', out); self.assertNotIn('12.5%', out); self.assertIn('평범한 설명', out)
        self.assertIn('가림(시크릿·수치 의심 문서줄) 2건', out)
    def test_zero_cost_phrase_not_masked_but_amount_is(self):
        d = mkrepo({'z.py': '"""읽기 전용, 비용 $0."""\n', 'm.py': '"""한도 $5 설정"""\n'}); out = codemap.render(d)
        self.assertIn('비용 $0', out); self.assertNotIn('$5', out)
    def test_read_only(self):
        d = mkrepo({'a.py': 'X=1\n'}); before = G(d, 'status', '--porcelain'); codemap.render(d)
        self.assertEqual(G(d, 'status', '--porcelain'), before)

    # --- GPT 19:36: 작업트리와 커밋 구분, 기준 커밋 직접 분석
    def test_map_is_commit_content_not_worktree(self):
        d = mkrepo({'a.py': 'def committed_fn():\n    pass\n'})
        write(os.path.join(d, 'a.py'), 'def worktree_only_fn():\n    pass\n')   # 커밋 안 한 변경
        write(os.path.join(d, 'new.py'), 'X=1\n')                              # 추적 안 된 파일
        out = codemap.render(d)
        self.assertIn('committed_fn', out); self.assertNotIn('worktree_only_fn', out); self.assertNotIn('new.py|', out)
        self.assertIn('작업트리에 변경된 .py 1개·추적 안 된 .py 1개는 반영되지 않았다', out)
        self.assertIn('지금 작업트리의 지도가 아님', out); self.assertIn('source=commit-content', out.splitlines()[0])
    def test_clean_worktree_says_same_as_commit(self):
        d = mkrepo({'a.py': 'X=1\n'}); self.assertIn('변경·추적 안 된 .py 없음', codemap.render(d))
    def test_render_older_rev_uses_that_commits_content(self):
        d = mkrepo({'a.py': 'def old_fn():\n    pass\n'}); old = G(d, 'rev-parse', 'HEAD')
        write(os.path.join(d, 'a.py'), 'def new_fn():\n    pass\n'); G(d, 'commit', '-qam', 'y')
        out = codemap.render(d, old); self.assertIn('old_fn', out); self.assertNotIn('new_fn', out); self.assertIn(f'commit={old}', out)

    # --- 의존성 잘림·추정 간선 표시
    def test_dependency_truncation_and_loose_edges_are_marked(self):
        files = {f'm{i}.py': 'X=1\n' for i in range(8)}
        files['hub.py'] = ''.join(f'import m{i}\n' for i in range(8))
        files['sub/script.py'] = 'import m0\n'   # 폴더 밖 sys.path 식 → 추정 간선
        d = mkrepo(files); out = codemap.render(d)
        hub = [l for l in out.splitlines() if l.startswith('hub.py|')][0]
        self.assertIn('+2개 더', hub); self.assertIn('loose~추정:', hub)
        self.assertIn("의존성 목록이 잘려 '+N개 더' 로 줄인 파일 1개", out); self.assertIn('추정', out.splitlines()[4])
        self.assertIn('정확도 미검증', out.splitlines()[4])

    # --- check: 종료코드 구분
    def mapfile(self, d, header_edit=None):
        txt = codemap.render(d)
        if header_edit: txt = header_edit(txt)
        return tmpfile('m.txt', txt)
    def test_check_fresh_stale_by_sha_and_age(self):
        d = mkrepo({'a.py': 'X=1\n'}); p = self.mapfile(d)
        self.assertEqual(codemap.check(d, p)[0], 0)
        self.assertEqual(codemap.check(d, p, max_age_h=-1)[0], 1)
        write(os.path.join(d, 'a.py'), 'Y=2\n'); G(d, 'commit', '-qam', 'y')
        code, msg = codemap.check(d, p); self.assertEqual(code, 1); self.assertIn('SHA 불일치', msg)
    def test_check_local_ref_label_does_not_claim_remote_freshness(self):
        d = mkrepo({'a.py': 'X=1\n'}); p = self.mapfile(d); G(d, 'branch', 'other')
        code, msg = codemap.check(d, p, ref='other'); self.assertEqual(code, 0)
        self.assertIn('로컬 ref other', msg); self.assertIn('원격 최신성은 확인하지 않음', msg)
    def test_check_remote_uses_ls_remote(self):
        remote = tempfile.mkdtemp(); subprocess.check_call(['git', 'init', '-q', '--bare', remote])
        d = mkrepo({'a.py': 'X=1\n'}); br = G(d, 'branch', '--show-current')
        G(d, 'remote', 'add', 'origin', remote); G(d, 'push', '-q', 'origin', br)
        p = self.mapfile(d)
        code, msg = codemap.check(d, p, remote=f'origin:{br}'); self.assertEqual(code, 0); self.assertIn('ls-remote 확인', msg)
        write(os.path.join(d, 'a.py'), 'Y=2\n'); G(d, 'commit', '-qam', 'y'); G(d, 'push', '-q', 'origin', br)   # 원격이 앞섬
        code, msg = codemap.check(d, p, remote=f'origin:{br}'); self.assertEqual(code, 1); self.assertIn('원격 origin', msg)
    def test_check_remote_unreachable_is_unknown_not_fresh(self):
        d = mkrepo({'a.py': 'X=1\n'}); p = self.mapfile(d); G(d, 'remote', 'add', 'origin', os.path.join(tempfile.mkdtemp(), 'nope'))
        code, msg = codemap.check(d, p, remote='origin:main'); self.assertEqual(code, 2); self.assertIn('UNKNOWN', msg)
    def test_check_corrupt_missing_header_file_and_future_time(self):
        d = mkrepo({'a.py': 'X=1\n'})
        self.assertEqual(codemap.check(d, os.path.join(tempfile.mkdtemp(), 'nofile'))[0], 3)
        self.assertEqual(codemap.check(d, tmpfile('m.txt', ''))[0], 3)
        self.assertEqual(codemap.check(d, tmpfile('m.txt', '# 아무 줄\n'))[0], 3)
        no_time = self.mapfile(d, lambda t: t.replace(' generated=', ' gen='))
        self.assertEqual(codemap.check(d, no_time)[0], 3)
        future = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)).strftime('%Y-%m-%dT%H:%MZ')
        p = self.mapfile(d, lambda t: __import__('re').sub(r'generated=\S+', f'generated={future}', t, count=1))
        code, msg = codemap.check(d, p); self.assertEqual(code, 3); self.assertIn('미래', msg)

    # --- D2: 생성 전에 전체 SHA 확정, 이후 분석은 그 SHA 만
    def test_head_moving_during_generation_does_not_mix_commits(self):
        d = mkrepo({'a.py': 'def old_fn():\n    pass\n'}); old = G(d, 'rev-parse', 'HEAD')
        real = codemap.blobs
        def moving(root, rev, files):
            out = real(root, rev, files)          # 이 커밋의 내용을 읽은 직후에 HEAD 가 움직인다
            write(os.path.join(root, 'a.py'), 'def new_fn():\n    pass\n'); G(root, 'commit', '-qam', 'moved')
            return out
        codemap.blobs = moving
        try: out = codemap.render(d)
        finally: codemap.blobs = real
        new = G(d, 'rev-parse', 'HEAD'); self.assertNotEqual(old, new)
        self.assertIn(f'commit={old}', out.splitlines()[0]); self.assertIn('old_fn', out); self.assertNotIn('new_fn', out)
        self.assertIn('주의: 생성 중 HEAD 가', out); self.assertIn(new[:7], out)
    def test_analysis_uses_only_the_pinned_sha_not_a_moving_name(self):
        d = mkrepo({'a.py': 'def one():\n    pass\n'}); sha = codemap.resolve(d, 'HEAD')
        seen = []; real = codemap.blobs
        def spy(root, rev, files): seen.append(rev); return real(root, rev, files)
        codemap.blobs = spy
        try: codemap.render(d)
        finally: codemap.blobs = real
        self.assertEqual(seen, [sha]); self.assertRegex(seen[0], r'^[0-9a-f]{40}$')
    def test_symbolic_name_is_resolved_to_full_sha_and_bad_name_fails(self):
        d = mkrepo({'a.py': 'X=1\n'}); self.assertRegex(codemap.resolve(d, 'HEAD'), r'^[0-9a-f]{40}$')
        with self.assertRaises(subprocess.CalledProcessError): codemap.resolve(d, 'no-such-ref')

    # --- D5: 본문 누락·절단 탐지 (헤더 일치만으로 무결성 확정 금지)
    def intact(self):
        d = mkrepo({'a.py': 'import b\n', 'b.py': 'X=1\n', 'c.py': 'Y=2\n'}); return d, codemap.render(d)
    def test_intact_map_passes_body_check(self):
        d, txt = self.intact(); self.assertEqual(codemap.check(d, tmpfile('m.txt', txt))[0], 0)
    def test_truncated_map_with_valid_header_is_corrupt(self):
        d, txt = self.intact(); cut = txt.rsplit('\n', 3)[0] + '\n'   # 헤더는 멀쩡, 끝 줄(들) 절단
        code, msg = codemap.check(d, tmpfile('m.txt', cut)); self.assertEqual(code, 3); self.assertIn('본문 무결성', msg)
    def test_missing_middle_row_is_corrupt(self):
        d, txt = self.intact(); lines = txt.split('\n'); i = next(k for k, l in enumerate(lines) if l.startswith('b.py|')); del lines[i]
        self.assertEqual(codemap.check(d, tmpfile('m.txt', '\n'.join(lines)))[0], 3)
    def test_edited_row_is_corrupt(self):
        d, txt = self.intact(); self.assertEqual(codemap.check(d, tmpfile('m.txt', txt.replace('c.py|', 'c.py|조작된 설명 ', 1)))[0], 3)
    def test_missing_integrity_line_or_end_marker_is_corrupt(self):
        d, txt = self.intact()
        no_int = '\n'.join(l for l in txt.split('\n') if not l.startswith('# 무결성:'))
        self.assertEqual(codemap.check(d, tmpfile('m.txt', no_int))[0], 3)
        self.assertEqual(codemap.check(d, tmpfile('m.txt', txt.replace('# END rows=3\n', '')))[0], 3)
    def test_limitation_is_written_in_the_map_itself(self):
        d, txt = self.intact(); self.assertIn('헤더 일치만으로 본문을 보증하지 않는다', txt); self.assertIn('악의적 재생성은 못 막음', txt)

class MaskCorpus(unittest.TestCase):
    """가림 패턴 오탐(멀쩡한 줄을 가림)·미탐(위험한 줄을 놓침) 목록."""
    MUST_MASK = ["api_" + "key = abcdef1234567890", "gh" + "p_" + "A" * 24, "sk" + "-" + "b" * 20, "AK" + "IA" + "C" * 16,
                 "-----BEGIN " + "RSA PRIVATE KEY-----", "ey" + "JhbGciOiJ.ey" + "JzdWIiOiJ4", "비밀번호" + ": hunter2xyz",
                 "ocid1.instance.oc1.ap-osaka", "서버 10.0.3.7 사용", "192.168.0.12", "한도 $5", "수익 12.5%", "비율 0.375",
                 "잔고 1,234,567", "금액 1500000", "a" * 40, "0123456789abcdef" * 2]
    MUST_KEEP = ["읽기 전용, AI 호출 없음, 비용 $0", "Phase 1B 합성 실행기", "승인 원장을 읽는다", "2026-12-11 추가", "시험 80개",
                 "v2 설계", "PR #235 참고", "12시간 지나면 낡음"]
    def test_must_mask(self):
        for t in self.MUST_MASK: self.assertTrue(codemap.scrub(t)[1], f'미탐: {t}')
    def test_must_keep(self):
        for t in self.MUST_KEEP: self.assertFalse(codemap.scrub(t)[1], f'오탐: {t}')
    def test_known_conservative_false_positive(self):
        self.assertTrue(codemap.scrub('Python 3.12 필요')[1])

LEDGER = [
    {'seq': 1, 'key': 'k1', 'kind': '승인', 'state': 'QUEUED', 'task': 't-open', 'at': 'x'},
    {'seq': 2, 'key': 'k2', 'kind': '승인', 'state': 'QUEUED', 'task': 't-done', 'at': 'x'},
    {'seq': 3, 'key': 'k3', 'kind': '실행', 'state': 'COMPLETED', 'task': 't-done', 'at': 'x'},
    {'seq': 4, 'key': 'k4', 'kind': '승인', 'state': 'BLOCKED', 'task': 't-blocked', 'target': 'o/r#7', 'at': 'x'},
]
DECS = [{'id': 'D-1'}]
A, B, C = 'a' * 40, 'b' * 40, 'c' * 40

class Reconcile(unittest.TestCase):
    def pr(self, ref): return {'o/r#7': {'state': 'open', 'merged': False, 'head': A}, 'o/r#8': {'state': 'closed', 'merged': True, 'head': B}}.get(ref)
    def run_(self, holds, kind='holds'): return statecard.reconcile({kind: holds}, DECS, LEDGER, self.pr)
    def h(self, **kw): return dict({'text': 'h', 'author': 'a', 'at': 't', 'base_sha': A}, **kw)
    def test_open_ledger_hides_closed_tasks(self):
        out = '\n'.join(statecard.ledger_block(LEDGER))
        self.assertIn('t-open', out); self.assertIn('t-blocked', out); self.assertNotIn('t-done', out)
    def test_consistent_hold_has_no_warning(self):
        self.assertEqual(self.run_([self.h(ref='o/r#7')]), []); self.assertEqual(self.run_([self.h(ref='t-blocked')]), [])
    def test_hold_on_merged_pr_warns(self): self.assertTrue(any('merged' in w for w in self.run_([self.h(ref='o/r#8')])))
    def test_hold_contradicting_ledger_warns(self): self.assertTrue(any('모순' in w for w in self.run_([self.h(ref='t-done')])))
    def test_unknown_decision_and_missing_ref_warn(self):
        self.assertTrue(any('없음' in w for w in self.run_([self.h(ref='D-9')]))); self.assertTrue(any('ref 없음' in w for w in self.run_([self.h()])))
    def test_pr_head_changed_warns(self): self.assertTrue(any('head 가' in w for w in self.run_([self.h(ref='o/r#7', base_sha=C)])))
    def test_pr_lookup_failure_is_unknown_not_silent(self): self.assertTrue(any('UNKNOWN' in w for w in self.run_([self.h(ref='o/r#99')])))
    def test_short_sha_is_not_compared_by_prefix(self):
        w = self.run_([self.h(ref='o/r#7', base_sha=A[:7])])
        self.assertTrue(any('전체 SHA' in x for x in w)); self.assertFalse(any('head 가 메모 기준과 다름' in x for x in w))

class Notes(unittest.TestCase):
    def notes(self, obj):
        p = tmpfile('n.json', json.dumps(obj)); return '\n'.join(statecard.notes_block(p, {'r': C}))
    def e(self, **kw): return dict({'repo': 'r', 'text': 't', 'author': 'a', 'at': 'x', 'base_sha': A}, **kw)
    def test_stale_by_full_sha_and_invalid_when_fields_missing(self):
        out = self.notes({'next': [self.e()], 'defects': [dict(self.e(), author='')], 'holds': []})
        self.assertIn('⚠낡음', out); self.assertIn('[무효: author]', out); self.assertIn('HOLD: 미기재', out)
    def test_short_base_sha_is_invalid_not_stale_compared(self):
        out = self.notes({'next': [self.e(base_sha=C[:7])]})
        self.assertIn('[무효: base_sha(전체 40자 아님)]', out); self.assertNotIn('낡음', out)
    def test_no_notes_is_unrecorded_not_invented(self): self.assertIn('미기재', '\n'.join(statecard.notes_block(None, {})))
    def test_secret_in_title_masked(self): self.assertEqual(statecard.clean('tok' + 'en = abcdef123456', 50), '[가림]')

LEDGER_SRC = ('lsyzxc123-tech/ai-hq-inbox', 'ledger.jsonl'); DEC_SRC = ('lsyzxc123-tech/ai-hq-inbox', 'decisions/2026-12.jsonl')
LSHA, DSHA = 'd' * 40, 'e' * 40

def card_text(repos, complete=True, when=None, short=False, sources=True):
    when = when or datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%MZ')
    out = [f'# 상태 카드 — 생성 {when} (x)', '# 완전성: ' + ('완전' if complete else '불완전 — UNKNOWN: x')]
    for repo, (main, prs) in repos.items():
        out += ['', f'## {repo}', f"- main HEAD `{main[:7] if short else main}` (t) m", f'- 열린 PR {len(prs)}개 · 목록 완전']
        for n, (head, draft) in prs.items(): out.append(f"  - PR#{n} {'draft ' if draft else 'ready '}head `{head}` 갱신 t x")
    if sources:
        out += ['', '## 원본 기록 지문', f'- decisions {DEC_SRC[0]}/{DEC_SRC[1]} blob `{DSHA}`', f'- ledger {LEDGER_SRC[0]}/{LEDGER_SRC[1]} blob `{LSHA}`']
    return '\n'.join(out) + '\n'

def contents_json(rows, sha):
    return {'encoding': 'base64', 'sha': sha, 'content': base64.b64encode('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows).encode('utf-8')).decode()}

class Verify(unittest.TestCase):
    """실제 gh 대신 가짜. now = 현재 GitHub 상태."""
    def setUp(self): self.orig = statecard.gh
    def tearDown(self): statecard.gh = self.orig
    def fake(self, main=A, prs=None, fail=False, lsha=LSHA, dsha=DSHA, src_fail=False):
        prs = prs if prs is not None else {5: (B, True)}
        def gh(path, raw=False):
            if fail: raise OSError('down')
            if path == 'repos/o/r': return {'default_branch': 'main'}
            if path == 'repos/o/r/commits/main': return {'sha': main}
            if path.startswith('repos/o/r/pulls?state=open'):
                return [{'number': n, 'draft': d, 'head': {'sha': h}} for n, (h, d) in prs.items()]
            if path.startswith('repos/o/r/pulls/'): return {'state': 'closed', 'merged': False}
            if path == f'repos/{LEDGER_SRC[0]}/contents/{LEDGER_SRC[1]}':
                if src_fail: raise OSError('403')
                return {'sha': lsha}
            if path == f'repos/{DEC_SRC[0]}/contents/{DEC_SRC[1]}':
                if src_fail: raise OSError('403')
                return {'sha': dsha}
            raise AssertionError(path)
        statecard.gh = gh
    def run_(self, text, max_age=24, **kw):
        self.fake(**kw); buf = io.StringIO()
        with contextlib.redirect_stdout(buf): code = statecard.verify(tmpfile('c.md', text), max_age)
        self.out = buf.getvalue(); return code
    def test_fresh(self): self.assertEqual(self.run_(card_text({'o/r': (A, {5: (B, True)})})), 0)
    def test_zero_checked_is_never_fresh(self):
        self.assertEqual(self.run_('# 상태 카드 — 생성 ' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%MZ') + ' (x)\n# 완전성: 완전\n'), 3)
    def test_missing_empty_and_garbage_card_is_corrupt(self):
        self.fake(); self.assertEqual(statecard.verify(os.path.join(tempfile.mkdtemp(), 'none.md')), 3)
        self.assertEqual(self.run_(''), 3); self.assertEqual(self.run_('아무 글\n'), 3)
    def test_future_creation_time_is_corrupt(self):
        future = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)).strftime('%Y-%m-%dT%H:%MZ')
        self.assertEqual(self.run_(card_text({'o/r': (A, {})}, when=future), prs={}), 3)
    def test_short_sha_in_card_is_corrupt(self): self.assertEqual(self.run_(card_text({'o/r': (A, {})}, short=True), prs={}), 3)
    def test_lookup_failure_is_unknown_not_fresh(self): self.assertEqual(self.run_(card_text({'o/r': (A, {5: (B, True)})}), fail=True), 2)
    def test_incomplete_card_is_unknown(self): self.assertEqual(self.run_(card_text({'o/r': (A, {})}, complete=False), prs={}), 2)
    def test_main_moved_is_stale(self): self.assertEqual(self.run_(card_text({'o/r': (A, {})}), main=C, prs={}), 1)
    def test_new_pr_detected(self): self.assertEqual(self.run_(card_text({'o/r': (A, {5: (B, True)})}), prs={5: (B, True), 6: (C, False)}), 1)
    def test_closed_pr_detected(self): self.assertEqual(self.run_(card_text({'o/r': (A, {5: (B, True)})}), prs={}), 1)
    def test_pr_head_change_detected(self): self.assertEqual(self.run_(card_text({'o/r': (A, {5: (B, True)})}), prs={5: (C, True)}), 1)
    def test_draft_state_change_detected(self): self.assertEqual(self.run_(card_text({'o/r': (A, {5: (B, True)})}), prs={5: (B, False)}), 1)
    def test_hundred_open_prs_is_unknown_not_fresh(self):
        prs = {n: (A, False) for n in range(1, 101)}; self.assertEqual(self.run_(card_text({'o/r': (A, prs)}), prs=prs), 2)
    # --- D1: 승인 원장·결정 기록 원본 변경 탐지
    def test_ledger_only_changed_is_stale(self):
        self.assertEqual(self.run_(card_text({'o/r': (A, {})}), prs={}, lsha='f' * 40), 1); self.assertIn('ORIGINAL-CHANGED ledger', self.out)
    def test_decisions_only_changed_is_stale(self):
        self.assertEqual(self.run_(card_text({'o/r': (A, {})}), prs={}, dsha='f' * 40), 1); self.assertIn('ORIGINAL-CHANGED decisions', self.out)
        self.assertNotIn('ledger', self.out.replace('ledger.jsonl', ''))
    def test_source_lookup_failure_is_unknown(self):
        self.assertEqual(self.run_(card_text({'o/r': (A, {})}), prs={}, src_fail=True), 2); self.assertIn('원본 조회 실패', self.out)
    def test_complete_card_without_source_fingerprints_is_corrupt(self):
        self.assertEqual(self.run_(card_text({'o/r': (A, {})}, sources=False), prs={}), 3)
    def test_fingerprint_line_with_nested_path_keeps_repo_and_path_split(self):
        repos, complete, sources, when = statecard.parse_card(card_text({'o/r': (A, {})}))
        self.assertEqual(sources['decisions'][0], DEC_SRC); self.assertEqual(sources['ledger'][0], LEDGER_SRC)
    # --- D4: 유효기간
    def old_card(self, hours):
        w = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)).strftime('%Y-%m-%dT%H:%MZ')
        return card_text({'o/r': (A, {})}, when=w)
    def test_card_older_than_24h_is_stale_even_if_everything_matches(self):
        self.assertEqual(self.run_(self.old_card(25), prs={}), 1); self.assertIn('EXPIRED', self.out)
    def test_card_within_24h_is_fresh_and_limit_is_configurable(self):
        self.assertEqual(self.run_(self.old_card(23), prs={}), 0)
        self.assertEqual(self.run_(self.old_card(3), prs={}, max_age=2), 1)
    def test_small_future_clock_skew_is_tolerated_but_large_is_corrupt(self):
        near = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=2)).strftime('%Y-%m-%dT%H:%MZ')
        self.assertEqual(self.run_(card_text({'o/r': (A, {})}, when=near), prs={}), 0)
        far = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=20)).strftime('%Y-%m-%dT%H:%MZ')
        self.assertEqual(self.run_(card_text({'o/r': (A, {})}, when=far), prs={}), 3)

class Make(unittest.TestCase):
    def setUp(self): self.orig = statecard.gh
    def tearDown(self): statecard.gh = self.orig
    def gh_for(self, ledger_rows=(), dec_rows=(), lsha=LSHA, dsha=DSHA, prs=(), title='m', fail_repos=()):
        def gh(path, raw=False):
            m = re.match(r'repos/o/(\w+)$', path)
            if m and m.group(1) in fail_repos: raise OSError('down')
            if path == 'repos/o/r': return {'default_branch': 'main'}
            if path == 'repos/o/r/commits/main': return {'sha': A, 'commit': {'committer': {'date': 't'}, 'message': title}}
            if path.startswith('repos/o/r/pulls?'): return list(prs)
            if path == f'repos/{LEDGER_SRC[0]}/contents/{LEDGER_SRC[1]}': return contents_json(ledger_rows, lsha)
            if path == f'repos/{DEC_SRC[0]}/contents/{DEC_SRC[1]}': return contents_json(dec_rows, dsha)
            if path.startswith('repos/o/') and fail_repos: raise OSError('down')
            raise AssertionError(path)
        return gh
    def test_required_repo_failure_marks_card_incomplete_unknown(self):
        statecard.gh = self.gh_for(fail_repos=('bad',))
        text, code = statecard.make(['o/r', 'o/bad'], None)
        self.assertEqual(code, 2); self.assertIn('# 완전성: 불완전 — UNKNOWN', text); self.assertIn('o/bad 조회 실패', text)
    def test_make_records_source_fingerprints_and_roundtrips_to_fresh_then_stale(self):
        statecard.gh = self.gh_for(ledger_rows=[{'seq': 1, 'key': 'k', 'state': 'QUEUED', 'task': 't'}], dec_rows=[{'id': 'D-1', 'subject': 's', 'ruling': 'r'}])
        text, code = statecard.make(['o/r'], None); self.assertEqual(code, 0)
        self.assertIn(f'blob `{LSHA}`', text); self.assertIn(f'blob `{DSHA}`', text)
        p = tmpfile('c.md', text)
        def fake_now(lsha):
            def gh(path, raw=False):
                if path == 'repos/o/r': return {'default_branch': 'main'}
                if path == 'repos/o/r/commits/main': return {'sha': A}
                if path.startswith('repos/o/r/pulls?'): return []
                if 'ledger.jsonl' in path: return {'sha': lsha}
                if 'decisions' in path: return {'sha': DSHA}
                raise AssertionError(path)
            return gh
        buf = io.StringIO()
        statecard.gh = fake_now(LSHA)
        with contextlib.redirect_stdout(buf): self.assertEqual(statecard.verify(p), 0)
        statecard.gh = fake_now('9' * 40)   # 원장만 바뀜
        with contextlib.redirect_stdout(buf): self.assertEqual(statecard.verify(p), 1)
    def test_source_without_content_is_unknown_not_silent(self):
        base = self.gh_for()
        def gh(path, raw=False):
            if 'ledger.jsonl' in path: return {'sha': LSHA, 'encoding': 'none'}   # 1MB 초과 등
            return base(path, raw)
        statecard.gh = gh; text, code = statecard.make(['o/r'], None)
        self.assertEqual(code, 2); self.assertIn('승인 원장 조회 실패', text)
    # --- D3: 구조 필드 SHA 만 예외, 나머지 40자 16진수는 가림
    def make_with(self, title='m', note_text='ok', author='a', ref=None, prs=()):
        statecard.gh = self.gh_for(title=title, prs=prs)
        n = {'repo': 'o/r', 'text': note_text, 'author': author, 'at': 't', 'base_sha': A}
        if ref: n['ref'] = ref
        return statecard.make(['o/r'], tmpfile('n.json', json.dumps({'next': [n], 'holds': []})))[0]
    def test_structural_shas_are_kept(self):
        pr = [{'number': 5, 'draft': True, 'head': {'sha': B}, 'title': 't', 'updated_at': 'u'}]
        text = self.make_with(prs=pr); self.assertIn(f'HEAD `{A}`', text); self.assertIn(f'head `{B}`', text); self.assertIn(f'blob `{LSHA}`', text)
    def test_40hex_in_human_memo_warning_and_titles_is_masked(self):
        h = '1234567890abcdef' * 2 + '12345678'   # 40자 16진수
        pr = [{'number': 5, 'draft': False, 'head': {'sha': B}, 'title': 'PR ' + h, 'updated_at': 'u'}]
        text = self.make_with(title='커밋 ' + h, note_text='메모 ' + h, author=h, ref='ref-' + h, prs=pr)
        self.assertNotIn(h, text); self.assertIn(f'HEAD `{A}`', text)
    def test_forged_structural_line_in_memo_cannot_smuggle_hex(self):
        h = 'abcdef0123456789' * 2 + 'abcdef01'
        text = self.make_with(note_text="x\n- main HEAD `" + h + "` (t) m\n  - PR#9 draft head `" + h + "` 갱신")
        self.assertNotIn(h, text)
    def test_secret_straddling_truncation_is_not_leaked_in_fragments(self):
        secret = 'gh' + 'p_' + 'Q' * 36
        for pre in (5, 50, 55, 59, 70, 110, 118):
            self.assertEqual(statecard.clean('x' * pre + secret, 60), '[가림]')
        text = self.make_with(title='y' * 55 + secret, note_text='z' * 115 + secret)
        self.assertNotIn('Q' * 6, text); self.assertNotIn('gh' + 'p_', text)
    def test_whole_card_redacts_secrets_from_human_input_and_warnings(self):
        secret = 'gh' + 'p_' + 'Z' * 30
        text = self.make_with(note_text='x ' + secret, author=secret, ref='ref-' + secret); self.assertNotIn(secret, text)
    def test_card_header_says_it_does_not_replace_original_records(self):
        statecard.gh = lambda path, raw=False: (_ for _ in ()).throw(OSError('x'))
        text, _ = statecard.make(['o/r'], None)
        self.assertIn('원본 승인 기록', text.splitlines()[0]); self.assertIn('승인·권한 근거 아님', text.splitlines()[0])

if __name__ == '__main__':
    unittest.main(verbosity=2)
