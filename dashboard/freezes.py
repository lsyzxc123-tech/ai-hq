"""동결 현황 통합표 검사·출력 (읽기 전용, 네트워크 없음).

  python dashboard/freezes.py check [형제저장소폴더]   표 모양·원본 대조 (오류 있으면 종료 1)
  python dashboard/freezes.py show                     표 출력

원본은 고치지 않는다. 대시보드·예약과 연결하지 않는다(A2 고정 파일 밖의 새 파일).
형제저장소폴더(예: ai-hq 와 나란한 폴더)를 주면 그 안의 저장소 원본에 날짜가 있는지도 본다. 없으면 그 항목은 건너뛰고 알린다.
"""
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATH = ROOT / "registry" / "freezes.json"
KEYS = {"id", "name", "scope", "since", "until", "release_condition",
        "source_repo", "source_path", "verified_by", "note"}
OPTIONAL = {"prs", "files"}  # 선택 칸: prs = 동결 대상 PR ["저장소#번호", …](승인 대기 화면이 읽음), files = 건드리면 PR 시험이 막는 파일 패턴(tools/freeze_guard.py)
PR_REF = re.compile(r"^[\w.-]+#\d{1,5}$")
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ID = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
NO_FILE = {"project-memory"}  # 원본이 파일이 아닌 곳


def load():
    return json.loads(PATH.read_text(encoding="utf-8"))


def _date_ok(s):
    if not isinstance(s, str) or not ISO.match(s):
        return False
    try:
        date.fromisoformat(s)
    except ValueError:
        return False
    return True


def check(tbl, root=ROOT, siblings=None):
    """(오류 목록, 건너뜀 목록)"""
    err, skipped = [], []
    if tbl.get("version") != 1:
        err.append("version 은 1")
    if not _date_ok(tbl.get("updated")):
        err.append("updated 날짜 형식")
    items = tbl.get("items")
    if not isinstance(items, list) or not items:
        return err + ["items 가 비어 있음"], skipped
    seen = set()
    for it in items:
        i = it.get("id", "?")
        if not KEYS <= set(it) or set(it) - KEYS - OPTIONAL:
            err.append(f"{i}: 칸이 다름 (빠짐 {sorted(KEYS - set(it))} 더 있음 {sorted(set(it) - KEYS - OPTIONAL)})")
            continue
        if "prs" in it and not (isinstance(it["prs"], list) and all(isinstance(x, str) and PR_REF.match(x) for x in it["prs"])):
            err.append(f"{i}: prs 는 '저장소#번호' 문자열 목록")
            continue
        if "files" in it and not (isinstance(it["files"], list) and it["files"] and all(
                isinstance(x, str) and x.strip() and not x.startswith("/") and ".." not in x.split("/") and "\\" not in x
                for x in it["files"])):
            err.append(f"{i}: files 는 저장소 안 상대 경로·패턴 문자열의 비어 있지 않은 목록")
            continue
        if not ID.match(i) or i in seen:
            err.append(f"{i}: id 형식 또는 중복")
        seen.add(i)
        for k in ("name", "scope", "release_condition", "source_repo", "source_path", "note"):
            if not isinstance(it[k], str) or not it[k].strip():
                err.append(f"{i}: {k} 비어 있음")
        if not _date_ok(it["since"]):
            err.append(f"{i}: since 날짜 형식")
        if it["until"] is not None:
            if not _date_ok(it["until"]):
                err.append(f"{i}: until 날짜 형식")
            elif _date_ok(it["since"]) and it["until"] < it["since"]:
                err.append(f"{i}: until 이 since 보다 앞")
        if it["verified_by"] not in ("checked", "unchecked"):
            err.append(f"{i}: verified_by 는 checked|unchecked")
        if it["source_repo"] in NO_FILE and it["verified_by"] == "checked":
            err.append(f"{i}: 파일 아닌 원본은 checked 불가")
        if it["verified_by"] == "checked":
            err += _check_source(it, root, siblings, skipped)
    err += _check_a2(items, root)
    err += _check_numleak(items, root)
    return err, skipped


