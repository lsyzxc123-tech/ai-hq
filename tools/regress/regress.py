"""전사 회귀 검증 CLI. 쓰기 없음(결함 삽입은 임시 복사본), 네트워크 없음, 비용 0.
  catalog <저장소...>                  저장소별 시험 목록·덮개 현황
  impact  <저장소> <base> [head]       변경 -> 영향 시험 + 닿지 않은 변경
  mutate  <저장소> <소스파일> [개수]   결함 삽입 시험
  risk    <저장소> <base> [head]       PR 위험도 제안 등급
  done    <보고.md> [저장소]           완료 보고 검사 (BLOCK 이면 종료 코드 1)
  iface   <저장소들이 있는 폴더>       저장소 간 파일 형식 계약"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import catalog, impact, mutate, risk, donecheck, iface
from core import changed_files, git

def main(a):
    if not a: print(__doc__); return 2
    cmd, rest = a[0], a[1:]
    if cmd == 'catalog':
        for r in rest: print(catalog.render(r, os.path.basename(os.path.abspath(r)))[0])
    elif cmd == 'impact':
        ch = changed_files(rest[0], rest[1], rest[2] if len(rest) > 2 else 'HEAD')
        print(json.dumps(impact.impact(rest[0], ch), ensure_ascii=False, indent=1))
    elif cmd == 'mutate':
        print(json.dumps(mutate.run(rest[0], rest[1], int(rest[2]) if len(rest) > 2 else 20), ensure_ascii=False, indent=1))
    elif cmd == 'risk':
        head = rest[2] if len(rest) > 2 else 'HEAD'
        ch = changed_files(rest[0], rest[1], head)
        n = sum(int(x.split()[0]) + int(x.split()[1]) for x in
                [l.replace('-', '0') for l in git(rest[0], 'diff', '--numstat', f'{rest[1]}...{head}').split('\n') if l] if x.split()[0].isdigit())
        print(json.dumps(risk.classify(ch, impact.impact(rest[0], ch), n), ensure_ascii=False, indent=1))
    elif cmd == 'done':
        head = git(rest[1], 'rev-parse', 'HEAD') if len(rest) > 1 else None
        r = donecheck.check(open(rest[0], encoding='utf-8').read(), head)
        print(json.dumps(r, ensure_ascii=False, indent=1)); return 1 if r['verdict'] == 'BLOCK' else 0
    elif cmd == 'iface':
        r = iface.check(rest[0], iface.load()); print(json.dumps(r, ensure_ascii=False, indent=1))
        return 1 if any(x['status'] == 'FAIL' for x in r) else 0
    else: print(__doc__); return 2
    return 0

if __name__ == '__main__': sys.exit(main(sys.argv[1:]))
