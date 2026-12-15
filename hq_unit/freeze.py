"""Which units are read-only now. Source: registry/freezes.json scope table below + explicit extras.
freezes.json has no unit list (scope is prose, never parsed), so the unit mapping is stated here, in code,
and checked by a test against the real registry. PTA's evaluation freeze is not in freezes.json (verified_by
unchecked: user chat), so it is passed as an extra."""
import json
from datetime import date

FREEZE_UNITS = {"securities-review-freeze": ("securities",), "momentum-hold": ("momentum",)}
EXTRA = {"pta": ("pta 평가 동결 (사용자 지시, 12-19 판정까지)", "2026-12-19")}


def frozen_map(reg_units, freezes, today, extra=EXTRA):
    """{registry unit id: reason} for every unit under a frozen root, while today < until (until None = open)."""
    parent = {u["id"]: u.get("parent") for u in reg_units}
    roots = {}
    for item in freezes["items"]:
        for root in FREEZE_UNITS.get(item["id"], ()):
            if item["until"] is None or today.isoformat() < item["until"]:
                roots[root] = item["id"]
    for root, (why, until) in extra.items():
        if today.isoformat() < until:
            roots[root] = why
    out = {}
    for uid in parent:
        cur, seen = uid, set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            if cur in roots:
                out[uid] = roots[cur]
                break
            cur = parent.get(cur)
    return out


def load_freezes(path):
    return json.load(open(path, encoding="utf-8"))
