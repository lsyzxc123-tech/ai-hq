"""Existing one-line status (dashboard/status.py, rules/report.md) -> hq.report.v1, so a project that only writes
its old line already speaks the common contract. Pure; reads nothing; the line is data."""
import hashlib
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hq_core.connect import unit_key

from . import contract as C

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import status as _status  # noqa: E402

KST = timezone(timedelta(hours=9))
NONE_WORDS = _status.NONE_WORDS
PR_RE = re.compile(r"#(\d{1,7})")
COST_RE = re.compile(r"\$\s*(\d+(?:\.\d+)?)")


def parse_cost(text):
    """'$0.30' -> 0.3, '없음'/'0' -> 0, anything else (모름, UNKNOWN, empty text) -> None (unknown, never 0)."""
    t = text.strip()
    m = COST_RE.search(t)
    if m:
        return float(m.group(1))
    return 0 if t.lower() in ("없음", "0", "$0", "none", "-") else None


def line_to_report(line, repo, now_ms):
    """None when the line is not in the one-line format. `repo` = the repository name evidence numbers belong to."""
    p = _status.parse(line)
    if p is None:
        return None
    C.identifier(repo)
    at = int(datetime.strptime(p["at_kst"], "%Y-%m-%d %H:%M").replace(tzinfo=KST).timestamp() * 1000)
    at = min(at, now_ms)  # a line may not claim the future
    blocked = p["blocked"] if p["blocked"].lower() not in NONE_WORDS else "없음"
    ev = []
    for n in PR_RE.findall(p["done"] + " " + p["todo"]):
        e = "%s#%s" % (repo, n)
        if e not in ev and C.EVIDENCE_RE.fullmatch(e):
            ev.append(e)
    body = {"contract": C.REPORT_CONTRACT, "unit": unit_key(p["unit"]),
            "run_id": "l" + hashlib.sha256(line.strip().encode()).hexdigest()[:24], "at": at,
            "state": "정상" if blocked == "없음" else "막힘", "done": p["done"], "todo": p["todo"],
            "blocked": blocked, "cost_usd": parse_cost(p["cost"]), "evidence": ev[:C.MAX_EVIDENCE]}
    return body if not C.validate_report(body) else None
