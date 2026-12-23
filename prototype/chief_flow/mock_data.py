"""비서실장 흐름 시제품의 모의 자료 (전부 가짜. 실제 지시·장부·계정·비밀값 없음)."""
from hq_core.router_lab import PROVEN_RUNS, Book, Res, TaskKind

FS = frozenset

# 모의 지시 3건 (자연어, workplan.parse_text 형식: 번호 목표 + '-' 항목 + 원칙 절)
ORDERS = {
    "ok": """1. 알림 묶음 시스템
- 알림 중복 묶기 규칙 조사
- 묶음 기준 설계
- 합성 알림으로 검증

2. 상태표 정리
- 상태 7종 정의 조사
- 상태표 자동 생성

공통 실행 원칙
- 3개 작업은 서로의 구현 완료에 의존하지 않도록 한다.
- 추가 비용 $0, 유료 API 호출 금지.
""",
    "approval": """1. 보관 키 정리
- 오래된 키 폐기
- 정리 결과 검증

공통 실행 원칙
- 추가 비용 $0, 유료 API 호출 금지.
""",
    "nocost": """1. 새 화면 시제품
- 화면 설계
""",
}

# 모의 작업자·모델 풀 (router_lab.Res). 전부 구독형·무료 가정, 단가 0.
POOL = [
    Res("calc", "deterministic", FS({"calc"}), 5, 3, 2, 0, provider="local"),
    Res("sonnet", "subscription", FS({"text"}), 3, 2, 1, 0, provider="anthropic", model="sonnet"),
    Res("opus", "subscription", FS({"text"}), 5, 3, 1, 0, provider="anthropic", model="opus"),
]
# 업무 종류 → 능력·결정성·기본 호출 수
TASK_KINDS = {k: TaskKind(k, FS({"text"}), False, 1) for k in ("research", "design", "build", "test", "report")}

# 모의 실행 결과 (task id 가 아니라 종류별 고정 규칙: 시험이 같은 결과를 얻게)
MOCK_OUTCOME = {"research": "PASS", "design": "PASS", "build": "PASS", "test": "PASS", "report": "PASS"}


def warm_book():
    """모의 과거 기록: 모든 자원이 '검증된' 상태 (비어 있으면 router_lab 이 신규 AI 를 위험 2 이상 업무에서 뺀다 — 실제 규칙).
    진짜 기록(log.jsonl)이 아니라 가짜. 교체: 실측 기록이 쌓이면 night-1223/10_* 분석 결과로."""
    b = Book()
    for r in POOL:
        for k in TASK_KINDS:
            for band in ("easy", "hard"):
                for _ in range(PROVEN_RUNS + 2):
                    b.record(r.id, k, True, False, 0, False, band)
    b.explored.clear()
    return b
