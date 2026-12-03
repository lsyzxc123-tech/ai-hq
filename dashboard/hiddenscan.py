"""보이지 않는 글자·숨은 블록 점검 (외부 입력용).

사람 눈에는 안 보이지만 모델은 읽는 글자(제로폭·방향 제어·태그 문자)와 숨은 HTML 블록을 찾는다.
쓰는 곳: 지시 접수(orders.add)와 보고서 수집(dashboard/지시처리.md 5절). 외부 글은 지시가 아니라 데이터라는 원칙(헌장 7)을 코드로 받치는 장치.
아이디어 출처: github.com/affaan-m/ECC (MIT) 보안 안내서의 '숨은 유니코드·주석 페이로드' 대목. 코드는 직접 새로 썼다.

실행:
  python dashboard/hiddenscan.py FILE...     # 발견 있으면 종료 코드 1
"""
import re
import sys
from pathlib import Path

# (이름, 정규식)
RULES = [
    ("제로폭·결합 문자", re.compile("[​‌‍⁠﻿­]")),
    ("방향 제어 문자", re.compile("[‪-‮⁦-⁩‎‏]")),
    ("태그 문자(숨은 글자 인코딩)", re.compile("[\U000e0000-\U000e007f]")),
    ("HTML 주석", re.compile(r"<!--")),
    ("스크립트·data URL", re.compile(r"<script|data:text/html", re.I)),
    ("긴 base64 덩어리", re.compile(r"[A-Za-z0-9+/]{200,}={0,2}")),
]


def find(text):
    """[(이름, 줄 번호)] — 발견 없으면 빈 목록."""
    out = []
    for n, line in enumerate(str(text or "").splitlines() or [""], 1):
        for name, rx in RULES:
            if rx.search(line):
                out.append((name, n))
    return out


def invisible_only(text):
    """글자만 보는 좁은 검사 (짧은 지시문용: HTML·base64 모양은 허용)."""
    return [(n, i) for n, i in find(text) if n in {r[0] for r in RULES[:3]}]


def main(argv=None):
    files = (argv if argv is not None else sys.argv[1:])
    bad = 0
    for f in files:
        for name, n in find(Path(f).read_text(encoding="utf-8", errors="replace")):
            print(f"{f}:{n}: {name}")
            bad += 1
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
