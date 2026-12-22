"""천축 흐름 실행기 (flow/v1, 격리·합성). 지시 → 분해 → 엔진 제출 → 라우팅 → 실행 → 검토·승인 → 관제 → 기억 → 보고.

- 새 기능이 아니라 기존 부품을 차례로 부른다: workplan(#320) · hq_core.router.Router(중앙 실행 엔진) ·
  dashboard.live_state(#321) · hq_core.memory_index(#315) · 명부 상태(편입 #313 의 status 규칙).
- 격리: 임시 폴더 SQLite, 실행마다 새 키, 네트워크·실제 모델 호출 0. 실행 자원은 합성 함수다(실제 GPT·Claude 아님).
- 비용: 유료 자원은 승인 안 됨(approved=False) + allow_paid=False. 실제 비용 $0.
- 권한: 비서실장(chief)은 '요청'만. 승인은 사람 principal(owner) 서명만. 흐름 실행기는 시험에서 사람 역할을 흉내낼 뿐,
  운영에서 이 코드가 승인하는 경로는 없다(운영 연결 = 별도 승인).
"""
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
for p in (HQ, HQ / "dashboard", HQ / "prototype" / "hq_chat"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import registry  # noqa: E402
import workplan  # noqa: E402
import live_state  # noqa: E402
try:  # 장기 기억 #315 — 머지 전이면 기억 단계만 NOT_RUN 으로 보고 (흐름은 계속)
    from hq_core import memory_index  # noqa: E402
except ImportError:  # pragma: no cover
    memory_index = None
from hq_core.policy import _period, sign  # noqa: E402
from hq_core.router import Router  # noqa: E402

from . import adapters as A  # noqa: E402

CHIEF, OWNER, EXEC = "chief", "owner", "exec"
DAY = 86_400_000
# 엔진 키(adapters.idem_key)는 지시 id 를 20자로 자르고 영숫자·_·- 밖 글자를 '_' 로 바꾼다. 그래서 그 모양이 아닌 id 는
# 다른 지시와 같은 키가 될 수 있다(앞 20자 같음·구분자만 다름 → 두 번째 지시가 첫 지시의 일감을 이어받아 실행 누락).
# 운영 지시 id(orders.ID_RE, o+14자리+4자 = 19자)는 이 모양 안이다. 밖이면 바꾸지 않고 거부한다(fail closed).
ORDER_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,20}")
WAIT_STEP = 10_000  # 대기 중 시계를 미는 한 걸음. 실행기 수명(queue.WORKER_TTL 30초)보다 짧아야 대기 중에도 심장 박동이 이어진다.

# task_kind → 필요한 능력. 정형 코드가 되는 종류는 deterministic_ok.
TASK_KINDS = {"research": (["analysis"], False, 1), "design": (["analysis", "writing"], False, 1),
              "build": (["coding"], False, 2), "test": (["checking"], True, 1),
              "report": (["summary"], True, 1), "review": (["review"], False, 1)}
# 합성 실행 자원. 이름은 역할 표시일 뿐 실제 모델 호출이 아니다.
RESOURCES = (
    {"id": "code", "kind": "deterministic", "capabilities": ["checking", "summary"], "quality": 5, "cost": 0, "approved": True},
    {"id": "claude-sub", "kind": "subscription", "capabilities": ["analysis", "writing", "coding", "summary"], "quality": 5, "cost": 0, "approved": True},
    {"id": "gpt-sub", "kind": "subscription", "capabilities": ["analysis", "writing", "review"], "quality": 5, "cost": 0, "approved": True},
    {"id": "api-model", "kind": "api", "capabilities": ["analysis", "writing", "coding", "review", "summary", "checking"], "quality": 5, "cost": 50, "approved": False},
)


