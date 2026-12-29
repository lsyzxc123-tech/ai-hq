"""Phase 8 관문 증거 판정 (Claude, 2026-12-07, 사용자 Phase 8 검토 반영).

단일 원본 = registry/stages.json. 이 파일은 읽어서 판정만 한다 (쓰지 않음, 네트워크 없음).

관문 `required_for`: 그 관문이 필요한 시점과 수준의 목록. 시점 = 운영 전환 단계의 진입(entry)·최초 실행(first_run)·
종료(exit), 또는 기능 활성화(activations: A3·A4·REAL·LESSON·ISOLATION). 수준 = synthetic(합성 PASS 로 충분: 진입 전
준비) / real(실제 PASS 또는 승인 기록) / signed(승인이 hq_core 서명 승인으로도 확인돼야 함). 예: "C2.first_run/real".

증거 기록 칸: level(synthetic/real/approval) · result(PASS/FAIL/NOT_RUN) · commit · env · method · basis · verifier ·
recheck · covers · replaces. 규칙:
  - NOT_RUN 은 PASS 가 아니다. 대체되지 않은 FAIL 이 있으면 그 수준은 FAIL. FAIL 은 지우지 않고, 고친 뒤의 PASS 기록이
    `replaces`(그 FAIL 의 순번)로 대체한다 (이력 유지).
  - 합성: commit "HEAD"(CI 가 매 커밋 다시 돌림), method 는 실제 시험.
  - 실제: commit 40자 SHA, env "환경이름@지문"(stages.json environments 의 지문과 다르면 RECHECK — 코드 밖 운영 환경
    변경), basis "ai-hq-inbox:<경로>#<sha256>"(결과 파일 지문 — 파일이 있고 지문이 맞아야 PASS, 없으면 UNVERIFIED),
    recheck 경로가 그 커밋 뒤 바뀌면 RECHECK. 관문의 검증 항목(checks)을 실제 PASS 기록들의 covers 가 모두 덮어야 함.
  - 승인: verifier "user", method "chat:cmsg_…"(사용자 말) 또는 "audit:<번호>"(hq_core 서명 승인). signed 수준은
    audit 기록을 SIGNED_CHECK 로 확인해야 함 (지금은 운영 DB 가 없어 확인 불가 → UNVERIFIED).
  - 형식만 맞는 기록은 증명이 아니다: 실제 결과 파일·서명 승인을 확인 못 하면 PASS 로 세지 않는다.

운영 전환 C1 합성 통합 → C2 실제 호스트 격리 → C3 제한적 시범 → C4 최종 전환. 단계마다 진입(앞 단계 끝 + entry 관문 +
단계 승인) → 최초 실행(first_run 관문) → 종료(exit 관문, C1 은 검증 8개 합성 덮음). 단계 승인은
{by: user, at, ref: "cmsg_…"}, C3·C4 는 audit(서명 승인 번호)도 필요. 단계 `plan`(시험 계획 문서)이 있으면 그 파일이
있어야 진입. 기능 활성화는 승인 관문(kind approval, required_for "<기능>/signed")이 있어야 하고 서명 승인이 확인돼야 켬
(C4 승인과 A3·A4·실연결·교훈 반영·자동 격리 승인은 서로 다름).

실행:
  python dashboard/gates.py            # 표 + 전환·활성화 준비 상태
  python dashboard/gates.py --json
"""
import ast
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "registry" / "stages.json"
INBOX = ROOT.parent / "ai-hq-inbox"
LEVELS = ("synthetic", "real", "approval")
RESULTS = ("PASS", "FAIL", "NOT_RUN")
FIELDS = ("level", "result", "commit", "env", "method", "basis", "verifier", "recheck", "covers", "replaces")
POINTS = ("entry", "first_run", "exit")
NEED = ("synthetic", "real", "signed")
DATE = re.compile(r"20\d\d-\d\d-\d\d")
SHA = re.compile(r"[0-9a-f]{40}")
ENV = re.compile(r"([a-z0-9][a-z0-9-]{1,40})@([0-9a-f]{64})")
ARTIFACT = re.compile(r"ai-hq-inbox:([A-Za-z0-9_-][A-Za-z0-9_./-]{0,199})#([0-9a-f]{64})")
APPROVAL_METHOD = re.compile(r"chat:cmsg_[A-Za-z0-9]{8,64}|audit:[1-9]\d{0,11}")
CMSG = re.compile(r"cmsg_[A-Za-z0-9]{8,64}")
METHOD = re.compile(r"(tests/test_[a-z0-9_]+\.py)(?::([A-Za-z0-9_]+)(?:\.([A-Za-z0-9_]+))?)?|(dashboard/[a-z0-9_]+\.py)|(docs/[A-Za-z0-9_.-]+\.md)|(tools/[a-z0-9_/]+\.py)")


# result kind (tools/c2_host.py) -> checks the result must contain, all PASS: what was really verified (scope)
RESULT_SCOPE = {
    "preflight": ("data_dir", "protect", "network", "credentials", "separation", "account", "limits", "disk", "stop",
                  "integrity"),
    "keys": ("key_unreadable", "key_owner", "control_db_readonly", "signing_env_absent"),
    "drill": ("stop", "jobs", "halt", "snapshot", "claims_halted", "protect"),
    "restore": ("restored_integrity", "restored_halted", "resumed", "running_not_rerun", "pending_held", "approval_revoked",
                "protect"),
    "soak": ("duration", "jobs", "crash_recovered", "memory", "protect"),
    "reboot": ("previous_soak", "boot_changed", "restart_halted", "protect"),
    "suite": ("suite", "protect"),
    "precall": ("precall", "protect"),
    "leak": ("scanned", "findings", "protect"),
    "sidefx": ("sidefx", "glue_in_operation", "protect"),
    "anchor": ("anchor", "hub_restore_detect", "protect"),
    "migrate": ("migrate", "disk_alarm", "protect"),
    "single": ("single", "glue_in_operation", "protect"),
    "sign": ("sign", "store_host_probe", "store_in_operation", "protect"),
    "store": ("store", "store_host_probe", "store_in_operation", "protect"),
}
# tools/alert_proof.py (human receipt = the user's attest signature only); kept apart: RESULT_SCOPE mirrors c2_host.SCOPE
_ALERT_CHECKS = ("baseline_window", "schedule_recent", "schedule_fresh", "schedule_owner", "drill_failed")
ALERT_SCOPE = {"alert": _ALERT_CHECKS, "alert_a1": _ALERT_CHECKS}      # alert_a1 = A1 server alert path (G-P8-ALERT-A1), same tool
# tools/c3_exit_proof.py: the four C3-exit gates; every result carries baseline_window·params·rule, recomputed from the raw facts file kept beside it
EXIT_SCOPE = {k: ("baseline_window", "params", "decision", "rule") for k in ("c3_evidence", "c3_blame", "c3_backoff", "c3_time")}
ALL_SCOPE = {**RESULT_SCOPE, **ALERT_SCOPE, **EXIT_SCOPE}
# result generator: tool name -> its file; every kind other than "alert" comes from c2_host
TOOL_FILE = {"c2_host": "tools/c2_host.py", "alert_proof": "tools/alert_proof.py", "c3_exit_proof": "tools/c3_exit_proof.py"}
ALERT_KIND = "alert"
ALERT_KINDS = ("alert", "alert_a1")


