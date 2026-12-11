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
        d = mkrepo({'s.py': '"""token = abcd1234efgh"""\n', 'p.py': '"""수익률 12.5% 달성"""\n', 'ok.py': '"""평범한 설명"""\n'})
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
