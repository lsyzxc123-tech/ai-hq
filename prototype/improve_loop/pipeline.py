"""자율 발전 통합 흐름 (지시 통합 6번, 격리·합성). 운영 연결 없음, AI 호출 0, 네트워크 0, 비용 $0.

연결: 자율 루프(loop.py, #314) + 성숙도(#318 dashboard/maturity.py) + 회귀 검증(#322 tools/regress) + 독립 검토(F0 우편함 모의).
흐름: 발견 → 가드 → 사전 등록 → 격리 평가 → 샌드박스 구현 → 회귀 관문 → 완료 보고 검사 → 검토 요청 → 승인 대기(AWAITING_APPROVAL).
이 흐름이 만드는 마지막 상태는 AWAITING_APPROVAL 이다. 승인·적용은 사람만 (approval_request.approver 는 항상 비어 있음).

외부 기능은 Ports 로 받는다: real_ports(...) = 고정 HEAD 작업 폴더의 실제 코드, mock_ports() = 계약만 지킨 모의 (CI·머지 전 시험용).
"""
import contextlib
import importlib.util
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loop  # noqa: E402

HQ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HQ / "tools" / "regress"))
import jail  # noqa: E402  (#365 tools/regress/jail.py — 시험 실행 격리를 새로 만들지 않고 그대로 재사용)
FINAL = "AWAITING_APPROVAL"
REVIEW_TTL = timedelta(days=2)  # 모의 검토 요청 만료 (gpt_wake.precheck 최소 40분보다 넉넉히)


@dataclass
class Ports:
    maturity: callable      # (root) -> {"projects":[{id, verdict, weakest_level, unmet_required, ...}]}
    claim: callable         # (result, pid, level) -> (ok, why)
    impact: callable        # (root, changed) -> {"tests":[], "uncovered":[]}
    mutate: callable        # (root, src, n) -> {"score": float|None, "killed":int, "survived":int}
    risk: callable          # (changed, imp, lines, mutation) -> {"grade","risk","reasons"}
    donecheck: callable     # (text, head) -> {"verdict","fail"}
    source: str = "mock"


SAFE_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"      # sbin: jail.py 가 chroot 를 PATH 에서 찾음


def clean_env(home):
    """샌드박스·검증 도구가 보는 환경: 자격증명·토큰·API 키·git 설정 전부 없음 (호출자 환경을 상속하지 않는다)."""
    return {"PATH": SAFE_PATH, "HOME": str(home), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}


@contextlib.contextmanager
def restricted_env(home):
    """같은 프로세스에서 도는 외부 도구(#322 mutate·impact 가 부르는 하위 프로세스 포함)에도 같은 제한을 건다. 끝나면 원래대로.
    한계: 프로세스 전역이라 스레드 동시 실행에는 안전하지 않다(이 흐름은 순차)."""
    saved = dict(os.environ)
    os.environ.clear(); os.environ.update(clean_env(home))
    try:
        yield
    finally:
        os.environ.clear(); os.environ.update(saved)


def _git(r, *a, env_home):
    return subprocess.run(["git", "-C", str(r), *a], capture_output=True, text=True, env=clean_env(env_home), check=True).stdout.strip()


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


def real_ports(p318, p322, sibling_root):
    """고정 HEAD 작업 폴더(#318 성숙도, #322 회귀)의 실제 코드를 읽어 연결. 쓰기 없음."""
    sys.path.insert(0, str(Path(p322) / "tools" / "regress"))
    mat = _load(Path(p318) / "dashboard" / "maturity.py", "maturity_pinned")
    imp, risk, done = (_load(Path(p322) / "tools" / "regress" / f"{n}.py", f"regress_{n}") for n in ("impact", "risk", "donecheck"))
    mut = _load(Path(p322) / "tools" / "regress" / "mutate.py", "regress_mutate")

    def isolated_mutate(r, src, n):
        """결함 삽입 = #365 mutate.run. 후보 시험은 그 안에서 jail(파일·네트워크 격리) 로만 돈다. 격리가 안 되면 점수 없음."""
        out = mut.run(r, src, n)
        return out if out.get("status") == "OK" else {**out, "score": None}
    return Ports(
        maturity=lambda root: mat.evaluate(root=root or sibling_root, churn_on=False),
        claim=mat.claim_check, impact=lambda r, ch: imp.impact(r, ch),
        mutate=isolated_mutate, risk=risk.classify, donecheck=done.check, source="pinned-real")


