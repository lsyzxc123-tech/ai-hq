"""미검증 완료 보고 방지. 보고 글(마크다운)이 '완료·통과'를 말하면서 근거가 빠졌으면 BLOCK.
규칙: D1 검증 칸 필요 / D2 PASS 에는 시험 수·명령 + SHA / D3 보고의 SHA 가 실제 HEAD 와 같아야 하고, HEAD 를 알 때 PASS 보고에 SHA 가 없으면 BLOCK /
D4 '전체·모두 통과' 에는 총 개수 / D5 NOT_RUN·FAIL 이 있으면 '완료' 단정 금지 / D6 영향 시험 중 보고에 안 나온 것은 미검증.
이 도구는 보고를 막을 뿐 시험을 대신 돌리지 않는다."""
import re

CLAIM = re.compile(r'(완료|통과|성공|검증됨|해결|DONE|PASS(?:ED)?\b)', re.I)
ALL_CLAIM = re.compile(r'(전체|모두|전부|all)\s*(시험|테스트|tests?)?\s*(통과|성공|OK|pass)', re.I)
SHA = re.compile(r'\b[0-9a-f]{7,40}\b')
COUNT = re.compile(r'(\d+\s*(개|건|tests?|passed|OK))|Ran \d+ tests?|\d+\s*/\s*\d+')
CMD = re.compile(r'`[^`\n]*(pytest|unittest|python|check|make)[^`\n]*`')

def check(text, head=None, impacted=None):
    f, w = [], []
    lines = text.split('\n')
    verdict = [l for l in lines if re.search(r'\b(PASS|FAIL|NOT_RUN)\b', l)]
    claims = [l for l in lines if CLAIM.search(l) and not re.search(r'NOT_RUN|FAIL|미완|미검증', l)]
    if claims and not verdict:
        f.append('D1 완료·통과를 말하는데 검증 칸(PASS/FAIL/NOT_RUN)이 없음')
    for l in verdict:
        if l.lstrip().startswith('#'): continue   # 제목 줄은 주장이 아니라 구획 이름
        if re.search(r'\bPASS\b', l) and not (COUNT.search(l) or CMD.search(l) or re.search(r'run \d{6,}|[0-9a-f]{7,40}', l)):
            f.append(f'D2 PASS 에 근거(시험 수·명령·SHA) 없음: {l.strip()[:80]}')
    if ALL_CLAIM.search(text) and not COUNT.search(text):
        f.append('D4 "전체 통과" 인데 총 개수가 없음')
    shas = {s for s in SHA.findall(text) if re.search(r'[a-f]', s) and re.search(r'\d', s)}
    if head:
        if shas and not any(head.startswith(s) or s.startswith(head[:7]) for s in shas):
            f.append(f'D3 보고의 SHA 가 현재 HEAD({head[:7]})와 다름 — 옛 결과일 수 있음')
        if not shas and any(re.search(r'\bPASS\b', l) and not l.lstrip().startswith('#') for l in verdict):
            f.append('D3 PASS 를 말하는데 기준 SHA 가 보고에 없음 — 어느 커밋의 결과인지 알 수 없음')
    bad = [l for l in verdict if re.search(r'\b(FAIL|NOT_RUN)\b', l)]
    if bad and re.search(r'^\s*(#+\s*)?.*(전부 완료|완료됨|작업 완료|모두 완료)', text, re.M):
        f.append('D5 FAIL/NOT_RUN 이 있는데 "완료" 로 단정')
    if impacted:
        miss = [t for t in impacted if t not in text and t.rsplit('/', 1)[-1] not in text]
        if miss: f.append(f'D6 영향받는 시험 {len(miss)}개가 보고에 없음(미검증): ' + ', '.join(miss[:5]))
    return {'verdict': 'BLOCK' if f else 'ALLOW', 'fail': f, 'warn': w}
