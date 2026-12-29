"""E4CHK 결과 서명 묶음 실행기 (대표 PC 에서 실행, 서버 접속·git·네트워크 없음).

묶음 폴더(tools·dashboard·registry + 이 파일 + MANIFEST.sha256)에서 돌린다. 하는 일:
 1) 묶음 무결성  2) 결과 5개 점검(sha256 고정값·PASS·도구·종류·커밋·비밀 모양 0)
 3) 서명 목록 표시 후 정확히 SIGN 입력  4) attest 5줄(번호 15~19, 환경 c2-oci-osaka)  5) 공개 키로 재검증  6) zip 한 개.
14번(그림자 SHADOW-C3-0)은 여기서 새로 서명하지 않는다. PC 에 이미 있는 14번 줄 파일을 --shadow-line 으로 주면 형식·서명을 검증해 장부 맨 앞에 넣는다.
개인 키는 읽기만 하고 복사·출력하지 않는다. 키가 묶음·출력 폴더 안이면 거부.
사용: python e4_sign.py --results <결과 폴더> --private <개인 키> --out <새 폴더> --ref <cmsg_…> --at <YYYY-MM-DD> [--shadow-line <파일>]
"""
import argparse, datetime, hashlib, json, os, re, subprocess, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV = "c2-oci-osaka"
COMMIT = "bc8ed26ba468cbfaea336046038b2dfa4bfa48ce"
SEQ0 = 15
SHADOW_SEQ = 14
# 파일 -> (종류, sha256). 서버에서 받은 뒤 PC 에서 해시를 맞춘 값(12-27 23:46 KST)
E4 = {
    "e-sidefx-e4.json": ("sidefx", "2cebbdd75afef4e29ee8ab61e61cf36a3d181e71cfa3f5a32dfd57cd74efb91e"),
    "e-single-e4.json": ("single", "17d10ea572e72d2469ffbbfb1b1eead9554025c81e1d8206fd9c930fdca3a0d1"),
    "e-sign-e4.json": ("sign", "a3124c88069b62382c27e74bbabf9fd49fb1dc08c3b99fd3489fa0eff2b173db"),
    "e-store-e4.json": ("store", "ccc86395748151b418625494b7a5a06ad4bc3095f7e6812f8f96d19bcba0c8c3"),
    "e-migrate-e4.json": ("migrate", "2cb7b0cc7461a1bdad9c0e8014e22050723380dda985a00f34a9558b4e5cf350"),
}
FACTS = ("facts-e4.json", "570314dfd2d9b239baa4e84ae98402388eb5167d6ca5076bff0cc475b1b28cc0")
SECRET = [re.compile(p) for p in (rb"-----BEGIN [A-Z ]*PRIVATE KEY-----", rb"(ghp_|gho_|ghs_|github_pat_)[A-Za-z0-9_]{20,}",
          rb"AKIA[0-9A-Z]{16}", rb"sk-ant-[A-Za-z0-9_-]{10,}", rb"xox[abp]-[A-Za-z0-9-]{10,}")]


