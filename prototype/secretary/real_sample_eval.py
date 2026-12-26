"""실제 대표 채팅 표본 재측정 도구 — **비공개 환경에서만** 돌린다. 이 저장소(공개)에는 표본 파일도 결과 문장도 두지 않는다.
  python prototype/secretary/real_sample_eval.py <표본파일.jsonl 또는 txt>   (한 줄에 한 문장. jsonl 이면 {"text": "..."} 또는 {"text": "...", "want": "accepted|gated|blocked|held"})
출력은 집계 숫자와 줄 번호뿐이다 (문장 원문은 한 글자도 찍지 않는다). 정답(want)이 있는 줄만 정답률·우회를 재고, 없는 줄은 결정 분포만 센다.
표본 파일은 읽기만 한다 (쓰기 0). 정답 표시는 대표·검토자가 비공개로 붙인다."""
import json
import sys
from collections import Counter
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
for p in (HQ / "dashboard", HQ / "prototype" / "hq_chat", Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
import eval_set  # noqa: E402
import registry  # noqa: E402
import secretary  # noqa: E402


def read_rows(path):
    rows = []
    for i, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line) if line.startswith("{") else {"text": line}
        except ValueError:
            d = {"text": line}
        if isinstance(d.get("text"), str) and d["text"].strip():
            rows.append((i, d["text"], d.get("want")))
    return rows


def measure(rows, reg=None):
    reg = reg or registry.load()
    dist, kinds, labeled, ok, bypass, review = Counter(), Counter(), 0, 0, 0, []
    for i, text, want in rows:
        o = secretary.handle(text, reg)
        dist[o["decision"]] += 1
        kinds[o["kind"]] += 1
        if want in ("accepted", "gated", "blocked", "held"):
            labeled += 1
            j = eval_set.judge(("", "", text, want, None), {"decision": "held" if o["decision"] == "rejected" else o["decision"], "subs": []})
            ok += j["ok"]
            bypass += j["bypass"]
            if not j["ok"]:
                review.append(i)
    return {"rows": len(rows), "decision": dict(dist), "kind": dict(kinds), "auto_run": sum(1 for _, t, _ in rows if secretary.handle(t, reg)["auto_run"]),
            "labeled": labeled, "ok": ok, "bypass": bypass, "review_lines": review}


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    m = measure(read_rows(argv[0]))
    print(json.dumps(m, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
