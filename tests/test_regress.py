"""tools/regress (전사 회귀 검증 체계) 시험. 임시 저장소만 쓰고 네트워크·비용 없음.
결함 삽입·격리(jail)는 unshare·chroot 가 되는 Linux 에서만 돈다(안 되면 건너뜀 = NOT_RUN, 통과 아님)."""
import importlib.util, json, os, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools', 'regress'))
import catalog, donecheck, iface, impact, jail, mutate, risk
from core import changed_files

HAS_PYTEST = importlib.util.find_spec('pytest') is not None
JAIL_OK = jail.available()[0]


def mk(files, git=False):
    d = tempfile.mkdtemp()
    for n, t in files.items():
        p = os.path.join(d, n); os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, 'w', encoding='utf-8').write(t)
    if git:
        for a in (['init', '-q'], ['add', '-A'], ['commit', '-qm', 'x']):
            subprocess.check_call(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', *a])
    return d

LIB = 'def limit(x):\n    if x > 10:\n        return 10\n    return x\n\ndef ok(a, b):\n    return a and b\n'
STRONG = 'import lib\ndef test_limit():\n    assert lib.limit(11) == 10\n    assert lib.limit(10) == 10\n    assert lib.limit(3) == 3\n\ndef test_ok():\n    assert lib.ok(True, False) is False\n    assert lib.ok(False, True) is False\n    assert lib.ok(True, True) is True\n'
WEAK = 'import lib\ndef test_runs():\n    lib.limit(11)\n    lib.ok(True, False)\n'

class Catalog(unittest.TestCase):
    def test_cover_uncovered_and_named(self):
        d = mk({'lib.py': LIB, 'other.py': 'X = 1\n', 'run.py': 'Y = 2\n', 'tests/test_lib.py': 'import lib\nSCRIPT = "run.py"\n'})
        c = catalog.build(d)
        self.assertEqual(c['by_source']['lib.py'], ['tests/test_lib.py'])
        self.assertIn('other.py', c['uncovered'])
        self.assertNotIn('run.py', c['uncovered']); self.assertIn('run.py', c['named_only'])

    def test_transitive_import_counts(self):
        d = mk({'a.py': 'import b\n', 'b.py': 'import c\n', 'c.py': 'Z = 1\n', 'tests/test_a.py': 'import a\n'})
        c = catalog.build(d)
        self.assertEqual(c['by_source']['c.py'], ['tests/test_a.py'])
        self.assertEqual(c['direct']['c.py'], [])

    def test_unparseable_file_is_reported_not_crash(self):
        d = mk({'bad.py': 'def f(:\n', 'tests/test_x.py': 'pass\n'})
        self.assertEqual(catalog.build(d)['parse_fail'], ['bad.py'])

class Impact(unittest.TestCase):
    def test_change_maps_to_tests_and_flags_uncovered(self):
        d = mk({'lib.py': LIB, 'new.py': 'A = 1\n', 'tests/test_lib.py': 'import lib\n', '.github/workflows/t.yml': 'on: push\n', 'README.md': 'x'})
        r = impact.impact(d, ['lib.py', 'new.py', 'README.md', '.github/workflows/t.yml'])
        self.assertEqual(r['tests'], ['tests/test_lib.py'])
        self.assertEqual(sorted(r['uncovered']), ['.github/workflows/t.yml', 'new.py'])
        self.assertEqual(r['docs_only'], ['README.md'])

    def test_non_py_file_found_by_name_in_test(self):
        d = mk({'tests/test_wf.py': 'P = ".github/workflows/t.yml"\n', '.github/workflows/t.yml': 'x'})
        self.assertEqual(impact.impact(d, ['.github/workflows/t.yml'])['tests'], ['tests/test_wf.py'])

    def test_changed_files_handles_korean_path(self):
        d = mk({'a.py': '1\n'}, git=True)
        open(os.path.join(d, '지시.md'), 'w').write('x')
        subprocess.check_call(['git', '-C', d, 'add', '-A']); subprocess.check_call(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'y'])
        self.assertEqual(changed_files(d, 'HEAD~1'), ['지시.md'])

