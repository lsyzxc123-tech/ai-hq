"""화면 결정 버튼(승인 요청·거절·보류·취소) → 보관함 '[결정]' 이슈 → 검증된 '요청 카드' (효력 0).

원칙 (감사 12-14 7절, 헌장 8·6: Access 로그인·화면 버튼은 승인 서명이 아니다, 침묵은 승인 아님)
- 지금 효력 있는 승인은 **채팅 결정 카드 → 원장 chat_cited** 뿐이다. 화면 버튼의 실제 효력은 A1·서명 키(approver.pub) 등록 뒤 서명 경로로만 붙인다 (보류 중).
- 그래서 이 모듈은 decisions.csv·원장·머지·워크플로를 **쓰지도 부르지도 않는다**. 하는 일은 열린 '[결정]' 이슈를 검사해
  '요청 카드'(대상·HEAD·만료·상태)를 만들고, 이슈에 달 안내 댓글을 돌려주는 것뿐이다. 카드는 어디에서도 승인 근거로 읽히지 않는다
  (ledgergate.py 는 원장 jsonl 의 사용자 원문 줄만 본다 — 이 카드는 그 형식이 아님).
- 접수 id 는 지시와 같은 o… 한 가지다 (Worker 가 같은 규칙으로 만든 요청 id).

검사 (하나라도 걸리면 카드 상태 REJECTED + 이유, fail-closed):
- 글쓴이가 계정 주인(login·author_association OWNER·사람 계정, PR 아님), 제목·본문이 Worker 가 만든 모양 그대로, 제목과 본문이 같은 말
- 저장소가 명부(registry/units.yaml)에 있고 PR 이 열려 있음 (취소는 PR 상태 안 봄)
- 승인 요청: 누른 때 묶인 head = PR 지금 head, 누른 뒤 72시간 안 (지나면 EXPIRED)
- 거절·보류: head 가 달라도 카드는 만들되 '대상 바뀜' 표시 (더 안전한 쪽)
- 같은 접수 id 는 한 번만 (뒤의 것은 REJECTED), 이슈 쓴 사람이 주인이 아니면 무시(댓글도 안 줌)

카드 상태: REQUEST_ONLY(효력 0, 채팅 결정 대기) / EXPIRED / REJECTED.
사용: python dashboard/decisions_web.py cards [--issues-json 파일]   # 보관함 열린 이슈를 gh 로 읽음, 카드 JSON 출력 (아무것도 안 씀)
"""
import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

OWNER = "lsyzxc123-tech"
INBOX_ISSUES = "repos/lsyzxc123-tech/ai-hq-inbox/issues?state=open"
TITLE_RE = re.compile(r"^\[결정\] ([A-Za-z0-9._-]{1,60})#(\d{1,6}) (승인|거절|보류|취소)$")
BODY_RE = re.compile(r"^결정: (승인|거절|보류|취소)\n저장소: ([A-Za-z0-9._-]{1,60})\nPR: (\d{1,6})\nhead: ([0-9a-f]{40}|-)\n\n요청 id: (o[0-9]{14}[a-z0-9]{4})$")
TTL_HOURS = 72
FMT = "%Y-%m-%dT%H:%M:%SZ"
REPLY = ("**요청 접수 · 효력 없음** · `{rid}`\n\n{repo}#{number} {decision} 요청 (HEAD `{head7}`, 만료 {expires}). "
         "화면 버튼은 승인 서명이 아니라 요청입니다. 확정은 채팅 결정 카드에서 하세요. 이 요청으로는 머지·실행·원장 기록이 일어나지 않습니다.")


