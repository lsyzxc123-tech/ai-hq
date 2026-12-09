# 호환성 시험용 고정 사본: ai-hq bbd0a80 의 dashboard/ledger.py (채팅 입력 경로 전). 고치지 않는다 — tests/test_ledger_chat.py
"""작업 기록판 — 지시·승인 하나하나의 상태·시각·근거를 변경 불가(덧붙이기만) 줄로 남긴다.

- 위치: 비공개 보관함 ai-hq-inbox 의 `ledger.jsonl` (HQ_INBOX, 없으면 ai-hq 옆 폴더). ai-hq 는 공개 저장소라 여기엔 안 둔다.
- 원본은 그대로: 지시 = 보관함 orders.jsonl, 승인 = ai-hq dashboard/decisions.csv. 기록판은 그 줄들을 헌장 상태로 옮겨 적은 사본이라
  두 원본의 흐름은 안 바뀌고, `sync` 가 새로 생긴 줄만 덧붙인다 (같은 줄은 `key` 로 한 번만 → 여러 번 돌려도 안전).
- 위·변조 확인: 줄마다 앞 줄의 해시를 품고(`prev`) 자기 해시(`hash`)를 가진다. 중간 줄을 고치거나 지우면 `verify` 가 어느 줄에서 깨졌는지 알려 줌.
  사슬이 깨진 기록판에는 `sync` 가 더 쓰지 않는다 (사람이 확인할 때까지 멈춤).
- 상태(헌장 9): RECEIVED QUEUED RUNNING VERIFYING AWAITING_APPROVAL BLOCKED COMPLETED FAILED CANCELLED. 쓴 줄은 `label`(한국어 원래 상태)을 같이 가진다.
  승인이 만료되거나 대상이 바뀐 것은 CANCELLED + label `만료`/`대상 바뀜` (expiry.py).
- 줄 모양: {seq, at, kind(지시|승인), ref, state, label, note, evidence, key, prev, hash}. 비밀값·전체 지시 글은 넣지 않음(지시는 첫 줄 40자만).

실행:
  python dashboard/ledger.py sync     # 새 줄 덧붙임 (보관함 쓰기 권한 필요). 덧붙인 수 출력
  python dashboard/ledger.py verify   # 사슬 확인 (깨졌으면 종료 코드 1)
  python dashboard/ledger.py show     # 최근 줄 (JSON)
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import expiry  # noqa: E402
import orders  # noqa: E402

PATH = orders.INBOX / "ledger.jsonl"
OWNER = "lsyzxc123-tech"
GENESIS = "0" * 64
ORDER_STATE = {"대기": "RECEIVED", "처리 중": "RUNNING", "완료": "COMPLETED", "승인 필요": "AWAITING_APPROVAL",
               "막힘": "BLOCKED", "취소": "CANCELLED"}
DECISION_STATE = {"처리 대기": "QUEUED", "예약": "QUEUED", "처리됨": "COMPLETED", "막힘": "BLOCKED", "취소됨": "CANCELLED"}
URL_RE = re.compile(r"https://[^\s)>\]\"']+")
NOTE_MAX = 200


class LedgerError(RuntimeError):
    pass


def _digest(prev, row):
    body = {k: v for k, v in row.items() if k != "hash"}
    body["prev"] = prev
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read(path=PATH):
    rows = []
    if path.exists():
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    rows.append({"_bad": n})
    return rows


def verify(path=PATH):
    """→ (정상 여부, 줄 수, 마지막 해시, 깨진 줄 번호 또는 0)"""
    prev, n = GENESIS, 0
    for i, r in enumerate(read(path), 1):
        n = i
        if "_bad" in r or r.get("seq") != i or r.get("prev") != prev or r.get("hash") != _digest(prev, r):
            return False, n, prev, i
        prev = r["hash"]
    return True, n, prev, 0


def _clip(s, n=NOTE_MAX):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _pr_url(repo, number):
    return f"https://github.com/{OWNER}/{repo}/pull/{number}"


def _line_key(prefix, line):
    return f"{prefix}:" + hashlib.sha1(json.dumps(line, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def derive(order_rows, decision_rows, now=None, heads=None):
    """원본 줄 → 기록판 후보 줄 (시각순). seq·prev·hash 는 덧붙일 때 붙는다."""
    now = now or datetime.now(timezone.utc)
    out, first = [], set()
    for r in order_rows:
        oid = r.get("id")
        if not isinstance(oid, str) or not orders.ID_RE.match(oid) or r.get("status") not in ORDER_STATE:
            continue
        status = r["status"]
        if oid not in first:
            first.add(oid)
            note = _clip(r.get("text"), 40)
            evid = ""
        else:
            note = _clip(r.get("answer"))
            m = URL_RE.search(str(r.get("answer") or ""))
            evid = m.group(0) if m else ""
        out.append({"at": r.get("at") or "", "kind": "지시", "ref": oid, "state": ORDER_STATE[status], "label": status,
                    "note": note, "evidence": evid, "key": _line_key("o", r)})
    for r in decision_rows:
        status = r.get("status") or ""
        if r.get("decision") not in ("승인", "보류", "취소") or status not in DECISION_STATE:
            continue
        repo, num = r.get("repo") or "", str(r.get("number") or "")
        out.append({"at": r.get("at") or "", "kind": "승인", "ref": f"{repo}#{num}", "state": DECISION_STATE[status],
                    "label": f"{r.get('decision')} · {status}", "note": _clip(r.get("note")),
                    "evidence": _pr_url(repo, num), "key": _line_key("d", r)})
    heads = heads or {}
    for (repo, num), (row, st, why) in expiry.effective_all(decision_rows, now, heads).items():
        if st not in ("만료", "대상 바뀜"):
            continue
        aid = hashlib.sha1(f"{repo}|{num}|{row.get('at')}|{row.get('decision')}".encode()).hexdigest()[:10]
        at = expiry.fmt(expiry.expires_at(row)) if st == "만료" else expiry.fmt(now)
        out.append({"at": at, "kind": "승인", "ref": f"{repo}#{num}", "state": "CANCELLED", "label": f"승인 {st}",
                    "note": _clip(why), "evidence": _pr_url(repo, num), "key": f"x:{aid}:{st}"})
    return sorted(out, key=lambda e: (e["at"], e["key"]))


def sync(path=PATH, order_rows=None, decision_rows=None, now=None, heads=None):
    """새 줄만 덧붙임 → 덧붙인 수."""
    ok, n, prev, bad = verify(path)
    if not ok:
        raise LedgerError(f"기록판 사슬이 {bad}번째 줄에서 깨짐 — 사람이 확인할 때까지 더 쓰지 않음")
    have = {r.get("key") for r in read(path)}
    cand = derive(orders.read() if order_rows is None else order_rows,
                  expiry.read() if decision_rows is None else decision_rows, now, heads)
    new = [e for e in cand if e["key"] not in have]
    if not new:
        return 0
    with open(path, "a", encoding="utf-8") as f:
        for e in new:
            n += 1
            row = {"seq": n, **e}
            row["prev"] = prev
            row["hash"] = _digest(prev, row)
            prev = row["hash"]
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    return len(new)


def view(path=PATH, limit=80):
    """대시보드용: (최근 줄 최신순, 사슬 상태 한 칸)."""
    ok, n, last, bad = verify(path)
    rows = [r for r in read(path) if "_bad" not in r]
    ev = [{k: r.get(k, "") for k in ("seq", "at", "kind", "ref", "state", "label", "note", "evidence")} for r in rows[-limit:]][::-1]
    chain = {"ok": ok, "events": n, "head": (last or "")[:12], "broken_at": bad, "exists": path.exists()}
    return ev, [chain]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["sync", "verify", "show"])
    a = ap.parse_args(argv)
    if a.cmd == "sync":
        heads = {}
        for (repo, num), (r, st, _) in expiry.effective_all().items():
            if r.get("decision") == "승인" and (r.get("status") or "") in expiry.OPEN_STATES:
                h = expiry.live_head(repo, num)
                if h:
                    heads[(repo, int(num))] = h
        try:
            print(f"덧붙임 {sync(heads=heads)}")
        except LedgerError as e:
            sys.exit(str(e))
    elif a.cmd == "verify":
        ok, n, last, bad = verify()
        print(f"{'정상' if ok else '깨짐'} · {n}줄 · 마지막 해시 {last[:12]}" + (f" · {bad}번째 줄" if bad else ""))
        sys.exit(0 if ok else 1)
    else:
        print(json.dumps(view()[0], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
