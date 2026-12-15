"""실시간 통합 관제 — 상태 합치기 핵심 (새 파일, 읽기만·네트워크 없음·비용 0).

여러 출처(프로젝트 실행 기록, 큐, 승인 대기, 장애)가 보내는 '사건'을 받아 화면에 보일 상태를 만든다.
운영 연결(Worker·토큰·예약)은 없다. 화면 파일(page.html·build.py)도 건드리지 않는다.

원칙
- 상태는 '사건 모음'의 순수 함수다. 사건이 중복되거나 순서가 바뀌어 와도 같은 결과로 모인다 (수렴).
- 출처마다 순번(seq)이 있고, 빠진 순번은 '누락'으로 드러난다 (지어내지 않음). 되메우기는 호출 쪽이 한다.
- 시간이 지나 신호가 끊기면 '실행 중'을 그대로 두지 않고 '모름(UNKNOWN)'으로 바꾼다. 연결이 끊긴 출처도 같다.
- 상태 이름은 7종: PASS FAIL HOLD RUNNING UNKNOWN NOT_RUN APPROVAL_REQUIRED (docs 12-12 UI 기준과 같음).
- 사건 안의 글은 데이터다. 길이만 자르고 실행하지 않는다 (rules/agent-security.md).
"""
import hashlib
import json
import secrets
import threading

STATES = ("PASS", "FAIL", "HOLD", "RUNNING", "UNKNOWN", "NOT_RUN", "APPROVAL_REQUIRED")
# 한 부서의 대표 상태를 고를 때 위가 이긴다.
PRIORITY = ("FAIL", "APPROVAL_REQUIRED", "UNKNOWN", "HOLD", "RUNNING", "PASS", "NOT_RUN")
KINDS = ("task_start", "task_progress", "task_end", "task_hold", "approval_request",
         "approval_resolve", "fault", "fault_clear", "heartbeat")
TASK_TTL_MS = 120_000   # 실행 중인데 이 시간 동안 신호(진행·박동)가 없으면 모름
SRC_TTL_MS = 60_000     # 출처 박동이 이 시간 넘게 없으면 연결 끊김
MAX_TEXT = 160
MAX_EVENTS = 50_000     # 메모리 상한 (넘으면 거부 — 조용히 버리지 않고 False 와 이유를 돌려줌)


class Rejected(ValueError):
    pass


def _text(v, n=MAX_TEXT):
    v = "" if v is None else str(v)
    return v if len(v) <= n else v[: n - 1] + "…"


def clean(ev):
    """사건 한 건 검사·정리. 틀리면 Rejected. 알 수 없는 칸은 버린다."""
    if not isinstance(ev, dict):
        raise Rejected("사건이 객체가 아님")
    kind = ev.get("kind")
    if kind not in KINDS:
        raise Rejected("알 수 없는 종류")
    for k in ("seq", "at"):
        if type(ev.get(k)) is not int or ev[k] < 0:
            raise Rejected(k + " 는 0 이상 정수")
    src, unit = _text(ev.get("src"), 40), _text(ev.get("unit"), 40)
    if not src or (kind != "heartbeat" and not unit):
        raise Rejected("src/unit 없음")
    out = {"src": src, "seq": ev["seq"], "at": ev["at"], "unit": unit, "kind": kind,
           "actor": _text(ev.get("actor"), 40), "task": _text(ev.get("task"), 60),
           "detail": _text(ev.get("detail")), "ref": _text(ev.get("ref"), 60)}
    if kind in ("task_start", "task_progress", "task_end", "task_hold", "approval_request",
                "approval_resolve") and not out["task"]:
        raise Rejected("task 없음")
    if kind in ("approval_request", "approval_resolve") and not out["ref"]:
        raise Rejected("승인 id(ref) 없음")
    if kind == "task_end":
        res = ev.get("result", "ok")
        if res not in ("ok", "fail", "cancelled"):
            raise Rejected("result 값")
        out["result"] = res
    if kind == "approval_resolve":
        dec = ev.get("decision")
        if dec not in ("approved", "rejected", "expired"):
            raise Rejected("decision 값")
        out["decision"] = dec
    if kind == "task_progress":
        pct = ev.get("pct", 0)
        if type(pct) is not int or not 0 <= pct <= 100:
            raise Rejected("pct 는 0~100 정수")
        out["pct"] = pct
    if kind == "approval_request":
        exp = ev.get("expires", 0)
        if type(exp) is not int or exp < 0:
            raise Rejected("expires")
        out["expires"] = exp
    return out