def tool_of(kind):
    return "alert_proof" if kind in ALERT_KINDS else "c3_exit_proof" if kind in EXIT_SCOPE else "c2_host"


_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")


def _utc_now():
    import datetime
    return datetime.datetime.now(datetime.timezone.utc)


ALERT_NOW = _utc_now   # replaceable in tests


def _iso(s):
    import datetime
    if not isinstance(s, str) or not _ISO.fullmatch(s):
        raise ValueError("time")
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def _sibling(f, name):
    """Bytes of a file stored beside the result: plain name only, resolved parent must be the result's folder (no symlink escape)."""
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("name")
    g = f.parent / name
    if g.resolve().parent != f.parent.resolve():
        raise ValueError("escape")
    return g.read_bytes()


def alert_provenance(f, res, commit):
    """kind alert only: the collector's own claim is not trusted. The preserved raw runs/jobs files (beside the result,
    same sha256), the baseline at the verified commit and the observation time must reproduce the checks and the
    selected runs exactly. The evidence also expires (baseline evidence_ttl_hours after observation; a future or broken
    time is refused) and needs the online comparison receipt: a fresh public-API fetch of the selected runs and the drill
    jobs that matches the preserved raw data field by field. Any missing or different piece -> False."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("alert_proof", ROOT / "tools" / "alert_proof.py")
        ap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ap)
        p = res.get("provenance")
        if not isinstance(p, dict) or any(not isinstance(p.get(k), str) for k in
                                          ("runs_file", "jobs_file", "runs_sha256", "jobs_sha256", "baseline_sha256", "observed_at")):
            return False
        base, base_sha = ALERT_BASELINE_AT(commit) if res.get("kind") == ALERT_KIND else ALERT_BASELINE_AT(commit, "registry/alert_a1_baseline.json")
        if base_sha != p["baseline_sha256"] or (p.get("repo"), p.get("workflow_path")) != (base["repo"], base["workflow_path"]):
            return False
        now, obs = ALERT_NOW(), _iso(p["observed_at"])
        ttl = base.get("evidence_ttl_hours")
        if not isinstance(ttl, int) or isinstance(ttl, bool) or ttl <= 0 or obs > now or (now - obs).total_seconds() > ttl * 3600:
            return False                      # future/broken time, or expired: freshness is not the 90-day signature lifetime
        raws = []
        for name, want in ((p["runs_file"], p["runs_sha256"]), (p["jobs_file"], p["jobs_sha256"])):
            raw = _sibling(f, name)
            if hashlib.sha256(raw).hexdigest() != want:
                return False
            raws.append(raw)
        checks, sel = ap.evaluate(json.loads(raws[0]), json.loads(raws[1]), res.get("drill_run"), base, p["observed_at"])
        if checks != res.get("checks") or sel != p.get("selected_runs"):
            return False
        on = p.get("online")                  # online comparison done at collect time, re-verified here from the stored copies
        if not isinstance(on, dict) or not all(isinstance(on.get(k), str) for k in ("file", "sha256", "compared_at")):
            return False
        rraw = _sibling(f, on["file"])
        if hashlib.sha256(rraw).hexdigest() != on["sha256"]:
            return False
        rc = json.loads(rraw)
        stem = on["file"][:-len(ap.ON_RECEIPT)] if on["file"].endswith(ap.ON_RECEIPT) else None
        if not stem or not isinstance(rc, dict) or rc.get("kind") != "alert_online" or rc.get("status") != "PASS" or rc.get("mismatches") \
                or rc.get("compared_at") != on["compared_at"] or (rc.get("repo"), rc.get("workflow_path")) != (base["repo"], base["workflow_path"]) \
                or rc.get("runs_sha256") != p["runs_sha256"] or rc.get("jobs_sha256") != p["jobs_sha256"]:
            return False
        cmp_at = _iso(rc["compared_at"])
        if cmp_at > obs or (obs - cmp_at).total_seconds() > 3600:      # compared just before the result was made, never after
            return False
        fr, fj = _sibling(f, stem + ap.ON_RUNS), _sibling(f, stem + ap.ON_JOBS)
        if hashlib.sha256(fr).hexdigest() != rc.get("fetched_runs_sha256") or hashlib.sha256(fj).hexdigest() != rc.get("fetched_jobs_sha256"):
            return False
        ids = [x.get("id") for x in sel]
        if not ids or sorted(map(str, rc.get("checked_run_ids", []))) != sorted(map(str, ids)):
            return False
        return ap.compare_online(raws[0], raws[1], fr, fj, ids, res.get("drill_run"), base) == []   # recomputed, not trusted
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, RecursionError):
        return False


def exit_provenance(f, res, commit):
    """kinds c3_*: the collector's claim is not trusted. The preserved raw facts file (beside the result, same sha256), the
    baseline at the verified commit and the params written in the result must reproduce the checks and the result exactly."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("c3_exit_proof", ROOT / "tools" / "c3_exit_proof.py")
        ep = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ep)
        p = res.get("provenance")
        if not isinstance(p, dict) or any(not isinstance(p.get(k), str) for k in ("baseline_sha256", "facts_file", "facts_sha256")):
            return False
        if not EXIT_COMMIT_OK(commit):                                       # 기준 커밋은 병합된 기준 가지의 계보 안에 있어야 함
            return False
        base, base_sha = EXIT_BASELINE_AT(commit)
        if base_sha != p["baseline_sha256"] or res.get("criteria_version") != base["criteria_version"]:
            return False
        raw = _sibling(f, p["facts_file"])
        if hashlib.sha256(raw).hexdigest() != p["facts_sha256"]:
            return False
        facts = json.loads(raw)
        if not isinstance(facts, dict) or facts.get("kind") != res.get("kind") or facts.get("env_fingerprint") != res.get("fingerprint"):
            return False
        checks, status = ep.evaluate(res["kind"], facts, res.get("params"), base, ep.ledger_from_dir(INBOX / "decisions"))
        return status in ("PASS", "FAIL") and checks == res.get("checks") and res.get("source") == facts.get("source") \
            and res.get("result") == ("PASS" if all(c["result"] == "PASS" for c in checks) else "FAIL")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, RecursionError):
        return False


