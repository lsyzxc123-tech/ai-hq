"""GPT 자동 깨우기 판정 (사용자 2026-12-16 11:44 KST 승인).

Claude → GPT 요청(보관함 reports/*-claude-*.md, hq-bridge from claude·to gpt)을 main 에 올린 뒤
20분이 지나도 GPT 회신(reply_to 가 그 id 인 reports/*-gpt-*.md)이 없으면 깨우기 PR 을 **요청당 1번만** 연다.
이 파일은 판정과 깨우기 메모 글만 만든다. PR 을 열고 머지하는 건 부르는 세션(지시처리.md 10절).

막는 것
- 요청당 1회 (원자적 선점): 깨우기 PR 을 열기 **전에** id 마다 고정 이름 표식 `wakes/<id>.md` 를 main 에 non-force push 한다.
  이미 있거나 push 가 거절되면(다른 세션이 먼저) 깨우지 않는다. 표식이 곧 '깨움 1회' 기록이라 PR 이 열린 채·머지 지연이어도 다시 안 깨운다.
  (옛 방식 메모 `reports/*-claude-gpt-wake-*.md` 의 `wake_for:` 줄도 깨운 것으로 센다.)
- 처리 중 중복: GPT 회신 파일이 최근 BUSY_MIN 분 안에 추가됐으면 GPT 가 아직 일하는 중일 수 있어 깨우지 않는다.
- 겹친 깨우기: 다른 세션이 최근 COOLDOWN_MIN 분 안에 깨우기 메모를 올렸으면 깨우지 않는다.
- 무한 반복: 표식·메모엔 hq-bridge 블록이 없어서 요청이 아니고 GPT 회신 대상도 아니다. 깨운 뒤에도 회신이 없으면
  exhausted 로만 알린다(대표에게 한 줄, 더 깨우지 않음). 알린 뒤엔 `notified` 로 표식에 시각을 남겨 24시간 안엔 다시 안 알린다.
- 모르면 안 깨움: 올린 시각을 git 으로 못 읽거나(얕은 복제면 출력 shallow=true) 만료·블록이 이상하면 대상에서 뺀다.
- 시계: claim·notified 는 GitHub 서버 시각(bridge.trusted_now, 내 시계와 10초 넘게 다르면 보류)으로만 기록·판정.
- 표식은 지우지 않는다(요청이 만료돼도). 지우면 다시 깨울 수 있다.

실행 (보관함 폴더는 최신 main):
  python prototype/bridge/gpt_wake.py due <보관함 폴더>              # JSON: due·exhausted·busy·cooldown·shallow (쓰기 없음)
  python prototype/bridge/gpt_wake.py claim <보관함 폴더> <id>...     # 표식 push 선점 → 성공하면 PR 용 메모 글 출력 (전용 깨끗한 복제본·main)
  python prototype/bridge/gpt_wake.py notified <보관함 폴더> <id>...  # exhausted 를 대표에게 알린 뒤 표식에 시각 기록(push)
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


def _marker(text):
    """표식 글 → (id, 깨운 시각, 알린 시각 목록). 깨진 시각은 None."""
    ids = _wake_ids(text)
    at = re.search(r"^at:[ \t]*(\S+)", text, re.M)
    t = bridge._time(at.group(1)) if at else None
    notes = [bridge._time(x) for x in re.findall(r"^notified:[ \t]*(\S+)", text, re.M)]
    return ids, t, [x for x in notes if x]


def marker_text(bid, now):
    return f"# GPT 깨우기 표식 (지우지 않음)\n\nwake_for: {bid}\nat: {now.astimezone(timezone.utc).isoformat()}\n"


def _shallow(folder, git="git"):
    try:
        p = subprocess.run([git, "-C", str(folder), "rev-parse", "--is-shallow-repository"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.strip() == "true" if p.returncode == 0 else None


def scan(folder, now, added_at=_added_at):
    """→ dict(due, exhausted, busy, cooldown, unknown). 판정만, 쓰기 없음."""
    folder = Path(folder)
    rep = folder / "reports"
    requests, replied, woken, wake_times, gpt_times, unknown = {}, set(), {}, [], [], []
    where = {}
    notified = {}
    for f in sorted((folder / "wakes").glob("*.md")):
        try:
            ids, t, notes = _marker(f.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        if t is None or t > now:
            t = now  # 시각을 모르거나 미래면 방금 깨운 것으로 본다 (더 깨우지 않는 쪽)
        wake_times.append(t)
        for i in ids:
            woken[i] = min(woken.get(i, t), t)
            if notes:
                notified[i] = max(notes + ([notified[i]] if i in notified else []))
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
        where[bid] = rel
    open_ = {i: t for i, t in requests.items() if t is not None and i not in replied}
    wait = timedelta(minutes=WAIT_MIN)
    busy = any(now - timedelta(minutes=BUSY_MIN) <= t <= now for t in gpt_times)
    cooldown = any(now - timedelta(minutes=COOLDOWN_MIN) <= t <= now for t in wake_times)
    due = sorted(i for i, t in open_.items() if i not in woken and now - t >= wait)[:MAX_IDS]
    exhausted = sorted(i for i in open_ if i in woken and now - woken[i] >= wait
                       and not (i in notified and now - notified[i] < timedelta(hours=24)))
    if busy or cooldown:
        due = []
    paths = {i: where[i] for i in set(due) | set(exhausted) if i in where}
    return {"due": due, "exhausted": exhausted, "busy": busy, "cooldown": cooldown, "unknown": unknown,
            "shallow": _shallow(folder), "paths": paths}


PATH_RE = re.compile(r"reports/[A-Za-z0-9._-]+\.md")


def memo_text(ids, now, paths=None):
    """paths: id → 요청 파일 경로. GPT 가 검색 대신 그 파일을 바로 읽게 메모에 적는다(12-16 밤 검색 지연 실측)."""
    if not ids or len(ids) > MAX_IDS or not all(ID_RE.fullmatch(i) for i in ids):
        raise ValueError("id 목록이 비었거나 형식이 틀림")
    k = now.astimezone(KST)
    files = [f"- {i}: {paths[i]}" for i in ids if paths and PATH_RE.fullmatch(paths.get(i, ""))]
    read = ("\n읽을 요청 파일(main, 검색하지 말고 이 경로를 바로 열 것):\n" + "\n".join(files) + "\n") if files else ""
    return (f"# Claude → GPT 깨우기 메모 ({k:%Y-%m-%d %H:%M} KST)\n\n"
            f"wake_for: {','.join(ids)}\n\n"
            f"아래 요청이 main 에 올라간 지 {WAIT_MIN}분이 지나도 회신이 없어 한 번만 다시 깨운다. "
            "이 메모는 요청이 아니고 회신 대상도 아니다. 위 id 의 요청 파일에 평소대로 회신(커밋 하나로 main)하면 된다.\n"
            + read)


def _git_runner(folder, git):
    def run(*a):
        try:
            return subprocess.run([git, "-C", str(folder), *a], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return subprocess.CompletedProcess(a, 99, "", "git 실행 실패·시간 초과")
    return run


def _push_files(folder, files, msg, git="git", origin_re=bridge.INBOX_ORIGIN_RE):
    """files = {상대경로: (글, 새 파일만 허용?)}. 전용 깨끗한 복제본·main·최신 원격 위에서만 커밋 → non-force push.
    거절·실패면 로컬 커밋을 되돌리고 (False, 사유). 다른 세션이 먼저 같은 표식을 올렸으면 여기서 막힌다."""
    folder = Path(folder)
    run = _git_runner(folder, git)

    def ok(*a):
        r = run(*a)
        return r.stdout.strip() if r.returncode == 0 else None
    url = ok("remote", "get-url", "origin")
    if url is None or (origin_re and not re.fullmatch(origin_re, url)):
        return False, "origin 이 보관함이 아님·조회 실패"
    if ok("status", "--porcelain") != "":
        return False, "작업 폴더가 깨끗하지 않음 — 전용 복제본에서만"
    if ok("rev-parse", "--abbrev-ref", "HEAD") != "main":
        return False, "main 이 아님"
    base = ok("rev-parse", "HEAD") or ""
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        return False, "HEAD 모름"
    if run("fetch", "-q", "origin", "main").returncode or ok("rev-parse", "FETCH_HEAD") != base:
        return False, bridge.RACE_FETCH
    for rel, (text, new_only) in files.items():
        p = folder / rel
        if new_only and p.exists():
            return False, f"이미 있음(다른 세션이 먼저 깨움): {rel}"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    names = sorted(files)
    if run("add", "--", *names).returncode or sorted(run("diff", "--cached", "--name-only").stdout.split()) != names \
            or run("commit", "-q", "-m", msg).returncode:
        run("reset", "-q", "--hard", base)
        return False, "커밋 실패·바뀐 파일이 예상과 다름"
    p = run("push", "-q", "--porcelain", "origin", "HEAD:main")
    if p.returncode != 0 or "[up to date]" in p.stdout:
        run("reset", "-q", "--hard", base)
        return False, bridge.RACE_PUSH
    return True, "push 성공"


def claim(folder, ids, now, added_at=_added_at, git="git", origin_re=bridge.INBOX_ORIGIN_RE):
    """id 마다 표식 wakes/<id>.md 를 main 에 push 선점. 성공하면 (True, PR 용 메모 글). now 는 서버 시각."""
    if not ids or len(ids) > MAX_IDS or len(set(ids)) != len(ids) or not all(ID_RE.fullmatch(i) for i in ids):
        return False, "id 목록이 비었거나 형식·개수가 틀림"
    s = scan(folder, now, added_at)
    bad = [i for i in ids if i not in s["due"]]
    if bad:
        return False, f"깨울 대상 아님(이미 깨움·회신 옴·20분 전·GPT 처리 중·최근 깨우기): {','.join(bad)}"
    files = {f"wakes/{i}.md": (marker_text(i, now), True) for i in ids}
    done, why = _push_files(folder, files, f"gpt wake claim {','.join(ids)}", git, origin_re)
    return (True, memo_text(ids, now, s.get("paths"))) if done else (False, why)


def mark_notified(folder, ids, now, git="git", origin_re=bridge.INBOX_ORIGIN_RE):
    files = {}
    for i in ids:
        p = Path(folder) / "wakes" / f"{i}.md"
        if not ID_RE.fullmatch(i) or not p.exists():
            return False, f"표식 없음: {i}"
        files[f"wakes/{i}.md"] = (p.read_text(encoding="utf-8") + f"notified: {now.astimezone(timezone.utc).isoformat()}\n", False)
    return _push_files(folder, files, f"gpt wake notified {','.join(ids)}", git, origin_re)


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("due").add_argument("folder")
    for name in ("claim", "notified"):
        m = sub.add_parser(name)
        m.add_argument("folder")
        m.add_argument("ids", nargs="+")
    a = ap.parse_args(argv)
    now = bridge.trusted_now()
    if now is None:
        print("보류: GitHub 서버 시각을 못 읽었거나 내 시계와 10초 넘게 다름 — 깨우지 않음", file=sys.stderr)
        return 3
    if a.cmd == "due":
        print(json.dumps(scan(a.folder, now), ensure_ascii=False))
        return 0
    done, out = (claim if a.cmd == "claim" else mark_notified)(a.folder, a.ids, now)
    if not done:
        print(f"거부: {out}", file=sys.stderr)
        return 2
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
