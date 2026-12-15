"""기억 #315 → 업무 흐름 연결 어댑터 (순수 함수·메모리 안 상태, 파일·네트워크 쓰기 0, 운영 연결 0).

입력 4종(모두 읽기 전용 목록): 결정 기록 줄 · 보고서 [(이름, 본문)] · 미해결 문제 줄 · 교훈(등급 칸 포함).
출력 2종:
- plan_context(작업 설명): 업무 분해·비서실장이 작업 시작 전에 보는 참고 자료 (현재 결정·유사 과거 실패·충돌·보류).
- handoff_packet(프로젝트 낱말): 새 AI 세션 인수인계 묶음.
모든 출력은 data_only·authority 'none' 이고 민감 값은 가려서만 나간다. 기억 문장 ≠ 실행 권한.
"""
import re

from .memory_index import AUTHORITY, Index, decision_states, grade, handoff, promote_gate, redact, sensitive_kinds, serve

DEC_FIELDS = ("ruling", "scope", "excluded", "conditions", "execution_result")


# 내보낼 필드 허용 목록 (GPT 검토 보완): 여기에 없는 칸은 어떤 출력에도 나가지 않는다. 결정 줄의 자유 글 칸
# (source_doc·actor·conditions 등)은 원본에 있어도 나가지 않고, 나가는 글은 subject·ruling 뿐(가림 처리 뒤, 200자).
EXPORT = {
    "plan_context": {"authority", "data_only", "decisions", "failures", "reports", "lessons", "needs_human_review", "lessons_guidance_only"},
    "decisions": {"id", "score", "subject", "bound"}, "failures": {"id", "score"}, "reports": {"id", "score"}, "lessons": {"id", "score", "grade"},
    "handoff": {"authority", "data_only", "current", "superseded", "needs_bind", "open_issues", "review_lessons", "open_holds"},
    "open_holds": {"id", "order_id", "task", "unit", "state_text"},
    "current": {"id", "uid", "subject", "ruling", "bound"},
}


def export(view, name):
    """허용 목록에 없는 키는 버린다(중첩 포함). 모르는 이름이면 거부."""
    if name not in EXPORT:
        raise ValueError("unknown export view")
    out = {k: v for k, v in view.items() if k in EXPORT[name]}
    for key in ("decisions", "failures", "reports", "lessons", "current", "open_holds"):
        if key in out and out[key] and isinstance(out[key][0], dict):
            out[key] = [{k: v for k, v in it.items() if k in EXPORT[key]} for it in out[key]]
    return out


