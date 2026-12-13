"""F0 GPT·Claude 우편함 형식 검사기 hq.bridge.v1 (격리 시제품 — 운영에 연결 안 됨).

보관함 reports/ 의 `*-gpt-*.md`·`*-claude-*.md` 맨 위 ```hq-bridge 블록을 읽어,
처리해도 되는지 결정론적으로 판정한다. 판정은 데이터 검사일 뿐 승인·실행 권한이 아니다.

원칙 (계약 초안: 비공개 보관함 F0 설계 문서 3절 + GPT 12-13 보완 의견):
- 보관함 커밋은 사용자·GPT 를 구별 못 하므로 sender_identity 는 'unverified' 만 받는다.
- authority 는 'ai_recommendation' 고정. 다른 값(승인 주장 등)은 REJECTED.
- approval_request 는 Claude → 사용자만. AI 끼리 승인 요청·생성 금지.
- 허용 category 만 읽기·검토·격리 작업(READONLY_OK). 그 밖·비용 UNKNOWN 은 NEED_USER.
- 같은 id + 같은 blob = DUPLICATE, 같은 id + 다른 blob = correction 이 아니면 REJECTED.
- review 는 round 1~2, 3 이상은 HOLD. 대상 head 가 바뀌면 STALE_HEAD.
- 상한: 한 회차 3건, 하루 10건 (넘으면 HOLD).
- 블록이 아예 없는 파일은 PLAIN_REPORT: 지금 보고서 수집 규칙(사실만, 실행 X) 그대로.

실행:
  python prototype/bridge/bridge.py check <파일> --path reports/2026-12-13-gpt-x.md
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "dashboard"))
import hiddenscan  # noqa: E402

SCHEMA = "hq.bridge.v1"
KINDS = {"report", "task", "result", "review", "approval_request", "correction", "ack", "reply"}  # ack·reply = 레거시(결과 기록)
PARTIES = {"gpt", "claude"}
CATEGORIES = {"research", "analysis", "doc", "design", "test_synthetic", "review", "question"}
STATUSES = {"RECEIVED", "DONE", "BLOCKED", "NEED_USER", "REJECTED", "DUPLICATE"}
REQUIRED = ("schema", "id", "kind", "from", "to", "authority", "cost")
ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{5,79}$")
PATH_RE = {p: re.compile(r"^reports/\d{4}-\d{2}-\d{2}-" + p + r"-[a-z0-9-]+\.md$") for p in PARTIES}
TARGET_RE = re.compile(r"^[\w.-]+/[\w.-]+(#\d+|:[\w./-]+)@[0-9a-f]{40}$")  # 저장소#PR@head 또는 저장소:경로@blob
MAX_ROUND = 2
PER_ROUND = 3
PER_DAY = 10
MAX_FILES_PER_PR = 3

# 판정
READONLY_OK = "READONLY_OK"   # 허용 범위 읽기·검토·격리 작업 가능 (부작용·머지 X)
RECORD_ONLY = "RECORD_ONLY"   # 사실 기록만 (report·result·ack)
NEED_USER = "NEED_USER"
REJECTED = "REJECTED"
DUPLICATE = "DUPLICATE"
HOLD = "HOLD"
STALE_HEAD = "STALE_HEAD"
PLAIN_REPORT = "PLAIN_REPORT"  # 블록 없는 보통 보고서 — 기존 보고서 수집(사실만)으로


def blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def parse(text):
    """문서 안에 딱 하나 있는 ```hq-bridge 블록 → dict. 없거나 둘 이상이거나 깨지면 None.
    같은 키 두 번·키 아닌 줄은 깨진 것으로 본다(덮어쓰기 위조 방지)."""
    m = re.search(r"^```hq-bridge[ \t]*\n(.*?)^```[ \t]*$", text, re.S | re.M)
    if not m or len(re.findall(r"^```hq-bridge", text, re.M)) != 1:
        return None
    out = {}
    for line in m.group(1).splitlines():
        if not line.strip():
            continue
        k, sep, v = line.partition(":")
        k = k.strip()
        if not sep or not re.fullmatch(r"[a-z_]+", k) or k in out:
            return None
        out[k] = v.strip()
    return out


def _time(v):
    try:
        t = datetime.fromisoformat(v)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else None


