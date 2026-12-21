"""A2 3차 보조 관문: 스냅샷 순위 합의 (docs/AUTONOMY_A2_ATTEMPT3.md 2-2·5절).

판정 코드(discover.DET_FILES) 밖의 읽기 전용 도구. 원장(agenda.jsonl)을 회차 시각까지 재생해
모의 소진을 뺀 '지금 열려 있고 고를 수 있는 후보 전부' 묶음(스냅샷)을 만들고, 정책 상위 3개와 사람 상위 3개를 비교한다.

사용 (ai-hq 폴더에서):
  python tools/a2_snapshot.py sheet  <inbox> --doc-commit SHA --inbox-commit SHA   # 사람용 표 (정책 선택 가림)
  python tools/a2_snapshot.py reveal <inbox> --doc-commit SHA --inbox-commit SHA   # 정책 상위 3개 공개
  python tools/a2_snapshot.py score  <inbox> --doc-commit SHA --inbox-commit SHA   # 보관함 agenda_labels.json 의 snapshot 라벨로 채점
쓰기 없음, 네트워크 없음, AI 호출 없음."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ))
sys.path.insert(0, str(HQ / "dashboard"))
from hq_core import agenda  # noqa: E402
import discover  # noqa: E402

MIN_K = 6        # 후보 수 하한 (k ≤ 5 는 무작위 기대 합의율 3/k ≥ 0.60 이라 구별력 없음)
SAMPLES = 12     # 표본 수
PASS_HITS = 27   # 36자리 중 겹친 자리 하한 (75%, 한쪽 95% 하한 0.604)
TOP = 3


def _h(*parts):
    return hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest()


def seed(doc_commit, inbox_commit):
    for s in (doc_commit, inbox_commit):
        if not isinstance(s, str) or len(s) < 7 or any(ch not in "0123456789abcdef" for ch in s):
            raise ValueError("커밋 SHA 는 16진수 7자 이상")
    return _h(doc_commit, inbox_commit)


def rounds(shadow, attempt, det_hash):
    """판정과 같은 방식으로 센 이번 시도 회차 (그림자·미실행·같은 해시, 시각순, 6시간 칸 중복 제거)."""
    good = [r for r in shadow if isinstance(r, dict) and r.get("attempt") == attempt and r.get("mode") == "shadow"
            and r.get("executed") is False and r.get("det_hash") == det_hash and isinstance(r.get("at"), str)]
    seen, out = set(), []
    for r in sorted(good, key=lambda r: r["at"]):
        k = agenda._slot(r["at"])
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def snapshots(ledger, recs):
    """회차마다 모의 소진 없이 재생한 묶음 → 같은 묶음은 첫 회차 하나만. [{round, at, ids, cands, policy}]."""
    out, seen = [], set()
    for r in recs:
        now = agenda.utc(r["at"])
        book = agenda.replay([d for d in ledger if d["at"] <= r["at"]], now)
        if book.errors:
            raise ValueError(f"{r['round']}: 원장 오류 {len(book.errors)}건")
        ids = tuple(sorted(c for c, v in book.state.items()
                           if v["state"] == "open" and agenda._eligible(book, c, set()) is None))
        if ids in seen:
            continue
        seen.add(ids)
        top, _ = agenda.select(book, now)
        cands = [{"id": c, "title": book.state[c]["cand"]["title"], "repo": book.state[c]["cand"]["repo"],
                  "open_days": round((now - agenda.utc(book.state[c]["open_since"])).total_seconds() / 86400, 1)}
                 for c in ids]
        out.append({"round": r["round"], "at": r["at"], "ids": ids, "cands": cands,
                    "policy": [x["id"] for x in top][:TOP]})
    return out


def sample(snaps, s):
    """자격(k ≥ MIN_K) 묶음 중 표본 12개. 넘으면 SHA-256(S:첫 회차 id) 작은 순."""
    ok = [x for x in snaps if len(x["ids"]) >= MIN_K]
    if len(ok) > SAMPLES:
        ok = sorted(ok, key=lambda x: _h(s, x["round"]))[:SAMPLES]
    return sorted(ok, key=lambda x: x["at"])


def sheet(chosen, s, reveal=False):
    rows = []
    for x in chosen:
        cands = sorted(x["cands"], key=lambda c: _h(s, c["id"]))  # 정책 순위와 무관한 순서
        row = {"round": x["round"], "k": len(cands), "cands": cands}
        if reveal:
            row["policy"] = x["policy"]
        rows.append(row)
    return rows


def score(chosen, labels, attempt):
    """labels = agenda_labels.json. snapshot = {회차: [사람 상위 3]}, snapshot_ref = 사용자 메시지 id."""
    if labels.get("attempt") != attempt:
        return {"result": "NOT_RUN", "reason": "라벨 시도 번호 다름"}
    ref = labels.get("snapshot_ref")
    if not isinstance(ref, str) or not ref.strip():
        return {"result": "NOT_RUN", "reason": "사용자 확인(ref) 없음"}
    if len(chosen) < SAMPLES:
        return {"result": "NOT_RUN", "reason": f"자격 묶음 {len(chosen)}개 < {SAMPLES}"}
    want = labels.get("snapshot") or {}
    hits, missing = 0, []
    for x in chosen:
        h = want.get(x["round"])
        if not isinstance(h, list) or len(h) != TOP or len(set(h)) != TOP or not set(h) <= set(x["ids"]):
            missing.append(x["round"])
            continue
        hits += len(set(h) & set(x["policy"][:TOP]))
    if missing:
        return {"result": "NOT_RUN", "reason": "라벨 없거나 틀린 표본", "rounds": missing}
    return {"result": "PASS" if hits >= PASS_HITS else "FAIL", "hits": hits, "slots": SAMPLES * TOP,
            "need": PASS_HITS, "distinct_candidates": len({c for x in chosen for c in x["ids"]})}


def load(inbox):
    inbox = Path(inbox)
    fz = discover.freeze()
    ledger = discover._read_jsonl(inbox / "agenda.jsonl")
    recs = rounds(discover._read_jsonl(inbox / "agenda_shadow.jsonl"), fz["attempt"], fz["det_hash"])
    lp = inbox / "agenda_labels.json"
    labels = json.loads(lp.read_text(encoding="utf-8")) if lp.exists() else {}
    return fz, ledger, recs, labels


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=("sheet", "reveal", "score"))
    p.add_argument("inbox")
    p.add_argument("--doc-commit", required=True)
    p.add_argument("--inbox-commit", required=True)
    a = p.parse_args(argv)
    s = seed(a.doc_commit, a.inbox_commit)
    fz, ledger, recs, labels = load(a.inbox)
    chosen = sample(snapshots(ledger, recs), s)
    head = {"attempt": fz["attempt"], "seed": s, "doc_commit": a.doc_commit, "inbox_commit": a.inbox_commit,
            "rounds": len(recs), "samples": len(chosen)}
    if a.cmd == "score":
        out = dict(head, **score(chosen, labels, fz["attempt"]))
    else:
        out = dict(head, sheet=sheet(chosen, s, reveal=a.cmd == "reveal"))
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
