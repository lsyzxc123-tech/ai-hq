"""서명 묶음 zip 만들기 (Claude 쪽): python build_bundle.py <출력 zip>  — 현재 체크아웃의 커밋 파일만, MANIFEST.sha256 포함."""
import hashlib, subprocess, sys, zipfile
from pathlib import Path
R = Path(__file__).resolve().parents[2]
FILES = ["tools/approve.py", "dashboard/gates.py", "registry/stages.json", "registry/approver.pub", "docs/C2_HOST_RUNBOOK.md", "docs/PHASE_4_CONSOLE.md",
         "prototype/c2_close/c2_sign.py"]
dest = {"prototype/c2_close/c2_sign.py": "c2_sign.py"}
head = subprocess.check_output(["git", "-C", str(R), "rev-parse", "HEAD"], text=True).strip()
dirty = subprocess.check_output(["git", "-C", str(R), "status", "--porcelain", "--"] + FILES, text=True).strip()
if dirty:
    sys.exit("묶음 대상 파일에 커밋 안 된 변경: " + dirty)
man, blobs = [], {}
for f in FILES:
    b = subprocess.check_output(["git", "-C", str(R), "show", "HEAD:" + f])
    blobs[dest.get(f, f)] = b
    man.append("%s  %s" % (hashlib.sha256(b).hexdigest(), dest.get(f, f)))
man.append("# commit " + head)
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    for n, b in blobs.items():
        z.writestr("c2-sign/" + n, b)
    z.writestr("c2-sign/MANIFEST.sha256", "\n".join(man) + "\n")
print("bundle commit", head)
