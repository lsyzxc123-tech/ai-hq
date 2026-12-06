"""Phase 8 관문 증거 판정 (Claude, 2026-12-07).

단일 원본 = registry/stages.json. 관문마다 `evidence` 목록(증거 기록)과 `required_by`(그 관문이 닫혀야 시작할 수
있는 운영 전환 단계)를 두고, 이 파일은 읽어서 판정만 한다 (쓰지 않음).

증거 기록 칸: level(synthetic 합성 / real 실제 운영 / approval 사용자 승인) · result(PASS/FAIL/NOT_RUN) · commit ·
env · method · basis · verifier · recheck. 규칙:
  - NOT_RUN 은 PASS 로 세지 않는다. FAIL 이 하나라도 있으면 그 수준은 FAIL.
  - 합성 PASS 와 실제 PASS 는 따로 센다. 합성 PASS 만으로는 관문을 닫지 못한다.
  - 합성 기록의 commit 은 "HEAD" = CI 가 매 커밋 다시 돌림 (method 의 시험이 실제로 있어야 함).
  - 실제 기록의 commit 은 40자 SHA. recheck 경로가 그 커밋 뒤에 바뀌었으면 '재검증 필요' 로 PASS 에서 뺀다.
  - 닫힌(closed) 관문: approval 은 승인 기록, blocker·verify 는 실제 PASS 가 있어야 한다.

운영 전환 단계(cutover): C1 합성 통합 검증 → C2 실제 호스트 격리 검증 → C3 제한적 시범 운영 → C4 최종 운영 전환.
단계 n 을 시작하려면 앞 단계가 끝나고, required_by 가 n 이하인 관문이 모두 닫히고, 그 단계의 사용자 승인 기록이 있어야 한다.

실행:
  python dashboard/gates.py            # 표 (관문·합성·실제·필요 단계) + 전환 준비 상태
  python dashboard/gates.py --json     # 같은 내용 JSON
"""
import ast
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "registry" / "stages.json"
LEVELS = ("synthetic", "real", "approval")
RESULTS = ("PASS", "FAIL", "NOT_RUN")
FIELDS = ("level", "result", "commit", "env", "method", "basis", "verifier", "recheck", "covers")
DATE = re.compile(r"20\d\d-\d\d-\d\d")
SHA = re.compile(r"[0-9a-f]{40}")
METHOD = re.compile(r"(tests/test_[a-z0-9_]+\.py)(?::([A-Za-z0-9_]+)(?:\.([A-Za-z0-9_]+))?)?|(dashboard/[a-z0-9_]+\.py)|(docs/[A-Za-z0-9_.-]+\.md)")


def load(path=SOURCE):
    return json.loads(Path(path).read_text(encoding="utf-8"))


_FILES = None


def tracked_files():
    """Repository files (git ls-files; a plain walk if git is missing), for checking recheck patterns."""
    global _FILES
    if _FILES is None:
        try:
            out = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, timeout=30)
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
    if m.group(4) or m.group(5):
        return not tests_only and (ROOT / (m.group(4) or m.group(5))).exists()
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
    if r["level"] == "synthetic":
        if r["commit"] != "HEAD":
            e.append("synthetic commit must be HEAD (re-run by CI on every commit)")
        if not method_exists(r["method"], tests_only=True):
            e.append("synthetic method must be an existing test: %s" % r["method"])
    elif r["level"] == "real":
        if not isinstance(r["commit"], str) or not SHA.fullmatch(r["commit"]):
            e.append("real commit must be a 40-hex SHA")
        if r["env"] in ("ci", "synthetic", "local") or (isinstance(r["env"], str) and r["env"].startswith("ci ")):
            e.append("real env must name the real host")
        if not method_exists(r["method"]):
            e.append("real method must name an existing test, tool or procedure doc")
    elif r["level"] == "approval":
        if r["verifier"] != "user":
            e.append("approval records are the user's")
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
                             capture_output=True,
                             text=True, timeout=30)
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


def level_status(records, level, changed=changed_since):
    rs = [r for r in records if r["level"] == level]
    if any(r["result"] == "FAIL" for r in rs):
        return "FAIL"
    if any(r["result"] == "PASS" and not stale(r, changed) for r in rs):
        return "PASS"
    if any(r["result"] == "PASS" for r in rs):
        return "RECHECK"
    return "NOT_RUN"


