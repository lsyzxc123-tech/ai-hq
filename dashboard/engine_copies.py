"""공개 엔진 저장소 사이 '같아야 하는 사본' 해시 대조 (읽기 전용, 비용 $0, 네트워크 없음).

chart·earnings·swing 엔진은 같은 파일(corecfg·quiet.sh·save.sh·check_core 등)을 각자 갖는다.
한 곳만 고치고 다른 곳을 빼먹으면 조용히 어긋나므로, 형제 폴더의 사본을 해시로 비교해 어긋난 것만 보고한다.
실행: python dashboard/engine_copies.py [--root 형제 저장소 폴더]   (어긋남이 있으면 종료 코드 1, 보고만 하고 고치지 않음)
"""
import argparse
import hashlib
import sys
from pathlib import Path

ENGINES = ("chart-ai-engine", "earnings-ai-engine", "swing-lab-engine")
# 3곳이 글자 단위로 같아야 하는 파일 (12-18 점검 기준)
SAME_IN_ALL = (
    "corecfg.py", ".github/workflows/ci.yml", "core.sample/README.md",
    "tools/external_gate.sh", "tools/check_core.py", "tools/quiet.sh", "tools/save.sh",
)
# chart·swing 두 곳만 같아야 하는 파일 (earnings 는 창 계산이 일부러 다름)
SAME_IN_PAIR = {
    ("chart-ai-engine", "swing-lab-engine"): (
        "market_session.py", "tools/gate.py", "tools/watchdog.sh",
    ),
}


def _h(p: Path):
    return hashlib.sha256(p.read_bytes()).hexdigest()[:12] if p.is_file() else None


def compare(root: Path) -> list[dict]:
    """어긋난 묶음만 돌려준다. 저장소 폴더가 없으면 그 저장소는 '확인 못 함'으로 건너뛴다."""
    out = []
    groups = [(ENGINES, SAME_IN_ALL)] + [(k, v) for k, v in SAME_IN_PAIR.items()]
    for repos, files in groups:
        present = [r for r in repos if (root / r).is_dir()]
        for f in files:
            hs = {r: _h(root / r / f) for r in present}
            if len(present) >= 2 and len(set(hs.values())) > 1:
                out.append({"file": f, "hashes": hs})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    a = ap.parse_args(argv)
    diffs = compare(Path(a.root))
    for d in diffs:
        print("DIFF", d["file"], d["hashes"])
    print(f"어긋남 {len(diffs)}건")
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