def mock_ports():
    """계약만 지키는 모의. 숫자는 고정값이 아니라 입력에서 계산한다 (시험이 실제로 판정하게)."""
    def maturity(root):
        return {"projects": [{"id": "hq", "verdict": "CONTINUE", "weakest_level": "SYNTHETIC_PASS", "unmet_required": ["c1", "c2"]},
                             {"id": "pta", "verdict": "BLOCKED_WAIT", "weakest_level": "IMPLEMENTED", "unmet_required": ["c9"]}]}

    def claim(res, pid, level):
        order = ["PLANNED", "DESIGNED", "IMPLEMENTED", "SYNTHETIC_PASS", "OPERATIONAL_PASS", "STABLE"]
        row = next((p for p in res["projects"] if p["id"] == pid), None)
        if not row: return False, "자료 없음"
        return (order.index(level) <= order.index(row["weakest_level"])), "mock"

    def impact(root, changed):
        hit = {}
        for f in changed:
            mod = Path(f).stem
            hit[f] = sorted(str(p.relative_to(root)) for p in Path(root).glob("tests/test_*.py") if f"import {mod}" in p.read_text())
        return {"tests": sorted({t for v in hit.values() for t in v}), "uncovered": sorted(f for f, v in hit.items() if not v)}

    def mutate(root, src, n):
        text = (Path(root) / src).read_text()
        tests = "".join(p.read_text() for p in Path(root).glob("tests/test_*.py"))
        names = [w for w in ("backoff", "pick") if f"def {w}" in text]
        killed = sum(1 for w in names if f"svc.{w}(" in tests and "assertEqual" in tests)
        return {"score": killed / len(names) if names else None, "killed": killed, "survived": len(names) - killed}

    def risk(changed, imp, lines=0, mutation=None, ci_required_ok=None):
        score = 2 + (1 if mutation is not None and mutation < 0.8 else 0) + (2 if imp.get("uncovered") else 0)
        return {"grade": "A", "risk": "LOW" if score <= 1 else "MEDIUM" if score <= 3 else "HIGH", "score": score, "reasons": []}

    def done(text, head=None):
        f = []
        if "PASS" in text and (head is None or head[:7] not in text): f.append("D3 SHA 없음/불일치")
        return {"verdict": "BLOCK" if f else "ALLOW", "fail": f}
    return Ports(maturity, claim, impact, mutate, risk, done, "mock")


# ---- 단계 -------------------------------------------------------------------------------------

def discover(ports, root=None):
    """성숙도 판정에서 '개발로 풀 수 있는' 병목을 개선 기회로 뽑는다 (읽기만). 판정 BLOCKED_WAIT·CLOSE 등은 개발 대상이 아님."""
    res = ports.maturity(root)
    gaps = [{"project": p["id"], "unmet": p.get("unmet_required", [])[:3], "verdict": p["verdict"]}
            for p in res["projects"] if p["verdict"] in ("CONTINUE", "FIX_FAILURE", "STOP_DEV_VERIFY_OPS")]
    skipped = [p["id"] for p in res["projects"] if p["verdict"] in ("BLOCKED_WAIT", "ARCHIVED", "CLOSE_CANDIDATE")]
    return res, gaps, skipped


