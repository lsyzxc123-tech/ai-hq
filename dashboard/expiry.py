"""승인 만료·대상 버전 묶기 (decisions.csv 의 '승인' 줄).

규칙 (헌장 8: 승인은 행동·대상·버전·한도에 묶이고, 바뀌면 다시 받는다. 침묵은 승인 아님):
- 승인 버튼은 누른 시각(at)·누를 때 화면에 보인 PR head SHA(head)·만료 시각(expires, 기본 누른 뒤 72시간)을 줄에 남긴다.
- 아직 처리 안 된 승인(`처리 대기`·`예약`)이 아래 중 하나면 **자동 무효** — 줄을 고치지 않고 계산만 한다 (상태: 만료 / 대상 바뀜).
  1) 만료 시각이 지남  2) PR 의 지금 head 가 승인 때 head 와 다름 (확인 못 하면 시간만 본다)
- 무효가 되면 화면에 승인·보류 버튼이 다시 나온다 → 사용자가 새로 눌러야 한다. 처리하는 Claude 는 머지 전에 `check` 를 통과해야 한다.
- 재사용 방지: 한 번 처리됨·막힘이 된 줄은 다시 열리지 않는다 (같은 PR 을 또 승인하려면 새 줄이 필요). 줄은 덧붙이기만 한다.
- `보류`는 실행할 일이 없어 만료가 없다.

- 화면 표시(effective)와 실행 허용(check)은 다르다. 화면은 확인 못 한 칸이 있어도 지난 기록을 보여 주지만,
  check 는 하나라도 확인 못 하면 막는다 (fail-closed): 묶인 head 없음·만료 시각 못 읽음·PR 지금 head 못 읽음·
  PR 이 열려 있지 않음(머지·닫힘 = 이미 쓴 승인)·--head 가 지금 head 와 다름.
- check 는 승인을 만든 줄이 사람 줄(source 사이트·사용자(채팅)·claude.ai)인지 보고(Claude 가 쓴 줄은 승인 아님),
  승인 뒤 본사 rules/·registry/units.yaml, 그 저장소 CLAUDE.md·.claude/rules 가 main 에서 바뀌었으면 막는다 (확인 못 해도 막음).
- rebind 는 새 head 가 '묶인 head + main 커밋'의 합치기 커밋이고, 합치기 전후 PR 의 바뀐 내용(파일·줄)이 같을 때만 허용한다
  (충돌 해결로 내용이 바뀌거나 GitHub 에서 확인 못 하면 거부 → 새 승인).

실행:
  python dashboard/expiry.py check <저장소> <PR번호> [--head <머지할 SHA>]   # 유효하면 0, 아니면 1 (머지 직전에 돌림)
  python dashboard/expiry.py list                                      # 열린 승인의 지금 상태
  python dashboard/expiry.py rebind <저장소> <PR번호> --head <새 SHA> --note "<이유>"   # main 합치기 같은 Claude 의 기계적 커밋만 (만료는 늘리지 않음)
"""
import argparse
import csv
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PATH = HERE / "decisions.csv"
OWNER = "lsyzxc123-tech"
COLUMNS = ["at", "repo", "number", "decision", "status", "note", "source", "head", "expires"]
TTL_HOURS = 72          # 버튼 승인 유효 시간
RESERVED_DAYS = 3       # 예약 승인: 처리일 0시(KST)부터 이만큼 (승인처리.md: 처리일 + 2일 넘기면 막힘)
OPEN_STATES = ("처리 대기", "예약")
KST = timezone(timedelta(hours=9))
FMT = "%Y-%m-%dT%H:%M:%SZ"
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def parse(ts):
    try:
        return datetime.strptime(ts, FMT).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def fmt(dt):
    return dt.astimezone(timezone.utc).strftime(FMT)


def default_expires(now=None, hours=TTL_HOURS):
    return fmt((now or datetime.now(timezone.utc)) + timedelta(hours=hours))


def read(path=PATH):
    if not path.exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def last_by_pr(rows):
    last = {}
    for r in rows:
        last[(r.get("repo"), str(r.get("number")))] = r
    return last


def bound_head(row):
    """줄에 묶인 head. head 칸이 없으면 예전 예약 줄의 note 'head abc1234' 를 본다."""
    h = (row.get("head") or "").strip().lower()
    if SHA_RE.match(h):
        return h
    m = re.search(r"head ([0-9a-f]{7,40})", row.get("note") or "")
    return m.group(1) if m else ""


