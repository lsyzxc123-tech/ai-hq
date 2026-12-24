"""본사 대시보드 사이트 만들기 (AI 증권사 사이트와 같은 방식).

dashboard/data/*.json 을 비밀번호(HQ_DASHBOARD_PASSWORD)로 암호화(PBKDF2-SHA256 31만 회 + AES-GCM)해서
site_template.html 에 넣고, 화면은 page.html 을 그대로 끼워 site/index.html 을 만든다.
공개 저장소에는 암호문만 올라간다. 비밀번호가 없으면 아무것도 만들지 않고 멈춘다.

실행: python dashboard/publish.py   (먼저 python dashboard/build.py)
"""
import base64
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAMES = ["projects", "repos", "costs", "prs", "todos", "built", "decisions", "orders", "roadmap", "roadmap_dates", "roadmap_metrics", "actions_usage", "units", "costs_daily", "runs", "alerts", "merged", "tokens", "templates", "ledger", "ledger_chain", "scorecard", "project_status", "cost_unknown", "leaks"]
ITERATIONS = 310_000


def encrypt(text, password):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS).derive(password.encode())
    ct = AESGCM(key).encrypt(iv, text.encode(), None)
    b = lambda x: base64.b64encode(x).decode()
    return {"salt": b(salt), "iv": b(iv), "ct": b(ct), "it": ITERATIONS}


def stage_rows():
    """단계·관문 명부(registry/stages.json) → 자료 stages·gates. build.py 는 A2 기준선 고정 파일이라 여기서 읽는다.
    못 읽으면 빈 목록(화면은 '미수집')."""
    try:
        d = json.loads((HERE.parent / "registry" / "stages.json").read_text(encoding="utf-8"))
        stages = [{**s, "evidence": " ".join(s.get("evidence", [])), "verify": json.dumps(s.get("verify", {}), ensure_ascii=False),
                   "updated": d.get("updated", "")} for s in d["stages"]]
        import gates as gatecheck  # Phase 8: 관문별 합성·실제 증거 판정 (같은 폴더)
        envs = d.get("environments", {})
        views = {v["id"]: v for v in (gatecheck.gate_view(g, envs=envs) for g in d["gates"])}
        bad = gatecheck.errors(d)
        ready = gatecheck.readiness(d)
        rows = [{k: v for k, v in g.items() if k not in ("evidence", "checks", "required_for")} | {
            "syn": views[g["id"]]["synthetic"], "real": views[g["id"]]["real"], "appr": views[g["id"]]["approval"],
            "closable": views[g["id"]]["closable"], "checks": " ".join(g.get("checks", [])),
            "need": " ".join(g.get("required_for", [])), "fails": views[g["id"]]["history"]}
            for g in d["gates"]]
        cutover = [{"kind": "step", "step": c["step"], "name": c["name"], "state": c["state"], "may_start": c["may_start"],
                    "blocking": len(c["blocking"]), "first_run": len(c["first_run_blocking"]),
                    "exit_gaps": len(c["exit_gaps"]), "registry_errors": len(bad)} for c in ready["cutover"]] + \
                  [{"kind": "activation", "step": a["id"], "name": a["name"], "state": a["state"],
                    "may_start": a["may_activate"], "blocking": len(a["blocking"]), "first_run": 0, "exit_gaps": 0,
                    "registry_errors": len(bad)} for a in ready["activations"]]
        return {"stages": stages, "gates": rows, "cutover": cutover}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print("단계 명부 읽기 실패:", type(e).__name__)
        return {"stages": [], "gates": [], "cutover": []}


def orders_unified_rows():
    """지시 통합 목록(orders_view, 읽기 전용) → 자료 orders_unified. build.py 는 A2 기준선 고정 파일이라 여기서 읽는다.
    못 읽으면 빈 칸(None): 화면은 '미수집' 으로 두고 지시 목록을 비우지 않는다. 보관함이 없으면 빈 목록 대신 None."""
    try:
        import orders as orders_q
        import orders_view
        if not (orders_q.INBOX / "orders.jsonl").exists():
            return None
        d = orders_view.load()
        return {"items": d["items"], "ledger": d["ledger"], "at": d["at"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError) as e:
        print("지시 통합 목록 읽기 실패:", type(e).__name__)
        return None


def decision_log_rows():
    """보관함 결정 장부(읽기 전용) → 자료 decision_log. 못 읽거나 장부가 없으면 None (화면은 '미수집', 0건으로 위장 안 함)."""
    try:
        import decision_log
        d = decision_log.load()
        return None if d is None else [d]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, RecursionError) as e:
        print("결정 장부 읽기 실패:", type(e).__name__)
        return None