def gate_view(g, changed=changed_since):
    ev = valid(g.get("evidence", []))
    v = {"id": g.get("id"), "kind": g.get("kind"), "status": g.get("status"), "required_by": g.get("required_by"),
         "checks": list(g.get("checks", [])), "synthetic": level_status(ev, "synthetic", changed),
         "real": level_status(ev, "real", changed), "approval": level_status(ev, "approval", changed)}
    # Any FAIL (synthetic included: a regression) keeps the gate from closing.
    failing = "FAIL" in (v["synthetic"], v["real"], v["approval"])
    v["closable"] = not failing and (v["approval"] == "PASS" if g.get("kind") == "approval" else v["real"] == "PASS")
    # Checks this gate proves in synthetic: a PASS record that names the check (covers) and nothing failing.
    v["covered"] = sorted({c for r in ev if r["level"] == "synthetic" and r["result"] == "PASS"
                           for c in r["covers"] if c in v["checks"]}) if v["synthetic"] == "PASS" else []
    return v


def approval_ok(a):
    """A cutover step approval: {"by": "user", "at": "YYYY-MM-DD", "ref": where the user said it}."""
    return (isinstance(a, dict) and set(a) == {"by", "at", "ref"} and a["by"] == "user"
            and isinstance(a["at"], str) and DATE.fullmatch(a["at"]) is not None
            and isinstance(a["ref"], str) and a["ref"].strip() != "")


def structure_errors(d):
    """The register's shape, checked before anything is judged (a malformed register opens nothing)."""
    if not isinstance(d, dict):
        return ["register must be an object"]
    out = []
    for key in ("gates", "checks", "cutover"):
        if not isinstance(d.get(key), list) or not all(isinstance(x, dict) for x in d[key]):
            out.append(key + " must be a list of objects")
    if out:
        return out
    for g in d["gates"]:
        if not isinstance(g.get("id"), str) or g.get("kind") not in ("approval", "blocker", "verify") \
                or g.get("status") not in ("open", "closed") or not isinstance(g.get("evidence", []), list) \
                or not isinstance(g.get("checks", []), list):
            out.append("gate %r needs id, kind, status and list evidence/checks" % g.get("id"))
    for c in d["checks"]:
        if not isinstance(c.get("id"), str):
            out.append("check needs an id")
    for c in d["cutover"]:
        if not isinstance(c.get("id"), str) or not isinstance(c.get("name"), str):
            out.append("cutover step needs id and name")
    return out


def errors(d=None, changed=changed_since):
    """Everything wrong with the evidence in stages.json (empty list = consistent)."""
    d = load() if d is None else d
    out = structure_errors(d)
    if out:
        return out
    steps = [c["id"] for c in d["cutover"]]
    checks = {c["id"] for c in d["checks"]}
    for g in d["gates"]:
        for i, r in enumerate(g.get("evidence", [])):
            errs = record_errors(r)
            if not errs:
                errs = ["covers a check this gate does not carry"] if set(r["covers"]) - set(g.get("checks", [])) else []
            out += ["%s evidence %d: %s" % (g["id"], i, e) for e in errs]
        if g.get("required_by") is not None and g["required_by"] not in steps:
            out.append("%s required_by unknown step" % g["id"])
        if g["kind"] == "blocker" and g.get("required_by") is None:
            out.append("%s is a blocker but blocks no cutover step" % g["id"])   # 미해결 차단 조건 0
        for c in g.get("checks", []):
            if c not in checks:
                out.append("%s names unknown check %s" % (g["id"], c))
        if g["status"] == "closed" and not gate_view(g, changed)["closable"]:
            out.append("%s is closed without %s" % (g["id"], "an approval record" if g["kind"] == "approval"
                                                     else "real PASS evidence"))
    for c in d["checks"]:
        if not any(c["id"] in g.get("checks", []) for g in d["gates"]):
            out.append("check %s is not placed on any gate" % c["id"])
    for step in d["cutover"]:
        if step.get("approval") is not None and not approval_ok(step["approval"]):
            out.append("%s approval must be {by: user, at: YYYY-MM-DD, ref} or null" % step["id"])
        if step.get("state") not in ("todo", "active", "done"):
            out.append("%s state must be todo/active/done" % step["id"])
    if not out:
        for r in readiness(d, changed, check=False):
            if r["state"] in ("active", "done") and not r["may_start"]:
                out.append("%s is %s but may not start: %s" % (r["step"], r["state"], ", ".join(r["blocking"])))
            if r["state"] == "done" and r["exit_gaps"]:
                out.append("%s is done with gaps: %s" % (r["step"], ", ".join(r["exit_gaps"])))
    return out


