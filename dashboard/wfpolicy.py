"""워크플로 보안 정책 공통 검사 (읽기만, 비용 0, 보고만).

계열사마다 따로 있던 워크플로 검사(PTA `tests/test_security.py` 13규칙, chart·swing·earnings 엔진 `tests/test_core.py`)
중 어느 저장소에나 맞는 규칙만 한 표로 옮겼다. 검사가 없는 저장소(증권사 엔진·벤처·본사)도 이 표 하나로 같은 기준을 본다.
저장소 파일은 고치지 않고, 예약·대시보드에도 아직 연결하지 않았다 (연결은 별도 결정).

규칙 (id · 수준 · 내용)
  P0 높음  워크플로 파일을 읽지 못함 (YAML 오류·jobs 없음. 검사를 못 했다는 뜻이라 표에서 빠지지 않게 센다)
  P1 높음  `uses:` 가 커밋 SHA(40자) 고정이 아님 (로컬 `./` action 은 제외)
  P2 중간  워크플로 맨 위 `permissions:` 선언 없음 (기본 토큰 권한을 그대로 받음)
  P3 참고  쓰기 권한(`write`)을 받는 워크플로·작업 (허용일 수 있음, 목록만)
  P4 높음  `pull_request_target`·`issue_comment` 로 돎 (남의 PR·댓글로 특권 실행)
  P5 중간  이 저장소 `actions/checkout` 이 `persist-credentials: false` 없이 토큰을 남김 (그 작업의 실제 권한에 쓰기가 없을 때만.
           작업에 permissions 가 있으면 그것, 없으면 맨 위 permissions 를 본다.
           다른 저장소를 그 저장소 토큰으로 받는 checkout 은 결과를 거기에 쓰는 의도된 경로라 뺀다)
  P6 중간  시크릿을 워크플로·작업 전체 env 에 넣음 (모든 단계가 받음)
  P7 높음  `run:` 안에 외부 입력 식(`github.event.*`·자유 글자 `inputs.*`·`github.head_ref`)을 바로 넣음 (셸 주입).
           choice·boolean·number 입력은 값이 정해져 있어 뺀다
  P8 중간  공개 저장소에서 `upload-artifact`·`GITHUB_STEP_SUMMARY` 사용 (실행 결과가 누구에게나 보임).
           단계 셸이 `tools/quiet.sh` 면 요약을 비공개 기록으로 돌리므로 뺀다
  P9 참고  `workflow_run` 으로 돎 (기본 브랜치 권한으로 다른 실행 뒤에 돎. 앞 실행이 남의 PR 이면 위험, 목록만)

실행: python dashboard/wfpolicy.py <저장소 폴더> [...] [--public 이름,이름] [--json]
"""
import json
import re
import sys
from pathlib import Path

import yaml

RULES = {
    "P0": ("높음", "워크플로 파일을 읽지 못함"),
    "P1": ("높음", "action 이 커밋 SHA 고정 아님"),
    "P2": ("중간", "맨 위 permissions 선언 없음"),
    "P3": ("참고", "쓰기 권한 받음"),
    "P4": ("높음", "남의 PR·댓글로 특권 실행"),
    "P5": ("중간", "checkout 이 토큰을 남김"),
    "P6": ("중간", "시크릿이 전체 env 에 있음"),
    "P7": ("높음", "run 안에 외부 입력 식"),
    "P8": ("중간", "공개 저장소에 실행 결과 게시"),
    "P9": ("참고", "workflow_run 으로 돎"),
}
SHA = re.compile(r"[^@\s]+@[0-9a-f]{40}")
RISKY_EVENTS = ("pull_request_target", "issue_comment")
INJECT = re.compile(r"\$\{\{\s*(github\.event\.inputs\.\w+|inputs\.\w+|github\.event\.|github\.head_ref)")
FIXED_INPUT_TYPES = ("choice", "boolean", "number", "environment")
SECRET = re.compile(r"secrets\.(?!GITHUB_TOKEN\b)")


def _on(doc):
    on = doc.get("on", doc.get(True))  # YAML 이 맨 `on` 을 True 로 읽는다
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return {str(x) for x in on}
    return {str(k) for k in (on or {})}


def _fixed_inputs(doc):
    """값이 정해진 입력 이름 (workflow_dispatch·workflow_call 의 choice·boolean·number·environment)."""
    on = doc.get("on", doc.get(True))
    names = set()
    if isinstance(on, dict):
        for ev in ("workflow_dispatch", "workflow_call"):
            for k, v in ((on.get(ev) or {}).get("inputs") or {}).items():
                if isinstance(v, dict) and v.get("type") in FIXED_INPUT_TYPES:
                    names.add(k)
    return names