def _exit_baseline_at(commit):
    import importlib.util
    spec = importlib.util.spec_from_file_location("c3_exit_proof", ROOT / "tools" / "c3_exit_proof.py")
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)
    return ep.load_baseline(commit)


EXIT_BASELINE_AT = _exit_baseline_at   # replaceable in tests


def _exit_commit_ok(commit):
    import importlib.util
    spec = importlib.util.spec_from_file_location("c3_exit_proof", ROOT / "tools" / "c3_exit_proof.py")
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)
    return ep.commit_ok(commit)


EXIT_COMMIT_OK = _exit_commit_ok   # replaceable in tests


def _alert_baseline_at(commit, path=None):
    import importlib.util
    spec = importlib.util.spec_from_file_location("alert_proof", ROOT / "tools" / "alert_proof.py")
    ap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ap)
    return ap.load_baseline(commit) if path is None else ap.load_baseline(commit, path)


ALERT_BASELINE_AT = _alert_baseline_at   # replaceable in tests


def tool_sha_at(commit, tool="c2_host"):
    """sha256 of the generator tool file as committed at `commit` (a result must come from that exact tool)."""
    if not isinstance(commit, str) or not SHA.fullmatch(commit):
        return None
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "show", commit + ":" + TOOL_FILE[tool]], capture_output=True,
                             timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return hashlib.sha256(out.stdout.replace(b"\r\n", b"\n")).hexdigest() if out.returncode == 0 else None


TOOL_SHA_AT = tool_sha_at   # replaceable in tests


def verify_artifact(path, digest, record=None, accepts=None):
    """A real result file in the private inbox exists, has this sha256 and says what the record says (result,
    commit, environment fingerprint). False when any of that cannot be checked."""
    if ".." in path.split("/") or path.startswith("/"):
        return False
    try:
        root = INBOX.resolve()
        f = (INBOX / path).resolve()
        if root not in f.parents or not f.is_file():
            return False
        raw = f.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            return False
        if record is None:
            return True
        res = json.loads(raw)
        fp = ENV.fullmatch(record["env"]).group(2)
        if not (isinstance(res, dict) and res.get("result") == record["result"] and res.get("commit") == record["commit"]
                and res.get("fingerprint") == fp):
            return False
        if accepts is None:
            return True
        kind = res.get("kind")
        # generator: the exact tool of the verified commit; kind: one this gate accepts, for the checks it may prove
        if kind not in ALL_SCOPE or res.get("tool") != tool_of(kind) or kind not in accepts \
                or not set(record["covers"]) <= set(accepts[kind]) \
                or res.get("tool_sha") != (TOOL_SHA_AT(record["commit"]) if tool_of(kind) == "c2_host"
                                           else TOOL_SHA_AT(record["commit"], tool_of(kind))):
            return False
        if record["result"] == "PASS":   # scope: everything this kind must check was checked and passed
            got = {c.get("id"): c.get("result") for c in res.get("checks", []) if isinstance(c, dict)}
            if any(got.get(c) != "PASS" for c in ALL_SCOPE[kind]):
                return False
        if kind in ALERT_KINDS and not alert_provenance(f, res, record["commit"]):
            return False
        if kind in EXIT_SCOPE and not exit_provenance(f, res, record["commit"]):
            return False
        # anyone who can write to the inbox can write such a file: it counts only when the user signed this exact
        # file (approval ledger line what = "evidence:<sha256>") after running the tool on the host
        if ATTEST_CHECK is None or ATTEST_CHECK(digest, ENV.fullmatch(record["env"]).group(1),
                                                record["commit"]) is not True:
            return False
        return kind
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return False


ARTIFACT_CHECK = verify_artifact   # replaceable in tests


def result_field(path, field):
    """One field of an inbox result file (already verified by ARTIFACT_CHECK), or None."""
    try:
        f = (INBOX / path).resolve()
        if INBOX.resolve() not in f.parents:
            return None
        res = json.loads(f.read_bytes())
        return res.get(field) if isinstance(res, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


RESULT_FIELD = result_field
APPROVER_KEY = ROOT / "registry" / "approver.pub"        # the user's Ed25519 public key (public by design)
APPROVALS = INBOX / "approvals" / "signed.jsonl"         # signed approvals, one JSON line each, append-only


ENV_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,40}")
VERSION = re.compile(r"[0-9a-f]{64}|[0-9a-f]{40}|[0-9a-f]{16}")   # 정의 지문(전체 sha256), 커밋, 옛 16자 줄(새로 만들지 않음)
MAX_DAYS = 90          # a signed approval or attestation lasts at most this long


def approval_message(seq, what, at, ref, scope, version, until):
    """The exact bytes the user signs (v2): one number, one decision (`what`: step, gate or evidence:<sha>), the
    environment it is limited to (`scope`, or "-" when no host is involved), the exact version of what is approved
    (`version`: the definition's digest, or the result's commit), the last day it is valid, date, chat message."""
    return json.dumps({"v": 2, "seq": seq, "what": what, "scope": scope, "version": version, "until": until,
                       "at": at, "ref": ref}, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def definition_version(item, plan=None):
    """Full sha256 (64 hex; a 16-hex cut can be collided by whoever writes both definitions) of what is being approved: the register entry without its moving parts (evidence, status,
    state, approval) plus the files it names (a step's plan, a gate's doc). Any change needs a new approval."""
    body = {k: v for k, v in item.items() if k not in ("evidence", "status", "state", "approval")}
    h = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode())
    for ref in (plan, item.get("doc")):
        if not isinstance(ref, str) or not ref:
            continue
        m = METHOD.fullmatch(ref)
        path = next((x for x in (m.group(1), m.group(4), m.group(5), m.group(6)) if x), None) if m else ref
        try:
            h.update((ROOT / path).read_bytes().replace(b"\r\n", b"\n"))
        except OSError:
            h.update(b"missing:" + ref.encode())      # an unreadable named file still changes nothing silently
    return h.hexdigest()


