"""재난 복구 백업 — 저장소마다 git bundle(--all) → sha256 → age 암호화 → manifest.

비밀값은 다루지 않는다 (번들 = git 이력뿐. Actions 시크릿·환경·PR 댓글은 git 밖이라 안 들어감 → 설계 문서 3절).
표준 라이브러리 + git + age 만 쓴다 (Windows 의 Git Bash·PowerShell 에서도 같은 명령).

  python dr_backup.py --repos repos.txt --cache MIRRORS --out OUT --recipient age1...   [--no-fetch]
    repos.txt : 한 줄에 저장소 이름 하나 (owner 는 --owner). 실제 목록 파일은 공개 저장소에 두지 않는다 (repos.sample.txt 참고)
    MIRRORS   : git clone --mirror 사본을 두는 곳 (다음 회차엔 fetch 만 → 빠름)
    OUT       : <이름>.bundle.age 와 manifest.json 을 쓰는 곳 (평문 번들은 여기 한 번도 안 씀 — USB 를 바로 OUT 으로 써도 됨)
    --recipient: age 공개키 (비밀키는 이 기계에 두지 않는 것이 원칙 → 오프라인 매체에만)

끝에 manifest 의 sha256 을 출력한다. 그 값은 백업과 다른 곳(보관함 decisions 또는 사용자 메모)에 적는다:
복원할 때 manifest 가 바꿔치기되지 않았는지 확인하는 유일한 기준이다.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

VERSION = "dr-backup/1"


def ledger_head(gitdir, path):
    """백업하는 시점 main 의 원장 파일(path) → {"lines": N, "head_hash": 마지막 줄 hash}. 못 읽으면 None (백업은 계속).
    복구 때 기준점(ledger.py anchor --init-n/--init-hash)을 manifest 에서 옮겨 적는다. 저장소 이름·파일 경로는 실행 인자로만 받는다."""
    try:
        txt = sh(["git", "--git-dir", str(gitdir), "show", f"refs/heads/main:{path}"])
        rows = [l for l in txt.splitlines() if l.strip()]
        return {"lines": len(rows), "head_hash": json.loads(rows[-1])["hash"]} if rows else {"lines": 0, "head_hash": None}
    except (subprocess.CalledProcessError, ValueError, KeyError, TypeError):
        return None


def sh(args, **kw):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kw).stdout


def sha256_file(p, buf=1 << 20):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(buf)
            if not b:
                return h.hexdigest()
            h.update(b)


def refs_of(gitdir):
    """{ref: sha} — 브랜치·태그만 (refs/pull/* 는 GitHub 가 만드는 읽기 전용 사본이라 복원 대상 아님, 그래도 번들엔 들어감)."""
    out = sh(["git", "--git-dir", str(gitdir), "for-each-ref", "--format=%(refname) %(objectname)"])
    return {r: s for r, s in (l.split() for l in out.splitlines()) if r.startswith(("refs/heads/", "refs/tags/"))}


def refs_digest(refs):
    return hashlib.sha256("\n".join(f"{k} {v}" for k, v in sorted(refs.items())).encode()).hexdigest()


def mirror(owner, name, cache, fetch):
    d = cache / f"{name}.git"
    if not d.exists():
        if not fetch:
            raise SystemExit(f"{d} 없음 (--no-fetch)")
        sh(["git", "clone", "--quiet", "--mirror", f"https://github.com/{owner}/{name}.git", str(d)])
    elif fetch:
        sh(["git", "--git-dir", str(d), "remote", "update", "--prune"])
    return d


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--repos", required=True)
    ap.add_argument("--owner", required=True, help="저장소 소유자(GitHub 계정/조직) 이름")
    ap.add_argument("--ledger-repo", default=None, help="승인 원장이 있는 저장소 이름(--repos 목록 안). 주면 manifest 에 원장 줄 수·hash 를 적음")
    ap.add_argument("--ledger-path", default=None, help="그 저장소 안의 원장 파일 경로")
    ap.add_argument("--cache", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--recipient", required=True, help="age 공개키 age1…")
    ap.add_argument("--no-fetch", action="store_true")
    a = ap.parse_args(argv)
    if bool(a.ledger_repo) != bool(a.ledger_path):
        raise SystemExit("--ledger-repo 와 --ledger-path 는 같이 준다")
    if not a.recipient.startswith("age1"):
        raise SystemExit("--recipient 는 age 공개키(age1…)만. 비밀번호 방식은 쓰지 않음")
    cache, out = Path(a.cache), Path(a.out)
    cache.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    names = [l.strip() for l in Path(a.repos).read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    man = {"version": VERSION, "owner": a.owner, "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "recipient": a.recipient, "repos": {}}
    t0 = time.time()
    for n in names:
        t = time.time()
        g = mirror(a.owner, n, cache, not a.no_fetch)
        refs = refs_of(g)
        plain = cache / f".{n}.bundle"  # 평문은 캐시(이미 평문 사본이 있는 PC 디스크)에만 잠깐: USB 에는 암호문만 닿게
        enc = out / f"{n}.bundle.age"
        try:
            sh(["git", "--git-dir", str(g), "bundle", "create", "--quiet", str(plain), "--all"])
            sh(["git", "--git-dir", str(g), "bundle", "verify", "--quiet", str(plain)])
            psha, psize = sha256_file(plain), plain.stat().st_size
            sh(["age", "-r", a.recipient, "-o", str(enc), str(plain)])
        finally:
            if plain.exists():
                plain.unlink()  # 평문은 남기지 않음
        man["repos"][n] = {"bundle_sha256": psha, "bundle_bytes": psize, "enc_sha256": sha256_file(enc),
                           "enc_bytes": enc.stat().st_size, "refs": refs, "refs_sha256": refs_digest(refs),
                           "seconds": round(time.time() - t, 2)}
        if a.ledger_repo and n == a.ledger_repo:
            man["ledger"] = {"repo": n, "path": a.ledger_path, **(ledger_head(g, a.ledger_path) or {"lines": None, "head_hash": None})}
        print(f"{n}: refs {len(refs)} · {psize/1e6:.1f}MB · {man['repos'][n]['seconds']}s", file=sys.stderr)
    man["seconds_total"] = round(time.time() - t0, 2)
    mp = out / "manifest.json"
    mp.write_text(json.dumps(man, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"manifest_sha256": sha256_file(mp), "repos": len(names), "seconds": man["seconds_total"],
                      "enc_bytes": sum(r["enc_bytes"] for r in man["repos"].values())}))


if __name__ == "__main__":
    main()
