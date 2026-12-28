"""C3 그림자 실행기의 '원장·큐·저장 개수 대조'를 서버에서 **읽기만** 해서 미리 보는 점검 (Claude, 2026-12-29).

실행기 open() 이 시작할 때 하는 대조(#491)가 운영 상태에서 거짓으로 멈추지 않는지(또는 놓치지 않는지) 보려는 용도다.
쓰기 0: 원장·저장·머리는 읽기만, 큐 DB 는 임시 폴더로 복사해 거기서 읽는다(운영 폴더에 -shm·-wal 도 안 만듦). 어떤 운영 파일도 만들거나 고치지 않는다.
실행기를 멈추지도, 풀지도 않는다. 실행 중인 서버에서도 돌려도 되고(읽는 순간의 값, 작업 한가운데면 한 줄 어긋날 수 있어
'WOULD_HALT' 가 나오면 15초 뒤 한 번 더) 멈춘 서버에서도 된다.

사용: sudo -u hq-c3-run python3 -I <파일 경로> --repo <ai-hq 작업 트리> [--root /] [--json]
종료 코드: 0 = OK(실행기가 열어도 개수 때문에 멈추지 않음) / 1 = WOULD_HALT(개수가 어긋남, 이 도구로 못 고침) / 2 = UNKNOWN(읽지 못함)
이 도구가 보지 않는 것(실행기가 시작 때 따로 함): 큐 감사 사슬, 저장 서명·머리 해시, 승인·정책, 시계 가드 상세.
"""
import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True      # 서버 저장소 폴더에 __pycache__ 도 만들지 않음(쓰기 0)
# 서버에서 저장소 작업 트리를 더럽히지 않으려고 이 파일을 저장소 밖에 두고 돌릴 수 있다: --repo <ai-hq 작업 트리>
_repo = next((sys.argv[i + 1] for i, x in enumerate(sys.argv[:-1]) if x == "--repo"), None)
ROOT = Path(_repo).resolve() if _repo else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "tools"))

import c3_facts  # noqa: E402
import ledger  # noqa: E402

POLICY_MAX_JOBS = 9000          # registry/c3_shadow.json max_jobs (읽어서 덮어씀)


def judge(done, started, ended, opened, store_lines, heads):
    """실행기 open() 과 같은 식: done <= started <= ended + opened, 저장 줄 수 == done, (머리 수 == 저장 줄 수)."""
    why = []
    if not done <= started:
        why.append("완료 %d 건이 큐에서 시작된 작업 %d 건보다 많음(큐가 과거로 되돌려졌을 수 있음)" % (done, started))
    if not started <= ended + opened:
        why.append("큐에서 시작된 작업 %d 건이 원장의 끝난 시도 %d + 열린 시도 %d 보다 많음(원장이 과거로 되돌려졌을 수 있음)"
                   % (started, ended, opened))
    for n, c in store_lines.items():
        if c != done:
            why.append("%s 저장 %d줄 ≠ 완료 %d건" % (n, c, done))
        if heads.get(n) is not None and heads[n] != c:
            why.append("%s 머리 %s ≠ 저장 %d줄" % (n, heads[n], c))
    return why