def _today():
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


def approver_key(key_path=None):
    """(public key bytes, cmsg ref) from registry/approver.pub: line 1 base64 Ed25519 key, line 2 `ref cmsg_…` = the
    chat message where the user posted this key's fingerprint. Changing the file is a security approval item."""
    import base64
    lines = Path(key_path or APPROVER_KEY).read_text(encoding="ascii").split()
    if len(lines) != 3 or lines[1] != "ref" or not CMSG.fullmatch(lines[2]):
        raise ValueError("approver.pub: <base64 key> ref <cmsg_…>")
    raw = base64.b64decode(lines[0], validate=True)
    if len(raw) != 32:
        raise ValueError("approver.pub: not an Ed25519 key")
    return raw, lines[2]


def approver_fingerprint(key_path=None):
    try:
        raw, ref = approver_key(key_path)
    except (OSError, ValueError):
        return None
    return hashlib.sha256(raw).hexdigest()[:16], ref


def _ledger(key_path, ledger):
    """(verified lines, count of lines that do not verify). Only lines signed by the user's key count at all, so a
    line anyone else appends can neither approve nor make a signed number ambiguous; bad lines are reported."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    raw, ref = approver_key(key_path)
    pin = os.environ.get("HQ_APPROVER_FP", "").strip()
    if pin != hashlib.sha256(raw).hexdigest()[:16]:      # not pinned by the user, or a different key: nothing counts
        raise ValueError("approver key not pinned (HQ_APPROVER_FP) or differs from the pin")
    pub = Ed25519PublicKey.from_public_bytes(raw)
    good, bad = [], 0
    for line in Path(ledger).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            x = json.loads(line)
        except (ValueError, RecursionError):  # 깊은 중첩도 검증 안 되는 줄로 셈 (센 줄을 승인으로 안 침)
            bad += 1
            continue
        if isinstance(x, dict) and _verified(pub, x):
            good.append(x)
        else:
            bad += 1
    return good, bad


def ledger_problems(key_path=None, ledger=None):
    """Lines that do not verify, and signed numbers used more than once (both void). None = cannot read."""
    try:
        good, bad = _ledger(key_path or APPROVER_KEY, ledger or APPROVALS)
    except (ImportError, OSError, ValueError, TypeError):
        return None
    nums = [x["seq"] for x in good]
    return {"unverified_lines": bad, "reused_numbers": sorted({n for n in nums if nums.count(n) > 1})}


def _verified(pub, x):
    from cryptography.exceptions import InvalidSignature
    import base64
    import datetime
    n = x.get("seq")
    s = lambda k: isinstance(x.get(k), str)   # noqa: E731
    if type(n) is not int or not s("what") or not (s("at") and DATE.fullmatch(x["at"])) \
            or not (s("ref") and CMSG.fullmatch(x["ref"])) or not s("sig") \
            or not (s("scope") and (x["scope"] == "-" or ENV_NAME.fullmatch(x["scope"]))) \
            or not (s("version") and VERSION.fullmatch(x["version"])) or not (s("until") and DATE.fullmatch(x["until"])):
        return False
    try:
        at, until = datetime.date.fromisoformat(x["at"]), datetime.date.fromisoformat(x["until"])
        if not at <= until <= at + datetime.timedelta(days=MAX_DAYS):
            return False
        pub.verify(base64.b64decode(x["sig"], validate=True),
                   approval_message(n, x["what"], x["at"], x["ref"], x["scope"], x["version"], x["until"]))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def ledger_check(n, what, *, scope, version, at=None, ref=None, today=None, key_path=None, ledger=None):
    """Signed approval number n approves exactly `what`, for environment `scope`, at version `version`, still valid
    today (and, when given, on date `at` citing chat `ref`). Only lines that verify under the user's pinned public
    key count; the AI never holds the private key (unlike the HMAC audit keys)."""
    try:
        seen, _ = _ledger(key_path or APPROVER_KEY, ledger or APPROVALS)
    except (ImportError, OSError, ValueError, TypeError):
        return False
    lines = [x for x in seen if x["seq"] == n]
    if len(lines) != 1:
        return False                                   # missing, or the user signed this number twice
    x = lines[0]
    today = today or _today()
    return x["what"] == what and x["scope"] == scope and x["version"] == version and \
        x["at"] <= today <= x["until"] and (at is None or x["at"] == at) and (ref is None or x["ref"] == ref)


def attest_check(digest, env, commit, today=None, key_path=None, ledger=None):
    """The user signed exactly one ledger line for this result file (what = "evidence:<sha256>"), for the environment
    it ran in and the commit it tested, not expired."""
    try:
        seen, _ = _ledger(key_path or APPROVER_KEY, ledger or APPROVALS)
    except (ImportError, OSError, ValueError, TypeError):
        return False
    today = today or _today()
    nums = [x["seq"] for x in seen]
    # any one unambiguous, user-signed line for this file, environment and commit that is valid today (a later
    # line renews an expired one; a line for another environment or commit never counts)
    return any(x["what"] == "evidence:" + digest and nums.count(x["seq"]) == 1 and x["scope"] == env
               and x["version"] == commit and x["at"] <= today <= x["until"] for x in seen)


# (approval number, what it approves) -> bool. Only when the user's public key is registered; else unverifiable.
SIGNED_CHECK = ledger_check if APPROVER_KEY.exists() else None
ATTEST_CHECK = attest_check if APPROVER_KEY.exists() else None     # digest -> bool; None = no real PASS possible
_FILES = None


def load(path=SOURCE):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def tracked_files():
    """Repository files (git ls-files; a plain walk if git is missing), for checking recheck patterns."""
    global _FILES
    if _FILES is None:
        try:
            out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard"], capture_output=True, text=True, timeout=30)
            _FILES = out.stdout.split() if out.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            _FILES = None
        if not _FILES:
            _FILES = [p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts]
    return _FILES


def _test_names(path):
    """{class: {methods}} of a test file, read with ast (nothing is imported or run)."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return {n.name: {m.name for m in n.body if isinstance(m, ast.FunctionDef)}
            for n in tree.body if isinstance(n, ast.ClassDef)}