def _order(ev):
    return (ev["at"], ev["src"], ev["seq"])


def fold_tasks(events):
    """사건 모음 → 부서·일감별 기본 상태 (시간 영향 전). 순서·중복과 무관한 순수 함수."""
    tasks, faults = {}, {}
    for ev in sorted(events, key=_order):
        k, key = ev["kind"], (ev["unit"], ev["task"])
        if k == "heartbeat":
            continue
        if k == "fault":
            faults[(ev["unit"], ev["ref"] or ev["detail"])] = ev
            continue
        if k == "fault_clear":
            faults.pop((ev["unit"], ev["ref"] or ev["detail"]), None)
            continue
        t = tasks.get(key)
        if k == "task_start" or t is None:
            t = tasks[key] = {"unit": ev["unit"], "task": ev["task"], "actor": ev["actor"], "src": ev["src"],
                              "state": "RUNNING", "pct": 0, "started": ev["at"], "last": ev["at"],
                              "ended": 0, "detail": "", "pending": {}}
        t["last"] = max(t["last"], ev["at"])
        t["src"] = ev["src"]
        if ev["actor"]:
            t["actor"] = ev["actor"]
        if k == "task_progress" and t["state"] == "RUNNING":
            t["pct"] = ev["pct"]
            t["detail"] = ev["detail"]
        elif k == "task_hold" and t["state"] not in ("PASS", "FAIL", "NOT_RUN"):
            t["state"], t["detail"] = "HOLD", ev["detail"]
        elif k == "approval_request" and t["state"] not in ("PASS", "FAIL", "NOT_RUN"):
            t["pending"][ev["ref"]] = ev["expires"]
            t["state"], t["detail"] = "APPROVAL_REQUIRED", ev["detail"]
        elif k == "approval_resolve":
            t["pending"].pop(ev["ref"], None)
            if t["state"] in ("PASS", "FAIL", "NOT_RUN"):
                pass
            elif ev["decision"] == "approved":
                t["state"] = "APPROVAL_REQUIRED" if t["pending"] else "RUNNING"
            else:
                t["state"], t["detail"] = "HOLD", "승인 " + ("거절" if ev["decision"] == "rejected" else "만료")
        elif k == "task_end":
            t["pending"].clear()
            t["state"] = {"ok": "PASS", "fail": "FAIL", "cancelled": "NOT_RUN"}[ev["result"]]
            t["ended"], t["detail"] = ev["at"], ev["detail"]
    return tasks, faults


