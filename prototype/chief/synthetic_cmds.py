"""거절·보류 명령 — 합성 환경 전용 (격리 시제품).

운영 `hq_core.console.Console` 은 바꾸지 않는다 (사용자 12-10: 거절·보류 개발은 합성 환경에 한정, 운영 연결·권한 변경은 별도 승인).
이 하위 클래스는 시제품 표를 만들 때만 쓰고, 승인과 같은 규칙으로 '대기 중인 보이는 작업'에만 의도를 만든다.
의도 글에는 서명할 내용(sign)이 없다 — 효력을 만들지 않고 카드만 보여 준다.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from hq_core.console import Console  # noqa: E402

EXTRA = {"거절": "reject", "reject": "reject", "보류": "hold", "hold": "hold"}
_ARG = r"(?:\s+#?([A-Za-z0-9_-]{1,64}))?\s*$"
EXTRA_RE = re.compile(r"^\s*(" + "|".join(EXTRA) + r")" + _ARG)


class SyntheticConsole(Console):
    def parse(self, text, snap, now, **kw):
        m = EXTRA_RE.match(text) if isinstance(text, str) and len(text) <= 200 else None
        if not m:
            return super().parse(text, snap, now, **kw)
        arg = m.group(2)
        if arg is None or not arg.isdigit():
            return {"intent": "unknown"}
        job = next((j for j in snap["jobs"] if j["job"] == int(arg)), None)
        if job is None:
            return {"intent": "not_visible", "job": int(arg)}
        if job["authorization"] != "pending" or "digest" not in job:
            return {"intent": "not_approvable", "job": job["job"]}
        return {"intent": EXTRA[m.group(1)], "job": job["job"], "snapshot": snap["snapshot"], "synthetic": True}