def method_exists(method, tests_only=False):
    """A method names something that exists: a test file (and class/method in it), a dashboard tool or a doc.
    tests_only: only a test (synthetic evidence must be a test CI re-runs, never a document)."""
    if not isinstance(method, str):
        return False
    m = METHOD.fullmatch(method)
    if not m:
        return False
    if m.group(4) or m.group(5) or m.group(6):
        return not tests_only and (ROOT / (m.group(4) or m.group(5) or m.group(6))).exists()
    if not (ROOT / m.group(1)).exists():
        return False
    if not m.group(2):
        return True
    names = _test_names(m.group(1))
    if m.group(2) not in names or not any(n.startswith("test") for n in names[m.group(2)]):
        return False   # a class without tests is never run by CI (helper or base class)
    return not m.group(3) or (m.group(3).startswith("test") and m.group(3) in names[m.group(2)])


def record_errors(r):
    """Shape problems of one evidence record (empty list = fine)."""
    if not isinstance(r, dict) or set(r) != set(FIELDS):
        return ["record needs exactly " + ",".join(FIELDS)]
    e = []
    if r["level"] not in LEVELS:
        e.append("level")
    if r["result"] not in RESULTS:
        e.append("result")
    for k in ("env", "basis", "verifier"):
        if not isinstance(r[k], str) or not r[k].strip():
            e.append(k)
    if not isinstance(r["recheck"], list) or not r["recheck"] or not all(isinstance(p, str) and p for p in r["recheck"]):
        e.append("recheck must be a non-empty list of path patterns")
    else:
        files = tracked_files()
        dead = [p for p in r["recheck"] if not any(fnmatch.fnmatch(f, p) for f in files)]
        if dead:
            e.append("recheck pattern matches no file: " + ", ".join(dead))   # a typo would never go stale
    if not isinstance(r["covers"], list) or not all(isinstance(c, str) for c in r["covers"]):
        e.append("covers must be a list of check ids")
    if r["replaces"] is not None and (type(r["replaces"]) is not int or r["replaces"] < 0):
        e.append("replaces must be null or the index of an earlier FAIL record")
    if e:
        return e
    if r["level"] == "synthetic":
        if r["commit"] != "HEAD":
            e.append("synthetic commit must be HEAD (re-run by CI on every commit)")
        if not method_exists(r["method"], tests_only=True):
            e.append("synthetic method must be an existing test: %s" % r["method"])
    elif r["level"] == "real":
        if not SHA.fullmatch(r["commit"] if isinstance(r["commit"], str) else ""):
            e.append("real commit must be a 40-hex SHA")
        if not ENV.fullmatch(r["env"]):
            e.append("real env must be <environment>@<sha256 fingerprint>")
        if not ARTIFACT.fullmatch(r["basis"]):
            e.append("real basis must be ai-hq-inbox:<path>#<sha256> (the result file)")
        if not method_exists(r["method"]):
            e.append("real method must name an existing test, tool or procedure doc")
    elif r["level"] == "approval":
        if r["verifier"] != "user":
            e.append("approval records are the user's")
        if not APPROVAL_METHOD.fullmatch(r["method"] if isinstance(r["method"], str) else ""):
            e.append("approval method must be chat:cmsg_<id> or audit:<id>")
    return e


def valid(records):
    """Only well-formed records count; a malformed one is reported by errors() and never helps a gate."""
    return [r for r in records if not record_errors(r)] if isinstance(records, list) else []


def changed_since(commit):
    """Paths changed between commit and HEAD (None if git cannot tell -> treated as changed)."""
    if not isinstance(commit, str) or not SHA.fullmatch(commit):
        return None
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", "--no-renames", commit, "HEAD", "--"],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return None if out.returncode else [p for p in out.stdout.splitlines() if p]


def stale(r, changed=changed_since):
    """A real record whose recheck paths changed after its commit no longer counts."""
    if r["level"] != "real":
        return False
    files = changed(r["commit"])
    if files is None:
        return True
    return any(fnmatch.fnmatch(f, pat) for f in files for pat in r["recheck"])


def effective(records, verified=lambda r: True):
    """Valid records minus FAILs that a later valid and verified PASS of the same level names in `replaces`
    (history kept). Takes the raw evidence list once: indices in `replaces` refer to it."""
    if not isinstance(records, list):
        return []
    ok = [not record_errors(r) for r in records]
    replaced = set()
    for i, r in enumerate(records):
        if ok[i] and r["result"] == "PASS" and r["replaces"] is not None and r["replaces"] < i and verified(r):
            j = r["replaces"]
            if ok[j] and records[j]["result"] == "FAIL" and records[j]["level"] == r["level"] \
                    and set(records[j]["covers"]) <= set(r["covers"]) \
                    and (r["level"] != "real" or records[j]["env"] == r["env"]):   # re-tests what failed, same host
                replaced.add(j)
    return [r for i, r in enumerate(records) if ok[i] and i not in replaced]


def accepts_of(g):
    """{result kind: [checks it may prove]} a gate takes as real evidence ({} = no real method yet)."""
    a = (g or {}).get("accepts", {})
    return a if isinstance(a, dict) and all(isinstance(k, str) and isinstance(v, list) for k, v in a.items()) else {}


def record_status(r, changed=changed_since, envs=None, g=None):
    """PASS only when everything about the record can be checked now; else RECHECK/UNVERIFIED/its result."""
    if r["result"] != "PASS":
        return r["result"]
    if r["level"] == "real":
        name, fp = ENV.fullmatch(r["env"]).groups()
        known = (envs if isinstance(envs, dict) else {}).get(name)
        if not isinstance(known, dict) or known.get("fingerprint") != fp:
            return "RECHECK"          # the environment changed (or is unknown) since the check
        path, digest = ARTIFACT.fullmatch(r["basis"]).groups()
        acc = accepts_of(g)
        if not acc or not ARTIFACT_CHECK(path, digest, r, acc):
            return "UNVERIFIED"       # no result file of an accepted kind to back the claim
        if stale(r, changed):
            return "RECHECK"
    if r["level"] == "approval" and r["method"].startswith("audit:"):
        ok = SIGNED_CHECK is not None and SIGNED_CHECK(int(r["method"][6:]), (g or {}).get("id"), scope="-",
                                                       version=definition_version(g or {})) is True
        return "SIGNED" if ok else "UNVERIFIED"
    return "PASS"


