"""열린 PR 파일·제목 수집 (읽기 전용 · gh api GET 만 · 비용 0). workplan 의 --open-prs 입력을 만든다.

  python prototype/hq_chat/workplan_collect.py ai-hq chart-ai-engine ... > open_prs.json

출력 {"files": {"경로 또는 저장소:경로": ["저장소#번호", …]}, "titles": {"저장소#번호": 제목}, "unknown": [못 읽은 저장소]}.
못 읽은 저장소는 unknown 에 적는다 (겹침 0 으로 세지 않음 — overlap.py 와 같은 원칙). 쓰기·댓글·머지 호출 없음.
"""
import json
import subprocess
import sys

OWNER = "lsyzxc123-tech"
HOME = "ai-hq"


def _get(path):
    r = subprocess.run(["gh", "api", "-X", "GET", path], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:200])
    return json.loads(r.stdout)


def collect(repos, get=_get):
    out = {"files": {}, "titles": {}, "unknown": []}
    for repo in repos:
        try:
            prs, page = [], 1
            while True:
                chunk = get(f"repos/{OWNER}/{repo}/pulls?state=open&per_page=100&page={page}")
                prs += chunk
                if len(chunk) < 100:
                    break
                page += 1
            for p in prs:
                ref = f"{repo}#{p['number']}"
                out["titles"][ref] = p.get("title") or ""
                page = 1
                while True:
                    fs = get(f"repos/{OWNER}/{repo}/pulls/{p['number']}/files?per_page=100&page={page}")
                    for f in fs:
                        key = f["filename"] if repo == HOME else f"{repo}:{f['filename']}"
                        out["files"].setdefault(key, []).append(ref)
                    if len(fs) < 100:
                        break
                    page += 1
        except (RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as e:
            out["unknown"].append({"repo": repo, "error": str(e)[:200]})
    return out


if __name__ == "__main__":
    json.dump(collect(sys.argv[1:] or [HOME]), sys.stdout, ensure_ascii=False, indent=1)
