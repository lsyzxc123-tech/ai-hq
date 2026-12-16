"""변경 파일 -> 영향받는 시험. 소스(.py)는 import 역추적, 시험 파일은 자기 자신,
그 밖의 파일(워크플로·yaml·json·md)은 시험이 그 파일 이름을 문자열로 들고 있는지로 찾는다.
어느 시험에도 안 걸린 변경은 UNCOVERED 로 따로 낸다(= 회귀 보증 없음)."""
import os
from catalog import build
from core import read, is_test

DOC_EXT = ('.md', '.txt', '.png', '.jpg', '.jpeg', '.svg', '.gif')

def impact(root, changed, c=None):
    c = c or build(root)
    tests, hit, unc, docs = set(), {}, [], []
    names = {t: read(root, t) for t in c['tests']}
    for f in changed:
        if not os.path.exists(os.path.join(root, f)) and f not in c['by_source']:
            # 삭제된 파일: 이름으로 찾기
            pass
        if f.endswith(DOC_EXT) and not f.startswith(('rules/', 'registry/')):
            docs.append(f); continue
        ts = set()
        if is_test(f) and f in c['cover']: ts.add(f)
        ts |= set(c['by_source'].get(f, ()))
        if not ts:
            base = os.path.basename(f)
            ts |= {t for t, txt in names.items() if f in txt or base in txt}
        if ts: hit[f] = sorted(ts); tests |= ts
        else: unc.append(f)
    return {'tests': sorted(tests), 'by_file': hit, 'uncovered': sorted(unc), 'docs_only': sorted(docs)}
