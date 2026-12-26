"""읽기 전용 찾기 한 번 (대표 PC·세션 어디서나): 명부 저장소를 읽고 → 후보 → 순위 → 보고(마크다운) + progress.json v1 모양을 stdout 으로.
  python prototype/finder/repo_finder.py [--raw 파일.json]   (--raw 는 이미 읽어 둔 자료로 다시 계산, 네트워크 없음)
쓰기 0: 파일을 만들지 않는다 (필요하면 리다이렉트). 코디네이터가 이 출력을 사건 때 status/progress.json 에 쓰는 건 별도 승인 항목."""
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ = HERE.parents[1]
sys.path.insert(0, str(HERE))
import repo_collect as collect  # noqa: E402
import repo_rank as rank  # noqa: E402


def owner_todo_count():
    n = 0
    for line in (HQ / "roadmap.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("- [ ]") and "(너)" in line and "~~" not in line:
            n += 1
    return n


def roadmap_items():
    """roadmap.md 의 미완료 항목을 (프로젝트·단계·글·무게·지금 여기·진행 중)로. '## 프로젝트' 아래 '### 단계' 아래 '- [ ]' 줄."""
    proj = stage = ""
    out, flags = [], {}
    for line in (HQ / "roadmap.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            proj = line[3:].strip()
        elif line.startswith("### "):
            stage = line[4:].strip()
        else:
            f = flags.setdefault((proj, stage), {"here": False, "doing": False})
            if line.startswith("> 진행:") and "지금 여기" in line:
                f["here"] = True
            if line.startswith("- [~]"):
                f["doing"] = True
            if line.startswith("- [ ]"):
                text = line[5:].strip()
                w = re.search(r"\{(\d)\}\s*$", text)
                out.append({"project": proj, "stage": stage, "text": text, "weight": int(w.group(1)) if w else 1})
    for it in out:
        f = flags[(it["project"], it["stage"])]
        it["here"], it["doing"] = f["here"], f["doing"]
    return out


def main(argv):
    now = datetime.now(timezone.utc)
    raw = json.loads(Path(argv[argv.index("--raw") + 1]).read_text(encoding="utf-8")) if "--raw" in argv else collect.collect()
    fr = json.loads((HQ / "registry" / "freezes.json").read_text(encoding="utf-8"))
    cands, skipped = rank.build(raw, now, owner_todos=owner_todo_count(), freezes=fr, roadmap_items=roadmap_items())
    out = {"asOf": now.astimezone(rank.KST).strftime("%Y-%m-%d %H:%M KST"), "read": {k: len(v) for k, v in raw.items()}, "missing": raw.get("missing", []),
           "top": rank.diversify(cands, 5), "groups": rank.groups(cands, now), "rest": [c["id"] for c in cands[5:]], "skipped": skipped, "progress": rank.to_progress(cands, now.astimezone(rank.KST).strftime("%Y-%m-%d %H:%M KST"))}
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