def expires_at(row):
    e = parse((row.get("expires") or "").strip())
    if e:
        return e
    at = parse(row.get("at"))
    if (row.get("status") or "") == "예약":
        m = re.search(r"처리일 (\d{4}-\d\d-\d\d)", row.get("note") or "")
        if m:
            day = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=KST)
            return (day + timedelta(days=RESERVED_DAYS)).astimezone(timezone.utc)
    return at + timedelta(hours=TTL_HOURS) if at else None


def same_head(a, b):
    a, b = (a or "").lower(), (b or "").lower()
    return bool(a and b and (a.startswith(b) or b.startswith(a)))


def effective(row, now=None, live_head=None):
    """줄 하나의 지금 상태 → (상태, 이유). 처리 안 된 승인만 만료·대상 바뀜이 될 수 있다."""
    status = row.get("status") or ""
    if row.get("decision") != "승인" or status not in OPEN_STATES:
        return status, ""
    now = now or datetime.now(timezone.utc)
    exp = expires_at(row)
    if exp is None:
        return status, ""  # 시각을 못 읽으면 사람이 본다 (기존 동작 유지)
    if now >= exp:
        return "만료", f"승인 만료 ({fmt(exp)}) → 다시 승인 필요"
    b = bound_head(row)
    if b and live_head and not same_head(b, live_head):
        return "대상 바뀜", f"승인 뒤 PR 내용이 바뀜 ({b[:7]} → {live_head[:7]}) → 다시 승인 필요"
    return status, ""


def live_head(repo, number):
    """PR 의 지금 head SHA. 못 읽으면 None (그러면 시간만 본다)."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", repo or "") or not str(number).isdigit():
        return None
    try:
        out = subprocess.run(["gh", "api", "-X", "GET", f"repos/{OWNER}/{repo}/pulls/{number}", "--jq", ".head.sha"],
                             capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    sha = out.stdout.strip().lower()
    return sha if out.returncode == 0 and SHA_RE.match(sha) else None


def _gh_json(path):
    try:
        out = subprocess.run(["gh", "api", "-X", "GET", path], capture_output=True, text=True, timeout=30)
        return json.loads(out.stdout) if out.returncode == 0 else None
    except Exception:
        return None


def pr_info(repo, number):
    """PR 의 지금 상태 {head, state, merged}. 못 읽으면 None (check 는 그러면 막는다)."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", repo or "") or not str(number).isdigit():
        return None
    d = _gh_json(f"repos/{OWNER}/{repo}/pulls/{number}")
    if not isinstance(d, dict):
        return None
    sha = str((d.get("head") or {}).get("sha") or "").lower()
    if not SHA_RE.fullmatch(sha) or len(sha) != 40:
        return None
    return {"head": sha, "state": d.get("state"), "merged": bool(d.get("merged"))}


def commit_parents(repo, sha):
    """커밋의 부모 SHA 목록. 못 읽으면 None."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", repo or "") or not SHA_RE.fullmatch(sha or ""):
        return None
    d = _gh_json(f"repos/{OWNER}/{repo}/commits/{sha}")
    if not isinstance(d, dict) or not isinstance(d.get("parents"), list):
        return None
    return [str(p.get("sha") or "").lower() for p in d["parents"] if isinstance(p, dict)]


HUMAN_SOURCES = ("사이트", "사용자(채팅)", "claude.ai")  # 사람이 누르거나 말한 승인. Claude 가 쓴 줄(source=Claude)은 승인으로 치지 않음
REBIND_PREFIX = "head 다시 묶음"
POLICY_PATHS = (("ai-hq", "rules"), ("ai-hq", "registry/units.yaml"), (None, "CLAUDE.md"), (None, ".claude/rules"))


def origin_row(rows, repo, number):
    """PR 의 지금 승인을 만든 사람 줄. 뒤에 붙은 Claude 의 head 다시 묶음 줄은 건너뛴다. 없으면 None."""
    mine = [r for r in rows if (r.get("repo"), str(r.get("number"))) == (repo, str(number))]
    while mine and (mine[-1].get("source") or "") == "Claude" and (mine[-1].get("note") or "").startswith(REBIND_PREFIX):
        mine.pop()
    return mine[-1] if mine else None


def policy_changed(repo, since):
    """승인 뒤 본사 규칙·명부, 그 저장소 CLAUDE.md·.claude/rules 가 main 에서 바뀌었는지. 확인 못 하면 None."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", repo or ""):
        return None
    for r, path in POLICY_PATHS:
        got = _gh_json(f"repos/{OWNER}/{r or repo}/commits?path={path}&since={fmt(since)}&per_page=1")
        if not isinstance(got, list):
            return None
        if got:
            return True
    return False