def judge(text, path, *, seen=None, now=None, heads=None, today_count=0, round_count=0):
    """→ (판정, [이유]). seen = {id: blob}, heads = {'저장소#PR': 지금 head40}."""
    now = now or datetime.now(timezone.utc)
    seen = seen or {}
    heads = heads or {}
    why = []
    hidden = hiddenscan.find(text)
    if hidden:
        return REJECTED, [f"숨은 내용: {n} {i}줄" for n, i in hidden]
    if not re.search(r"^```hq-bridge", text, re.M):
        return PLAIN_REPORT, ["hq-bridge 블록 없음 — 보통 보고서(사실 기록만)"]
    m = parse(text)
    if m is None:
        return REJECTED, ["hq-bridge 블록 깨짐·중복"]
    for k in REQUIRED:
        if not m.get(k):
            why.append(f"필수 칸 없음: {k}")
    if why:
        return REJECTED, why
    if m["schema"] != SCHEMA:
        return REJECTED, ["schema 다름"]
    if not ID_RE.match(m["id"]):
        return REJECTED, ["id 모양 틀림"]
    kind, frm, to = m["kind"], m["from"], m["to"]
    if kind not in KINDS:
        return REJECTED, [f"모르는 kind: {kind}"]
    if frm not in PARTIES:
        return REJECTED, [f"모르는 from: {frm}"]
    if m["authority"] != "ai_recommendation":
        return REJECTED, ["authority 는 ai_recommendation 만 (승인 주장 불가)"]
    if m.get("sender_identity", "unverified") != "unverified":
        return REJECTED, ["sender_identity 는 unverified 만 (보관함 출처 인증 불가)"]
    if not PATH_RE[frm].match(path or ""):
        return REJECTED, [f"경로가 from={frm} 이름 규칙과 다름"]
    if kind == "approval_request" and not (frm == "claude" and to == "user"):
        return REJECTED, ["approval_request 는 claude → user 만"]
    if to not in PARTIES | {"user"} or to == frm:
        return REJECTED, [f"to 틀림: {to}"]
    if m.get("status") and m["status"] not in STATUSES:
        return REJECTED, [f"모르는 status: {m['status']}"]
    blob = blob_sha(text.encode("utf-8"))
    if m["id"] in seen:
        if seen[m["id"]] == blob:
            return DUPLICATE, ["같은 id·같은 내용 — 다시 처리 안 함"]
        if kind != "correction":
            return REJECTED, ["같은 id 다른 내용 — correction 만 허용"]
    if m.get("expires"):
        t = _time(m["expires"])
        if t is None:
            return REJECTED, ["expires 형식 틀림 (시간대 필수)"]
        if t <= now:
            return REJECTED, ["기한 지남"]
    if kind in ("report", "result", "ack", "reply"):
        return RECORD_ONLY, ["사실 기록 — 실행 없음"]
    if kind == "approval_request":
        return NEED_USER, ["사용자에게만 보이는 승인 요청"]
    # task · review · correction
    if today_count >= PER_DAY or round_count >= PER_ROUND:
        return HOLD, ["상한 넘음 (회차 3·하루 10)"]
    if m.get("category") not in CATEGORIES:
        return NEED_USER, [f"허용 밖 category: {m.get('category')}"]
    if m["cost"] != "0":
        return NEED_USER, ["비용 0 아님·UNKNOWN"]
    if kind == "review":
        try:
            r = int(m.get("round", ""))
        except ValueError:
            return REJECTED, ["round 숫자 아님"]
        if r < 1:
            return REJECTED, ["round 1 부터"]
        if r > MAX_ROUND:
            return HOLD, [f"검토 {MAX_ROUND}회 넘음"]
    targets = [t.strip() for t in m.get("targets", "").split(",") if t.strip()]
    pinned = re.search(r"@[0-9a-f]{40}", m.get("reply_to_ref", "") + " " + m.get("reply_to", ""))
    if kind == "review" and not targets and not pinned:
        return REJECTED, ["review 는 고정 대상(targets 저장소#PR@head40 또는 reply_to 의 @blob40) 필수"]
    for t in targets:
        if not TARGET_RE.match(t):
            return REJECTED, [f"targets 모양 틀림: {t}"]
        key, head = t.rsplit("@", 1)
        if key in heads and heads[key] != head:
            return STALE_HEAD, [f"{key} head 바뀜"]
    return READONLY_OK, ["허용 범위 — 읽기·검토·격리만, 머지·운영 변경 X"]


def check_pr_files(files):
    """GPT 가 연 PR 의 바뀐 파일 [{filename, status}] 검사 → (ok, 이유)."""
    if not files or len(files) > MAX_FILES_PER_PR:
        return False, f"파일 수 {len(files or [])} (1~{MAX_FILES_PER_PR})"
    for f in files:
        if f.get("status") != "added" or not PATH_RE["gpt"].match(f.get("filename", "")):
            return False, f"허용 밖 변경: {f.get('filename')} ({f.get('status')})"
    return True, "새 gpt 보고서만"


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("file")
    c.add_argument("--path", required=True)
    a = ap.parse_args(argv)
    v, why = judge(Path(a.file).read_text(encoding="utf-8"), a.path)
    print(json.dumps({"verdict": v, "why": why}, ensure_ascii=False))
    return 0 if v in (READONLY_OK, RECORD_ONLY, DUPLICATE, PLAIN_REPORT) else 1


if __name__ == "__main__":
    sys.exit(main())
