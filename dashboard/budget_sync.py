"""예산 한도 일치 검사 (읽기 전용). 화면의 한도가 한 곳에서만 정해지고 어긋나지 않게 한다 (사용자 12-15 '뭘 바꾸면 관계된 대시보드도 다 바꿔야지').

- 원본: 명부 `registry/units.yaml` 의 `budget.monthly_usd`(와 있으면 `per_video_usd`). 화면의 한도 %·월 한도 칸은 이걸 쓴다(cost_rollup).
- `projects.md` 의 '월 한도' 글자 첫 금액은 명부와 같아야 한다(build.py 가 읽어 화면 '프로젝트별 비용' 한도로 씀) → 다르면 오류.
- PTA 코드 상한(price-tag-atlas-pipeline `src/pta/core/config.py` 의 CAP_PER_MONTH·CAP_PER_VIDEO)은 형제 폴더나 파일을 주면 대조한다 → 다르면 경고
  (코드 쪽 PR 이 아직 머지 전이거나 명부가 낡음. 못 읽으면 NOT_RUN 으로 표시하고 통과로 세지 않음).
실행: python dashboard/budget_sync.py [pipeline 저장소 폴더]
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import registry  # noqa: E402

HQ = HERE.parent
CONFIG_REL = Path("src/pta/core/config.py")
MONEY = re.compile(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)")


def first_amount(text):
    m = MONEY.search(str(text or ""))
    return float(m.group(1).replace(",", "")) if m else None


def project_limits(projects_text):
    """projects.md 표 → {프로젝트 이름: 월 한도 글자}. 머리줄·구분줄 제외."""
    out = {}
    for ln in projects_text.splitlines():
        if not ln.startswith("|") or ln.startswith("|---") or ln.startswith("| 프로젝트"):
            continue
        c = [x.strip() for x in ln.strip().strip("|").split("|")]
        if len(c) >= 4:
            out[c[0]] = c[3]
    return out


def code_caps(config_text):
    """config.py 글에서 CAP_PER_MONTH·CAP_PER_VIDEO 숫자를 읽는다. 못 읽으면 해당 값 None."""
    def num(name):
        m = re.search(rf"^{name}\s*=\s*([0-9.]+)", config_text, re.M)
        return float(m.group(1)) if m else None
    return {"monthly": num("CAP_PER_MONTH"), "per_video": num("CAP_PER_VIDEO")}


def check(reg, projects_text, config_text=None):
    """→ (오류, 경고, NOT_RUN 안내)"""
    err, warn, notrun = [], [], []
    limits = project_limits(projects_text)
    for u in registry.units(reg):
        lim = (u.get("budget") or {}).get("monthly_usd")
        if not isinstance(lim, (int, float)) or isinstance(lim, bool) or u["name"] not in limits:
            continue
        shown = first_amount(limits[u["name"]])
        if shown is None:
            continue  # 글자 칸이 비어 있으면 화면은 기본 한도를 씀(명부 값과 비교할 게 없음)
        if shown != float(lim):
            err.append(f"{u['id']}: projects.md 월 한도 ${shown:g} ≠ 명부 ${float(lim):g} — 한 곳만 고치면 화면이 어긋남, 같이 고칠 것")
    # PTA 는 '유튜브' 부서 밑 채널이라 한도는 상위(유튜브)에서 상속: 가장 가까운 한도 있는 조상
    byid = registry.by_id(reg)
    node, b = byid.get("pta") or {}, {}
    while node:
        b = node.get("budget") or {}
        if b.get("monthly_usd") is not None:
            break
        node = byid.get(node.get("parent"))
    if config_text is None:
        notrun.append("PTA 코드 상한 대조 NOT_RUN (pipeline 저장소 폴더 없음)")
    else:
        caps = code_caps(config_text)
        if caps["monthly"] is None:
            notrun.append("PTA 코드 상한 대조 NOT_RUN (CAP_PER_MONTH 를 못 읽음)")
        elif caps["monthly"] != float(b.get("monthly_usd") or 0):
            warn.append(f"pta(유튜브 한도): 코드 월 상한 ${caps['monthly']:g} ≠ 명부 ${b.get('monthly_usd')} (코드 PR 머지 전이거나 명부가 낡음)")
        if b.get("per_video_usd") is not None and caps["per_video"] is not None and caps["per_video"] != float(b["per_video_usd"]):
            warn.append(f"pta(유튜브 한도): 코드 영상당 상한 ${caps['per_video']:g} ≠ 명부 ${b['per_video_usd']}")
    return err, warn, notrun


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cfg = None
    if argv:
        p = Path(argv[0]) / CONFIG_REL
        cfg = p.read_text(encoding="utf-8") if p.is_file() else None
    err, warn, notrun = check(registry.load(), (HQ / "projects.md").read_text(encoding="utf-8"), cfg)
    for x in err:
        print("오류:", x)
    for x in warn:
        print("경고:", x)
    for x in notrun:
        print("건너뜀:", x)
    print(f"예산 일치 검사 · 오류 {len(err)} · 경고 {len(warn)} · NOT_RUN {len(notrun)}")
    return 1 if err else 0


if __name__ == "__main__":
    sys.exit(main())
