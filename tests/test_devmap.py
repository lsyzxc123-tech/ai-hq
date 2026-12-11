import json, os, subprocess, sys, tempfile, unittest, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools', 'devmap'))
import codemap, statecard

def mkrepo(files):
    d = tempfile.mkdtemp()
    g = lambda *a: subprocess.check_output(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', *a], text=True, encoding='utf-8')
    g('init', '-q')
    for n, t in files.items():
        os.makedirs(os.path.dirname(os.path.join(d, n)) or d, exist_ok=True)
        with open(os.path.join(d, n), 'w', encoding='utf-8') as fh: fh.write(t)
    g('add', '-A'); g('commit', '-qm', 'x')
    return d

class CodeMap(unittest.TestCase):
    def test_header_sha_time_and_parse_error_shown(self):
        d = mkrepo({'a.py': '"""A 모듈."""\nimport b\n', 'b.py': 'def f(:\n', 'n.txt': 'x'})
        out = codemap.render(d)
        sha = codemap.git(d, 'rev-parse', 'HEAD')
        self.assertIn(f'commit={sha}', out.splitlines()[0]); self.assertIn('generated=', out.splitlines()[0])
        self.assertIn('파싱 실패 1: b.py', out); self.assertIn('b.py|PARSE_FAIL', out); self.assertIn('.py 아님 1개', out)
    def test_import_edge_and_usedby(self):
        d = mkrepo({'a.py': 'import b\n', 'b.py': 'X=1\n'})
        out = codemap.render(d)
        self.assertIn('a.py||', out); self.assertIn('uses:b.py', out); self.assertIn('b.py||', out)
        self.assertIn('usedby:1', [l for l in out.splitlines() if l.startswith('b.py|')][0])
    def test_secret_and_number_docstrings_masked(self):
        d = mkrepo({'s.py': '"""tok' + 'en = abcd1234efgh"""\n', 'p.py': '"""수익률 12.5% 달성"""\n', 'ok.py': '"""평범한 설명"""\n'})
        out = codemap.render(d)
        self.assertNotIn('abcd1234efgh', out); self.assertNotIn('12.5%', out); self.assertIn('평범한 설명', out)
        self.assertIn('가림(시크릿·수치 의심 문서줄) 2건', out)
    def test_zero_cost_phrase_not_masked_but_amount_is(self):
        d = mkrepo({'z.py': '"""읽기 전용, 비용 $0."""\n', 'm.py': '"""한도 $5 설정"""\n'})
        out = codemap.render(d)
        self.assertIn('비용 $0', out); self.assertNotIn('$5', out)
    def test_stale_by_sha_and_age(self):
        d = mkrepo({'a.py': 'X=1\n'}); p = os.path.join(d, 'm.txt')
        with open(p, 'w', encoding='utf-8') as fh: fh.write(codemap.render(d))
        self.assertEqual(codemap.check(d, p)[0], 0)
        self.assertEqual(codemap.check(d, p, max_age_h=-1)[0], 1)  # 나이 초과
        with open(os.path.join(d, 'a.py'), 'a', encoding='utf-8') as fh: fh.write('Y=2\n')
        subprocess.check_call(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qam', 'y'])
        code, msg = codemap.check(d, p); self.assertEqual(code, 1); self.assertIn('SHA 불일치', msg)
    def test_dirty_worktree_flagged(self):
        d = mkrepo({'a.py': 'X=1\n'})
        with open(os.path.join(d, 'a.py'), 'a', encoding='utf-8') as fh: fh.write('Y=2\n')
        self.assertIn('지도≠작업트리', codemap.render(d))
    def test_read_only(self):
        d = mkrepo({'a.py': 'X=1\n'}); before = codemap.git(d, 'status', '--porcelain'); codemap.render(d)
        self.assertEqual(codemap.git(d, 'status', '--porcelain'), before)

class Card(unittest.TestCase):
    def test_notes_missing_fields_invalid_and_stale(self):
        d = tempfile.mkdtemp(); p = os.path.join(d, 'n.json')
        with open(p, 'w', encoding='utf-8') as fh: json.dump({'next': [{'repo': 'r', 'text': 't', 'author': 'a', 'at': 'x', 'base_sha': 'aaaaaaa1'}],
                   'defects': [{'repo': 'r', 'text': 'no author', 'at': 'x', 'base_sha': 'b'}]}, fh)
        out = '\n'.join(statecard.notes_block(p, {'r': 'ccccccc9'}))
        self.assertIn('⚠낡음', out); self.assertIn('[무효: author 없음]', out); self.assertIn('HOLD: 미기재', out)
    def test_no_notes_is_unrecorded_not_invented(self):
        self.assertIn('미기재', '\n'.join(statecard.notes_block(None, {})))
    def test_secret_in_title_masked(self):
        self.assertEqual(statecard.clean('token = abcdef123456', 50), '[가림]')
    def test_verify_detects_head_and_pr_change(self):
        card = '## o/r\n- main HEAD `' + 'a' * 40 + '` (t) m\n  - PR#5 draft head `' + 'b' * 40 + '` 갱신 t x\n'
        p = os.path.join(tempfile.mkdtemp(), 'c.md')
        with open(p, 'w', encoding='utf-8') as fh: fh.write(card)
        def fake(path, raw=False):
            if path == 'repos/o/r': return {'default_branch': 'main'}
            if path == 'repos/o/r/commits/main': return {'sha': 'c' * 40}
            if path == 'repos/o/r/pulls/5': return {'head': {'sha': 'b' * 40}, 'state': 'open'}
        statecard.gh = fake
        self.assertEqual(statecard.verify(p), 1)
        statecard_fake_same = lambda path, raw=False: ({'default_branch': 'main'} if path == 'repos/o/r' else {'sha': 'a' * 40} if path.endswith('main') else {'head': {'sha': 'b' * 40}, 'state': 'open'})
        statecard.gh = statecard_fake_same
        self.assertEqual(statecard.verify(p), 0)

if __name__ == '__main__':
    unittest.main(verbosity=2)


class MaskCorpus(unittest.TestCase):
    """가림 패턴 오탐(멀쩡한 줄을 가림)·미탐(위험한 줄을 놓침) 목록. 오탐은 안전한 쪽이라 일부 허용하되 목록으로 고정한다."""
    MUST_MASK = [  # 미탐 방지: 이 줄들은 반드시 가려져야 한다
        "api_" + "key = abcdef1234567890", "ghp_" + "A" * 24, "sk-" + "b" * 20, "AKIA" + "C" * 16,
        "-----BEGIN " + "RSA PRIVATE KEY-----", "ey" + "JhbGciOiJ.ey" + "JzdWIiOiJ4", "비밀번호" + ": hunter2xyz",
        "ocid1.instance.oc1.ap-osaka", "서버 10.0.3.7 사용", "192.168.0.12", "한도 $5", "수익 12.5%", "비율 0.375",
        "잔고 1,234,567", "금액 1500000", "a" * 40, "0123456789abcdef" * 2,
    ]
    MUST_KEEP = [  # 오탐 방지: 평범한 설명은 남아야 한다
        "읽기 전용, AI 호출 없음, 비용 $0", "Phase 1B 합성 실행기", "승인 원장을 읽는다", "2026-12-11 추가", "시험 80개",
        "v2 설계", "PR #235 참고", "12시간 지나면 낡음",
    ]
    def test_must_mask(self):
        for t in self.MUST_MASK:
            self.assertTrue(codemap.scrub(t)[1], f'미탐: {t}')
    def test_must_keep(self):
        for t in self.MUST_KEEP:
            self.assertFalse(codemap.scrub(t)[1], f'오탐: {t}')
    def test_known_conservative_false_positive(self):
        # 알려진 허용 오탐: 소수점 둘 이상(버전 3.12 등)은 수치로 보고 가린다 — 안전한 쪽 오탐
        self.assertTrue(codemap.scrub('Python 3.12 필요')[1])

class CodeMapRef(unittest.TestCase):
    def test_check_against_other_ref(self):
        d = mkrepo({'a.py': 'X=1\n'}); p = os.path.join(d, 'm.txt')
        with open(p, 'w', encoding='utf-8') as fh: fh.write(codemap.render(d))
        codemap.git(d, 'branch', 'other')
        self.assertEqual(codemap.check(d, p, ref='other')[0], 0)
        with open(os.path.join(d, 'a.py'), 'a', encoding='utf-8') as fh: fh.write('Y=2\n')
        codemap.git(d, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qam', 'y')
        codemap.git(d, 'branch', '-f', 'other', 'HEAD')
        code, msg = codemap.check(d, p, ref='other'); self.assertEqual(code, 1); self.assertIn('other', msg)

LEDGER = [
    {'seq': 1, 'key': 'k1', 'kind': '승인', 'state': 'QUEUED', 'task': 't-open', 'at': 'x'},
    {'seq': 2, 'key': 'k2', 'kind': '승인', 'state': 'QUEUED', 'task': 't-done', 'at': 'x'},
    {'seq': 3, 'key': 'k3', 'kind': '실행', 'state': 'COMPLETED', 'task': 't-done', 'at': 'x'},
    {'seq': 4, 'key': 'k4', 'kind': '승인', 'state': 'BLOCKED', 'task': 't-blocked', 'target': 'o/r#7', 'at': 'x'},
]
DECS = [{'id': 'D-1'}]

class Reconcile(unittest.TestCase):
    def pr(self, ref): return {'o/r#7': {'state': 'open', 'merged': False, 'head': 'a' * 40},
                               'o/r#8': {'state': 'closed', 'merged': True, 'head': 'b' * 40}}.get(ref)
    def run_(self, holds, kind='holds'):
        return statecard.reconcile({kind: holds}, DECS, LEDGER, self.pr)
    def h(self, **kw): return dict({'text': 'h', 'author': 'a', 'at': 't', 'base_sha': 'a' * 40}, **kw)
    def test_open_ledger_hides_closed_tasks(self):
        out = '\n'.join(statecard.ledger_block(LEDGER))
        self.assertIn('t-open', out); self.assertIn('t-blocked', out); self.assertNotIn('t-done', out)
    def test_consistent_hold_has_no_warning(self):
        self.assertEqual(self.run_([self.h(ref='o/r#7')]), [])
        self.assertEqual(self.run_([self.h(ref='t-blocked')]), [])
    def test_hold_on_merged_pr_warns(self):
        self.assertTrue(any('merged' in w for w in self.run_([self.h(ref='o/r#8')])))
    def test_hold_contradicting_ledger_warns(self):
        self.assertTrue(any('모순' in w for w in self.run_([self.h(ref='t-done')])))
    def test_unknown_decision_and_missing_ref_warn(self):
        self.assertTrue(any('없음' in w for w in self.run_([self.h(ref='D-9')])))
        self.assertTrue(any('ref 없음' in w for w in self.run_([self.h()])))
    def test_pr_head_changed_warns(self):
        self.assertTrue(any('head 가' in w for w in self.run_([self.h(ref='o/r#7', base_sha='c' * 40)])))
    def test_pr_lookup_failure_is_unknown_not_silent(self):
        self.assertTrue(any('UNKNOWN' in w for w in self.run_([self.h(ref='o/r#99')])))
    def test_card_header_states_not_an_approval_basis(self):
        src = open(os.path.join(os.path.dirname(os.path.abspath(statecard.__file__)), 'statecard.py'), encoding='utf-8').read()
        self.assertIn('승인·권한 근거 아님', src)
