"""사실(Fact) 한 줄 모양과 기존 산출물 → 사실 어댑터. 어댑터는 이미 읽은 데이터(dict·문자열)만 받는다(파일·네트워크 접근 없음).

Fact: {metric, subject, period, value, unit, source, at, kind, ref}.  value=None 은 모름(UNKNOWN) — 0 이 아니다.
subject: 부서 id(명부) 또는 'hq'. 저장소 이름은 어댑터가 repo_to_unit 지도로 부서 id 로 바꾼다.
"""
import calendar
import json
import re
import sys
import time
from pathlib import Path

from . import catalog

UNKNOWN = None
FACT_KEYS = ("metric", "subject", "period", "value", "unit", "source", "at", "kind", "ref")


def fact(metric, subject, period, value, source, at=None, ref="", kind=None, unit=None):
    m = catalog.METRICS.get(metric)
    if m is None:
        raise ValueError("unknown metric %r" % metric)
    if isinstance(value, bool):
        pass
    elif value is not None and (not isinstance(value, (int, float)) or value != value or value in (float("inf"), float("-inf"))):
        raise ValueError("value must be a finite number, bool or None")
    return {"metric": metric, "subject": subject, "period": period, "value": value, "unit": unit or m["unit"],
            "source": source, "at": at, "kind": kind or m["kind"], "ref": ref}


def epoch(iso):
    """'2026-12-15T13:00:00Z'/'...T13:00Z' → 초. 못 읽으면 None."""
    if not isinstance(iso, str):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%MZ"):
        try:
            return calendar.timegm(time.strptime(iso, fmt))
        except ValueError:
            pass
    return None


def repo_to_unit(units):
    """명부 부서 목록(registry.repos 가 쓰는 모양: unit 마다 repos[{name}]) → {저장소: 부서 id}. 같은 저장소가 둘이면 거부."""
    out = {}
    for u in units:
        for r in u.get("repos") or []:
            name = r["name"] if isinstance(r, dict) else r
            if name in out and out[name] != u["id"]:
                raise ValueError("repo %s in two units" % name)
            out[name] = u["id"]
    return out


def _unit(repo, r2u):
    return r2u.get(repo, "?" + repo)  # 명부에 없는 저장소는 '?이름' → 통합 검사가 UNKNOWN_SUBJECT 로 잡음


def from_cost_rollup(d, r2u, source="cost_rollup"):
    """cost_rollup.json → 월 비용(확인된 줄)·모름 줄 수 (부서 단위로 합침)."""
    at = epoch(d.get("generated_at"))
    month = d.get("month")
    usd, unk = {}, {}
    for x in d.get("by_repo") or []:
        u = _unit(x["repo"], r2u)
        usd[u] = round(usd.get(u, 0) + x["usd"], 4)
    ub = d.get("unknown_by_repo") or {}
    # 롤업은 '모름 줄이 있는 저장소만' 적는다 → 비용이 있는 저장소가 거기 없으면 모름 0 으로 읽는다(권위가 0 이라고 말한 것).
    for repo in [x["repo"] for x in d.get("by_repo") or []] + [r for r in ub if r not in {x["repo"] for x in d.get("by_repo") or []}]:
        n = ub.get(repo, 0)
        n = n["unknown_records"] if isinstance(n, dict) else n
        u = _unit(repo, r2u)
        unk[u] = unk.get(u, 0) + n
    out = [fact("cost_usd", u, month, v, source, at, ref="by_repo") for u, v in sorted(usd.items())]
    out += [fact("cost_unknown_records", u, month, v, source, at, ref="unknown_by_repo") for u, v in sorted(unk.items())]
    return out


def from_build_costs(rows, r2u, month, at=None, source="dashboard_build"):
    """dashboard/build.costs() 행({month, repo, cost_usd, records, unknown_records}) → 같은 지표의 사본 사실."""
    usd, unk = {}, {}
    for r in rows:
        if r.get("month") != month:
            continue
        u = _unit(r["repo"], r2u)
        usd[u] = round(usd.get(u, 0) + r["cost_usd"], 4)
        unk[u] = unk.get(u, 0) + r.get("unknown_records", 0)
    out = [fact("cost_usd", u, month, v, source, at, ref="costs()") for u, v in sorted(usd.items())]
    out += [fact("cost_unknown_records", u, month, v, source, at, ref="costs()") for u, v in sorted(unk.items()) if v or u in usd]
    return out


def from_console(entries, at_field="at"):
    """cost_rollup.json 의 console.entries(또는 console_manual.jsonl 줄) → 가장 최근 Console 지출. 유도값은 kind=derived."""
    best = None
    for e in entries:
        t = epoch(e.get(at_field))
        if t is not None and (best is None or t > best[0]) and e.get("spend_usd") is not None:
            best = (t, e)
    if best is None:
        return [fact("console_spend_usd", "hq", None, UNKNOWN, "console_manual")]
    t, e = best
    return [fact("console_spend_usd", "hq", e["month"], e["spend_usd"], "console_manual", t, ref=e.get("date", ""),
                 kind="derived" if e.get("spend_basis") == "derived" else "measured")]


def from_actions_usage(d, r2u):
    if isinstance(d, list):  # usage.py 는 월별 목록을 쓴다: 가장 최근 월(month 가장 큰 것)만
        d = max((x for x in d if isinstance(x, dict) and x.get("month")), key=lambda x: x["month"], default={})
    out, used, times = [], {}, []
    for x in d.get("by_repo") or []:
        u = _unit(x["repo"], r2u)
        used[u] = used.get(u, 0) + x["minutes"]
        try:  # 'YYYY-MM-DD HH:MM' (KST) → UTC 초. 읽을 수 없으면 0(아주 오래됨 → STALE, 모름이 현재로 둔갑하지 않게)
            times.append(calendar.timegm(time.strptime(x.get("measured_kst"), "%Y-%m-%d %H:%M")) - 9 * 3600)
        except (TypeError, ValueError):
            times.append(0)
    at = min(times) if times else None  # 가장 오래된 측정 시각(보수적)
    return [fact("actions_minutes", u, d.get("month"), v, "actions_usage", at, ref="by_repo") for u, v in sorted(used.items())]


