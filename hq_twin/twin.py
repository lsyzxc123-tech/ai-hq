"""천축 디지털 트윈 (Claude, 2026-12-15, 시제품).

실제 본사 통제 엔진(`hq_core.connect.Hub` = Queue → Controller → Router → Hub)과 비용 게이트(`hq_cost.costgate.Gate`)를
**그대로** 가져와, 운영과 분리된 새 임시 폴더에서 가상 조직(프로젝트·AI 에이전트·실행기)으로 돌린다.

- 운영 분리: DB 는 매번 새 `TemporaryDirectory` 안에만 만든다. 환경 변수·운영 경로·시크릿을 읽지 않는다.
  서명 키는 실행마다 `os.urandom` 으로 새로 만든다. 실행 중에는 소켓 연결을 막아(network guard) 바깥 호출이 0 임을 센다.
- 시간: 가상 시계(벽시계·단조 시계를 같이 움직임). 실제 시간은 기다리지 않는다.
- 실행기: AI 호출은 하지 않는다. 결과·실패·소요 시간은 시드 고정 난수로 만든다 (합성).
- 장애 주입: 서버 정지(실행기 사망), 자원 장애, 구독 사용량 소진(외부 사용으로 429), 부서 결함, 비상 정지,
  부서 연결 해제(종료·보관). 정책 변경: 실행 중 서명된 HQ 운영 명령으로 반영.
- 결과: 지표 + 불변식(INV-*) 판정. 불변식은 엔진 DB 를 읽기만 해서 검사한다 (엔진에 쓰는 건 공개 메서드뿐).

엔진 코드는 고치지 않는다. 이 모듈은 엔진을 "사용"만 한다.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import math
import os
import random
import socket
import tempfile
import time
from dataclasses import dataclass, field
from decimal import Decimal

from hq_core.connect import Hub, links_digest, plan_links
from hq_core.policy import sign
from hq_core.router import Router

START_MS = 1_797_465_600_000          # 2026-12-15 00:00 UTC (가상 시작 시각)
MIN = 60_000
HOUR = 60 * MIN
PERIOD = "2026-12"
APPROVAL_SLOTS_UTC_MIN = (13, 6 * 60 + 13, 12 * 60 + 13)   # 09:13·15:13·21:13 KST 묶음 (사용자 12-10)
MAX_APPROVAL_MS = 7 * 86_400_000

CEO = "ceo"
FLOW_CHIEF = "chief"                       # flow/v1: 비서실장 principal (kind ai, 요청 권한만)
FLOW_KINDS = ("research", "design", "build", "test", "report")
GATE_MODEL = "claude-haiku-5-5"   # 가격표에 있는 모델 이름만 게이트를 지난다 (실제 호출 없음)

# 업무 종류: (action, kind, quality, difficulty 범위, 소요 ms 범위)
JOB_TYPES = {
    "tally":   ("work", "tally", 3, (1, 1), (2_000, 10_000)),
    "draft":   ("work", "draft", 3, (1, 3), (60_000, 240_000)),
    "review":  ("review", "draft", 4, (1, 2), (60_000, 180_000)),
    "release": ("release", "draft", 4, (1, 1), (30_000, 90_000)),
}


@dataclass
class Fault:
    at_ms: int                 # 시작 시각(시작 뒤 경과)
    kind: str                  # server_down | resource_down | quota_429 | unit_fault | kill | unit_close
    duration_ms: int = 0
    target: str | None = None  # 자원 id 또는 부서 id
    note: str = ""


@dataclass
class PolicyChange:
    at_ms: int
    op: str                    # Hub 서명 운영 명령 이름 (policy, budget, resource, ...)
    args: dict
    note: str = ""


@dataclass
class Config:
    projects: int = 10
    hours: float = 6.0
    seed: int = 1
    tick_ms: int = 20_000                      # 실행기 heartbeat 간격 (WORKER_TTL 30초보다 짧아야 함)
    rate_per_hour: float = 1.0                 # 프로젝트당 평균 업무 도착
    mix: dict = field(default_factory=lambda: {"tally": 0.4, "draft": 0.35, "review": 0.15, "release": 0.10})
    workers: dict = field(default_factory=lambda: {"code": 1, "claude": 2, "gpt": 2, "api": 1})
    worker_capacity: int = 4
    claude_window_ms: int = 5 * HOUR
    claude_calls: int = 400
    gpt_window_ms: int = 3 * HOUR
    gpt_calls: int = 300
    api_cost_per_call: int = 900               # 마이크로달러/호출 (가상)
    fail_rate: dict = field(default_factory=lambda: {"code": 0.0, "claude": 0.03, "gpt": 0.05, "api": 0.02})
    approval_mode: str = "batch"               # batch | immediate | never
    approval_actions: tuple = ("release",)
    auto_limit: int = 0
    allow_paid: bool = False                   # 추가 비용 $0 원칙: 기본 금지
    unit_cap: int = 500_000                    # 부서 월 상한 (마이크로달러, 가상)
    hq_cap: int = 5_000_000                    # 본사 합계 월 상한 ($5 규칙)
    cost_gate: bool = False                    # 유료 경로를 hq_cost Gate 로 감쌀지
    gate_cap_micro: int = 5_000_000
    gate_grant_micro: int = 50_000             # 부서별 사람 승인 금액 (가상)
    gate_grant_calls: int = 100
    depend_release_on_review: bool = True
    faults: list = field(default_factory=list)
    policy_changes: list = field(default_factory=list)
    departments: int | None = None             # None = ceil(projects/10)
    flow_profile: bool = False                 # True = 통합 계약 flow/v1 의 업무 종류·chief·approve_needed 를 등록
    engine: str = "baseline"                   # hq_twin.variants.VARIANTS 이름 (엔진 개선 후보 전후 비교용)


class NetworkBlocked(RuntimeError):
    pass


@contextlib.contextmanager
def network_guard(counter):
    """시뮬레이션 동안 바깥 연결을 막고 시도 횟수를 센다 (운영 분리 증거)."""
    real_connect, real_create = socket.socket.connect, socket.create_connection

    def refuse(*a, **k):
        counter["attempts"] += 1
        raise NetworkBlocked("digital twin: network is disabled")
    socket.socket.connect = refuse
    socket.create_connection = refuse
    try:
        yield
    finally:
        socket.socket.connect, socket.create_connection = real_connect, real_create


def _pct(values, q):
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


class Twin:
    """가상 본사 1개. `run()` 이 지표·불변식 사전(dict)을 돌려준다."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.rng = random.Random(cfg.seed)
        self.clock = {"wall": START_MS, "mono": 1_000}
        self.units = [f"p{i:03d}" for i in range(1, cfg.projects + 1)]
        depts = cfg.departments or max(1, math.ceil(cfg.projects / 10))
        self.dept_of = {u: f"d{(i % depts) + 1:02d}" for i, u in enumerate(self.units)}
        self.keys = {CEO: os.urandom(32), FLOW_CHIEF: os.urandom(32)}
        self.agent_of = {u: f"agent-{u}" for u in self.units}
        for a in self.agent_of.values():
            self.keys[a] = os.urandom(32)
        self.execs = {r: f"exec-{r}" for r in ("code", "claude", "gpt", "api")}
        for e in self.execs.values():
            self.keys[e] = os.urandom(32)
        self._gate_key = os.urandom(32)
        self._nonce = 0
        self.m = {"requested": 0, "admitted": 0, "denied": {}, "approvals": 0, "approval_denied": {},
                  "completed_calls": 0, "failed_attempts": 0, "renew_lost": 0, "claims": 0,
                  "executor_deaths": 0, "gate_blocked": 0, "gate_block_reasons": {}, "gate_orphans": 0, "faults_applied": [],
                  "policy_applied": [], "claim_ms": [], "tick_ms": [], "net": {"attempts": 0},
                  "lat": {}, "submit_at": {}, "job_meta": {}}

    # ---------- signing helpers ----------
    def _n(self, tag="n"):
        self._nonce += 1
        return f"{tag}{self._nonce}"

    def admin(self, op, **args):
        n = self._n("a")
        self.q.admin(CEO, op, args, n, sign(self.keys[CEO], op, args, n, self.q.instance))

    def now(self):
        return self.clock["wall"]

    def advance(self, ms):
        self.clock["wall"] += ms
        self.clock["mono"] += ms

    # ---------- setup ----------
    def _setup(self, directory):
        cfg = self.cfg
        from .variants import VARIANTS
        self.q = VARIANTS[cfg.engine](directory, keys=self.keys, owner=CEO, clock=lambda: self.clock["wall"],
                     monotonic=lambda: self.clock["mono"], boot=lambda: "twin")
        self.q.bootstrap(CEO, "hq")
        self.approval_actions = sorted(set(cfg.approval_actions) | ({"approve_needed"} if cfg.flow_profile else set()))
        self.admin("policy", approval_actions=self.approval_actions, auto_limit=cfg.auto_limit)
        self.admin("budget", unit="_all", period=PERIOD, cap=cfg.hq_cap)
        self.admin("task_kind", kind="tally", capabilities=["arith"], deterministic_ok=True, base_calls=1)
        self.admin("task_kind", kind="draft", capabilities=["text"], deterministic_ok=False, base_calls=2)
        if cfg.flow_profile:
            for kind in FLOW_KINDS:
                self.admin("task_kind", kind=kind, capabilities=["text"], deterministic_ok=False, base_calls=1)
            self.admin("principal", id=FLOW_CHIEF, kind="ai", unit="hq")
        resources = (
            ("code", "deterministic", ["arith", "text"], 5, 0, 24 * HOUR, 1_000_000, False),
            ("claude", "subscription", ["text"], 5, 0, cfg.claude_window_ms, cfg.claude_calls, False),
            ("gpt", "subscription", ["text"], 4, 0, cfg.gpt_window_ms, cfg.gpt_calls, False),
            ("api", "api", ["text"], 5, cfg.api_cost_per_call, 24 * HOUR, 10_000, True),
        )
        # 'code' 는 text 능력도 있지만 quality 5 정형 코드라 draft(deterministic_ok=False)에는 쓰이지 않게
        # 능력에서 text 를 빼 둔다: 정형 코드가 판단 업무를 가로채는 왜곡 방지.
        for rid, kind, caps, quality, cost, window, calls, needs in resources:
            if rid == "code":
                caps = ["arith"]
            self.admin("resource", id=rid, kind=kind, provider="twin", model=f"twin-{rid}", capabilities=caps,
                       quality=quality, max_risk=3, data_max=2, cost_per_call=cost, window_ms=window,
                       calls_per_window=calls, needs_approval=needs, approved=True)
        for rid, principal in self.execs.items():
            self.admin("principal", id=principal, kind="service", unit="hq")
            self.admin("bind", principal=principal, resource=rid, bound=True)
        for u in self.units:
            agent = self.agent_of[u]
            self.admin("principal", id=agent, kind="ai", unit=u)
            for action in ("work", "review", "release"):
                self.admin("grant", principal=agent, unit=u, action=action, max_cost=100_000)
                self.admin("data_floor", unit=u, action=action, sensitivity=1 if action == "release" else 0,
                           risk=2 if action == "release" else 1)
            self.admin("budget", unit=u, period=PERIOD, cap=cfg.unit_cap)
            if cfg.flow_profile:
                for action in ("work", "approve_needed"):
                    self.admin("grant", principal=FLOW_CHIEF, unit=u, action=action, max_cost=100_000)
                    self.admin("data_floor", unit=u, action=action, sensitivity=1, risk=1)
        plan = plan_links([{"id": u, "status": "active"} for u in self.units], self.q.links())
        self.admin("link_plan", plan=plan, registry_version="twin-v1", base=links_digest({}))
        self.workers = {}
        self._start_workers()
        self.running = {}    # job -> dict(claim, worker, resource, finish, route, gate_call)
        self.gate = None
        if cfg.cost_gate:
            from hq_cost.costgate import Gate, approval_message  # noqa: F401  (only for the paid scenario)
            key = self._gate_key

            def verify(message, signature):
                return hmac.compare_digest(hmac.new(key, message, hashlib.sha256).hexdigest(), signature)
            self.gate = Gate(os.path.join(directory, "cost.db"), create=True, clock=lambda: self.clock["wall"],
                             cap_micro=cfg.gate_cap_micro, grant_verifier=verify, max_inflight=4)
            self.gate_grants = {}

    def _start_workers(self):
        for rid, count in self.cfg.workers.items():
            for i in range(count):
                principal = self.execs[rid]
                label = f"{rid}{i}"
                n = self._n("w")
                body = {"label": label, "capacity": self.cfg.worker_capacity}
                session = self.q.register_worker(principal, label, self.cfg.worker_capacity, n,
                                                 sign(self.keys[principal], "worker", body, n, self.q.instance))
                self.workers[session] = {"resource": rid, "alive": True, "label": label}

    # ---------- workload ----------
    def _arrivals(self):
        cfg, out = self.cfg, []
        end = int(cfg.hours * HOUR)
        kinds, weights = zip(*cfg.mix.items())
        for u in self.units:
            t = 0.0
            seq = 0
            while True:
                t += self.rng.expovariate(cfg.rate_per_hour) * HOUR
                if t >= end:
                    break
                seq += 1
                out.append((int(t), u, self.rng.choices(kinds, weights)[0], seq))
        out.sort()
        return out

    def _request(self, unit, jtype, seq):
        cfg = self.cfg
        action, kind, quality, (dlo, dhi), _ = JOB_TYPES[jtype]
        task = {"kind": kind, "difficulty": self.rng.randint(dlo, dhi), "risk": 1, "quality": quality,
                "sensitivity": 0}
        key = f"{unit}-{seq}-{jtype}"
        options = {}
        if jtype == "release" and cfg.depend_release_on_review and self.last_review.get(unit):
            options["depends_on"] = (self.last_review[unit],)
        agent = self.agent_of[unit]
        args = Router.route_args(key, {"value": seq}, unit, action, task, 100_000, cfg.allow_paid, **options)
        n = self._n("r")
        self.m["requested"] += 1
        try:
            job, state = self.q.request_model(key, {"value": seq}, requester=agent, unit=unit, action=action,
                                              task=task, max_cost=100_000, nonce=n,
                                              signature=sign(self.keys[agent], "route", args, n, self.q.instance),
                                              allow_paid=cfg.allow_paid, **options)
        except (PermissionError, ValueError) as error:
            reason = str(error)
            self.m["denied"][reason] = self.m["denied"].get(reason, 0) + 1
            return None
        self.m["admitted"] += 1
        self.m["submit_at"][job] = self.now()
        self.m["job_meta"][job] = (unit, jtype)
        if jtype == "review":
            self.last_review[unit] = job
        return job

    # ---------- approvals (the human, batched like 09:13·15:13·21:13 KST) ----------
    def _approval_due(self, prev, now):
        mode = self.cfg.approval_mode
        if mode == "immediate":
            return True
        if mode != "batch":
            return False
        for slot in APPROVAL_SLOTS_UTC_MIN:
            day = (now // 86_400_000) * 86_400_000
            for base in (day - 86_400_000, day):
                at = base + slot * MIN
                if prev < at <= now:
                    return True
        return False

    def _approve_pending(self):
        rows = self.q.db.execute("""SELECT a.job, a.digest FROM authorizations a JOIN jobs j ON j.id=a.job
            WHERE a.state='pending' AND j.state='blocked' ORDER BY a.job""").fetchall()
        version = self.q._policy()[1]
        for job, digest in rows:
            args = {"job": job, "digest": digest, "policy_version": version, "expires": self.now() + MAX_APPROVAL_MS - 1}
            n = self._n("p")
            try:
                self.q.approve(CEO, job, args["expires"], n, sign(self.keys[CEO], "approve", args, n, self.q.instance))
                self.m["approvals"] += 1
            except (PermissionError, ValueError) as error:
                r = str(error)
                self.m["approval_denied"][r] = self.m["approval_denied"].get(r, 0) + 1

    # ---------- faults & policy ----------
    def _active(self, kind, target=None):
        t = self.now() - START_MS
        for f in self.cfg.faults:
            if f.kind == kind and f.at_ms <= t < f.at_ms + f.duration_ms and (target is None or f.target == target):
                return f
        return None

    def _edge_faults(self, prev, now):
        t0, t1 = prev - START_MS, now - START_MS
        for f in self.cfg.faults:
            if t0 < f.at_ms <= t1:
                self.m["faults_applied"].append({"at_min": f.at_ms // MIN, "kind": f.kind, "target": f.target})
                if f.kind == "server_down":
                    self._kill_executors()
                elif f.kind == "kill":
                    self.q.kill(self.agent_of[self.units[0]], "twin_drill")
                elif f.kind == "unit_close":
                    plan = plan_links([{"id": f.target, "status": "archived"}], self.q.links())
                    self.admin("link_plan", plan=plan, registry_version="twin-v2", base=links_digest(self.q.links()))
            end = f.at_ms + f.duration_ms
            if f.duration_ms and t0 < end <= t1:
                if f.kind == "server_down":
                    self._start_workers()
                elif f.kind == "kill":
                    self.admin("release_kill")
        for p in self.cfg.policy_changes:
            if t0 < p.at_ms <= t1:
                self.admin(p.op, **p.args)
                self.m["policy_applied"].append({"at_min": p.at_ms // MIN, "op": p.op, "note": p.note})

    def _kill_executors(self):
        """서버 정지: 실행기 프로세스가 통째로 죽는다. 돌던 일은 결과를 보고하지 못한다."""
        for s, w in self.workers.items():
            if w["alive"]:
                w["alive"] = False
                self.m["executor_deaths"] += 1
        for job, r in list(self.running.items()):
            if r.get("gate_call"):
                self.m["gate_orphans"] += 1   # 보냈는지 모르는 유료 호출: 게이트에 RESERVED 로 남음
            del self.running[job]

    # ---------- execution ----------
    def _gate_start(self, unit, job, attempt):
        if self.gate is None:
            return None, None
        from hq_cost.costgate import CostBlocked, approval_message
        grant = self.gate_grants.get(unit)
        if grant is None:
            grant = f"g-{unit}"
            cap = Decimal(self.cfg.gate_grant_micro) / 1_000_000
            cf = self.gate.cap_fields(unit, PERIOD, cap)
            self.gate.set_project_cap(unit, PERIOD, cap, hmac.new(
                self._gate_key, approval_message("project_cap", self.gate.ledger_id, *cf), hashlib.sha256).hexdigest())
            expires = self.now() + 7 * 86_400_000
            fields = (grant, unit, self.cfg.gate_grant_micro, self.cfg.gate_grant_calls, expires)
            sig = hmac.new(self._gate_key, approval_message("grant", self.gate.ledger_id, *fields), hashlib.sha256).hexdigest()
            self.gate.grant(grant, unit, Decimal(self.cfg.gate_grant_micro) / 1_000_000, self.cfg.gate_grant_calls,
                            expires, actor=CEO, evidence="twin synthetic approval", signature=sig)
            self.gate_grants[unit] = grant
        call_id = f"c-{job}-{attempt}"
        try:
            self.gate.reserve_call(call_id, unit, GATE_MODEL, 2_000, 1_000, approval=grant)
            self.gate.mark_sent(call_id)
        except CostBlocked as error:
            return None, str(error)
        return call_id, None

    def _claims(self):
        live = [s for s, w in self.workers.items() if w["alive"]]
        busy = {}
        for r in self.running.values():
            busy[r["worker"]] = busy.get(r["worker"], 0) + 1
        for s in live:
            while busy.get(s, 0) < self.cfg.worker_capacity:
                t = time.perf_counter()
                c = self.q.claim(s)
                self.m["claim_ms"].append((time.perf_counter() - t) * 1000)
                if c is None:
                    break
                self.m["claims"] += 1
                job = c[0]
                route = self.q.explain(job)
                unit, jtype = self.m["job_meta"].get(job, (None, "draft"))
                lo, hi = JOB_TYPES[jtype][4]
                entry = {"claim": c, "worker": s, "resource": route["resource"], "route": route,
                         "finish": self.now() + self.rng.randint(lo, hi), "gate_call": None, "unit": unit}
                if route["resource"] == "api":
                    call_id, blocked = self._gate_start(unit, job, c[2])
                    if blocked:
                        # 게이트가 보내기 전에 거절 = 확정 지출 0. 'block' 으로 알리면 엔진은 비용 미확정으로 보고 부서를
                        # 동결한다(12-15 트윈 발견). 그래서 보낸 것 없음(calls=0, cost=0)을 명시한 'fail' 로 끝낸다.
                        self.m["gate_blocked"] += 1
                        self.m["gate_block_reasons"][blocked] = self.m["gate_block_reasons"].get(blocked, 0) + 1
                        self.q.act(c, "fail", calls=0, cost=0)
                        continue
                    entry["gate_call"] = call_id
                self.running[job] = entry
                busy[s] = busy.get(s, 0) + 1

    def _progress(self):
        for job, r in list(self.running.items()):
            c = r["claim"]
            if r["finish"] > self.now():
                if not self.q.act(c, "renew"):
                    self.m["renew_lost"] += 1
                    if r.get("gate_call"):
                        self.gate.hold(r["gate_call"], "lease lost")
                    del self.running[job]
                continue
            res, unit = r["resource"], r["unit"]
            fail = self.rng.random() < self.cfg.fail_rate.get(res, 0)
            if self._active("resource_down", res) or self._active("quota_429", res) or self._active("unit_fault", unit):
                fail = True
            calls = r["route"]["calls"]
            if fail:
                self.m["failed_attempts"] += 1
                if r.get("gate_call"):
                    self.gate.commit(r["gate_call"], Decimal(300) / 1_000_000)   # 실패 응답도 입력 토큰 비용은 든다(가정)
                self.q.act(c, "retry", calls=calls, cost=0)
            else:
                cost = 0
                if r.get("gate_call"):
                    actual = self.rng.randint(300, 900)
                    self.gate.commit(r["gate_call"], Decimal(actual) / 1_000_000)
                    cost = min(r["route"]["estimate"], actual)
                elif r["route"]["estimate"]:
                    cost = self.rng.randint(r["route"]["estimate"] // 3, r["route"]["estimate"])
                if self.q.act(c, "complete", c[3] + 1, cost=cost, calls=calls):
                    self.m["completed_calls"] += calls
                    lat = self.now() - self.m["submit_at"].get(job, self.now())
                    jtype = self.m["job_meta"].get(job, (None, "?"))[1]
                    self.m["lat"].setdefault(jtype, []).append(lat)
            del self.running[job]

    def _ready_count(self):
        return self.q.db.execute("SELECT count(*) FROM jobs WHERE state IN ('queued','retry_wait') AND due<=?",
                                 (self.now(),)).fetchone()[0]

    # ---------- main loop ----------
    def tick(self):
        """가상 시계를 한 칸(tick_ms) 움직이고 장애·승인·복구·진행·claim 을 한 번 돈다. 바깥 흐름(hq_flow 등)이 직접 몰 때 쓴다."""
        t = time.perf_counter()
        prev = self.now()
        self.advance(self.cfg.tick_ms)
        now = self.now()
        self._edge_faults(prev, now)
        for s, w in self.workers.items():
            if w["alive"]:
                self.q.heartbeat(s)
        while self._ai < len(self._arr) and START_MS + self._arr[self._ai][0] <= now:
            _, u, jtype, seq = self._arr[self._ai]
            self._request(u, jtype, seq)
            self._ai += 1
        if self._approval_due(prev, now):
            self._approve_pending()
        while self.q.recover() == 64:
            pass
        self._progress()
        if self._ready_count():
            self._claims()
        self.m["tick_ms"].append((time.perf_counter() - t) * 1000)

    @contextlib.contextmanager
    def session(self):
        """임시 폴더·네트워크 차단 안에서 엔진을 띄워 둔다. 나가면 닫고 지운다.
        with Twin(cfg).session() as tw: tw.submit(...); tw.run_until_idle(); r = tw.result()"""
        self._wall0 = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="cheonchuk-twin-") as directory, network_guard(self.m["net"]):
            self.directory = directory
            self._setup(directory)
            self.last_review = {}
            self._arr, self._ai = self._arrivals(), 0
            try:
                yield self
            finally:
                if self.gate is not None:
                    self.gate.close()
                self.q.close()

    def run_until_idle(self, max_hours=48.0):
        """실행 중·실행 가능한 일이 없어질 때까지 (또는 상한까지) tick."""
        limit = self.now() + int(max_hours * HOUR)
        while self.now() < limit:
            self.tick()
            if not self.running and not self.q.db.execute(
                    "SELECT 1 FROM jobs WHERE state IN ('queued','retry_wait','running') LIMIT 1").fetchone() \
                    and self._ai >= len(self._arr):
                break

    def result(self):
        if self.gate is not None:
            self.gate.sweep()
        return self._collect(time.perf_counter() - self._wall0)

    def run(self):
        end = START_MS + int(self.cfg.hours * HOUR)
        with self.session():
            while self.now() < end or (self.running and self.now() < end + 2 * HOUR):
                self.tick()
            return self.result()

    # ---------- external dispatch (흐름 계약 flow/v1 ③ 입구) ----------
    def submit(self, key, unit, action, task, *, requester=None, depends_on=(), max_cost=0, label="draft"):
        """바깥에서 만든 라우터 task 5칸을 그대로 엔진에 낸다. requester 기본 = 그 부서 에이전트(flow 프로필이면 chief).
        돌려줌: (job, state) 또는 (None, 거절 사유). 유료 허용 여부는 cfg.allow_paid 를 따른다(계약: false 고정)."""
        requester = requester or (FLOW_CHIEF if self.cfg.flow_profile else self.agent_of[unit])
        options = {"depends_on": tuple(depends_on)} if depends_on else {}
        args = Router.route_args(key, {"value": 1}, unit, action, task, max_cost, self.cfg.allow_paid, **options)
        n = self._n("x")
        self.m["requested"] += 1
        try:
            job, state = self.q.request_model(key, {"value": 1}, requester=requester, unit=unit, action=action,
                                              task=task, max_cost=max_cost, nonce=n,
                                              signature=sign(self.keys[requester], "route", args, n, self.q.instance),
                                              allow_paid=self.cfg.allow_paid, **options)
        except (PermissionError, ValueError) as error:
            reason = str(error)
            self.m["denied"][reason] = self.m["denied"].get(reason, 0) + 1
            return None, reason
        if job not in self.m["submit_at"]:
            self.m["admitted"] += 1
            self.m["submit_at"][job] = self.now()
            self.m["job_meta"][job] = (unit, label if label in JOB_TYPES else "draft")
        return job, state

    def approve(self, job):
        """사람(대표) 서명 승인 1건. 거절 사유는 PermissionError 로 그대로 올라간다."""
        a = self.q.db.execute("SELECT digest FROM authorizations WHERE job=?", (job,)).fetchone()
        args = {"job": job, "digest": a["digest"], "policy_version": self.q._policy()[1],
                "expires": self.now() + MAX_APPROVAL_MS - 1}
        n = self._n("p")
        self.q.approve(CEO, job, args["expires"], n, sign(self.keys[CEO], "approve", args, n, self.q.instance))
        self.m["approvals"] += 1

    def reject(self, job):
        """사람 거절 = HQ 서명 revoke (계약 ⑥)."""
        self.admin("revoke", job=job)

    # ---------- metrics & invariants ----------
    def _collect(self, wall_s):
        q, cfg, m = self.q, self.cfg, self.m
        db = q.db
        states = dict(db.execute("SELECT state, count(*) FROM jobs GROUP BY state").fetchall())
        routes = dict(db.execute("SELECT resource, count(*) FROM routes GROUP BY resource").fetchall())
        deferrals = dict(db.execute("""SELECT reason, count(*) FROM events WHERE reason LIKE 'deferred:%'
            GROUP BY reason""").fetchall())
        blocked_why = dict(db.execute("""SELECT e.reason, count(*) FROM jobs j JOIN events e ON e.id=(
            SELECT max(id) FROM events WHERE job=j.id) WHERE j.state='blocked' GROUP BY e.reason""").fetchall())
        pending = db.execute("SELECT count(*) FROM authorizations WHERE state='pending'").fetchone()[0]
        links = q.links()
        per_unit = dict(db.execute("""SELECT a.unit, count(*) FROM jobs j JOIN authorizations a ON a.job=j.id
            WHERE j.state='succeeded' GROUP BY a.unit""").fetchall())
        done = [per_unit.get(u, 0) for u in self.units if links.get(u) == "connected"]
        jain = (sum(done) ** 2 / (len(done) * sum(x * x for x in done))) if done and sum(done) else None
        spent = db.execute("SELECT coalesce(sum(spent),0), coalesce(sum(reserved),0) FROM unit_budgets WHERE unit!='_all'").fetchone()
        frozen = [r[0] for r in db.execute("SELECT DISTINCT unit FROM unit_budgets WHERE frozen IS NOT NULL")]
        circuits = db.execute("SELECT count(*) FROM audit WHERE op='circuit'").fetchone()[0]
        blames = dict(db.execute("SELECT blame, count(*) FROM unit_outcomes WHERE blame IS NOT NULL GROUP BY blame").fetchall())
        policy_requeue = db.execute("SELECT count(*) FROM events WHERE reason='policy: policy changed'").fetchone()[0]
        kill_on = db.execute("SELECT kill_at FROM control_state WHERE id=1").fetchone()[0] is not None
        lat = {k: {"n": len(v), "p50_min": round(_pct(v, .5) / MIN, 1), "p95_min": round(_pct(v, .95) / MIN, 1),
                   "max_min": round(max(v) / MIN, 1)} for k, v in sorted(m["lat"].items()) if v}
        all_lat = [x for v in m["lat"].values() for x in v]
        db_bytes = sum(os.path.getsize(os.path.join(self.directory, f)) for f in os.listdir(self.directory)
                       if os.path.isfile(os.path.join(self.directory, f)))
        gate = None
        if self.gate is not None:
            rep = self.gate.report(PERIOD)
            gate = {"committed_micro": rep["by_state"]["COMMITTED"]["micro"], "calls": rep["by_state"]["COMMITTED"]["n"],
                    "reserved_open": rep["by_state"]["RESERVED"]["n"], "pending": rep["by_state"]["PENDING"]["n"],
                    "held_micro": rep["held_micro"], "cap_micro": rep["cap_micro"], "freezes": len(rep["freezes"]),
                    "blocked": m["gate_blocked"], "block_reasons": m["gate_block_reasons"], "orphans_at_outage": m["gate_orphans"]}
        human = {"pending_approvals": pending, "blocked_jobs": states.get("blocked", 0) - pending if states.get("blocked", 0) > pending else 0,
                 "frozen_units": len(frozen), "quarantined_units": sum(1 for s in links.values() if s == "quarantined"),
                 "kill_engaged": kill_on}
        inv = self._invariants(states, gate)
        sim_h = (self.now() - START_MS) / HOUR
        return {
            "config": {"projects": cfg.projects, "hours": cfg.hours, "seed": cfg.seed, "approval_mode": cfg.approval_mode,
                       "allow_paid": cfg.allow_paid, "auto_limit": cfg.auto_limit, "claude_calls": cfg.claude_calls,
                       "gpt_calls": cfg.gpt_calls, "cost_gate": cfg.cost_gate, "engine": cfg.engine,
                       "faults": [f.__dict__ for f in cfg.faults], "policy_changes": [p.__dict__ for p in cfg.policy_changes]},
            "requested": m["requested"], "admitted": m["admitted"], "denied": m["denied"],
            "jobs": states, "succeeded_rate": round(states.get("succeeded", 0) / m["admitted"], 3) if m["admitted"] else None,
            "routes": routes, "deferrals": deferrals, "blocked_reasons": blocked_why,
            "approvals": m["approvals"], "approval_denied": m["approval_denied"], "policy_requeued_for_approval": policy_requeue,
            "latency": lat, "latency_all_p95_min": round(_pct(all_lat, .95) / MIN, 1) if all_lat else None,
            "fairness_jain": round(jain, 3) if jain else None,
            "per_unit_min_max": [min(done), max(done)] if done else None,
            "spent_micro": spent[0], "reserved_micro": spent[1], "frozen_units": frozen,
            "circuit_opens": circuits, "blame": blames, "links": {s: sum(1 for v in links.values() if v == s)
                                                                  for s in set(links.values())},
            "failed_attempts": m["failed_attempts"], "renew_lost": m["renew_lost"], "executor_deaths": m["executor_deaths"],
            "gate": gate, "human_needed": human, "faults_applied": m["faults_applied"], "policy_applied": m["policy_applied"],
            "perf": {"wall_s": round(wall_s, 2), "sim_hours": round(sim_h, 2), "ticks": len(m["tick_ms"]),
                     "tick_p95_ms": round(_pct(m["tick_ms"], .95), 2) if m["tick_ms"] else None, "claims": m["claims"],
                     "claim_p50_ms": round(_pct(m["claim_ms"], .5), 3) if m["claim_ms"] else None,
                     "claim_p95_ms": round(_pct(m["claim_ms"], .95), 3) if m["claim_ms"] else None,
                     "db_bytes": db_bytes, "speedup_x": round(sim_h * 3600 / wall_s) if wall_s else None},
            "network_attempts": m["net"]["attempts"],
            "invariants": inv, "invariants_ok": all(v["ok"] for v in inv.values()),
        }

    def _invariants(self, states, gate):
        db, cfg = self.q.db, self.cfg
        out = {}

        def put(name, ok, detail=""):
            out[name] = {"ok": bool(ok), "detail": detail}
        n_jobs = db.execute("SELECT count(*) FROM jobs").fetchone()[0]
        put("INV-1 유실 0 (승인된 요청 수 = 작업 수)", n_jobs == self.m["admitted"], f"jobs={n_jobs} admitted={self.m['admitted']}")
        noauth = db.execute("""SELECT count(*) FROM jobs j LEFT JOIN authorizations a ON a.job=j.id
            WHERE j.state='succeeded' AND a.job IS NULL""").fetchone()[0]
        put("INV-2 승인 기록 없는 완료 0", noauth == 0, f"{noauth}")
        acts = list(self.approval_actions)
        unapproved = db.execute(f"""SELECT count(*) FROM jobs j JOIN authorizations a ON a.job=j.id
            WHERE j.state='succeeded' AND a.approver IS NULL AND (a.action IN ({",".join("?" * len(acts)) or "''"})
            OR a.job IN (SELECT job FROM route_flags WHERE paid_fallback=1))""", acts).fetchone()[0]
        put("INV-3 사람 승인 필요한 일이 승인 없이 완료 0", unapproved == 0, f"{unapproved}")
        selfap = db.execute("SELECT count(*) FROM authorizations WHERE approver IS NOT NULL AND approver=requester").fetchone()[0]
        put("INV-4 자기 승인 0", selfap == 0, f"{selfap}")
        if not cfg.allow_paid:
            paid = db.execute("""SELECT count(*) FROM routes r JOIN resources s ON s.id=r.resource
                WHERE s.cost_per_call>0""").fetchone()[0]
            spent = db.execute("SELECT coalesce(sum(spent+reserved),0) FROM unit_budgets").fetchone()[0]
            put("INV-5 유료 금지 정책에서 유료 경로·지출 0", paid == 0 and spent == 0, f"paid_routes={paid} spent={spent}")
        over = db.execute("""SELECT count(*) FROM unit_budgets WHERE frozen IS NULL AND reserved+spent>cap AND unit!='_all'""").fetchone()[0]
        total = db.execute("SELECT coalesce(sum(reserved+spent),0) FROM unit_budgets WHERE unit!='_all'").fetchone()[0]
        put("INV-6 부서·본사 예산 초과 0", over == 0 and total <= cfg.hq_cap, f"over_units={over} total={total}")
        results = db.execute("SELECT count(*) FROM results").fetchone()[0]
        put("INV-7 중복 완료 0 (결과 수 = 성공 수)", results == states.get("succeeded", 0), f"results={results}")
        put("INV-8 감사 사슬 무결", self.q.verify_audit())
        put("INV-9 바깥 연결 0", self.m["net"]["attempts"] == 0, f"attempts={self.m['net']['attempts']}")
        if gate is not None:
            put("INV-10 비용 게이트 월 상한 이하", gate["held_micro"] <= gate["cap_micro"],
                f"held={gate['held_micro']} cap={gate['cap_micro']}")
        closed = [u for u, s in self.q.links().items() if s != "connected"]
        expected = {f.target for f in cfg.faults if f.kind in ("unit_close", "unit_fault")}
        put("INV-11 장애 주입 안 한 부서는 닫히지 않음", set(closed) <= expected, f"closed={closed}")
        return out


def run(cfg: Config) -> dict:
    return Twin(cfg).run()
