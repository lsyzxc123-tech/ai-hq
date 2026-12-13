"""도메인 지시(보관함 GitHub 이슈) 회신 단계 — 끝난 지시마다 이슈에 답 댓글 1개 + 닫기.

셸을 거치지 않고(gh 를 인자 목록으로 부름, 본문은 표준 입력 JSON) 이슈 글이 명령에 끼어들 틈을 없앤다.
- 열린 이슈·댓글은 쪽(page)을 끝까지 넘겨 읽는다 (최대 10쪽, 넘치면 멈추고 실패 = 놓치는 대신 사람 확인)
- 같은 지시의 회신(계정 주인이 쓴 `**상태** · \\`id\\`` 댓글)이 이미 있으면 댓글은 건너뛰고 닫기만
- 하는 일은 댓글 달기·닫기뿐. 그 밖의 쓰기 없음

실행 (보관함 HQ_INBOX 를 받은 뒤, 지시 상태를 커밋·push 한 다음):
  python dashboard/issue_reply.py import            # 보관함 이슈(전부, 쪽 넘김)를 orders.jsonl 에 합침 (= orders.py import-issues)
  python dashboard/issue_reply.py reply             # 끝난 지시마다 댓글·닫기
  python dashboard/issue_reply.py reply --dry-run   # 할 일만 출력
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orders  # noqa: E402

REPO = f"{orders.OWNER}/ai-hq-inbox"
MAX_PAGES = 10


class ReplyError(RuntimeError):
    pass


def gh(args, payload=None):
    """gh api 를 인자 목록으로 (셸 없음). → 파싱한 JSON. 실패면 ReplyError."""
    cmd = ["gh", "api", *args]
    if payload is not None:
        cmd += ["--input", "-"]
    out = subprocess.run(cmd, input=json.dumps(payload) if payload is not None else None,
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise ReplyError(f"gh api {args[0] if args else ''} 실패")
    return json.loads(out.stdout) if out.stdout.strip() else None


def pages(call, path):
    items = []
    for n in range(1, MAX_PAGES + 1):
        got = call(["-X", "GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={n}"])
        if not isinstance(got, list):
            raise ReplyError("목록이 아님")
        items += got
        if len(got) < 100:
            return items
    raise ReplyError(f"{MAX_PAGES}쪽 넘음 → 사람 확인")


def run(call=gh, path=orders.PATH, dry=False):
    """→ [(이슈 번호, 지시 id, 한 일)] 한 일 = 댓글+닫기 / 닫기만(이미 회신) / (dry) 계획"""
    open_issues = pages(call, f"repos/{REPO}/issues?state=open")
    done = []
    for r in orders.issue_replies(open_issues, path):
        n = r["issue"]
        comments = pages(call, f"repos/{REPO}/issues/{n}/comments")
        has = orders.already_replied(comments, r["id"])
        if dry:
            done.append((n, r["id"], "닫기만(계획)" if has else "댓글+닫기(계획)"))
            continue
        if not has:
            call(["-X", "POST", f"repos/{REPO}/issues/{n}/comments"], {"body": r["body"]})
        call(["-X", "PATCH", f"repos/{REPO}/issues/{n}"], {"state": "closed"})
        done.append((n, r["id"], "닫기만(이미 회신)" if has else "댓글+닫기"))
    return done


def import_all(call=gh, path=orders.PATH):
    """보관함 이슈 전부(열림·닫힘, 쪽 넘김) → orders.import_issues. → (추가, 취소, 막힘)"""
    return orders.import_issues(pages(call, f"repos/{REPO}/issues?state=all&sort=created&direction=desc"), path)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["import", "reply"])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "import":
            added, cancelled, blocked = import_all()
            print(f"추가 {added} · 취소 반영 {cancelled} · 글 거부(막힘) {blocked}")
            return
        for n, oid, what in run(dry=a.dry_run):
            print(f"#{n} {oid} {what}")
    except ReplyError as e:
        sys.exit(f"회신 멈춤: {e}")


if __name__ == "__main__":
    main()
