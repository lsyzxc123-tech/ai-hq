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

두 모드 (GPT 12-14 #257 검토 차단 A·B·C 반영):
- 형식 모드 judge(auto=False) / CLI check: 형식만 본다. 통과해도 FORMAT_OK 일 뿐 자동 처리 근거가 아니다.
- 자동 모드 judge(auto=True) / CLI auto: 실제 HEAD(heads)·처리 기록(seen)·알려진 요청(known)을 모두 받아야 하고,
  하나라도 없거나 조회 실패면 HOLD (fail closed). task·review·correction 은 expires·round 필수,
  reply_to 는 알려진 요청 id + 같은 blob(reply_to_ref @blob40) + 방향(받는 쪽이 회신) + 대상 범위 안이어야 한다.
  correction 은 correction_of(같은 발신자의 알려진 id) + correction_of_ref(@blob40) 필수.
- 한 건 한 처리: claim_line() 줄을 reports_seen.jsonl 에 덧붙여 **push 가 성공한 쪽만** 처리 (orders.py start 와 같은 방식).
  이미 claim/처리 줄이 있으면 DUPLICATE. 30분 넘게 결과 없는 claim 은 stale_claims() 로 정기 회차가 확인.
- 이름 규칙·서명은 발신자 인증이 아니다(sender_identity=unverified 고정).

실행:
  python prototype/bridge/bridge.py check <파일> --path reports/2026-12-13-gpt-x.md          (형식만)
  python prototype/bridge/bridge.py auto <보관함 폴더> --path reports/2026-12-13-gpt-x.md   (자동 판정, gh api 로 HEAD 조회)
  python prototype/bridge/bridge.py claim <보관함 폴더> --path reports/2026-12-13-gpt-x.md  (claim 줄 덧붙임 — 그 뒤 커밋·push)
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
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
PIN_RE = re.compile(r"@([0-9a-f]{40})$")
CLAIM_STALE_MIN = 30
TARGET_RE = re.compile(r"^[\w.-]+/[\w.-]+(#\d+|:[\w./-]+)@[0-9a-f]{40}$")  # 저장소#PR@head 또는 저장소:경로@blob
MAX_ROUND = 2
PER_ROUND = 3
PER_DAY = 10
MAX_FILES_PER_PR = 3

# 판정
READONLY_OK = "READONLY_OK"   # (자동 모드만) 허용 범위 읽기·검토·격리 작업 가능 (부작용·머지 X)
FORMAT_OK = "FORMAT_OK"       # (형식 모드) 형식만 통과 — 자동 처리 근거 아님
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


def judge(text, path, *, seen=None, now=None, heads=None, today_count=0, round_count=0, auto=False, known=None, only_id=None):
    """→ (판정, [이유]). seen = {id: blob}, heads = {'저장소#PR': 지금 head40}, known = {id: {from,to,targets,blob}}.
    auto=False 는 형식만(FORMAT_OK). auto=True 는 heads·seen·known 이 모두 있어야 하고 없으면 HOLD."""
    now = now or datetime.now(timezone.utc)
    if auto and (heads is None or seen is None or known is None):
        missing = [n for n, v in (("heads", heads), ("seen", seen), ("known", known)) if v is None]
        return HOLD, [f"자동 판정 근거 없음: {', '.join(missing)} (조회 실패 = 처리 안 함)"]
    seen = seen or {}
    heads = heads or {}
    known = known or {}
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
    if auto and not (frm == "gpt" and to == "claude"):
        return HOLD, ["자동 경로는 gpt → claude 파일만 (그 밖은 사람·정기 회차 기록)"]
    if auto and only_id and m["id"] != only_id:
        return HOLD, [f"시범 고정 id({only_id}) 아님 — 처리 안 함"]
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
        if t <= now + timedelta(seconds=CLOCK_SKEW_SEC):  # 시계가 느려도 기한 지난 건을 통과시키지 않게 오차만큼 보수적으로
            return REJECTED, ["기한 지남"]
    if kind in ("report", "result", "ack", "reply"):
        # F-06 D3·D4: 판정은 그대로 기록만. 자동 모드면 부모 요청과의 연결·검토 HEAD 를 따져 경고만 덧붙인다
        # (실제 GPT 회신 다수가 kind=reply·targets 없음이라 연결·HEAD 검사가 한 번도 안 돌았음).
        return RECORD_ONLY, ["사실 기록 — 실행 없음"] + (_record_warnings(m, frm, heads, known) if auto else [])
    if kind == "approval_request":
        return NEED_USER, ["사용자에게만 보이는 승인 요청"]
    # task · review · correction
    if today_count >= PER_DAY or round_count >= PER_ROUND:
        return HOLD, ["상한 넘음 (회차 3·하루 10)"]
    if m.get("category") not in CATEGORIES:
        return NEED_USER, [f"허용 밖 category: {m.get('category')}"]
    if m["cost"] != "0":
        return NEED_USER, ["비용 0 아님·UNKNOWN"]
    rnd = m.get("round", "")
    if rnd or kind == "review" or auto:
        try:
            r = int(rnd)
        except ValueError:
            return (HOLD if auto and not rnd else REJECTED), ["round 없음·숫자 아님"]
        if r < 1:
            return REJECTED, ["round 1 부터"]
        if r > MAX_ROUND:
            return HOLD, [f"검토 {MAX_ROUND}회 넘음"]
    if auto and not m.get("expires"):
        return HOLD, ["자동 처리는 expires 필수"]
    targets = [t.strip() for t in m.get("targets", "").split(",") if t.strip()]
    pinned = re.search(r"@[0-9a-f]{40}", m.get("reply_to_ref", "") + " " + m.get("reply_to", ""))
    if kind == "review" and not targets and not pinned:
        return REJECTED, ["review 는 고정 대상(targets 저장소#PR@head40 또는 reply_to 의 @blob40) 필수"]
    for t in targets:
        if not TARGET_RE.match(t):
            return REJECTED, [f"targets 모양 틀림: {t}"]
        key, head = t.rsplit("@", 1)
        if key not in heads:
            if auto:
                return HOLD, [f"{key} 지금 HEAD 확인 못 함 (조회 실패·누락)"]
            continue
        if heads[key] != head:
            return STALE_HEAD, [f"{key} head 바뀜"]
    if auto and kind == "task" and m.get("reply_to", "none") in ("", "none"):
        return HOLD, ["부모 없는 새 task = 새 묶음 — 자동 경로는 새 묶음을 열지 않음(사용자 지시 근거로 사람이 연다)"]
    if auto:
        v = _check_links(m, kind, frm, targets, known)
        if v:
            return v
        return READONLY_OK, ["허용 범위 — 읽기·검토·격리만, 머지·운영 변경 X"]
    return FORMAT_OK, ["형식만 통과 — 자동 처리는 auto 판정(HEAD·처리 기록·요청 연결) 뒤"]


def _check_links(m, kind, frm, targets, known):
    """자동 모드: reply_to·correction_of 를 알려진 요청에 불변 참조로 묶는다. 문제면 (판정, 이유), 없으면 None."""
    rt = m.get("reply_to", "")
    if kind == "review" and (not rt or rt == "none"):
        return HOLD, ["review 는 reply_to 필수"]  # correction 은 correction_of 로 묶음(아래)
    if rt and rt != "none":
        orig = known.get(rt)
        if not orig:
            return HOLD, [f"reply_to {rt} 를 모름 (다른 업무·위조 가능)"]
        pin = PIN_RE.search(m.get("reply_to_ref", ""))
        if not pin or pin.group(1) != orig.get("blob"):
            return HOLD, ["reply_to_ref @blob40 이 요청 원문과 다름·없음"]
        if kind != "correction" and not (orig.get("from") == m["to"] and orig.get("to") == frm):
            return HOLD, ["방향 틀림 — 요청 받은 쪽이 요청한 쪽에 회신해야 함"]
        otg = {_tkey(t) for t in orig.get("targets", ()) if t}
        if otg and not {_tkey(t) for t in targets} <= otg:
            return HOLD, ["요청 대상 밖 targets (저장소#PR 기준, 버전 핀은 HEAD 검사가 따로 봄)"]
        # 회차 사슬: review 는 부모 task 와 같은 회차, task 는 부모 review 다음 회차. 종결된 묶음(부모 review 가 상한)에서
        # 새 task 를 자동으로 열 수 없다 — 새 묶음은 사람 지시 근거로 사람이 연다(자동 경로 밖).
        try:
            pr_, me_ = int(orig.get("round") or 0), int(m.get("round") or 0)
        except ValueError:
            return HOLD, ["부모·자기 round 가 숫자 아님"]
        if kind == "review" and orig.get("kind") == "task" and me_ != pr_:
            return HOLD, ["review 회차가 요청 task 회차와 다름"]
        if kind == "task" and orig.get("kind") == "review":
            if pr_ >= MAX_ROUND:
                return HOLD, ["검토 묶음 종결(상한) — 새 묶음은 자동으로 열지 않음"]
            if me_ != pr_ + 1:
                return HOLD, ["task 회차가 부모 review 다음 회차가 아님"]
    if kind == "correction":
        co = m.get("correction_of", "")
        orig = known.get(co)
        if not co or co == m["id"]:
            return HOLD, ["correction 은 새 id + correction_of(부모 id) 필수"]
        if not orig or orig.get("from") != frm or orig.get("to") != m["to"]:
            return HOLD, ["correction_of 가 같은 발신자·같은 수신자의 알려진 id 가 아님"]
        pin = PIN_RE.search(m.get("correction_of_ref", ""))
        if not pin or pin.group(1) != orig.get("blob"):
            return HOLD, ["correction_of_ref @blob40 이 정정 대상 원문과 다름·없음"]
        otg = {_tkey(t) for t in orig.get("targets", ()) if t}
        if otg and not {_tkey(t) for t in targets} <= otg:
            return HOLD, ["정정이 부모 대상 밖으로 넓힘"]
    return None


def _record_warnings(m, frm, heads, known):
    """기록용 회신의 경고(판정은 안 바꿈). LINK: 부모 요청 모름·@blob 핀 다름·방향 틀림. STALE_HEAD: 부모 요청이 고정한 버전이 지금과 다름."""
    rt = m.get("reply_to", "")
    if not rt or rt == "none":
        return []
    orig = known.get(rt)
    if not orig:
        return [f"LINK: reply_to {rt} 를 모름 — 회신이 먼저 왔거나 다른 업무"]
    out = []
    pin = PIN_RE.search(m.get("reply_to_ref", ""))
    if not pin or pin.group(1) != orig.get("blob"):
        out.append("LINK: reply_to_ref @blob40 이 요청 원문과 다름·없음 — 다른 버전의 요청에 대한 회신일 수 있음")
    if not (orig.get("from") == m.get("to") and orig.get("to") == frm):
        out.append("LINK: 방향 틀림")
    for t in [t.strip() for t in m.get("targets", "").split(",") if t.strip()] or orig.get("targets", ()):
        if "@" not in t:
            continue
        key, ver = t.rsplit("@", 1)
        if key not in heads:
            out.append(f"STALE_HEAD?: {key} 지금 버전 확인 못 함")
        elif heads[key] != ver:
            out.append(f"STALE_HEAD: {key} 검토 {ver[:7]} ≠ 지금 {heads[key][:7]} — 이 판정을 지금 HEAD 머지 근거로 쓰지 말 것")
    return out


VERDICT_RE = re.compile(r"^[ \t]*(?:#{1,6}|[-*]+)?[ \t]*\**[ \t]*(?:검토[ \t]*)?(?:판정|결과|verdict)[ \t]*[:：]?[ \t]*\**[ \t]*(CONDITIONAL[_ ]GO|COND[_ ]GO|NO[_ ]GO|STALE_HEAD|HOLD|GO)\b(?P<tail>[^\n]*)", re.I | re.M)  # 라벨은 줄 머리에서만(v4: '시험 결과: GO'·'CI 결과 GO' 가 판정으로 읽히던 것 차단)
_TAIL_OK = re.compile(r"\s*(?:\*\*)?\s*[.。!]?\s*(?:[—–-]\s.*)?$")  # 판정 낱말 뒤엔 꾸밈표·마침표, 또는 ' — 설명' 만 허용
_TAIL_COND = re.compile(r"조건|(?<![가-힣])단[,，: ]|전제|수정 후|해소 전|해소 뒤|금지|only after|unless|except", re.I)  # 'GO — 조건부…'·'GO - 단, … 금지' 는 GO 가 아님(v4). COND_GO 에는 적용 안 함
_TAIL_NEG = re.compile(r"불가|아님|아니|금지|못|않|없|not|n't", re.I)
HDR_VERDICT = {"GO": "GO", "COND": "COND_GO", "COND_GO": "COND_GO", "HOLD": "HOLD", "NEED_USER": "HOLD"}


def _verdict(text):
    """회신 본문의 판정 낱말들 → 정규화 집합(GO·COND_GO·HOLD·NO_GO·STALE_HEAD, 못 읽는 부정형은 NEG).
    hq-bridge 머리말 뒤 본문만 보고, 인용 줄(>)·코드블록 안은 지난 판정 인용일 수 있어 읽지 않는다(P0-B 04)."""
    body = text.split("```", 2)[-1] if "```hq-bridge" in text else text
    keep, fence = [], False
    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if fence or line.lstrip().startswith(">"):
            continue
        keep.append(line)
    out = set()
    for m in VERDICT_RE.finditer("\n".join(keep)):
        v = m.group(1).upper().replace(" ", "_").replace("CONDITIONAL_GO", "COND_GO")
        tail = m.group("tail")
        head_tail = re.split(r"\s[—–-]\s", tail, maxsplit=1)[0]
        if v in ("GO", "COND_GO") and (not _TAIL_OK.match(tail) or _TAIL_NEG.search(head_tail) or (v == "GO" and _TAIL_COND.search(tail))):
            v = "NEG"                                      # 'GO 불가'·'GO로 볼 수 없음'·'GO (범위 한정)' 처럼 뒤에 말이 붙으면 GO 로 안 읽음(P0-B 08)
        out.add(v)
    return out


def _header_verdict(m, key, want):
    """#509 머리말 `verdict: 대상=값, …` 에서 이 대상의 값. 머리말 없으면 None, 이 대상이 없거나 두 번·모르는 값이면 AMBIGUOUS."""
    raw = m.get("verdict")
    if raw is None:
        return None
    got = []
    for part in raw.split(","):
        t, sep, v = part.strip().rpartition("=")
        if sep and t.strip() in (key, want):
            got.append(HDR_VERDICT.get(v.strip().upper(), "AMBIGUOUS"))
    return got[0] if len(got) == 1 else "AMBIGUOUS"


SHA40_RE = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")
_HOLD_WORD = re.compile(r"\bHOLD\b|NO[ _-]?GO|보류", re.I)


def _body_lines(text):
    """hq-bridge 머리말 뒤 본문에서 인용 줄(>)·코드블록을 뺀 줄들(지난 판정 인용은 근거 아님)."""
    body = text.split("```", 2)[-1] if "```hq-bridge" in text else text
    keep, fence = [], False
    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if fence or line.lstrip().startswith(">"):
            continue
        keep.append(line)
    return "\n".join(keep)


def _review_request(k):
    """검토 요청 자격(v4 D): Claude 가 gpt 에게, claude 이름 규칙 파일로, 검토(kind 또는 category=review) 요청일 때만."""
    return (k.get("from") == "claude" and k.get("to") == "gpt" and bool(PATH_RE["claude"].match(k.get("path", "")))
            and "review" in (k.get("kind"), k.get("category")))


def _body_only(text):
    """hq-bridge 머리말 블록을 뺀 본문(머리말 안의 targets 는 '그 sha 를 말한 회신'으로 세지 않음)."""
    return re.sub(r"```hq-bridge.*?```", "", text, count=1, flags=re.S)


def reviewed(folder, key, sha):
    """머지 직전 기계 검사: 대상 key(저장소#PR·저장소:경로)의 정확한 버전 sha 에 대한 GPT 회신 판정.
    → (판정, 근거 경로). 판정 = GO·COND_GO(머지 근거 가능) / HOLD / AMBIGUOUS(판정이 섞이거나 회신끼리 어긋남 — 사람 확인)
    / NONE(그 버전에 대한 회신 없음 = 지난 HEAD 의 GO 는 근거 아님) / LINK(회신이 요청 원문 @blob 에 안 묶임).
    회신이 여럿이면 파일 이름 순서로 고르지 않는다: 모두 같을 때만 그 값, 하나라도 다르면 AMBIGUOUS(P0-B 01·02·03·18)."""
    known, dup = known_from(folder)
    want = f"{key}@{sha}"
    reqs = {i: k for i, k in known.items() if _review_request(k) and want in k.get("targets", ())}
    seen = []                                              # (판정, 경로)
    for f in sorted((Path(folder) / "reports").glob("*.md")):   # 중복 id 로 known 에서 빠진 요청이 이 대상을 걸었으면 그 회신을 확정 못 함(K5b)
        mm = parse(f.read_bytes().decode("utf-8", "replace"))
        if mm and mm.get("id") in dup and mm.get("from") == "claude" and want in [t.strip() for t in mm.get("targets", "").split(",")]:
            seen.append(("AMBIGUOUS", f"reports/{f.name}"))
    for f in sorted((Path(folder) / "reports").glob("*-gpt-*.md")):
        rel = f"reports/{f.name}"
        text = f.read_bytes().decode("utf-8", "replace")
        body_t = _body_only(text)

        def mentions():                                    # 세지 못한 gpt 파일이 이 버전·요청을 본문에서 말하는가(숨은 HOLD 방지, K1b·K7·K8)
            return want in body_t or sha in body_t or any(i in body_t for i in reqs)
        if not PATH_RE["gpt"].match(rel):
            if not re.match(r"^reports/\d{4}-\d{2}-\d{2}-gpt-", rel):
                continue                                   # claude-gpt-wake 같은 Claude 쪽 파일은 GPT 회신이 아님
            m0 = parse(text)                               # 이름 규칙 밖 파일이라도 머리말이 이 요청에 답하면(reply_to) 못 센 회신(K7)
            if mentions() or (m0 and m0.get("reply_to") in reqs):
                seen.append(("AMBIGUOUS", rel))
            continue
        m = parse(text)
        if m is None:                                      # 머리말이 깨졌거나 없거나 둘(지난 회신 인용) — 이 대상을 말하면 못 읽는 회신으로 센다(04d)
            if want in text or sha in text or any(i in text for i in reqs):
                seen.append(("AMBIGUOUS", rel))
            continue
        rt = m.get("reply_to", "")
        own = [t.strip() for t in m.get("targets", "").split(",") if t.strip()]
        parent = known.get(rt) if rt else None
        if m.get("from") != "gpt" or rt not in reqs:
            if mentions():
                seen.append(("AMBIGUOUS", rel))
            continue                                       # 이 버전(key@sha)을 직접 targets 로 건 알려진 Claude 요청에 묶인 회신만(GPT r1·r2 지적 2: GPT 가 자기 targets 에 적은 새 HEAD 는 근거 아님 — 새 HEAD 는 새 요청으로)
        if (m.get("schema") != "hq.bridge.v1" or m.get("to") != "claude" or m.get("kind") not in ("reply", "review", "result")
                or m.get("sender_identity") != "unverified" or m.get("authority") != "ai_recommendation"):
            seen.append(("AMBIGUOUS", rel))                # 필수 머리말이 빠지거나 다르면 근거 못 됨 — 사람 확인(지적 3)
            continue
        pin = PIN_RE.search(m.get("reply_to_ref", ""))
        if not pin or pin.group(1) != parent.get("blob"):
            seen.append(("LINK", rel))                     # 요청 원문 blob 핀은 예외 없이 필수(GPT r2 지적 3)
            continue
        head = parent.get("head")
        if head and head not in (sha,) and rt in reqs:     # 요청 head: 가 targets 의 sha 와 다르면 무엇을 봤는지 모름
            seen.append(("LINK", rel))
            continue
        cited = set(SHA40_RE.findall(_body_lines(body_t)))
        if (own and want not in own) or (cited and sha not in cited):
            seen.append(("AMBIGUOUS", rel))                # 회신이 다른 HEAD 를 봤다고 적음(K22·K23)
            continue
        n = len(parent.get("targets", ()))
        vs = _verdict(body_t)
        bad = bool(vs & {"HOLD", "NO_GO", "STALE_HEAD", "NEG"})
        hv = _header_verdict(m, key, want)
        if hv is not None:                                 # #509 머리말이 있으면 우선, 본문 판정과 어긋나면 사람 확인(K4)
            v = "AMBIGUOUS" if bad and hv in ("GO", "COND_GO") else hv
        elif n > 1 or len(vs) != 1 or "NEG" in vs:
            v = "HOLD" if vs & {"HOLD", "NO_GO", "STALE_HEAD"} and n == 1 else "AMBIGUOUS"
        else:
            v = next(iter(vs))
        if v in ("GO", "COND_GO") and _HOLD_WORD.search(_body_lines(body_t)):
            v = "AMBIGUOUS"                                # 본문 어디든 HOLD·NO-GO·보류 낱말이 있으면 GO 로 안 읽음(K2)
        seen.append((v, rel))
    if not seen:
        return ("NONE", "")
    vals = {v for v, _ in seen}
    if len(vals) == 1:
        return (seen[0][0], ", ".join(p for _, p in seen))
    if not vals & {"GO", "COND_GO"} and "HOLD" in vals:      # 근거 될 GO 가 하나도 없으면 막는 쪽
        return ("HOLD", ", ".join(p for v, p in seen if v == "HOLD"))
    return ("AMBIGUOUS", ", ".join(p for _, p in seen))  # 명시적 대체 관계 없이 어긋남 → 순서로 고르지 않음


def _tkey(t):
    """대상 식별자(저장소#PR·저장소:경로)만 — 버전 핀(@sha) 은 뺌."""
    return t.rsplit("@", 1)[0]


def known_from(folder):
    """보관함 폴더 reports/ 의 브리지 파일 → ({id: {from,to,targets,blob,path}}, {같은 id 가 여러 파일인 id}).
    같은 id 여러 개면 모호 → known 에서 빼고 dup 으로 돌려줌(그 id 를 단 파일은 자동 처리 안 함)."""
    out, dup = {}, set()
    for f in sorted((Path(folder) / "reports").glob("*.md")):
        data = f.read_bytes()
        m = parse(data.decode("utf-8", "replace"))
        if not m or not m.get("id"):
            continue
        i = m["id"]
        if i in out:
            dup.add(i)
        out[i] = {"from": m.get("from"), "to": m.get("to"), "blob": blob_sha(data), "path": f"reports/{f.name}",
                  "kind": m.get("kind"), "category": m.get("category"), "round": m.get("round", ""), "head": m.get("head", ""),
                  "targets": [t.strip() for t in m.get("targets", "").split(",") if t.strip()]}
    for i in dup:
        out.pop(i, None)
    return out, dup


CLOCK_SKEW_SEC = 10  # 다른 세션 시계가 이만큼 넘게 앞서면 최근 60분 집계를 믿을 수 없음 → HOLD


WINDOW_PAD = CLOCK_SKEW_SEC + 20  # 창의 오래된 쪽 경계 여유 = 시계 오차 + 판정~기록 사이 최대 경과(MAX_ELAPSED_SEC)


def _claim_age(r, now):
    """claim 의 나이(초, 미래면 음수). at 이 없거나 시간대 없음·깨짐이면 None. 시간대(+09:00 등)는 UTC 로 환산해 비교."""
    t = _time(str(r.get("at", "")).replace("Z", "+00:00"))
    return None if t is None else (now - t).total_seconds()


def seen_from(seen_file, now):
    """reports_seen.jsonl → ({경로: blob}, (최근 24시간 claim 수(달력 날짜 경계 X), 최근 60분 claim 수), 줄 목록). 깨진 줄이 있으면 None (fail closed).
    이벤트 처리에는 정기 '회차'가 없으므로 회차 상한(PER_ROUND)은 최근 60분 claim 수로 센다."""
    rows = []
    try:
        for ln in Path(seen_file).read_text(encoding="utf-8").splitlines():
            if ln.strip():
                rows.append(json.loads(ln))
    except (OSError, ValueError):
        return None
    by_path = {r.get("path"): r.get("sha") for r in rows if isinstance(r, dict)}
    claims = [r for r in rows if isinstance(r, dict) and r.get("claim") == "bridge"]
    count = recent = 0
    for r in claims:
        age = _claim_age(r, now)
        # 시각을 못 읽는 claim(None)은 가장 보수적으로 둘 다에 센다. 허용 오차 안의 미래 claim 도 센다(이전엔 빠졌음).
        if age is None or -CLOCK_SKEW_SEC <= age < 86400 + WINDOW_PAD:
            count += 1
        if age is None or -CLOCK_SKEW_SEC <= age < 3600 + WINDOW_PAD:
            recent += 1
    return by_path, (count, recent), rows


def claim_line(path, blob, bid, now, nonce=None):
    """한 건 한 처리 claim 줄. 이 줄을 덧붙인 커밋의 push 가 성공한 세션만 처리한다(non-force push = 원자적 선점).
    nonce 는 세션마다 다르게: 같은 초·같은 내용이면 두 세션의 커밋 SHA 가 똑같아져 둘 다 push '성공'으로 보이는 것을 막는다."""
    import uuid
    return json.dumps({"repo": "ai-hq-inbox", "path": path, "sha": blob, "summary": f"bridge claim {bid}"[:200],
                       "claim": "bridge", "nonce": nonce or uuid.uuid4().hex,
                       "at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}, ensure_ascii=False)


def future_claims(rows, now):
    """now 보다 CLOCK_SKEW_SEC 넘게 미래인 bridge claim 수 (시계 앞선 세션이 60분 상한 집계를 빠져나가는 것 방지)."""
    n = 0
    for r in rows:
        if isinstance(r, dict) and r.get("claim") == "bridge":
            age = _claim_age(r, now)
            if age is not None and -age > CLOCK_SKEW_SEC:
                n += 1
    return n


def stale_claims(rows, now):
    """claim 뒤 CLAIM_STALE_MIN 분 넘게 같은 경로의 결과 줄(claim 없는 mark)이 없는 것 → 정기 회차 확인 대상."""
    out = []
    for i, r in enumerate(rows):
        if not isinstance(r, dict) or r.get("claim") != "bridge":
            continue
        age = _claim_age(r, now)
        if age is not None and age < CLAIM_STALE_MIN * 60:  # 시각을 못 읽는 claim 은 늙은 것으로 취급(정기 회차 확인)
            continue
        if not any(isinstance(x, dict) and x.get("path") == r.get("path") and not x.get("claim") for x in rows[i + 1:]):
            out.append(r.get("path"))
    return out


def pending_from(folder, now):
    """정기 회차용 목록: (아직 처리 기록이 없는 GPT 보고서 경로들, 30분 넘은 미완료 claim 경로들). seen 이 깨지면 None.
    정기 회차도 이 목록의 건마다 claim 을 먼저 해야 웹훅 깨우기 세션과 같은 건을 이중 처리하지 않는다."""
    folder = Path(folder)
    s = seen_from(folder / "reports_seen.jsonl", now)
    if s is None:
        return None
    by_path, _, rows = s
    new = sorted(f"reports/{f.name}" for f in (folder / "reports").glob("*-gpt-*.md")
                 if PATH_RE["gpt"].match(f"reports/{f.name}") and f"reports/{f.name}" not in by_path)
    return new, stale_claims(rows, now)


def check_pr_files(files):
    """GPT 가 연 PR 의 바뀐 파일 [{filename, status}] 검사 → (ok, 이유)."""
    if not files or len(files) > MAX_FILES_PER_PR:
        return False, f"파일 수 {len(files or [])} (1~{MAX_FILES_PER_PR})"
    for f in files:
        if f.get("status") != "added" or not PATH_RE["gpt"].match(f.get("filename", "")):
            return False, f"허용 밖 변경: {f.get('filename')} ({f.get('status')})"
    return True, "새 gpt 보고서만"


def heads_from_gh(targets):
    """targets → {대상 식별자: 지금 버전40}. PR = head sha, 파일(저장소:경로) = main 의 blob sha.
    조회 실패·시간 초과·모양 이상은 빠짐 → 자동 판정이 HOLD (fail closed)."""
    import subprocess
    out = {}
    for t in targets:
        key = _tkey(t)
        if key in out:
            continue
        pr = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", key)
        fl = re.fullmatch(r"([\w.-]+/[\w.-]+):([\w./-]+)", key)
        if pr:
            args = ["gh", "api", f"repos/{pr.group(1)}/pulls/{pr.group(2)}", "--jq", ".head.sha"]
        elif fl and ".." not in fl.group(2):
            args = ["gh", "api", f"repos/{fl.group(1)}/contents/{fl.group(2)}?ref=main", "--jq", ".sha"]
        else:
            continue
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        v = (r.stdout or "").strip()
        if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", v):
            out[key] = v
    return out


def auto_judge(folder, path, now=None, heads_fn=heads_from_gh, data=None, only_id=None):
    """보관함 폴더 기준 자동 판정. 처리 기록에 이미 있는 경로면 DUPLICATE, 근거 조회 실패면 HOLD.
    data = 판정할 bytes(주면 그대로 판정 — claim 은 같은 bytes 의 blob 으로 묶음). only_id = 시범 고정 id."""
    now = now or datetime.now(timezone.utc)
    if data is None:
        try:
            data = (Path(folder) / path).read_bytes()
        except OSError:
            return HOLD, ["파일 못 읽음"]
    text = data.decode("utf-8", "replace")
    sf = seen_from(Path(folder) / "reports_seen.jsonl", now)
    if sf is None:
        return HOLD, ["reports_seen.jsonl 못 읽음·깨짐"]
    by_path, (today, recent), rows = sf
    if path in by_path:
        return DUPLICATE, ["이미 claim·처리된 경로"]
    if future_claims(rows, now):
        return HOLD, ["미래 시각 claim 있음(시계 어긋남) — 상한 집계 못 믿음, 정기 회차가 확인"]
    known, dup = known_from(folder)
    m = parse(text) or {}
    bid = m.get("id")
    if bid in dup:
        return HOLD, [f"같은 id {bid} 를 단 파일이 여럿 — 재전송·다른 경로·변조 의심, 자동 처리 안 함"]
    if bid in known and known[bid]["path"] != path:
        return HOLD, [f"같은 id {bid} 가 다른 경로에 있음"]
    blob = blob_sha(data)
    seen_ids = {r.get("summary", "").split()[-1] for r in rows
                if isinstance(r, dict) and r.get("claim") == "bridge" and r.get("summary", "").startswith("bridge claim ")}
    if bid and bid in seen_ids:
        return DUPLICATE, [f"id {bid} 이미 claim 됨(다른 경로·내용이어도 다시 처리 안 함)"]
    targets = [t.strip() for t in m.get("targets", "").split(",") if t.strip()]
    if not targets and m.get("kind") in ("report", "result", "ack", "reply") and m.get("reply_to") in known:
        targets = known[m["reply_to"]].get("targets", [])  # F-06 D3: targets 없는 회신은 부모 요청 대상의 지금 HEAD 로 경고
    heads = heads_fn(targets)
    return judge(text, path, seen={}, now=now, heads=heads, today_count=today, round_count=recent, auto=True,
                 known={k: v for k, v in known.items() if k != bid}, only_id=only_id)


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("file")
    c.add_argument("--path", required=True)
    for name in ("auto", "claim"):
        x = sub.add_parser(name)
        x.add_argument("folder")
        x.add_argument("--path", required=True)
        x.add_argument("--only-id", default=None, help="시범: 이 id 하나만 처리")
    sub.add_parser("pending").add_argument("folder")
    r_ = sub.add_parser("reviewed", help="머지 직전: 이 대상의 이 버전에 대한 GPT 판정(GO 만 0, COND_GO 는 2, 그 밖 1)")
    r_.add_argument("folder")
    r_.add_argument("target", help="저장소#PR 또는 저장소:경로")
    r_.add_argument("sha", help="머지할 버전 40자")
    a = ap.parse_args(argv)
    if a.cmd == "reviewed":
        if not re.fullmatch(r"[0-9a-f]{40}", a.sha):
            print(json.dumps({"verdict": "NONE", "why": ["sha 는 40자"]}, ensure_ascii=False))
            return 1
        v, ev = reviewed(a.folder, a.target, a.sha)
        print(json.dumps({"verdict": v, "evidence": ev}, ensure_ascii=False))
        return 0 if v == "GO" else 2 if v == "COND_GO" else 1  # COND_GO 는 조건 확인 전엔 통과 아님(지적 5) — 호출자가 2 를 따로 처리
    if a.cmd == "pending":
        r = pending_from(a.folder, datetime.now(timezone.utc))
        if r is None:
            print(json.dumps({"verdict": HOLD, "why": ["reports_seen.jsonl 깨짐·못 읽음"]}, ensure_ascii=False))
            return 1
        print(json.dumps({"new": r[0], "stale_claims": r[1]}, ensure_ascii=False))
        return 0
    if a.cmd == "check":
        v, why = judge(Path(a.file).read_text(encoding="utf-8"), a.path)
        print(json.dumps({"verdict": v, "why": why}, ensure_ascii=False))
        return 0 if v in (FORMAT_OK, RECORD_ONLY, DUPLICATE, PLAIN_REPORT) else 1
    if a.cmd == "claim":  # 판정·시각·claim 을 한 함수에서 같은 신뢰 시각으로 (판정 뒤 지연으로 만료 경계를 넘지 않게)
        v, ok, msg = claim_with_retry(a.folder, a.path, only_id=a.only_id)
        print(json.dumps({"verdict": v, "claimed": ok, "why": msg}, ensure_ascii=False))
        return 0 if ok else 1
    now = datetime.now(timezone.utc)
    try:
        data = (Path(a.folder) / a.path).read_bytes()
    except OSError:
        print(json.dumps({"verdict": HOLD, "why": ["파일 못 읽음"]}, ensure_ascii=False))
        return 1
    v, why = auto_judge(a.folder, a.path, now, data=data, only_id=a.only_id)
    if not _git_head(a.folder):
        v, why = HOLD, ["HEAD 조회 실패"]
    print(json.dumps({"verdict": v, "why": why}, ensure_ascii=False))  # auto = 미리보기(claim 아님)
    return 0 if v in (READONLY_OK, RECORD_ONLY) else 1


INBOX_ORIGIN_RE = (r"https://github\.com/lsyzxc123-tech/ai-hq-inbox(\.git)?|git@github\.com:lsyzxc123-tech/ai-hq-inbox\.git"
                   r"|http://local_proxy@127\.0\.0\.1:\d{2,5}/git/lsyzxc123-tech/ai-hq-inbox")  # GitHub 또는 Claude 세션 전용 로컬 git 프록시만


def _git_head(folder, git="git"):
    import subprocess
    try:
        r = subprocess.run([git, "-C", str(folder), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    h = r.stdout.strip()
    return h if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", h) else ""


RACE_FETCH = "원격 main 과 다름(최신 아님·이미 누가 올림)·조회 실패 — 처리 안 함"
RACE_PUSH = "push 거절·실패 — 처리 안 함"
RETRY_MAX = 3          # 같은 건 claim 재시도 상한 (판정부터 다시)
RETRY_BACKOFF = (0.5, 1.5)  # 초, 재시도 앞 대기(상한 안에서 늘림)


MAX_ELAPSED_SEC = 20  # 서버 시각을 읽은 뒤 이만큼(단조 시계로 잼) 지나면 그 시각으로 한 판정은 못 믿음 → 보류
MIN_VALID_SEC = 120  # claim 기록 시각 기준 만료까지 이만큼 못 남았으면 보류(원격 반영 지연 여유)


def trusted_now(run=None, local=None):
    """모든 세션 공통 기준 시각 = GitHub API 응답 Date 헤더(서버 시각). 내 시계와 CLOCK_SKEW_SEC 넘게 다르면(빠르든 느리든)
    또는 조회 실패면 None → 자동 claim 보류. (HEAD 커밋 시각은 클라이언트가 적는 값이라 근거로 쓰지 않는다.)"""
    import subprocess
    from email.utils import parsedate_to_datetime
    try:
        if run:
            out = run()
        else:
            r = subprocess.run(["gh", "api", "-i", "rate_limit"], capture_output=True, text=True, timeout=30)
            out = r.stdout if r.returncode == 0 else ""
        m = re.search(r"^date:\s*(.+)$", out, re.I | re.M)
        t = parsedate_to_datetime(m.group(1).strip()) if m else None
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return None
    if t is None or t.tzinfo is None:
        return None
    mine = local or datetime.now(timezone.utc)
    return t.astimezone(timezone.utc) if abs((mine - t).total_seconds()) <= CLOCK_SKEW_SEC else None


def claim_with_retry(folder, path, now=None, only_id=None, git="git", origin_re=INBOX_ORIGIN_RE,
                     sleep=None, heads_fn=heads_from_gh, max_tries=RETRY_MAX, rand=None, time_fn=None, mono=None):
    """같은 시각 여러 회신이 올라와 원격 main 이 앞서가면(경쟁 = 정상) 지우지 않고 **fast-forward 만** 받아 판정부터 다시 한다.
    재시도 조건: 경쟁 실패(RACE_*)이고 원격이 실제로 앞섰을 때만, 최대 max_tries 번. 매번 판정을 다시 하므로
    다른 세션이 이미 claim 했으면 DUPLICATE(중복 0), 파일 bytes 가 바뀌었으면 HOLD. 다른 실패는 재시도 X.
    시각: 시도마다 time_fn()(기본 trusted_now = GitHub 서버 시각, 내 시계와 오차 넘으면 None) 한 번만 읽어
    **판정·집계·만료 검사·claim 줄 시각에 같은 값**을 쓴다. None 이면 HOLD(시각 오차를 확인 못 하면 자동 claim 안 함).
    now 인자는 호환용으로 무시한다. 반환 (판정, 선점 여부, 사유)."""
    import subprocess
    import time
    sleep = sleep or time.sleep
    time_fn = time_fn or trusted_now
    mono = mono or time.monotonic
    folder = Path(folder)

    def run(*a):
        try:
            return subprocess.run([git, "-C", str(folder), *a], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return subprocess.CompletedProcess(a, 99, "", "git 실행 실패·시간 초과")

    v, msg, orig_blob = HOLD, "시작 안 함", None
    now_fn = None
    for attempt in range(max_tries + 1):
        claim_now = time_fn()
        t0 = mono()  # 서버 시각을 읽은 순간. 이후 경과는 단조 시계로 재서 서버 시각에 더한다(내 벽시계 오차·점프와 무관)
        if claim_now is not None:
            now_fn = (lambda c=claim_now, t=t0: c + timedelta(seconds=mono() - t))
        if claim_now is None:
            return HOLD, False, "신뢰할 시각 확인 불가(조회 실패 또는 내 시계 오차 큼) — 자동 claim 보류, 정기 회차가 확인"
        try:
            data = (folder / path).read_bytes()
        except OSError:
            return HOLD, False, "파일 못 읽음"
        head = _git_head(folder, git)
        v, why = auto_judge(folder, path, claim_now, heads_fn=heads_fn, data=data, only_id=only_id)
        if not head:
            v, why = HOLD, ["HEAD 조회 실패"]
        if orig_blob is None:
            orig_blob = blob_sha(data)
        elif blob_sha(data) != orig_blob:
            return HOLD, False, "재시도 중 파일 내용이 바뀜 — 처리 안 함"
        if v not in (READONLY_OK, RECORD_ONLY):
            return v, False, "; ".join(why) if why else "처리 대상 아님"
        ok, msg = claim_push(folder, path, claim_now, git=git, origin_re=origin_re, expect_blob=blob_sha(data), expect_head=head, now_fn=now_fn)
        if ok:
            return v, True, msg + (f" (재시도 {attempt}회)" if attempt else "")
        if msg not in (RACE_FETCH, RACE_PUSH) or attempt >= max_tries:
            return v, False, msg + (f" (재시도 {attempt}회 뒤 포기 — 정기 회차가 이어받음)" if attempt else "")
        # 경쟁: 원격이 앞섰으면 ff 로만 따라간다 (되돌리기·강제 X). 못 따라가면 중단.
        if run("fetch", "-q", "origin", "main").returncode:
            return v, False, "재시도 fetch 실패 — 처리 안 함"
        if run("merge", "-q", "--ff-only", "FETCH_HEAD").returncode:
            return v, False, "원격이 fast-forward 아님 — 처리 안 함"
        if _git_head(folder, git) == head:
            return v, False, msg + " (원격이 앞서지 않아 재시도 안 함)"
        import random  # 같은 백오프로 다시 부딪치지 않게 세션마다 지연 분산
        sleep(RETRY_BACKOFF[min(attempt, len(RETRY_BACKOFF) - 1)] * (rand or random.random)() * 2)
    return v, False, msg


def _claim_landed(run, nonce):
    """push 응답만 유실됐을 때: 원격 main 의 reports_seen.jsonl 에 내 nonce 줄이 있으면 내가 선점한 것."""
    if run("fetch", "-q", "origin", "main").returncode:
        return False
    r = run("show", "FETCH_HEAD:reports_seen.jsonl")
    return r.returncode == 0 and f'"nonce": "{nonce}"' in r.stdout


def claim_push(folder, path, now, git="git", origin_re=INBOX_ORIGIN_RE, expect_blob=None, expect_head=None, now_fn=None):
    """claim 줄 덧붙임 → 커밋 → non-force push. push 성공이면 (True, ..) — 이 세션만 처리.
    거절·실패면 로컬 커밋을 되돌리고 (False, ..) — 다른 세션·회차가 선점, 재시도 안 함."""
    import subprocess
    folder = Path(folder)

    def run(*a):
        try:
            return subprocess.run([git, "-C", str(folder), *a], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return subprocess.CompletedProcess(a, 99, "", "git 실행 실패·시간 초과")

    def ok(*a):  # 조회는 성공(종료 코드 0)해야만 결과를 믿는다
        r = run(*a)
        return r.stdout.strip() if r.returncode == 0 else None

    # 진입 검사: 전용 깨끗한 복제본·정확한 origin·최신 원격 main 위·판정 때 HEAD·blob 그대로일 때만 (작업 폴더 훼손 방지)
    url = ok("remote", "get-url", "origin")
    if url is None or (origin_re and not re.fullmatch(origin_re, url)):
        return False, "origin 이 보관함이 아님·조회 실패"
    if ok("status", "--porcelain") != "":
        return False, "작업 폴더가 깨끗하지 않음·조회 실패 — 전용 복제본에서만"
    if ok("rev-parse", "--abbrev-ref", "HEAD") != "main":
        return False, "main 이 아님"
    base = ok("rev-parse", "HEAD") or ""
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        return False, "HEAD 모름"
    if expect_head and base != expect_head:
        return False, "판정 뒤 HEAD 바뀜"
    if run("fetch", "-q", "origin", "main").returncode or ok("rev-parse", "FETCH_HEAD") != base:
        return False, RACE_FETCH
    try:
        data = (folder / path).read_bytes()
    except OSError:
        return False, "파일 못 읽음"
    if expect_blob and blob_sha(data) != expect_blob:
        return False, "판정 뒤 파일이 바뀜"
    meta = parse(data.decode("utf-8", "replace")) or {}
    exp = _time(meta["expires"]) if meta.get("expires") else None
    t_read = now  # 서버 시각을 읽은 시각(경과 기준점)

    def stale_time(check_elapsed=True):  # 지금 시각(서버 시각 + 단조 경과)이 판정 시각에서 너무 멀어졌거나 만료 여유가 모자라면 사유
        cur = now_fn() if now_fn else t_read
        if check_elapsed and (cur - t_read).total_seconds() > MAX_ELAPSED_SEC:
            return None, "서버 시각을 읽은 뒤 너무 오래 지남 — 판정 못 믿음, 처리 안 함"
        if exp is not None and (exp - cur).total_seconds() < MIN_VALID_SEC:
            return None, "만료까지 유효 시간 부족(기록 직전 시각 기준) — 처리 안 함"
        return cur, ""
    cur, why = stale_time()
    if cur is None:
        return False, why
    now = cur  # claim 줄에는 기록 직전 시각
    bid = meta.get("id", "")
    with open(folder / "reports_seen.jsonl", "a", encoding="utf-8", newline="\n") as fh:
        line = claim_line(path, blob_sha(data), bid, now)
        fh.write(line + "\n")
    if run("add", "reports_seen.jsonl").returncode or run("diff", "--cached", "--name-only").stdout.split() != ["reports_seen.jsonl"] \
            or run("commit", "-q", "-m", f"bridge claim {bid}").returncode:
        run("reset", "-q", "--hard", base)
        return False, "커밋 실패·바뀐 파일이 reports_seen.jsonl 하나가 아님"
    cur2, why2 = stale_time()  # push 직전 한 번 더 — 커밋·add 가 느렸어도 만료·경과 기준을 못 넘게
    if cur2 is None:
        run("reset", "-q", "--hard", base)
        return False, why2
    p = run("push", "-q", "--porcelain", "origin", "HEAD:main")
    if p.returncode != 0 and _claim_landed(run, json.loads(line)["nonce"]):
        # 원격 기록은 중복 방지로 남긴다(되돌리지 않음). 후속 처리는 복구 조회가 끝난 지금 시각 기준 만료 여유가 있을 때만 —
        # 없으면 처리 안 함(결과 줄 없는 claim = 30분 뒤 정기 회차가 stale 로 확인).
        cur3, why3 = stale_time(check_elapsed=False)
        if cur3 is None:
            return False, "원격에 내 claim 은 반영됨(중복 방지로 보존)이나 복구 확인 뒤 만료 여유 부족 — 처리 안 함, 정기 회차가 stale 로 확인"
        return True, "push 응답은 실패였으나 원격에 내 claim 이 있고 만료 여유도 충분 — 선점 성공, 처리 진행"
    if p.returncode != 0 or "[up to date]" in p.stdout:  # 거절·시간 초과·이미 같은 커밋 = 내 선점 아님 (재시도 X)
        run("reset", "-q", "--hard", base)
        return False, RACE_PUSH if p.returncode != 0 else "push 불확실(이미 같은 커밋) — 처리 안 함, 재시도 안 함"
    return True, "선점 성공 — 처리 진행"


if __name__ == "__main__":
    sys.exit(main())
