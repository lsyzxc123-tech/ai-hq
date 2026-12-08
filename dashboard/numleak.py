"""숫자 유출 점검: 비공개 저장소의 장부·한도·전략 숫자가 공개 저장소(파일·지난 커밋·모든 브랜치)에 있는지 찾는다.

왜: leakcheck.py 는 비밀값 모양과 '같은 줄' 만 본다. 장부 자산·손실 한도처럼 모양이 평범한 숫자는 못 잡는다.

방식 (읽기만, 비용 0, 새 비밀값 없음)
  1. 비공개 저장소에서 숫자를 뽑는다 (메모리에서만 씀. 파일·로그·결과에 값도 해시도 남기지 않는다 —
     숫자는 경우의 수가 작아서 해시 목록이 공개되면 거꾸로 풀린다).
       · 짝 지문   이름=값  (예: 설정 키 + 숫자). 키가 같고 값이 같을 때만 잡아 오탐이 적다.
       · 큰 숫자   유효숫자 5자리 이상 (잔고·금액 같은 것). 어디에 있든 잡는다.
  2. 공개 저장소의 지금 파일과 지난 커밋(모든 브랜치)에서 같은 지문을 찾는다.
  3. 결과에는 저장소·파일·줄·종류·개수만 적는다. 값·키 이름·비공개 원본 파일 이름은 적지 않는다.

비공개 저장소는 옆 폴더에 받아 둔 것만 읽는다 (비공개 값이 필요해 공개 Actions 에서는 못 돈다 → 로컬·매시 예약 회차).

실행: python dashboard/numleak.py            (지금 파일)
      python dashboard/numleak.py --history  (지난 커밋·모든 브랜치까지)
      NUMLEAK_SHOW_LOCAL=1 로 켜면 줄 내용을 가려서(숫자→#) 보여준다 (내 컴퓨터에서만. Actions 에서는 꺼짐).
"""
import csv
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
ROOT = HQ.parent
sys.path.insert(0, str(HQ / "dashboard"))
OUT = HQ / "dashboard" / "data" / "numleaks.json"
KST = timezone(timedelta(hours=9))
SHOW = os.environ.get("NUMLEAK_SHOW_LOCAL") == "1" and not os.environ.get("GITHUB_ACTIONS")

# 비공개 저장소 안에서 숫자를 뽑을 곳 (저장소 → 글로브). 코드·문서는 빼고 값이 사는 곳만.
SOURCES = {
    "ai-securities": ["firm/*.yaml", "firm/*.json", "ledger/*.csv", "ledger/*.json", "ops/*.json", "data/health/*.json"],
    "chart-ai": ["core/params.json"],
    "earnings-ai": ["core/params.json"],
    "swing-lab": ["core/params.json", "config.yaml"],
    "price-tag-atlas": ["config/*.json"],
}
TEXT_EXT = {".py", ".js", ".ts", ".json", ".yaml", ".yml", ".toml", ".md", ".txt", ".sh", ".html", ".csv", ".cfg", ".ini", ".tsv"}
SKIP_PUBLIC = ("package-lock.json", "yarn.lock", "poetry.lock", "Pipfile.lock")
NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?![\w])")
PAIR = re.compile(r"""["']?([A-Za-z_][\w\-]{1,60})["']?\s*[:=]\s*(-?\d[\d,]*(?:\.\d+)?)(?![\w.])""")
# 여러 이름 대입 `A, B = 30, 10` (코드 상수). 2026-12-09 위험 R8: PAIR 로는 못 잡던 공개 엔진 상수 발견
TUPLE = re.compile(r"^\s*([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)+)\s*=\s*\(?\s*(-?[\d_.]+(?:\s*,\s*-?[\d_.]+)+)\s*\)?\s*(?:#.*)?$")
KIND = {"pair": "설정 숫자(이름=값)", "big": "큰 숫자(잔고·금액)"}
# 원본이 장부·한도면 빨강, 전략·운영 설정이면 노랑 (공개해도 되는지 판단). 원본 파일 이름은 결과에 안 적는다.
MONEY_SRC = ("ai-securities:ledger/", "ai-securities:firm/gate_rules.yaml", "ai-securities:firm/limits.yaml",
             "ai-securities:firm/history.json", "ai-securities:data/health/")
