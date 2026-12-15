"""실제 산출물 폴더를 읽어 통합 보기를 JSON 으로 낸다 (읽기 전용). 수치는 공개 저장소에 올리지 않는다(비공개 보관함으로).

  python -m hq_unify.run <작업 폴더(형제 저장소들)> [--inbox 보관함] [--rollup cost_rollup.json] [--now 2026-12-15T13:00:00Z]
"""
import argparse
import json
import sys
import time
from pathlib import Path

from . import catalog, facts, integrity, view

HQ = Path(__file__).resolve().parent.parent


def load_registry():
    sys.path.insert(0, str(HQ / "dashboard"))
    import registry  # noqa: E402
    reg = registry.load()
    units = registry.units(reg)
    return reg, units


def collect(root, inbox, rollup_path=None, now_epoch=None, build_rows=None):
    reg, units = load_registry()
    now_epoch = now_epoch or int(time.time())
    r2u = {}
    import registry
    for r in registry.repos(reg):
        r2u[r["name"]] = r["unit"]
    fs, notes = [], []
    rp = Path(rollup_path) if rollup_path else Path(inbox) / "cost_rollup.json"
    if rp.exists():
        d = json.loads(rp.read_text(encoding="utf-8"))
        fs += facts.from_cost_rollup(d, r2u)
        fs += facts.from_console((d.get("console") or {}).get("entries") or [])
        if build_rows is not None:
            fs += facts.from_build_costs(build_rows, r2u, d.get("month"), facts.epoch(d.get("generated_at")))
    else:
        notes.append("cost_rollup.json missing")
    led = Path(inbox) / "ledger.jsonl"
    if led.exists():
        fs += facts.from_work_ledger(led.read_text(encoding="utf-8"), now_epoch)
    else:
        notes.append("ledger.jsonl missing")
    st = HQ / "registry" / "stages.json"
    if st.exists():
        fs += facts.from_stages(json.loads(st.read_text(encoding="utf-8")))
    au = HQ / "dashboard" / "data" / "actions_usage.json"
    if au.exists():
        fs += facts.from_actions_usage(json.loads(au.read_text(encoding="utf-8")), r2u)
    logs = {}
    sdir = Path(inbox) / "status"
    if sdir.exists():
        for p in sdir.glob("*.log"):
            logs[p.stem] = p.read_text(encoding="utf-8")
    fs += facts.from_status_logs(logs, now_epoch)
    return fs, units, notes


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--inbox", default=None)
    ap.add_argument("--rollup", default=None)
    ap.add_argument("--now", default=None)
    ap.add_argument("--live-build", action="store_true", help="dashboard/build.costs() 를 읽어 사본 대조 (저장소 ledger ref 필요)")
    a = ap.parse_args(argv)
    inbox = a.inbox or str(Path(a.root) / "ai-hq-inbox")
    now = facts.epoch(a.now) if a.now else int(time.time())
    rows = None
    if a.live_build:
        sys.path.insert(0, str(HQ / "dashboard"))
        import build  # noqa: E402  (dashboard/build.py — 기존 집계를 그대로 호출만)
        rows = build.costs()
    fs, units, notes = collect(a.root, inbox, a.rollup, now, rows)
    rec = integrity.reconcile(fs, now, {u["id"] for u in units})
    ur, extra = view.unit_view(rec, units)
    print(json.dumps({"notes": notes, "counts": rec["counts"], "duplicate_sources": rec["duplicate_sources"], "review": rec["review"],
                      "cost_total": view.total(rec, "cost_usd"), "ready": view.dashboard_ready(rec), "units": ur,
                      "unregistered": extra}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