class MemoryBridge:
    def __init__(self, decisions=(), reports=(), issues=(), lessons=(), now=0):
        self.now = now
        latest = {}
        for r in decisions:                    # 같은 id(흐름 줄은 order+task 로 고정) = 늦은 줄이 이긴다 (취소·재시도 뒤 상태)
            if r["id"] not in latest or str(r["at"]) >= str(latest[r["id"]]["at"]):
                latest[r["id"]] = r
        self.decisions = list(latest.values())
        self.state = decision_states(self.decisions)
        docs, tags, self.kind = {}, {}, {}
        for r in self.decisions:
            if self.state[r["id"]] != "CURRENT":
                continue                       # 정정·폐기된 원본은 검색 대상에서 뺀다 (읽는 쪽 판정)
            i = "dec:" + r["id"]
            docs[i] = redact(" ".join(str(r.get(f, "")) for f in DEC_FIELDS))   # 제목은 색인 안 함(질의로 쓰임)
            self.kind[i] = "decision"
        for name, body in reports:
            i = "rep:" + name
            docs[i] = redact(body)
            self.kind[i] = "report"
        for n, line in enumerate(issues):
            i = "iss:%d" % n
            docs[i] = redact(line)
            self.kind[i] = "failure"
        self.grades = {}
        for l in lessons:
            i = "les:" + l["id"]
            docs[i] = redact(l.get("text", ""))
            self.kind[i] = "lesson"
            self.grades[i] = grade(l)
        self.served = serve(list(lessons), now)
        self.index = Index(docs, tags)
        self.docs = docs

    def plan_context(self, task, k=5, floor=0.12):
        """작업 설명 → 참고 자료. 입력에서 시작해 결과로 작업 범위를 넓히지 않는다."""
        hits = [(s, i) for s, i in self.index.query(task, k) if s >= floor]
        out = {"authority": AUTHORITY, "data_only": True, "decisions": [], "failures": [], "reports": [], "lessons": []}
        for s, i in hits:
            kind = self.kind[i]
            item = {"id": i, "score": s}
            if kind == "decision":
                row = next(r for r in self.decisions if "dec:" + r["id"] == i)
                item.update(subject=redact(str(row["subject"])), bound="bind" in row)
                out["decisions"].append(item)
            elif kind == "lesson":
                item["grade"] = self.grades.get(i, "HYPOTHESIS")
                out["lessons"].append(item)
            else:
                out[kind + "s"].append(item)
        out["needs_human_review"] = [d["id"] for d in out["decisions"] if not d["bound"]]   # 구조 칸 없는 결정은 근거로 못 씀
        out["lessons_guidance_only"] = [i for i in self.served["guidance"] if "les:" + i in {x["id"] for x in out["lessons"]}]
        return export(out, "plan_context")

    def handoff_packet(self, words, limit=10):
        h = handoff(self.decisions, words, limit)
        h["open_issues"] = [i for i, k in self.kind.items() if k == "failure" and any(w in self.docs[i] for w in words)][:limit]
        h["review_lessons"] = self.served["review"]
        # 새 세션이 꼭 알아야 하는 것: 사람 확인이 필요한 흐름 줄(결과 불확실·검토 실패·예산 보류). 가장 늦은 상태만.
        h["open_holds"] = [{"id": r["id"], "order_id": r["order_id"], "task": r["task"], "unit": r.get("scope", ""),
                            "state_text": redact(str(r["ruling"]).split(":")[0])}
                           for r in sorted(self.decisions, key=lambda x: str(x["at"]))
                           if r.get("source") == "flow" and r.get("needs_human")]
        return export(h, "handoff")

    def all_output_clean(self, packet):
        """내보낼 묶음에 민감 값이 남았는지 점검 (종류 목록, 빈 목록이 정상)."""
        import json
        return sensitive_kinds(json.dumps(packet, ensure_ascii=False))


def parse_known_issues(md):
    """docs/KNOWN_ISSUES.md 표 줄 → 문자열 목록 (머리·구분선 제외)."""
    return [l.strip() for l in md.splitlines() if l.startswith("| 20")]


FLOW_SCHEMA = "flow/v1"
FLOW_LEVELS = ("SYNTHETIC", "INTEGRATION", "MERGED", "OPS_CONNECTED", "OPS_VERIFIED")
_FLOW_STATES = {"DONE": "완료", "FAILED": "실패", "REJECTED": "승인 거절", "BLOCKED": "막힘", "APPROVAL_REQUIRED": "승인 대기",
                "CANCELLED": "취소", "HOLD_BUDGET": "예산 보류", "HOLD_UNCERTAIN": "결과 불확실(사람 정산 필요)",
                "NOT_SUBMITTED": "제출 안 함", "REVIEW_FAILED": "독립 검토 실패",
                "HOLD_DEPENDENCY": "선행 업무 보류로 멈춤(선행만 확인)"}
# 다음 세션이 꼭 알아야 하는 상태: 기록 줄에 사람 확인 표시를 붙인다 (자동 재시도·재실행 근거 아님)
NEEDS_HUMAN = frozenset({"HOLD_UNCERTAIN", "REVIEW_FAILED", "HOLD_BUDGET"})


def flow_memory_row(order_id, task, at, level="SYNTHETIC"):
    """계약 flow/v1 ⑦ 기억 기록: 흐름 보고의 업무 1건 → 결정 줄. 민감 값은 가리고, 가린 뒤에도 승격 관문이
    막으면 None(기록 안 함). 이 줄은 근거·권한이 아니라 기록이다(authority 칸 없음 = 읽는 쪽이 none 으로 취급)."""
    if level not in FLOW_LEVELS:
        raise ValueError("unknown level")
    state = task.get("state", "")
    if state not in _FLOW_STATES:
        return None                      # 알 수 없는 상태는 기록하지 않음(fail closed)
    summary = redact(str(task.get("reason", "")) or _FLOW_STATES[state])
    if not promote_gate(summary)["allowed"]:
        return None
    return {"id": "F-%s-%s" % (order_id, task["task"]), "at": at, "subject": redact(str(task.get("title", task["task"]))),
            "scope": str(task.get("unit", "")), "ruling": _FLOW_STATES[state] + ": " + summary,
            "source": "flow", "needs_human": state in NEEDS_HUMAN, "order_id": order_id, "task": task["task"], "level": level}