def _check_source(it, root, siblings, skipped):
    i, repo, rel = it["id"], it["source_repo"], it["source_path"]
    if repo == "ai-hq":
        p = root / rel
    elif siblings and (Path(siblings) / repo).is_dir():
        p = Path(siblings) / repo / rel
    else:
        skipped.append(f"{i}: {repo} 저장소 없음 — 원본 대조 NOT_RUN")
        return []
    if not p.is_file():
        return [f"{i}: 원본 파일 없음 {repo}/{rel}"]
    if it["until"] and not rel.endswith(".json"):  # json 원본은 아래 전용 검사가 대조
        txt = p.read_text(encoding="utf-8")
        u = it["until"]
        forms = [re.escape(u), rf"(?<![\d-]){u[5:]}(?![\d])", rf"(?<![\d/]){int(u[5:7])}/{int(u[8:])}(?![\d])"]
        if not any(re.search(f, txt) for f in forms):
            return [f"{i}: 원본에 날짜 {u} 가 없음 ({repo}/{rel})"]
    return []


def _by_id(items, i):
    return next((x for x in items if x.get("id") == i), None)


def _check_a2(items, root):
    it = _by_id(items, "a2-baseline")
    fz = json.loads((root / "registry" / "a2_freeze.json").read_text(encoding="utf-8"))
    if not fz.get("active"):  # 판정이 끝나 고정이 꺼짐: 표에도 없어야 정상
        return ["a2_freeze.json 이 꺼졌는데 표에 a2-baseline 이 남음 — 표를 고칠 것"] if it else []
    if not it:
        return ["a2_freeze.json 이 켜져 있는데 표에 a2-baseline 항목 없음"]
    e = []
    if it.get("since") != fz["attempt_start"][:10]:
        e.append(f"a2-baseline: since 가 a2_freeze attempt_start({fz['attempt_start'][:10]}) 와 다름")
    if it.get("until") is None or it["until"] <= it["since"]:
        e.append("a2-baseline: until 은 since 뒤 날짜여야 함")
    return e


def _check_numleak(items, root):
    it = _by_id(items, "numleak-pending")
    nl = json.loads((root / "dashboard" / "numleak_pending.json").read_text(encoding="utf-8"))
    ds = {x["until"] for x in nl.get("items", [])}
    if not it:
        # 12-23 대표 승인으로 항목 종료. 대기 줄이 남아 있는데 동결표에 없으면 날짜 없이 쉬는 경보가 생기므로 막는다.
        return [f"numleak_pending.json 에 대기 {len(ds)}종이 있는데 동결표에 numleak-pending 항목 없음"] if nl.get("items") else []
    if ds and (len(ds) > 1 or it["until"] not in ds):
        return [f"numleak-pending: until {it['until']} 가 원본 날짜 {sorted(ds)} 와 다름"]
    return []


def show(tbl):
    for it in tbl["items"]:
        mark = "" if it["verified_by"] == "checked" else " (원본 미확인)"
        print(f"- {it['name']}: {it['since']} ~ {it['until'] or '날짜 없음'}{mark}\n"
              f"    범위: {it['scope']}\n    해제: {it['release_condition']}\n"
              f"    원본: {it['source_repo']} {it['source_path']}")


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "check"
    tbl = load()
    if cmd == "check":
        err, skipped = check(tbl, siblings=argv[2] if len(argv) > 2 else None)
        for s in skipped:
            print("건너뜀:", s)
        for e in err:
            print("오류:", e)
        print(f"동결표 v{tbl.get('version')}: 항목 {len(tbl.get('items', []))}개 · 오류 {len(err)} · 건너뜀 {len(skipped)}")
        return 1 if err else 0
    if cmd == "show":
        show(tbl)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
