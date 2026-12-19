"""동결 파일 변경 차단 (PR 시험용, 읽기 전용, 네트워크 없음).

  python tools/freeze_guard.py <기준가지> [<검사할 커밋, 기본 HEAD>]

기준 가지(보통 origin/main)에 있는 registry/freezes.json 의 `files` 패턴에 걸리는 파일을 이 PR 이 바꾸면 종료 1.
- 판정에 쓰는 표는 PR 쪽이 아니라 **기준 가지 쪽** 이다 → 한 PR 이 표에서 항목을 지우면서 그 파일을 같이 고쳐 빠져나갈 수 없다.
  풀려면 항목(또는 files)을 지우는 PR 을 먼저 따로 머지한다 (그 PR 은 고정 파일을 건드리면 안 됨).
- 날짜(until)는 보지 않는다: files 가 있는 항목은 표에서 지울 때까지 유효.
- fail-closed: 기준 가지의 표를 못 읽거나 git 이 실패하면 1(표 파일 자체가 없던 가지는 '동결 없음' 으로 통과).
패턴은 fnmatch (`*` 는 `/` 도 포함 → hq_core/*.py 는 하위 폴더까지).
"""
import fnmatch
import json
import subprocess
import sys


def _git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True, timeout=120)


def base_table(base):
    """기준 가지의 freezes.json → dict, 파일이 없던 가지면 None. 그 밖의 실패는 예외."""
    r = _git("cat-file", "-e", f"{base}:registry/freezes.json")
    if r.returncode != 0:
        if _git("rev-parse", "--verify", "-q", f"{base}^{{commit}}").returncode != 0:
            raise RuntimeError(f"기준 {base} 를 git 에서 못 찾음")
        return None
    r = _git("show", f"{base}:registry/freezes.json")
    if r.returncode != 0:
        raise RuntimeError(f"기준 표를 못 읽음: {r.stderr.strip()}")
    return json.loads(r.stdout)


def changed(base, head):
    r = _git("diff", "--name-only", "--no-renames", f"{base}...{head}")
    if r.returncode != 0:
        raise RuntimeError(f"변경 목록을 못 읽음: {r.stderr.strip()}")
    return [x for x in r.stdout.splitlines() if x]


def violations(table, files):
    out = []
    for it in (table or {}).get("items", []):
        pats = it.get("files") or []
        for f in files:
            if any(fnmatch.fnmatchcase(f, p) for p in pats):
                out.append((f, it.get("id", "?"), it.get("name", "")))
    return out


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    base, head = argv[1], (argv[2] if len(argv) > 2 else "HEAD")
    try:
        tbl = base_table(base)
        files = changed(base, head)
    except Exception as e:  # noqa: BLE001 — 못 읽으면 막는다
        print(f"동결 검사 못 함(막음): {e}")
        return 1
    bad = violations(tbl, files)
    if not bad:
        print(f"동결 파일 변경 없음 (바뀐 파일 {len(files)}개, 동결 항목 {sum(1 for i in (tbl or {}).get('items', []) if i.get('files'))}개)")
        return 0
    for f, i, n in bad:
        print(f"동결 위반: {f} ← {i} ({n})")
    print("동결 파일이라 머지 불가. 되돌리거나, 동결을 풀기로 한 뒤 registry/freezes.json 의 해당 항목을 지우는 PR 을 먼저 따로 머지 (docs: registry/README.md '동결 통합표').")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
