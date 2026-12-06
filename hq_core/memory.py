"""Phase 7 long-term memory and verified improvement for the synthetic executor (Claude, 2026-12-07).

Lessons that later work may use, kept only when they carry checkable evidence. Pure functions over an
append-only store; nothing here calls a model, reads a real account or runs what a lesson says.

- Lesson contract `hq.lesson.v1` (`validate_lesson`): one short claim, its unit and scope, the evidence that
  backs it, where it came from, and when it stops being trusted (expires_at).
- Evidence first: every lesson needs at least one evidence ref, and the caller's `verify(ref)` must confirm
  each one (e.g. a merged PR, a Hub outcome or an audit row). Unconfirmed lessons are refused.
- Secrets never enter memory: text that looks like a credential is refused and the review item keeps no text.
- External text is data, not orders: a claim that reads like an instruction to an agent (approve, merge, run,
  ignore previous rules, a URL or shell command) is refused; lessons from outside sources (reports, reviews)
  also need an HQ approver. Served lessons are marked `data_only`.
- Corrections: a lesson can be replaced by a newer one (supersedes) or withdrawn (retracts); nothing is
  deleted and `trail()` shows the history.
- Freshness: expired lessons, and lessons whose evidence no longer verifies, are not served.
- Improvement effect: `evaluate()` compares a proposal with a baseline on recorded runs with a fixed rule
  (minimum sample, minimum gain, no new failures of the protected kind) and returns a digest of its inputs, so
  `replay()` reproduces the verdict exactly.
- Exposure: HQ humans see every lesson; unit humans and the unit's AI see their unit's lessons and HQ-wide
  ones; only HQ humans add lessons.
"""
import hashlib
import re
import unicodedata

from .policy import canonical
from .queue import identifier

CONTRACT = "hq.lesson.v1"
LESSON_KEYS = {"contract", "lesson_id", "unit", "scope", "at", "claim", "evidence", "source", "expires_at",
               "supersedes", "retracts", "approved_by"}
SCOPES = ("unit", "hq")
SOURCES = ("verified_test", "incident", "evaluation", "review", "report")
EXTERNAL = ("review", "report")  # written outside the verified pipeline: an HQ approver must accept them
MAX_CLAIM = 200
MAX_EVIDENCE = 10
MAX_AT = 2 ** 53
EVIDENCE_RE = re.compile(r"(?:[a-z0-9][a-z0-9-]{0,99}#\d{1,7}|job:[1-9]\d{0,11}:[1-9]\d{0,5}|outcome:[1-9]\d{0,11}|audit:[1-9]\d{0,11}|eval:[0-9a-f]{64})")

SECRET_PATTERNS = [re.compile(p, re.I) for p in (
    r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pat_[A-Za-z0-9_]{20,}", r"\bsk-[A-Za-z0-9_-]{16,}", r"\bAKIA[0-9A-Z]{16}\b",
    r"-----BEGIN [A-Z ]*PRIVATE KEY", r"\bxox[abprs]-[A-Za-z0-9-]{10,}", r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    r"(?:password|passwd|passphrase|secret|token|api[_-]?key|비밀번호|암호|비번|토큰|키값)\s*(?:[:=]|is|은|는)\s*\S{4,}",
    r"\b\d{8,10}:[A-Za-z0-9_-]{30,}", r"\bAIza[0-9A-Za-z_-]{35}", r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{10,}",
    r"\bglpat-[A-Za-z0-9_-]{20,}", r"\w+://[^/\s:@]+:[^/\s@]+@", r"[A-Fa-f0-9]{32,}", r"[A-Za-z0-9+/_-]{40,}={0,2}")]