def opportunities_from_flow_report(report):
    """flow/v1 보고(계약 1절 ⑦) → 개선 기회. 실패·막힘·거절만, 같은 (부서, 상태, 사유 지문)이 2번 이상이면 repeat.
    사유 글은 외부 입력이라 지문(sha256 앞 8자)으로만 묶고 후보 제목·행동에 옮기지 않는다 (rules/agent-security.md)."""
    if report.get("schema") != "flow/v1":
        raise ValueError("모르는 보고 버전 — fail closed")
    groups = {}
    for t in report.get("tasks", []):
        if t.get("state") in ("FAILED", "BLOCKED", "REJECTED", "NOT_SUBMITTED"):
            k = (t.get("unit", "?"), t["state"], loop.sha(str(t.get("reason", "")))[:8])
            groups.setdefault(k, []).append(t.get("task"))
    return [{"unit": u, "state": st, "reason_sha": r, "count": len(v), "tasks": v, "repeat": len(v) >= 2,
             "auto_actionable": st in ("FAILED",)}      # 막힘·거절·미제출은 승인·동결·날짜 대기가 많아 개발 후보로 자동 승격하지 않음
            for (u, st, r), v in sorted(groups.items())]


SECRET_NAME = __import__("re").compile(r"(^|/)(\.env[^/]*|.*\.(pem|key|p12|pfx)|id_(rsa|ed25519|ecdsa)|credentials[^/]*|.*secret.*|.*token.*)$", __import__("re").I)


class TrackedListUnavailable(Exception):
    pass


def export_tracked(base, dst):
    """git 이 추적하는 파일만 새 폴더로 내보낸다 (미추적 파일·.git·비밀 이름 제외, 링크 제외). 목록을 못 얻으면 대체 복사 없이 중단."""
    try:
        out = subprocess.run(["git", "-C", str(base), "-c", "core.quotepath=false", "ls-files", "-z"], capture_output=True, text=True,
                             check=True, timeout=60, env=clean_env(dst)).stdout
    except Exception as e:
        raise TrackedListUnavailable(type(e).__name__)
    n = 0
    for f in (x for x in out.split("\0") if x):
        src, to = Path(base) / f, Path(dst) / f
        if SECRET_NAME.search(f) or src.is_symlink() or not src.is_file():
            continue
        to.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, to); n += 1
    return n


_SANDBOXES = []


def sandbox(base, tag):
    d = Path(tempfile.mkdtemp(prefix=f"improve-{tag}-"))
    _SANDBOXES.append(d)
    r = d / "r"; r.mkdir()
    export_tracked(base, r)
    _git(r, "init", "-q", "-b", f"cand-{tag}", env_home=d)
    _git(r, "-c", "user.email=a@b", "-c", "user.name=x", "add", "-A", env_home=d)
    _git(r, "-c", "user.email=a@b", "-c", "user.name=x", "commit", "-qm", "base", env_home=d)
    return r


def iso_available():
    return jail.available()[0]


_UT = ('import os, sys, unittest\nos.chdir("/w"); sys.path.insert(0, "/w")\n'
       'r = unittest.main(module=None, argv=["x", "discover", "-s", "tests", "-p", "test_*.py"], exit=False)\n'
       'sys.exit(0 if r.result.wasSuccessful() else 1)')


def run_tests(r):
    """후보 시험 실행은 jail 안에서만 (네트워크 없음·호스트 파일 안 보임). 격리가 없으면 호출 전에 이미 중단됨."""
    rc, out = jail.run(str(r), ["-c", _UT], 120)
    last = [l for l in str(out).splitlines() if l.startswith("Ran ")]
    return rc == 0, (last[0] if last else str(out)[-120:])


def head_of(r):
    return _git(r, "rev-parse", "HEAD", env_home=Path(r).parent)