# 아무 데나 있는 이름이라 짝 지문에서 뺀다
GENERIC_KEYS = {"days", "hours", "weeks", "minutes", "seconds", "timeout", "width", "height", "size", "start", "end",
                "limit", "count", "version", "step", "min", "max", "n", "k", "id", "year", "month", "day"}


def run(*cmd, cwd=None, timeout=600):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, errors="replace")
    except Exception:
        return None


def canon(s):
    """숫자 글자 → 같은 값이면 같은 글자 (쉼표·꼬리 0 정리)."""
    s = s.replace(",", "")
    try:
        f = float(s)
    except ValueError:
        return None
    if f == int(f) and abs(f) < 1e15:
        return str(int(f))
    return repr(round(f, 8))


def sig(c):
    """유효숫자 자릿수 (앞·뒤 0 뺀 숫자 개수)."""
    d = re.sub(r"[^0-9]", "", c).lstrip("0").rstrip("0")
    return len(d)


def is_big(c):
    return c is not None and sig(c) >= 5


def is_dateish(raw):
    return bool(re.fullmatch(r"(?:19|20)\d{2}[-/.]?\d{2}[-/.]?\d{2}", raw))


def flatten(obj, key=""):
    """yaml/json → (마지막 키, 숫자 글자) 목록."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from flatten(v, str(k))
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from flatten(v, key)
    elif isinstance(obj, bool) or obj is None:
        return
    elif isinstance(obj, (int, float)):
        yield key, str(obj)


def private_prints():
    """(짝 지문 집합, 큰 숫자 집합). 값은 이 함수 밖으로 나가지 않는다."""
    import yaml
    pairs, bigs, used = {}, {}, []
    for repo, globs in SOURCES.items():
        d = ROOT / repo
        if not (d / ".git").exists():
            continue
        refresh(d)
        ref = default_ref(d)   # 작업 폴더가 아니라 기본 브랜치 최신 (예약 회차의 오래된 폴더 때문에 결과가 달라지지 않게)
        r = run("git", "-C", str(d), "ls-tree", "-r", "--name-only", "-z", ref)
        names = [n for n in (r.stdout.split("\0") if r and r.returncode == 0 else []) if n]
        n_files = 0
        for n in names:
            if not any(fnmatch.fnmatch(n, g) for g in globs):
                continue
            t = run("git", "-C", str(d), "show", f"{ref}:{n}")
            if not t or t.returncode != 0:
                continue
            text = t.stdout
            n_files += 1
            ext = Path(n).suffix.lower()
            cat = "money" if f"{repo}:{n}".startswith(MONEY_SRC) else "cfg"
            leaves = []
            try:
                if ext == ".json":
                    leaves = list(flatten(json.loads(text)))
                elif ext in (".yaml", ".yml"):
                    leaves = list(flatten(yaml.safe_load(text)))
                elif ext == ".csv":
                    for row in csv.DictReader(text.splitlines()):
                        for k, v in row.items():
                            if v and NUM.fullmatch(v.strip()):
                                leaves.append((k or "", v.strip()))
            except Exception:
                leaves = []
            if ext in (".yaml", ".yml"):  # 주석 안 숫자도 값처럼 쓰이는 일이 많아 (예: 한도 설명) 큰 숫자만 따로
                for m in NUM.finditer(text):
                    c = canon(m.group(0))
                    if is_big(c) and not is_dateish(m.group(0)):
                        bigs.setdefault(c, cat)
            for k, v in leaves:
                c = canon(v)
                if c is None:
                    continue
                if is_big(c):
                    bigs.setdefault(c, cat)
                if ext != ".csv" and k and len(k) >= 3 and k.lower() not in GENERIC_KEYS and c not in ("0", "1", "-1"):
                    pairs.setdefault(f"{k.lower()}={c}", cat)
        used.append((repo, n_files))
    return pairs, bigs, used


def tuple_pairs(line):
    """`A, B = 1, 2` 처럼 한 줄에 여러 이름을 대입한 것을 (이름, 값) 짝으로 편다 (PAIR 는 마지막 이름만 못 봄)."""
    m = TUPLE.match(line)
    if not m:
        return []
    ks = [k.strip() for k in m.group(1).split(",")]
    vs = [v.strip() for v in m.group(2).strip().strip("()").split(",")]
    if len(ks) != len(vs):
        return []
    return [(k, v.replace("_", "")) for k, v in zip(ks, vs) if NUM.fullmatch(v.replace("_", ""))]


def hits_in_line(line, pairs, bigs):
    """이 줄에서 걸린 종류 목록."""
    out = []
    for m in PAIR.finditer(line):
        c = canon(m.group(2))
        cat = pairs.get(f"{m.group(1).lower()}={c}") if c else None
        if cat:
            out.append(("pair", cat))
    for k, v in tuple_pairs(line):
        c = canon(v)
        cat = pairs.get(f"{k.lower()}={c}") if c else None
        if cat:
            out.append(("pair", cat))
    for m in NUM.finditer(line):
        if is_dateish(m.group(0)):
            continue
        c = canon(m.group(0))
        if is_big(c) and c in bigs:
            out.append(("big", bigs[c]))
    return out


def mask(line):
    return NUM.sub("#", line.strip())[:140]


def refresh(d):
    """옆 폴더가 오래됐을 수 있어 origin 을 먼저 받는다 (못 받아도 가진 것으로 계속, 로그엔 아무것도 안 찍음)."""
    r = run("git", "-C", str(d), "fetch", "-q", "--no-tags", "origin", timeout=90)
    ok = bool(r and r.returncode == 0)
    if not ok:
        LAST_STALE.add(d.name)
    return ok


def head_of(d):
    r = run("git", "-C", str(d), "rev-parse", "--short", default_ref(d))
    return r.stdout.strip() if r and r.returncode == 0 else ""


def default_ref(d):
    """기본 브랜치 최신 (origin/HEAD). 작업 중인 옆 폴더 브랜치가 아니라 실제 공개된 쪽을 본다."""
    for ref in ("origin/HEAD", "origin/main", "origin/master", "HEAD"):
        r = run("git", "-C", str(d), "rev-parse", "--verify", "-q", ref)
        if r and r.returncode == 0:
            return ref
    return "HEAD"


def scan_tree(repo, d, pairs, bigs):
    found = []
    ref = default_ref(d)
    r = run("git", "-C", str(d), "ls-tree", "-r", "-l", "-z", ref)
    for ent in [x for x in (r.stdout.split("\0") if r and r.returncode == 0 else []) if x]:
        meta, _, n = ent.partition("\t")
        size = meta.split()[-1]
        if Path(n).suffix.lower() not in TEXT_EXT or n.endswith(SKIP_PUBLIC):
            continue
        if size.isdigit() and int(size) > 3_000_000:
            continue
        t = run("git", "-C", str(d), "show", f"{ref}:{n}")
        text = t.stdout if t and t.returncode == 0 else ""
        per = {}
        for i, ln in enumerate(text.splitlines(), 1):
            if len(ln) > 3000:
                continue
            for k in hits_in_line(ln, pairs, bigs):
                e = per.setdefault(k, [i, 0, mask(ln), hashlib.sha256()])
                e[1] += 1
                e[3].update(ln.strip().encode("utf-8") + b"\n")
        for (k, cat), (line, cnt, ctx, h) in per.items():
            # digest = 걸린 공개 줄들의 내용 지문 (공개된 줄이라 새로 드러나는 값 없음). 내용이 바뀌면 달라진다 → 보류 풀림
            found.append({"repo": repo, "where": "지금 파일", "path": n, "line": line, "kind": KIND[k], "count": cnt,
                          "level": "빨강" if cat == "money" else "노랑", "digest": h.hexdigest()[:16],
                          **({"ctx": ctx} if SHOW else {})})
    return found


def scan_history(repo, d, pairs, bigs):
    """지난 커밋·모든 브랜치에서 더해진 줄만 본다. 파일별·종류별 첫 커밋 하나만 적는다."""
    r = run("git", "-C", str(d), "log", "--all", "-p", "--no-color", "--format=@@C %h %cs", "-U0", timeout=900)
    found, seen, commit, path = [], {}, "", ""
    for ln in (r.stdout if r else "").splitlines():
        if ln.startswith("@@C "):
            commit = ln[4:]
        elif ln.startswith("+++ b/"):
            path = ln[6:]
        elif ln.startswith("+") and not ln.startswith("+++") and len(ln) < 3000:
            if not path or Path(path).suffix.lower() not in TEXT_EXT or path.endswith(SKIP_PUBLIC):
                continue
            for k in hits_in_line(ln[1:], pairs, bigs):
                key = (path, k, commit)
                e = seen.setdefault(key, [0, mask(ln[1:])])
                e[0] += 1
    for (path, (k, cat), commit), (cnt, ctx) in seen.items():
        found.append({"repo": repo, "where": f"지난 커밋 {commit}", "path": path, "line": 0, "kind": KIND[k], "count": cnt,
                      "level": "빨강" if cat == "money" else "노랑",
                      **({"ctx": ctx} if SHOW else {})})
    return found


def load_allow():
    """leak_config.json 의 allow_num: 공개해도 된다고 정한 곳 {repo, path(글로브), why}. 값은 적지 않는다."""
    try:
        return json.loads((HQ / "dashboard" / "leak_config.json").read_text(encoding="utf-8")).get("allow_num", [])
    except Exception:
        return []


def allowed(allow, f):
    for a in allow:
        if (a.get("repo") in (f["repo"], "*") and fnmatch.fnmatch(f["path"], a.get("path", "*"))
                and a.get("where", f["where"]) == f["where"] and a.get("kind", f["kind"]) == f["kind"]):
            return a.get("why", "허용")
    return ""


def collect(history=False):
    """→ (found, pairs 수, bigs 수, 읽은 비공개 저장소, 못 읽은 비공개 저장소, 확인한 공개 저장소). 비공개를 하나도 못 읽으면 found=None."""
    import registry
    rs = registry.repos(registry.load())
    public = [r["name"] for r in rs if r["visibility"] == "public"]
    LAST_STALE.clear()
    pairs, bigs, used = private_prints()
    missing = [r for r in SOURCES if r not in {u for u, n in used if n}]
    if not pairs and not bigs:
        return None, 0, 0, [], missing, []
    found, scanned, heads = [], [], {}
    for repo in public:
        d = ROOT / repo
        if not (d / ".git").exists():
            continue
        refresh(d)
        scanned.append(repo)
        heads[repo] = head_of(d)
        found += scan_tree(repo, d, pairs, bigs)
        if history:
            found += scan_history(repo, d, pairs, bigs)
    allow = load_allow()
    for f in found:
        f["allowed"] = allowed(allow, f)
    LAST_HEADS.clear()
    LAST_HEADS.update(heads)
    return found, len(pairs), len(bigs), [u for u, n in used if n], missing, scanned


SEEN = HQ / "dashboard" / "numleak_seen.json"
LAST_STALE = set()   # origin 을 못 받은 폴더 (오래된 내용을 봤을 수 있음)
LAST_HEADS = {}   # 점검한 공개 저장소의 기본 브랜치 커밋 (회차끼리 결과가 다를 때 같은 커밋을 봤는지 비교용. 값 아님)


def key_of(f):
    return "|".join([f["repo"], f["path"], f["kind"], f["where"]])


def load_seen():
    try:
        return set(json.loads(SEEN.read_text(encoding="utf-8")))
    except Exception:
        return set()


PENDING = HQ / "dashboard" / "numleak_pending.json"


def load_pending():
    """'확인된 위험·조치 대기' 목록 [{key, digest, until(YYYY-MM-DD, KST), why, ref}]. 허용·알고 있음과 다르다:
    만료일 전이고 내용 지문(digest)이 같을 때만 반복 경보를 쉬고, 만료되거나 내용이 바뀌면 다시 경보한다.
    탐지 자체(collect·main 출력)와 위험 장부는 그대로다 (사용자 2026-12-09)."""
    try:
        return json.loads(PENDING.read_text(encoding="utf-8")).get("items", [])
    except Exception:
        return []


def pending_state(f, pending, today):
    """→ ('', 경보 안 함) 쉬는 중이면 사유, 아니면 '' (경보) 와 덧붙일 말."""
    for p in pending:
        if p.get("key") != key_of(f):
            continue
        if today > p.get("until", ""):
            return "", f" (조치 대기 만료 {p.get('until')} → 경보 다시 켬)"
        if p.get("digest") != f.get("digest"):
            return "", " (조치 대기였는데 내용이 바뀜 → 경보)"
        return "대기", ""
    return "", ""


def alert_lines():
    """예약 회차용: 허용도 아니고 '알고 있음' 목록(numleak_seen.json)에도 없는 새 곳만. 값·키 이름은 안 적는다.
    비공개 저장소를 못 읽으면 None (점검 못 함)."""
    found, *_ = collect()
    if found is None:
        return None
    seen = load_seen()
    pending = load_pending()
    today = datetime.now(KST).strftime("%Y-%m-%d")
    out = []
    for f in found:
        if f["allowed"] or key_of(f) in seen:
            continue
        rest, note = pending_state(f, pending, today)
        if rest:
            continue
        out.append(f"- {f['level']} · {f['repo']} · {f['path']} · {f['kind']} ×{f['count']}{note}")
    if out and LAST_STALE:
        out.append(f"(최신을 못 받은 폴더 {', '.join(sorted(LAST_STALE))} — 오래된 내용을 봤을 수 있음. 이미 고친 것이면 다음 회차에 사라짐)")
    return out


def accept():
    """지금 걸린 곳을 '알고 있음' 으로 적는다 (사람이 보고 두기로 한 것만 돌릴 것). 값은 안 들어간다."""
    found, *_ = collect()
    if found is None:
        print("비공개 저장소를 못 읽음")
        return 2
    keys = sorted({key_of(f) for f in found if not f["allowed"]})
    SEEN.write_text(json.dumps(keys, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"알고 있음 목록 {len(keys)}곳")
    return 0


def main():
    if "--accept" in sys.argv:
        return accept()
    if "--alert" in sys.argv:
        lines = alert_lines()
        if lines:
            print(f"숫자 유출 새로 {len(lines)}곳")
            print("\n".join(lines))
        return 10 if lines else 0
    history = "--history" in sys.argv
    found, n_pair, n_big, used, missing, scanned = collect(history)
    if found is None:
        print("비공개 저장소를 옆 폴더에서 못 읽음 → 점검 못 함 (비공개 값이 필요해 공개 Actions 에서는 못 돈다)")
        return 2
    out_path = OUT.with_name("numleaks_history.json") if history else OUT
    try:
        prev = {(x["repo"], x["path"], x["kind"], x["where"]) for x in json.loads(out_path.read_text(encoding="utf-8"))["found"]}
    except Exception:
        prev = set()
    for f in found:
        f["new"] = (f["repo"], f["path"], f["kind"], f["where"]) not in prev
    result = {"checked_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"), "history": history,
              "public": scanned, "private_sources": used, "private_missing": missing, "heads": dict(LAST_HEADS), "stale": sorted(LAST_STALE),
              "n_pair": n_pair, "n_big": n_big, "found": [{k: v for k, v in f.items() if k != "ctx"} for f in found]}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    live = [f for f in found if not f["allowed"]]
    print(f"숫자 유출 점검 {result['checked_at']} · 범위 {'지금+지난 커밋' if history else '지금 파일'}")
    print(f"비공개 지문: 설정 숫자 {n_pair}개 · 큰 숫자 {n_big}개 / 공개 저장소 {len(scanned)}개 확인"
          + (f" / 비공개 폴더 없음: {', '.join(missing)}" if missing else ""))
    print(f"걸린 곳 {len(live)}군데 (빨강 {sum(f['level'] == '빨강' for f in live)} · 노랑 {sum(f['level'] == '노랑' for f in live)} · "
          f"새로 생김 {sum(f['new'] for f in live)} · 허용 {len(found) - len(live)})")
    pending, today = load_pending(), datetime.now(KST).strftime("%Y-%m-%d")
    for f in live:
        rest, note = pending_state(f, pending, today)
        tag = next((f" [확인된 위험·조치 대기 ~{p['until']}, 반복 경보 쉼]" for p in pending if rest and p.get("key") == key_of(f)), note)
        print(f" - {'[새로] ' if f['new'] else ''}{f['level']} {f['repo']} {f['path']}:{f['line']} [{f['where']}] {f['kind']} ×{f['count']}{tag}"
              + (f"  | {f['ctx']}" if SHOW else ""))
    return 1 if live else 0


if __name__ == "__main__":
    sys.exit(main())
