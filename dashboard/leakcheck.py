"""공개 저장소 점검: 새면 안 되는 것이 공개 저장소에 있는지 찾는다 (읽기만, 비용 0).

찾는 것 7가지
  비밀값        API 키·토큰·개인 키·비밀 파일(.env 등)           → 빨강 (바로 폐기)
  비공개 코드    비공개 저장소의 핵심(프롬프트·장부·규칙·문서)이 공개 저장소에 그대로 있음 → 빨강
  프롬프트       AI 지시문 원본으로 보이는 파일                    → 노랑 (공개해도 되는지 판단)
  전략 수치      매매 규칙 숫자(RSI·손절·임계값 등)가 몰린 파일      → 노랑
  개인 정보      최근 14일 커밋에 남은 개인 메일 주소               → 노랑
  보안 설정      GitHub 의 비밀값 자동 검사·푸시 차단이 꺼진 저장소   → 노랑 (읽을 권한이 있을 때만)
  실행 설정      공개 저장소의 자동 실행이 비밀값을 흘릴 수 있는 설정   → 빨강 (결과 파일 공개 올리기는 노랑)

- 공개 저장소 목록: GitHub 에서 직접 읽음 (새 공개 저장소도 자동으로 잡힘). 못 읽으면 설정 파일의 목록.
- 옆 폴더에 저장소가 있으면 그걸 읽고, 없으면 공개 저장소를 임시로 받아서 읽는다.
- 찾은 비밀값의 **값은 어디에도 적지 않는다** (종류·파일·줄 번호만). 이 저장소(ai-hq)와 실행 기록도 공개다.
- '공개해도 됨' 으로 정한 것은 `leak_config.json` 의 `allow` 에 적으면 경고에서 빠진다.

실행: python dashboard/leakcheck.py            (지금 파일만)
      python dashboard/leakcheck.py --history  (지난 커밋·모든 브랜치까지, 비밀값만)
"""
import fnmatch
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
ROOT = HQ.parent
CONFIG = HQ / "dashboard" / "leak_config.json"
OUT = HQ / "dashboard" / "data" / "leaks.json"
OWNER = "lsyzxc123-tech"
KST = timezone(timedelta(hours=9))

TEXT_EXT = {".py", ".js", ".ts", ".json", ".yaml", ".yml", ".toml", ".md", ".txt", ".sh", ".html", ".css", ".csv",
            ".cfg", ".ini", ".env", ".tf", ".tfvars", ".j2", ".sql", ""}
CODE_EXT = {".py", ".js", ".ts", ".yaml", ".yml", ".toml", ".sh", ".tf", ".j2", ".sql", ".txt", ".md", ".json"}
MAX_BYTES = 2_000_000

