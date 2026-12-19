"""보고서 자동 수집: 각 비공개 저장소와 보관함(ai-hq-inbox)의 `reports/YYYY-MM-DD-주제.md` 중 아직 안 읽은 것을 찾는다.

- 찾는 곳: 명부(registry/units.yaml)의 비공개 저장소 + 보관함. 공개 저장소는 보고서를 두면 안 되므로 보지 않는다
  (공개 저장소에 이 모양 파일이 있으면 `public` 으로 따로 알린다 — 공개 점검이 잡을 일).
- 읽은 기록: 보관함 `reports_seen.jsonl` (한 줄씩 덧붙임: repo, path, sha, at, summary). 같은 파일이 고쳐지면(sha 바뀜) 다시 새것으로 본다.
- 파일 목록은 옆 폴더에 받아 둔 저장소가 있으면 거기서, 없으면 GitHub API(읽기만)로 읽는다.

실행:
  python dashboard/reports.py pending        # 새 보고서 수 (0 이면 예약 작업이 이 부분을 건너뜀)
  python dashboard/reports.py new            # 새 보고서 목록 (JSON: repo, path, sha, date, title)
  python dashboard/reports.py mark <repo> <path> <sha> --summary "한 줄 요약"
  python dashboard/reports.py recent         # 최근 반영한 30개 (대시보드 자료)
처리 순서는 dashboard/지시처리.md '보고서 수집'.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import orders  # noqa: E402  (보관함 위치를 같이 씀)
import registry  # noqa: E402

OWNER = "lsyzxc123-tech"
INBOX_REPO = "ai-hq-inbox"
NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-[^/]+\.md$")
SEEN = orders.INBOX / "reports_seen.jsonl"
MAX_SUMMARY = 300


def blob_sha(data: bytes) -> str:
    """git 과 같은 파일 해시 (API 의 sha 와 같음)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def targets(reg=None):
    """(저장소, 공개 여부). 보관함이 맨 앞."""
    reg = reg or registry.load()
    out = [(INBOX_REPO, False)]
    for r in registry.repos(reg):
        # 비공개인데 read: false = 본사가 읽지 않기로 한 저장소(명부). 읽기 권한이 없는 곳을 매번 '못 읽음' 으로 세어 사전 점검이 전체 확인으로 번지는 것을 막는다. 공개 저장소는 토큰 없이 읽히므로 계속 본다(공개 점검)
        if r["name"] != INBOX_REPO and r["status"] in registry.LIVE and (r["read"] or r["visibility"] == "public"):
            out.append((r["name"], r["visibility"] == "public"))
    return out


def _local_dir(repo):
    return orders.INBOX if repo == INBOX_REPO else HERE.parent.parent / repo


def list_reports(repo):
    """[(path, sha)] — 로컬 폴더 우선, 없으면 API. 못 읽으면 None."""
    d = _local_dir(repo) / "reports"
    if (_local_dir(repo) / ".git").exists() or repo == INBOX_REPO and d.exists():
        if not d.exists():
            return []
        return [(f"reports/{p.name}", blob_sha(p.read_bytes())) for p in sorted(d.iterdir()) if p.is_file() and NAME_RE.match(p.name)]
    try:
        out = subprocess.run(["gh", "api", "-X", "GET", f"repos/{OWNER}/{repo}/contents/reports"],
                             capture_output=True, text=True, timeout=60)
    except Exception:
        return None
    if out.returncode != 0:
        if "Not Found" in (out.stdout + out.stderr) or "HTTP 404" in (out.stdout + out.stderr):
            return [] if _repo_readable(repo) else None  # 404 는 '폴더 없음' 과 '저장소 접근 잃음·저장소 없음' 이 같은 모양 → 저장소 자체가 읽힐 때만 '보고서 없음'
        return None
    try:
        items = json.loads(out.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(items, list):  # 오류 객체({"message": …})가 목록처럼 취급돼 '보고서 없음' 이 되는 것 방지
        return None
    found = []
    for i in items:
        if not isinstance(i, dict):
            return None
        if i.get("type") == "file" and NAME_RE.match(str(i.get("name", ""))):
            if not isinstance(i.get("path"), str) or not isinstance(i.get("sha"), str):
                return None
            found.append((i["path"], i["sha"]))
    return found


def _repo_readable(repo):
    try:
        out = subprocess.run(["gh", "api", "-X", "GET", f"repos/{OWNER}/{repo}"], capture_output=True, text=True, timeout=60)
        info = json.loads(out.stdout)
    except Exception:
        return False
    return out.returncode == 0 and isinstance(info, dict) and info.get("name") == repo


def seen(path=None):
    path = path or SEEN
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                out[(r["repo"], r["path"])] = r
            except (json.JSONDecodeError, KeyError, TypeError, RecursionError):
                continue
    return out


def find_new(listing, seen_rows):
    """listing = {repo: [(path, sha)] 또는 None}. 새것·고친 것만."""
    new = []
    for repo, files in listing.items():
        for path, sha in files or []:
            old = seen_rows.get((repo, path))
            if old is None or old.get("sha") != sha:
                new.append({"repo": repo, "path": path, "sha": sha, "date": NAME_RE.match(Path(path).name).group(1),
                            "changed": old is not None})
    return sorted(new, key=lambda r: (r["date"], r["repo"], r["path"]))


def scan(reg=None):
    """→ (새 보고서, 공개 저장소에 놓인 보고서, 못 읽은 저장소)."""
    listing, public, lost = {}, [], []
    for repo, is_public in targets(reg):
        files = list_reports(repo)
        if files is None:
            lost.append(repo)
        elif is_public:
            public += [{"repo": repo, "path": p} for p, _ in files]
        else:
            listing[repo] = files
    return find_new(listing, seen()), public, lost


def mark(repo, path, sha, summary, seen_path=None):
    if not NAME_RE.match(Path(path).name) or not re.fullmatch(r"[0-9a-f]{40}", sha or ""):
        raise ValueError("보고서 경로나 sha 모양이 이상함")
    summary = orders.clean(summary, MAX_SUMMARY)
    p = seen_path or SEEN
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps({"repo": repo, "path": path, "sha": sha, "summary": summary,
                            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}, ensure_ascii=False) + "\n")


def recent(n=30, seen_path=None):
    rows = sorted(seen(seen_path).values(), key=lambda r: r.get("at", ""), reverse=True)
    return [{"repo": r["repo"], "path": r["path"], "summary": r.get("summary", ""), "at": r.get("at", "")} for r in rows[:n]]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["pending", "new", "mark", "recent"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--summary", default="")
    a = ap.parse_args(argv)
    if a.cmd in ("pending", "new"):
        new, public, lost = scan()
        if a.cmd == "pending":
            print(len(new))
            if lost:  # 숫자(표준 출력)는 그대로, 못 읽은 저장소가 있으면 '0 = 없음' 으로 오해하지 않게 표준 오류에 알림
                print("못 읽은 저장소(보고서 없음으로 단정 못 함): " + ",".join(lost), file=sys.stderr)
        else:
            print(json.dumps({"new": new, "public_repo_reports": public, "unreadable": lost}, ensure_ascii=False, indent=1))
    elif a.cmd == "mark":
        if len(a.args) != 3:
            sys.exit("mark <repo> <path> <sha> --summary ...")
        try:
            mark(*a.args, a.summary)
        except ValueError as e:
            sys.exit(f"거부: {e}")
    else:
        print(json.dumps(recent(), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
