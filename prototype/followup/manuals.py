"""매뉴얼 증명 칸 (격리 시제품, 읽기 전용).

반복 업무 매뉴얼은 세 층이다: 프로세스(어떤 순서로) · 도구(무엇으로) · 증명(끝났다는 증거가 무엇인지).
앞 두 층은 문서가 이미 갖고 있다. 이 모듈은 셋째 층을 기계가 판정할 수 있는 모양으로 고정한다.

- 증명 칸 = 매뉴얼 문서 안의 ```proof 블록 하나(JSON): manual(id)·process(문서 안 제목)·tools(저장소 안 도구 경로)·proofs(증거 목록).
- 증거 한 줄 = id·kind·kind 별 칸. 칸 글에 {이름} 자리를 두면 약속 장부(promises.json)의 probe.params 로 채운다.
- 증거 종류(전부 기계 판정): pr_merged · file_exists · ci_green · result_pass · sha_equals · jsonl_last · jsonl_has.
- 근거 판정: True(확인) · False(아직 없음) · None(조회 못 함) · "BAD"(근거가 반대: CI 실패·결과 FAIL·지문 다름·줄 값 다름).
  여럿이면 하나라도 BAD → BAD, 모두 True → True, 하나라도 False → False, 그 밖(조회 실패) → None.
  사람이 말로 닫는 manual 종류는 없다 (그건 장부 closed 칸 몫). 기계 증거가 0개인 매뉴얼은 검사에서 걸린다.
- 이 모듈은 아무것도 쓰거나 실행하지 않는다. 어떤 출력도 승인·실행의 근거가 아니다 (effect=none).
- 공개 저장소라 증거 칸에 비공개 수치·비밀값을 적지 않는다. 경로·SHA·상태 값만.

실행: python prototype/followup/manuals.py check   (등록 매뉴얼 형식 검사, 틀리면 종료 1)
      python prototype/followup/manuals.py show    (매뉴얼별 프로세스·도구·증명 개수)
"""
import hashlib
import json
import re
import string
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ = HERE.parent.parent
REGISTRY = HERE / "manuals.json"
KINDS = {
    "pr_merged": ("repo", "number"),
    "file_exists": ("repo", "path"),
    "ci_green": ("repo", "sha"),
    "result_pass": ("repo", "path"),
    "sha_equals": ("repo", "path", "sha256"),
    "jsonl_last": ("repo", "path", "key", "value", "expect"),
    "jsonl_has": ("repo", "path", "match"),
}
BLOCK_RE = re.compile(r"```proof\n(.*?)\n```", re.S)
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{2,40}")
REPO_RE = re.compile(r"[\w.-]{1,60}")
SAFE_RE = re.compile(r"[\w./-]{1,100}")      # 자리에 들어가는 값 (공백·따옴표·셸 글자 없음)
SHA_RE = re.compile(r"[0-9a-f]{7,40}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
PLACE = string.Formatter()


def _places(obj):
    """값 안의 {이름} 자리 이름 집합."""
    out = set()
    if isinstance(obj, str):
        try:
            for _, name, _, _ in PLACE.parse(obj):
                if name:
                    out.add(name)
        except ValueError:
            out.add("?")
    elif isinstance(obj, dict):
        for v in obj.values():
            out |= _places(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= _places(v)
    return out


def _fill(obj, params):
    if isinstance(obj, str):
        return obj.format_map(params)
    if isinstance(obj, dict):
        return {k: _fill(v, params) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_fill(v, params) for v in obj]
    return obj


def _safe_path(p):
    return isinstance(p, str) and bool(p) and not p.startswith(("/", "\\")) and ".." not in Path(p).parts and "\\" not in p


def load_registry():
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def read_block(doc_text, manual_id):
    """문서 글에서 manual == manual_id 인 ```proof 블록 → (딕셔너리 | None, 문제 문자열 | None)."""
    found = None
    for raw in BLOCK_RE.findall(doc_text):
        try:
            d = json.loads(raw)
        except ValueError:
            return None, "proof 블록이 JSON 이 아님"
        if isinstance(d, dict) and d.get("manual") == manual_id:
            if found is not None:
                return None, "같은 manual 블록이 둘 이상"
            found = d
    return (found, None) if found else (None, f"문서에 manual={manual_id} proof 블록 없음")


def check_block(block, doc_text, root=HQ):
    """증명 칸 형식 → 문제 목록. 프로세스 제목이 문서에 있고, 도구 경로가 있고, 기계 증거가 1개 이상."""
    bad = []
    proc = block.get("process")
    if not isinstance(proc, str) or not proc.strip() or not any(ln.strip() == proc.strip() for ln in doc_text.splitlines()):
        bad.append("process 는 문서 안 제목 줄 그대로")
    tools = block.get("tools")
    if not isinstance(tools, list) or not tools:
        bad.append("tools 비어 있음")
    else:
        for t in tools:
            if not _safe_path(t) or not (Path(root) / t).is_file():
                bad.append(f"도구 없음: {t}")
    proofs = block.get("proofs")
    if not isinstance(proofs, list) or not proofs:
        return bad + ["proofs 비어 있음"]
    seen = set()
    for i, p in enumerate(proofs):
        tag = f"증거 {i + 1}"
        if not isinstance(p, dict) or p.get("kind") not in KINDS:
            bad.append(f"{tag}: kind 는 {'·'.join(KINDS)}")
            continue
        if not isinstance(p.get("id"), str) or not ID_RE.fullmatch(p["id"]):
            bad.append(f"{tag}: id 모양 틀림")
        elif p["id"] in seen:
            bad.append(f"{tag}: id 중복")
        else:
            seen.add(p["id"])
        if not isinstance(p.get("what"), str) or not p["what"].strip():
            bad.append(f"{tag}: what 없음")
        for k in KINDS[p["kind"]]:
            if k not in p:
                bad.append(f"{tag}: {k} 없음")
        if p["kind"] == "jsonl_last" and not isinstance(p.get("expect"), dict):
            bad.append(f"{tag}: expect 는 객체")
        if p["kind"] == "jsonl_has" and not isinstance(p.get("match"), dict):
            bad.append(f"{tag}: match 는 객체")
        if isinstance(p.get("path"), str) and not _safe_path(p["path"].replace("{", "").replace("}", "")):
            bad.append(f"{tag}: path 는 저장소 안 상대 경로")
        if isinstance(p.get("sha256"), str) and "{" not in p["sha256"] and not SHA256_RE.fullmatch(p["sha256"]):
            bad.append(f"{tag}: sha256 은 64자리 16진수")
    return bad


def check_all(root=HQ, registry=None):
    """등록된 매뉴얼 전부 → 문제 목록(빈 목록 = 통과)."""
    reg = registry if registry is not None else load_registry()
    bad, seen = [], set()
    items = reg.get("manuals") if isinstance(reg, dict) else None
    if not isinstance(items, list) or not items:
        return ["manuals 목록 없음"]
    for m in items:
        mid = m.get("id") if isinstance(m, dict) else None
        if not isinstance(mid, str) or not ID_RE.fullmatch(mid) or mid in seen:
            bad.append(f"매뉴얼 id 틀림·중복: {mid}")
            continue
        seen.add(mid)
        doc = m.get("doc")
        if not _safe_path(doc) or not (Path(root) / doc).is_file():
            bad.append(f"{mid}: 문서 없음")
            continue
        text = (Path(root) / doc).read_text(encoding="utf-8")
        block, why = read_block(text, mid)
        if why:
            bad.append(f"{mid}: {why}")
            continue
        bad += [f"{mid}: {b}" for b in check_block(block, text, root)]
    return bad


def get_block(manual_id, root=HQ, registry=None):
    reg = registry if registry is not None else load_registry()
    for m in reg.get("manuals", []):
        if m.get("id") == manual_id:
            text = (Path(root) / m["doc"]).read_text(encoding="utf-8")
            return read_block(text, manual_id)[0]
    return None


def check_params(manual_id, params, only=None, root=HQ, registry=None):
    """약속 장부 probe 의 params·only 가 그 매뉴얼 증거를 채우는지 → 문제 목록."""
    block = get_block(manual_id, root, registry)
    if block is None:
        return [f"등록 안 된 매뉴얼: {manual_id}"]
    if not isinstance(params, dict):
        return ["params 는 객체"]
    proofs = block.get("proofs", [])
    ids = {p.get("id") for p in proofs}
    if only is not None and (not isinstance(only, list) or not only or not set(only) <= ids):
        return ["only 는 이 매뉴얼 증거 id 의 비어 있지 않은 목록"]
    bad = []
    chosen = [p for p in proofs if only is None or p.get("id") in only]
    need = set()
    for p in chosen:
        need |= _places(p)
    for name in sorted(need):
        v = params.get(name)
        if name not in params:
            bad.append(f"params.{name} 없음")
        elif name.endswith("sha256"):
            if not (isinstance(v, str) and SHA256_RE.fullmatch(v)):
                bad.append(f"params.{name} 은 64자리 소문자 16진수")
        elif name == "sha" or name.endswith("_sha"):
            if not (isinstance(v, str) and SHA_RE.fullmatch(v)):
                bad.append(f"params.{name} 는 소문자 16진수 7~40자")
        elif name in ("pr", "number") or name.endswith("_pr"):
            if not (type(v) is int and v > 0):
                bad.append(f"params.{name} 는 양의 정수")
        elif not (isinstance(v, str) and SAFE_RE.fullmatch(v) and ".." not in v):
            bad.append(f"params.{name} 는 글자·숫자·._/- 만")
    return bad


def _jsonl(raw):
    rows = []
    for ln in raw.decode("utf-8", "replace").splitlines():
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            rows.append(d)
    return rows


def _same(row, want):
    return all(str(row.get(k)) == str(v) for k, v in want.items())


def prove(p, f):
    """채워진 증거 한 줄 → True·False·None·'BAD'. f = {'merged','exists','ci','read'} 조회 함수 모음."""
    k = p["kind"]
    if k == "pr_merged":
        return f["merged"](p["repo"], int(p["number"]))
    if k == "file_exists":
        return f["exists"](p["repo"], p["path"])
    if k == "ci_green":
        return f["ci"](p["repo"], p["sha"])
    raw = f["read"](p["repo"], p["path"])
    if raw is None:
        return None
    if raw is False:
        return False
    if k == "sha_equals":
        return True if hashlib.sha256(raw).hexdigest() == str(p["sha256"]).lower() else "BAD"
    if k == "result_pass":
        try:
            d = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return "BAD"
        res = d.get("result") if isinstance(d, dict) else None
        if res == "PASS" or (isinstance(d, dict) and d.get("ok") is True and "result" not in d):
            return True
        if res == "NOT_RUN":
            return False
        return "BAD"
    rows = _jsonl(raw)
    if k == "jsonl_has":
        return any(_same(r, p["match"]) for r in rows)
    if k == "jsonl_last":
        mine = [r for r in rows if str(r.get(p["key"])) == str(p["value"])]
        if not mine:
            return False
        return True if _same(mine[-1], p["expect"]) else "BAD"
    return None


def proof_fact(manual_id, params, only, f, root=HQ, registry=None):
    """매뉴얼 증거 전부(또는 only)를 근거로 모아 한 값으로. 알 수 없는 매뉴얼·틀린 params 는 None."""
    block = get_block(manual_id, root, registry)
    if block is None or check_params(manual_id, params, only, root, registry):
        return None
    vals = []
    for p in block["proofs"]:
        if only is not None and p["id"] not in only:
            continue
        vals.append(prove(_fill(p, params), f))
    if not vals:
        return None
    if any(v == "BAD" for v in vals):
        return "BAD"
    if all(v is True for v in vals):
        return True
    if any(v is False for v in vals):
        return False
    return None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else "show"
    if cmd == "check":
        bad = check_all()
        for b in bad:
            print("틀림:", b)
        print(f"매뉴얼 {len(load_registry().get('manuals', []))}개, 문제 {len(bad)}개")
        return 1 if bad else 0
    if cmd == "show":
        for m in load_registry().get("manuals", []):
            b = get_block(m["id"]) or {}
            print(f"{m['id']}: 도구 {len(b.get('tools', []))} · 증거 {len(b.get('proofs', []))} · {m['doc']}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
