"""머지 전 승인 원장 검사 (S·A 등급). 승인처리.md 머지 순서에서 `expiry.py check` 다음에 돌린다.
expiry.py 는 A2 고정 파일(discover.DET_FILES)이라 따로 둔 파일이다.
사용: python dashboard/ledgergate.py <저장소> <PR번호> --head <40자리 SHA> --grade S|A|B|C  (종료 코드 0 = 통과)"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
GATED_GRADES = ("S", "A")
GRADES = GATED_GRADES + ("B", "C")
MSG_RE = re.compile(r"^cmsg_[A-Za-z0-9]+$")
DENY_WORDS = ("거절", "거부", "보류", "철회", "반려", "취소", "불승인", "미승인", "승인 대기", "승인 필요", "승인 전", "승인 아님", "승인 안", "승인하지")
INBOX_DECISIONS = "repos/lsyzxc123-tech/ai-hq-inbox/contents/decisions/2026-12.jsonl"
LINE_FIELDS = ("subject", "source_doc", "scope", "ruling")

GRADES = ("S", "A", "B", "C")
INBOX_DECISIONS = "repos/lsyzxc123-tech/ai-hq-inbox/contents/decisions/2026-12.jsonl"
LINE_FIELDS = ("subject", "source_doc", "scope", "ruling")


def read_decisions(path=None):
    """승인 원장(decisions jsonl) 줄 목록. path 없으면 비공개 보관함에서 읽음. 못 읽으면 None."""
    try:
        if path:
            text = Path(path).read_text(encoding="utf-8")
        else:
            out = subprocess.run(["gh", "api", "-X", "GET", INBOX_DECISIONS, "-H", "Accept: application/vnd.github.raw"],
                                 capture_output=True, text=True, timeout=30)
            if out.returncode != 0:
                return None
            text = out.stdout
    except Exception:
        return None
    rows = []
    for ln in text.splitlines():
        if ln.strip():
            try:
                rows.append(json.loads(ln))
            except (ValueError, RecursionError):  # 깨진 줄·깊은 중첩 = 원장을 믿을 수 없음
                return None  # 깨진 줄 = 원장을 믿을 수 없음 → 막음
    return rows


def ledger_gate(repo, number, head, grade, decisions=None):
    """S·A 등급 PR 은 원장에 '저장소 #번호 + 머지할 head SHA(앞 7자리 이상)' 승인 줄이 먼저 있어야 한다.
    반환 (통과 여부, 한 줄 설명). 확인 못 하면 막는다 (fail-closed)."""
    grade = (grade or "").upper()
    if grade not in GRADES:
        return False, f"막음: 등급 {grade or '없음'} 을 모름 (S·A·B·C 중 하나, 애매하면 상위)"
    if grade not in GATED_GRADES:
        return True, f"통과: 등급 {grade} 는 원장 승인 줄 검사 대상 아님"
    head = (head or "").lower()
    if not SHA_RE.fullmatch(head) or len(head) != 40:
        return False, "막음: 머지할 head SHA(40자리)가 없음"
    if not re.fullmatch(r"[A-Za-z0-9._-]+", repo or "") or not str(number).isdigit():
        return False, "막음: 저장소·PR 번호 형식 오류"
    rows = decisions if decisions is not None else read_decisions()
    if rows is None:
        return False, "막음: 승인 원장을 읽지 못함 (읽기 실패·깨진 줄)"
    pr_re = re.compile(rf"(?<![A-Za-z0-9._-]){re.escape(repo)}\s*#{number}(?!\d)")
    corrected = set()
    for r in rows:
        if isinstance(r, dict):
            c = r.get("correction_of")
            corrected.update([c] if isinstance(c, str) else [x for x in (c or []) if isinstance(x, str)])
    for r in rows:
        if not isinstance(r, dict) or not r.get("id") or r["id"] in corrected or r.get("correction_of"):
            continue  # 정정된 원 줄·정정 줄 자체는 승인 근거 아님
        if not MSG_RE.match(str(r.get("source_msg") or "")) or not str(r.get("actor") or "").startswith("사용자"):
            continue  # 사용자 원문 메시지에서 온 줄만 (Claude 가 쓴 줄은 승인 아님)
        ruling = str(r.get("ruling") or "")
        if "승인" not in ruling or any(w in ruling for w in DENY_WORDS):
            continue  # 거절·보류·철회 줄은 승인 아님 (애매하면 막음)
        text = " ".join(str(r.get(k) or "") for k in LINE_FIELDS)
        if not pr_re.search(text):
            continue
        for sha in re.findall(r"\b[0-9a-f]{7,40}\b", text.lower()):
            if head.startswith(sha):
                return True, f"통과: 원장 {r['id']} 에 {repo}#{number} · {sha[:7]} 승인 줄 있음"
    return False, f"막음: 원장에 {repo}#{number} · head {head[:7]} 승인 줄 없음 — 줄을 먼저 올린 뒤 머지"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("number")
    ap.add_argument("--head", default=None)
    ap.add_argument("--grade", default=None)
    a = ap.parse_args(argv)
    ok, msg = ledger_gate(a.repo, a.number, a.head, a.grade)  # 원장은 항상 보관함에서 읽음, 못 읽으면 막음
    print(msg)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