@unittest.skipUnless(JAIL_OK, '격리 불가 = NOT_RUN')
class Jail(unittest.TestCase):
    def run_py(self, code, work=None):
        work = work or tempfile.mkdtemp()
        return jail.run(work, ['-c', 'import os\nos.chdir("/w")\n' + code], 30), work

    def test_host_files_invisible_and_copy_visible(self):
        outside = tempfile.mkdtemp(); p = os.path.join(outside, 'host.txt'); open(p, 'w').write('x')
        work = tempfile.mkdtemp(); open(os.path.join(work, 'mine.txt'), 'w').write('y')
        (rc, out), _ = self.run_py(f'print(os.path.exists({p!r}), os.path.exists("/w/mine.txt"), os.path.exists("/home/user"), os.path.exists("/root"))', work)
        self.assertEqual(rc, 0, out); self.assertIn('False True False False', out)

    def test_system_dirs_read_only_and_copy_writable(self):
        (rc, out), work = self.run_py('try:\n    open("/usr/x", "w")\n    print("USR_WRITABLE")\nexcept OSError:\n    print("usr_ro")\nopen("/w/new.txt", "w").write("1")')
        self.assertIn('usr_ro', out); self.assertTrue(os.path.exists(os.path.join(work, 'new.txt')))
        self.assertFalse(os.path.exists('/usr/x'))

    def test_environment_is_not_inherited(self):
        os.environ['REGRESS_JAIL_PROBE'] = 'secret'
        try: (rc, out), _ = self.run_py('print("LEAK" if "REGRESS_JAIL_PROBE" in os.environ else "clean")')
        finally: del os.environ['REGRESS_JAIL_PROBE']
        self.assertIn('clean', out)

    def test_timeout_kills_and_reports(self):
        (rc, out), _ = (jail.run(tempfile.mkdtemp(), ['-c', 'import time\ntime.sleep(30)'], 2), None)
        self.assertEqual(rc, 'timeout')

    def test_probe_passes_on_this_host(self):
        self.assertTrue(jail.available(refresh=True)[0])