def level_status(ev, level, changed=changed_since, envs=None, g=None):
    """ev = effective(...) records (never re-filtered here: replaces indices refer to the raw list)."""
    rs = [r for r in ev if r["level"] == level]
    states = [record_status(r, changed, envs, g) for r in rs]
    for s in ("FAIL", "SIGNED", "PASS", "RECHECK", "UNVERIFIED"):
        if s in states:
            return s
    return "NOT_RUN"


def gate_view(g, changed=changed_since, envs=None):
    ev = effective(g.get("evidence", []), lambda r: record_status(r, changed, envs, g) in ("PASS", "SIGNED"))
    v = {"id": g.get("id"), "kind": g.get("kind"), "status": g.get("status"), "required_for": list(g.get("required_for", [])),
         "checks": list(g.get("checks", [])), "synthetic": level_status(ev, "synthetic", changed, envs, g),
         "real": level_status(ev, "real", changed, envs, g), "approval": level_status(ev, "approval", changed, envs, g),
         "history": sum(1 for r in valid(g.get("evidence", [])) if r["result"] == "FAIL")}
    failing = "FAIL" in (v["synthetic"], v["real"], v["approval"])
    req = (g or {}).get("require", [])
    need_kinds = set(req) if isinstance(req, list) and all(isinstance(k, str) for k in req) else {None}
    passing = [r for r in ev if r["level"] == "real" and record_status(r, changed, envs, g) == "PASS"]
    real_envs = []
    # evidence from different environments is never combined: one environment must cover every check and kind
    for name in sorted({ENV.fullmatch(r["env"]).group(1) for r in passing}):
        rs = [r for r in passing if ENV.fullmatch(r["env"]).group(1) == name]
        ok = set(v["checks"]) <= {c for r in rs for c in r["covers"]}
        if need_kinds:
            have, digests = set(), {}
            for r in rs:
                path, digest = ARTIFACT.fullmatch(r["basis"]).groups()
                k = ARTIFACT_CHECK(path, digest, r, accepts_of(g))
                if isinstance(k, str):
                    have.add(k)
                    digests.setdefault(k, set()).add((path, digest))
            if "reboot" in need_kinds and "soak" in need_kinds:    # the reboot must follow one of these soak results
                soaks = {d for _, d in digests.get("soak", ())}
                if not any(RESULT_FIELD(p, "previous_sha256") in soaks for p, _ in digests.get("reboot", ())):
                    have.discard("reboot")
            ok = ok and need_kinds <= have                      # every required kind of result is there
        if ok:
            real_envs.append(name)
    v["real_envs"] = real_envs
    covers_all = bool(real_envs)
    approved = v["approval"] in ("PASS", "SIGNED")
    v["met"] = {
        "synthetic": not failing and v["synthetic"] == "PASS",
        "real": not failing and (approved if g.get("kind") == "approval" else v["real"] == "PASS" and covers_all),
        "signed": not failing and (v["approval"] == "SIGNED" if g.get("kind") == "approval"
                                   else v["real"] == "PASS" and covers_all),
    }
    v["closable"] = v["met"]["real"]
    v["covered"] = sorted({c for r in ev if r["level"] == "synthetic" and record_status(r, changed, envs, g) == "PASS"
                           for c in r["covers"] if c in v["checks"]}) if v["met"]["synthetic"] else []
    return v


def approval_ok(a, signed=False, what=None, version=None):
    """A step approval: {by: user, at: YYYY-MM-DD, ref: cmsg_…[, env: <environment>][, audit: <n>]}. Signed: the
    ledger line is this approval (date, message), for this environment and this exact version of the step."""
    keys = {"by", "at", "ref"} | ({k for k in ("audit", "env") if k in a} if isinstance(a, dict) else set())
    if not (isinstance(a, dict) and set(a) == keys and a["by"] == "user" and isinstance(a["at"], str)
            and DATE.fullmatch(a["at"]) and isinstance(a["ref"], str) and CMSG.fullmatch(a["ref"])
            and ("env" not in a or (isinstance(a["env"], str) and ENV_NAME.fullmatch(a["env"])))):
        return False
    if not signed:
        return True
    return type(a.get("audit")) is int and SIGNED_CHECK is not None and isinstance(a.get("env"), str) and \
        version is not None and SIGNED_CHECK(a["audit"], what, scope=a["env"], version=version,
                                             at=a["at"], ref=a["ref"]) is True


def _targets(d):
    steps = [s["id"] for s in d["cutover"]]
    acts = [a["id"] for a in d.get("activations", [])]
    return {f"{s}.{p}" for s in steps for p in POINTS} | set(acts)


def _parse(req):
    if not isinstance(req, str) or req.count("/") != 1:
        return None, None
    at, need = req.split("/")
    return at, need


def structure_errors(d):
    """The register's shape, checked before anything is judged (a malformed register opens nothing)."""
    if not isinstance(d, dict):
        return ["register must be an object"]
    out = []
    for key in ("gates", "checks", "cutover", "activations"):
        if not isinstance(d.get(key), list) or not all(isinstance(x, dict) for x in d[key]):
            out.append(key + " must be a list of objects")
    envs = d.get("environments", {})
    if not isinstance(envs, dict) or not all(isinstance(v, dict) and isinstance(v.get("fingerprint"), str)
                                             for v in envs.values()):
        out.append("environments must map names to {fingerprint: sha256}")
    if out:
        return out
    for g in d["gates"]:
        if not isinstance(g.get("id"), str) or g.get("kind") not in ("approval", "blocker", "verify") \
                or g.get("status") not in ("open", "closed") or not isinstance(g.get("evidence", []), list) \
                or not isinstance(g.get("checks", []), list) or not isinstance(g.get("required_for", []), list):
            out.append("gate %r needs id, kind, status and list evidence/checks/required_for" % g.get("id"))
        elif not all(isinstance(x, str) for x in g.get("checks", []) + g.get("required_for", [])):
            out.append("gate %r checks/required_for must be strings" % g.get("id"))
    for c in d["checks"]:
        if not isinstance(c.get("id"), str):
            out.append("check needs an id")
    for c in d["cutover"] + d["activations"]:
        if not isinstance(c.get("id"), str) or not isinstance(c.get("name"), str):
            out.append("cutover step / activation needs id and name")
    for a in d["activations"]:
        if not isinstance(a.get("after", []), list) or not all(isinstance(x, str) for x in a.get("after", [])):
            out.append("activation %r after must be a list of ids" % a.get("id"))
    for g in d["gates"]:
        acc = g.get("accepts", {})
        if not isinstance(acc, dict) or not all(isinstance(k, str) and isinstance(v, list) and all(isinstance(c, str) for c in v)
                                                for k, v in acc.items()):
            out.append("gate %r accepts must map result kinds to check lists" % g.get("id"))
        req = g.get("require", [])
        if not isinstance(req, list) or not all(isinstance(k, str) for k in req) or \
                (isinstance(acc, dict) and set(req) - set(acc)) or set(acc if isinstance(acc, dict) else {}) - set(ALL_SCOPE):
            out.append("gate %r require must list result kinds it accepts (known kinds only)" % g.get("id"))
    return out