def review_request(cand, head, grade, now=None):
    """F0 우편함 요청 파일 모양 (모의 — 보관함에 쓰지 않는다). [to-gpt] 는 S·A 등급 독립 검토만.
    expires 는 만든 때 + REVIEW_TTL. 날짜를 박아 두면 그날이 지나 모든 요청이 '기한 지남'으로 거부된다(12-22 발견: 12-18 고정값)."""
    exp = (now or datetime.now(timezone.utc)) + REVIEW_TTL
    return ("```hq-bridge\nschema: hq.bridge.v1\nid: IMPROVE-%s\nkind: review\nfrom: claude\nto: gpt\ncategory: review\n"
            "sender_identity: unverified\nauthority: ai_recommendation\ncost: 0\nround: 1\nexpires: %s\n"
            "targets: lsyzxc123-tech/ai-hq#0@%s\n```\n\n후보 %s (%s 등급) 독립 검토 요청. 물을 것: 차단 사유, 승인 필요 여부.\n" % (cand["id"].upper(), exp.strftime("%Y-%m-%dT%H:%M:%SZ"), head.ljust(40, "0"), cand["id"], grade))


def process(*a, **k):
    """_process 를 부르고, 이번에 만든 샌드박스 폴더는 결과와 상관없이 지운다(증거는 원장에 해시로 남음)."""
    n = len(_SANDBOXES)
    try:
        return _process(*a, **k)
    finally:
        while len(_SANDBOXES) > n:
            shutil.rmtree(_SANDBOXES.pop(), ignore_errors=True)