@unittest.skipUnless(HAS_PYTEST and JAIL_OK, 'pytest 또는 격리(unshare·chroot) 불가 = NOT_RUN')
class Mutation(unittest.TestCase):
    def test_strong_tests_kill_and_weak_tests_survive(self):
        strong = mutate.run(mk({'lib.py': LIB, 'tests/test_lib.py': STRONG}, git=True), 'lib.py', max_mutants=30)
        weak = mutate.run(mk({'lib.py': LIB, 'tests/test_lib.py': WEAK}, git=True), 'lib.py', max_mutants=30)
        self.assertEqual(strong['status'], 'OK'); self.assertEqual(weak['status'], 'OK')
        self.assertGreaterEqual(strong['score'], 0.8)
        self.assertLess(weak['score'], strong['score'])      # 시험이 약하면 점수가 실제로 낮아져야 한다
        self.assertTrue(weak['survivors'])

    def test_original_untouched_and_baseline_failure_reported(self):
        d = mk({'lib.py': LIB, 'tests/test_lib.py': STRONG}, git=True)
        mutate.run(d, 'lib.py', max_mutants=5)
        self.assertEqual(open(os.path.join(d, 'lib.py'), encoding='utf-8').read(), LIB)
        bad = mutate.run(mk({'lib.py': LIB, 'tests/test_lib.py': 'import lib\ndef test_x():\n    assert False\n'}, git=True), 'lib.py')
        self.assertEqual(bad['status'], 'BASELINE_FAIL')

    def test_untracked_secret_and_caller_env_never_reach_tests(self):
        probe = ('import os, lib\n'
                 'def test_isolated():\n'
                 '    assert "REGRESS_PROBE_TOKEN" not in os.environ\n'
                 '    assert not os.path.exists("leak.env")\n'
                 '    assert os.path.expanduser("~") != os.environ.get("REAL_HOME_MARK")\n'
                 '    assert lib.limit(11) == 10\n    assert lib.limit(3) == 3\n')
        d = mk({'lib.py': LIB, 'tests/test_lib.py': probe}, git=True)
        open(os.path.join(d, 'leak.env'), 'w').write('x')           # 추적 안 된 비밀 모양 파일
        os.environ['REGRESS_PROBE_TOKEN'] = 'x'
        try: r = mutate.run(d, 'lib.py', max_mutants=3)
        finally: del os.environ['REGRESS_PROBE_TOKEN']
        self.assertEqual(r['status'], 'OK', r)                       # 기준선이 통과 = 시험 안에서 위 단언이 모두 참

    def test_non_git_dir_aborts_instead_of_falling_back(self):
        d = mk({'lib.py': LIB, 'tests/test_lib.py': STRONG})           # git 저장소 아님
        open(os.path.join(d, 'leak.env'), 'w').write('x')
        r = mutate.run(d, 'lib.py', max_mutants=3)
        self.assertEqual(r['status'], 'TRACKED_LIST_UNAVAILABLE')      # 일반 순회 폴백 금지

    def test_setup_failure_aborts_before_any_test_runs_and_never_scores(self):
        """격리 설정 도중 실패(여기서는 존재하지 않는 폴더 바인드)하면 시험 코드가 시작되지 않고, 점수는 하나도 나오지 않는다."""
        marker = os.path.join(tempfile.mkdtemp(), 'ran')
        work = tempfile.mkdtemp()
        self.addCleanup(setattr, jail, '_OK', jail.available()[0] and (True, 'ok'))   # 사전 점검 캐시를 시험이 오염시키지 않게
        orig = jail._script
        jail._script = lambda root, w, argv: orig(root, w, argv).replace('mkdir -p "$R/w"', 'mount --bind /nonexistent_jail_dir "$R"; mkdir -p "$R/w"')
        try:
            rc, out = jail.run(work, ['-c', f'open({marker!r}, "w").write("x")'], 30)
        finally: jail._script = orig
        self.assertEqual(rc, 'jail_fail'); self.assertFalse(os.path.exists(marker))
        jail._script = lambda root, w, argv: orig(root, w, argv).replace('mkdir -p "$R/w"', 'mount --bind /nonexistent_jail_dir "$R"; mkdir -p "$R/w"')
        jail._OK = (True, 'ok')      # 사전 점검은 통과했는데 실행 시점에 설정이 실패하는 경우(매 실행 재확인)
        try: r = mutate.run(mk({'lib.py': LIB, 'tests/test_lib.py': STRONG}, git=True), 'lib.py', max_mutants=5)
        finally: jail._script = orig
        self.assertEqual(r['status'], 'ISOLATION_FAILED')
        self.assertNotIn('killed', r); self.assertNotIn('score', r)

    def test_runner_init_failure_after_ready_is_not_a_kill(self):
        """준비 표식 뒤에 실행기(pytest) 초기화가 실패해도 시험 결과로 세지 않는다."""
        work = tempfile.mkdtemp()
        argv, token = jail.pytest_argv(['no_such_test.py'])
        self.assertNotEqual(jail.run(work, argv, 30, require=token)[0], 'jail_fail')   # 정상 초기화(시험 파일 없음은 시험 쪽 결과)
        bad = ['-c', 'import os\nos.chdir("/w")\nimport pytest_does_not_exist']
        self.assertEqual(jail.run(work, bad, 30, require='X' + token)[0], 'jail_fail')   # 임포트 실패 = 표식 없음
        self.assertEqual(jail.run(work, ['-c', 'import sys\nsys.exit(3)'], 30, require=token)[0], 'jail_fail')
        hang = ['-c', 'import time\ntime.sleep(30)']
        self.assertEqual(jail.run(work, hang, 2, require=token)[0], 'jail_fail')          # 초기화 전 멈춤은 timeout 이 아니다

    def test_mutation_phase_runner_failure_yields_no_score(self):
        """기준선은 정상, 변이 단계에서 실행기 시작이 실패(표식 없음)해도 killed 로 집계하지 않고 점수 없이 중단."""
        d = mk({'lib.py': LIB, 'tests/test_lib.py': STRONG}, git=True)
        real = jail.pytest_argv; calls = {'n': 0}
        def flaky(tests):
            calls['n'] += 1
            if calls['n'] >= 3:
                return ['-c', 'import os\nos.chdir("/w")\nraise SystemExit(1)'], 'RUNNER_INIT_never_printed'
            return real(tests)
        jail.pytest_argv = flaky
        try: r = mutate.run(d, 'lib.py', max_mutants=10)
        finally: jail.pytest_argv = real
        self.assertEqual(r['status'], 'ISOLATION_FAILED'); self.assertNotIn('score', r); self.assertNotIn('killed', r)

    def test_runner_error_or_no_tests_after_good_baseline_is_not_a_kill(self):
        """기준선 통과 뒤 변이 회차에서 pytest 내부 오류(3)·사용법 오류(4)·수집 0건(5)·신호 종료가 나도 killed 가 늘지 않는다."""
        for code in (3, 4, 5, -9):
            with self.subTest(code=code):
                d = mk({'lib.py': LIB, 'tests/test_lib.py': STRONG}, git=True)
                real = mutate.run_tests; calls = {'n': 0}
                def fake(work, tests, timeout):
                    calls['n'] += 1
                    return real(work, tests, timeout) if calls['n'] == 1 else (code, 0.0)   # 1회차 = 기준선(진짜 실행)
                mutate.run_tests = fake
                try: r = mutate.run(d, 'lib.py', max_mutants=6)
                finally: mutate.run_tests = real
                self.assertEqual(r['status'], 'RUNNER_UNSTABLE', r)
                self.assertNotIn('killed', r); self.assertNotIn('score', r)

    def test_some_runner_errors_are_excluded_from_score(self):
        d = mk({'lib.py': LIB, 'tests/test_lib.py': STRONG}, git=True)
        real = mutate.run_tests; calls = {'n': 0}
        def fake(work, tests, timeout):
            calls['n'] += 1
            if calls['n'] == 1: return real(work, tests, timeout)
            return (5, 0.0) if calls['n'] == 2 else (1, 0.0)          # 변이 1회차만 수집 0건, 나머지는 시험 실패
        mutate.run_tests = fake
        try: r = mutate.run(d, 'lib.py', max_mutants=6)
        finally: mutate.run_tests = real
        self.assertEqual(r['status'], 'OK', r)
        self.assertEqual(r['runner_error'], 1)
        self.assertEqual(r['killed'] + r['survived'], r['tried'] - r['skipped'] - 1 - r['timeout'])
        self.assertEqual(r['score'], 1.0)

    def test_collection_error_from_mutant_counts_as_kill(self):
        """명시 기준: 변이가 대상 모듈 임포트를 깨뜨려 생긴 수집 오류(pytest 2)는 시험이 잡은 것으로 센다."""
        self.assertIn(2, mutate.KILL_CODES); self.assertIn(1, mutate.KILL_CODES)
        for code in (0, 3, 4, 5, -9, 'timeout'):
            self.assertNotIn(code, mutate.KILL_CODES)

    def test_exit2_without_collection_marker_is_runner_error(self):
        """문구 없는 종료 코드 2 는 킬이 아니다. 수집 오류 문구가 있을 때만 킬."""
        real = jail.run
        try:
            jail.run = lambda work, argv, timeout, require=None: (2, 'KeyboardInterrupt\n')
            self.assertEqual(mutate.run_tests('.', ['t.py'], 5)[0], 'runner_error')
            jail.run = lambda work, argv, timeout, require=None: (2, 'ERROR collecting tests/t.py\n')
            self.assertEqual(mutate.run_tests('.', ['t.py'], 5)[0], 2)
        finally: jail.run = real

    def test_mid_run_isolation_failure_discards_partial_scores(self):
        d = mk({'lib.py': LIB, 'tests/test_lib.py': STRONG}, git=True)
        real = jail.run; calls = {'n': 0}
        def flaky(work, argv, timeout, require=None):
            calls['n'] += 1
            return ('jail_fail', 'inject') if calls['n'] >= 4 else real(work, argv, timeout, require)
        jail.run = flaky
        try: r = mutate.run(d, 'lib.py', max_mutants=10)
        finally: jail.run = real
        self.assertEqual(r['status'], 'ISOLATION_FAILED'); self.assertNotIn('score', r)

    def test_exposed_dirs_are_fixed_and_read_only(self):
        self.assertEqual(jail.SYSTEM_DIRS, ('/usr', '/lib', '/lib64', '/bin', '/sbin'))
        s = jail._script('/r', '/w', ['-c', 'pass'])
        self.assertNotIn('--rbind', s)                       # 하위 마운트를 끌고 오지 않는다
        self.assertEqual(s.count('remount,ro,bind'), len([d for d in jail.SYSTEM_DIRS if os.path.isdir(d)]))

    def test_runtime_outside_fixed_dirs_is_refused_not_exposed(self):
        saved = sys.executable; jail._OK = None
        try:
            sys.executable = '/home/someone/venv/bin/python'
            ok, why = jail._runtime_ok()
        finally: sys.executable = saved; jail._OK = None
        self.assertFalse(ok); self.assertIn('고정 노출 폴더 밖', why)

    def test_isolation_unavailable_means_no_run_at_all(self):
        saved = jail.available; jail.available = lambda refresh=False: (False, 'forced')
        try: r = mutate.run(mk({'lib.py': LIB, 'tests/test_lib.py': STRONG}, git=True), 'lib.py')
        finally: jail.available = saved
        self.assertEqual(r['status'], 'ISOLATION_UNAVAILABLE')
        self.assertNotIn('allow_no_netns', mutate.run.__code__.co_varnames)   # 예외 인자 없음

    def test_target_without_tests(self):
        d = mk({'lib.py': LIB, 'x.py': 'A = 1\n', 'tests/test_lib.py': 'import lib\n'}, git=True)
        self.assertEqual(mutate.run(d, 'x.py')['status'], 'NO_TESTS'); self.assertEqual(mutate.run(d, 'nope.py')['status'], 'NOT_A_SOURCE')