def errors(d=None, changed=changed_since):
    """Everything wrong with the evidence in stages.json (empty list = consistent)."""
    d = load() if d is None else d
    out = structure_errors(d)
    if out:
        return out
    envs = d.get("environments", {})
    targets = _targets(d)
    checks = {c["id"] for c in d["checks"]}
    for g in d["gates"]:
        ev = g.get("evidence", [])
        for i, r in enumerate(ev):
            errs = record_errors(r)
            if not errs and set(r["covers"]) - set(g.get("checks", [])):
                errs = ["covers a check this gate does not carry"]
            if not errs and r["replaces"] is not None and not (r["replaces"] < i and isinstance(ev[r["replaces"]], dict)
                                                                   and ev[r["replaces"]].get("result") == "FAIL"):
                errs = ["replaces must name an earlier FAIL record"]
            out += ["%s evidence %d: %s" % (g["id"], i, e) for e in errs]
        reqs = g.get("required_for", [])
        for req in reqs:
            at, need = _parse(req)
            if at not in targets or need not in NEED:
                out.append("%s required_for %r is not <step.point|activation>/<synthetic|real|signed>" % (g["id"], req))
        acts_named = [r for r in reqs if _parse(r)[0] in {a["id"] for a in d["activations"]}]
        if g["kind"] == "approval" and acts_named and len(reqs) != 1:
            out.append("%s: an approval gate approves one thing (activation approvals never double as step approvals)"
                       % g["id"])
        if g["kind"] == "blocker" and not any(_parse(r)[0] in targets and _parse(r)[0][:1] == "C" for r in reqs):
            out.append("%s is a blocker but blocks no cutover point" % g["id"])   # 미해결 차단 0
        for c in g.get("checks", []):
            if c not in checks:
                out.append("%s names unknown check %s" % (g["id"], c))
        if g["status"] == "closed" and not gate_view(g, changed, envs)["closable"]:
            out.append("%s is closed without %s" % (g["id"], "a user approval record" if g["kind"] == "approval"
                                                     else "verified real PASS covering its checks"))
    audits = [r["method"] for g in d["gates"] for r in valid(g.get("evidence", []))
              if r["level"] == "approval" and r["method"].startswith("audit:")] + \
             ["audit:%s" % s["approval"]["audit"] for s in d["cutover"] if isinstance(s.get("approval"), dict)
              and "audit" in s["approval"]]
    for a in sorted({x for x in audits if audits.count(x) > 1}):
        out.append("signed approval %s is used for more than one thing" % a)   # one approval, one decision
    for g in d["gates"]:
        if set(c for v in accepts_of(g).values() for c in v) - set(g.get("checks", [])):
            out.append("%s accepts evidence for checks it does not carry" % g["id"])
    for c in d["checks"]:
        if not any(c["id"] in g.get("checks", []) for g in d["gates"]):
            out.append("check %s is not placed on any gate" % c["id"])
    views = [gate_view(g, changed, envs) for g in d["gates"]]
    for a in d["activations"]:
        if "approval" in a:
            out.append("%s: an activation is approved on its approval gate (<id>/signed), not inline" % a["id"])
        if not _approval_gates(views, a["id"]):
            out.append("%s has no approval gate required_for %s/signed" % (a["id"], a["id"]))
        if not isinstance(a.get("after", []), list) or set(a.get("after", [])) - {b["id"] for b in d["activations"]}:
            out.append("%s after must list activations" % a["id"])
    for step in d["cutover"]:
        if "plan" in step and not (isinstance(step["plan"], str) and method_exists(step["plan"])):
            out.append("%s plan must be an existing procedure doc or tool" % step["id"])
    for item in d["cutover"]:
        if item.get("approval") is not None and not approval_ok(item["approval"]):
            out.append("%s approval must be {by: user, at: YYYY-MM-DD, ref: cmsg_…[, env][, audit]} or null" % item["id"])
    for step in d["cutover"]:
        if step.get("state") not in ("todo", "active", "done"):
            out.append("%s state must be todo/active/done" % step["id"])
    for a in d["activations"]:
        if a.get("state") not in ("off", "on"):
            out.append("%s state must be off/on" % a["id"])
    if not out:
        r = readiness(d, changed, check=False)
        for s in r["cutover"]:
            if s["state"] in ("active", "done") and not s["may_start"]:
                out.append("%s is %s but may not start: %s" % (s["step"], s["state"], ", ".join(s["blocking"])))
            if s["state"] == "done" and (s["first_run_blocking"] or s["exit_gaps"]):
                out.append("%s is done with gaps: %s" % (s["step"], ", ".join(s["first_run_blocking"] + s["exit_gaps"])))
        for a in r["activations"]:
            if a["state"] == "on" and not a["may_activate"]:
                out.append("%s is on but may not be: %s" % (a["id"], ", ".join(a["blocking"])))
    return out


