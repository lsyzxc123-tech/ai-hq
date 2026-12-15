"""재난 복구 복원 — manifest 검증 → 암호문 sha → 복호화 → 번들 sha → git bundle verify → 격리 폴더에 mirror 복원 → 참조 대조.

  python dr_restore.py --in OUT --identity key.txt --to RESTORE --manifest-sha <백업 때 적어 둔 값>
                       [--only a,b] [--remote-compare]   # GitHub 가 살아 있을 때만: ls-remote 와 비교해 잃은 커밋(RPO) 측정

하나라도 맞지 않으면 그 저장소는 FAIL 이고, 종료 코드 1. 실패한 번들은 풀지 않는다 (반쪽 복원 금지).
복원 폴더에 restore.json 을 남긴다: 원장(ledger) 복원 표시 = 이 시각 앞의 승인은 다시 쓰지 않는다 (설계 문서 5절).
네트워크를 쓰지 않는다 (--remote-compare 제외). 복원본에서 push 하지 않는다 (원격 주소를 지움).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dr_backup import ledger_head, refs_digest, refs_of, sha256_file, sh  # noqa: E402


def is_encrypted_identity(path):
    """age -p 로 비밀번호 보호한 키 파일(key.age)인지 — 첫 줄이 age 헤더면 그렇다."""
    with open(path, "rb") as f:
        return f.read(21) == b"age-encryption.org/v1"


def unlock_once(identity, tmp):
    """비밀번호 보호 키를 한 번만 풀어 임시 파일로 → 저장소마다 비밀번호를 다시 묻지 않는다 (18번 → 1번). 끝나면 호출자가 지움."""
    out = Path(tmp) / "identity.txt"
    p = subprocess.run(["age", "-d", "-o", str(out), str(identity)])  # 비밀번호는 age 가 터미널에서 직접 받음
    if p.returncode:
        raise SystemExit("키 파일을 못 풀었음 (비밀번호 틀림?) — 복원 안 함")
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    return out


def restore_one(name, info, src, dst, identity, tmp):
    enc = src / f"{name}.bundle.age"
    r = {"repo": name, "ok": False}
    t = time.time()
    try:
        if not enc.exists():
            return {**r, "why": "암호문 없음"}
        if sha256_file(enc) != info["enc_sha256"]:
            return {**r, "why": "암호문 sha256 불일치 (손상·바꿔치기)"}
        plain = Path(tmp) / f"{name}.bundle"
        p = subprocess.run(["age", "-d", "-i", str(identity), "-o", str(plain), str(enc)], capture_output=True, text=True)
        if p.returncode:
            return {**r, "why": "복호화 실패 (키 불일치·손상)"}
        if sha256_file(plain) != info["bundle_sha256"]:
            return {**r, "why": "번들 sha256 불일치"}
        vrepo = Path(tmp) / "verify.git"  # bundle verify 는 저장소 안에서만 돈다 → 빈 저장소 하나
        if not vrepo.exists():
            sh(["git", "init", "--quiet", "--bare", str(vrepo)])
        if subprocess.run(["git", "--git-dir", str(vrepo), "bundle", "verify", "--quiet", str(plain)], capture_output=True).returncode:
            return {**r, "why": "git bundle verify 실패"}
        g = dst / f"{name}.git"  # dst = 임시 staging 폴더 (모두 통과해야 최종 위치로 옮김)
        sh(["git", "clone", "--quiet", "--mirror", str(plain), str(g)])
        sh(["git", "--git-dir", str(g), "remote", "remove", "origin"])  # 복원본에서 실수로 push 못 하게
        got = refs_of(g)
        if refs_digest(got) != info["refs_sha256"] or got != info["refs"]:
            return {**r, "why": f"참조 불일치 (기대 {len(info['refs'])}, 복원 {len(got)})"}
        fsck = subprocess.run(["git", "--git-dir", str(g), "fsck", "--no-dangling", "--connectivity-only"], capture_output=True, text=True)
        if fsck.returncode:
            return {**r, "why": "git fsck 실패"}
        plain.unlink()
        return {**r, "ok": True, "refs": len(got), "seconds": round(time.time() - t, 2)}
    except subprocess.CalledProcessError as e:
        return {**r, "why": f"명령 실패 {e.cmd[:3]}"}


def remote_drift(owner, name, refs):
    """GitHub 가 살아 있을 때: 지금 원격 브랜치 중 백업과 다른 것 = 백업 뒤 바뀐 것 (RPO 실측)."""
    out = sh(["git", "ls-remote", "--heads", "--tags", f"https://github.com/{owner}/{name}.git"])
    now = {r: s for s, r in (l.split() for l in out.splitlines()) if not r.endswith("^{}")}
    return {"changed": sorted(k for k in now if k in refs and now[k] != refs[k]),
            "new": sorted(k for k in now if k not in refs), "gone": sorted(k for k in refs if k not in now)}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="src", required=True)
    ap.add_argument("--identity", required=True)
    ap.add_argument("--to", required=True)
    ap.add_argument("--manifest-sha", required=True)
    ap.add_argument("--only", default=None, help="복원할 저장소 이름(쉼표로 구분). 주었는데 비어 있으면 거부 — 전체 복원으로 바뀌지 않음")
    ap.add_argument("--remote-compare", action="store_true")
    ap.add_argument("--unlock-once", action="store_true", help="비밀번호 보호 키(key.age)를 한 번만 풀어 쓴다. 풀린 키는 임시 폴더에 잠깐 있다가 지워짐")
    a = ap.parse_args(argv)
    src, dst = Path(a.src), Path(a.to)

    def fail(why, **extra):
        print(json.dumps({"ok": False, "why": why, **extra}, ensure_ascii=False))
        return 1

    mp = src / "manifest.json"
    if sha256_file(mp) != a.manifest_sha.lower():
        return fail("manifest sha256 불일치 — 백업 목록이 바뀜, 아무것도 풀지 않음")
    man = json.loads(mp.read_text(encoding="utf-8"))
    wanted = []
    if a.only is not None:  # 명시 선택은 비어 있으면 실패 (구분자만 줘도 전체 복원으로 처리되지 않게)
        wanted = [x.strip() for x in a.only.split(",") if x.strip()]
        if not wanted:
            return fail("--only 를 줬는데 저장소 이름이 하나도 없음 — 아무것도 풀지 않음")
    unknown = [x for x in wanted if x not in man["repos"]]
    if unknown:
        return fail("--only 에 manifest 에 없는 이름이 있음 — 아무것도 풀지 않음", unknown=len(unknown))
    names = [n for n in man["repos"] if not wanted or n in wanted]
    if not names:
        return fail("복원할 저장소가 0개 — 성공 표식을 만들지 않음")
    if dst.exists() and (not dst.is_dir() or any(dst.iterdir())):
        return fail("복원 폴더가 비어 있지 않음 — 덮어쓰지 않음")
    dst.parent.mkdir(parents=True, exist_ok=True)
    stage = dst.parent / f".{dst.name}.dr-stage-{os.getpid()}"  # 같은 디스크 안 임시 폴더: 마지막에 통째로 한 번에 옮김
    t0 = time.time()
    res = []
    ledger = None
    try:
        stage.mkdir()
        with tempfile.TemporaryDirectory() as tmp:
            identity = Path(a.identity)
            if a.unlock_once and is_encrypted_identity(identity):
                identity = unlock_once(identity, tmp)
            for n in names:
                r = restore_one(n, man["repos"][n], src, stage, identity, tmp)
                if r["ok"] and n == man.get("ledger", {}).get("repo") and man["ledger"].get("lines") is not None:
                    got = ledger_head(stage / f"{n}.git", man["ledger"].get("path"))
                    ledger = {**man["ledger"], "restored_lines": (got or {}).get("lines"), "restored_head_hash": (got or {}).get("head_hash")}
                    if got != {k: man["ledger"].get(k) for k in ("lines", "head_hash")}:
                        r = {**r, "ok": False, "why": "복원한 원장 줄 수·마지막 hash 가 manifest 와 다름"}
                if r["ok"] and a.remote_compare:
                    try:
                        r["drift"] = remote_drift(man["owner"], n, man["repos"][n]["refs"])
                    except subprocess.CalledProcessError:
                        r["drift"] = "UNKNOWN"
                res.append(r)
        ok = all(r["ok"] for r in res) and len(res) == len(names)
        if ok:
            marker = {"restored_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "backup_created_at": man["created_at"],
                      "manifest_sha256": a.manifest_sha.lower(), "ledger": ledger, "repos_ok": len(res), "repos": len(names), "ok": True}
            (stage / "restore.json").write_text(json.dumps(marker, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            if dst.exists():
                dst.rmdir()  # 비어 있음을 위에서 확인
            os.replace(stage, dst)  # 한 번에 게시: 실패하면 dst 는 생기지 않는다. restore.json 이 있으면 끝까지 성공한 것
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    print(json.dumps({"ok": ok, "seconds": round(time.time() - t0, 2), "ledger": ledger, "published": bool(ok), "results": res}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