def _copy_stable(path, tmp):
    """운영 폴더에는 아무것도 쓰지 않으려고 큐 DB(+-wal)를 임시 폴더(0700)로 복사해 거기서 읽는다.
    WAL 은 읽는 쪽도 -shm(읽기 표시)을 갱신하고, 닫힌 DB 를 mode=ro 로 열면 빈 -wal/-shm 을 만들기 때문.
    복사 도중 실행기가 쓰면(크기·시각이 바뀌면) 최대 3번 다시 복사하고, 그래도 안 맞으면 읽지 않는다(UNKNOWN)."""
    import shutil
    src = [Path(path), Path(str(path) + "-wal")]
    for _ in range(3):
        def sig():
            return [(p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None for p in src]
        before = sig()
        for p in src:
            if p.exists():
                shutil.copyfile(str(p), str(Path(tmp) / p.name))
        if sig() == before:
            return Path(tmp) / Path(path).name
    raise sqlite3.OperationalError("복사하는 동안 큐 파일이 계속 바뀜(실행기가 쓰는 중) — 잠시 뒤 다시")


def _ro(path):
    c = sqlite3.connect(str(path))
    c.execute("PRAGMA query_only=ON")
    c.row_factory = sqlite3.Row
    return c


def collect(root="/"):
    r = Path(root)
    qdir, led = r / c3_facts.QUEUE_DIR, r / c3_facts.LEDGER
    stores = {n: r / c3_facts.BASE / "stores" / (n + ".jsonl") for n in c3_facts.STORES}
    heads_dir = r / c3_facts.HEADS
    out = {"root": str(r), "unreadable": []}
    # 원장
    rows = ledger.read(led) if led.exists() else []
    ok, nrows, _, bad = ledger.verify(led) if led.exists() else (True, 0, None, 0)
    runs = [x for x in rows if x.get("kind") == "실행"]
    done = sum(1 for x in runs if x.get("state") == "COMPLETED")
    ended_keys = {(x.get("task"), x.get("attempt")) for x in runs if x.get("state") in ("COMPLETED", "FAILED")}
    ended = len(ended_keys)
    from c3_runner import ShadowLedger   # 열린 시도 정의를 실행기와 똑같이(실행기 코드는 가져다 쓰기만, 실행 안 함)
    open_list = ShadowLedger.open_attempts(rows)
    out["ledger"] = {"chain_ok": bool(ok), "rows": nrows, "bad_row": bad, "completed": done, "ended": ended,
                     "open": len(open_list), "open_attempts": [{"task": x.get("task"), "attempt": x.get("attempt")} for x in open_list]}
    # 큐
    started = None
    q = next(iter(sorted(qdir.glob("*.sqlite3"))), None) if qdir.exists() else None
    out["queue"] = {"db": q.name if q else None}
    if q is None:
        out["unreadable"].append("큐 DB 없음")
    else:
        try:
            tmp = tempfile.TemporaryDirectory(prefix="c3cc-")
            c = None
            try:
                c = _ro(_copy_stable(q, tmp.name))
                by = {x[0]: x[1] for x in c.execute("SELECT state, count(*) FROM jobs GROUP BY state")}
                started = c.execute("SELECT count(*) FROM jobs WHERE state NOT IN ('queued','authorized')").fetchone()[0]
                ops = {x[0]: x[1] for x in c.execute("SELECT op, count(*) FROM audit GROUP BY op")}
                halted = c.execute("SELECT halted FROM clock_guard WHERE id=1").fetchone()
                out["queue"].update({"jobs_by_state": by, "started": started, "orphan_pre_start": by.get("queued", 0) + by.get("authorized", 0),
                                     "audit_ops": ops, "clock_halted": (halted[0] if halted else None)})
            finally:
                if c is not None:
                    c.close()
                tmp.cleanup()
        except (sqlite3.Error, OSError) as e:
            out["unreadable"].append("큐 DB 읽기 실패: %s" % e)
    # 저장·머리
    lines, heads = {}, {}
    for n, f in stores.items():
        try:
            lines[n] = len(f.read_text(encoding="utf-8").splitlines()) if f.exists() else 0
        except OSError as e:
            out["unreadable"].append("%s 저장 읽기 실패: %s" % (n, e))
            continue
        hp = heads_dir / (n + ".head")
        try:
            heads[n] = json.loads(hp.read_text(encoding="utf-8"))[0] if hp.exists() else 0
        except (OSError, ValueError, TypeError, IndexError):
            heads[n] = None
            out["unreadable"].append("%s 머리 읽기 실패" % n)
    out["stores"] = {"lines": lines, "heads": heads}
    out["anchor_present"] = (heads_dir / "queue.anchor").exists()
    # 정책 상한
    try:
        mx = json.loads((ROOT / "registry" / "c3_shadow.json").read_text(encoding="utf-8")).get("max_jobs", POLICY_MAX_JOBS)
    except (OSError, ValueError):
        mx = POLICY_MAX_JOBS
    out["limit"] = {"max_jobs": mx, "completed": done, "headroom": mx - done}
    # 판정
    if out["unreadable"] or started is None or len(lines) != len(stores):
        out["verdict"], out["why"] = "UNKNOWN", out["unreadable"] or ["일부를 읽지 못함"]
    else:
        why = judge(done, started, ended, len(open_list), lines, heads)
        if not ok:
            why.append("원장 사슬이 %d번째 줄에서 깨짐" % bad)
        out["margins"] = {"started_minus_done": started - done, "ended_plus_open_minus_started": ended + len(open_list) - started}
        out["verdict"], out["why"] = ("OK", []) if not why else ("WOULD_HALT", why)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="c3_count_check")
    ap.add_argument("--root", default="/")
    ap.add_argument("--repo", help="ai-hq 작업 트리(기본: 이 파일이 있는 저장소)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    o = collect(a.root)
    if a.json:
        print(json.dumps(o, ensure_ascii=False, indent=1, sort_keys=True))
    else:
        L, Q, S = o["ledger"], o["queue"], o["stores"]
        print("판정: %s" % o["verdict"])
        for w in o["why"]:
            print("  - %s" % w)
        print("원장: 완료 %d · 끝난 시도 %d · 열린 시도 %d · 줄 %d · 사슬 %s" % (L["completed"], L["ended"], L["open"], L["rows"], "정상" if L["chain_ok"] else "깨짐"))
        for x in L["open_attempts"]:
            print("  열린 시도: 작업 %s 시도 %s (사람이 settle 로 닫기 전엔 새 작업 안 함)" % (x["task"], x["attempt"]))
        print("큐: 시작된 작업 %s · 상태별 %s · 시작 전 고아 %s · 시계 정지 %s" % (Q.get("started"), Q.get("jobs_by_state"), Q.get("orphan_pre_start"), Q.get("clock_halted")))
        print("저장 줄: %s · 머리: %s · anchor %s" % (S["lines"], S["heads"], "있음" if o["anchor_present"] else "없음"))
        print("정책 상한: 완료 %d / %d (여유 %d)" % (o["limit"]["completed"], o["limit"]["max_jobs"], o["limit"]["headroom"]))
        if "margins" in o:
            print("경계 여유: 시작-완료=%d (0 이상이어야) · 끝난+열린-시작=%d (0 이상이어야)" % (o["margins"]["started_minus_done"], o["margins"]["ended_plus_open_minus_started"]))
        print("이 점검은 쓰기 0. 큐 감사 사슬·저장 서명·승인은 실행기가 시작 때 따로 확인함.")
    return {"OK": 0, "WOULD_HALT": 1, "UNKNOWN": 2}[o["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
