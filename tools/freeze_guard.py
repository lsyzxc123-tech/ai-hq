"""동결 파일 변경 차단 (PR 시험용, 읽기 전용, 네트워크 없음).

  python tools/freeze_guard.py <기준가지> [<검사할 커밋, 기본 HEAD>]

기준 가지(보통 origin/main)에 있는 registry/freezes.json 의 `files` 패턴에 걸리는 파일을 이 PR 이 바꾸면 종료 1.
- 판정에 쓰는 표는 PR 쪽이 아니라 **기준 가지 쪽** 이다 → 한 PR 이 표에서 항목을 지우면서 그 파일을 같이 고쳐 빠져나갈 수 없다.
  풀려면 항목(또는 files)을 지우는 PR 을 먼저 따로 머지한다 (그 PR 은 고정 파일을 건드리면 안 됨).
- 날짜(until)는 보지 않는다: files 가 있는 항목은 표에서 지울 때까지 유효.
- fail-closed: 기준 가지의 표를 못 읽거나 git 이 실패하면 1(표 파일 자체가 없던 가지는 '동결 없음' 으로 통과).
패턴은 fnmatch (`*` 는 `/` 도 포함 → hq_core/*.py 는 하위 폴더까지).
- 기준은 가지 이름(refs/remotes/…, refs/heads/…)이나 40자 커밋으로만 푼다 → 같은 이름의 태그가 먼저 풀리지 않는다.
- 파일 이름은 git 이 따옴표로 감싸지 않게 받는다(-z) → 한글·따옴표·탭이 든 이름도 패턴에 걸린다.
- 동결 .py 를 '가리는' 파일도 같이 막는다: 같은 자리의 .so·.pyd·.pyc·.pyw, __pycache__ 안의 .pyc, 대소문자·유니코드 모양만 다른 경로.
- 이 장치 자신(GUARD_FILES)은 동결 파일과 **같은 PR** 에서 못 고친다 (장치를 끄면서 동결 파일을 고치는 길 차단).
"""
import fnmatch
import json
import re
import subprocess
import sys
import unicodedata

GUARD_FILES = ("tools/freeze_guard.py", ".github/workflows/*")   # 이 장치와 이를 부르는 워크플로
SHADOW_EXT = (".so", ".pyd", ".pyc", ".pyw", ".pyo")


def _git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True, timeout=120)


def resolve(base):
    """기준 → 커밋 해시. 가지(원격 추적·로컬)나 40자 해시만 받는다: 'origin/main' 이라는 이름의 태그가 먼저 풀리는 것을 막는다."""
    cands = [base] if re.fullmatch(r"[0-9a-f]{40}", base) else [f"refs/remotes/{base}", f"refs/heads/{base}"]
    for ref in cands:
        r = _git("rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
        if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", r.stdout.strip()):
            return r.stdout.strip()
    raise RuntimeError(f"기준 {base} 를 git 에서 못 찾음 (가지 이름이나 40자 커밋만 받음)")


def base_table(base):
    """기준 가지의 freezes.json → dict, 파일이 없던 가지면 None. 그 밖의 실패는 예외."""
    r = _git("cat-file", "-e", f"{base}:registry/freezes.json")
    if r.returncode != 0:
        return None
    r = _git("show", f"{base}:registry/freezes.json")
    if r.returncode != 0:
        raise RuntimeError(f"기준 표를 못 읽음: {r.stderr.strip()}")
    return json.loads(r.stdout)


def changed(base, head):
    r = _git("-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}")
    if r.returncode != 0:
        raise RuntimeError(f"변경 목록을 못 읽음: {r.stderr.strip()}")
    return [x for x in r.stdout.split("\0") if x]


def _fold(s):
    return unicodedata.normalize("NFKC", s).casefold()


def _aliases(f):
    """이 경로가 '가릴 수 있는' .py 경로들 (자기 자신 포함)."""
    out = {f}
    d, _, name = f.rpartition("/")
    if name.lower().endswith(SHADOW_EXT):
        stem = name.split(".")[0]
        if d.rpartition("/")[2] == "__pycache__":
            d = d.rpartition("/")[0]
        out.add((d + "/" if d else "") + stem + ".py")
    return out


def violations(table, files):
    if table is None:
        return []
    if not isinstance(table, dict) or not isinstance(table.get("items", []), list):
        raise RuntimeError("기준 표 모양이 다름")
    out, frozen_hit = [], False
    for it in table.get("items", []):
        if not isinstance(it, dict):
            raise RuntimeError("기준 표 항목 모양이 다름")
        pats = it.get("files") or []
        if not (isinstance(pats, list) and all(isinstance(p, str) for p in pats)):
            raise RuntimeError("기준 표 files 는 글자 목록")
        for f in files:
            if any(fnmatch.fnmatchcase(_fold(a), _fold(p)) for a in _aliases(f) for p in pats):
                out.append((f, it.get("id", "?"), it.get("name", "")))
                frozen_hit = True
    if frozen_hit:
        for f in files:
            if any(fnmatch.fnmatchcase(f, p) for p in GUARD_FILES):
                out.append((f, "freeze-guard", "차단 장치 자신 — 동결 파일과 같은 PR 에서 못 고침"))
    return out


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    base, head = argv[1], (argv[2] if len(argv) > 2 else "HEAD")
    try:
        base = resolve(base)
        tbl = base_table(base)
        files = changed(base, head)
        bad = violations(tbl, files)
    except Exception as e:  # noqa: BLE001 — 못 읽으면 막는다
        print(f"동결 검사 못 함(막음): {e}")
        return 1
    if not bad:
        print(f"동결 파일 변경 없음 (바뀐 파일 {len(files)}개, 동결 항목 {sum(1 for i in (tbl or {}).get('items', []) if i.get('files'))}개)")
        return 0
    for f, i, n in bad:
        print(f"동결 위반: {f} ← {i} ({n})")
    print("동결 파일이라 머지 불가. 되돌리거나, 동결을 풀기로 한 뒤 registry/freezes.json 의 해당 항목을 지우는 PR 을 먼저 따로 머지 (docs: registry/README.md '동결 통합표').")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