def from_work_ledger(text, now_epoch):
    """작업 기록판 jsonl → 승인 대기·실패 건수·사슬 정상 여부. 참조(ref)마다 마지막 줄의 상태로 센다."""
    d = Path(__file__).resolve().parent.parent / "dashboard"
    if str(d) not in sys.path:
        sys.path.insert(0, str(d))
    import ledger  # noqa: E402  (기존 검증기를 그대로 쓴다: 사슬·해시 규칙을 다시 만들지 않음)
    rows = ledger._parse(text)
    ok, n, last, bad = ledger._verify_rows(rows) if rows else (True, 0, "", 0)
    at = epoch(rows[-1].get("at")) if rows and "_bad" not in rows[-1] else None
    out = [fact("work_chain_ok", "hq", None, bool(ok), "work_ledger", at, ref="seq=%d" % n if ok else "broken@%d" % bad)]
    if not ok:  # 사슬이 깨졌으면 숫자를 믿지 않고 모름으로 둔다
        return out + [fact("approvals_pending", "hq", None, UNKNOWN, "work_ledger", at),
                      fact("work_failed", "hq", None, UNKNOWN, "work_ledger", at)]
    state = {}
    for r in rows:
        state[(r.get("kind"), r.get("ref"))] = r.get("state")
    pending = sum(1 for s in state.values() if s == "AWAITING_APPROVAL")
    failed = sum(1 for s in state.values() if s == "FAILED")
    return out + [fact("approvals_pending", "hq", None, pending, "work_ledger", at),
                  fact("work_failed", "hq", None, failed, "work_ledger", at)]


def from_approval_list(items, at=None):
    """승인 목록 읽기 모델(예: dashboard/approval_queue 결과)의 '대기' 개수 — 작업 기록판의 사본."""
    n = sum(1 for i in items if i.get("state") in ("pending", "AWAITING_APPROVAL", "대기"))
    return [fact("approvals_pending", "hq", None, n, "approval_list", at, ref="items=%d" % len(items))]


def from_ci_results(prs, r2u, at=None):
    """[{repo, number, ci: 'success'|'failure'|'none'|'pending'}] → 부서별 통과·실패 개수. pending·none 은 어느 쪽에도 안 센다."""
    ok, bad, seen = {}, {}, set()
    for p in prs:
        u = _unit(p["repo"], r2u)
        seen.add(u)
        if p.get("ci") == "success":
            ok[u] = ok.get(u, 0) + 1
        elif p.get("ci") == "failure":
            bad[u] = bad.get(u, 0) + 1
    return [fact("verification_pass", u, None, ok.get(u, 0), "ci_results", at) for u in sorted(seen)] + \
           [fact("verification_fail", u, None, bad.get(u, 0), "ci_results", at) for u in sorted(seen)]


def from_stages(d, at=None):
    done = sum(1 for s in d.get("stages") or [] if s.get("state") == "done")
    return [fact("stages_done", "hq", None, done, "stages_json", at, ref="stages=%d" % len(d.get("stages") or []))]


_ROADMAP_DONE = re.compile(r"^\s*-\s*\[x\]", re.I | re.M)


def from_roadmap_md(text, at=None):
    """로드맵 글의 '- [x]' 개수. 단계 수와 다른 단위(항목)라 stages_json 과 같을 수 없음 → 단위 불일치는 대조 대상이 아님을 ref 로 표시."""
    return [fact("stages_done", "hq", None, len(_ROADMAP_DONE.findall(text)), "roadmap_md", at, ref="items(not stages)")]


_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d) KST \| ([a-z0-9][a-z0-9.-]*) \|")


def from_status_logs(logs, now_epoch):
    """{부서 id: 로그 글} → 마지막 한 줄 보고 경과(초). 줄이 없으면 모름."""
    out = []
    for uid, text in sorted(logs.items()):
        best = None
        for line in text.splitlines():
            m = _LINE.match(line)
            if m:
                t = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%d %H:%M")) - 9 * 3600
                best = t if best is None or t > best else best
        out.append(fact("last_report_age_s", uid, None, None if best is None else max(0, now_epoch - best), "status_log", best))
    return out


def from_flow_report(rep):
    """통합 계약 flow/v1 보고(Report) → 흐름 단위 사실. 비용은 비용 원장의 사본이 아니라 '이 흐름이 예약·집행한 추정' 이라
    cost_usd(월 장부)에 섞지 않고 flow_cost_usd 로 따로 둔다(이중 계산 방지)."""
    if not isinstance(rep, dict) or rep.get("schema") != "flow/v1":
        raise ValueError("not a flow/v1 report")
    oid = rep.get("order_id")
    if not isinstance(oid, str) or not oid:
        raise ValueError("order_id required")
    c = rep.get("counts") or {}
    cost = rep.get("cost_micro")
    return [fact("flow_failed", "hq", oid, int(c.get("FAILED", 0)) + int(c.get("BLOCKED", 0)), "flow_report", ref=oid),
            fact("flow_cost_usd", "hq", oid, None if cost is None else cost / 1_000_000, "flow_report", ref=oid),
            fact("flow_audit_ok", "hq", oid, bool(rep.get("audit_ok")), "flow_report", ref=oid)]
