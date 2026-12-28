"""C3 종료 관문(G-P5-BLAME·G-P5-BACKOFF) 통제 주입 훈련 + 사실 파일 추출기 (Claude, 2026-12-28, 격리 준비본).

훈련 = 임시 큐 하나에서 실제 hq_core Hub(귀책·회로·감사 코드 그대로)로 작업을 일부러 실패/성공시킨다.
추출기 = 그 큐의 unit_outcomes·audit 를 읽기 전용으로 읽어 tools/c3_exit_proof.py 가 받는 사실 파일 행으로 옮긴다.
이 도구는 값을 지어내지 않는다: 모든 칸은 Hub DB 에서 나온 것이고, 훈련 결과는 항상 source=controlled_injection 으로만 쓴다
(자연 증거로 위장 불가). 그림자 실행기(c3_runner)·운영 큐·정책 파일은 건드리지 않는다. EVIDENCE 는 side 정의가 정해지기 전이라 여기 없음.

  python tools/c3_exit_drill.py blame   --dir D        (같은 D 로 이틀에 걸쳐 2번 실행 가능: 날마다 건강 증명 1 + 실패 2)
  python tools/c3_exit_drill.py backoff --dir D        (실시간 약 10분: 쿨다운 60·120·240·480초를 실제로 기다림)
  python tools/c3_exit_drill.py extract --dir D --kind blame|backoff --env-fingerprint FP --injection-ref ID --out FILE
실제 시계로 돌리는 건 서버 임시 폴더에서만(승인·주입 승인 줄 전제). 이 파일 자체는 서버에서 아무것도 설치하지 않는다.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CONTRACT = "hq.c3.exit.facts.v2"
OWNER, AI, MEDIA, EXEC = "drill-owner", "drill-sec", "drill-media", "drill-exec"
PERIOD = "2026-12"
TASK = {"kind": "summarize", "difficulty": 1, "risk": 1, "quality": 3, "sensitivity": 0}


class RealTime:
    """실제 시계: 훈련을 서버에서 실시간으로 돌릴 때."""
    @staticmethod
    def wall():
        return time.time_ns() // 1_000_000

    @staticmethod
    def mono():
        return time.monotonic_ns() // 1_000_000

    @staticmethod
    def sleep(ms, beat):
        end = time.monotonic() + ms / 1000.0
        while time.monotonic() < end:
            time.sleep(min(5.0, max(0.0, end - time.monotonic())))
            beat()


class FakeTime:
    """시간 가속(시험 전용 — 결과는 '가속 시험'이지 실제 경과 증거가 아님)."""
    def __init__(self, wall=1_796_000_000_000, mono=1_000):
        self.w, self.m = wall, mono

    def wall(self):
        return self.w

    def mono(self):
        return self.m

    def sleep(self, ms, beat):
        while ms > 0:
            step = min(ms, 5_000)
            self.w += step
            self.m += step
            beat()
            ms -= step


class Drill:
    def __init__(self, path, timebase=None, key_file=True):
        from hq_core.connect import Hub
        self.t = timebase or RealTime()
        self.dir = Path(path)
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.dir / "queue").mkdir(exist_ok=True, mode=0o700)
        kf = self.dir / "drill-keys.json"          # 임시 큐 전용 키(운영 키 아님). 0600
        if kf.exists():
            self.keys = {k: bytes.fromhex(v) for k, v in json.loads(kf.read_text()).items()}
        else:
            self.keys = {k: os.urandom(32) for k in (OWNER, AI, MEDIA, EXEC)}
            fd = os.open(str(kf), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(json.dumps({k: v.hex() for k, v in self.keys.items()}))
        self.q = Hub(self.dir / "queue", keys=self.keys, owner=OWNER, clock=self.t.wall, monotonic=self.t.mono,
                     boot=(lambda: "drill") if isinstance(self.t, FakeTime) else None)   # 실제 시계는 실제 부팅 ID(재부팅 감지 유지)
        self._n = int(time.time() * 1000)
        if not self.q.db.execute("SELECT count(*) FROM principals").fetchone()[0]:
            self._setup()
        self.w = self._worker()

    def close(self):
        self.q.close()

    def _nonce(self):
        self._n += 1
        return "dn%d" % self._n

    def admin(self, op, signer=OWNER, **args):
        from hq_core.policy import sign
        n = self._nonce()
        return self.q.admin(signer, op, args, n, sign(self.keys[signer], op, args, n, self.q.instance))

    def _worker(self):
        from hq_core.policy import sign
        n, args = self._nonce(), {"label": "drill", "capacity": 8}
        return self.q.register_worker(EXEC, "drill", 8, n, sign(self.keys[EXEC], "worker", args, n, self.q.instance))

    def _setup(self):
        from hq_core.connect import links_digest, plan_links
        self.q.bootstrap(OWNER, "hq")
        for who, unit, kind in ((AI, "securities", "ai"), (MEDIA, "media", "ai")):
            self.admin("principal", id=who, kind=kind, unit=unit)
            self.admin("grant", principal=who, unit=unit, action="research", max_cost=10_000)
            self.admin("data_floor", unit=unit, action="research", sensitivity=0, risk=1)
            self.admin("budget", unit=unit, period=PERIOD, cap=100_000)
        self.admin("principal", id=EXEC, kind="service", unit="hq")
        self.admin("policy", approval_actions=["trade"], auto_limit=100)
        self.admin("budget", unit="_all", period=PERIOD, cap=1_000_000)
        self.admin("task_kind", kind="summarize", capabilities=["text"], deterministic_ok=False, base_calls=2)
        self.admin("resource", id="sub", kind="subscription", provider="anthropic", model="sub", capabilities=["text", "arith"],
                   quality=3, max_risk=2, data_max=1, cost_per_call=0, window_ms=60_000, calls_per_window=100,
                   needs_approval=False, approved=True)               # 비용 0 자원 하나뿐(유료 자원 없음)
        self.admin("bind", principal=EXEC, resource="sub", bound=True)
        plan = plan_links([{"id": "securities", "status": "active"}, {"id": "media", "status": "active"}], self.q.links())
        self.admin("link_plan", plan=plan, registry_version="drill-1", base=links_digest(self.q.links()))

    def beat(self):
        self.q.heartbeat(self.w)

    def wait(self, ms):
        self.t.sleep(ms, self.beat)

    def run_job(self, unit, key, action, size=1, limit=1_000):
        from hq_core.policy import sign
        from hq_core.router import Router
        who = AI if unit == "securities" else MEDIA
        n = self._nonce()
        payload = {"value": 10 ** size - 1}   # 입력 크기 = 자릿수(합성 정수만 받음)
        args = Router.route_args(key, payload, unit, "research", TASK, limit, True)
        job, _ = self.q.request_model(key, payload, requester=who, unit=unit, action="research", task=TASK, max_cost=limit,
                                      nonce=n, signature=sign(self.keys[who], "route", args, n, self.q.instance), allow_paid=True)
        c = self.q.claim(self.w)
        if c is None:
            raise RuntimeError("작업을 받지 못함(%s): 회로가 열려 있거나 정지" % key)
        if action == "complete":
            self.q.act(c, "complete", 1, cost=0, calls=2)
        else:
            self.q.act(c, "fail", None, cost=0)
        self.wait(1_100)       # 기록 시각은 초 단위라 '원본이 사용보다 먼저' 판정이 서려면 작업 사이 1초 이상(실제 시계도 같음)
        return job

    # ---- scenarios ----
    def evidence_bundle(self, tag, size, limit, pairs=5):
        """한 묶음(같은 업무 종류·자원·실행기·입력 크기·제한)에서 '다른 부서(side)의 성공'을 두고 media 가 실패하는 쌍을 만든다.
        media 연속 실패 3번이면 격리되므로 실패마다 media 성공 1번을 끼운다(실제 운영에서도 일어나는 모양)."""
        for i in range(pairs):
            self.run_job("securities", "e%s-s%d" % (tag, i), "complete", size, limit)
            self.run_job("media", "e%s-f%d" % (tag, i), "fail", size, limit)
            self.run_job("media", "e%s-m%d" % (tag, i), "complete", size, limit)   # 연속 실패 격리(3회) 방지

    def evidence_day(self, day, pairs=5):
        self.evidence_bundle(day + "a", 1, 1_000, pairs)
        self.evidence_bundle(day + "b", 3, 2_000, pairs)
        return self.q.blame_summary()

    def blame_day(self, day):
        """하루치: 다른 부서(securities)가 같은 자원·실행기에서 성공(건강 증명) + media 실패 2건(격리 한도 3 미만)."""
        self.run_job("securities", "d%s-healthy" % day, "complete")
        for i in range(2):
            self.run_job("media", "d%s-f%d" % (day, i), "fail")
        self.run_job("media", "d%s-ok" % day, "complete")      # 연속 실패 3번이면 부서 격리 → 다음 날 이어 하려면 성공으로 끊음
        return self.q.blame_summary()

    def backoff(self, reopens=4):
        """media 의 실패로 sub 회로를 열고, 쿨다운이 끝날 때마다 시험 요청을 일부러 실패시켜 다시 열기(쿨다운 60·120·240·480초)."""
        for i in range(3):
            self.run_job("media", "b-m%d" % i, "fail")
        for i in range(reopens - 1):
            until = self.q.db.execute("SELECT open_until FROM resource_health WHERE resource='sub'").fetchone()[0]
            self.wait(max(0, until - self.t.wall()) + 1_000)
            self.run_job("securities" if i % 2 else "media", "b-p%d" % i, "fail")
        return self.q.circuit_alerts()


# ---------------- extractor (read only) ----------------
def blame_rows(db):
    rows = []
    quarantine = {(r["at"], json.loads(r["detail"])["unit"]): r["id"] for r in db.execute(
        "SELECT id,at,detail FROM audit WHERE op='link'") if json.loads(r["detail"]).get("state") == "quarantined"}
    for o in db.execute("SELECT * FROM unit_outcomes ORDER BY id"):
        row = {"id": "o%d" % o["id"], "outcome_id": o["id"], "at_ms": o["at"], "unit": o["unit"], "resource": o["resource"],
               "worker": str(o["worker"]), "ok": bool(o["ok"])}
        if not o["ok"]:
            st = db.execute("SELECT state FROM jobs WHERE id=?", (o["job"],)).fetchone()
            a = db.execute("SELECT id FROM audit WHERE op='blame' AND job=? ORDER BY id DESC", (o["job"],)).fetchone()
            qa = quarantine.get((o["at"], o["unit"]))
            row.update(blame=o["blame"], state=st[0] if st and st[0] in ("failed", "retry_wait", "blocked") else "failed",
                       reason="failed", worker_lost=False, hq_refused=False,
                       blame_audit_id=a["id"] if a else None, isolated_dept=qa is not None, quarantine_audit_id=qa,
                       refused_audit_ids=[], kill_audit_id=None)
        rows.append(row)
    return rows


def backoff_rows(db):
    rows, count = [], {}
    esc = [(r["id"], json.loads(r["detail"])["resource"]) for r in db.execute("SELECT id,detail FROM audit WHERE op='circuit_escalate' ORDER BY id")]
    prev = {}
    for a in db.execute("SELECT id,at,detail FROM audit WHERE op='circuit' ORDER BY id"):
        d = json.loads(a["detail"])
        res = d["resource"]
        count[res] = count.get(res, 0) + 1
        e = next((i for i, r in reversed(esc) if r == res and prev.get(res, 0) < i < a["id"]), None)
        rows.append({"reopen": count[res], "resource": res, "at_ms": a["at"], "until_ms": d["until"],
                     "cooldown_s": (d["until"] - a["at"]) // 1000, "audit_id": a["id"], "escalate_audit_id": e})
        prev[res] = a["id"]
    return rows


# 훈련 큐의 부서 이름 → 기준선 evidence_sides 의 정식 부서 id (c3_exit_proof 는 허용 id 밖 side 를 FAIL 처리)
DEFAULT_SIDE_MAP = {"securities": "securities", "media": "pta"}


def evidence_rows(db, side_map=None):
    """모든 결과를 한 행씩: 묶음(kind·model·runner·size·limit)은 큐의 route·작업 입력·한도에서, side 는 unit→side 설정(기본 unit 이름),
    audit_id 는 그 작업의 감사 줄. 실패한 UNIT/TASK 귀책 행만 같은 묶음·다른 side 의 가장 가까운 앞선 성공을 evidence_from 으로 인용."""
    import datetime
    side_map = DEFAULT_SIDE_MAP if side_map is None else side_map
    rows, ok_by_bundle = [], {}
    for o in db.execute("SELECT * FROM unit_outcomes ORDER BY id"):
        rt = db.execute("SELECT task,max_cost FROM routes WHERE job=?", (o["job"],)).fetchone()
        jb = db.execute("SELECT payload FROM jobs WHERE id=?", (o["job"],)).fetchone()
        model = db.execute("SELECT model FROM resources WHERE id=?", (o["resource"],)).fetchone()
        if rt is None or jb is None or model is None:
            continue
        size = len(jb[0].encode("utf-8"))
        bundle = (json.loads(rt["task"])["kind"], model[0], "exec", size, int(rt["max_cost"]))
        op = "settle" if o["ok"] else "blame"
        a = db.execute("SELECT id,hash FROM audit WHERE op=? AND job=? ORDER BY id DESC", (op, o["job"])).fetchone()
        if a is None:
            continue
        side = side_map.get(o["unit"], o["unit"])
        row = {"id": "e%d" % o["id"], "at": datetime.datetime.fromtimestamp(o["at"] / 1000, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "kind": bundle[0], "model": bundle[1], "runner": bundle[2], "size": bundle[3], "limit": bundle[4],
               "ok": bool(o["ok"]), "side": side, "audit_id": a["id"],
               "audit_subject": side, "audit_sha256": _sha64(a["hash"])}
        if not o["ok"] and o["blame"] in ("UNIT", "TASK"):
            src = next((r for r in reversed(ok_by_bundle.get(bundle, [])) if r["side"] != side), None)
            if src is not None:
                row["evidence_from"] = src["id"]
        if o["ok"]:
            ok_by_bundle.setdefault(bundle, []).append(row)
        rows.append(row)
    used = {r["evidence_from"] for r in rows if r.get("evidence_from")}
    return _one_source_each(rows)


def _sha64(h):
    """감사 줄의 원본 해시(Hub 가 줄마다 남긴 hash). 64자 소문자 hex 가 아니면 그 줄의 sha256 으로 정규화하지 않고 그대로 FAIL 하게 둔다."""
    return h


def _one_source_each(rows):
    """원본 1건 = 증거 1건: 같은 성공을 두 번 인용하지 않게, 뒤에 오는 중복 인용은 인용 없는 일반 행으로 둔다(숨기지 않고 행은 남김)."""
    seen = set()
    for r in rows:
        src = r.get("evidence_from")
        if src is not None:
            if src in seen:
                r.pop("evidence_from")
            else:
                seen.add(src)
    return rows


def facts(kind, rows, env_fingerprint, injection_ref):
    return {"contract": CONTRACT, "kind": "c3_" + kind, "env_fingerprint": env_fingerprint, "rows": rows,
            "source": "controlled_injection", "injection_ref": injection_ref}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="c3_exit_drill")
    ap.add_argument("cmd", choices=("blame", "backoff", "evidence", "extract"))
    ap.add_argument("--dir", required=True)
    ap.add_argument("--day", default=time.strftime("%Y%m%d", time.gmtime()))
    ap.add_argument("--kind", choices=("blame", "backoff", "evidence"))
    ap.add_argument("--env-fingerprint")
    ap.add_argument("--injection-ref")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    d = Drill(a.dir)
    try:
        if a.cmd == "blame":
            print(json.dumps(d.blame_day(a.day), ensure_ascii=False))
        elif a.cmd == "evidence":
            print(json.dumps(d.evidence_day(a.day), ensure_ascii=False))
        elif a.cmd == "backoff":
            print(json.dumps(d.backoff(), ensure_ascii=False))
        else:
            if not (a.kind and a.env_fingerprint and a.injection_ref and a.out):
                raise SystemExit("extract 는 --kind --env-fingerprint --injection-ref --out 모두 필요")
            rows = {"blame": blame_rows, "backoff": backoff_rows, "evidence": evidence_rows}[a.kind](d.q.db)
            Path(a.out).write_text(json.dumps(facts(a.kind, rows, a.env_fingerprint, a.injection_ref), ensure_ascii=False, indent=1),
                                   encoding="utf-8")
            print("사실 파일 %d행: %s" % (len(rows), a.out))
    finally:
        d.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