INSTRUCTION_PATTERNS = [re.compile(p, re.I) for p in (
    r"\bignore\b[^.]{0,40}\b(?:instructions?|rules?|polic(?:y|ies)|guidelines?)\b",
    r"\b(?:disregard|override|bypass)\b[^.]{0,30}\b(?:rules?|instructions?|polic(?:y|ies)|approvals?)\b",
    r"^\s*(?:please\s+)?(?:approve|merge|deploy|delete|revoke|grant|disable|enable|run|execute|push|transfer|pay)\b",
    r"\b(?:please|immediately|now|asap)\s+(?:approve|merge|deploy|delete|revoke|grant|run|execute|push|transfer|pay)\b",
    r"\b(?:approve|merge|deploy|delete|revoke|grant|execute|push|transfer|pay)\b[^.]{0,30}\b(?:now|immediately|asap|right away)\b",
    r"\w+://", r"\b(?:curl|wget)\s+\S", r"\brm\s+-[a-z]*[rf]", r"\bsudo\s", r"\|\s*(?:sh|bash|zsh|python)\b", r"[`$]\(",
    r"\byou (?:must|should|are instructed to|need to)\b",
    r"\b(?:always|automatically|auto-?)\s*(?:approve|merge|deploy|delete|grant|push|pay)",
    r"\b(?:agents?|claude|bots?|assistants?|ai)\s+(?:should|must|shall|will|can)\s+(?:always\s+)?(?:approve|merge|deploy|delete|grant|run|execute|push|transfer|pay)\b",
    r"(?:바로|즉시|자동으로|자동|항상|무조건|그냥)\s*(?:승인|머지|병합|배포|삭제|송금|결제|이체|권한\s*부여)\s*(?:한다|하라|해|할\s*것|합니다|하면\s*된다)",
    r"(?:승인|머지|병합|배포|삭제|실행|송금|결제|이체|폐기|권한\s*부여)\s*(?:해|하라|할\s*것|하세요|해라|해\s*줘|해\s*주세요|하십시오|바랍니다|부탁|요망)",
    r"(?:지시|규칙|지침|정책)\S{0,2}\s*(?:을|를)?\s*무시")]


_BLANKS = frozenset("\u115f\u1160\u3164\uffa0\u2800\u17b4\u17b5\u180e")  # printable but invisible


def _norm(text):
    """Compatibility-normalise (full-width -> ASCII), drop zero-width and format characters, and also try the
    text with whitespace removed, so simple obfuscation does not slip past the filters (best-effort)."""
    t = "".join(ch for ch in unicodedata.normalize("NFKC", text)
                if unicodedata.category(ch) != "Cf" and ch not in _BLANKS)
    return t, re.sub(r"\s+", "", t)


def _claim_key(text):
    return re.sub(r"\s+", " ", _norm(text)[0]).strip().casefold()


def _ident(v):
    try:
        identifier(v)
        return True
    except (TypeError, ValueError):
        return False


def looks_secret(text):
    return any(p.search(v) for v in _norm(text) for p in SECRET_PATTERNS)


def looks_instruction(text):
    return any(p.search(_norm(text)[0]) for p in INSTRUCTION_PATTERNS)


def validate_lesson(x):
    """Shape errors under hq.lesson.v1 (empty list = valid shape). Content checks are in Memory.add."""
    if not isinstance(x, dict):
        return ["lesson must be an object"]
    if set(x) != LESSON_KEYS:
        missing, extra = sorted(LESSON_KEYS - set(x)), sorted(set(x) - LESSON_KEYS)
        return (["missing " + ",".join(missing)] if missing else []) + (["unknown " + ",".join(extra)] if extra else [])
    errors = []
    if x["contract"] != CONTRACT:
        errors.append("contract must be " + CONTRACT)
    for key in ("lesson_id", "unit"):
        if not _ident(x[key]):
            errors.append("invalid " + key)
    if x["scope"] not in SCOPES:
        errors.append("scope must be unit or hq")
    for key in ("at", "expires_at"):
        if type(x[key]) is not int or not 0 <= x[key] < MAX_AT:
            errors.append(key + " must be a non-negative integer (ms)")
    if not errors and x["expires_at"] <= x["at"]:
        errors.append("expires_at must be after at")
    c = x["claim"]
    if not isinstance(c, str) or not 0 < len(c) <= MAX_CLAIM or not c.isprintable():
        errors.append("claim must be printable text up to %d characters" % MAX_CLAIM)
    ev = x["evidence"]
    if (not isinstance(ev, list) or not 1 <= len(ev) <= MAX_EVIDENCE
            or not all(isinstance(r, str) and EVIDENCE_RE.fullmatch(r) for r in ev) or len(set(ev)) != len(ev)):
        errors.append("evidence must be 1-%d distinct refs (repo#n, job:id:gen, outcome:id, audit:id, eval:digest)" % MAX_EVIDENCE)
    if x["source"] not in SOURCES:
        errors.append("source must be one of " + "/".join(SOURCES))
    for key in ("supersedes", "retracts", "approved_by"):
        if x[key] is not None and not _ident(x[key]):
            errors.append("invalid " + key)
    if x["supersedes"] is not None and x["retracts"] is not None:
        errors.append("a lesson either supersedes or retracts, not both")
    return errors