def approval_queue_model():
    """승인 목록 공통 읽기 모델(approval_queue, 읽기 전용) → 자료 approval_queue 와 prs 의 승인 대기 칸 기준. 못 만들면 None:
    그때는 옛 prs 자료 그대로 두되 화면이 '공통 모델 없음' 을 표시한다(빈 목록·정상으로 위장 안 함)."""
    try:
        import approval_queue
        return approval_queue.model()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, RecursionError, RuntimeError) as e:
        print("승인 목록 모델 만들기 실패:", type(e).__name__)
        return None


def gpt_reviews_rows():
    """PR 별 GPT 검토 한 줄(gpt_reviews, 읽기 전용, AI 권고일 뿐 승인 아님). 보관함이 없거나 실패하면 None → 화면은 '미수집'."""
    try:
        import gpt_reviews
        return gpt_reviews.load()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, RecursionError, RuntimeError) as e:
        print("GPT 검토 줄 만들기 실패:", type(e).__name__)
        return None


def bizscore_rows(units):
    """사업 점수표 화면 자료 (bizscore.py, 공개 칸만). build.py 는 A2 고정 파일이라 여기서 읽는다.
    못 읽으면 None (화면은 '미수집')."""
    try:
        import bizscore
        return bizscore.build(units)
    except (OSError, ValueError, KeyError, TypeError) as e:
        print("사업 점수표 읽기 실패:", type(e).__name__)
        return None


def seclive_rows():
    """증권사 실시간 화면 자료 (seclive.py, 모의 매매 전용·가격·수량 없음). build.py 는 A2 고정 파일이라 여기서 읽는다.
    못 읽거나 가림 대상 칸이 섞였으면 None (화면은 '미수집')."""
    try:
        import seclive
        m = seclive.build()
        bad = seclive.leaked_keys(m)
        if bad:
            print("증권사 화면 자료에 가림 대상 칸이 있어 뺌:", len(bad))
            return None
        return m
    except (OSError, ValueError, KeyError, TypeError) as e:
        print("증권사 화면 자료 읽기 실패:", type(e).__name__)
        return None


def main():
    pw = os.environ.get("HQ_DASHBOARD_PASSWORD", "")
    if len(pw) < 8:
        sys.exit("HQ_DASHBOARD_PASSWORD 가 없거나 8자 미만이라 멈춤")
    data = {n: json.loads((HERE / "data" / f"{n}.json").read_text(encoding="utf-8")) for n in NAMES}
    data.update(stage_rows())
    aq = approval_queue_model()
    if aq is not None:
        import approval_queue
        data["prs"] = approval_queue.merge_into_prs(data.get("prs"), aq)
        data["approval_queue"] = [aq]
    dl = decision_log_rows()
    if dl is not None:
        data["decision_log"] = dl
    gr = gpt_reviews_rows()
    if gr is not None:
        data["gpt_reviews"] = [gr]
    ou = orders_unified_rows()
    if ou is not None:
        data["orders_unified"] = [ou]
    bs = bizscore_rows(data.get("units") or [])
    if bs is not None:
        data["bizscore"] = [bs]
    sl = seclive_rows()
    if sl is not None:
        data["seclive"] = [sl]
    # 보기 전용 (2026-12-06): 실행·승인 토큰은 암호문에도 넣지 않는다. 자료에 토큰 이름 칸이 생기면 게시를 멈춘다
    bad = [k for k in data if k.lower() == "token" or k.lower().endswith("_token")]  # 'tokens'(만료일 표)는 값이 없어 괜찮음
    if bad:
        sys.exit(f"자료에 토큰 칸이 있어 멈춤: {bad}")
    payload = json.dumps(encrypt(json.dumps(data, ensure_ascii=False), pw))
    page = (HERE / "page.html").read_text(encoding="utf-8")
    html = (HERE / "site_template.html").read_text(encoding="utf-8")
    # 화면을 먼저 넣고 암호문은 마지막에 넣는다 (화면 글자가 암호문 자리를 건드리지 않게)
    html = html.replace("<!--__PAGE__-->", page).replace("/*__PAYLOAD__*/null", payload)
    out = HERE.parent / "site"
    out.mkdir(exist_ok=True)
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / ".nojekyll").write_text("")
    print(f"site/index.html {len(html):,} bytes")


if __name__ == "__main__":
    main()
