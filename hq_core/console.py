"""Phase 4 unified console for the synthetic executor (Claude, 2026-12-06).

One read model for both the chat answer and the dashboard page, so the same job shows the same state and
reasons everywhere, and one approval flow that never holds a signing key.

- snapshot(): a single read-only SQLite transaction over the Router DB (WAL gives a consistent view).
  Every item carries the same `as_of` (queue time) and `snapshot` id (a hash of everything shown to that viewer), so
  two screens rendered from one snapshot cannot disagree, and equal ids mean equal content.
- Who sees what: the viewer proves identity with a short-lived signed view token (key from trusted host
  config, like the Controller). HQ humans see everything. A unit human sees its own unit. An AI or
  service sees only the jobs it requested. Restricted fields (payload, route reasons, audit details,
  budgets) are left out unless the viewer is HQ or a human of that unit. Unknown or inactive viewers
  and bad tokens get nothing (PermissionError).
- Staleness and failures are shown, never hidden: a snapshot older than STALE_MS is marked stale; an
  unreadable or unexpected DB gives an 'unavailable' view (not an empty list); a broken audit chain, a
  halted clock, an emergency stop and frozen budgets are banners at the top.
- Approval flow: parse() turns chat text into an intent. An approval intent carries the exact signed
  message (job, digest, policy version, expiry) taken from the snapshot; a human signs it outside; the
  Router checks it again, so an intent built from an old snapshot is refused ("stale").
"""
import hashlib
import hmac
import json
import pathlib
import re
import sqlite3

from .policy import canonical, sign
from .queue import _queue_path, identifier

STALE_MS = 60_000             # a snapshot older than this (in queue time) is shown as stale
VIEW_TOKEN_MS = 5 * 60_000    # how long a signed view token is accepted
APPROVAL_DEFAULT_MS = 3_600_000
SCHEMA_VERSION = 9


def view_args(viewer, at):
    return {"viewer": viewer, "at": at}


_TOKENS_FALLBACK = {"color": {"bg": "#0a0d13", "surface": "#10141c", "line": "#212838", "fg": "#e8ecf3",
                              "fg-3": "#8a93a6", "warn": "#f2b441", "bad": "#ff6b6b"},
                    "radius": {"r": "8px"}, "font": "system-ui,sans-serif"}


def design_tokens():
    """Shared design tokens (design/tokens.json at the repository root). A missing or unreadable file falls
    back to the same dark values; tokens never carry secrets, so this read has no security weight."""
    path = pathlib.Path(__file__).resolve().parents[1] / "design" / "tokens.json"
    try:
        tokens = json.loads(path.read_text(encoding="utf-8"))
        if not all(re.fullmatch(r"#[0-9a-fA-F]{6}", v) for v in tokens["color"].values()):
            raise ValueError("bad colour")
        if not re.fullmatch(r"[\w\s\",.-]+", tokens["font"]):
            raise ValueError("bad font")
        return tokens
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return _TOKENS_FALLBACK


