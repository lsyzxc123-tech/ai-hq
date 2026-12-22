"""확인 약속 장부 (격리 시제품, 읽기 전용).

"머지 뒤 첫 회차 확인" 같은 약속이 닫히지 않고 남는 문제(로드맵에 `- [ ] … 확인` 줄이 쌓임)를 잡는다.
약속 한 줄 = 무엇을·언제까지·어떻게 확인하는지(probe). 기한이 지나면 근거(facts)로만 판정한다.

- 판정: PASS(근거 확인) · FAIL(근거가 반대) · WAIT(기한 전) · OVERDUE(기한 지났는데 근거 없음) · UNKNOWN(근거를 못 읽음).
  근거가 없으면 PASS 로 올리지 않는다. 조회 실패는 FAIL 이 아니라 UNKNOWN.
- probe 종류: pr_merged(저장소·번호) · file_exists(저장소·경로) · manual(사람·AI 가 closed 칸에 근거를 적어 닫음)
  · manual_proof(매뉴얼 증명 칸 — manuals.py. 매뉴얼 id·params·선택 only 로 그 매뉴얼의 기계 증거 전부를 근거로 판정.
    근거가 반대(CI 실패·결과 FAIL·지문 다름)면 기한과 상관없이 FAIL).
- 이 장부의 어떤 칸도 승인·실행의 근거가 아니다 (effect=none). 예약·워크플로·대시보드에 연결돼 있지 않다.
- 공개 저장소라 장부에 비공개 수치·종목·비밀값을 적지 않는다.

실행: python prototype/followup/promises.py check            (장부 형식 검사, 틀리면 종료 1)
      python prototype/followup/promises.py show             (판정표. pr_merged 는 gh, file_exists 는 옆 폴더)
      python prototype/followup/promises.py scan             (로드맵의 미등록 '확인' 줄 목록)
"""
import json
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ = HERE.parent.parent
LEDGER = HERE / "promises.json"
OWNER = "lsyzxc123-tech"
KST = timezone(timedelta(hours=9))
KINDS = ("pr_merged", "file_exists", "manual", "manual_proof")
VERDICTS = ("PASS", "FAIL", "WAIT", "OVERDUE", "UNKNOWN")
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{2,40}")
REPO_RE = re.compile(r"[\w.-]{1,60}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
OPEN_RE = re.compile(r"^- \[ \] (.*)$")
WORD = "확인"
TAG = "[확인 필요]"   # 추정 표시 태그는 확인 약속이 아님


def _date(s):
    if not isinstance(s, str) or not DATE_RE.fullmatch(s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def check(doc):
    """장부 형식 검사 → 문제 목록(빈 목록 = 통과)."""
    bad = []
    if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
        return ["items 목록 없음"]
    seen = set()
    for i, it in enumerate(doc["items"]):
        tag = f"{i + 1}번째"
        if not isinstance(it, dict):
            bad.append(f"{tag}: 객체가 아님")
            continue
        pid = it.get("id")
        if not isinstance(pid, str) or not ID_RE.fullmatch(pid):
            bad.append(f"{tag}: id 모양 틀림")
        elif pid in seen:
            bad.append(f"{tag}: id 중복 {pid}")
        else:
            seen.add(pid)
        if not isinstance(it.get("what"), str) or not it["what"].strip():
            bad.append(f"{tag}: what 없음")
        if _date(it.get("due")) is None:
            bad.append(f"{tag}: due 는 YYYY-MM-DD")
        p = it.get("probe")
        if not isinstance(p, dict) or p.get("kind") not in KINDS:
            bad.append(f"{tag}: probe.kind 는 {'·'.join(KINDS)}")
            continue
        if p["kind"] in ("pr_merged", "file_exists") and not (isinstance(p.get("repo"), str) and REPO_RE.fullmatch(p["repo"])):
            bad.append(f"{tag}: probe.repo 없음")
        if p["kind"] == "pr_merged" and not (type(p.get("number")) is int and p["number"] > 0):
            bad.append(f"{tag}: probe.number 는 양의 정수")
        if p["kind"] == "file_exists":
            path = p.get("path")
            if not isinstance(path, str) or not path or path.startswith(("/", "\\")) or ".." in Path(path).parts:
                bad.append(f"{tag}: probe.path 는 저장소 안 상대 경로")
        if p["kind"] == "manual_proof":
            import manuals
            if not isinstance(p.get("manual"), str):
                bad.append(f"{tag}: probe.manual 없음")
            else:
                bad += [f"{tag}: {b}" for b in manuals.check_params(p["manual"], p.get("params"), p.get("only"))]
        c = it.get("closed")
        if c is not None:
            if not isinstance(c, dict) or c.get("verdict") not in ("PASS", "FAIL") or _date(c.get("at")) is None \
                    or not isinstance(c.get("evidence"), str) or not c["evidence"].strip():
                bad.append(f"{tag}: closed 는 verdict(PASS·FAIL)·at·evidence 셋 다")
    return bad


def judge(item, fact, today):
    """한 줄 판정 → (판정, 이유). fact: True(근거 확인) · False(근거가 반대) · None(못 읽음)."""
    due = _date(item.get("due"))
    c = item.get("closed")
    if isinstance(c, dict) and c.get("verdict") in ("PASS", "FAIL") and str(c.get("evidence") or "").strip():
        return c["verdict"], "닫힘: " + str(c["evidence"])[:80]
    kind = (item.get("probe") or {}).get("kind")
    if fact == "BAD":
        return "FAIL", "근거가 반대"
    if kind != "manual" and fact is True:
        return "PASS", "근거 확인"
    if due is None:
        return "UNKNOWN", "기한을 못 읽음"
    if today <= due:
        return "WAIT", f"기한 {due.isoformat()} 전"
    if kind == "manual":
        return "OVERDUE", "기한 지남, 닫은 근거 없음"
    if fact is None:
        return "UNKNOWN", "기한 지남, 근거 조회 실패"
    return "OVERDUE", "기한 지남, 근거 없음"


def gh_merged(repo, number):
    """PR 머지 여부 → True·False·None(못 읽음)."""
    try:
        r = subprocess.run(["gh", "api", f"repos/{OWNER}/{repo}/pulls/{number}"], capture_output=True, text=True, timeout=30)
        d = json.loads(r.stdout)
        return bool(d["merged"]) if r.returncode == 0 and "merged" in d else None
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def file_there(repo, path, root=None):
    """옆 폴더(같은 부모 아래 저장소)에서 파일 존재 → True·False·None(저장소 폴더 없음)."""
    base = (Path(root) if root else HQ.parent) / repo
    if not base.is_dir():
        return None
    target = (base / path).resolve()
    try:
        target.relative_to(base.resolve())
    except ValueError:
        return None
    return target.is_file()


def gh_ci(repo, sha):
    """커밋의 확인(check run) 전부 성공 → True · 실패가 하나라도 있음 → 'BAD' · 없거나 진행 중 → False · 조회 실패 → None."""
    try:
        r = subprocess.run(["gh", "api", f"repos/{OWNER}/{repo}/commits/{sha}/check-runs?per_page=100"],
                           capture_output=True, text=True, timeout=30)
        runs = json.loads(r.stdout)["check_runs"] if r.returncode == 0 else None
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None
    if not isinstance(runs, list):
        return None
    if any(c.get("status") == "completed" and c.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required") for c in runs):
        return "BAD"
    if not runs or any(c.get("status") != "completed" for c in runs):
        return False
    return True


def file_read(repo, path, root=None):
    """옆 폴더 파일 내용 → bytes · False(파일 없음) · None(저장소 폴더 없음·경로 이상)."""
    base = (Path(root) if root else HQ.parent) / repo
    if not base.is_dir():
        return None
    target = (base / path).resolve()
    try:
        target.relative_to(base.resolve())
    except ValueError:
        return None
    return target.read_bytes() if target.is_file() else False


def probe(item, merged=gh_merged, exists=file_there, ci=gh_ci, read=file_read):
    p = item.get("probe") or {}
    if p.get("kind") == "manual_proof":
        import manuals
        return manuals.proof_fact(p.get("manual"), p.get("params"), p.get("only"),
                                  {"merged": merged, "exists": exists, "ci": ci, "read": read})
    if p.get("kind") == "pr_merged":
        return merged(p.get("repo"), p.get("number"))
    if p.get("kind") == "file_exists":
        return exists(p.get("repo"), p.get("path"))
    return None


def table(doc, today, merged=gh_merged, exists=file_there, ci=gh_ci, read=file_read):
    """장부 전체 판정 → {'rows': [...], 'counts': {...}, 'effect': 'none'}. 닫힌 줄은 조회하지 않는다."""
    rows = []
    for it in doc.get("items", []):
        fact = None if isinstance(it.get("closed"), dict) else probe(it, merged, exists, ci, read)
        v, why = judge(it, fact, today)
        rows.append({"id": it.get("id"), "what": it.get("what"), "due": it.get("due"), "verdict": v, "why": why,
                     "source": it.get("source", "")})
    order = {"OVERDUE": 0, "UNKNOWN": 1, "FAIL": 2, "WAIT": 3, "PASS": 4}
    rows.sort(key=lambda r: (order[r["verdict"]], str(r["due"]), str(r["id"])))
    return {"rows": rows, "counts": {v: sum(1 for r in rows if r["verdict"] == v) for v in VERDICTS}, "effect": "none"}


def scan(roadmap_text, doc=None):
    """로드맵에서 아직 안 닫힌 '확인' 줄 중 장부에 없는 것 → [{'line': 줄 번호, 'section': 단계, 'text': 앞 100자}].
    장부 항목의 source 가 'roadmap:' + 줄 글 앞부분과 같으면 등록된 것으로 본다."""
    known = {str(it.get("source", ""))[len("roadmap:"):].strip() for it in (doc or {}).get("items", [])
             if str(it.get("source", "")).startswith("roadmap:")}
    known.discard("")
    out, section = [], ""
    for n, ln in enumerate(roadmap_text.splitlines(), 1):
        if ln.startswith("## ") or ln.startswith("### "):
            section = ln.lstrip("# ").strip()
            continue
        m = OPEN_RE.match(ln)
        if not m or WORD not in m.group(1).replace(TAG, ""):
            continue
        text = m.group(1).strip()
        if any(text.startswith(k) for k in known):
            continue
        out.append({"line": n, "section": section, "text": text[:100]})
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else "show"
    doc = json.loads(LEDGER.read_text(encoding="utf-8"))
    if cmd == "check":
        bad = check(doc)
        for b in bad:
            print("틀림:", b)
        print(f"확인 약속 {len(doc.get('items', []))}줄, 문제 {len(bad)}개")
        return 1 if bad else 0
    if cmd == "scan":
        found = scan((HQ / "roadmap.md").read_text(encoding="utf-8"), doc)
        for f in found:
            print(f"{f['line']}: [{f['section'][:30]}] {f['text']}")
        print(f"장부에 없는 '확인' 줄 {len(found)}개")
        return 0
    if cmd == "show":
        print(json.dumps(table(doc, datetime.now(KST).date()), ensure_ascii=False, indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
