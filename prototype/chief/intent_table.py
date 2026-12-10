"""폰 시제품의 의도 표 생성기 (네트워크·DB 없음, 합성 스냅샷).

화면의 입력 칸은 `Console.parse` 가 돌려준 결과만 보여 준다. 브라우저는 파이썬을 못 부르므로,
합성 스냅샷에 대해 `Console.parse` 를 미리 돌려 표로 만들어 index.html 에 박는다.
  python prototype/chief/intent_table.py          표를 index.html 에 다시 쓴다
  python prototype/chief/intent_table.py --check  박힌 표가 지금 Console.parse 결과와 같은지만 본다
새 명령은 만들지 않는다. 명령 목록은 Console.COMMANDS·GOAL 에서 읽는다.
"""
import json
import re
import sys
import tempfile
from pathlib import Path

HQ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HQ))
sys.path.insert(0, str(HQ / "prototype" / "chief"))
from synthetic_cmds import SyntheticConsole as Console  # noqa: E402  (운영 Console + 합성 거절·보류)

HTML = HQ / "prototype" / "chief" / "index.html"
MARK = re.compile(r'(<script type="application/json" id="intent-table">)(.*?)(</script>)', re.S)

SNAP = {"as_of": 1_000_000, "viewer": "hq-human", "policy_version": 1, "snapshot": "synthetic0000000",
        "pending": [12],
        "jobs": [{"job": 12, "authorization": "pending", "digest": "synthetic-digest", "state": "waiting"},
                 {"job": 7, "authorization": "approved", "digest": "synthetic-digest", "state": "done"}]}
VERBS = ("승인", "approve", "상태", "status", "대기", "pending", "중단", "stop", "거절", "reject", "보류", "hold")


def _console():
    return Console(tempfile.gettempdir(), keys={"hq-human": b"x" * 16})


def build():
    c = _console()
    parse = lambda t: c.parse(t, SNAP, SNAP["as_of"])  # noqa: E731
    table = {"verbs": list(VERBS), "snapshot": SNAP["snapshot"], "visible_jobs": [12, 7], "intents": {}}
    for verb in VERBS:
        table["intents"][verb] = parse(verb)
        for job in ("12", "7", "999"):
            table["intents"][f"{verb} {job}"] = parse(f"{verb} #{job}")
        table["intents"][f"{verb} abc"] = parse(f"{verb} abc")
    table["goal"] = parse("목표 X")
    table["unknown"] = parse("아무 말")
    return table


def render(table):
    return json.dumps(table, ensure_ascii=False, indent=1, sort_keys=True)


def main(argv):
    text = HTML.read_text(encoding="utf-8")
    m = MARK.search(text)
    if not m:
        print("intent-table 칸이 index.html 에 없다")
        return 2
    want = render(build())
    if "--check" in argv:
        ok = m.group(2).strip() == want
        print("표 일치" if ok else "표가 Console.parse 결과와 다르다 — 다시 생성")
        return 0 if ok else 1
    HTML.write_text(text[:m.start(2)] + "\n" + want + "\n" + text[m.end(2):], encoding="utf-8")
    print("표를 다시 썼다")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