class Risk(unittest.TestCase):
    def test_grades(self):
        none = {'tests': ['t'], 'uncovered': []}
        self.assertEqual(risk.classify(['docs/a.md'], none)['grade'], 'C')
        self.assertEqual(risk.classify(['tests/test_a.py'], none)['grade'], 'B')
        self.assertEqual(risk.classify(['hq_core/router.py'], none)['grade'], 'A')
        self.assertEqual(risk.classify(['.github/workflows/x.yml'], none)['grade'], 'S')
        self.assertEqual(risk.classify(['dashboard/ledger.py'], none)['grade'], 'S')

    def test_uncovered_and_weak_tests_raise_risk_never_lower_grade(self):
        base = risk.classify(['hq_core/router.py'], {'tests': ['t'], 'uncovered': []})
        worse = risk.classify(['hq_core/router.py'], {'tests': [], 'uncovered': ['hq_core/router.py']}, mutation=0.5)
        self.assertGreater(worse['score'], base['score']); self.assertEqual(worse['grade'], base['grade'])
        self.assertEqual(risk.classify(['a.py'], {'tests': ['t'], 'uncovered': []}, ci_required_ok=False)['risk'], 'HIGH')

    def test_s_grade_needs_independent_review(self):
        r = risk.classify(['rules/approval.md'], {'tests': [], 'uncovered': []})
        self.assertTrue(any('독립 검토' in x for x in r['required']))