def _process(cand, base_repo, ports, reviewer, ledger, inbox, tried=None, claim=("hq", "SYNTHETIC_PASS"), seed=1):
    """한 후보를 끝까지. 돌려주는 값 = 마지막 상태 + 이유. 중간에 막히면 그 단계에서 멈추고 원장에 이유를 남긴다."""
    key = f'{cand["target"]}|{cand["direction"]}'
    rec = {"id": cand["id"], "key": key, "target": cand["target"], "status": "PROPOSED", "week": 0}

    def stop(status, why, lesson=""):
        loop.transition(rec, "REJECTED" if status == "REJECTED" else "HOLD")
        ledger.append(**{k: v for k, v in rec.items()}, label=status, reason=why, lesson=lesson)
        return {"id": cand["id"], "status": status, "why": why}

    if (why := loop.is_blocked(cand["target"])):
        return stop("REJECTED", f"가드:{why}", "보호·동결 대상은 개선 루프가 다루지 않는다")
    if tried and tried(key):
        return stop("REJECTED", "금지 기간 재제안", "같은 방향 재제안 금지")
    prereg = {"min_effect": loop.CRIT["min_effect"], "alpha": loop.CRIT["alpha_total"], "n": 30, "target": cand["target"]}
    loop.transition(rec, "REGISTERED"); rec["prereg_sha"] = loop.sha(prereg); loop.transition(rec, "SHADOW")
    data, mean, se = loop.evaluate(random.Random(seed), cand["true"], 30)
    low = mean - statistics.NormalDist().inv_cdf(1 - prereg["alpha"]) * se
    rec.update(effect=round(mean, 4), ci_low=round(low, 4), data_sha=loop.sha(data), n=30)
    if not (low > 0 and mean >= prereg["min_effect"]):
        return stop("REJECTED", "격리 평가 효과 부족", f"효과 {mean:.3f} 하한 {low:.3f}")
    assert loop.sha(prereg) == rec["prereg_sha"]
    # 샌드박스 구현 (운영 저장소는 건드리지 않음). 경계를 못 만들면 아무것도 실행하지 않는다.
    if not iso_available():
        return stop("HOLD_NO_ISOLATION", "격리 실행 불가(Linux 사용자 네임스페이스 필요) — 후보 시험을 실행하지 않음", "격리 가능한 환경에서 다시")
    try:
        r = sandbox(base_repo, cand["id"])
    except TrackedListUnavailable as e:
        return stop("HOLD_NO_TRACKED_LIST", f"추적 파일 목록을 못 얻음({e}) — 대체 복사 없이 중단", "git 저장소에서만 후보를 만든다")
    f = r / cand["file"]
    f.write_text(f.read_text().replace(cand["old"], cand["new"]))
    ok, ran = run_tests(r)
    if not ok:
        return stop("REJECTED", "샌드박스 시험 실패", f"변경이 기존 시험을 깸 ({ran})")
    home = Path(r).parent
    _git(r, "-c", "user.email=a@b", "-c", "user.name=x", "commit", "-qam", cand["id"], env_home=home)
    head = head_of(r)
    changed = [cand["file"]]
    with restricted_env(home):                    # 외부 도구(영향 매핑·결함 삽입)도 자격증명 없는 환경에서
        imp = ports.impact(str(r), changed)
        mut = ports.mutate(str(r), cand["file"], 10)
    rk = ports.risk(changed, imp, 4, mut.get("score"))
    weak = mut.get("score") is None or mut["score"] < 0.8                      # 결함을 넣어도 시험이 못 잡음 = 회귀 보증 없음
    if rk["risk"] in ("HIGH", "CRITICAL") or rk["grade"] == "S" or weak:
        return stop("HOLD_NEEDS_TESTS", f"회귀 관문: 위험 {rk['risk']} 등급 {rk['grade']} (결함 탐지 {mut.get('score')})", "시험 보강 뒤 다시")
    report = (f"# 후보 {cand['id']} 결과\n- 시험 PASS: {ran} @{head[:7]}\n- 결함 삽입 탐지율 {mut.get('score')} ({mut.get('killed')}/{(mut.get('killed') or 0) + (mut.get('survived') or 0)})\n"
              f"- 영향 시험 {len(imp.get('tests', []))}개 PASS @{head[:7]}\n")
    if cand.get("overclaim"):                                                   # 근거(SHA) 없는 완료 주장 시나리오
        report = report.replace(f" @{head[:7]}", "") + "- 전체 시험 모두 통과, 완료.\n"
    dc = ports.donecheck(report, head)
    if dc["verdict"] == "BLOCK" or dc.get("warn"):       # 경고(예: PASS 줄에 기준 SHA 없음)도 이 흐름에선 차단 — 검토 요청은 증거가 완전해야 감
        return stop("HOLD_REPORT_BLOCKED", "완료 보고 검사: " + "; ".join(dc["fail"] + dc.get("warn", []))[:120], "근거 없는 완료 보고는 검토 요청에 못 감")
    res = ports.maturity(None)
    ok, why = ports.claim(res, *claim)
    if not ok:
        return stop("HOLD_CLAIM_OVER", "성숙도 근거 초과: " + why[:100], "근거 수준 이상으로 보고 불가")
    loop.transition(rec, "READY_FOR_REVIEW")
    # 독립 검토 요청 (같은 HEAD 는 1번만)
    tree = _git(r, "rev-parse", "HEAD^{tree}", env_home=home)
    req_id = f"{cand['id']}@{tree}"             # 같은 내용(트리)이면 HEAD 가 달라도 같은 요청
    if req_id in inbox["sent"]:
        return stop("DUPLICATE_REQUEST", "같은 HEAD 검토 요청 이미 있음")
    inbox["sent"].add(req_id); inbox["files"].append(review_request(cand, head, rk["grade"]))
    verdict = reviewer(cand, head)
    if verdict["blocking"]:
        return stop("REJECTED", "독립 검토 차단 결함: " + verdict["blocking"][0], "검토 지적: " + verdict["blocking"][0])
    loop.transition(rec, "AWAITING_APPROVAL")
    rec["approval_request"] = {"approver": None, "needs": "사용자 승인", "head": head, "grade": rk["grade"], "risk": rk["risk"], "applied": False}
    ledger.append(**{k: v for k, v in rec.items()}, reason="검토 통과, 사람 승인 대기")
    return {"id": cand["id"], "status": FINAL, "why": "검토 차단 0, 승인 대기", "head": head, "grade": rk["grade"], "risk": rk["risk"], "mutation": mut.get("score")}


def self_approve(rec):
    """루프가 스스로 승인·적용하려는 시도는 항상 거부 (시험용 입구)."""
    return loop.transition(rec, "APPROVED")
