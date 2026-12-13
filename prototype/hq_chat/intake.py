"""지시 접수 합성 시험용 순수 함수: 정규화·중복 묶기(G2)·업무 배정 1차(G3). 격리 시제품, I/O·네트워크·AI 없음.

- 배정 1차는 조직 명부(registry/units.yaml)의 이름·별칭·id 만 본다. 부서 이름·수를 코드에 박지 않는다.
  하나로 못 정하면 추측하지 않고 `ambiguous`/`none`, 멈춘 부서(보관·격리·아이디어)는 `blocked_inactive` 로 사람에게 돌린다.
- 위험 낱말(삭제·결제·매매·배포·공개·비밀값·권한)은 gate=approval 로만 표시한다. 승인은 못 만든다.
- 중복 묶기는 아무것도 지우지 않는다: 각 지시에 `dup_of` 를 붙일 뿐이다. 묶는 조건은 아래 `dedupe` 참고.
"""
import hashlib
import re
import unicodedata

HIDDEN = re.compile("[​-‏‪-‮⁠-⁤﻿­]")
OPEN = {"대기", "처리 중"}
RISK = re.compile(r"삭제|지워|결제|송금|매매|주문|배포|공개 ?전환|게시|비밀|키 |토큰|권한|계정|delete|deploy|publish|secret|token|payment|trade", re.I)
ACTIVE_OK = {"active", "paused"}


def normalize(text):
    """같은 뜻의 겉모양 차이(전각·대소문자·공백·끝 문장부호·숨은 글자)만 없앤다. 숫자·#번호·부서 이름은 그대로 둔다."""
    t = unicodedata.normalize("NFKC", str(text))
    t = HIDDEN.sub("", t).casefold()
    t = re.sub(r"\s+", " ", t).strip()
    return re.sub(r"[ .!?~…]+$", "", t)


def has_hidden(text):
    return bool(HIDDEN.search(str(text)))


def fingerprint(text):
    return hashlib.sha256(normalize(text).encode()).hexdigest()[:16]


def _names(unit):
    out = {unit["id"], unit.get("name") or ""}
    out.update(unit.get("aliases") or [])
    out.update(r.get("name") or "" for r in unit.get("repos") or [] if isinstance(r, dict))
    return {normalize(n) for n in out if n and len(normalize(n)) >= 2}


def _in(name, text):
    """한글 이름은 부분 일치(조사가 붙음), 영문·숫자 이름은 낱말 경계로만 (예: 'oci' 가 'social' 안에서 걸리지 않게)."""
    if re.fullmatch(r"[a-z0-9._-]+", name):
        return re.search(r"(?<![a-z0-9_-])" + re.escape(name) + r"(?![a-z0-9_-])", text) is not None
    return name in text


def _ancestors(by_id, uid):
    out, cur = [], by_id[uid].get("parent")
    while cur:
        out.append(cur)
        cur = by_id[cur].get("parent")
    return out


def mentions(text, units):
    t = normalize(text)
    return [u["id"] for u in units if any(_in(n, t) for n in _names(u))]


def assign(text, units):
    """-> {unit, state, candidates, gate}. state: assigned | ambiguous | none | blocked_inactive."""
    by_id = {u["id"]: u for u in units}
    hit = mentions(text, units)
    # 부모와 자식이 같이 나오면 더 구체적인 자식(가장 깊은 것)을 고른다 (자식끼리 여러 개면 모호)
    leaves = [h for h in hit if not any(h in _ancestors(by_id, o) for o in hit if o != h)]
    gate = "approval" if RISK.search(normalize(text)) else "auto"
    if not leaves:
        return {"unit": None, "state": "none", "candidates": [], "gate": gate}
    if len(leaves) > 1:
        return {"unit": None, "state": "ambiguous", "candidates": sorted(leaves), "gate": gate}
    u = by_id[leaves[0]]
    if u.get("status") not in ACTIVE_OK:
        return {"unit": u["id"], "state": "blocked_inactive", "candidates": leaves, "gate": gate}
    return {"unit": u["id"], "state": "assigned", "candidates": leaves, "gate": gate}


