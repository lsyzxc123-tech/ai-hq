"""사용자 서명 승인 (Claude, 2026-12-07, #123 검토의 SIGNED_CHECK).

C3·C4 단계 승인과 기능 활성화(A3·A4·실연결·교훈 반영·자동 격리)는 사용자 서명 승인이 확인돼야 한다. 지금 hq_core
감사 서명은 대칭 키(HMAC)라 검증하는 쪽도 서명할 수 있다 — AI 가 그 키를 가지면 승인을 만들 수 있다. 그래서 승인은
**사용자만 가진 Ed25519 개인 키**로 서명하고, 판정기(dashboard/gates.py ledger_check)는 공개 키로 확인만 한다.

이 도구는 **사용자 PC 에서** 돌린다. 개인 키는 Claude·저장소·보관함·채팅 어디에도 올리지 않는다.

  python tools/approve.py keygen --private 경로/approver.key      # 한 번. 공개 키와 지문을 출력
        # → 공개 키·지문을 채팅에 올린다. 그 메시지 id 와 함께 registry/approver.pub = "<공개 키>\nref <cmsg_…>"
        #   (이 파일 변경 = 보안 승인 대상. 판정기가 지문을 늘 출력하니 채팅의 지문과 같은지 본다)
  python tools/approve.py sign --private 경로/approver.key --seq 1 --what C3 --at 2026-12-20 --ref cmsg_… --ledger 보관함/approvals/signed.jsonl
        # 출력된 한 줄을 ai-hq-inbox/approvals/signed.jsonl 끝에 덧붙인다. --what = 단계 id(C3·C4) 또는 승인 관문 id
  python tools/approve.py attest --private 경로/approver.key --seq 2 --at 2026-12-20 --ref cmsg_… --ledger 보관함/approvals/signed.jsonl 결과.json …
        # 호스트에서 직접 돌린 실제 결과 파일마다 한 줄 (what = evidence:<sha256>). 없으면 실제 PASS 로 안 센다
"""
import argparse
import base64
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
from gates import CMSG, DATE, approval_message  # noqa: E402


def keygen(private):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    p = Path(private)
    if p.exists():
        raise SystemExit("이미 있음 — 덮어쓰지 않음")
    k = Ed25519PrivateKey.generate()
    raw = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(raw)
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(pub).decode()


def sign(private, seq, what, at, ref):
    from cryptography.hazmat.primitives import serialization
    if type(seq) is not int or seq < 1 or not DATE.fullmatch(at) or not CMSG.fullmatch(ref) or not what:
        raise SystemExit("seq 1 이상, at YYYY-MM-DD, ref cmsg_…, what 필수")
    k = serialization.load_pem_private_key(Path(private).read_bytes(), password=None)
    sig = k.sign(approval_message(seq, what, at, ref))
    return json.dumps({"seq": seq, "what": what, "at": at, "ref": ref, "sig": base64.b64encode(sig).decode()},
                      ensure_ascii=False, sort_keys=True)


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


def attest(private, seq, files, at, ref):
    """One signed line per result file the user ran on the host: what = evidence:<sha256 of the file>."""
    import hashlib
    out = []
    for i, f in enumerate(files):
        out.append(sign(private, seq + i, "evidence:" + hashlib.sha256(Path(f).read_bytes()).hexdigest(), at, ref))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="approve")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("keygen")
    g.add_argument("--private", required=True)
    s = sub.add_parser("sign")
    s.add_argument("--private", required=True)
    s.add_argument("--seq", type=int, required=True)
    s.add_argument("--what", required=True)
    s.add_argument("--at", required=True)
    s.add_argument("--ref", required=True)
    t = sub.add_parser("attest")
    t.add_argument("--private", required=True)
    t.add_argument("--seq", type=int, required=True)
    t.add_argument("--at", required=True)
    t.add_argument("--ref", required=True)
    t.add_argument("files", nargs="+")
    for sp in (s, t):
        sp.add_argument("--ledger", required=True, help="ai-hq-inbox/approvals/signed.jsonl (번호 중복 거부)")
    a = ap.parse_args(argv)
    if a.cmd in ("sign", "attest"):
        need = range(a.seq, a.seq + (len(a.files) if a.cmd == "attest" else 1))
        clash = sorted(n for n in need if n in used_numbers(a.ledger))
        if clash:
            raise SystemExit("이미 쓴 번호: %s — 장부 마지막 번호 다음부터" % clash)
    if a.cmd == "keygen":
        import hashlib
        pub = keygen(a.private)
        print(pub)
        print("지문", hashlib.sha256(base64.b64decode(pub)).hexdigest()[:16])
    elif a.cmd == "attest":
        print(attest(a.private, a.seq, a.files, a.at, a.ref))
    else:
        print(sign(a.private, a.seq, a.what, a.at, a.ref))
    return 0


if __name__ == "__main__":
    sys.exit(main())
