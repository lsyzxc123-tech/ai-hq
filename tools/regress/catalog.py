"""저장소별 핵심 기능 시험 목록. 시험 파일 -> 그 시험이 (간접 포함) 쓰는 소스 파일.
소스 파일 -> 이를 덮는 시험 목록(역방향)과 시험이 하나도 없는 소스(미덮개)를 함께 낸다."""
import os, re
from core import graph, is_test, closure, read

def build(root):
    files, g, bad = graph(root)
    tests = [f for f in files if is_test(f)]
    src = [f for f in files if f not in set(tests) and not f.endswith('conftest.py') and not f.endswith('__init__.py')]
    cover = {t: sorted(s for s in closure(g, t) if s in set(src)) for t in tests}
    rev = {s: [] for s in src}
    for t, ss in cover.items():
        for s in ss: rev[s].append(t)
    # 직접 import 하는 시험이 있는 소스는 '직접', 간접만이면 '간접'
    # 이름으로만 참조(subprocess 로 스크립트 실행 등): import 는 없지만 시험 글에 경로·파일명이 있으면 '이름 참조' 로 따로 센다
    txt = {t: read(root, t) for t in tests}
    named = {}
    for s in src:
        if rev[s]: continue
        b = os.path.basename(s)
        hit = [t for t, x in txt.items() if s in x or b in x]
        if hit: named[s] = hit
    direct = {s: [t for t in rev[s] if s in g.get(t, ())] for s in src}
    return {'tests': tests, 'sources': src, 'cover': cover, 'by_source': rev, 'direct': direct,
            'named_only': named, 'uncovered': sorted(s for s in src if not rev[s] and s not in named), 'parse_fail': bad}

def render(root, name):
    c = build(root)
    n_src, n_unc = len(c['sources']), len(c['uncovered'])
    pct = 100 * (n_src - n_unc - len(c['named_only'])) / n_src if n_src else 100.0
    lines = [f'repo={name} tests={len(c["tests"])} sources={n_src} uncovered={n_unc} named_only={len(c['named_only'])} import_cover={pct:.0f}% parse_fail={len(c["parse_fail"])}']
    for s in c['uncovered']: lines.append(f'UNCOVERED {s}')
    return '\n'.join(lines), c