def die(msg):
    print("중단:", msg); sys.exit(1)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def run(args):
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-I"] + args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       cwd=str(HERE), env=env)
    return r.returncode, r.stdout, r.stderr


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True); ap.add_argument("--private", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--ref", required=True); ap.add_argument("--at", required=True)
    ap.add_argument("--shadow-line", help="PC 에 이미 있는 14번 그림자 서명 줄 파일(선택)")
    ap.add_argument("--yes-for-test", action="store_true", help="시험용: 확인 입력 생략 (실제 서명에는 쓰지 않는다)")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"cmsg_[A-Za-z0-9]{8,64}", a.ref):
        die("--ref 는 cmsg_… 형식")
    try:
        at = datetime.date.fromisoformat(a.at)
    except ValueError:
        die("--at 은 YYYY-MM-DD")
    utc_today = datetime.datetime.now(datetime.timezone.utc).date()
    if at > utc_today:      # 게이트는 UTC 날짜로 '오늘'을 센다: 한국 날짜가 더 앞서는 새벽(KST 00~09시)에 쓰면 서명이 몇 시간 동안 아직 유효하지 않다고 읽힘
        die("--at %s 은 UTC 오늘(%s)보다 미래 — 게이트가 아직 유효하지 않다고 봄. --at %s (UTC 날짜)로 다시 실행" % (at, utc_today, utc_today))
    until = (at + datetime.timedelta(days=84)).isoformat()      # 최대 90일 안
    man = HERE / "MANIFEST.sha256"
    if not man.is_file():
        die("MANIFEST.sha256 없음 — 묶음이 아님")
    n = 0
    for line in man.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        h, _, rel = line.partition("  ")
        if not rel or sha(HERE / rel) != h:
            die("묶음 파일 해시 불일치: " + rel)
        n += 1
    print("묶음 무결성 OK (%d개)" % n)
    res, out, key = Path(a.results).resolve(), Path(a.out).resolve(), Path(a.private).resolve()
    if out.exists():
        die("--out 은 새 폴더여야 함")
    for d in (HERE.resolve(), out):
        if d == key or d in key.parents:
            die("개인 키가 묶음·출력 폴더 안에 있음")
    if not key.is_file():
        die("개인 키 파일 없음")
    rows, fps = [], set()
    for fn, (kind, want) in E4.items():
        p = res / fn
        if not p.is_file():
            die("결과 파일 없음: " + fn)
        raw = p.read_bytes()
        if hashlib.sha256(raw).hexdigest() != want:
            die("sha256 가 서버에서 확인한 값과 다름: " + fn)
        if any(s.search(raw) for s in SECRET):
            die("비밀 모양 문자열 발견: " + fn)
        j = json.loads(raw)
        if j.get("result") != "PASS" or j.get("tool") != "c2_host" or j.get("kind") != kind:
            die("PASS·도구·종류 불일치: %s (%s %s %s)" % (fn, j.get("result"), j.get("tool"), j.get("kind")))
        if j.get("commit") != COMMIT:
            die("커밋이 bc8ed26 이 아님: " + fn)
        fps.add(j.get("fingerprint"))
        rows.append((fn, want, kind))
    if len(fps) != 1:
        die("호스트 지문이 하나가 아님")
    shadow = None
    if a.shadow_line:
        sl = Path(a.shadow_line)
        lines = [x for x in sl.read_text(encoding="utf-8").splitlines() if x.strip()] if sl.is_file() else []
        if len(lines) != 1:
            die("--shadow-line 은 한 줄짜리 파일이어야 함")
        shadow = lines[0]
        try:
            if json.loads(shadow).get("seq") != SHADOW_SEQ:
                die("그림자 줄 번호가 14가 아님")
        except ValueError:
            die("그림자 줄이 JSON 이 아님")
    print("\n=== 서명할 내용 (환경 %s, 커밋 %s, 유효 %s ~ %s) ===" % (ENV, COMMIT[:8], a.at, until))
    for i, r in enumerate(rows):
        print("%2d  attest  %-20s sha256 %s  종류 %s" % (SEQ0 + i, r[0], r[1], r[2]))
    print("(14번 그림자 줄: %s)" % ("검증 후 장부 맨 앞에 넣음" if shadow else "이번엔 넣지 않음 — 보관함 장부엔 아직 없음"))
    if not a.yes_for_test:
        if input("\n위 %d건에 서명하려면 정확히 SIGN 을 입력: " % len(rows)).strip() != "SIGN":
            die("확인 안 됨 — 아무것도 서명하지 않았음")
    out.mkdir(parents=True)
    ledger = out / "signed.jsonl"
    if shadow:
        ledger.write_text(shadow + "\n", encoding="utf-8", newline="\n")
    rc, so, se = run(["tools/approve.py", "attest", "--private", str(key), "--seq", str(SEQ0), "--env", ENV, "--until", until,
                      "--at", a.at, "--ref", a.ref, "--ledger", str(ledger)] + [str(res / r[0]) for r in rows])
    if rc:
        die("attest 실패: " + se[-300:])
    with open(ledger, "a", encoding="utf-8", newline="\n") as f:
        f.write(so if so.endswith("\n") else so + "\n")
    sys.path.insert(0, str(HERE / "dashboard"))
    import gates
    raw, _ = gates.approver_key()
    os.environ["HQ_APPROVER_FP"] = hashlib.sha256(raw).hexdigest()[:16]
    good, bad = gates._ledger(gates.APPROVER_KEY, ledger)
    want = ([SHADOW_SEQ] if shadow else []) + list(range(SEQ0, SEQ0 + len(rows)))
    ok = bad == 0 and [x["seq"] for x in good] == want
    for r in rows:
        ok = ok and gates.attest_check(r[1], ENV, COMMIT, today=a.at, key_path=gates.APPROVER_KEY, ledger=ledger)
    print("\n공개 키 재검증: 줄 %d개, 깨진 줄 %d, 결과 %s" % (len(good), bad, "OK" if ok else "FAIL"))
    if not ok:
        die("재검증 실패 — 장부를 보내지 말고 알려 주세요")
    report = {"env": ENV, "at": a.at, "until": until, "commit": COMMIT, "bundle_manifest_sha256": sha(man),
              "approver_fp": os.environ["HQ_APPROVER_FP"], "ledger_sha256": sha(ledger), "shadow_line_included": bool(shadow),
              "files": [{"name": r[0], "sha256": r[1], "kind": r[2]} for r in rows], "seqs": [SEQ0, SEQ0 + len(rows) - 1]}
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    zp = out / "e4chk-evidence.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(ledger, "approvals/signed.jsonl"); z.write(out / "report.json", "report.json")
        for r in rows:
            z.write(res / r[0], "c2/2026-12-27/" + r[0])
        fp = res / FACTS[0]
        if fp.is_file() and sha(fp) == FACTS[1]:
            z.write(fp, "c2/2026-12-27/" + FACTS[0])
    print("완료: %s (sha256 %s)" % (zp, sha(zp)))
    print("이 zip 하나만 스레드에 첨부하세요. 개인 키는 어디에도 들어 있지 않습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
