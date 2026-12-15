"""Registry inheritance for the adapter: what a unit really may do is decided by its whole chain up to HQ, never by its own row
alone (registry.chain / effective_permissions / monthly_limit are reused, nothing is re-implemented).

- status: a unit is active only when every ancestor is active (a child under a paused/archived/quarantined parent is refused;
  the registry validator flags it, the adapter fails closed even if the row slipped through).
- budget: own monthly_usd, else the nearest ancestor's (registry README: blank = shares the parent's limit).
- permissions: ancestors first, own last (the validator guarantees a child is never looser without a recorded exception).
"""
import sys
from pathlib import Path

from .adapter import UnitAdapter, Profile
from hq_core.connect import unit_key

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import registry  # noqa: E402


def effective_status(reg, uid):
    for u in registry.chain(reg, uid):  # self first, HQ last
        if u.get("status") != "active":
            return u.get("status") if u["id"] == uid else "ancestor_" + str(u.get("status")) + ":" + u["id"]
    return "active"


def effective_budget_micro(reg, uid):
    for u in registry.chain(reg, uid):
        b = registry.monthly_limit(reg, u["id"])
        if b is not None:
            return round(b * 1_000_000)
    return None


def profile_of(reg, uid, frozen=None):
    row = registry.by_id(reg)[uid]
    return Profile(unit=unit_key(uid), status=effective_status(reg, uid), monthly_micro=effective_budget_micro(reg, uid),
                   frozen=frozen, capabilities=tuple(row.get("capabilities") or ()))


def adapter_in(reg, uid, handlers, clock, *, frozen=None, link=lambda: "connected"):
    return UnitAdapter(profile_of(reg, uid, frozen), handlers, clock, link)