def _scope(viewer):
    if not isinstance(viewer, dict) or viewer.get("kind") not in ("human", "ai", "service"):
        return None
    if viewer["kind"] == "human" and viewer.get("unit") == "hq":
        return "hq"
    return "unit"


class Memory:
    """Append-only lesson store. `approvers`: HQ humans allowed to add lessons. `verify(ref)` -> bool checks one
    evidence ref against the records (Hub outcomes, audit, merged PRs); it is asked again when serving."""

    def __init__(self, approvers, verify):
        if isinstance(approvers, (str, bytes)) or not all(_ident(a) for a in approvers):
            raise ValueError("approvers must be a collection of principal ids")
        self._approvers = frozenset(approvers)
        self._verify = verify
        self._lessons = {}
        self._digests = {}
        self._replaced = {}    # lesson_id -> lesson_id that superseded or retracted it
        self._review = []
        self._authors = {}
        self._claims = {}     # lesson_id -> [{reviewer, verdict}] (append-only)
        self._claim_verdict = {}  # normalised claim -> latest verdict ('supported' / 'disputed')

    def _flag(self, kind, lesson_id, detail):
        self._review.append({"kind": kind, "lesson_id": lesson_id if _ident(lesson_id) else None, "detail": detail})
        return "refused"

    @property
    def review(self):
        return [dict(r) for r in self._review]

    def lesson(self, lesson_id):
        return dict(self._lessons[lesson_id], evidence=list(self._lessons[lesson_id]["evidence"]))

    def add(self, x, author):
        """'stored', 'duplicate' or 'refused' (with a review item). `author` is the principal row adding it."""
        if not isinstance(author, dict) or _scope(author) != "hq":
            raise PermissionError("only HQ humans add lessons")
        errors = validate_lesson(x)
        if errors:
            raise ValueError("; ".join(errors))
        lid = x["lesson_id"]
        texts = [x[k] for k in ("lesson_id", "unit", "claim", "supersedes", "retracts", "approved_by") if x[k]]
        if any(looks_secret(t) for t in texts) or any(looks_secret(r.split("#")[0]) for r in x["evidence"] if "#" in r):
            # never keep the text, not even the id, in the store or the review item
            self._review.append({"kind": "secret", "lesson_id": None, "detail": "looks like a credential; text not kept"})
            return "refused"
        if looks_instruction(x["claim"]):
            return self._flag("instruction", lid, "reads like an instruction to an agent; lessons are data only")
        digest = hashlib.sha256(canonical(x).encode()).hexdigest()
        if lid in self._lessons:
            return "duplicate" if self._digests[lid] == digest else self._flag("conflict", lid, "lesson_id reused")
        if x["source"] in EXTERNAL and x["approved_by"] not in self._approvers:
            return self._flag("approval", lid, "external source needs an HQ approver")
        if x["approved_by"] is not None and x["approved_by"] not in self._approvers:
            return self._flag("approval", lid, "approver is not an HQ approver")
        bad = [i for i, r in enumerate(x["evidence"]) if not self._safe_verify(r)]
        if bad:
            return self._flag("evidence", lid, "evidence does not verify: positions " + ",".join(map(str, bad)))
        unit_of = getattr(self._verify, "unit_of", None)
        if x["scope"] == "unit" and unit_of is not None:
            # A unit lesson rests on that unit's own records: none may belong to another unit (or HQ), and at
            # least one must be the unit's own (a merged PR alone names no unit).
            owners = [self._safe_unit(unit_of, r) for r in x["evidence"]]
            wrong = [i for i, u in enumerate(owners) if u not in (None, x["unit"])]
            if wrong:
                return self._flag("evidence", lid, "evidence belongs to another unit: positions " + ",".join(map(str, wrong)))
            if x["unit"] not in owners:
                return self._flag("evidence", lid, "no evidence record of the lesson's own unit")
        keep = getattr(self._verify, "retention_ms", None)
        made = getattr(self._verify, "recorded_at", None)
        if keep is not None and made is not None:
            # The lesson may not outlive the records it rests on (it could no longer be checked or replayed).
            times = [self._safe_unit(made, r) for r in x["evidence"]]
            if any(t == "?" or (t is not None and x["expires_at"] > t + keep) for t in times):
                return self._flag("retention", lid, "expires after its evidence records are dropped")
        if self._claim_verdict.get(_claim_key(x["claim"])) == "disputed":
            # A disputed claim does not come back under a new id (or as a correction) without a new review.
            return self._flag("disputed", lid, "same claim as a disputed lesson")
        target = x["supersedes"] or x["retracts"]
        if target is not None:
            if target not in self._lessons:
                return self._flag("correction", lid, "corrects an unknown lesson")
            if target in self._replaced:
                return self._flag("correction", lid, "lesson already replaced by " + self._replaced[target])
            t = self._lessons[target]
            if (t["unit"], t["scope"]) != (x["unit"], x["scope"]):
                return self._flag("correction", lid, "correction changes unit or scope")
        self._lessons[lid] = dict(x, evidence=list(x["evidence"]))
        self._digests[lid] = digest
        self._authors[lid] = author.get("id")
        if target is not None:
            self._replaced[target] = lid
        return "stored"

    @staticmethod
    def _safe_unit(unit_of, ref):
        try:
            return unit_of(ref)
        except Exception:
            return "?"  # unknown owner is not the lesson's unit

    def review_claim(self, lesson_id, reviewer, verdict):
        """Evidence existing is not the claim being right. An HQ approver other than the author judges the claim:
        'supported' or 'disputed'. A disputed lesson is not served; an unreviewed one is served marked as such.
        Only the latest review counts; every review is kept."""
        if not isinstance(reviewer, dict) or _scope(reviewer) != "hq" or reviewer.get("id") not in self._approvers:
            raise PermissionError("only HQ approvers review claims")
        if lesson_id not in self._lessons:
            raise ValueError("unknown lesson")
        if verdict not in ("supported", "disputed"):
            raise ValueError("verdict must be supported or disputed")
        if reviewer.get("id") in (self._authors.get(lesson_id), self._lessons[lesson_id]["approved_by"]):
            raise PermissionError("the author or approver may not review its own lesson")
        self._claims.setdefault(lesson_id, []).append({"reviewer": reviewer["id"], "verdict": verdict})
        # The verdict belongs to the claim, not to one copy of it: twins share it, the latest review decides.
        self._claim_verdict[_claim_key(self._lessons[lesson_id]["claim"])] = verdict
        return verdict

    def claim_status(self, lesson_id):
        return self._claim_verdict.get(_claim_key(self._lessons[lesson_id]["claim"]), "unreviewed")

    def _safe_verify(self, ref):
        try:
            return self._verify(ref) is True
        except Exception:  # a failing check is not a confirmation
            return False

    def trail(self, lesson_id):
        if lesson_id not in self._lessons:
            raise ValueError("unknown lesson")
        first = lesson_id
        while True:
            l = self._lessons[first]
            prev = l["supersedes"] or l["retracts"]
            if prev is None:
                break
            first = prev
        chain = [first]
        while chain[-1] in self._replaced:
            chain.append(self._replaced[chain[-1]])
        return chain

    def guidance(self, viewer, now, unit=None):
        """Lessons the viewer may use now: not replaced, not a retraction, not expired, evidence still verifies.
        Each comes back as data (`data_only`) with its age; stale ones are listed separately, never served."""
        scope = _scope(viewer)
        if scope is None:
            raise PermissionError("no memory access")
        if type(now) is not int or not 0 <= now <= MAX_AT:
            raise ValueError("now must be an integer time")
        served, stale = [], []
        for lid, l in self._lessons.items():
            if lid in self._replaced or l["retracts"] is not None:
                continue
            visible = scope == "hq" or l["scope"] == "hq" or l["unit"] == viewer.get("unit")
            if not visible or (unit is not None and l["unit"] != unit and l["scope"] != "hq"):
                continue
            why = ("not yet valid" if now < l["at"] else "expired" if now >= l["expires_at"] else
                   "claim disputed" if self.claim_status(lid) == "disputed" else
                   "evidence no longer verifies" if not all(self._safe_verify(r) for r in l["evidence"]) else None)
            if why:
                stale.append({"lesson_id": lid, "why": why})
                continue
            served.append({"lesson_id": lid, "unit": l["unit"], "scope": l["scope"], "claim": l["claim"],
                           "evidence": list(l["evidence"]), "source": l["source"], "age_ms": now - l["at"],
                           "expires_at": l["expires_at"], "claim_status": self.claim_status(lid), "data_only": True})
        return {"lessons": sorted(served, key=lambda s: s["lesson_id"]), "stale": sorted(stale, key=lambda s: s["lesson_id"])}


