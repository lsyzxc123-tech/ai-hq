"""GPT 요청 왕복 계량 (격리 시제품, 읽기 전용).

보관함 reports/*.md 의 hq-bridge 블록에서 Claude → GPT 요청(kind task)과 GPT 회신(reply_to)을 짝지어
요청부터 회신까지 걸린 시간과 무응답을 센다. 지금은 판정만 읽고 시간은 아무도 재지 않는다.

- 시각은 블록에 없어서 파일이 보관함에 처음 들어온 커밋 시각을 쓴다(호출 쪽이 {파일 이름: 시각} 으로 넘김).
  이 시각은 main 에 들어온 때라서 실제로 보낸 때·읽은 때와 다를 수 있다(3분 안 짝은 under_3min 으로 따로 센다).
  시각을 모르는 짝은 시간 계산에서 빼고 unknown_time 으로 센다. 얕은 복제면 전부 모름이 될 수 있다.
- 상태: answered · pending(만료 전, 회신 없음) · no_reply(만료 지남, 회신 없음) · superseded(다른 요청이 대체) ·
  no_expires(만료 칸 없음, 회신 없음 → 깨우기에서 빠질 수 있음).
- 본문은 읽지 않는다(블록 머리 칸만). 승인·실행의 근거가 아니다 (effect=none).

실행: python prototype/followup/gpt_roundtrip.py [보관함 폴더]     (기본: 옆 폴더 ai-hq-inbox, JSON 출력)
"""
import json
import re
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ = HERE.parent.parent
BLOCK = re.compile(r"```hq-bridge\r?\n(.*?)\r?\n```", re.S)
FAST_H = 0.05   # 3분
STATES = ("answered", "pending", "no_reply", "superseded", "no_expires")


def _ts(v):
    try:
        x = datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return x if x.tzinfo else x.replace(tzinfo=timezone.utc)


def fields(text):
    """첫 hq-bridge 블록의 `키: 값` 줄 → dict. 블록이 없으면 None."""
    m = BLOCK.search(text)
    if not m:
        return None
    out = {}
    for ln in m.group(1).splitlines():
        k, sep, v = ln.partition(":")
        if sep:
            out[k.strip()] = v.strip()
    return out


def pair(blocks, now, added=None):
    """blocks: [(파일 이름, 블록 dict)] → 요청별 줄. added: {파일 이름: 처음 들어온 시각(datetime)}."""
    added = added or {}
    requests, replies, superseded = {}, {}, set()
    for name, b in blocks:
        if not isinstance(b, dict) or not b.get("id"):
            continue
        if b.get("from") == "gpt" and b.get("reply_to"):
            t = added.get(name)
            old = replies.get(b["reply_to"])
            if old is None or (t is not None and (old[1] is None or t < old[1])):
                replies[b["reply_to"]] = (name, t)   # 같은 요청에 회신이 여럿이면 가장 이른 것
        elif b.get("from") == "claude" and b.get("to") == "gpt" and b.get("kind") == "task":
            requests[b["id"]] = (name, b)
            if b.get("supersedes"):
                superseded.add(b["supersedes"])
    rows = []
    for rid, (name, b) in sorted(requests.items()):
        sent = added.get(name)
        hours = None
        if rid in replies:
            state = "answered"
            got = replies[rid][1]
            if sent is not None and got is not None and got >= sent:
                hours = round((got - sent).total_seconds() / 3600, 2)
        elif rid in superseded:
            state = "superseded"
        elif not b.get("expires"):
            state = "no_expires"
        else:
            exp = _ts(b["expires"])
            state = "pending" if exp is None or exp > now else "no_reply"   # 만료를 못 읽으면 대기로 남김
        rows.append({"id": rid, "file": name, "state": state, "hours": hours})
    return rows


def report(rows):
    hrs = [r["hours"] for r in rows if r["hours"] is not None]
    counts = {s: sum(1 for r in rows if r["state"] == s) for s in STATES}
    closed = counts["answered"] + counts["no_reply"]
    return {"requests": len(rows), "counts": counts,
            "no_reply_rate": round(counts["no_reply"] / closed, 3) if closed else None,
            "hours_median": round(statistics.median(hrs), 2) if hrs else None,
            "hours_max": max(hrs) if hrs else None, "timed": len(hrs),
            "unknown_time": counts["answered"] - len(hrs), "under_3min": sum(1 for h in hrs if h < FAST_H),
            "limits": ["시각 = 파일이 보관함 main 에 들어온 시각. 요청을 보낸 시각·GPT 가 읽은 시각이 아님",
                       "3분 안 짝(under_3min)은 요청과 회신이 거의 같이 들어온 것 → 실제 대기 시간으로 읽지 않음"],
            "rows": rows, "effect": "none"}


def git_added(inbox):
    """{파일 이름: 처음 들어온 커밋 시각}. 얕은 복제이거나 git 을 못 쓰면 빈 dict (전부 모름)."""
    try:
        sh = subprocess.run(["git", "-C", str(inbox), "rev-parse", "--is-shallow-repository"],
                            capture_output=True, text=True, timeout=30)
        if sh.returncode != 0 or sh.stdout.strip() != "false":
            return {}
        out = subprocess.run(["git", "-C", str(inbox), "log", "--diff-filter=A", "--name-only", "--format=@%cI", "--", "reports"],
                             capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return {}
    if out.returncode != 0:
        return {}
    added, cur = {}, None
    for ln in out.stdout.splitlines():
        if ln.startswith("@"):
            cur = _ts(ln[1:])
        elif ln.strip() and cur is not None:
            added[Path(ln.strip()).name] = cur   # log 는 최신부터 → 마지막에 덮어쓴 값이 가장 이른 커밋
    return added


def load(reports_dir):
    blocks = []
    for f in sorted(Path(reports_dir).glob("*.md")):
        try:
            b = fields(f.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        if b:
            blocks.append((f.name, b))
    return blocks


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    inbox = Path(argv[0]) if argv else HQ.parent / "ai-hq-inbox"
    d = inbox / "reports"
    if not d.is_dir():
        print(json.dumps({"requests": None, "why": "보관함 없음(미수집)", "effect": "none"}, ensure_ascii=False))
        return 2
    rows = pair(load(d), datetime.now(timezone.utc), git_added(inbox))
    print(json.dumps(report(rows), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