def _injects(run, fixed):
    for m in INJECT.finditer(run):
        ref = m.group(1)
        if ref.startswith(("inputs.", "github.event.inputs.")) and ref.rsplit(".", 1)[1] in fixed:
            continue
        return True
    return False


def _shell(doc, job, step):
    for holder in (step, (job.get("defaults") or {}).get("run") or {}, (doc.get("defaults") or {}).get("run") or {}):
        if isinstance(holder, dict) and holder.get("shell"):
            return str(holder["shell"])
    return ""


def _writes(perms):
    if perms == "write-all":
        return True
    return isinstance(perms, dict) and any(v == "write" for v in perms.values())


def _steps(job):
    return [s for s in (job.get("steps") or []) if isinstance(s, dict)]


def check_workflow(name, text, public=False):
    """워크플로 파일 하나 → [(규칙 id, 위치 설명)]. 읽지 못하는 파일은 P0 하나로 알린다."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return [("P0", f"{name}: YAML 을 읽지 못함")]
    if not isinstance(doc, dict) or not isinstance(doc.get("jobs"), dict):
        return [("P0", f"{name}: jobs 가 없음")]
    out = []
    jobs = {k: v for k, v in doc["jobs"].items() if isinstance(v, dict)}
    top = doc.get("permissions")
    if top is None:
        out.append(("P2", name))
    if _writes(top):
        out.append(("P3", f"{name}: {top}"))
    for event in sorted(_on(doc) & set(RISKY_EVENTS)):
        out.append(("P4", f"{name}: {event}"))
    if "workflow_run" in _on(doc):
        out.append(("P9", name))
    fixed = _fixed_inputs(doc)
    if SECRET.search(json.dumps(doc.get("env") or {})):
        out.append(("P6", f"{name}: 워크플로 env"))
    for jid, job in jobs.items():
        if _writes(job.get("permissions")):
            out.append(("P3", f"{name}:{jid}: {job.get('permissions')}"))
        if SECRET.search(json.dumps(job.get("env") or {})):
            out.append(("P6", f"{name}:{jid} env"))
        job_writes = _writes(job["permissions"] if "permissions" in job else top)  # 작업 권한이 맨 위 권한을 대신한다
        uses_job = job.get("uses")  # 재사용 워크플로 호출
        if isinstance(uses_job, str) and not uses_job.startswith("./") and not SHA.fullmatch(uses_job):
            out.append(("P1", f"{name}:{jid}: {uses_job}"))
        for i, s in enumerate(_steps(job)):
            where = f"{name}:{jid}:{s.get('name') or i}"
            uses = s.get("uses")
            if isinstance(uses, str):
                if not uses.startswith("./") and not uses.startswith("docker://") and not SHA.fullmatch(uses):
                    out.append(("P1", f"{where}: {uses}"))
                w = s.get("with") or {}
                if uses.startswith("actions/checkout@") and not job_writes and not ("repository" in w and "token" in w):
                    if w.get("persist-credentials") is not False:
                        out.append(("P5", where))
                if public and uses.startswith("actions/upload-artifact@"):
                    out.append(("P8", f"{where}: upload-artifact"))
            run = s.get("run")
            if isinstance(run, str):
                if _injects(run, fixed):
                    out.append(("P7", where))
                if public and "GITHUB_STEP_SUMMARY" in run and "quiet.sh" not in _shell(doc, job, s):
                    out.append(("P8", f"{where}: GITHUB_STEP_SUMMARY"))
    return out


def scan_repo(repo_dir, public=False):
    wf = Path(repo_dir) / ".github" / "workflows"
    files = sorted(list(wf.glob("*.yml")) + list(wf.glob("*.yaml"))) if wf.is_dir() else []
    found = []
    for f in files:
        found += check_workflow(f.name, f.read_text(encoding="utf-8", errors="replace"), public=public)
    return {"workflows": len(files), "findings": found}


def summary(results):
    """{저장소: scan_repo 결과} → 규칙별 건수 표 (마크다운)."""
    ids = list(RULES)
    lines = ["| 저장소 | 워크플로 | " + " | ".join(ids) + " |", "|---|---" + "|---" * len(ids) + "|"]
    for repo, r in results.items():
        counts = {k: 0 for k in ids}
        for rule, _ in r["findings"]:
            if rule in counts:
                counts[rule] += 1
        lines.append(f"| {repo} | {r['workflows']} | " + " | ".join(str(counts[k]) for k in ids) + " |")
    return "\n".join(lines)


def main(argv):
    as_json = "--json" in argv
    public = set()
    args = [a for a in argv if a != "--json"]
    if "--public" in args:
        i = args.index("--public")
        public = set(args[i + 1].split(","))
        del args[i:i + 2]
    results = {Path(d).name: scan_repo(d, public=Path(d).name in public) for d in args}
    print(json.dumps(results, ensure_ascii=False, indent=1) if as_json else summary(results))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
