"""GPT 자동 깨우기 판정 (사용자 2026-12-16 11:44 KST 승인).

Claude → GPT 요청(보관함 reports/*-claude-*.md, hq-bridge from claude·to gpt)을 main 에 올린 뒤
20분이 지나도 GPT 회신(reply_to 가 그 id 인 reports/*-gpt-*.md)이 없으면 깨우기 PR 을 **요청당 1번만** 연다.
이 파일은 판정과 깨우기 메모 글만 만든다. PR 을 열고 머지하는 건 부르는 세션(지시처리.md 10절).

막는 것
- 요청당 1회: 깨우기 메모(`reports/*-claude-gpt-wake-*.md`)의 `wake_for:` 줄에 있는 id 는 다시 깨우지 않는다.
- 처리 중 중복: GPT 회신 파일이 최근 BUSY_MIN 분 안에 추가됐으면 GPT 가 아직 일하는 중일 수 있어 깨우지 않는다.
- 겹친 깨우기: 다른 세션이 최근 COOLDOWN_MIN 분 안에 깨우기 메모를 올렸으면 깨우지 않는다.
- 무한 반복: 깨우기 메모엔 hq-bridge 블록이 없어서 요청이 아니고 GPT 회신 대상도 아니다. 깨운 뒤에도 회신이 없으면
  exhausted 로만 알린다(대표에게 한 줄, 더 깨우지 않음).
- 모르면 안 깨움: 올린 시각을 git 으로 못 읽거나 만료·블록이 이상하면 대상에서 뺀다.

실행 (보관함 폴더는 최신 main):
  python prototype/bridge/gpt_wake.py due <보관함 폴더>          # JSON: due·exhausted·busy·cooldown
  python prototype/bridge/gpt_wake.py memo <보관함 폴더> <id>...  # 깨우기 메모 파일을 쓰고 경로 출력 (이미 깨운 id 면 거부)
"""
import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge  # noqa: E402

WAIT_MIN = 20       # 요청을 올리고 이만큼 지나도 회신이 없으면 깨움
BUSY_MIN = 5        # GPT 회신이 이만큼 안에 들어왔으면 아직 처리 중일 수 있음
COOLDOWN_MIN = 20   # 깨우기 메모 사이 최소 간격 (세션 여럿이 동시에 깨우지 않게)
MAX_IDS = 20        # 메모 하나에 넣을 id 상한
KST = timezone(timedelta(hours=9))
WAKE_GLOB = "*-claude-gpt-wake-*.md"
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,120}$")