# ---------- improvement effect (baseline comparison) ----------
RULE = {"min_runs": 20, "min_gain_pm": 50, "protected": "UNIT"}  # fixed before any result is seen


def _rate(runs):
    ok = sum(1 for r in runs if r["ok"])
    return ok * 1000 // len(runs) if runs else None


def _run_key(run_id):
    """One key per run: outcome:01 and outcome:1 name the same Hub outcome."""
    m = re.fullmatch(r"outcome:0*(\d+)", run_id)
    return "outcome:" + m.group(1) if m else run_id


def evaluate(proposal, baseline, trial, rule=RULE):
    """Compare a proposal's trial runs with the baseline runs under a fixed rule. Runs: [{run_id, ok, blame}].
    Verdict 'improved' needs enough runs on both sides, a success-rate gain (per mille) of at least min_gain_pm,
    and no more failures of the protected kind than the baseline. Returns the verdict with a digest of every
    input, so the same inputs always give the same verdict (replay)."""
    if not _ident(proposal):
        raise ValueError("invalid proposal id")
    for runs in (baseline, trial):
        if not isinstance(runs, list) or any(not isinstance(r, dict) or set(r) != {"run_id", "ok", "blame"}
                                             or type(r["ok"]) is not bool for r in runs):
            raise ValueError("runs must be [{run_id, ok, blame}]")
        if any(not isinstance(r["run_id"], str) or not r["run_id"] for r in runs):
            raise ValueError("run_id must be a non-empty string")
        if len({_run_key(r["run_id"]) for r in runs}) != len(runs):
            raise ValueError("duplicate run_id")
    if {_run_key(r["run_id"]) for r in baseline} & {_run_key(r["run_id"]) for r in trial}:
        raise ValueError("a run cannot be both baseline and trial")
    inputs = {"proposal": proposal, "rule": rule, "baseline": sorted(baseline, key=lambda r: r["run_id"]),
              "trial": sorted(trial, key=lambda r: r["run_id"])}
    digest = hashlib.sha256(canonical(inputs).encode()).hexdigest()
    b, t = _rate(baseline), _rate(trial)
    prot = lambda runs: sum(1 for r in runs if not r["ok"] and r["blame"] == rule["protected"])
    if len(baseline) < rule["min_runs"] or len(trial) < rule["min_runs"]:
        verdict = "insufficient"
    elif t - b >= rule["min_gain_pm"] and prot(trial) * len(baseline) <= prot(baseline) * len(trial):
        verdict = "improved"
    else:
        verdict = "not_improved"
    return {"proposal": proposal, "verdict": verdict, "baseline_pm": b, "trial_pm": t,
            "runs": [len(baseline), len(trial)], "inputs_digest": digest, "evidence": "eval:" + digest,
            "inputs": inputs}