class LiveState:
    """사건 쌓기 + 보이는 상태 만들기. 스레드 안전 (잠금 안에서 계산만, 네트워크·파일 없음)."""

    def __init__(self, units=(), task_ttl=TASK_TTL_MS, src_ttl=SRC_TTL_MS):
        self.units = tuple(units)
        self.task_ttl, self.src_ttl = task_ttl, src_ttl
        self.epoch = secrets.token_hex(4)   # 서버가 다시 켜지면 바뀜 → 화면이 처음부터 다시 받음
        self.rev = 0
        self._lock = threading.Lock()
        self._seen = {}                     # (src, seq) → 사건
        self._heart = {}                    # src → 마지막으로 본 시각(출처 시계)
        self._max = {}                      # src → 가장 큰 seq

    # ---- 받기 ----
    def ingest(self, ev):
        """새로 반영되면 True, 이미 있던 사건이면 False. 잘못된 사건은 Rejected."""
        ev = clean(ev)
        with self._lock:
            key = (ev["src"], ev["seq"])
            if key in self._seen:
                return False
            if len(self._seen) >= MAX_EVENTS:
                raise Rejected("사건 상한")
            self._seen[key] = ev
            self._max[ev["src"]] = max(self._max.get(ev["src"], -1), ev["seq"])
            self._heart[ev["src"]] = max(self._heart.get(ev["src"], 0), ev["at"])
            self.rev += 1
            return True

    def missing(self):
        """출처별로 빠진 순번 (0부터 연속이어야 함). 되메우기 대상."""
        with self._lock:
            out = {}
            for src, hi in self._max.items():
                have = {s for (x, s) in self._seen if x == src}
                gap = [s for s in range(hi + 1) if s not in have]
                if gap:
                    out[src] = gap
            return out

    # ---- 보이기 ----
    def view(self, now):
        """now(ms, 보는 쪽 기준 시계) 시점의 화면용 상태. 같은 사건·같은 now 면 항상 같은 결과."""
        with self._lock:
            events = list(self._seen.values())
            heart, hi, rev = dict(self._heart), dict(self._max), self.rev
            have = {}
            for (s, q) in self._seen:
                have.setdefault(s, set()).add(q)
        tasks, faults = fold_tasks(events)
        srcs = {}
        for s in sorted(hi):
            gap = [q for q in range(hi[s] + 1) if q not in have[s]]
            age = now - heart[s]
            srcs[s] = {"src": s, "state": "LIVE" if age <= self.src_ttl else "LOST",
                       "age_ms": max(age, 0), "missing": len(gap)}
        rows = []
        for t in tasks.values():
            st, why = t["state"], t["detail"]
            s = srcs.get(t["src"], {})
            if st == "APPROVAL_REQUIRED" and t["pending"] and all(0 < e <= now for e in t["pending"].values()):
                st, why = "HOLD", "승인 기한 지남"
            if st == "RUNNING":
                last = max(t["last"], heart.get(t["src"], 0))
                if s.get("state") == "LOST":
                    st, why = "UNKNOWN", "출처 연결 끊김"
                elif now - last > self.task_ttl:
                    st, why = "UNKNOWN", "신호 없음"
            rows.append({"unit": t["unit"], "task": t["task"], "actor": t["actor"], "src": t["src"],
                         "state": st, "pct": t["pct"] if st == "RUNNING" else (100 if st == "PASS" else t["pct"]),
                         "detail": why, "started": t["started"], "last": t["last"]})
        rows.sort(key=lambda r: (r["unit"], r["task"]))
        by_unit = {}
        for r in rows:
            by_unit.setdefault(r["unit"], []).append(r)
        names = list(self.units) + sorted(u for u in {r["unit"] for r in rows} | {u for u, _ in faults} if u not in self.units)
        units = []
        for u in names:
            mine = by_unit.get(u, [])
            fl = sorted(f["detail"] or f["ref"] for (fu, _), f in faults.items() if fu == u)
            sts = [r["state"] for r in mine] + (["FAIL"] if fl else [])
            top = next((p for p in PRIORITY if p in sts), "NOT_RUN")
            lost = any(srcs.get(r["src"], {}).get("state") == "LOST" for r in mine)
            if lost and top in ("PASS", "NOT_RUN", "RUNNING"):
                top = "UNKNOWN"      # 자료가 끊긴 부서를 '정상·완료'로 두지 않는다 (보고 있던 마지막 값일 뿐)
            units.append({"unit": u, "state": top, "tasks": len(mine), "faults": fl, "stale": lost,
                          "counts": {p: sts.count(p) for p in PRIORITY if p in sts}})
        approvals = [r for r in rows if r["state"] == "APPROVAL_REQUIRED"]
        return {"epoch": self.epoch, "rev": rev, "now": now, "units": units, "tasks": rows,
                "sources": list(srcs.values()), "approvals": len(approvals),
                "missing": sum(s["missing"] for s in srcs.values())}


def digest(view):
    """화면에 실제로 보이는 값만의 지문. now·age 처럼 시간만 바뀌는 칸은 뺀다 (보내는 쪽·받는 쪽이 같은 식으로 계산)."""
    core = {"units": [[u["unit"], u["state"], u["tasks"], u["stale"], u["faults"]] for u in view["units"]],
            "tasks": [[t["unit"], t["task"], t["actor"], t["state"], t["pct"], t["detail"]] for t in view["tasks"]],
            "sources": [[s["src"], s["state"], s["missing"]] for s in view["sources"]]}
    return hashlib.sha256(json.dumps(core, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                          .encode("utf-8")).hexdigest()[:16]
