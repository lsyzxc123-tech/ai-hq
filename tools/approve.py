"""사용자 서명 승인 (Claude, 2026-12-07, #123 검토의 SIGNED_CHECK).

C3·C4 단계 승인과 기능 활성화(A3·A4·실연결·교훈 반영·자동 격리)는 사용자 서명 승인이 확인돼야 한다. 지금 hq_core
감사 서명은 대칭 키(HMAC)라 검증하는 쪽도 서명할 수 있다 — AI 가 그 키를 가지면 승인을 만들 수 있다. 그래서 승인은
**사용자만 가진 Ed25519 개인 키**로 서명하고, 판정기(dashboard/gates.py ledger_check)는 공개 키로 확인만 한다.

이 도구는 **사용자 PC 에서** 돌린다. 개인 키는 Claude·저장소·보관함·채팅 어디에도 올리지 않는다.

  python tools/approve.py keygen --private 경로/approver.key      # 한 번. 공개 키와 지문을 출력
        # → 공개 키·지문을 채팅에 올린다. 그 메시지 id 와 함께 registry/approver.pub = "<공개 키>\nref <cmsg_…>"
        #   (이 파일 변경 = 보안 승인 대상. 판정기가 지문을 늘 출력하니 채팅의 지문과 같은지 본다)
  python tools/approve.py version --what C3                         # 승인할 대상의 지금 버전(정의 지문)
  python tools/approve.py sign --private 경로/approver.key --seq 1 --what C3 --scope c2-oci-osaka --version <위 값> \
        --until 2027-01-31 --at 2026-12-20 --ref cmsg_… --ledger 보관함/approvals/signed.jsonl
        # 출력된 한 줄을 ai-hq-inbox/approvals/signed.jsonl 끝에 덧붙인다. --what = 단계 id(C3·C4) 또는 승인 관문 id,
        # --scope = 그 승인이 묶이는 환경 이름(관문 승인처럼 호스트와 무관하면 -), --until = 마지막 유효일(최대 90일)
  python tools/approve.py attest --private 경로/approver.key --seq 2 --env c2-oci-osaka --until 2027-01-31 \
        --at 2026-12-20 --ref cmsg_… --ledger 보관함/approvals/signed.jsonl 결과.json …
        # 호스트에서 직접 돌린 실제 결과 파일마다 한 줄 (what = evidence:<sha256>, 환경·커밋에 묶임). 없으면 실제 PASS 아님
"""
import argparse
import base64
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import gates  # noqa: E402
from gates import CMSG, DATE, ENV_NAME, VERSION, approval_message  # noqa: E402


def _shared_place(path):
    """True when the private key would sit in a git work tree or the inbox (it must stay on the user's device only)."""
    p = Path(path).resolve()
    return any((d / ".git").exists() or d.name == "ai-hq-inbox" for d in [p.parent, *p.parent.parents])


def keygen(private):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    p = Path(private)
    if p.exists():
        raise SystemExit("이미 있음 — 덮어쓰지 않음")
    if _shared_place(p):
        raise SystemExit("개인 키는 저장소·보관함 밖, 사용자 장치의 개인 폴더에만")
    k = Ed25519PrivateKey.generate()
    raw = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(raw)
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(pub).decode()


def _days(at, until):
    import datetime
    try:
        return (datetime.date.fromisoformat(until) - datetime.date.fromisoformat(at)).days
    except ValueError:
        return -1


def sign(private, seq, what, at, ref, scope, version, until):
    from cryptography.hazmat.primitives import serialization
    if type(seq) is not int or seq < 1 or not DATE.fullmatch(at) or not CMSG.fullmatch(ref) or not what \
            or not (scope == "-" or ENV_NAME.fullmatch(scope)) or not VERSION.fullmatch(version) \
            or not DATE.fullmatch(until) or not 0 <= _days(at, until) <= gates.MAX_DAYS:
        raise SystemExit("seq 1 이상, at·until YYYY-MM-DD(until ≥ at, 최대 90일), ref cmsg_…, what, scope(환경 이름 또는 -), "
                         "version(64 또는 40자리 지문) 필수")
    if _shared_place(private):
        raise SystemExit("개인 키가 저장소·보관함 안에 있음 — 옮기고 다시")
    k = serialization.load_pem_private_key(Path(private).read_bytes(), password=None)
    sig = k.sign(approval_message(seq, what, at, ref, scope, version, until))
    return json.dumps({"v": 2, "seq": seq, "what": what, "scope": scope, "version": version, "until": until,
                       "at": at, "ref": ref, "sig": base64.b64encode(sig).decode()}, ensure_ascii=False, sort_keys=True)


