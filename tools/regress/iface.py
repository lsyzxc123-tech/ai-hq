"""저장소 사이 파일 형식 계약 시험. contracts.json 의 생산자·소비자 양쪽에 약속된 문자열(시트 이름·열 이름)이
각자 코드에 아직 있는지 본다. 한쪽만 바뀌면 FAIL. 파일이 없으면 NOT_RUN(저장소 없음)."""
import json, os

def check(base, contracts):
    out = []
    for c in contracts:
        res = {'name': c['name'], 'status': 'PASS', 'why': []}
        for side in ('producer', 'consumer'):
            s = c[side]; p = os.path.join(base, s['repo'], s['file'])
            if not os.path.isdir(os.path.join(base, s['repo'])): res['status'] = 'NOT_RUN'; res['why'].append(f'{side} 저장소 없음'); continue
            if not os.path.exists(p):
                if res['status'] != 'NOT_RUN': res['status'] = 'FAIL'
                res['why'].append(f'{side} 파일 없음: {s["file"]}'); continue
            txt = open(p, encoding='utf-8', errors='replace').read()
            for m in s['must_contain']:
                if m not in txt:
                    if res['status'] != 'NOT_RUN': res['status'] = 'FAIL'
                    res['why'].append(f'{side} {s["file"]} 에 {m!r} 없음')
        out.append(res)
    return out

def load(path=None):
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'contracts.json')
    return json.load(open(path, encoding='utf-8'))
