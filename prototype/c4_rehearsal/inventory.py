"""C4 이관 대상 목록: 각 저장소 origin/main 의 예약 워크플로를 읽기만 해서 표로 만든다(합성·읽기 전용, 네트워크·쓰기 0).
분류는 파일 안의 낱말(비밀 이름·외부 서비스 낱말)과 아래 동결 표로만 한다. 비밀 값은 읽지 않고 이름만 센다.
사용: python -m prototype.c4_rehearsal.inventory <저장소 폴더들이 있는 상위 폴더> [--json]"""
import json
import re
import subprocess
import sys

import yaml

REPOS = {  # 저장소 → (부서 표시, 동결·보류 이름, 풀리는 날(KST 기준 날짜 문자열))
    "ai-hq": ("본사", "a2-baseline", "2027-01-19"),
    "ai-securities-engine": ("증권사", "securities-review-freeze", "2027-01-06"),
    "price-tag-atlas-pipeline": ("PTA", "pta-verdict", "2027-01-07"),
    "chart-ai-engine": ("차트", None, None),
    "earnings-ai-engine": ("실적", None, None),
    "swing-lab-engine": ("스윙", None, None),
}
NEEDS = (  # (필요 이름, 찾을 낱말) — 승인 대상 단위(S): 외부 접속 허용·비밀 보관·비용
    ("telegram", r"TELEGRAM"), ("anthropic-api", r"ANTHROPIC_API_KEY|api\.anthropic"), ("anthropic-admin", r"ANTHROPIC_ADMIN"),
    ("broker", r"APCA_|alpaca"), ("sec", r"SEC_USER_AGENT"), ("market-data", r"yfinance|stooq|finance\.yahoo"),
    ("youtube", r"YT_|youtube|YOUTUBE"), ("media-render", r"ffmpeg|ELEVEN|tts"), ("stats-api", r"BLS_API|CENSUS_API"),
    ("pages-publish", r"DASHBOARD_(PASSWORD|TOKEN)|pages"),
)


def git(repo, *a):
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, check=True).stdout


def rows(base):
    out = []
    for repo, (dept, frz, until) in REPOS.items():
        path = f"{base}/{repo}"
        files = [f for f in git(path, "ls-tree", "--name-only", "origin/main", ".github/workflows/").split() if f.endswith(".yml")]
        for f in files:
            raw = git(path, "show", f"origin/main:{f}")
            d = yaml.safe_load(raw) or {}
            on = d.get(True, d.get("on", {})) or {}
            cron = [c["cron"] for c in (on.get("schedule") or [])] if isinstance(on, dict) else []
            secrets = sorted(set(re.findall(r"secrets\.([A-Z0-9_]+)", raw)))
            needs = ["github"] + [n for n, rx in NEEDS if re.search(rx, raw, re.I)]
            writes = bool(re.search(r"git push|git commit|STATE_REPO_TOKEN|CORE_REPO_TOKEN|HQ_INBOX_TOKEN|contents: write", raw))
            out.append({"dept": dept, "repo": repo, "workflow": f.split("/")[-1], "name": d.get("name"), "cron": cron,
                        "dispatch": isinstance(on, dict) and "workflow_dispatch" in on, "secrets": secrets, "needs": needs,
                        "writes_private": writes, "hold": frz, "hold_until": until})
    return out


def tier(r):
    """이관 난이도(낮을수록 먼저). 추가로 필요한 외부 접속·비밀·비용의 개수로만 센다. 점수 아님, 승인 묶음 크기를 보려는 용도."""
    extra = [n for n in r["needs"] if n != "github"]
    if "broker" in extra or "youtube" in extra:
        return 4
    if "anthropic-api" in extra or "anthropic-admin" in extra or "media-render" in extra:
        return 3
    if "telegram" in extra or "sec" in extra or "stats-api" in extra:
        return 2
    return 1 if not extra else 2


def plan(rs):
    sched = [r for r in rs if r["cron"]]
    for r in sched:
        r["tier"] = tier(r)
        r["movable_before_verdict"] = r["hold"] is None
    return sorted(sched, key=lambda r: (not r["movable_before_verdict"], r["tier"], r["repo"], r["workflow"]))


if __name__ == "__main__":
    rs = plan(rows(sys.argv[1]))
    if "--json" in sys.argv:
        print(json.dumps(rs, ensure_ascii=False, indent=1))
    else:
        for r in rs:
            print("|".join([r["dept"], r["workflow"], ",".join(r["cron"]), str(r["tier"]), "지금후보" if r["movable_before_verdict"] else f"{r['hold']}→{r['hold_until']}",
                            "+".join(n for n in r["needs"] if n != "github") or "-", "쓰기" if r["writes_private"] else "읽기"]))
