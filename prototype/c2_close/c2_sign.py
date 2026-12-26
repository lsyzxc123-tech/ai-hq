"""C2 끝 기록 서명 묶음 실행기 (대표 PC 에서 실행, 서버 접속·git·네트워크 없음).

묶음 폴더(tools·dashboard·registry·docs + 이 파일 + MANIFEST.sha256)에서 돌린다. 하는 일:
 1) 묶음 파일이 MANIFEST 해시와 같은지 확인  2) 결과 폴더 점검(C2 9종 PASS·커밋/지문 하나·비밀 모양 0)
 3) 서명할 목록(파일 이름·sha256·번호·환경)을 보여 주고 확인 입력을 받음  4) attest 11 + C2 단계 + G-P4-AUTH 서명
 5) 만든 장부를 공개 키로 다시 검증  6) 결과 파일 + 장부 + 검증 보고를 한 zip 으로 묶음.
개인 키는 읽기만 하고 어디로도 복사·출력하지 않는다(--private 경로를 도구에 넘길 뿐). 키가 묶음·출력 폴더 안이면 거부.
사용: python c2_sign.py --results <결과 폴더> --private <개인 키> --out <새 출력 폴더> --ref-c2 <cmsg_…> --ref-auth <cmsg_…> [--yes-for-test]
"""
import argparse, hashlib, json, os, re, subprocess, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV = "c2-oci-osaka"
AT = "2026-12-26"
UNTIL = "2027-03-20"          # at + 84일 (최대 90일)
C2_KINDS = ["preflight", "keys", "drill", "restore", "soak", "reboot", "precall", "suite", "leak"]
ATTEST = ["preflight.json", "s3-keys.json", "s3-drill.json", "s3-restore.json", "s3-soak.json", "s3-reboot.json",
          "s3-precall.json", "s3-suite.json", "s3-leak.json", "e-anchor.json", "e-migrate-facts.json"]