def _parse(ts):
    try:
        return datetime.strptime(str(ts), FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def is_owner_issue(it, owner=OWNER):
    if not isinstance(it, dict) or "pull_request" in it:
        return False
    user = it.get("user") if isinstance(it.get("user"), dict) else {}
    return user.get("login") == owner and user.get("type", "User") == "User" and it.get("author_association") == "OWNER"


def parse_issue(it):
    """이슈 → ({repo, number, decision, head, rid}, '') 또는 (None, 이유)."""
    t = TITLE_RE.match(str(it.get("title") or ""))
    b = BODY_RE.match(str(it.get("body") or "").replace("\r\n", "\n").strip())
    if not t or not b:
        return None, "제목·본문이 결정 이슈 모양이 아님"
    if (t.group(3), t.group(1), int(t.group(2))) != (b.group(1), b.group(2), int(b.group(3))):
        return None, "제목과 본문의 결정·저장소·번호가 다름"
    head = "" if b.group(4) == "-" else b.group(4)
    if t.group(3) != "취소" and not head:
        return None, "승인·거절·보류에 묶인 head 가 없음"
    return {"repo": t.group(1), "number": int(t.group(2)), "decision": t.group(3), "head": head, "rid": b.group(5)}, ""


def default_repos():
    import registry
    return {r["name"] for r in registry.repos(registry.load())}


def _pr_info(repo, number):
    try:
        out = subprocess.run(["gh", "api", "-X", "GET", f"repos/{OWNER}/{repo}/pulls/{number}"], capture_output=True, text=True, timeout=30)
        d = json.loads(out.stdout) if out.returncode == 0 else None
    except Exception:
        return None
    sha = str(((d or {}).get("head") or {}).get("sha") or "").lower() if isinstance(d, dict) else ""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return None
    return {"head": sha, "state": d.get("state"), "merged": bool(d.get("merged"))}


def cards(issues, now=None, repos=None, pr_info=None, owner=OWNER):
    """열린 결정 이슈 → 요청 카드 목록 [{issue, rid, repo, number, decision, head, expires, state, why, reply}].
    주인이 쓴 이슈가 아닌 것은 카드에 넣지 않는다 (읽지도 답하지도 않음). 이 함수는 읽기만 한다."""
    now = now or datetime.now(timezone.utc)
    repos = default_repos() if repos is None else repos
    pr_info = pr_info or _pr_info
    out, seen = [], set()
    for it in sorted((i for i in issues if isinstance(i, dict)), key=lambda i: (str(i.get("created_at") or ""), i.get("number") or 0)):
        if not str(it.get("title") or "").startswith("[결정]") or it.get("state") != "open" or not is_owner_issue(it, owner):
            continue
        n = it.get("number")
        d, why = parse_issue(it)
        at = _parse(it.get("created_at"))
        card = {"issue": n, "rid": (d or {}).get("rid", ""), "repo": (d or {}).get("repo", ""), "number": (d or {}).get("number", 0),
                "decision": (d or {}).get("decision", ""), "head": (d or {}).get("head", ""), "expires": "", "state": "REJECTED", "why": why, "reply": ""}
        out.append(card)
        if not d or at is None:
            card["why"] = why or "이슈 작성 시각을 못 읽음"
            continue
        card["expires"] = (at + timedelta(hours=TTL_HOURS)).strftime(FMT)
        if d["rid"] in seen:
            card["why"] = "같은 접수 id 가 이미 있음"
            continue
        seen.add(d["rid"])
        if d["repo"] not in repos:
            card["why"] = f"명부에 없는 저장소 {d['repo']}"
            continue
        if d["decision"] != "취소":
            info = pr_info(d["repo"], d["number"])
            if not info or not info.get("head"):
                card["why"] = "PR 지금 상태를 확인 못 함 → 막음 (다시 누르기)"
                continue
            if info.get("merged") or info.get("state") != "open":
                card["why"] = "PR 이 열려 있지 않음 (머지·닫힘)"
                continue
            changed = not (info["head"].startswith(d["head"]) or d["head"].startswith(info["head"]))
            if d["decision"] == "승인" and now >= at + timedelta(hours=TTL_HOURS):
                card.update(state="EXPIRED", why="누른 지 72시간이 지남 → 다시 눌러야 함")
                continue
            if d["decision"] == "승인" and changed:
                card["why"] = f"누른 뒤 PR 이 바뀜 ({d['head'][:7]} → {info['head'][:7]}) → 다시 눌러야 함"
                continue
            card["why"] = f"누른 뒤 PR 이 바뀜 ({d['head'][:7]} → {info['head'][:7]})" if changed else ""
        else:
            card["why"] = ""
        card["state"] = "REQUEST_ONLY"
        card["reply"] = REPLY.format(rid=d["rid"], repo=d["repo"], number=d["number"], decision=d["decision"],
                                     head7=(d["head"] or "-")[:7], expires=card["expires"])
    return out


def fetch_issues():
    """열린 이슈 전부 (쪽 넘김, 최대 10쪽). 읽기 실패·10쪽 초과면 아무것도 안 함 — 100개 넘는 열린 이슈에서 요청을 조용히 놓치지 않으려고."""
    import issue_reply
    try:
        return issue_reply.pages(issue_reply.gh, INBOX_ISSUES)
    except issue_reply.ReplyError as e:
        raise SystemExit(f"보관함 이슈를 못 읽음 ({e}) → 아무것도 안 함")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["cards"])
    ap.add_argument("--issues-json", default=None)
    a = ap.parse_args(argv)
    issues = json.loads(Path(a.issues_json).read_text(encoding="utf-8")) if a.issues_json else fetch_issues()
    print(json.dumps(cards(issues), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