def _esc(value):
    return (str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


class Unavailable(Exception):
    """The DB could not be read as an expected Router DB; the screen must say so."""


class Console:
    def __init__(self, directory, *, keys):
        if not isinstance(keys, dict) or not all(isinstance(k, str) and isinstance(v, bytes) and len(v) >= 16
                                                  for k, v in keys.items()):
            raise ValueError("verifier keys must map principal ids to secrets of at least 16 bytes")
        self._keys = dict(keys)
        self._path = _queue_path(directory)

    # ---------- reading ----------
    def _connect(self):
        try:
            db = sqlite3.connect(self._path.as_uri() + "?mode=ro", uri=True, isolation_level=None, timeout=5)
        except sqlite3.Error as error:
            raise Unavailable("cannot open: " + type(error).__name__)
        db.row_factory = sqlite3.Row
        return db

    def _viewer(self, db, viewer, at, signature, instance, floor):
        identifier(viewer)
        who = db.execute("SELECT * FROM principals WHERE id=? AND active=1", (viewer,)).fetchone()
        key = self._keys.get(viewer)
        good = (who is not None and key is not None and instance != "" and isinstance(signature, str)
                and type(at) is int and floor - VIEW_TOKEN_MS <= at <= floor + VIEW_TOKEN_MS
                and hmac.compare_digest(sign(key, "view", view_args(viewer, at), "view", instance), signature))
        if not good:
            raise PermissionError("view refused")
        return who

    def snapshot(self, viewer, at, signature):
        """Consistent, permission-filtered state. Raises PermissionError or Unavailable."""
        identifier(viewer)
        db = self._connect()
        try:
            db.execute("BEGIN")
            try:
                if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                    raise Unavailable("unexpected schema")
                st = db.execute("SELECT * FROM control_state WHERE id=1").fetchone()
                floor = db.execute("SELECT last_ms FROM clock_floor").fetchone()[0]
                who = self._viewer(db, viewer, at, signature, st["instance"], floor)
                return self._build(db, who, st, floor)
            finally:
                db.execute("COMMIT")
        except sqlite3.Error as error:
            raise Unavailable("read failed: " + type(error).__name__)
        except (TypeError, ValueError, KeyError, IndexError) as error:
            raise Unavailable("unexpected contents: " + type(error).__name__)
        finally:
            db.close()

    @staticmethod
    def _scope(who):
        if who["kind"] == "human" and who["unit"] == "hq":
            return "hq"
        return "unit" if who["kind"] == "human" else "own"

    def _build(self, db, who, st, floor):
        scope = self._scope(who)
        audit_ok = self._audit_ok(db, st)
        clock = db.execute("SELECT halted FROM clock_guard WHERE id=1").fetchone()[0]
        banners = []
        if not audit_ok:
            banners.append("integrity: audit chain broken")
        if clock is not None:
            banners.append("clock halted")
        if st["kill_at"] is not None:
            banners.append("emergency stop")
        frozen = db.execute("SELECT DISTINCT unit,frozen FROM unit_budgets WHERE frozen IS NOT NULL ORDER BY unit").fetchall()
        for f in frozen:
            if scope == "hq" or f["unit"] == who["unit"]:
                banners.append(f"budget frozen: {f['unit']} ({f['frozen']})")
        if scope == "hq" and db.execute("SELECT 1 FROM sqlite_master WHERE name='unit_links'").fetchone():
            for r, n in db.execute("""SELECT json_extract(detail,'$.resource'),max(json_extract(detail,'$.reopens'))
                    FROM audit WHERE op='circuit_escalate' AND at>? GROUP BY 1 ORDER BY 1""",
                                   (floor - 6 * 3_600_000,)):
                banners.append(f"circuit escalated: {r} ({n} reopens, HQ review)")
        links = []
        for l in db.execute("SELECT unit,state,since,reason FROM unit_links ORDER BY unit"):
            if scope == "hq" or l["unit"] == who["unit"]:
                links.append(dict(l))
                if l["state"] == "quarantined":
                    banners.append(f"unit quarantined: {l['unit']} ({l['reason']})")
        jobs = []
        for j in db.execute("""SELECT j.id,j.state,j.attempt,j.payload,j.due,a.requester,a.unit,a.action,a.cost,
                a.state AS auth,a.approver,a.expires,a.digest,a.policy_version,a.held,
                r.resource,r.estimate,r.reasons,r.reroutes
                FROM jobs j LEFT JOIN authorizations a ON a.job=j.id LEFT JOIN routes r ON r.job=j.id ORDER BY j.id"""):
            if scope == "hq":
                pass
            elif scope == "unit" and j["unit"] != who["unit"]:
                continue
            elif scope == "own" and j["requester"] != who["id"]:
                continue
            last = db.execute("SELECT reason,at FROM events WHERE job=? ORDER BY id DESC LIMIT 1", (j["id"],)).fetchone()
            item = {"job": j["id"], "state": j["state"], "attempt": j["attempt"], "unit": j["unit"],
                    "action": j["action"], "requester": j["requester"], "authorization": j["auth"],
                    "cost": j["cost"], "resource": j["resource"], "approver": j["approver"],
                    "expires": j["expires"], "last_event": last["reason"] if last else None}
            if scope != "own":
                item.update({"payload": json.loads(j["payload"]), "digest": j["digest"],
                             "policy_version": j["policy_version"], "held": j["held"],
                             "route_reasons": json.loads(j["reasons"]) if j["reasons"] else None,
                             "reroutes": j["reroutes"]})
            jobs.append(item)
        budgets = []
        if scope != "own":
            for b in db.execute("SELECT * FROM unit_budgets ORDER BY period,unit"):
                if scope == "hq" or b["unit"] == who["unit"]:
                    budgets.append(dict(b))
        resources = [{"id": r["id"], "kind": r["kind"], "approved": bool(r["approved"]),
                      "open_until": r["open_until"]}
                     for r in db.execute("""SELECT r.id,r.kind,r.approved,h.open_until FROM resources r
                         LEFT JOIN resource_health h ON h.resource=r.id ORDER BY r.id""")]
        out = {"as_of": floor, "viewer": who["id"], "scope": scope, "banners": banners, "audit_ok": audit_ok,
                "policy_version": st["policy_version"], "jobs": jobs, "budgets": budgets, "links": links, "resources": resources,
                "pending": [j["job"] for j in jobs if j["authorization"] == "pending"]}
        # The id covers everything shown, so equal ids mean equal content for this viewer.
        out["snapshot"] = hashlib.sha256(canonical(out).encode()).hexdigest()[:16]
        return out

    @staticmethod
    def _audit_ok(db, st):
        prev, count = "", 0
        for r in db.execute("SELECT * FROM audit ORDER BY id"):
            try:
                detail = json.loads(r["detail"])
            except (TypeError, ValueError):
                return False  # a record that does not parse is tampering, not a crash
            body = canonical({"at": r["at"], "actor": r["actor"], "op": r["op"], "job": r["job"],
                              "decision": r["decision"], "detail": detail, "prev": prev})
            if r["prev"] != prev or hashlib.sha256(body.encode()).hexdigest() != r["hash"]:
                return False
            prev, count = r["hash"], count + 1
        return st["audit_head"] == prev and st["audit_count"] == count

    # ---------- rendering (both screens use the same snapshot) ----------
    @staticmethod
    def status(snap, now):
        """'stale' when older than STALE_MS in queue time, else 'fresh'."""
        return "stale" if now - snap["as_of"] > STALE_MS else "fresh"

    @classmethod
    def render_text(cls, snap, now):
        lines = [f"[{cls.status(snap, now)}] snapshot {snap['snapshot']} · as of {snap['as_of']} · {snap['scope']}"]
        lines += [f"! {b}" for b in snap["banners"]]
        for j in snap["jobs"]:
            lines.append(f"#{j['job']} {j['state']} · auth {j['authorization']} · {j['resource'] or '-'}"
                         f" · cost {j['cost']} · {j['last_event'] or '-'}")
        if snap["pending"]:
            lines.append("approval needed: " + ", ".join(f"#{n}" for n in snap["pending"]))
        return "\n".join(lines)

    @classmethod
    def render_html(cls, snap, now):
        esc = _esc
        rows = "".join(
            f"<tr data-job=\"{esc(j['job'])}\" data-state=\"{esc(j['state'])}\"><td>#{esc(j['job'])}</td>"
            f"<td>{esc(j['state'])}</td><td>{esc(j['authorization'])}</td><td>{esc(j['resource'] or '-')}</td>"
            f"<td>{esc(j['cost'])}</td><td>{esc(j['last_event'] or '-')}</td></tr>" for j in snap["jobs"])
        banners = "".join(f"<p class=\"banner\">{esc(b)}</p>" for b in snap["banners"])
        return (f"<section data-snapshot=\"{esc(snap['snapshot'])}\" data-status=\"{cls.status(snap, now)}\">"
                f"{banners}<table>{rows}</table></section>")

    @classmethod
    def render_page(cls, snap, now):
        """Mobile-first private page (one column, large tap targets). No keys, tokens or signatures inside:
        approving happens by signing the intent outside the page. Colours and type come from the shared
        design tokens (design/tokens.json), the same values as the HQ dashboard."""
        t = design_tokens()
        c = t["color"]
        css = (":root{color-scheme:dark;" + "".join(f"--ds-{k}:{v};" for k, v in c.items()) + "}"
               f"body{{font:15px/1.5 {t['font']};margin:0 auto;padding:12px;max-width:640px;"
               "background:var(--ds-bg);color:var(--ds-fg);font-feature-settings:'tnum' 1}"
               "table{width:100%;border-collapse:collapse}"
               "th{text-align:left;font-size:12px;font-weight:500;color:var(--ds-fg-3);padding:6px 4px;"
               "border-bottom:1px solid var(--ds-line)}"
               "td{padding:10px 4px;border-bottom:1px solid var(--ds-line)}"
               f".banner{{background:var(--ds-surface);border:1px solid var(--ds-line);border-left:3px solid var(--ds-bad);"
               f"padding:10px;border-radius:{t['radius']['r']};margin:6px 0}}"
               "[data-status=stale]::before{content:'오래된 화면 — 새로 고침';display:block;background:var(--ds-surface);"
               f"border-left:3px solid var(--ds-warn);padding:10px;border-radius:{t['radius']['r']}}}")
        return ("<!DOCTYPE html><html lang=\"ko\"><head><meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
                "<meta name=\"robots\" content=\"noindex\"><title>본사 콘솔</title><style>" + css
                + "</style></head><body>" + cls.render_html(snap, now) + "</body></html>")

    @staticmethod
    def render_unavailable(reason):
        return f"[unavailable] {_esc(reason)} — state unknown; do not act on an older screen"

    # ---------- chat intents ----------
    COMMANDS = re.compile(r"^\s*(승인|approve|상태|status|대기|pending|중단|stop)(?:\s+#?([A-Za-z0-9_-]{1,64}))?\s*$")
    GOAL = re.compile(r"^\s*(목표|goal)\s+(.{1,200})$", re.S)

    def parse(self, text, snap, now, *, expires_in=APPROVAL_DEFAULT_MS):
        """Chat text → intent dict. Only exact commands; anything else is 'unknown' (never guessed)."""
        if isinstance(text, str) and len(text) <= 210 and self.GOAL.match(text):
            # Goals belong to the autonomy loop (docs/AUTONOMY_LOOP.md); the console only hands them over.
            return {"intent": "goal", "text": self.GOAL.match(text).group(2).strip(), "viewer": snap["viewer"]}
        m = self.COMMANDS.match(text) if isinstance(text, str) and len(text) <= 200 else None
        if not m:
            return {"intent": "unknown"}
        verb, arg = m.group(1), m.group(2)
        if verb in ("대기", "pending"):
            return {"intent": "pending", "jobs": list(snap["pending"])}
        if verb in ("중단", "stop"):
            return {"intent": "stop", "reason": arg or "chat"}
        if arg is None or not arg.isdigit():
            return {"intent": "unknown"}
        job = next((j for j in snap["jobs"] if j["job"] == int(arg)), None)
        if job is None:
            return {"intent": "not_visible", "job": int(arg)}  # unknown or outside the viewer's scope
        if verb in ("상태", "status"):
            return {"intent": "status", "job": job}
        if job["authorization"] != "pending" or "digest" not in job:
            return {"intent": "not_approvable", "job": job["job"]}
        expires = snap["as_of"] + expires_in
        args = {"job": job["job"], "digest": job["digest"], "policy_version": snap["policy_version"],
                "expires": expires}
        return {"intent": "approve", "job": job["job"], "sign": {"op": "approve", "args": args},
                "snapshot": snap["snapshot"]}

    @staticmethod
    def submit_approval(router, signer, intent, nonce, signature):
        """Hand a human-signed approval intent to the Router. An intent from an old snapshot is refused."""
        args = intent["sign"]["args"]
        try:
            return router.approve(signer, args["job"], args["expires"], nonce, signature)
        except PermissionError as error:
            if str(error) == "signature rejected":
                raise PermissionError("stale or wrong signature: refresh the screen and sign again")
            raise
