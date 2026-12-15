"""흐름 ID 정합 검사 (지시 4번): 업무·부서·승인·실행·비용·관제·기억 기록이 같은 대상을 가리키는지 대조. 읽기만.

한 업무는 여러 기록에 흩어져 있다: 흐름 대장(order_id·task) · 엔진 jobs(request_key) · authorizations(unit·state) ·
routes(resource) · reservations(unit·actual) · audit · 관제 사건(unit·task) · 기억 줄(order_id·task). 이 함수는 그 연결이
1:1 로 맞는지 보고, 어긋남을 코드와 함께 돌려준다(고치지 않음). 빈 목록 = 정합.
"""
from . import adapters as A


def check(flow, order_id, report=None):
    report = report or flow.report(order_id)
    db = flow.q.db
    issues = []
    rec = flow.orders[order_id]
    plan_tasks = rec["plan"]["tasks"]
    units = {u for u in flow.status}

    def bad(code, ref, msg):
        issues.append((code, str(ref), msg))

    mine = {j for j, (o, _) in flow.job_task.items() if o == order_id}
    for r in report["tasks"]:
        tid, job = r["task"], r["job"]
        if r["unit"] not in units:
            bad("I0", tid, "보고의 부서가 명부 id 가 아님")
        if job is None:
            continue
        if flow.job_task.get(job) != (order_id, tid):
            bad("I3", tid, "흐름 대장의 job→업무 연결이 다름")
        row = db.execute("SELECT request_key FROM jobs WHERE id=?", (job,)).fetchone()
        if row is None:
            bad("I9", tid, "엔진에 없는 job")
            continue
        if row[0] != A.idem_key(order_id, plan_tasks[tid]):
            bad("I4", tid, "엔진 요청 키가 업무 정의와 다름")
        a = db.execute("SELECT unit,state,approver FROM authorizations WHERE job=?", (job,)).fetchone()
        if a is None or a["unit"] != A.engine_id(r["unit"]):
            bad("I1", tid, "승인 기록 부서가 업무 부서와 다름")
        rt = flow.q.explain(job)
        if rt is None or rt["resource"] != r["resource"]:
            bad("I2", tid, "배정 자원이 보고와 다름")
        for res in db.execute("SELECT unit FROM reservations WHERE job=?", (job,)).fetchall():
            if a is not None and res[0] != a["unit"]:
                bad("I5", tid, "예약 부서가 승인 부서와 다름")
        if r["review_job"] is not None and flow.job_task.get(r["review_job"]) != (order_id, tid + "/review"):
            bad("I3", tid, "검토 job 연결이 다름")
    # 승인 결정 ↔ 엔진 승인 상태
    for _, job, dec in flow.decisions:
        if job not in mine:
            continue
        st = db.execute("SELECT state,approver FROM authorizations WHERE job=?", (job,)).fetchone()
        if dec == "approved" and (st is None or st["approver"] is None):
            bad("I8", job, "승인했다는 결정이 엔진에 없음")
        if dec == "rejected" and (st is None or st["state"] != "revoked"):
            bad("I8", job, "거절했다는 결정이 엔진에 없음")
    # 비용: 보고 합계 = 정산 실제값 합계 (이 지시 job 만)
    if mine:
        q = "SELECT coalesce(sum(actual),0) FROM reservations WHERE state='settled' AND job IN (%s)" % ",".join("?" * len(mine))
        settled = db.execute(q, sorted(mine)).fetchone()[0]
        if settled != report["cost_micro"]:
            bad("I5", order_id, f"보고 비용 {report['cost_micro']} ≠ 정산 합계 {settled}")
    # 관제: 사건의 (부서, 업무) 는 흐름 대장에 있는 것만
    known = set(flow.job_map.values())
    for t in report["live_view"]["tasks"]:
        if (t["unit"], t["task"]) not in known:
            bad("I6", t["task"], "관제에 흐름 대장에 없는 업무가 보임")
    if report["live_missing"]:
        bad("I6", order_id, "관제 사건 순번 누락")
    # 기억: (order_id, task) 1:1, 보고 행과 상태 일치
    if report.get("memory_rows") is not None:
        seen = set()
        by_task = {r["task"]: r for r in report["tasks"]}
        for m in report["memory_rows"]:
            k = (m["order_id"], m["task"])
            if k in seen:
                bad("I7", m["task"], "같은 업무 기억 줄 중복")
            seen.add(k)
            if m["order_id"] != order_id or m["task"] not in by_task:
                bad("I7", m["task"], "보고에 없는 업무의 기억 줄")
            elif not m["ruling"].startswith(by_task[m["task"]]["state"]):
                bad("I7", m["task"], "기억 줄 상태가 보고와 다름")
    if not report["audit_ok"]:
        bad("I10", order_id, "감사 사슬 깨짐")
    return issues