class DoneCheck(unittest.TestCase):
    OK = '검증: PASS 1633 tests OK `python -m unittest` (HEAD abc1234)\n'
    def test_claim_without_verification_blocked(self):
        self.assertEqual(donecheck.check('작업 완료했다.')['verdict'], 'BLOCK')

    def test_pass_without_evidence_blocked(self):
        r = donecheck.check('검증: PASS\n')
        self.assertEqual(r['verdict'], 'BLOCK'); self.assertTrue(any(x.startswith('D2') for x in r['fail']))

    def test_heading_with_pass_word_is_not_a_claim(self):
        self.assertEqual(donecheck.check('## 구현 (PASS)\n' + self.OK)['verdict'], 'ALLOW')

    def test_pass_with_evidence_allowed(self):
        self.assertEqual(donecheck.check(self.OK)['verdict'], 'ALLOW')

    def test_stale_sha_blocked(self):
        r = donecheck.check(self.OK, head='deadbeef' + '0' * 32)
        self.assertTrue(any(x.startswith('D3') for x in r['fail']))
        self.assertEqual(donecheck.check(self.OK, head='abc1234' + '0' * 33)['verdict'], 'ALLOW')

    def test_pass_without_any_sha_blocked_when_head_known(self):
        r = donecheck.check('검증: PASS 12 tests OK\n', head='abc1234' + '0' * 33)
        self.assertEqual(r['verdict'], 'BLOCK'); self.assertTrue(any('D3' in x for x in r['fail']))
        self.assertEqual(donecheck.check('검증: NOT_RUN 서버\n', head='abc1234' + '0' * 33)['verdict'], 'ALLOW')

    def test_all_pass_without_count_and_done_with_not_run(self):
        self.assertTrue(any(x.startswith('D4') for x in donecheck.check('전체 시험 통과\nPASS')['fail']))
        r = donecheck.check('## 작업 완료\n검증: NOT_RUN 실제 서버\n')
        self.assertTrue(any(x.startswith('D5') for x in r['fail']))

    def test_impacted_test_missing_from_report(self):
        r = donecheck.check(self.OK, impacted=['tests/test_ledger.py'])
        self.assertTrue(any(x.startswith('D6') for x in r['fail']))
        self.assertEqual(donecheck.check(self.OK + 'test_ledger.py PASS 12 tests\n', impacted=['tests/test_ledger.py'])['verdict'], 'ALLOW')

class Iface(unittest.TestCase):
    C = [{'name': 'n', 'producer': {'repo': 'p', 'file': 'a.py', 'must_contain': ['SHEET']}, 'consumer': {'repo': 'c', 'file': 'b.py', 'must_contain': ['SHEET']}}]
    def base(self, p, c):
        d = tempfile.mkdtemp()
        for repo, f, t in (('p', 'a.py', p), ('c', 'b.py', c)):
            os.makedirs(os.path.join(d, repo)); open(os.path.join(d, repo, f), 'w').write(t)
        return d
    def test_pass_fail_notrun(self):
        self.assertEqual(iface.check(self.base('SHEET', 'SHEET'), self.C)[0]['status'], 'PASS')
        self.assertEqual(iface.check(self.base('RENAMED', 'SHEET'), self.C)[0]['status'], 'FAIL')
        d = self.base('SHEET', 'SHEET'); import shutil; shutil.rmtree(os.path.join(d, 'c'))
        self.assertEqual(iface.check(d, self.C)[0]['status'], 'NOT_RUN')
    def test_shipped_contracts_are_wellformed(self):
        for c in iface.load(): self.assertTrue(c['producer']['must_contain'] and c['consumer']['must_contain'])

if __name__ == '__main__': unittest.main()
