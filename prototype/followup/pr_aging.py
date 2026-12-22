"""열린 PR 노화·대체 판정 (격리 시제품, 읽기 전용, 권고만).

승인 목록(dashboard/approval_queue.py)에는 나이 칸이 없어서 오래된 초안·대체된 PR 을 손으로 판정해 왔다.
열린 PR 목록(GitHub API 모양)만 받아 나이·멈춘 날 수·대체 관계·선행 PR 을 계산하고 권고 한 칸을 붙인다.

- 권고: close_candidate(다른 PR 이 이 PR 을 대체한다고 적음) · review(14일 멈춤 또는 초안 21일째) · wait(동결·선행 대기) · keep.
- 내용이 낡았는지(다른 머지로 필요 없어졌는지)는 못 본다. 그건 사람·AI 판정 몫.
- 대체 관계는 PR 제목·본문의 정해진 모양만 인정한다: `supersedes #N` · `#N 대체` · `#N 을/를 대체`. 같은 저장소 안에서만.
- 선행은 제목의 `(#N 위)` 모양만. 선행 PR 이 아직 열려 있으면 wait.
- 동결·날짜 대기 PR 은 호출 쪽이 held 로 넘긴다(동결 명부를 글로 해석하지 않음). held 는 멈춰 있어도 review 로 올리지 않는다.
- PR 을 닫거나 고치지 않는다. 승인·실행의 근거가 아니다 (effect=none).

실행: python prototype/followup/pr_aging.py 저장소 [저장소 …]     (gh 로 열린 PR 을 읽어 JSON 출력)
"""
import json
import re
import subprocess
import sys
from datetime import datetime, timezone

OWNER = "lsyzxc123-tech"
STALE_DAYS = 14
AGING_DAYS = 7
OLD_DRAFT_DAYS = 21   # 댓글·본문 수정만으로 갱신 시각이 바뀌므로 초안은 만든 날 기준도 같이 본다
SUPER_RE = re.compile(r"supersedes\s+#(\d{1,5})\b|#(\d{1,5})\s*(?:을|를)?\s*대체", re.I)
STACK_RE = re.compile(r"\(#(\d{1,5})\s*위\)")


def _ts(v):
    try:
        x = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return x if x.tzinfo else x.replace(tzinfo=timezone.utc)


def _days(a, now):
    return None if a is None else max(0, (now - a).days)


def superseded(prs):
    """{대체된 번호: 대체한 번호}. 자기 자신을 가리키는 건 버린다."""
    out = {}
    for p in prs:
        n = p.get("number")
        text = f"{p.get('title') or ''}\n{p.get('body') or ''}"
        for m in SUPER_RE.finditer(text):
            old = int(m.group(1) or m.group(2))
            if old != n:
                out[old] = n
    return out


def judge(prs, now, held=(), extra=()):
    """한 저장소의 열린 PR → 판정 줄 목록. extra: 대체 관계를 찾을 때 같이 볼 PR(예: 최근 머지된 것)."""
    open_n = {p.get("number") for p in prs}
    sup = superseded(list(prs) + list(extra))
    held = set(held)
    rows = []
    for p in prs:
        n = p.get("number")
        age = _days(_ts(p.get("created_at")), now)
        idle = _days(_ts(p.get("updated_at")), now)
        base = [int(x) for x in STACK_RE.findall(p.get("title") or "")]
        waiting_on = [b for b in base if b in open_n and b != n]
        if n in sup:
            rec, why = "close_candidate", f"#{sup[n]} 이 대체한다고 적음"
        elif n in held:
            rec, why = "wait", "동결·날짜 대기"
        elif waiting_on:
            rec, why = "wait", "선행 " + ", ".join(f"#{b}" for b in waiting_on) + " 열림"
        elif idle is None:
            rec, why = "keep", "갱신 시각 모름"
        elif idle >= STALE_DAYS:
            rec, why = "review", f"{idle}일 멈춤"
        elif p.get("draft") and age is not None and age >= OLD_DRAFT_DAYS:
            rec, why = "review", f"초안 {age}일째"
        else:
            rec, why = "keep", ""
        bucket = "unknown" if idle is None else "stale" if idle >= STALE_DAYS else "aging" if idle >= AGING_DAYS else "fresh"
        rows.append({"number": n, "draft": bool(p.get("draft")), "age_days": age, "idle_days": idle, "bucket": bucket,
                     "recommend": rec, "why": why, "superseded_by": sup.get(n), "waiting_on": waiting_on})
    order = {"close_candidate": 0, "review": 1, "wait": 2, "keep": 3}
    rows.sort(key=lambda r: (order[r["recommend"]], -(r["idle_days"] or 0), r["number"] or 0))
    return rows


def summary(rows):
    return {k: sum(1 for r in rows if r["recommend"] == k) for k in ("close_candidate", "review", "wait", "keep")}


def _gh(repo):
    out = subprocess.run(["gh", "api", "-X", "GET", f"repos/{OWNER}/{repo}/pulls?state=open&per_page=100"],
                         capture_output=True, text=True, timeout=60)
    got = json.loads(out.stdout) if out.returncode == 0 else None
    return got if isinstance(got, list) else None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 2
    now = datetime.now(timezone.utc)
    out = {"effect": "none", "repos": {}}
    for repo in argv:
        try:
            prs = _gh(repo)
        except (OSError, ValueError, subprocess.SubprocessError):
            prs = None
        if prs is None:
            out["repos"][repo] = {"failed": True}   # 조회 실패를 '없음'으로 위장하지 않음
            continue
        rows = judge(prs, now)
        out["repos"][repo] = {"rows": rows, "summary": summary(rows), "truncated": len(prs) >= 100}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
