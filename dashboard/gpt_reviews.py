"""GPT 독립 검토 회신(보관함 reports/*gpt*.md 의 hq-bridge 블록) → PR 별 검토 한 줄. 읽기만 한다.
AI 권고일 뿐 승인·머지·실행의 근거가 아니다. 화면에 '승인 아님' 을 항상 같이 적는다.

- 대상은 블록의 `targets:` 줄(`소유자/저장소#번호@전체SHA`, 쉼표 구분)만 인정. 글 속 번호 해석으로 대상을 넓히지 않는다.
- 판정은 본문에서 `#번호 판정어`(CONDITIONAL_GO·NO_GO·GO·HOLD) 뒤 첫 구절. 대상이 하나면 본문 첫 판정어도 인정. 판정어를 못 찾으면 그 대상은 올리지 않는다('검토 전').
- 같은 대상은 파일 이름이 뒤인 회신이 이긴다. HEAD 가 검토한 SHA 와 다르면 화면이 '재검토 필요' 로 바꾼다.
- 사유는 짧게 자른 한 구절만(원문·수치는 싣지 않음).

실행: python dashboard/gpt_reviews.py   (보관함은 HQ_INBOX 또는 옆 폴더 ai-hq-inbox, JSON 출력)
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import orders  # noqa: E402

BLOCK = re.compile(r"```hq-bridge\n(.*?)\n```", re.S)
VERDICT = r"(CONDITIONAL[_ -]GO|NO[_ -]GO|GO|HOLD)"
TARGET = re.compile(r"^(?:[\w.-]+/)?([\w.-]+)#(\d{1,5})@([0-9a-f]{7,40})$")
LABEL = {"GO": "GO", "CONDITIONAL_GO": "조건부 GO", "NO_GO": "NO-GO", "HOLD": "HOLD"}
MAX_REASON = 70


def _fields(block):
    out = {}
    for ln in block.splitlines():
        k, sep, v = ln.partition(":")
        if sep:
            out[k.strip()] = v.strip()
    return out


def _norm(v):
    return re.sub(r"[ -]", "_", v.upper())


def _reason(text):
    s = re.sub(r"^[\s(（:·,.-]+", "", text)
    s = re.split(r"\.(?:\s|$)|;|\n", s, maxsplit=1)[0]
    s = " ".join(s.replace("(", "").replace(")", "").split())
    return s if len(s) <= MAX_REASON else s[: MAX_REASON - 1] + "…"


def _verdict(body, number, single):
    m = re.search(rf"#{number}\b\s*{VERDICT}\b([^\n]*)", body)
    if not m and single:
        m = re.search(rf"\b{VERDICT}\b([^\n]*)", body)
        if m:
            return _norm(m.group(1)), _reason(m.group(2))
    if not m:
        return None, ""
    return _norm(m.group(1)), _reason(m.group(2))


def load(reports_dir=None):
    d = Path(reports_dir) if reports_dir else orders.INBOX / "reports"
    if not d.is_dir():
        return None  # 보관함 없음 = '미수집' (검토 전이라는 뜻 아님)
    out = {}
    for f in sorted(d.glob("*gpt*.md")):
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        m = BLOCK.search(text)
        if not m:
            continue
        fl = _fields(m.group(1))
        if fl.get("from") != "gpt" or not fl.get("targets"):
            continue
        body = text[m.end():]
        refs = [TARGET.match(t.strip()) for t in fl["targets"].split(",")]
        refs = [r for r in refs if r]
        for r in refs:
            v, why = _verdict(body, r.group(2), len(refs) == 1)
            if v in LABEL:
                out[f"{r.group(1)}#{r.group(2)}"] = {"verdict": LABEL[v], "sha": r.group(3), "reason": why, "report": f.name}
    return {"rows": out}


if __name__ == "__main__":
    print(json.dumps(load(), ensure_ascii=False, indent=1))
