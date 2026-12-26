"""S3 결과 파일 읽기 전용 점검 (서버에서 root 로 읽기만, 쓰기 0). 사용: sudo python3 -I - <폴더> < c2_collect_check.py
출력: 파일별 이름·크기·sha256·kind·result·commit·fingerprint, 비밀 모양 문자열 '개수'(글자는 안 찍음), 마지막에 종합 한 줄.
"""
import glob, hashlib, json, os, re, sys

d = sys.argv[1] if len(sys.argv) > 1 else "/home/c2test/c2"
PATS = {
    "private_key": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "github_token": re.compile(rb"(ghp_|gho_|ghs_|github_pat_)[A-Za-z0-9_]{20,}"),
    "cloud_key": re.compile(rb"AKIA[0-9A-Z]{16}"),
    "ai_key": re.compile(rb"sk-ant-[A-Za-z0-9_-]{10,}"),
    "slack_token": re.compile(rb"xox[abp]-[A-Za-z0-9-]{10,}"),
    "assign_secret": re.compile(rb"(?i)(password|passwd|secret|api[_-]?key|token)\"?\s*[:=]\s*\"?[A-Za-z0-9/+_=-]{12,}"),
}
INFO = {"win_user_path": re.compile(rb"[A-Za-z]:\\{1,2}Users\\{1,2}[^\\\"]+"), "unix_home": re.compile(rb"/home/[a-z0-9_-]+"), "oci_id": re.compile(rb"ocid1\.[a-z0-9_.-]{10,}"), "ipv4": re.compile(rb"\b(?:\d{1,3}\.){3}\d{1,3}\b")}
files = sorted(glob.glob(os.path.join(d, "*.json")))
print("folder", d, "files", len(files))
C2 = ["preflight", "keys", "drill", "restore", "soak", "reboot", "precall", "suite", "leak"]
kinds, commits, fps, bad, extra = {}, set(), set(), [], []
for f in files:
    raw = open(f, "rb").read()
    row = {"name": os.path.basename(f), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    try:
        j = json.loads(raw)
        row.update(kind=j.get("kind"), result=j.get("result"), commit=str(j.get("commit"))[:12], fp=str(j.get("fingerprint"))[:12])
        kinds.setdefault(j.get("kind"), []).append(row["name"])
        if j.get("kind") in C2:      # the nine C2 results decide the verdict
            commits.add(j.get("commit")); fps.add(j.get("fingerprint"))
            if j.get("result") != "PASS":
                bad.append(row["name"] + ":" + str(j.get("result")))
        else:                        # C3 entry results (e-*.json) and facts.json: reported only
            extra.append(row["name"] + ":" + str(j.get("kind")) + ":" + str(j.get("result")))
    except (ValueError, AttributeError):
        row["parse"] = "FAIL"; bad.append(row["name"] + ":parse")
    row["secret_hits"] = {k: len(p.findall(raw)) for k, p in PATS.items() if p.search(raw)}
    row["info_counts"] = {k: len(p.findall(raw)) for k, p in INFO.items() if p.search(raw)}
    if row["secret_hits"]:
        bad.append(row["name"] + ":secret-shaped")
    print(json.dumps(row, ensure_ascii=False))
need = C2
missing = [k for k in need if k not in kinds]
dup = {k: v for k, v in kinds.items() if len(v) > 1}
print("kinds", json.dumps({k: v for k, v in kinds.items()}, ensure_ascii=False))
print("extra(not in verdict)", extra)
print("missing", missing, "duplicates", dup, "commits", len(commits), "fingerprints", len(fps))
ok = not missing and not bad and len(commits) == 1 and len(fps) == 1
print("VERDICT", "OK" if ok else "STOP", bad)
sys.exit(0 if ok else 1)
