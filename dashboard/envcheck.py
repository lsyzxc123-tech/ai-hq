"""시크릿 이전 점검: 공개 실행 저장소의 시크릿이 'main 전용 환경(main-only)'으로 묶였는지 본다 (읽기만, 비용 0).

보는 것 (값은 절대 다루지 않는다 — 시크릿 이름과 워크플로 파일만)
  ① 워크플로: PR 로 안 도는 작업 중 시크릿을 쓰는 작업에 `environment:` 가 있는가 (없으면 빨강)
  ② PR 로 도는 작업이 받는 시크릿: 명부에서 `scope: repo`(읽기 전용 등 저장소에 남기기로 한 것)가 아니면 빨강
  ③ 명부 토큰의 `env_moved: YYYY-MM-DD`: 사용자가 Settings → Environments 로 옮긴 걸 확인했다고 적은 날. 없으면 노랑

신호등: 초록(모두 됨) · 노랑(워크플로는 됐고 옮김 확인 대기) · 빨강(워크플로에 구멍)
GitHub 시크릿 목록 API 는 읽기 권한을 새로 줘야 해서 쓰지 않는다 (옮김은 사람이 확인해 명부에 적는다).

실행: python dashboard/envcheck.py
"""
import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

import yaml

HQ = Path(__file__).resolve().parent.parent
ROOT = HQ.parent
sys.path.insert(0, str(HQ / "dashboard"))
OWNER = "lsyzxc123-tech"
KST = timezone(timedelta(hours=9))
SECRET_RE = re.compile(r"secrets\.([A-Za-z0-9_]+)")
PR_EVENTS = ("pull_request", "pull_request_target")


def run(*cmd, cwd=None, timeout=120):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, errors="replace")
    except Exception:
        return None


def triggers(doc):
    on = doc.get("on", doc.get(True, {}))  # YAML 이 `on` 을 True 로 읽는 경우
    if isinstance(on, str):
        return [on]
    if isinstance(on, list):
        return [str(x) for x in on]
    return [str(k) for k in (on or {})]


def secret_names(job):
    names = set(SECRET_RE.findall(json.dumps(job, ensure_ascii=False))) - {"GITHUB_TOKEN"}
    if job.get("secrets") == "inherit":
        names.add("(inherit)")
    return names


def scan_workflows(repo_dir):
    """→ (환경 없는 작업 'wf:job' 목록, PR 로 도는 작업이 받는 시크릿 이름 집합, 쓰는 시크릿 이름 전체)"""
    missing, pr_secrets, used = [], set(), set()
    wf_dir = Path(repo_dir) / ".github" / "workflows"
    for f in sorted(list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml"))):
        try:
            doc = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except Exception:
            missing.append(f"{f.name}: 읽을 수 없음")
            continue
        is_pr = any(t in PR_EVENTS for t in triggers(doc))
        for jname, job in (doc.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            names = secret_names(job)
            used |= names
            if not names:
                continue
            if is_pr:
                pr_secrets |= names
            elif not job.get("environment"):
                missing.append(f"{f.name}:{jname}")
    return missing, pr_secrets, used


def judge(repo, reg_tokens, missing, pr_secrets, used):
    """저장소 하나의 신호등 한 줄 (순수 계산 — 시험하기 쉽게 분리)."""
    mine = [t for t in reg_tokens if t.get("secret_in") == repo]
    repo_scope = {t["name"] for t in mine if t.get("scope") == "repo"}
    must_move = [t["name"] for t in mine if t.get("scope") != "repo"]
    moved = [t["name"] for t in mine if t.get("scope") != "repo" and t.get("env_moved")]
    unmoved = [n for n in must_move if n not in moved]
    bad_pr = sorted(pr_secrets - repo_scope)
    notes = []
    level = "초록"
    if missing:
        level = "빨강"
        notes.append(f"환경 지정이 빠진 작업 {len(missing)}개 ({', '.join(missing[:4])}{' …' if len(missing) > 4 else ''})")
    if bad_pr:
        level = "빨강"
        notes.append(f"PR 로 도는 작업이 시크릿을 받음: {', '.join(bad_pr)}")
    if level != "빨강" and unmoved:
        level = "노랑"
        notes.append(f"환경으로 옮김 확인 대기: {', '.join(unmoved)}")
    return {"repo": repo, "level": level, "missing_env": missing, "pr_secrets": bad_pr,
            "moved": moved, "unmoved": unmoved, "repo_scope": sorted(repo_scope),
            "untracked": sorted(used - {t["name"] for t in mine} - {"(inherit)"}), "note": " · ".join(notes)}


def targets():
    import registry
    reg = registry.load()
    toks = registry.tokens(reg)
    repos = [r["name"] for r in registry.repos(reg) if r.get("kind") == "실행" and r.get("visibility") == "public"]
    return repos, toks


def scan():
    repos, toks = targets()
    rows, missed = [], []
    with tempfile.TemporaryDirectory() as tmp:
        for repo in repos:
            d = Path(tmp) / repo
            r = run("git", "clone", "-q", "--depth", "1", f"https://github.com/{OWNER}/{repo}.git", str(d), timeout=300)
            if not r or r.returncode != 0:
                if (ROOT / repo / ".git").exists():  # 받기 실패 → 옆 폴더 (낡았을 수 있음)
                    d = ROOT / repo
                else:
                    missed.append(repo)
                    continue
            rows.append(judge(repo, toks, *scan_workflows(d)))
    return [{"checked_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "repos": rows, "missed": missed}]


def todo(result):
    r = result[0]
    rows = []
    for x in r["repos"]:
        if x["level"] == "빨강":
            rows.append({"when": "지금", "rank": "0", "task": f"🚨 {x['repo']} 시크릿이 main 전용 환경 밖에 있음: {x['note']} → Claude 에게 '시크릿 환경 고쳐줘'",
                         "repo": "ai-hq", "link": "", "ref": "dashboard/envcheck.py"})
        elif x["level"] == "노랑":
            rows.append({"when": "날짜 없음", "rank": "9",
                         "task": f"{x['repo']} 시크릿을 main-only 환경으로 옮기고({', '.join(x['unmoved'])}) 저장소 시크릿 지운 뒤 Claude 에게 '시크릿 옮김 {x['repo']}'",
                         "repo": x["repo"], "link": f"https://github.com/{OWNER}/{x['repo']}/settings/environments", "ref": ""})
    if r["missed"]:
        rows.append({"when": "지금", "rank": "0", "task": f"시크릿 이전 점검이 못 읽은 저장소: {', '.join(r['missed'])}",
                     "repo": "ai-hq", "link": "", "ref": "dashboard/envcheck.py"})
    return rows


if __name__ == "__main__":
    res = scan()
    for x in res[0]["repos"]:
        print(f"{x['level']}  {x['repo']}  {x['note']}")
    for t in todo(res):
        print("-", t["task"])
