"""PR 위험도 분류. 입력: 바뀐 파일, 영향 시험 결과(impact), 선택 입력으로 변이 점수·줄 수.
등급은 본사 규칙(S 보안·비용·권한·데이터 / A 핵심 운영 코드 / B 시제품 / C 문서)과 같은 칸을 쓴다.
이 도구는 '제안 등급'만 낸다. 승인·머지 판단을 대신하지 않고, 등급을 낮추는 방향으로는 절대 바꾸지 않는다."""
import re

S_PATH = re.compile(r'(^|/)(\.github/workflows/|\.github/|rules/(approval|cost|agent-security|risk|repos)\.md|registry/units\.yaml|'
                    r'.*(ledger|costgate|gate|policy|approve|secret|token|auth|signed|budget|billing).*\.(py|yml|yaml|json|sh))', re.I)
A_PATH = re.compile(r'\.(py|sh|yml|yaml|html|js|css)$|^rules/')

def classify(changed, imp, lines_changed=0, mutation=None, ci_required_ok=None):
    reasons, grade = [], 'C'
    docs = [f for f in changed if f.endswith(('.md', '.txt'))]
    for f in changed:
        if S_PATH.search(f): grade = 'S'; reasons.append(f'S 경로: {f}')
    if grade != 'S':
        if any(A_PATH.search(f) and not f.startswith(('tests/', 'docs/')) for f in changed): grade = 'A'; reasons.append('실행 코드 변경')
        elif any(f.startswith('tests/') for f in changed): grade = 'B'; reasons.append('시험만 변경')
    score = {'C': 0, 'B': 1, 'A': 2, 'S': 3}[grade]
    unc = [f for f in imp.get('uncovered', []) if A_PATH.search(f)]
    if unc: score += 2; reasons.append(f'시험이 닿지 않는 변경 {len(unc)}개: ' + ', '.join(unc[:5]))
    if lines_changed > 400: score += 1; reasons.append(f'변경 {lines_changed}줄(400 초과)')
    if mutation is not None and mutation < 0.8: score += 1; reasons.append(f'결함 삽입 탐지율 {mutation:.0%}(80% 미만) — 시험이 약함')
    if ci_required_ok is False: score += 3; reasons.append('필수 시험 미통과')
    level = 'LOW' if score <= 1 else 'MEDIUM' if score <= 3 else 'HIGH' if score <= 5 else 'CRITICAL'
    need = []
    if imp.get('tests'): need.append(f'영향 시험 {len(imp["tests"])}개 실행')
    if unc: need.append('닿지 않은 변경에 시험 추가 또는 NOT_RUN 사유 기록')
    if grade == 'S': need.append('독립 검토 + 사용자 승인 (자동 머지 대상 아님)')
    if level in ('HIGH', 'CRITICAL') and grade != 'S': need.append('전체 시험 실행 후 보고')
    return {'grade': grade, 'risk': level, 'score': score, 'reasons': reasons, 'required': need}