class Flow:
    """한 격리 환경. with Flow() as f: f.order(...); f.run(); f.report(...)"""

    def __init__(self, directory=None, *, reg=None, wall=1_796_000_000_000, fail=None, frozen_paths=(),
                 unit_gate=None, shadow=None, executor=None):
        self._tmp = None if directory else tempfile.TemporaryDirectory()
        self.dir = directory or self._tmp.name
        self.reg = reg or registry.load()
        self.clock = {"wall": wall, "mono": 1_000}
        self.keys = {OWNER: os.urandom(32), CHIEF: os.urandom(32), EXEC: os.urandom(32)}
        self._n = 0
        self.fail = dict(fail or {})        # 업무 id 또는 자원 id → 남은 실패 횟수 (합성 장애 주입)
        self.frozen = tuple(frozen_paths)
        # 끼움 지점 (다른 스레드 어댑터): unit_gate(uid)->(ok, why) 편입 #334 · shadow(q, task, now, resource)->dict 라우터 #332
        # · executor(flow, resource, job)->결과 본문|None 공통 어댑터 #335. 없으면 기본 동작.
        self.unit_gate, self.shadow_fn, self.executor = unit_gate, shadow, executor
        self.status = {u["id"]: u.get("status") for u in registry.units(self.reg)}
        self.orders = {}                    # order_id → {"plan", "tasks": {tid: row}}
        self.job_map = {}                   # job → (unit, task)
        self.job_task = {}                  # job → (order_id, tid)
        self.evidence = {}                  # job → 결과 본문 (엔진 results 칸은 정수뿐)
        self.decisions = []                 # (at, job, 'approved'|'rejected')
        self.executions = []                # (job, resource) 실제 실행 기록 — 이중 실행 검사용
        self.q = self._open()
        self.period = _period(self.clock["wall"])
        self._bootstrap()

    # ---------- 환경 ----------
    def _open(self):
        return Router(self.dir, keys=self.keys, owner=OWNER, clock=lambda: self.clock["wall"],
                      monotonic=lambda: self.clock["mono"], boot=lambda: "flow")

    def tick(self, ms=10):
        self.clock["wall"] += ms
        self.clock["mono"] += ms

    def _nonce(self, p):
        self._n += 1
        return f"{p}{self._n}"

    def admin(self, op, **args):
        n = self._nonce("a")
        return self.q.admin(OWNER, op, args, n, sign(self.keys[OWNER], op, args, n, self.q.instance))

    def _bootstrap(self):
        self.admin_bootstrap()
        self.admin("principal", id=CHIEF, kind="ai", unit="hq")
        self.admin("policy", approval_actions=[A.APPROVAL_ACTION], auto_limit=1_000_000)
        self.admin("budget", unit="_all", period=self.period, cap=10 * A.MICRO)
        for kind, (caps, det, calls) in TASK_KINDS.items():
            self.admin("task_kind", kind=kind, capabilities=caps, deterministic_ok=det, base_calls=calls)
        for r in RESOURCES:
            self.admin("resource", id=r["id"], kind=r["kind"], provider="synthetic", model=r["id"],
                       capabilities=r["capabilities"], quality=r["quality"], max_risk=3, data_max=2,
                       cost_per_call=r["cost"], window_ms=60_000, calls_per_window=10_000,
                       needs_approval=False, approved=r["approved"])
        # 편입 규칙(#313): active 부서만 grant·예산·데이터 하한. 나머지(idea·quarantined·paused·archived)는 grant 없음.
        for uid, st in sorted(self.status.items()):
            if st != "active":
                continue
            eu = A.engine_id(uid)
            for action in (A.WORK_ACTION, A.APPROVAL_ACTION):
                self.admin("grant", principal=CHIEF, unit=eu, action=action, max_cost=A.MICRO)
                self.admin("data_floor", unit=eu, action=action, sensitivity=1, risk=1)
            self.admin("budget", unit=eu, period=self.period, cap=A.MICRO)
        self.admin("principal", id=EXEC, kind="service", unit="hq")
        for r in RESOURCES:
            self.admin("bind", principal=EXEC, resource=r["id"], bound=True)

    def admin_bootstrap(self):
        self.q.bootstrap(OWNER, "hq")

    def worker(self, label="w", capacity=4, q=None):
        q = q or self.q
        n = self._nonce("w")
        args = {"label": label, "capacity": capacity}
        return q.register_worker(EXEC, label, capacity, n, sign(self.keys[EXEC], "worker", args, n, q.instance))

    def close(self):
        self.q.close()
        if self._tmp:
            self._tmp.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------- ①② 지시 → 계획 ----------
    def order(self, order_id, text, *, source="synthetic"):
        """지시 하나를 받아 계획하고 제출한다. 같은 order_id 를 다시 받으면 계획은 다시 하되 엔진 키가 같아 일감이 늘지 않는다."""
        if source not in ("dashboard", "chat", "synthetic"):
            raise A.ContractError("source")
        if not isinstance(order_id, str) or not ORDER_ID_RE.fullmatch(order_id):
            raise A.ContractError("지시 id 는 영숫자·_·- 1~20자 (엔진 키 충돌 방지)")
        digest = hashlib.sha256(str(text).encode("utf-8")).hexdigest()
        prev = self.orders.get(order_id, {}).get("digest")
        if prev is not None and prev != digest:
            # 같은 id 에 다른 내용: 이미 제출한 일감이 옛 내용으로 남아 새 내용이 조용히 실행 안 됨 → 정정은 새 id 로.
            raise A.ContractError("같은 지시 id 에 다른 내용 — 정정은 새 지시 id 로")
        wo = workplan.parse_text(text)
        plan = workplan.analyse(wo, self.reg, frozen_paths=self.frozen)
        plan["schedule"] = workplan.schedule(plan) if any(t["state"] == "READY" for t in plan["tasks"].values()) else None
        rec = self.orders.setdefault(order_id, {"tasks": {}})
        rec["plan"], rec["digest"] = plan, digest
        for tid in sorted(plan["tasks"], key=workplan._sort_key):
            self._dispatch(order_id, plan, tid, rec)
        return plan

    # ---------- ③④ 제출·배정 ----------
    def _submit(self, order_id, key, payload, eu, action, task, depends):
        n = self._nonce("r")
        opts = {"depends_on": depends} if depends else {}
        args = Router.route_args(key, payload, eu, action, task, A.MICRO, False, **opts)
        return self.q.request_model(key, payload, requester=CHIEF, unit=eu, action=action, task=task,
                                    max_cost=A.MICRO, nonce=n, signature=sign(self.keys[CHIEF], "route", args, n, self.q.instance),
                                    allow_paid=False, **opts)

    def _dispatch(self, order_id, plan, tid, rec):
        t = plan["tasks"][tid]
        row = rec["tasks"].setdefault(tid, {"task": tid, "unit": t["unit"], "subject": t["text"][:80], "grade": t["grade"],
                                            "plan_state": t["state"], "job": None, "review_job": None,
                                            "state": "NOT_SUBMITTED", "reason": ""})
        if row["job"] is not None:
            return
        ok, why = A.dispatchable(t, self.status)
        if ok and self.unit_gate is not None:
            ok, why = self.unit_gate(t["unit"])
        if not ok:
            row["reason"] = why
            row["state"] = "BLOCKED" if t["state"] in ("BLOCKED", "CONFLICT") else "NOT_SUBMITTED"
            return
        deps = []
        for d in t.get("after") or []:
            dj = rec["tasks"].get(d, {}).get("job")
            if dj is None:
                row["reason"] = f"선행 {d} 미제출"
                return
            deps.append(rec["tasks"][d].get("review_job") or dj)
        eu = A.engine_id(t["unit"])
        try:
            job, auth = self._submit(order_id, A.idem_key(order_id, t), A.payload_of(order_id, t), eu, A.action_of(t),
                                     A.route_task(t), deps)
        except (PermissionError, A.ContractError) as e:
            row["reason"] = "엔진 거부: " + str(e)
            return
        row.update(job=job, state="APPROVAL_REQUIRED" if auth == "pending" else "QUEUED", reason="")
        self.job_map[job] = (t["unit"], tid)
        self.job_task[job] = (order_id, tid)
        if t["grade"] in A.REVIEW_GRADES:
            rt = dict(t, id=tid + "-rv", kind="research")  # 키 재료(종류 구분용), 실제 task 는 review
            try:
                rj, rauth = self._submit(order_id, A.idem_key(order_id, rt, "rv"), A.payload_of(order_id, rt), eu,
                                         A.WORK_ACTION, A.review_task(t), [job])
                row["review_job"] = rj
                self.job_map[rj] = (t["unit"], tid + "/검토")
                self.job_task[rj] = (order_id, tid + "/review")
            except PermissionError as e:
                row["reason"] = "검토 업무 거부: " + str(e)

    # ---------- ⑥ 승인 (사람 역할 흉내 — 시험 전용) ----------
    def approve(self, order_id, tid, signer=OWNER, ttl=DAY):
        self.approve_job(self.orders[order_id]["tasks"][tid]["job"], signer, ttl)

    def approve_job(self, job, signer=OWNER, ttl=DAY):
        oid, tid = self.job_task[job]
        a = self.q.db.execute("SELECT digest FROM authorizations WHERE job=?", (job,)).fetchone()
        args = {"job": job, "digest": a["digest"], "policy_version": self.q._policy()[1], "expires": self.clock["wall"] + ttl}
        n = self._nonce("p")
        self.q.approve(signer, job, args["expires"], n, sign(self.keys[signer], "approve", args, n, self.q.instance))
        self.decisions.append((self.clock["wall"], job, "approved"))
        self.tick()

    def reject(self, order_id, tid):
        job = self.orders[order_id]["tasks"][tid]["job"]
        self.admin("revoke", job=job)
        self.decisions.append((self.clock["wall"], job, "rejected"))
        self.tick()

    # ---------- ⑤ 실행 ----------
    def execute(self, resource, job, payload):
        """합성 실행 자원. 실패 주입: fail[업무 id] 또는 fail[자원 id] 횟수만큼 실패."""
        _, tid = self.job_task.get(job, ("?", "?"))
        if self.executor is not None and not tid.endswith("/review"):
            out = self.executor(self, resource, job)
            if out is not None:
                return out
        for k in (tid, resource):
            if self.fail.get(k, 0) > 0:
                self.fail[k] -= 1
                return {"status": "fail", "summary": f"합성 실패 주입({k})", "evidence": []}
        if tid.endswith("/review"):
            orig = next((j for j, v in self.job_task.items() if v == (self.job_task[job][0], tid[:-7])), None)
            orig_res = self.q.explain(orig)["resource"] if orig else None
            if orig_res == resource:
                return {"status": "fail", "summary": "독립성 위반: 실행 자원과 검토 자원이 같음", "evidence": []}
            return {"status": "ok", "summary": f"독립 검토 통과 ({orig_res}→{resource})", "evidence": [f"job:{orig}"]}
        return {"status": "ok", "summary": f"합성 완료 by {resource}", "evidence": [f"job:{job}"]}

    def run(self, q=None, worker=None, max_steps=10_000):
        q = q or self.q
        worker = worker or self.worker(q=q)
        steps = 0
        while steps < max_steps:
            claim = q.claim(worker)
            if claim is None:
                due = q.db.execute("SELECT MIN(due) FROM jobs WHERE state IN ('queued','retry_wait') AND due>?",
                                   (self.clock["wall"],)).fetchone()[0]
                if due is None:
                    break
                # 재시도 대기 시각까지 시계를 민다. 한 번에 밀면 실행기 심장 박동이 수명(30초)을 넘겨 끊기고, 그 뒤 claim 이
                # 조용히 None 이라 일감이 retry_wait·queued 로 남은 채 run 이 끝났다(회로 차단 60초 대기에서 재현).
                # 실제 실행기처럼 대기 중에도 박동한다.
                left = due - self.clock["wall"] + 1
                while left > 0:
                    step = min(left, WAIT_STEP)
                    self.tick(step)
                    left -= step
                    q.heartbeat(worker)
                continue
            job = claim[0]
            route = q.explain(job)
            payload = json.loads(q.db.execute("SELECT payload FROM jobs WHERE id=?", (job,)).fetchone()[0])
            out = self.execute(route["resource"], job, payload)
            self.executions.append((job, route["resource"]))
            out.update(job=job, resource=route["resource"], cost=route["estimate"], calls=route["calls"])
            self.evidence[job] = out
            if out["status"] == "ok":
                q.act(claim, "complete", 1, cost=route["estimate"], calls=route["calls"])
            else:  # 부서가 '거절'(동결·금지·승인 없음 등)로 답하면 다시 해도 같은 답 → 재시도 없이 실패 (retry False)
                q.act(claim, "retry" if out.get("retry", True) else "fail", cost=0, calls=route["calls"])
            self.tick()
            steps += 1
        return steps

    def reconcile(self, job, actual=0):
        """사람(HQ)이 불확실 예약을 확인 비용으로 정산 → 부서 예산 동결 해제. 그 일감 자체는 다시 돌지 않는다(외부 효과 미확인)."""
        r = self.q.db.execute("SELECT generation FROM reservations WHERE job=? AND state='unknown'", (job,)).fetchone()
        self.admin("reconcile", job=job, generation=r[0], actual=actual)
        self.tick()

    def uncertain(self):
        return [r[0] for r in self.q.db.execute("SELECT job FROM reservations WHERE state='unknown' ORDER BY job")]

    def recover(self):
        """엔진 재시작 흉내: 연결을 닫고 같은 폴더로 다시 연 뒤 recover()."""
        self.q.close()
        self.q = self._open()
        return self.q.recover()

    # ---------- ⑦ 관제·기억·보고 ----------
    def live(self, src=None):
        src = src or "engine-" + self.q.instance[:8]
        ls = live_state.LiveState(units=sorted({u for u, _ in self.job_map.values()}))
        evs = A.live_events(self.q.db, self.job_map, src, self.decisions)
        for ev in evs:
            ls.ingest(ev)
        return ls, evs

    def live_tasks(self, view, rows):
        """관제 화면용 업무 한 줄씩: 본 업무와 '/검토' 사건 줄을 합친다(12-22 대표 승인 제안).
        관제 원본(live_view)은 사건 그대로 두고(지문·수렴 시험용), 이 목록만 합친다. 본 업무가 PASS 여도 검토가 끝나지 않았거나
        실패했으면 PASS 로 보이지 않는다 — 보고(REVIEW_FAILED·승인 대기)와 같은 결론."""
        live = {(t["unit"], t["task"]): t for t in view["tasks"]}
        out = []
        for r in rows:
            main = live.get((r["unit"], r["task"]))
            rv = live.get((r["unit"], r["task"] + "/검토"))
            if main is None and rv is None:
                continue
            state, detail = (main["state"], main["detail"]) if main else ("NOT_RUN", "")
            if r["review_job"] is not None and state == "PASS":
                if rv is None:
                    state, detail = "RUNNING", "독립 검토 대기"
                elif rv["state"] == "FAIL":
                    state, detail = "FAIL", "독립 검토 실패: " + (rv["detail"] or "")
                elif rv["state"] != "PASS":
                    state, detail = rv["state"], "독립 검토 " + (rv["detail"] or rv["state"])
            elif main is None:  # 본 업무 사건 전인데 검토 쪽 사건(승인 요청)이 먼저 옴
                state, detail = rv["state"], "독립 검토 " + (rv["detail"] or rv["state"])
            out.append({"unit": r["unit"], "task": r["task"], "state": state, "detail": detail,
                        "actor": (main or rv)["actor"], "review_actor": rv["actor"] if rv else None})
        return out

    def _final_state(self, row):
        job = row["job"]
        if job is None:
            return row["state"], row["reason"]
        js = self.q.db.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0]
        auth = self.q.db.execute("SELECT state FROM authorizations WHERE job=?", (job,)).fetchone()[0]
        if auth == "revoked":
            return "REJECTED", "승인 거절(revoke)"
        last = self.q.db.execute("SELECT reason FROM events WHERE job=? ORDER BY id DESC LIMIT 1", (job,)).fetchone()
        if js == "blocked" and last and last[0] == "expired":
            return "HOLD_UNCERTAIN", "실행 중 끊김 — 외부 효과 미확인, 사람 확인(정산·재승인) 필요"
        if auth == "pending":
            return "APPROVAL_REQUIRED", "사람 승인 대기"
        ev = self.evidence.get(job, {})
        if js == "succeeded":
            rj = row["review_job"]
            if rj is not None:
                rs = self.q.db.execute("SELECT state FROM jobs WHERE id=?", (rj,)).fetchone()[0]
                ra = self.q.db.execute("SELECT state FROM authorizations WHERE job=?", (rj,)).fetchone()[0]
                # 검토가 사람 승인 대기·아직 도는 중이면 '검토 실패'가 아니다. 실패로 쓰면 대표 승인 대기 목록에서 빠지고
                # 관제 화면(승인 1건)과 보고(승인 0건·실패)가 어긋난다.
                if ra == "pending":
                    return "APPROVAL_REQUIRED", "독립 검토 사람 승인 대기"
                if rs in ("queued", "running", "retry_wait"):
                    return rs.upper(), "독립 검토 진행 중"
                if rs != "succeeded":
                    return "REVIEW_FAILED", self.evidence.get(rj, {}).get("summary", "검토 " + rs)
            if not ev.get("evidence"):  # 성공이라 했지만 산출물 근거 0 → 완료로 넘기지 않음 (검증 실패)
                return "REVIEW_FAILED", "산출물(근거) 없음 — 성공 보고만 있고 evidence 0"
            return "DONE", ev.get("summary", "")
        if js == "failed":
            if job not in self.evidence:
                # 한 번도 실행되지 않은 실패 = 엔진이 선행 실패를 뒤 업무로 옮긴 것. '실패'만 쓰면 실행해서 실패한 것과 구별 안 됨.
                dead = self.q.db.execute("""SELECT d.parent FROM dependencies d JOIN jobs p ON p.id=d.parent
                    WHERE d.job=? AND p.state IN ('failed','cancelled') ORDER BY d.parent""", (job,)).fetchone()
                if dead is not None:
                    return "FAILED", f"실행 안 됨 — 선행 job {dead[0]} 실패·취소"
            return "FAILED", ev.get("summary", "실패")
        if js == "cancelled":
            last = self.q.db.execute("SELECT reason FROM events WHERE job=? ORDER BY id DESC LIMIT 1", (job,)).fetchone()
            return "CANCELLED", last[0] if last else ""
        last = self.q.db.execute("SELECT reason FROM events WHERE job=? ORDER BY id DESC LIMIT 1", (job,)).fetchone()
        if js == "blocked" and last and last[0] == "expired":
            return "HOLD_UNCERTAIN", "실행 중 끊김 — 외부 효과 미확인, 사람 확인(정산) 필요"
        if js in ("queued", "blocked"):
            # 트윈 G2: 선행이 끊김 보류(사람 확인 대기)면 이 업무는 '대기 중'이 아니라 선행 때문에 멈춘 것
            held = self.q.db.execute("""SELECT d.parent FROM dependencies d JOIN jobs p ON p.id=d.parent
                WHERE d.job=? AND p.state='blocked' ORDER BY d.parent""", (job,)).fetchall()
            for (parent,) in held:
                pl = self.q.db.execute("SELECT reason FROM events WHERE job=? ORDER BY id DESC LIMIT 1", (parent,)).fetchone()
                if pl and pl[0] == "expired":
                    return "HOLD_DEPENDENCY", f"선행 job {parent} 끊김 보류 — 선행 확인 뒤 진행"
        if js == "blocked" and last and last[0].startswith("policy: budget frozen"):
            return "HOLD_BUDGET", last[0]
        return js.upper(), last[0] if last else ""

    def report(self, order_id, level="INTEGRATION"):
        if level not in A.LEVELS[:2]:
            raise A.ContractError("이 실행기는 SYNTHETIC·INTEGRATION 만 보고")
        rec = self.orders[order_id]
        rows = []
        for tid in sorted(rec["tasks"], key=workplan._sort_key):
            r = rec["tasks"][tid]
            st, why = self._final_state(r)
            res = self.q.explain(r["job"])["resource"] if r["job"] else None
            row = {"task": tid, "unit": r["unit"], "subject": r["subject"], "grade": r["grade"], "job": r["job"],
                   "review_job": r["review_job"], "resource": res, "state": st, "reason": why,
                   "evidence": list(self.evidence.get(r["job"], {}).get("evidence") or []) if r["job"] else []}
            if self.shadow_fn is not None and r["job"]:
                row["shadow"] = self.shadow_fn(self.q, self.q.explain(r["job"])["task"], self.clock["wall"], res)
            rows.append(row)
        counts = {}
        for r in rows:
            counts[r["state"]] = counts.get(r["state"], 0) + 1
        ls, evs = self.live()
        view = ls.view(self.clock["wall"])
        at_iso = datetime.fromtimestamp(self.clock["wall"] / 1000, timezone.utc).isoformat(timespec="seconds")
        if memory_index is not None:
            mem, refused = A.memory_rows(order_id, rows, at_iso, level, memory_index.redact, memory_index.promote_gate)
        else:
            mem, refused = None, None  # NOT_RUN: 기억 모듈 없음 (0건과 다름)
        cost = sum(e.get("cost", 0) for j, e in self.evidence.items() if self.job_task.get(j, ("",))[0] == order_id)
        return {"schema": A.FLOW_SCHEMA, "order_id": order_id, "level": level, "counts": counts, "tasks": rows,
                "live_tasks": self.live_tasks(view, rows),
                "approvals_pending": [r["task"] for r in rows if r["state"] == "APPROVAL_REQUIRED"],
                "cost_micro": cost, "live_digest": live_state.digest(view), "live_view": view,
                "live_missing": ls.missing(), "memory_rows": mem, "memory_refused": refused,
                "audit_ok": self.q.verify_audit(),
                "schedule": {k: rec["plan"]["schedule"][k] for k in ("makespan", "serial", "speedup")} if rec["plan"].get("schedule") else None}