def synthetic_gaps(d=None, changed=changed_since):
    """C1 (synthetic integration) is complete when no gate has a synthetic FAIL and every verification item is
    covered by a synthetic PASS record that names it (covers) on a gate that carries it."""
    d = load() if d is None else d
    views = [gate_view(g, changed) for g in d["gates"]]
    fails = [v["id"] + " 합성 FAIL" for v in views if v["synthetic"] == "FAIL"]
    missing = ["검증 " + c["id"] + " 합성 PASS 없음" for c in d["checks"]
               if not any(c["id"] in v["covered"] for v in views)]
    return fails + missing


def readiness(d=None, changed=changed_since, check=True):
    """Per cutover step: may it start, and what blocks it. A step starts only when the step before is done,
    every gate it requires (required_by at or before it) is closed with evidence, and (after C1) the user
    approved it. C1 is done only without synthetic gaps. Never more than the evidence shows."""
    d = load() if d is None else d
    shape = structure_errors(d)
    if shape:
        steps = d.get("cutover") if isinstance(d, dict) and isinstance(d.get("cutover"), list) else []
        return [{"step": str(s.get("id")) if isinstance(s, dict) else "?", "name": "", "state": "todo",
                 "may_start": False, "blocking": ["명부 형식 오류"], "exit_gaps": []} for s in steps]
    views = [gate_view(g, changed) for g in d["gates"]]
    steps = d["cutover"]
    ids = [s["id"] for s in steps]
    broken = errors(d, changed) if check else []   # an inconsistent register opens nothing
    out, prev_done = [], True
    for n, step in enumerate(steps):
        blocking = [] if prev_done else [ids[n - 1] + " 미완료"]
        blocking += [v["id"] for v in views if (v["required_by"] in ids[:n + 1] or
                     v["required_by"] is not None and v["required_by"] not in ids)   # unknown step blocks all
                     and (v["status"] != "closed" or not v["closable"])]
        if n and not approval_ok(step.get("approval")):
            blocking.append(step["id"] + " 사용자 승인 없음")
        if broken:
            blocking.append("명부 오류 %d건" % len(broken))
        exit_gaps = synthetic_gaps(d, changed) if n == 0 else []
        out.append({"step": step["id"], "name": step["name"], "state": step.get("state", "todo"),
                    "may_start": not blocking, "blocking": blocking, "exit_gaps": exit_gaps})
        prev_done = step.get("state") == "done" and not blocking and not exit_gaps
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    d = load()
    views = [gate_view(g) for g in d["gates"]]
    out = {"errors": errors(d), "gates": views, "cutover": readiness(d)}
    if "--json" in argv:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 1 if out["errors"] else 0
    for e in out["errors"]:
        print("오류:", e)
    print("관문 | 종류 | 상태 | 합성 | 실제 | 승인 | 필요 단계 | 검증 항목")
    for v in views:
        print(" | ".join([v["id"], v["kind"], v["status"], v["synthetic"], v["real"], v["approval"],
                          v["required_by"] or "-", ",".join(v["checks"]) or "-"]))
    for s in out["cutover"]:
        print("%s %s [%s]: %s%s%s" % (s["step"], s["name"], s["state"], "시작 가능" if s["may_start"] else "대기",
                                      "" if not s["blocking"] else " — 막힘 " + ", ".join(s["blocking"]),
                                      "" if not s["exit_gaps"] else " — 끝내려면 " + ", ".join(s["exit_gaps"])))
    return 1 if out["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