SEQ0 = 1                      # 번호 1~11 attest, 12 C2 단계, 13 G-P4-AUTH (14 = 그림자 서명 예약)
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
    ap.add_argument("--results", required=True); ap.add_argument("--private", required=True)
    ap.add_argument("--out", required=True); ap.add_argument("--ref-c2", required=True); ap.add_argument("--ref-auth", required=True)
    ap.add_argument("--yes-for-test", action="store_true", help="시험용: 확인 입력 생략 (실제 서명에는 쓰지 않는다)")
    a = ap.parse_args(argv)
    cm = re.compile(r"cmsg_[A-Za-z0-9]{8,64}")
    if not (cm.fullmatch(a.ref_c2) and cm.fullmatch(a.ref_auth)):
        die("--ref-* 는 cmsg_… 형식")
    # 1) 묶음 무결성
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
    # 2) 결과 점검
    rows, commits, fps = [], set(), set()
    for fn in ATTEST:
        p = res / fn
        if not p.is_file():
            die("결과 파일 없음: " + fn)
        raw = p.read_bytes()
        if any(s.search(raw) for s in SECRET):
            die("비밀 모양 문자열 발견: " + fn)
        j = json.loads(raw)
        if j.get("result") != "PASS" or j.get("tool") != "c2_host":
            die("PASS 아님/도구 불일치: %s (%s)" % (fn, j.get("result")))
        if j.get("kind") in C2_KINDS:
            commits.add(j["commit"]); fps.add(j["fingerprint"])
        rows.append((fn, hashlib.sha256(raw).hexdigest(), j.get("kind"), j["commit"][:12]))
    if len(commits) != 1 or len(fps) != 1:
        die("C2 9종의 커밋·지문이 하나가 아님")
    kinds = sorted(r[2] for r in rows[:9])
    if kinds != sorted(C2_KINDS):
        die("C2 9종 종류 불일치: %s" % kinds)
    rc, v_c2, e = run(["tools/approve.py", "version", "--what", "C2"])
    rc2, v_au, e2 = run(["tools/approve.py", "version", "--what", "G-P4-AUTH"])
    if rc or rc2:
        die("version 실패: " + (e or e2)[-200:])
    v_c2, v_au = v_c2.strip(), v_au.strip()
    # 3) 서명 목록 보여 주고 확인
    print("\n=== 서명할 내용 (환경 %s, 유효 %s ~ %s) ===" % (ENV, AT, UNTIL))
    for i, r in enumerate(rows):
        print("%2d  attest  %-20s sha256 %s  종류 %s  커밋 %s" % (SEQ0 + i, r[0], r[1], r[2], r[3]))
    print("%2d  sign    C2 단계 승인  scope %s  version %s  ref %s" % (SEQ0 + 11, ENV, v_c2[:16] + "…", a.ref_c2))
    print("%2d  sign    G-P4-AUTH 승인(2층 인증 채택)  scope -  version %s  ref %s" % (SEQ0 + 12, v_au[:16] + "…", a.ref_auth))
    print("(14번은 그림자 서명 예약 — 여기선 쓰지 않음)")
    if not a.yes_for_test:
        if input("\n위 13건에 서명하려면 정확히 SIGN 을 입력: ").strip() != "SIGN":
            die("확인 안 됨 — 아무것도 서명하지 않았음")
    # 4) 서명
    out.mkdir(parents=True)
    ledger = out / "signed.jsonl"
    fp_line = None
    def append(stdout):
        with open(ledger, "a", encoding="utf-8", newline="\n") as f:
            f.write(stdout if stdout.endswith("\n") else stdout + "\n")
    rc, so, se = run(["tools/approve.py", "attest", "--private", str(key), "--seq", str(SEQ0), "--env", ENV, "--until", UNTIL,
                      "--at", AT, "--ref", a.ref_c2, "--ledger", str(ledger)] + [str(res / r[0]) for r in rows])
    if rc: die("attest 실패: " + se[-300:])
    append(so)
    rc, so, se = run(["tools/approve.py", "sign", "--private", str(key), "--seq", str(SEQ0 + 11), "--what", "C2", "--scope", ENV,
                      "--version", v_c2, "--until", UNTIL, "--at", AT, "--ref", a.ref_c2, "--ledger", str(ledger)])
    if rc: die("C2 서명 실패: " + se[-300:])
    append(so)
    rc, so, se = run(["tools/approve.py", "sign", "--private", str(key), "--seq", str(SEQ0 + 12), "--what", "G-P4-AUTH", "--scope", "-",
                      "--version", v_au, "--until", UNTIL, "--at", AT, "--ref", a.ref_auth, "--ledger", str(ledger)])
    if rc: die("G-P4-AUTH 서명 실패: " + se[-300:])
    append(so)
    # 5) 공개 키로 재검증
    sys.path.insert(0, str(HERE / "dashboard"))
    import gates
    raw, _ = gates.approver_key()
    os.environ["HQ_APPROVER_FP"] = hashlib.sha256(raw).hexdigest()[:16]
    good, bad = gates._ledger(gates.APPROVER_KEY, ledger)
    ok = (len(good) == 13 and bad == 0 and [x["seq"] for x in good] == list(range(SEQ0, SEQ0 + 13)))
    for i, r in enumerate(rows):
        ok = ok and gates.attest_check(r[1], ENV, [c for c in commits][0] if r[2] in C2_KINDS else json.loads((res / r[0]).read_bytes())["commit"],
                                       today=AT, key_path=gates.APPROVER_KEY, ledger=ledger)
    ok = ok and gates.ledger_check(SEQ0 + 11, "C2", scope=ENV, version=v_c2, at=AT, ref=a.ref_c2, today=AT, ledger=ledger) is True
    ok = ok and gates.ledger_check(SEQ0 + 12, "G-P4-AUTH", scope="-", version=v_au, at=AT, ref=a.ref_auth, today=AT, ledger=ledger) is True
    print("\n공개 키 재검증: 줄 %d개, 깨진 줄 %d, 결과 %s" % (len(good), bad, "OK" if ok else "FAIL"))
    if not ok:
        die("재검증 실패 — 장부를 보내지 말고 알려 주세요")
    # 6) 묶기
    report = {"env": ENV, "at": AT, "until": UNTIL, "bundle_manifest_sha256": sha(man), "approver_fp": os.environ["HQ_APPROVER_FP"],
              "ledger_sha256": sha(ledger), "files": [{"name": r[0], "sha256": r[1], "kind": r[2], "commit": r[3]} for r in rows],
              "seqs": {"attest": [SEQ0, SEQ0 + 10], "C2": SEQ0 + 11, "G-P4-AUTH": SEQ0 + 12}, "c2_version": v_c2, "auth_version": v_au}
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    zp = out / "c2-evidence-1226.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(ledger, "approvals/signed.jsonl"); z.write(out / "report.json", "report.json")
        for fn in ATTEST + (["facts.json"] if (res / "facts.json").is_file() else []):
            z.write(res / fn, "c2/2026-12-26/" + fn)
    print("완료: %s (sha256 %s)" % (zp, sha(zp)))
    print("이 zip 하나만 스레드에 첨부하세요. 개인 키는 어디에도 들어 있지 않습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