def compare(repo, base, head):
    """GitHub compare (base...head). 못 읽으면 None."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", repo or "") or not re.fullmatch(r"[A-Za-z0-9._/-]+", f"{base}{head}"):
        return None
    d = _gh_json(f"repos/{OWNER}/{repo}/compare/{base}...{head}")
    ok = isinstance(d, dict) and d.get("status") in ("ahead", "behind", "identical", "diverged") and isinstance(d.get("files"), list)
    return d if ok else None


def diff_signature(cmp):
    """compare 결과의 바뀐 내용 지문 (파일·상태·줄 내용, 줄 번호 머리 @@ 는 뺌). 패치가 없는 파일이 있으면 None(확인 불가)."""
    if not cmp or not isinstance(cmp.get("files"), list) or len(cmp["files"]) >= 300:
        return None
    sig = []
    for f in cmp["files"]:
        if not isinstance(f, dict) or "patch" not in f:
            return None
        body = [ln for ln in (f.get("patch") or "").splitlines() if not ln.startswith("@@") and ln[:1] in "+-"]
        sig.append((f.get("filename"), f.get("status"), tuple(body)))
    return sorted(sig)


def effective_all(rows=None, now=None, heads=None, fetch=False):
    """PR 마다 마지막 줄의 지금 상태. heads = {(저장소, 번호): SHA}. fetch=True 면 열린 승인의 head 를 직접 읽음."""
    rows = read() if rows is None else rows
    heads = dict(heads or {})
    out = {}
    for key, r in last_by_pr(rows).items():
        h = heads.get((key[0], int(key[1])) if str(key[1]).isdigit() else key)
        if h is None and fetch and r.get("decision") == "승인" and (r.get("status") or "") in OPEN_STATES:
            h = live_head(key[0], key[1])
        out[key] = (r, *effective(r, now, h))
    return out


def check(repo, number, head=None, path=PATH, now=None, pr=None, policy=None):
    """머지 직전 확인 → (통과 여부, 한 줄). 확인 못 한 것이 하나라도 있으면 막는다 (fail-closed).
    head = 머지하려는 SHA (주면 지금 PR head 와 같아야 함). pr = 시험용 PR 상태 (없으면 GitHub 에서 읽음)."""
    r = last_by_pr(read(path)).get((repo, str(number)))
    if not r:
        return False, "승인 기록 없음"
    if r.get("decision") != "승인":
        return False, f"마지막 결정이 {r.get('decision')}"
    if (r.get("status") or "") not in OPEN_STATES:
        return False, f"이미 {r.get('status')} (한 번 쓴 승인은 다시 못 씀)"
    origin = origin_row(read(path), repo, number)
    if not origin or origin.get("decision") != "승인" or (origin.get("source") or "") not in HUMAN_SOURCES:
        return False, "사람이 한 승인 기록이 아님 (Claude 가 쓴 줄은 승인으로 치지 않음) → 막음"
    bound = bound_head(r)
    if not bound:
        return False, "승인에 묶인 head 없음 → 무엇을 승인했는지 몰라 막음 (다시 승인 필요)"
    exp = expires_at(r)
    if exp is None:
        return False, "만료 시각을 읽을 수 없음 → 막음 (다시 승인 필요)"
    if head is not None and not SHA_RE.fullmatch((head or "").lower()):
        return False, "--head 모양이 이상함"
    info = pr if pr is not None else pr_info(repo, number)
    if not info or not info.get("head"):
        return False, "PR 의 지금 head 를 확인 못 함 → 막음 (네트워크·권한 확인 뒤 다시)"
    if info.get("merged") or info.get("state") != "open":
        return False, "PR 이 열려 있지 않음 (이미 머지·닫힘 → 이 승인은 다시 못 씀)"
    live = info["head"].lower()
    if head is not None and not same_head(head, live):
        return False, f"머지하려는 SHA {head[:7]} 가 PR 지금 head {live[:7]} 와 다름"
    st, why = effective(r, now, live)
    if st in ("만료", "대상 바뀜"):
        return False, why
    approved_at = parse(origin.get("at"))
    changed = None if approved_at is None else (policy(repo, approved_at) if policy is not None else policy_changed(repo, approved_at))
    if changed is None:
        return False, "승인 뒤 규칙이 바뀌었는지 확인 못 함 → 막음"
    if changed:
        return False, "승인 뒤 본사 규칙·명부 또는 그 저장소 규칙이 바뀜 → 바뀐 규칙으로 다시 승인 필요"
    return True, f"유효 · 묶인 head {bound[:7]} = 지금 head {live[:7]} · 만료 {fmt(exp)}"


def append(row, path=PATH):
    new = not path.exists() or path.stat().st_size == 0
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(COLUMNS)
        w.writerow([row.get(c, "") for c in COLUMNS])


def rebind(repo, number, head, note, path=PATH, now=None, parents=None, compare_fn=None):
    r = last_by_pr(read(path)).get((repo, str(number)))
    if not r or r.get("decision") != "승인" or (r.get("status") or "") not in OPEN_STATES:
        raise ValueError("다시 묶을 열린 승인이 없음")
    if effective(r, now, None)[0] == "만료":
        raise ValueError("이미 만료됨 — 새 승인이 필요")
    if not SHA_RE.fullmatch((head or "").lower()):
        raise ValueError("head 모양이 이상함")
    if not (note or "").strip():
        raise ValueError("이유(--note)가 필요함")
    old = bound_head(r)
    if not old:
        raise ValueError("묶인 head 가 없어 다시 묶을 수 없음 — 새 승인이 필요")
    got = parents(repo, head) if parents is not None else commit_parents(repo, head)
    if got is None:
        raise ValueError("새 head 의 부모를 확인 못 함 — 다시 묶지 않음")
    if len(got) != 2 or not any(same_head(old, p) for p in got):
        raise ValueError("새 head 가 묶인 head 위의 합치기 커밋이 아님 — 사용자가 본 내용과 다를 수 있어 새 승인이 필요")
    other = next(p for p in got if not same_head(old, p))
    cmp = compare_fn if compare_fn is not None else compare
    on_main = cmp(repo, other, "main")
    if not on_main or on_main.get("status") not in ("ahead", "identical"):
        raise ValueError("합친 쪽이 main 의 커밋인지 확인 못 함 — 다시 묶지 않음")
    before, after = diff_signature(cmp(repo, "main", old)), diff_signature(cmp(repo, "main", head))
    if before is None or after is None:
        raise ValueError("합치기 전후 PR 변경 내용을 비교 못 함 — 다시 묶지 않음")
    if before != after:
        raise ValueError("main 을 합치면서 PR 의 바뀐 내용이 달라짐 (충돌 해결·추가 코드) — 새 승인이 필요")
    exp = fmt(expires_at(r))
    append({"at": fmt(now or datetime.now(timezone.utc)), "repo": repo, "number": number, "decision": "승인",
            "status": r["status"], "note": f"{REBIND_PREFIX} {bound_head(r)[:7]} → {head[:7]} · {note.strip()}",
            "source": "Claude", "head": head, "expires": exp}, path)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["check", "list", "rebind"])
    ap.add_argument("repo", nargs="?")
    ap.add_argument("number", nargs="?")
    ap.add_argument("--head", default=None)
    ap.add_argument("--note", default="")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        for (repo, n), (r, st, why) in sorted(effective_all(fetch=True).items()):
            if r.get("decision") == "승인" and (r.get("status") or "") in OPEN_STATES:
                print(f"{repo}#{n} {st}" + (f" · {why}" if why else ""))
        return
    if not a.repo or not (a.number or "").isdigit():
        sys.exit("저장소와 PR 번호가 필요함")
    if a.cmd == "check":
        ok, msg = check(a.repo, a.number, a.head)
        print(msg)
        sys.exit(0 if ok else 1)
    try:
        rebind(a.repo, a.number, a.head, a.note)
    except ValueError as e:
        sys.exit(f"거부: {e}")
    print("다시 묶음 기록함")


if __name__ == "__main__":
    main()