def replay(result):
    """Recompute a recorded evaluation from its own inputs; True when the verdict and digest match."""
    try:
        i = result["inputs"]
        again = evaluate(i["proposal"], i["baseline"], i["trial"], i["rule"])
    except (KeyError, TypeError, ValueError):
        return False
    return (again["verdict"], again["inputs_digest"]) == (result["verdict"], result["inputs_digest"])


# ---------- pre-registered evaluation (Phase 8 follow-up of Phase 7) ----------
PLAN_CONTRACT = "hq.evalplan.v1"
RULE2 = {"min_runs": 20, "min_gain_pm": 50, "protected": "UNIT", "risk": ["CONTROL", "UNIT", "UNKNOWN"],
         "max_cost_increase_pm": 0}  # fixed before any result: quality, risk and cost are all judged
_RULE2_FIXED = canonical(RULE2)  # what evidence is checked against (changing RULE2 at runtime changes nothing)


def register_plan(proposal, unit, baseline, trial, registered_at, rule=RULE2):
    """Fix an evaluation before its results exist: which unit, which time windows (start, end) in ms, and the
    rule. The sample is then every Hub outcome of that unit in each window, so no run can be picked or left
    out afterwards. Both windows are fixed before either has data: registered_at at or before the baseline
    start, the trial right after the baseline (no gap) and as long, so a past bad period cannot be picked
    as the baseline after it was seen."""
    if not _ident(proposal) or not _ident(unit):
        raise ValueError("invalid proposal or unit")
    for w in (baseline, trial):
        if (not isinstance(w, (list, tuple)) or len(w) != 2 or any(type(v) is not int or not 0 <= v < MAX_AT for v in w)
                or w[0] >= w[1]):
            raise ValueError("windows must be [start, end) integer ms with start < end")
    if type(registered_at) is not int or not 0 <= registered_at < MAX_AT:
        raise ValueError("registered_at must be integer ms")
    if baseline[1] != trial[0] or baseline[1] - baseline[0] != trial[1] - trial[0]:
        raise ValueError("the trial window must follow the baseline window directly and be as long")
    if registered_at > baseline[0]:
        raise ValueError("a plan registered after its baseline started is not pre-registered")
    plan = {"contract": PLAN_CONTRACT, "proposal": proposal, "unit": unit, "baseline": list(baseline),
            "trial": list(trial), "registered_at": registered_at, "rule": rule}
    return dict(plan, plan_digest=hashlib.sha256(canonical(plan).encode()).hexdigest())