# (종류, 정규식). 값 자체는 결과에 남기지 않는다.
SECRET_PATTERNS = [
    ("Anthropic API 키", r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    ("OpenAI API 키", r"sk-(?:proj-)?[A-Za-z0-9]{32,}"),
    ("GitHub 토큰", r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,}"),
    ("텔레그램 봇 토큰", r"(?<![0-9])[0-9]{8,10}:AA[A-Za-z0-9_\-]{33}(?![A-Za-z0-9_\-])"),
    ("Google API 키", r"AIza[0-9A-Za-z_\-]{35}"),
    ("Google OAuth 비밀", r"GOCSPX-[A-Za-z0-9_\-]{20,}|1//0[A-Za-z0-9_\-]{40,}"),
    ("AWS 키", r"(?:AKIA|ASIA)[0-9A-Z]{16}"),
    ("Slack 토큰", r"xox[baprs]-[A-Za-z0-9\-]{10,}"),
    ("개인 키", r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY"),
    ("OCI 식별자(OCID)", r"ocid1\.[a-z0-9]+\.oc1\.[a-z0-9\-]*\.[a-z0-9]{40,}"),
    ("증권사·거래소 키", r"(?i)(?:alpaca|binance|upbit|kis|polygon|finnhub)[a-z_]*(?:key|secret|token)['\"]?\s*[:=]\s*['\"][A-Za-z0-9/+_\-]{16,}['\"]"),
    ("비밀값으로 보이는 글자", r"(?i)(?:api[_-]?key|secret|token|passw(?:or)?d|비밀번호)['\"]?\s*[:=]\s*['\"](?!\$\{|<|your|xxx|changeme|example|placeholder|dummy|test)[A-Za-z0-9/+_\-]{24,}['\"]"),
    ("주소 속 계정 정보", r"https?://[A-Za-z0-9_\-]+:[A-Za-z0-9_\-]{12,}@(?!github\.com/lsyzxc123)"),
]
SECRET_RE = [(k, re.compile(p)) for k, p in SECRET_PATTERNS]
SECRET_FILES = [".env", ".env.*", "*.pem", "*.p12", "*.pfx", "id_rsa", "id_ed25519", "credentials.json", "token.json",
                "client_secret*.json", "*.tfstate", "*.tfvars", "service-account*.json"]
SECRET_FILES_OK = [".env.example", ".env.sample", ".env.template"]

PROMPT_NAME = re.compile(r"(?i)prompt|프롬프트")
PROMPT_LINE = re.compile(r"(?:(?<![A-Za-z])(?:\w*SYSTEM\w*|\w*PROMPT\w*|\w*RUBRIC\w*)\s*=\s*f?(?:\"\"\"|\'\'\'|\(|\")"
                         r"|system_prompt|[\"\']role[\"\']\s*:\s*[\"\']system[\"\']|messages\.create\(|system\s*=\s*f?(?:\"\"\"|\'\'\')"
                         r"|^\s*(?:f?\"\"\")?(?:너는 |You are an? ))")
STRATEGY_LINE = re.compile(
    r"(?i)(?:rsi|sma|ema|atr|stop|손절|익절|진입|청산|threshold|임계|가중|weight|lookback|hold|min_rs|min_pct|거부권|veto|kill"
    r"|drawdown|낙폭|take_profit|target|position|비중|score|컷|top_n|rank|momentum|rebalance|보유|entry|exit|cut)"
    r"[\w가-힣]*['\"]?\s*[:=]\s*-?\d")
# 공개 저장소의 자동 실행 설정에서 비밀값이 새는 길
WF_RED = [
    ("pull_request_target·issue_comment 로 도는데 비밀값을 씀 (남의 PR·댓글이 비밀값을 꺼낼 수 있음)",
     re.compile(r"^\s*(?:pull_request_target|issue_comment)\s*:", re.M), re.compile(r"secrets\.(?!GITHUB_TOKEN)")),
    ("비밀값을 실행 기록에 찍음 (echo·print)",
     re.compile(r"(?:echo|printf|print\()[^\n|>]*\$\{\{\s*secrets\.", re.M), None),
    ("비밀값이 있는 채로 명령을 그대로 찍는 설정 (set -x · 디버그)",
     re.compile(r"^\s*set -[a-z]*x|ACTIONS_STEP_DEBUG|ACTIONS_RUNNER_DEBUG", re.M), re.compile(r"secrets\.(?!GITHUB_TOKEN)")),
    # 공급망 규칙 (아이디어: ECC 공급망 대응 문서, 직접 다시 씀)
    ("pull_request_target 이 남의 PR 코드를 받아 옴 (특권 권한으로 외부 코드 실행)",
     re.compile(r"^\s*pull_request_target\s*:", re.M), re.compile(r"github\.event\.pull_request\.head\.(?:sha|ref)|github\.head_ref")),
    ("pull_request_target 에서 패키지 설치·캐시를 씀 (캐시 오염 경로)",
     re.compile(r"^\s*pull_request_target\s*:", re.M), re.compile(r"actions/cache|npm (?:ci|install)|pnpm install|yarn install|pip install")),
]
WF_YELLOW = [
    ("npm·pnpm·yarn 설치에 --ignore-scripts 가 없음 (설치 중 악성 스크립트 실행 가능)",
     re.compile(r"^\s*(?:-\s*)?run:\s*(?:npm (?:ci|install)|pnpm install|yarn install)(?![^\n]*(?:--ignore-scripts|skip-build))", re.M), None),
    ("id-token: write 와 캐시를 같이 씀 (캐시 오염으로 배포 토큰이 새는 경로)",
     re.compile(r"id-token:\s*write"), re.compile(r"actions/cache|cache:\s*['\"]?(?:npm|pip|pnpm|yarn)")),
    ("비공개 저장소를 읽는 실행이 결과 파일을 공개로 올림 (upload-artifact)",
     re.compile(r"actions/upload-artifact"), re.compile(r"repository:[^\n]*\n(?:[^\n]*\n){0,3}?[^\n]*token:\s*\$\{\{\s*secrets\.")),
]
SAFE_MAIL = re.compile(r"(?i)noreply\.github\.com$|@(?:github|anthropic|openai)\.com$")
# 지어낸 예시 값 (시험 코드 등) 은 비밀값으로 치지 않는다
DUMMY = re.compile(r"(?i)example|dummy|fake|sample|placeholder|xxxx|1234567|abcdef|secret[-_]?here|your[-_]")


def run(*cmd, cwd=None, timeout=120):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, errors="replace")
    except Exception:
        return None


def config():
    """leak_config.json (allow·shared_code) + 명부(registry/units.yaml)의 저장소 공개 여부 (private·known)."""
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception:
        cfg = {"allow": []}
    try:
        import registry
        rs = registry.repos(registry.load())
        cfg["private"] = [r["name"] for r in rs if r["visibility"] == "private"]
        cfg["known"] = [r["name"] for r in rs if r["visibility"] == "public" and r["status"] != "archived"]  # 보관(저장소 없음 포함)은 점검 안 함
        cfg["registered"] = True
    except Exception:  # 명부를 못 읽으면 설정 파일 값(있으면)으로
        cfg.setdefault("private", [])
        cfg.setdefault("known", [])
    return cfg


def visibility(cfg):
    """저장소 → 'public' / 'private' / None(모름). 계정의 공개 저장소 목록 + 아는 저장소 하나씩."""
    vis = {}
    r = run("gh", "api", f"users/{OWNER}/repos?per_page=100&type=owner", timeout=60)
    try:
        for x in json.loads(r.stdout):
            if not x.get("fork"):
                vis[x["name"]] = x.get("visibility") or ("private" if x.get("private") else "public")
    except Exception:
        pass
    for name in list(cfg.get("known", [])) + list(cfg.get("private", [])):
        if name in vis:
            continue
        r = run("gh", "api", f"repos/{OWNER}/{name}", "--jq", ".visibility", timeout=30)
        v = (r.stdout.strip() if r and r.returncode == 0 else "")
        vis[name] = v if v in ("public", "private") else None
    return vis


def files(repo_dir):
    r = run("git", "-C", str(repo_dir), "ls-files", "-z")
    names = r.stdout.split("\0") if r and r.returncode == 0 else []
    return [n for n in names if n]


def text_of(path):
    try:
        if path.suffix.lower() not in TEXT_EXT or path.stat().st_size > MAX_BYTES:
            return None
        b = path.read_bytes()
        return None if b"\0" in b[:4000] else b.decode("utf-8", errors="replace")
    except Exception:
        return None


def norm(line):
    return re.sub(r"\s+", " ", line.strip())


def private_lines(private_dirs, skip_dirs, shared=None):
    """비공개 저장소의 '의미 있는 줄' 지문. 공통 머리말(본사 템플릿 등)과, 공개 실행 저장소로
    일부러 내보낸 코드 경로(`shared_code`)는 뺀다 — 남는 것이 프롬프트·장부·규칙·문서 같은 핵심."""
    shared = shared or {}
    common = set()
    for d in skip_dirs:
        for n in files(d):
            t = text_of(d / n)
            for ln in (t or "").splitlines():
                common.add(norm(ln))
    prints = {}
    for repo, d in private_dirs.items():
        for n in files(d):
            p = d / n
            if p.suffix.lower() not in CODE_EXT or n.startswith((".github/", "results/", "reports/", "data/")):
                continue
            if n.startswith(tuple(shared.get(repo, []))):
                continue
            for ln in (text_of(p) or "").splitlines():
                s = norm(ln)
                if len(s) >= 45 and s not in common and re.search(r"[A-Za-z가-힣]{4}", s):
                    prints.setdefault(hashlib.sha1(s.encode()).hexdigest(), f"{repo}/{n}")
    return prints


def secret_kinds(line, after):
    """이 줄에 있는 비밀값 종류. after = 바로 뒤 몇 줄 (개인 키 본문이 진짜 이어지는지 볼 때)."""
    out = []
    for kind, rx in SECRET_RE:
        m = rx.search(line)
        if not m or DUMMY.search(m.group(0)):
            continue
        if kind == "개인 키":
            body = (line[m.end():] + "\n" + "\n".join(after)).split("-----END")[0]
            body = re.sub(r"\\n|[^A-Za-z0-9+/=]", "", body.replace("KEY-----", "", 1))
            if len(body) < 300:
                continue
        out.append(kind)
    return out


def allowed(cfg, repo, kind, path):
    for a in cfg.get("allow", []):
        if a.get("repo") in (repo, "*") and a.get("kind") in (kind, "*") and fnmatch.fnmatch(path, a.get("path", "*")):
            return a.get("why", "허용")
    return ""


def scan_repo(repo, d, cfg, prints):
    found = []

    def add(kind, level, path, line, note):
        found.append({"repo": repo, "kind": kind, "level": level, "path": path, "line": line, "note": note,
                      "allowed": allowed(cfg, repo, kind, path)})

    for n in files(d):
        base = n.rsplit("/", 1)[-1]
        if any(fnmatch.fnmatch(base, g) for g in SECRET_FILES) and base not in SECRET_FILES_OK:
            add("비밀값", "빨강", n, 0, "비밀 파일 이름")
        t = text_of(d / n)
        if t is None:
            continue
        lines = t.splitlines()
        seen = set()
        for i, ln in enumerate(lines, 1):
            if len(ln) > 5000:
                continue
            for kind in secret_kinds(ln, lines[i:i + 6]):
                if kind not in seen:
                    seen.add(kind)
                    add("비밀값", "빨강", n, i, kind)
        ext = Path(n).suffix.lower()
        if n.startswith(".github/workflows/"):
            for level, rules in (("빨강", WF_RED), ("노랑", WF_YELLOW)):
                for note, rx, also in rules:
                    m = rx.search(t)
                    if m and (also is None or also.search(t)):
                        add("실행 설정", level, n, t[:m.start()].count("\n") + 1, note)
        if repo != "ai-hq" and ext in CODE_EXT and prints:
            hits = [(i, prints[h]) for i, ln in enumerate(lines, 1)
                    for h in [hashlib.sha1(norm(ln).encode()).hexdigest()] if h in prints]
            if len(hits) >= 8:
                src = max({s for _, s in hits}, key=[s for _, s in hits].count)
                add("비공개 코드", "빨강", n, hits[0][0], f"비공개 저장소와 같은 줄 {len(hits)}개 (예: {src})")
        if ext in CODE_EXT and not n.startswith(("docs/", "reports/", "results/")) and base not in ("CLAUDE.md", "README.md"):
            plines = [i for i, ln in enumerate(lines, 1) if PROMPT_LINE.search(ln)]
            if PROMPT_NAME.search(n) or plines:
                add("프롬프트", "노랑", n, plines[0] if plines else 0, "AI 지시문 원본으로 보임")
            if ext != ".md":
                slines = [i for i, ln in enumerate(lines, 1) if STRATEGY_LINE.search(ln)]
                if len(slines) >= 5:
                    add("전략 수치", "노랑", n, slines[0], f"규칙 숫자로 보이는 줄 {len(slines)}개")
    r = run("git", "-C", str(d), "log", "--since=14.days", "--format=%ae")
    mails = [m for m in (r.stdout.split() if r else []) if not SAFE_MAIL.search(m)]
    if mails:
        add("개인 정보", "노랑", "(커밋 기록)", 0, f"최근 14일 커밋 {len(mails)}개에 개인 메일 주소가 보임")
    return found


def scan_history(repo, d):
    """지난 커밋·모든 브랜치에서 비밀값 모양 찾기 (값은 안 남김)."""
    r = run("git", "-C", str(d), "log", "--all", "-p", "--no-color", "--format=@@C %h %cs", "-U0", timeout=600)
    found, commit, path = [], "", ""
    seen = set()
    added = [ln for ln in (r.stdout if r else "").splitlines()]
    for i, ln in enumerate(added):
        if ln.startswith("@@C "):
            commit = ln[4:]
        elif ln.startswith("+++ b/"):
            path = ln[6:]
        elif ln.startswith("+") and len(ln) < 5000:
            after = [x[1:] for x in added[i + 1:i + 7] if x.startswith("+")]
            for kind in secret_kinds(ln, after):
                if (kind, path) not in seen:
                    seen.add((kind, path))
                    found.append({"repo": repo, "kind": "비밀값", "level": "빨강", "path": path, "line": 0,
                                  "note": f"{kind} (지난 커밋 {commit})", "allowed": ""})
    return found


def scan(history=False):
    cfg = config()
    vis = visibility(cfg)
    try:
        prev = json.loads(OUT.read_text(encoding="utf-8"))[0]
    except Exception:
        prev = {}
    # GitHub 에 물어서 모르는 저장소: 로그인 없이 읽히면 공개다
    for n in [n for n, v in vis.items() if v is None]:
        r = run("git", "-c", "credential.helper=", "ls-remote", "--heads", f"https://github.com/{OWNER}/{n}.git",
                timeout=60)
        if r and r.returncode == 0 and r.stdout.strip() and not (ROOT / n / ".git").exists():
            vis[n] = "public"
    public = sorted(n for n, v in vis.items() if v == "public")
    unknown = sorted(n for n, v in vis.items() if v is None)
    if not public:  # GitHub 를 못 읽음 → 지난 목록으로
        public = prev.get("public", [])
    private = [n for n in cfg.get("private", []) if vis.get(n) != "public"]
    private_dirs = {n: ROOT / n for n in private if (ROOT / n / ".git").exists()}
    prints = private_lines(private_dirs, [HQ / "templates"], cfg.get("shared_code"))
    found, scanned, missed = [], [], []
    with tempfile.TemporaryDirectory() as tmp:
        for repo in public:
            d = ROOT / repo
            if not (d / ".git").exists():
                d = Path(tmp) / repo
                depth = ["--no-single-branch"] if history else ["--depth", "1"]
                r = run("git", "clone", "-q", *depth, f"https://github.com/{OWNER}/{repo}.git", str(d), timeout=300)
                if not r or r.returncode != 0:
                    missed.append(repo)
                    continue
            scanned.append(repo)
            found += scan_repo(repo, d, cfg, prints)
            if history:
                now = {(f["path"], f["note"]) for f in found if f["repo"] == repo}
                found += [f for f in scan_history(repo, d)
                          if (f["path"], f["note"].split(" (지난")[0]) not in now]
    for repo in public:
        r = run("gh", "api", f"repos/{OWNER}/{repo}", "--jq",
                "[.security_and_analysis.secret_scanning.status, .security_and_analysis.secret_scanning_push_protection.status] | @tsv", timeout=30)
        st = r.stdout.split() if r and r.returncode == 0 else []
        if "disabled" in st:
            found.append({"repo": repo, "kind": "보안 설정", "level": "노랑", "path": "", "line": 0,
                          "note": "GitHub 비밀값 자동 검사·푸시 차단이 꺼져 있음",
                          "allowed": allowed(cfg, repo, "보안 설정", "")})
    # 비공개여야 하는데 공개로 바뀐 저장소
    for n in cfg.get("private", []):
        if vis.get(n) == "public":
            found.append({"repo": n, "kind": "비공개 코드", "level": "빨강", "path": "", "line": 0,
                          "note": "비공개로 두기로 한 저장소가 공개 상태", "allowed": ""})
    # 명부와 다른 저장소: 명부에 없는 공개 저장소, 명부에는 공개인데 비공개인 저장소
    if cfg.get("registered"):
        for n in public:
            if n not in cfg["known"] and n not in cfg["private"]:
                found.append({"repo": n, "kind": "명부", "level": "노랑", "path": "", "line": 0,
                              "note": "명부(registry/units.yaml)에 없는 공개 저장소 — 부서에 넣거나 지우기",
                              "allowed": allowed(cfg, n, "명부", "")})
        for n in cfg["known"]:
            if vis.get(n) == "private":
                found.append({"repo": n, "kind": "명부", "level": "노랑", "path": "", "line": 0,
                              "note": "명부에는 공개인데 실제로는 비공개 — 명부 visibility 고치기", "allowed": ""})
    live = [f for f in found if not f["allowed"]]
    return [{
        "checked_kst": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "public": public, "scanned": scanned, "missed": missed + unknown,
        "private_compared": sorted(private_dirs), "history": history,
        "red": sum(f["level"] == "빨강" for f in live), "yellow": sum(f["level"] == "노랑" for f in live),
        "allowed": len(found) - len(live),
        "findings": sorted(found, key=lambda f: (f["level"] != "빨강", f["repo"], f["path"], f["line"])),
    }]


def todo(result):
    """'내가 할 일' 맨 위에 올릴 줄 (없으면 빈 목록)."""
    r = result[0]
    live = [f for f in r["findings"] if not f["allowed"]]
    rows = []

    def row(part, head, ask):
        if not part:
            return
        by = {}
        for f in part:
            by.setdefault(f["repo"], {}).setdefault(f["kind"], 0)
            by[f["repo"]][f["kind"]] += 1
        one = len({f["kind"] for f in part}) == 1
        detail = " · ".join(repo if one else f"{repo} ({', '.join(f'{k} {n}' for k, n in kinds.items())})"
                            for repo, kinds in by.items())
        rows.append({"when": "지금", "rank": "0", "task": f"{head} {len(part)}건: {detail} → {ask}",
                     "repo": "ai-hq", "link": "", "ref": "dashboard/공개점검.md"})

    kind = lambda *ks: [f for f in live if f["kind"] in ks]
    row(kind("비밀값"), "🚨 공개 저장소에 비밀값",
        "지금 그 키를 발급한 곳에서 폐기·재발급하고 Claude 에게 '유출 정리 ㄱ'")
    row([f for f in kind("실행 설정") if f["level"] == "빨강"], "🚨 공개 저장소 자동 실행이 비밀값을 흘릴 수 있음",
        "Claude 에게 '유출 정리 ㄱ'")
    row([f for f in kind("실행 설정") if f["level"] == "노랑"], "⚠️ 공개 저장소 자동 실행이 결과 파일을 공개로 올림",
        "Claude 에게 '실행 설정 봐줘'")
    row(kind("비공개 코드"), "🚨 비공개 저장소 내용이 공개 저장소에 있음",
        "Claude 에게 '유출 정리 ㄱ' (일부러 둔 거면 '공개 허용 <저장소>')")
    row(kind("프롬프트", "전략 수치"), "⚠️ 공개 저장소에 프롬프트·전략 수치",
        "공개해도 되면 Claude 에게 '공개 허용 <저장소>', 안 되면 '비공개로 <저장소>'")
    row(kind("개인 정보"), "⚠️ 공개 커밋에 개인 메일 주소",
        "github.com → 오른쪽 위 프로필 → Settings → Emails → 'Keep my email addresses private' 체크. 이미 켰으면 할 일 없음 (옛 커밋 때문에 14일 동안 보이다 사라짐)")
    row(kind("보안 설정"), "⚠️ 비밀값 자동 차단이 꺼진 공개 저장소",
        "그 저장소 → Settings → Advanced Security → Secret Protection · Push protection 둘 다 Enable")
    row(kind("명부"), "⚠️ 명부와 실제 저장소가 다름",
        "Claude 에게 '명부 맞춰줘' (새 저장소면 어느 부서인지 같이 말하기)")
    if r["missed"]:
        rows.append({"when": "지금", "rank": "0", "task": f"공개 점검이 못 읽은 저장소: {', '.join(r['missed'])}",
                     "repo": "ai-hq", "link": "", "ref": "dashboard/공개점검.md"})
    return rows


def report(result):
    r = result[0]
    out = [f"# 공개 저장소 점검 결과", "",
           f"- 점검 시각: {r['checked_kst']} KST · 범위: {'지금 파일 + 지난 커밋·모든 브랜치(비밀값)' if r['history'] else '지금 파일'}",
           f"- 공개 저장소 {len(r['public'])}개: {', '.join(r['public'])}",
           f"- 비교한 비공개 저장소: {', '.join(r['private_compared']) or '없음'}",
           f"- 빨강 {r['red']}건 · 노랑 {r['yellow']}건 · 허용 처리 {r['allowed']}건"
           + (f" · 못 읽음: {', '.join(r['missed'])}" if r["missed"] else ""),
           "- 비밀값의 값은 적지 않는다 (종류·위치만).", "",
           "| 단계 | 저장소 | 종류 | 파일 | 줄 | 내용 | 허용 |", "|---|---|---|---|---|---|---|"]
    for f in r["findings"]:
        out.append(f"| {f['level']} | {f['repo']} | {f['kind']} | `{f['path']}` | {f['line'] or ''} | {f['note']} | {f['allowed']} |")
    if not r["findings"]:
        out.append("| - | - | 없음 | | | | |")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    res = scan(history="--history" in sys.argv)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (HQ / "dashboard" / "공개점검.md").write_text(report(res), encoding="utf-8")
    r = res[0]
    # 실행 기록도 공개라 개수만 찍는다
    print(f"공개 저장소 {len(r['scanned'])}개 점검: 빨강 {r['red']} · 노랑 {r['yellow']} · 허용 {r['allowed']} · 못 읽음 {len(r['missed'])}")