def synthetic_gaps(d=None, changed=changed_since):
    """C1 (synthetic integration) exit: no synthetic FAIL, and every verification item covered by a synthetic
    PASS record that names it (covers) on a gate that carries it."""
    d = load() if d is None else d
    views = [gate_view(g, changed, d.get("environments", {})) for g in d["gates"]]
    fails = [v["id"] + " 합성 FAIL" for v in views if v["synthetic"] == "FAIL"]
    missing = ["검증 " + c["id"] + " 합성 PASS 없음" for c in d["checks"]
               if not any(c["id"] in v["covered"] for v in views)]
    return fails + missing


def _approval_gates(views, act):
    return [v["id"] for v in views if v["kind"] == "approval" and act + "/signed" in v["required_for"]]


def _unmet(views, at, env=None):
    """Gates still needed at `at`. With env: real-level gates count only with evidence from that environment."""
    out = []
    for v in views:
        for req in v["required_for"]:
            point, need = _parse(req)
            if point != at:
                continue
            ok = v["met"].get(need, False)
            if ok and need in ("real", "signed") and v["kind"] != "approval" and env is not None:
                ok = env in v.get("real_envs", [])
            if not ok:
                out.append(v["id"])
    return out


def _env_split(views, at):
    """Real-level gates at `at` that are met, but in no single common environment (evidence mixed across hosts)."""
    sets = [set(v.get("real_envs", [])) for v in views for req in v["required_for"]
            if _parse(req)[0] == at and _parse(req)[1] in ("real", "signed") and v["kind"] != "approval"
            and v["met"].get(_parse(req)[1], False)]
    return bool(sets) and not set.intersection(*sets)


def readiness(d=None, changed=changed_since, check=True):
    """Per cutover step: may it start (entry), may it run for the first time (first_run), what is left before it
    may end (exit_gaps); per activation: may it be switched on. Never more than the evidence shows."""
    d = load() if d is None else d
    if structure_errors(d):
        return {"cutover": [], "activations": [], "broken": ["명부 형식 오류"]}
    envs = d.get("environments", {})
    views = [gate_view(g, changed, envs) for g in d["gates"]]
    broken = errors(d, changed) if check else []   # an inconsistent register opens nothing
    ids = [s["id"] for s in d["cutover"]]
    known = _targets(d)
    orphan = [v["id"] for v in views for req in v["required_for"] if _parse(req)[0] not in known]
    steps, prev_done = [], True
    for n, step in enumerate(d["cutover"]):
        sid = step["id"]
        appr = step.get("approval")
        env = appr.get("env") if isinstance(appr, dict) else None
        blocking = ([] if prev_done else [ids[n - 1] + " 미완료"]) + _unmet(views, sid + ".entry", env if n else None) \
            + orphan
        if "plan" in step and not method_exists(step["plan"]):
            blocking.append(sid + " 시험 계획 없음")
        if n and not approval_ok(appr, signed=n >= 2, what=sid, version=definition_version(step, step.get("plan"))):
            blocking.append(sid + (" 서명 승인 없음" if n >= 2 else " 사용자 승인 없음"))
        elif n and not (isinstance(envs, dict) and env in envs):
            blocking.append(sid + " 승인 환경 미지정·미등록")   # a real step is approved for one registered host
        if broken:
            blocking.append("명부 오류 %d건" % len(broken))
        first = _unmet(views, sid + ".first_run", env if n else None)
        gaps = _unmet(views, sid + ".exit", env if n else None) + (synthetic_gaps(d, changed) if n == 0 else [])
        steps.append({"step": sid, "name": step["name"], "state": step.get("state", "todo"), "may_start": not blocking,
                      "blocking": blocking, "may_run": not blocking and not first, "first_run_blocking": first,
                      "exit_gaps": gaps})
        prev_done = step.get("state") == "done" and not blocking and not first and not gaps
    acts = []
    for a in d["activations"]:
        blocking = _unmet(views, a["id"]) + [x + " 먼저" for x in a.get("after", [])
                                              if next((b for b in d["activations"] if b["id"] == x), {}).get("state") != "on"]
        if not _approval_gates(views, a["id"]):
            blocking.append(a["id"] + " 승인 관문 없음")   # every switch-on needs a signed user approval gate
        if _env_split(views, a["id"]):
            blocking.append(a["id"] + " 실제 증거 환경이 서로 다름")
        if broken:
            blocking.append("명부 오류 %d건" % len(broken))
        acts.append({"id": a["id"], "name": a["name"], "state": a.get("state", "off"), "may_activate": not blocking,
                     "blocking": blocking})
    return {"cutover": steps, "activations": acts, "broken": broken}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    d = load()
    views = [gate_view(g, envs=d.get("environments", {})) for g in d["gates"]]
    out = {"errors": errors(d), "gates": views, **readiness(d)}
    if "--json" in argv:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 1 if out["errors"] else 0
    for e in out["errors"]:
        print("오류:", e)
    fp = approver_fingerprint()
    print("서명 승인 공개 키: %s" % ("없음 (서명 승인·실제 증거 확인 불가)" if fp is None else
                                 "지문 %s · 사용자 등록 %s — 채팅의 지문과 같은지 사용자가 확인" % fp))
    if fp is not None:
        lp = ledger_problems()
        print("서명 장부: %s" % ("못 읽음 (지문 고정값과 다르거나 장부 없음)" if lp is None else
                             "확인 안 되는 줄 %(unverified_lines)d개 · 두 번 쓴 번호 %(reused_numbers)s" % lp))
    print("관문 | 종류 | 상태 | 합성 | 실제 | 승인 | 필요 시점")
    for v in views:
        print(" | ".join([v["id"], v["kind"], v["status"], v["synthetic"], v["real"], v["approval"],
                          ",".join(v["required_for"]) or "-"]))
    for s in out["cutover"]:
        print("%s %s [%s]: 진입 %s%s · 최초 실행 %s%s · 종료 전 남음 %s" % (
            s["step"], s["name"], s["state"], "가능" if s["may_start"] else "대기",
            "" if not s["blocking"] else " (" + ", ".join(s["blocking"]) + ")",
            "가능" if s["may_run"] else "대기", "" if not s["first_run_blocking"] else " (" + ", ".join(s["first_run_blocking"]) + ")",
            ", ".join(s["exit_gaps"]) or "없음"))
    for a in out["activations"]:
        print("활성화 %s %s [%s]: %s%s" % (a["id"], a["name"], a["state"], "가능" if a["may_activate"] else "대기",
                                       "" if not a["blocking"] else " (" + ", ".join(a["blocking"]) + ")"))
    return 1 if out["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