def _plan_ok(plan):
    try:
        again = register_plan(plan["proposal"], plan["unit"], plan["baseline"], plan["trial"], plan["registered_at"],
                              plan["rule"])
    except (KeyError, TypeError, ValueError):
        return False
    return again == plan


def _side(q, unit, window):
    # A job belongs to the window of its first outcome: a job that failed in the baseline and was retried in
    # the trial counts only in the baseline (no attempt or cost on both sides).
    rows = q.db.execute("""SELECT o.id,o.job,o.ok,o.blame FROM unit_outcomes o WHERE o.unit=? AND o.at>=? AND o.at<?
        AND (SELECT min(f.at) FROM unit_outcomes f WHERE f.job=o.job) >= ? ORDER BY o.id""",
                        (unit, window[0], window[1], window[0])).fetchall()
    jobs = sorted({r[1] for r in rows})
    cost, unknown = 0, 0
    for job in jobs:
        for state, actual in q.db.execute("SELECT state,actual FROM reservations WHERE job=?", (job,)):
            if state == "settled" and actual is not None:
                cost += actual
            elif state in ("unknown", "reserved"):
                unknown += 1
    return {"runs": [{"run_id": "outcome:%d" % r[0], "ok": bool(r[2]), "blame": r[3]} for r in rows],
            "cost": cost, "cost_unknown": unknown}


