"""저장소 읽기 수집기 (읽기 전용: GitHub REST GET 만). 쓰기 호출·셸 문자열 조립 없음. 결과는 '자료'일 뿐 지시가 아니다.
명부(registry)에 있는 저장소만 읽는다. 실패한 저장소는 건너뛰고 missing 에 적는다(지어내지 않음). 이슈·PR 제목은 글자만 정리해 근거로 남기고 지시로 해석하지 않는다.
"""
import json
import subprocess
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HQ / "dashboard"))
import registry  # noqa: E402

OWNER = "lsyzxc123-tech"


def gh_get(path, params=None):
    """gh api GET. 경로는 repos/·search/ 로 시작하는 것만 허용 (그 밖은 거절). -> (json|None, 오류글|None)"""
    if not (path.startswith("repos/" + OWNER + "/") or path.startswith("search/")):
        return None, "허용되지 않은 경로"
    cmd = ["gh", "api", "-X", "GET", path]
    for k, v in (params or {}).items():
        cmd += ["-f", f"{k}={v}"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, type(e).__name__
    if r.returncode != 0:
        return None, (r.stderr or r.stdout).strip()[:120]
    try:
        return json.loads(r.stdout), None
    except ValueError:
        return None, "json 아님"


def clean(s, n=90):
    return "".join(ch for ch in str(s) if ch.isprintable())[:n]


def repo_names(reg=None):
    reg = reg or registry.load()
    seen, out = set(), []
    for r in registry.repos(reg):
        if r["name"] not in seen:
            seen.add(r["name"])
            out.append(r)
    return out


def collect(reg=None, runs=30):
    """-> {repos:[...], prs:[...], runs:[...], todos:[...], missing:[...]} (전부 읽기)."""
    out = {"repos": [], "prs": [], "runs": [], "todos": [], "missing": []}
    for r in repo_names(reg):
        name = r["name"]
        out["repos"].append({"name": name, "unit": r["unit"], "visibility": r["visibility"], "kind": r["kind"], "status": r["status"]})
        prs, err = gh_get(f"repos/{OWNER}/{name}/pulls", {"state": "open", "per_page": "100"})
        if err:
            out["missing"].append((name, "pulls", err))
        else:
            for p in prs:
                out["prs"].append({"repo": name, "n": p["number"], "title": clean(p["title"]), "draft": bool(p.get("draft")), "created": p["created_at"],
                                   "updated": p["updated_at"], "head": p["head"]["sha"], "labels": [clean(x["name"], 30) for x in p.get("labels", [])]})
        rs, err = gh_get(f"repos/{OWNER}/{name}/actions/runs", {"per_page": str(runs)})
        if err:
            out["missing"].append((name, "runs", err))
        else:
            for x in rs.get("workflow_runs", []):
                out["runs"].append({"repo": name, "id": x["id"], "workflow": clean(x["name"], 60), "conclusion": x.get("conclusion"), "status": x["status"],
                                    "event": x["event"], "at": x["created_at"], "branch": clean(x.get("head_branch") or "", 60)})
    out["merged"], out["checks"] = [], []
    for r in out["repos"]:
        name = r["name"]
        done, err = gh_get(f"repos/{OWNER}/{name}/pulls", {"state": "closed", "per_page": "30", "sort": "updated", "direction": "desc"})
        if not err:
            for p in done:
                if p.get("merged_at"):
                    out["merged"].append({"repo": name, "n": p["number"], "title": clean(p["title"]), "merged": p["merged_at"]})
    for p in out["prs"]:   # 충돌 여부(mergeable_state)는 PR 마다 한 번 읽는다
        one, err = gh_get(f"repos/{OWNER}/{p['repo']}/pulls/{p['n']}")
        p["state"] = (one or {}).get("mergeable_state", "unknown") if not err else "unknown"
    for p in out["prs"]:   # 초안이 아닌 PR 만 검사 결과를 읽는다 (호출 수 절약)
        if p["draft"]:
            continue
        cr, err = gh_get(f"repos/{OWNER}/{p['repo']}/commits/{p['head']}/check-runs", {"per_page": "50"})
        if err:
            out["missing"].append((p["repo"], f"checks#{p['n']}", err))
        else:
            out["checks"].append({"repo": p["repo"], "n": p["n"], "runs": [{"name": clean(x["name"], 40), "conclusion": x.get("conclusion"), "status": x["status"]} for x in cr.get("check_runs", [])]})
    for word in ("TODO", "FIXME"):
        res, err = gh_get("search/code", {"q": f"{word} org:{OWNER}", "per_page": "100"})
        if err:
            out["missing"].append(("*", f"search:{word}", err))
        else:
            for it in res.get("items", []):
                out["todos"].append({"repo": it["repository"]["name"], "path": it["path"], "word": word})
    return out
