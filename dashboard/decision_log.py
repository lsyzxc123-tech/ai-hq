"""결정 장부(보관함 decisions/*.jsonl) → 화면용 읽기 목록. 읽기만 한다. 승인·실행의 근거가 아니다(결정 기록일 뿐, 권한을 만들지 않음).

- 줄이 객체가 아니거나 id·at 이 없으면 건너뛰고 건수를 알린다(한 줄이 목록 전체를 죽이지 않음, 건너뛴 걸 없는 것처럼 숨기지 않음).
- 정정 줄(correction_of)은 옛 줄을 지우지 않고 '정정됨' 표시만 붙인다.
- 화면에는 요약 칸만 싣는다(id·시각·주제·결정·비용·실행 결과 한 줄). 범위·제외·조건·원문 출처는 싣지 않는다.

실행: python dashboard/decision_log.py   (보관함은 HQ_INBOX 또는 옆 폴더 ai-hq-inbox, JSON 출력)
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import orders  # noqa: E402

MAX_ROWS = 40
CLIP = {"subject": 90, "ruling": 120, "result": 90}


def _clip(v, n):
    s = " ".join(str(v if v is not None else "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _ids(v):
    """correction_of 는 None·빈 글·'None'·글 하나·목록 어느 쪽이든 올 수 있음 → id 목록."""
    items = v if isinstance(v, list) else [v]
    return [x.strip() for x in items if isinstance(x, str) and x.strip() and x.strip() != "None"]


def load(dirpath=None):
    d = Path(dirpath) if dirpath else orders.INBOX / "decisions"
    files = sorted(d.glob("*.jsonl")) if d.is_dir() else []
    if not files:
        return None  # 장부 없음 = 화면은 '미수집' (0건이라는 뜻 아님)
    rows, skipped = {}, 0
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            skipped += 1
            continue
        for ln in lines:
            if not ln.strip():
                continue
            try:
                r = json.loads(ln)
            except (ValueError, RecursionError):  # 깊게 중첩된 줄(RecursionError)도 그 줄만 건너뜀
                skipped += 1
                continue
            if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not isinstance(r.get("at"), str):
                skipped += 1
                continue
            rows[r["id"]] = r  # 같은 id 가 또 나오면 나중 줄(덧붙인 쪽)이 이김
    corrected_by = {}
    for r in rows.values():
        for old in _ids(r.get("correction_of")):
            corrected_by.setdefault(old, []).append(r["id"])
    out = [{"id": r["id"], "at": r["at"], "subject": _clip(r.get("subject"), CLIP["subject"]),
            "ruling": _clip(r.get("ruling"), CLIP["ruling"]), "cost_usd": _clip(r.get("cost_usd"), 12),
            "result": _clip(r.get("execution_result"), CLIP["result"]),
            "corrects": _ids(r.get("correction_of")), "corrected_by": sorted(corrected_by.get(r["id"], []))}
           for r in rows.values()]
    out.sort(key=lambda x: (x["at"], x["id"]), reverse=True)
    return {"rows": out[:MAX_ROWS], "total": len(out), "skipped": skipped, "latest_at": out[0]["at"] if out else ""}


if __name__ == "__main__":
    print(json.dumps(load(), ensure_ascii=False, indent=1))