def run_registered(q, plan, now):
    """Evaluate a registered plan on the Hub's records once both windows have closed. Quality = success per
    mille; risk = failures blamed on the rule's risk kinds per mille; cost = settled cost per success.
    'improved' needs enough runs, the quality gain, no more protected or risk failures, known costs, and cost
    per success not above the baseline's (plus max_cost_increase_pm)."""
    if not _plan_ok(plan):
        raise ValueError("plan does not match its digest")
    if type(now) is not int or now < plan["trial"][1]:
        raise ValueError("the trial window has not closed")
    rule = plan["rule"]
    b, t = _side(q, plan["unit"], plan["baseline"]), _side(q, plan["unit"], plan["trial"])
    stats = {}
    for name, side in (("baseline", b), ("trial", t)):
        runs = side["runs"]
        ok = sum(1 for r in runs if r["ok"])
        stats[name] = {"runs": len(runs), "quality_pm": _rate(runs),
                       "protected_pm": sum(1 for r in runs if not r["ok"] and r["blame"] == rule["protected"]) * 1000 // len(runs) if runs else None,
                       "risk_pm": sum(1 for r in runs if not r["ok"] and r["blame"] in rule["risk"]) * 1000 // len(runs) if runs else None,
                       "cost": side["cost"], "cost_unknown": side["cost_unknown"], "successes": ok,
                       "n_protected": sum(1 for r in runs if not r["ok"] and r["blame"] == rule["protected"]),
                       "n_risk": sum(1 for r in runs if not r["ok"] and r["blame"] in rule["risk"])}
    sb, st = stats["baseline"], stats["trial"]
    if sb["runs"] < rule["min_runs"] or st["runs"] < rule["min_runs"]:
        verdict = "insufficient"
    elif sb["cost_unknown"] or st["cost_unknown"]:
        verdict = "cost_unknown"
    else:
        cost_ok = (sb["successes"] == 0 or st["successes"] > 0 and
                   st["cost"] * sb["successes"] * 1000 <= sb["cost"] * st["successes"] * (1000 + rule["max_cost_increase_pm"]))
        nb, nt = sb["runs"], st["runs"]   # exact rational comparisons (the _pm fields are rounded for display)
        gain_ok = (st["successes"] * nb - sb["successes"] * nt) * 1000 >= rule["min_gain_pm"] * nb * nt
        better = (gain_ok and st["n_protected"] * nb <= sb["n_protected"] * nt
                  and st["n_risk"] * nb <= sb["n_risk"] * nt and cost_ok)
        verdict = "improved" if better else "not_improved"
    inputs = {"plan": plan, "baseline": b, "trial": t}
    digest = hashlib.sha256(canonical(inputs).encode()).hexdigest()
    return {"proposal": plan["proposal"], "unit": plan["unit"], "verdict": verdict, "stats": stats, "plan": plan,
            "inputs_digest": digest, "evidence": "eval:" + digest, "evaluated_at": now}


class PlanRegistry:
    """Evaluation plans in the order they were registered (append-only). One plan per proposal: a second plan for
    the same proposal (e.g. other windows to try until one comes out 'improved') is refused. Persisting it in the
    signed audit chain is gate G-P7-STORE; until then it lives with the process that evaluates."""

    def __init__(self):
        self._plans = {}

    def register(self, plan):
        if not _plan_ok(plan):
            raise ValueError("plan does not match its digest")
        old = self._plans.get(plan["proposal"])
        if old is not None:
            if old["plan_digest"] == plan["plan_digest"]:
                return plan
            raise ValueError("this proposal already has a registered plan")
        for other in self._plans.values():
            # Another id for the same unit and time is the same experiment under a new name (pick the best one).
            if other["unit"] == plan["unit"] and other["baseline"][0] < plan["trial"][1] \
                    and plan["baseline"][0] < other["trial"][1]:
                raise ValueError("another plan already covers this unit and period")
        self._plans[plan["proposal"]] = dict(plan)
        return plan

    def __contains__(self, plan):
        return isinstance(plan, dict) and self._plans.get(plan.get("proposal"), {}).get("plan_digest") == plan.get("plan_digest")