def _added_at(folder, rel, git="git"):
    """main 에 처음 추가된 커밋 시각(UTC). 못 읽거나, 얕은 복제의 경계 커밋(진짜 추가 시각을 모름)이면 None."""
    try:
        p = subprocess.run([git, "-C", str(folder), "log", "--diff-filter=A", "--format=%H %cI", "--", rel],
                           capture_output=True, text=True, timeout=30)
        sh = subprocess.run([git, "-C", str(folder), "rev-parse", "--git-path", "shallow"],
                            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = [x for x in p.stdout.splitlines() if x.strip()]
    if p.returncode != 0 or not lines:
        return None
    sha, _, at = lines[-1].partition(" ")
    shallow = set()
    if sh.returncode == 0 and sh.stdout.strip():
        sp = Path(sh.stdout.strip())
        sp = sp if sp.is_absolute() else Path(folder) / sp
        if sp.exists():
            shallow = set(sp.read_text().split())
    if sha in shallow:
        return None
    t = bridge._time(at)
    return t.astimezone(timezone.utc) if t else None


def _wake_ids(text):
    m = re.search(r"^wake_for:[ \t]*(.+)$", text, re.M)
    if not m:
        return set()
    return {x.strip() for x in m.group(1).split(",") if ID_RE.fullmatch(x.strip())}


def scan(folder, now, added_at=_added_at):
    """→ dict(due, exhausted, busy, cooldown, unknown). 판정만, 쓰기 없음."""
    folder = Path(folder)
    rep = folder / "reports"
    requests, replied, woken, wake_times, gpt_times, unknown = {}, set(), {}, [], [], []
    for f in sorted(rep.glob("*.md")):
        rel = f"reports/{f.name}"
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if f.match(WAKE_GLOB):
            t = added_at(folder, rel)
            ids = _wake_ids(text)
            if t is None:
                t = now  # 시각을 모르면 방금 깨운 것으로 본다 (더 깨우지 않는 쪽)
            wake_times.append(t)
            for i in ids:
                woken[i] = min(woken.get(i, t), t)
            continue
        m = bridge.parse(text)
        if "-gpt-" in f.name:
            if m and m.get("from") == "gpt" and m.get("reply_to"):
                replied.add(m["reply_to"])
            t = added_at(folder, rel)
            if t is not None:
                gpt_times.append(t)
            continue
        if "-claude-" not in f.name or not m:
            continue
        if m.get("from") != "claude" or m.get("to") != "gpt" or m.get("kind") not in ("task", "review"):
            continue
        bid = m.get("id", "")
        exp = bridge._time(m.get("expires", ""))
        if not ID_RE.fullmatch(bid) or exp is None:
            unknown.append(rel)
            continue
        if exp <= now:
            continue
        t = added_at(folder, rel)
        if t is None:
            unknown.append(rel)
            continue
        if bid in requests:  # 같은 id 두 번 = 이상한 상태 → 깨우지 않음
            unknown.append(rel)
            requests[bid] = None
            continue
        requests[bid] = t
    open_ = {i: t for i, t in requests.items() if t is not None and i not in replied}
    wait = timedelta(minutes=WAIT_MIN)
    busy = any(now - timedelta(minutes=BUSY_MIN) <= t <= now for t in gpt_times)
    cooldown = any(now - timedelta(minutes=COOLDOWN_MIN) <= t <= now for t in wake_times)
    due = sorted(i for i, t in open_.items() if i not in woken and now - t >= wait)[:MAX_IDS]
    exhausted = sorted(i for i in open_ if i in woken and now - woken[i] >= wait)
    if busy or cooldown:
        due = []
    return {"due": due, "exhausted": exhausted, "busy": busy, "cooldown": cooldown, "unknown": unknown}


def memo_text(ids, now):
    if not ids or len(ids) > MAX_IDS or not all(ID_RE.fullmatch(i) for i in ids):
        raise ValueError("id 목록이 비었거나 형식이 틀림")
    k = now.astimezone(KST)
    return (f"# Claude → GPT 깨우기 메모 ({k:%Y-%m-%d %H:%M} KST)\n\n"
            f"wake_for: {','.join(ids)}\n\n"
            f"아래 요청이 main 에 올라간 지 {WAIT_MIN}분이 지나도 회신이 없어 한 번만 다시 깨운다. "
            "이 메모는 요청이 아니고 회신 대상도 아니다. 위 id 의 요청 파일에 평소대로 회신(커밋 하나로 main)하면 된다.\n")


def write_memo(folder, ids, now, added_at=_added_at):
    """깨우기 메모를 쓰고 상대 경로를 돌려준다. 이미 깨웠거나 지금 깨울 대상이 아니면 ValueError."""
    s = scan(folder, now, added_at)
    bad = [i for i in ids if i not in s["due"]]
    if bad:
        raise ValueError(f"깨울 대상 아님(이미 깨움·회신 옴·20분 전·GPT 처리 중·최근 깨우기): {','.join(bad)}")
    k = now.astimezone(KST)
    rel = f"reports/{k:%Y-%m-%d}-claude-gpt-wake-{k:%H%M}.md"
    p = Path(folder) / rel
    if p.exists():
        raise ValueError(f"같은 이름 메모가 이미 있음: {rel}")
    p.write_text(memo_text(ids, now), encoding="utf-8")
    return rel


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("due").add_argument("folder")
    m = sub.add_parser("memo")
    m.add_argument("folder")
    m.add_argument("ids", nargs="+")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    if a.cmd == "due":
        print(json.dumps(scan(a.folder, now), ensure_ascii=False))
        return 0
    try:
        print(write_memo(a.folder, a.ids, now))
    except ValueError as e:
        print(f"거부: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
