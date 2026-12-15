"""'내가 할 일' 표(todos.md)에서 이미 끝난 PR 을 가리키는 줄 찾기. 읽기만 한다 (아무것도 고치지 않음, 승인·실행 근거 아님).

줄마다 근거 칸의 PR 주소(…/pull/N)나 '저장소 #N' 이 가리키는 PR 이 머지·닫힘이면 낡은 줄 후보로 알린다.
실행: python dashboard/todos_check.py            (gh 로 PR 상태 조회, 낡은 줄 있으면 종료 1)
"""
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OWNER = "lsyzxc123-tech"
URL = re.compile(r"github\.com/%s/([\w.-]+)/pull/(\d+)" % OWNER)


def rows(text):
    """표 줄 → (날짜, 할 일, 저장소, 근거). 머리·구분선은 뺀다."""
    out = []
    for ln in text.splitlines():
        if not ln.startswith("|") or ln.startswith("|---") or ln.startswith("| 날짜 |"):
            continue
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if len(c) >= 4:
            out.append(tuple(c[:4]))
    return out


def refs(row):
    """줄이 가리키는 (저장소, 번호) 들. 근거 칸의 PR 주소 + 할 일 글의 '#N' (저장소 칸 기준)."""
    when, task, repo, ev = row
    found = {(m.group(1), int(m.group(2))) for m in URL.finditer(ev + " " + task)}
    if repo and re.fullmatch(r"[\w.-]+", repo):
        found |= {(repo, int(n)) for n in re.findall(r"(?<![\w/])#(\d{1,5})\b", task)}
    return sorted(found)


def gh_state(repo, n):
    """(state, merged) — 못 읽으면 None (낡았다고 단정하지 않음)."""
    try:
        r = subprocess.run(["gh", "api", f"repos/{OWNER}/{repo}/pulls/{n}"], capture_output=True, text=True, timeout=30)
        d = json.loads(r.stdout)
        return d["state"], bool(d.get("merged"))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return None


def stale(text, state=gh_state):
    """낡은 줄 후보 → [(줄 앞부분, 저장소, 번호, 상태)]. 한 줄이 가리키는 PR 이 하나라도 열려 있으면 낡지 않은 것으로 본다."""
    out = []
    for row in rows(text):
        rs = refs(row)
        if not rs:
            continue
        sts = [(r, state(*r)) for r in rs]
        if all(s is not None and s[0] != "open" for _, s in sts):
            (repo, n), s = sts[0]
            out.append((row[1][:50], repo, n, "머지됨" if s[1] else "닫힘"))
    return out


def main():
    found = stale((HERE / "todos.md").read_text(encoding="utf-8"))
    for t, repo, n, s in found:
        print(f"낡은 줄 후보: {repo}#{n} {s} — {t}")
    print(f"낡은 줄 후보 {len(found)}개")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