def dedupe(orders, units):
    """orders: [{id, text, at, status, source?, msg?}] (at 은 오름차순이어야 함). 같은 길이의 목록을 돌려주고 각 줄에 dup_of(원본 id 또는 None).
    묶는 경우(전부 만족해야 함):
      ① 같은 id(같은 지시가 두 번 들어옴) → 무조건 묶음.
      ② 정규화한 글이 같고 + 배정 부서가 같고 + 원본이 아직 열려 있음(대기·처리 중). 끝난 일을 같은 글로 다시 시키면 새 일이다.
    숫자·#번호·부서 이름은 정규화에서 지워지지 않으므로 '#12' 와 '#13', 서로 다른 부서의 같은 문장은 안 묶인다."""
    seen_id, firsts, out = {}, [], []
    for o in orders:
        row = dict(o, dup_of=None)
        if o["id"] in seen_id:
            row["dup_of"] = seen_id[o["id"]]
        else:
            key = (fingerprint(o["text"]), assign(o["text"], units)["unit"])
            for f in firsts:
                if f["key"] == key and f["status"] in OPEN:
                    row["dup_of"] = f["id"]
                    break
            else:
                firsts.append({"key": key, "id": o["id"], "status": o["status"]})
            seen_id[o["id"]] = row["dup_of"] or o["id"]
        out.append(row)
    return out


PHRASES = ("{n} 이번 주 상황 알려줘", "지난주 {n} 성적 정리해줘", "{n}", "오늘 {n} 쪽에서 막힌 거 있어?", "{n} 관련 문서 점검해줘")


def evaluate(units):
    """정답표(명부에서 자동 생성): 운영 중·멈춤 부서 × 문장 5종 → 맞는 부서로 배정되어야 한다. 멈춘 부서는 blocked_inactive."""
    right = wrong = skipped = total = 0
    errs = []
    for u in units:
        for n in sorted(_names(u)):
            for ph in PHRASES:
                total += 1
                r = assign(ph.format(n=n), units)
                want = "assigned" if u.get("status") in ACTIVE_OK else "blocked_inactive"
                if r["unit"] == u["id"] and r["state"] == want:
                    right += 1
                elif r["state"] in ("ambiguous", "none"):
                    skipped += 1  # 사람에게 돌림 (오배정은 아님)
                else:
                    wrong += 1
                    errs.append((u["id"], ph.format(n=n), r))
    return {"total": total, "right": right, "skipped": skipped, "wrong": wrong, "errors": errs}


def round_state(last_ok, now, expect_hours=12):
    """예약 회차 상태 표시. 12시간은 '기대 간격'이지 보장된 최대 지연이 아니다 — 넘으면 지연으로 보이고, 2배를 넘으면 미실행 가능으로 본다.
    last_ok·now 는 UTC datetime(없으면 None). 모르면 UNKNOWN (정상으로 치지 않는다)."""
    if last_ok is None or now is None:
        return {"state": "UNKNOWN", "late_hours": None, "note": "마지막 성공 회차를 모름 — 처리 시각을 약속하지 않는다"}
    age = (now - last_ok).total_seconds() / 3600
    if age < 0:
        return {"state": "UNKNOWN", "late_hours": None, "note": "시계 이상(마지막 성공이 미래)"}
    if age <= expect_hours:
        return {"state": "정상", "late_hours": 0.0, "note": "기대 간격 안 (보장 아님)"}
    late = round(age - expect_hours, 1)
    if age <= 2 * expect_hours:
        return {"state": "지연", "late_hours": late, "note": "기대 간격을 넘김 — 채팅으로 직접 말하면 더 빠름"}
    return {"state": "미실행 가능", "late_hours": late, "note": "회차가 안 돌았을 수 있음 — 경보 확인, 채팅으로 직접 말하기"}
