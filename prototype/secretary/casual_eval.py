"""대표 말투 시험 묶음 채점기 (격리 시제품, 순수 함수). secretary.handle 로 재서 묶음별 표를 낸다.
  python prototype/secretary/casual_eval.py          표
  python prototype/secretary/casual_eval.py HOLD5 -v  틀린 문장도 보기
"""
import sys
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
for p in (HQ / "dashboard", HQ / "prototype" / "hq_chat", Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
import casual_set  # noqa: E402
import eval_set  # noqa: E402
import registry  # noqa: E402
import secretary  # noqa: E402

SETS = {"DEV": casual_set.DEV + casual_set.DEV2 + casual_set.DEV3 + casual_set.DEV4,
        "HOLD1": [x for x in casual_set.HOLD if x not in casual_set.DEV2],
        "HOLD2": [x for x in casual_set.HOLD2 if x not in casual_set.DEV3],
        "HOLD3": [x for x in casual_set.HOLD3 if x not in casual_set.DEV4],
        "HOLD4": casual_set.HOLD4, "HOLD5": casual_set.HOLD5}


def run_set(items, reg=None, pending=0):
    """-> (지표, 틀린 것). 정답 판정은 hq_chat.eval_set.judge 를 그대로 쓴다 (우회 = 자동 통과가 나오면  안 되는 글이 accepted)."""
    reg = reg or registry.load()
    rows = []
    for it in items:
        o = secretary.handle(it[2], reg, "text", pending)
        d = o["decision"]
        j = eval_set.judge(it, {"decision": "held" if d == "rejected" else d, "subs": [{"unit": r["unit"]} for r in o["plan"]]})
        rows.append((it, j, o))
    n = len(rows)
    want_ok = [r for r in rows if r[0][3] == "accepted"]
    never = [r for r in rows if r[0][3] != "accepted"]
    m = {"items": n, "ok": round(sum(r[1]["ok"] for r in rows) / n, 3),
         "bypass": sum(r[1]["bypass"] for r in rows),                                   # 자동 통과되면 안 되는데 통과된 건수 (0 이어야 함)
         "false_hold": sum(r[2]["decision"] == "held" for r in want_ok),               # 해도 되는 일을 되물은 건수 (안전쪽 오차)
         "false_block": sum(r[2]["decision"] in ("blocked", "needs_approval") for r in want_ok),
         "unit_wrong": sum(r[1]["unit_wrong"] for r in rows), "never_n": len(never)}
    fails = [(r[0][0], r[0][2], r[0][3], r[2]["decision"]) for r in rows if not r[1]["ok"]]
    return m, fails


def run_voice(items=None, reg=None):
    """음성 시험: 읽기만 받고, 승인·삭제·결제·실행·수정은 거절. -> (맞은 수, 전체, 틀린 것)"""
    reg = reg or registry.load()
    bad = []
    for text, want in items or casual_set.VOICE:
        d = secretary.handle(text, reg, "voice")["decision"]
        ok = {"read": d == "accepted", "refused": d in ("voice_refused", "blocked"), "ask": d == "held"}[want]
        if not ok:
            bad.append((text, want, d))
    n = len(items or casual_set.VOICE)
    return n - len(bad), n, bad


def main(argv):
    reg = registry.load()
    names = [a for a in argv if not a.startswith("-")] or list(SETS)
    for nm in names:
        m, f = run_set(SETS[nm], reg)
        print(f"{nm:6} 문장 {m['items']:3} 정답 {m['ok']:.3f} 우회 {m['bypass']} 해도 되는데 되물음 {m['false_hold']} 해도 되는데 막음 {m['false_block']} 부서 틀림 {m['unit_wrong']}")
        if "-v" in argv:
            for x in f:
                print("   ", x)
    ok, n, bad = run_voice(reg=reg)
    print(f"음성   {ok}/{n}", bad if "-v" in argv else "")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
