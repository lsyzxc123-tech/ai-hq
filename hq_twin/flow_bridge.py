"""천축 디지털 트윈 2차: hq_flow(#329) 지시를 트윈 장애 주입 위에서 돌린다 (합성·격리, 비용 $0).

- 흐름 쪽 부품은 그대로 쓴다: Flow.order(분해·키·라우팅 5칸·제출) · approve/reject · execute(합성 결과) · report.
  바꾸는 것은 Flow.run 하나 — 한 줄짜리 즉시 실행 대신 트윈 방식(가상 시계, 실행기 여러 대, 임대 갱신, 서버 정지·429·비상 정지)으로 돈다.
- 키(adapters.idem_key)·task 5칸(adapters.route_task)은 Flow.order 가 import 해서 쓰는 그대로다. 여기서 복사하지 않는다.
- hq_flow/ 와 tests/test_hq_flow_* 는 통합 스레드 영역이라 고치지 않는다. hq_flow 가 없으면(#329 머지 전) import 에서 멈춘다.
- 끊김 1건의 부서 정지 범위(blast radius): 실행 중 끊긴 일(HOLD_UNCERTAIN)이 그 부서 예산을 'unknown cost' 로 동결하면
  같은 부서의 다른 일이 HOLD_BUDGET 으로 멈춘다. 그 범위를 숫자로 낸다(끊김당 멈춘 일 수·부서 수·다른 부서 번짐 0).
"""
import contextlib
import hashlib
import json
from dataclasses import dataclass, field

from hq_flow import adapters as A
from hq_flow.pipeline import CHIEF, Flow

from .twin import Fault, network_guard

SEC = 1_000
MIN = 60 * SEC
# hq_flow report 의 끝·보류 상태 (#329 007ebac _final_state 와 맞춤). HOLD_DEPENDENCY = 선행이 끊김 보류라 멈춘 업무.
TERMINAL = {"DONE", "REJECTED", "APPROVAL_REQUIRED", "HOLD_UNCERTAIN", "HOLD_BUDGET", "HOLD_DEPENDENCY", "FAILED",
            "CANCELLED", "REVIEW_FAILED", "NOT_SUBMITTED", "BLOCKED"}


@dataclass
class FlowFaults:
    faults: list = field(default_factory=list)   # twin.Fault, at_ms·duration_ms 는 실행 시작 기준. target = Flow 자원 id
    tick_ms: int = 10 * SEC                       # 실행기 heartbeat·임대 갱신 간격 (WORKER_TTL 30초보다 짧게)
    workers: int = 2
    capacity: int = 2
    job_ms: tuple = (30 * SEC, 120 * SEC)         # 일 하나 걸리는 시간 (job id 해시로 고정 → 재현 가능)
    max_ms: int = 6 * 60 * MIN