SHADOW_WHAT = "SHADOW-C3-0"
SHADOW_POLICY = Path(__file__).resolve().parents[1] / "registry" / "c3_shadow.json"


def version_of(what, d=None):
    """Current version (definition digest) of a cutover step or gate in registry/stages.json — or, for the C3-0 shadow
    runner's limited approval (SHADOW-C3-0), the digest of registry/c3_shadow.json (tools/c3_runner.py policy_version)."""
    if what == SHADOW_WHAT:
        return hashlib.sha256(SHADOW_POLICY.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]
    d = gates.load() if d is None else d
    for item in d["cutover"]:
        if item["id"] == what:
            return gates.definition_version(item, item.get("plan"))
    for item in d["gates"]:
        if item["id"] == what:
            return gates.definition_version(item)
    raise SystemExit("모르는 대상: %s" % what)


def used_numbers(ledger):
    """Every seq already in the ledger (signed or not): a new line never reuses one."""
    out = set()
    p = Path(ledger) if ledger else None
    if p and p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if isinstance(x, dict):
                out.add(x.get("seq"))
    return out


def attest(private, seq, files, at, ref, env, until):
    """One signed line per result file the user ran on the host: what = evidence:<sha256 of the file>, bound to the
    environment it ran in and the commit it tested."""
    out = []
    for i, f in enumerate(files):
        raw = Path(f).read_bytes()
        try:
            res = json.loads(raw)
        except ValueError:
            res = None
        if not isinstance(res, dict) or not isinstance(res.get("commit"), str):
            raise SystemExit("결과 파일이 아님: %s" % f)
        commit = res["commit"]
        out.append(sign(private, seq + i, "evidence:" + hashlib.sha256(raw).hexdigest(), at, ref, env, commit, until))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="approve")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("keygen")
    g.add_argument("--private", required=True)
    v = sub.add_parser("version")
    v.add_argument("--what", required=True)
    s = sub.add_parser("sign")
    s.add_argument("--what", required=True)
    s.add_argument("--scope", required=True)
    s.add_argument("--version", required=True)
    t = sub.add_parser("attest")
    t.add_argument("--env", required=True)
    t.add_argument("files", nargs="+")
    for sp in (s, t):
        sp.add_argument("--private", required=True)
        sp.add_argument("--seq", type=int, required=True)
        sp.add_argument("--until", required=True)
        sp.add_argument("--at", required=True)
        sp.add_argument("--ref", required=True)
        sp.add_argument("--ledger", required=True, help="ai-hq-inbox/approvals/signed.jsonl (번호 중복 거부)")
    a = ap.parse_args(argv)
    if a.cmd in ("sign", "attest"):
        need = range(a.seq, a.seq + (len(a.files) if a.cmd == "attest" else 1))
        clash = sorted(n for n in need if n in used_numbers(a.ledger))
        if clash:
            raise SystemExit("이미 쓴 번호: %s — 장부 마지막 번호 다음부터" % clash)
    if a.cmd == "keygen":
        pub = keygen(a.private)
        print(pub)
        print("지문", hashlib.sha256(base64.b64decode(pub)).hexdigest()[:16])
    elif a.cmd == "version":
        print(version_of(a.what))
    elif a.cmd == "attest":
        print(attest(a.private, a.seq, a.files, a.at, a.ref, a.env, a.until))
    else:
        print(sign(a.private, a.seq, a.what, a.at, a.ref, a.scope, a.version, a.until))
    return 0


if __name__ == "__main__":
    sys.exit(main())
