"""지표 카탈로그: 지표마다 권위 원본(authority) 하나와 허용된 사본(copies)을 정한다.

권위 원본 = 값이 다를 때 이기는 쪽. 사본은 권위와 맞는지 대조만 하고 값을 덮어쓰지 않는다. 새 지표는 여기 한 칸이다.
kind: measured(장부·기록에서 읽음) · derived(다른 값에서 유도) · estimate(추정) — 섞어 합치지 않는다.
tol: 사본이 권위와 '같다'고 볼 허용 차이(절대값). max_age_s: 이보다 오래된 사실은 STALE.
"""
DAY = 86_400

METRICS = {
    "cost_usd": {"label": "월 AI 비용(확인된 줄)", "subject": "unit", "unit": "usd", "kind": "measured", "tol": 0.0002,
                 "authority": "cost_rollup", "copies": ["dashboard_build"], "max_age_s": 3 * DAY},
    "cost_unknown_records": {"label": "비용 모름 줄 수", "subject": "unit", "unit": "count", "kind": "measured", "tol": 0,
                             "authority": "cost_rollup", "copies": ["dashboard_build"], "max_age_s": 3 * DAY},
    "console_spend_usd": {"label": "Console 지출", "subject": "hq", "unit": "usd", "kind": "measured", "tol": 0,
                          "authority": "console_manual", "copies": [], "max_age_s": 7 * DAY},
    "actions_minutes": {"label": "Actions 사용 분(추정)", "subject": "unit", "unit": "min", "kind": "estimate", "tol": 0,
                        "authority": "actions_usage", "copies": [], "max_age_s": 3 * DAY},
    "approvals_pending": {"label": "승인 대기 건수", "subject": "hq", "unit": "count", "kind": "measured", "tol": 0,
                          "authority": "work_ledger", "copies": ["approval_list"], "max_age_s": DAY},
    "work_failed": {"label": "실패한 업무 건수", "subject": "hq", "unit": "count", "kind": "measured", "tol": 0,
                    "authority": "work_ledger", "copies": [], "max_age_s": DAY},
    "work_chain_ok": {"label": "작업 기록판 사슬 정상", "subject": "hq", "unit": "bool", "kind": "measured", "tol": 0,
                      "authority": "work_ledger", "copies": [], "max_age_s": DAY},
    "verification_pass": {"label": "검증 통과 PR", "subject": "unit", "unit": "count", "kind": "measured", "tol": 0,
                         "authority": "ci_results", "copies": [], "max_age_s": DAY},
    "verification_fail": {"label": "검증 실패 PR", "subject": "unit", "unit": "count", "kind": "measured", "tol": 0,
                         "authority": "ci_results", "copies": [], "max_age_s": DAY},
    "flow_failed": {"label": "흐름 실패·막힘 업무", "subject": "hq", "unit": "count", "kind": "measured", "tol": 0,
                    "authority": "flow_report", "copies": [], "max_age_s": DAY},
    "flow_cost_usd": {"label": "흐름 비용(추정, 월 장부와 별개)", "subject": "hq", "unit": "usd", "kind": "estimate", "tol": 0,
                      "authority": "flow_report", "copies": [], "max_age_s": DAY},
    "flow_audit_ok": {"label": "흐름 감사 통과", "subject": "hq", "unit": "bool", "kind": "measured", "tol": 0,
                      "authority": "flow_report", "copies": [], "max_age_s": DAY},
    "stages_done": {"label": "완료 단계 수", "subject": "hq", "unit": "count", "kind": "measured", "tol": 0,
                    "authority": "stages_json", "copies": ["roadmap_md"], "max_age_s": 7 * DAY},
    "last_report_age_s": {"label": "마지막 한 줄 보고 경과", "subject": "unit", "unit": "s", "kind": "derived", "tol": 0,
                          "authority": "status_log", "copies": [], "max_age_s": 30 * DAY},
}


def authority_of(metric):
    return METRICS[metric]["authority"]


def allowed_sources(metric):
    m = METRICS[metric]
    return {m["authority"], *m["copies"]}