class FaultRunner:
    """Flow.run 자리에 들어가는 장애 주입 실행기. runner = FaultRunner(flow, cfg); runner.run()"""

    def __init__(self, flow: Flow, cfg: FlowFaults):
        self.f, self.cfg = flow, cfg
        self.start = flow.clock["wall"]
        self.workers = {}            # session → alive
        self.running = {}            # job → {claim, worker, resource, route, finish}
        self.outcomes = []           # (job, 'ok'|'fail', t_ms) 실행마다 한 줄 — 이중 실행 검사용
        self.m = {"faults_applied": [], "executor_deaths": 0, "dropped_running": 0, "renew_lost": 0,
                  "injected_failures": 0, "kill_denials": 0, "claims": 0}
        self._spawn()

    def _spawn(self):
        for i in range(self.cfg.workers):
            self.workers[self.f.worker(label=f"tw{len(self.workers)}", capacity=self.cfg.capacity)] = True

    def _t(self):
        return self.f.clock["wall"] - self.start

    def _active(self, kind, target=None):
        t = self._t()
        return any(x.kind == kind and x.at_ms <= t < x.at_ms + x.duration_ms and (target is None or x.target == target)
                   for x in self.cfg.faults)

    def _edges(self, t0, t1):
        for x in self.cfg.faults:
            if t0 < x.at_ms <= t1:
                self.m["faults_applied"].append({"at_s": x.at_ms // SEC, "kind": x.kind, "target": x.target})
                if x.kind == "server_down":
                    for s in self.workers:
                        if self.workers[s]:
                            self.workers[s] = False
                            self.m["executor_deaths"] += 1
                    self.m["dropped_running"] += len(self.running)
                    self.running.clear()          # 돌던 일은 결과를 못 알린다 → 임대 만료 → 엔진이 판정
                elif x.kind == "kill":
                    self.f.q.kill(CHIEF, "twin_flow_drill")
            end = x.at_ms + x.duration_ms
            if x.duration_ms and t0 < end <= t1:
                if x.kind == "server_down":
                    self._spawn()
                elif x.kind == "kill":
                    self.f.admin("release_kill")

    def _job_ms(self, job):
        lo, hi = self.cfg.job_ms
        h = int(hashlib.sha256(str(job).encode()).hexdigest()[:8], 16)
        return lo + h % (hi - lo + 1)

    def _finish(self, job, r):
        f, c, route = self.f, r["claim"], r["route"]
        payload = json.loads(f.q.db.execute("SELECT payload FROM jobs WHERE id=?", (job,)).fetchone()[0])
        if self._active("quota_429", route["resource"]) or self._active("resource_down", route["resource"]):
            self.m["injected_failures"] += 1
            out = {"status": "fail", "summary": f"합성 장애 주입(429·{route['resource']})", "evidence": []}
        else:
            out = f.execute(route["resource"], job, payload)
        f.executions.append((job, route["resource"]))
        out.update(job=job, resource=route["resource"], cost=route["estimate"], calls=route["calls"])
        f.evidence[job] = out
        self.outcomes.append((job, out["status"], self._t()))
        if out["status"] == "ok":
            f.q.act(c, "complete", 1, cost=route["estimate"], calls=route["calls"])
        else:
            f.q.act(c, "retry", cost=0, calls=route["calls"])

    def _progress(self):
        now = self.f.clock["wall"]
        for job, r in list(self.running.items()):
            if r["finish"] > now:
                if not self.f.q.act(r["claim"], "renew"):
                    self.m["renew_lost"] += 1
                    del self.running[job]
                continue
            self._finish(job, r)
            del self.running[job]

    def _claims(self):
        busy = {}
        for r in self.running.values():
            busy[r["worker"]] = busy.get(r["worker"], 0) + 1
        for s, alive in self.workers.items():
            while alive and busy.get(s, 0) < self.cfg.capacity:
                c = self.f.q.claim(s)
                if c is None:
                    break
                self.m["claims"] += 1
                job = c[0]
                self.running[job] = {"claim": c, "worker": s, "route": self.f.q.explain(job),
                                     "finish": self.f.clock["wall"] + self._job_ms(job)}
                busy[s] = busy.get(s, 0) + 1

    def _pending_work(self):
        """더 돌 일이 남았나: 내가 돌리는 일, 임대 만료를 기다리는 running, 재시도 대기, 지금 잡을 수 있는 queued.
        선행이 멈춘(blocked) queued 는 시간이 가도 안 풀리므로 제외한다(→ blast_radius 의 선행 대기)."""
        if self.running:
            return True
        db = self.f.q.db
        if db.execute("SELECT count(*) FROM jobs WHERE state IN ('running','retry_wait')").fetchone()[0]:
            return True
        return any(not _held_ancestor(db, j) for (j,) in db.execute("SELECT id FROM jobs WHERE state='queued'").fetchall())

    def tick(self):
        prev = self._t()
        self.f.tick(self.cfg.tick_ms)
        self._edges(prev, self._t())
        for s, alive in self.workers.items():
            if alive:
                self.f.q.heartbeat(s)
        while self.f.q.recover() == 64:
            pass
        self._progress()
        self._claims()

    def run(self):
        last_edge = max([x.at_ms + x.duration_ms for x in self.cfg.faults] or [0])
        while self._t() < self.cfg.max_ms and (self._pending_work() or self._t() <= last_edge):
            self.tick()
        return self._t()


def _held_ancestor(db, job):
    """선행(조상) 중 blocked(끊김·동결·승인 대기)가 있으면 그 job id, 없으면 None."""
    seen, todo = set(), [job]
    while todo:
        j = todo.pop()
        for (p,) in db.execute("SELECT parent FROM dependencies WHERE job=?", (j,)).fetchall():
            if p in seen:
                continue
            seen.add(p)
            if db.execute("SELECT state FROM jobs WHERE id=?", (p,)).fetchone()[0] == "blocked":
                return p
            todo.append(p)
    return None


def blast_radius(flow: Flow) -> dict:
    """끊김 1건의 부서 정지 범위. 엔진 기록만 본다(흐름 대장 X)."""
    db = flow.q.db
    lost = {}       # unit → 끊긴 일 수 (마지막 사건이 expired 인 blocked 일)
    held = {}       # unit → 동결로 멈춘 일 수
    dep = {}        # unit → 선행이 멈춰 시간이 가도 못 도는 queued 일 수
    for job, unit, state in db.execute("SELECT j.id, a.unit, j.state FROM jobs j JOIN authorizations a ON a.job=j.id"):
        last = db.execute("SELECT reason FROM events WHERE job=? ORDER BY id DESC LIMIT 1", (job,)).fetchone()
        reason = last[0] if last else ""
        if state == "blocked" and reason == "expired":
            lost[unit] = lost.get(unit, 0) + 1
        elif state == "blocked" and reason.startswith("policy: budget frozen"):
            held[unit] = held.get(unit, 0) + 1
        elif state == "queued" and _held_ancestor(db, job):
            dep[unit] = dep.get(unit, 0) + 1
    unknown = [r[0] for r in db.execute("SELECT DISTINCT unit FROM reservations WHERE state='unknown'")]
    n = sum(lost.values())
    held_n = sum(held.values()) + sum(dep.values())
    innocent = sorted(u for u in set(held) | set(dep) | set(unknown) if u not in lost)
    return {"lost_leases": n, "lost_units": sorted(lost), "frozen_units": sorted(unknown),
            "held_jobs": held_n, "held_budget_by_unit": dict(sorted(held.items())),
            "held_dependency_by_unit": dict(sorted(dep.items())),
            "held_per_lost_lease": round(held_n / n, 2) if n else 0.0,
            "units_per_lost_lease": round(len(lost) / n, 2) if n else 0.0,
            "innocent_units_held": innocent}


def invariants(flow: Flow, report: dict, net: dict, approved=(), outcomes=()) -> dict:
    """흐름 E2E 불변식. approved = 사람이 승인한 job 목록, outcomes = FaultRunner.outcomes (여러 번 돌렸으면 합친 것)."""
    out = {}

    def put(name, ok, detail=""):
        out[name] = {"ok": bool(ok), "detail": detail}

    states = {t["task"]: t["state"] for t in report["tasks"]}
    db = flow.q.db
    lost = {t["task"]: t["state"] for t in report["tasks"]
            if t["state"] not in TERMINAL and not (t["state"] == "QUEUED" and t["job"] and _held_ancestor(db, t["job"]))}
    put("FINV-1 일 손실 0(끝 상태, 사유 있는 대기, 또는 멈춘 선행 뒤 대기)", not lost, lost)
    ok_exec = {}
    for job, status, _t in outcomes:
        if status == "ok":
            ok_exec[job] = ok_exec.get(job, 0) + 1
    put("FINV-2 이중 실행 0(성공 실행은 일당 1번)", all(v <= 1 for v in ok_exec.values()),
        {j: v for j, v in ok_exec.items() if v > 1})
    need = [t for t in report["tasks"] if t["job"] and
            flow.q.db.execute("SELECT action FROM authorizations WHERE job=?", (t["job"],)).fetchone()[0] == A.APPROVAL_ACTION]
    bad = [t["task"] for t in need if t["state"] == "DONE" and t["job"] not in approved]
    put("FINV-3 승인 필요 업무는 사람 승인 없이 DONE 0", not bad, bad)
    put("FINV-4 실제 비용 0·유료 자원 0", report["cost_micro"] == 0 and
        not any(t["resource"] == "api-model" for t in report["tasks"]), report["cost_micro"])
    put("FINV-5 감사 사슬", report["audit_ok"])
    put("FINV-6 네트워크 시도 0", net["attempts"] == 0, net["attempts"])
    br = blast_radius(flow)
    put("FINV-7 동결이 다른 부서로 번지지 않음", not br["innocent_units_held"], br["innocent_units_held"])
    put("FINV-8 끊긴 일은 자동 재실행 0", all(s != "DONE" for t, s in states.items()
                                       if any(r["task"] == t and r["state"] == "HOLD_UNCERTAIN" for r in report["tasks"])))
    return out


@contextlib.contextmanager
def guarded_flow(**kw):
    """네트워크 차단 + 새 임시 폴더·새 키의 Flow."""
    net = {"attempts": 0}
    with network_guard(net):
        f = Flow(**kw)
        try:
            yield f, net
        finally:
            f.close()


def run_order(order_id, text, cfg: FlowFaults, *, approve=(), **flow_kw):
    """지시 하나를 장애 주입 위에서 끝까지 돌리고 (report, blast, invariants, metrics) 를 돌려준다."""
    with guarded_flow(**flow_kw) as (f, net):
        f.order(order_id, text)
        approved = []
        for tid in approve:
            f.approve(order_id, tid)
            approved.append(f.orders[order_id]["tasks"][tid]["job"])
        runner = FaultRunner(f, cfg)
        runner.run()
        rep = f.report(order_id)
        return {"report": rep, "blast": blast_radius(f), "invariants": invariants(f, rep, net, approved, runner.outcomes),
                "metrics": runner.m, "uncertain": f.uncertain(),
                "first_ok_s": min([t for _j, st, t in runner.outcomes if st == "ok"] or [None]) // SEC
                if any(st == "ok" for _j, st, _t in runner.outcomes) else None}


__all__ = ["Fault", "FlowFaults", "FaultRunner", "blast_radius", "invariants", "guarded_flow", "run_order"]