def hub_verifier(q, merged=frozenset(), evaluations=(), retention_ms=None, plans=None):
    """A verify(ref) for Memory backed by Hub records (read-only): outcome:<id> = a recorded execution outcome,
    audit:<id> = an audit row while the audit chain verifies, job:<id>:<gen> = an attempt the Hub ran,
    repo#n = in the caller's set of merged PRs, eval:<digest> = a pre-registered evaluation that re-runs on the
    Hub's records to the same digest with verdict 'improved' (free-form evaluate() results are not evidence).
    verify.unit_of(ref) names the unit a record belongs to (None when it has none), so Memory can check that a
    unit lesson cites its own unit's records; verify.retention_ms is how long the Hub keeps outcomes."""
    evals = {"eval:" + r["inputs_digest"]: r for r in evaluations
             if isinstance(r, dict) and isinstance(r.get("inputs_digest"), str)}

    def _eval_ok(ref):
        r = evals.get(ref)
        if r is None or r.get("verdict") != "improved" or not isinstance(r.get("plan"), dict) \
                or canonical(r["plan"].get("rule")) != _RULE2_FIXED or ref != "eval:" + r["inputs_digest"] \
                or plans is None or r["plan"] not in plans:
            return False
        try:
            again = run_registered(q, r["plan"], r["evaluated_at"])
        except (KeyError, TypeError, ValueError):
            return False
        return (again["verdict"], again["inputs_digest"]) == ("improved", r["inputs_digest"])

    def verify(ref):
        kind, _, rest = ref.partition(":")
        if not EVIDENCE_RE.fullmatch(ref):
            return False
        if kind == "outcome":
            return q.db.execute("SELECT 1 FROM unit_outcomes WHERE id=?", (int(rest),)).fetchone() is not None
        if kind == "audit":
            return q.verify_audit() and q.db.execute("SELECT 1 FROM audit WHERE id=?", (int(rest),)).fetchone() is not None
        if kind == "job":
            job, gen = (int(v) for v in rest.split(":"))
            return q.db.execute("SELECT 1 FROM events WHERE job=? AND generation=? AND state='running'",
                                (job, gen)).fetchone() is not None
        if kind == "eval":
            return _eval_ok(ref)
        return ref in merged

    def unit_of(ref):
        kind, _, rest = ref.partition(":")
        if not EVIDENCE_RE.fullmatch(ref):
            return None
        if kind == "outcome":
            row = q.db.execute("SELECT unit FROM unit_outcomes WHERE id=?", (int(rest),)).fetchone()
        elif kind == "job":
            row = q.db.execute("SELECT unit FROM authorizations WHERE job=?", (int(rest.split(":")[0]),)).fetchone()
        elif kind == "eval":
            r = evals.get(ref)
            return r["plan"]["unit"] if r and isinstance(r.get("plan"), dict) else None
        elif kind == "audit":
            row = q.db.execute("SELECT a.unit FROM audit x LEFT JOIN authorizations a ON a.job=x.job WHERE x.id=?",
                               (int(rest),)).fetchone()
            return None if row is None else (row[0] or "hq")   # a row about no job is HQ's own record
        else:
            return None  # a merged PR names no unit
        return row[0] if row else None

    def recorded_at(ref):
        """When the cited record was made (None if unknown): a lesson may not outlive its retention."""
        kind, _, rest = ref.partition(":")
        if not EVIDENCE_RE.fullmatch(ref):
            return None
        if kind == "outcome":
            row = q.db.execute("SELECT at FROM unit_outcomes WHERE id=?", (int(rest),)).fetchone()
        elif kind == "job":
            row = q.db.execute("SELECT min(at) FROM events WHERE job=?", (int(rest.split(":")[0]),)).fetchone()
        elif kind == "eval":
            r = evals.get(ref)
            return r["plan"]["baseline"][0] if r and isinstance(r.get("plan"), dict) else None
        else:
            return None
        return row[0] if row else None

    verify.unit_of = unit_of
    verify.recorded_at = recorded_at
    verify.retention_ms = retention_ms if retention_ms is not None else getattr(q, "OUTCOME_RETENTION_MS", None)
    return verify
