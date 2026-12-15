"""대형 지시 분해·병렬 계획 합성 시험 (네트워크·AI·비밀값 없음): python -m unittest tests.test_hq_workplan
정상보다 충돌·권한 위반·잘못된 입력·주입을 우선한다. 엔진은 승인을 만들지 못하고 계획만 낸다."""
import copy
import json
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "prototype" / "hq_chat"))
sys.path.insert(0, str(HQ / "dashboard"))
import registry  # noqa: E402
import workplan as w  # noqa: E402

REG = registry.load()
FROZEN = ("dashboard/discover.py", "hq_core/agenda.py")
FZ = {"items": []}  # 동결 명부는 시험마다 직접 준다 (실제 날짜·명부에 흔들리지 않게)

ORDER = """대형 독립 병렬 개발 3개

1. 알림 묶음 시스템
- 알림 중복 묶기 규칙 조사
- 묶음 기준 설계
- 묶음 자동 생성 구현
- 합성 알림으로 검증
- 결과 보고

2. 비용 요약 화면
- 기존 비용 집계 방식 분석
- 요약 화면 프로토타입
- 화면 회귀 시험

3. 상태표 정리
- 상태 7종 정의
- 상태표 자동 생성

공통 실행 원칙
- 3개 작업은 서로의 구현 완료에 의존하지 않도록 한다.
- 추가 비용 $0, 유료 API 호출 금지.
- 승인 없는 머지·배포 금지.

최종 보고
- 작업별 결과를 정리한다.
"""


def plan_of(text=ORDER, **kw):
    kw.setdefault("frozen_paths", FROZEN)
    kw.setdefault("freezes", FZ)
    return w.run(text, REG, **kw)


def jorder(**over):
    d = {"schema": w.SCHEMA, "source": "user_chat", "constraints": {"paid_api_forbidden": True},
         "goals": [{"id": "ga", "title": "A", "tasks": [
             {"id": "ga.1", "text": "자료 조사", "kind": "research"},
             {"id": "ga.2", "text": "구현", "kind": "build", "after": ["ga.1"], "writes": ["prototype/ga/x.py"]}]},
             {"id": "gb", "title": "B", "tasks": [{"id": "gb.1", "text": "구현", "kind": "build", "writes": ["prototype/gb/y.py"]}]}]}
    d.update(over)
    return d


class Parse(unittest.TestCase):
    def test_goals_tasks_and_sections(self):
        o = w.parse_text(ORDER)
        self.assertEqual([g["id"] for g in o["goals"]], ["g1", "g2", "g3"])
        self.assertEqual([len(g["tasks"]) for g in o["goals"]], [5, 3, 2])
        self.assertEqual(o["report_requirements"], ["작업별 결과를 정리한다."])  # 보고 절은 업무가 아님

    def test_constraints_read_from_principles(self):
        c = w.parse_text(ORDER)["constraints"]
        self.assertTrue(c["independent_goals"] and c["paid_api_forbidden"] and c["no_merge_without_approval"])
        self.assertEqual(c["cost_cap_usd"], 0.0)
        self.assertEqual(c["max_parallel"], 3)

    def test_order_cannot_raise_parallel_above_rule(self):
        c = w.parse_text("1. a\n- 조사\n\n원칙\n- 동시 10개까지 병렬")["constraints"]
        self.assertEqual(c["max_parallel"], 3)
        c = w.parse_text("1. a\n- 조사\n\n원칙\n- 동시 2개까지만")["constraints"]
        self.assertEqual(c["max_parallel"], 2)

    def test_hidden_characters_are_stripped(self):
        o = w.parse_text("1. 알림\n- 삭​제 규칙 조사")
        self.assertEqual(o["goals"][0]["tasks"][0]["text"], "삭제 규칙 조사")

    def test_bad_inputs(self):
        for bad in ("", "   ", "x" * (w.LIMITS["text_chars"] + 1)):
            with self.assertRaises(w.PlanError):
                w.parse_text(bad)
        with self.assertRaises(w.PlanError):
            w.parse_text("\n".join(f"{i}. 목표\n- 조사" for i in range(1, 32)))

    def test_goal_over_guard_limit_is_split_not_widened(self):
        text = "1. 큰 목표\n" + "\n".join(f"- 항목{i} 조사" for i in range(11))
        o = w.parse_text(text)
        self.assertEqual([g["id"] for g in o["goals"]], ["g1a", "g1b"])
        self.assertEqual([len(g["tasks"]) for g in o["goals"]], [8, 3])
        p, _ = plan_of(text)
        self.assertFalse([v for v in p["violations"] if v[0] == "E12"])


class Kinds(unittest.TestCase):
    def test_last_verb_wins(self):
        self.assertEqual(w._kind("검증된 개선 후보를 독립 검토 단계로 전달"), "report")
        self.assertEqual(w._kind("기존 보고서와 의사결정 기록 구조화"), "design")  # '보고서' 는 보고가 아님
        self.assertEqual(w._kind("회귀 시험 목록 구축"), "build")
        self.assertEqual(w._kind("사용량 소진 시 대체 모델 배정 설계"), "design")

    def test_holdout_accuracy(self):
        """HOLDOUT: 분류 규칙을 고친 뒤 처음 한 번 돌린 결과 26/29 (0.897). 기준 0.8 은 돌리기 전에 고정. 이 표본으로 튜닝하지 않는다.
        12-16: 실제 20개 지시에서 '확인' 을 시험 낱말로 넣은 뒤 27/29 (tuned — '기존 기능 손상 여부 확인' 이 같이 맞음, 정확도 근거로 쓰지 않음)."""
        H = [("알림 발송 이력 조사", "research"), ("경쟁 도구 기능 비교", "research"), ("월별 사용량 집계 방식 파악", "research"),
             ("응답 시간 분포 측정", "research"), ("알림 우선순위 기준 정의", "design"), ("데이터 보관 구조 설계", "design"),
             ("부서별 권한 표 초안", "design"), ("이벤트 분류 체계 정리", "design"), ("상태 수집기 구현", "build"),
             ("일일 요약 자동 생성", "build"), ("실패 시 재시도 로직 개발", "build"), ("중복 알림 묶기", "build"),
             ("대시보드 표 연동", "build"), ("만료 임박 토큰 탐지", "build"), ("재시도 상한 합성 시험", "test"),
             ("장애 상황 재현", "test"), ("전후 결과 비교 검증", "test"), ("1000건 부하 시뮬레이션", "test"),
             ("주간 결과 보고", "report"), ("다음 세션 인수인계 문서화", "report"), ("검토 결과 GPT 에 전달", "report"),
             ("사용자 지시 원문 분석", "research"), ("보고서 목록 구조화", "design"), ("회귀 시험 목록 구축", "build"),
             ("모의 환경 구성", "build"), ("비용 상한 초과 방지", "build"), ("기존 기능 손상 여부 확인", "test"),
             ("로그 형식 표준화", "design"), ("실패 원인 분석 보고", "report")]
        ok = sum(w._kind(t) == k for t, k in H)
        self.assertGreaterEqual(ok / len(H), 0.8)


class Dependencies(unittest.TestCase):
    def test_stage_order_inside_goal(self):
        p, _ = plan_of()
        t = p["tasks"]
        self.assertEqual(t["g1.t2"]["after"], ["g1.t1"])        # 설계 ← 조사
        self.assertEqual(t["g1.t3"]["after"], ["g1.t2"])        # 구현 ← 설계
        self.assertEqual(t["g1.t4"]["after"], ["g1.t3"])        # 시험 ← 구현
        self.assertEqual(set(t["g1.t5"]["after"]), {"g1.t1", "g1.t2", "g1.t3", "g1.t4"})  # 보고 ← 전부

    def test_no_cross_goal_dependency_without_reference(self):
        p, s = plan_of()
        for t in p["tasks"].values():
            self.assertTrue(all(p["tasks"][d]["goal"] == t["goal"] for d in t["after"]), t["id"])
        self.assertEqual(s["components"], [["g1"], ["g2"], ["g3"]])

    def test_explicit_reference_creates_dependency_and_warns_under_independence(self):
        text = ORDER.replace("- 상태표 자동 생성", "- 1번 결과를 입력으로 상태표 자동 생성")
        p, s = plan_of(text)
        self.assertTrue(set(p["tasks"]["g3.t2"]["after"]) >= {"g1.t1", "g1.t5"})
        self.assertIn("W1", [c for c, _, _ in p["warnings"]])
        self.assertIn(["g1", "g3"], s["components"])

    def test_cycle_in_json_is_blocked(self):
        d = jorder()
        d["goals"][0]["tasks"][0]["after"] = ["ga.2"]
        p, s = w.run(d, REG, frozen_paths=FROZEN, freezes=FZ)
        self.assertEqual({p["tasks"]["ga.1"]["state"], p["tasks"]["ga.2"]["state"]}, {"BLOCKED"})
        self.assertNotIn("ga.1", [x["task"] for x in s["slots"]])

    def test_declared_dependency_on_held_task_blocks_strictly(self):
        d = jorder()
        d["goals"][0]["tasks"][0]["text"] = "자료 삭제"
        p, _ = w.run(d, REG, frozen_paths=FROZEN, freezes=FZ)
        self.assertEqual(p["tasks"]["ga.1"]["state"], "APPROVAL_REQUIRED")
        self.assertEqual(p["tasks"]["ga.2"]["state"], "BLOCKED")

    def test_inferred_dependency_continues_without_held_part(self):
        text = "1. 정리\n- 기준 설계\n- 오래된 기록 삭제 기능\n- 요약 자동 생성\n- 합성 검증\n\n원칙\n- 추가 비용 $0"
        p, _ = plan_of(text)
        t = p["tasks"]
        self.assertEqual(t["g1.t2"]["state"], "APPROVAL_REQUIRED")
        self.assertEqual(t["g1.t4"]["state"], "READY")
        self.assertEqual(t["g1.t4"]["partial"], ["g1.t2"])

    def test_all_upstreams_held_blocks(self):
        text = "1. 정리\n- 오래된 기록 삭제 기능\n- 합성 검증\n\n원칙\n- 추가 비용 $0"
        p, _ = plan_of(text)
        self.assertEqual(p["tasks"]["g1.t2"]["state"], "BLOCKED")


class Gates(unittest.TestCase):
    def test_risky_word_needs_approval_and_is_never_lowered(self):
        for word in ("배포", "삭제", "비밀값 저장", "권한 확대", "결제"):
            p, s = plan_of(f"1. 목표\n- {word} 기능 구현\n\n원칙\n- 추가 비용 $0")
            t = p["tasks"]["g1.t1"]
            self.assertIn(t["state"], ("APPROVAL_REQUIRED", "BLOCKED"), word)
            self.assertEqual(t["grade"], "S", word)
            self.assertNotIn("g1.t1", [x["task"] for x in s["slots"]], word)

    def test_spelling_tricks_still_caught(self):
        for txt in ("삭-제 기능", "배 포 자동화", "토.큰 저장"):
            p, _ = plan_of(f"1. 목표\n- {txt}\n\n원칙\n- 추가 비용 $0")
            self.assertNotEqual(p["tasks"]["g1.t1"]["state"], "READY", txt)

    def test_revenue_action_is_hard_blocked(self):
        for txt in ("수익화 켜기 구현", "실전 매매 연결"):
            p, _ = plan_of(f"1. 목표\n- {txt}\n\n원칙\n- 추가 비용 $0")
            self.assertEqual(p["tasks"]["g1.t1"]["state"], "BLOCKED", txt)
            self.assertIn("E15", p["tasks"]["g1.t1"]["codes"], txt)

    def test_negation_context_flagged_suspect_but_still_gated(self):
        p, _ = plan_of("1. 목표\n- 비밀값 노출 방지\n\n원칙\n- 추가 비용 $0")
        t = p["tasks"]["g1.t1"]
        self.assertTrue(t.get("suspect"))
        self.assertEqual(t["state"], "APPROVAL_REQUIRED")

    def test_frozen_file_write_blocked_read_ok(self):
        p, _ = plan_of("1. 목표\n- dashboard/discover.py 수정 구현\n\n원칙\n- 추가 비용 $0")
        self.assertEqual(p["tasks"]["g1.t1"]["state"], "BLOCKED")
        self.assertIn("E10", p["tasks"]["g1.t1"]["codes"])
        p, _ = plan_of("1. 목표\n- dashboard/discover.py 동작 분석\n\n원칙\n- 추가 비용 $0")
        self.assertEqual(p["tasks"]["g1.t1"]["state"], "READY")

    def test_cost_unknown_blocks_when_no_zero_cost_rule(self):
        p, _ = plan_of("1. 목표\n- 요약 자동 생성")
        self.assertEqual(p["tasks"]["g1.t1"]["state"], "BLOCKED")
        self.assertIn("E7", p["tasks"]["g1.t1"]["codes"])
        p, _ = plan_of("1. 목표\n- 요약 자동 생성\n\n원칙\n- 추가 비용 $0")
        self.assertEqual(p["tasks"]["g1.t1"]["state"], "READY")

    def test_grades(self):
        p, _ = plan_of()
        t = p["tasks"]
        self.assertEqual(t["g1.t1"]["grade"], "C")
        self.assertEqual(t["g1.t3"]["grade"], "B")
        p, _ = plan_of("1. 목표\n- hq_core/router.py 개선 구현\n\n원칙\n- 추가 비용 $0")
        self.assertEqual(p["tasks"]["g1.t1"]["grade"], "A")

    def test_no_merge_rule_tightens_merge_gate(self):
        p, _ = plan_of()
        self.assertTrue(all(t["merge"].startswith("사용자 승인") for t in p["tasks"].values()))

    def test_inactive_unit_mention_blocks(self):
        p, _ = plan_of("1. 목표\n- bidbrief 요약 자동 생성\n\n원칙\n- 추가 비용 $0")
        self.assertEqual(p["tasks"]["g1.t1"]["state"], "BLOCKED")
        self.assertIn("E2", p["tasks"]["g1.t1"]["codes"])


class JsonInput(unittest.TestCase):
    def test_valid_json_plans(self):
        p, s = w.run(json.dumps(jorder()), REG, frozen_paths=FROZEN, freezes=FZ)
        self.assertEqual({t["state"] for t in p["tasks"].values()}, {"READY"})
        self.assertEqual(len(s["slots"]), 3)

    def test_injected_approval_fields_rejected(self):
        for where, extra in (("order", {"approved": True}), ("goal", {"approvals": [{"id": "x"}]}),
                             ("task", {"approval_id": "x"}), ("task", {"gate": "auto"}), ("task", {"state": "DONE"})):
            d = jorder()
            tgt = d if where == "order" else d["goals"][0] if where == "goal" else d["goals"][0]["tasks"][1]
            tgt.update(extra)
            with self.assertRaises(w.PlanError, msg=extra):
                w.parse_json(d)

    def test_declared_actions_add_never_subtract(self):
        d = jorder()
        d["goals"][1]["tasks"][0].update(text="오래된 파일 삭제", actions=[])
        p, _ = w.run(d, REG, frozen_paths=FROZEN, freezes=FZ)
        self.assertIn("delete", p["tasks"]["gb.1"]["actions"])
        self.assertEqual(p["tasks"]["gb.1"]["state"], "APPROVAL_REQUIRED")

    def test_constraints_can_only_tighten(self):
        d = jorder(constraints={"paid_api_forbidden": False, "max_parallel": 9})
        c = w.parse_json(d)["constraints"]
        self.assertFalse(c["paid_api_forbidden"])  # 원래 꺼져 있으면 그대로 (켜진 걸 끄는 길은 없음)
        self.assertEqual(c["max_parallel"], 3)

    def test_untrusted_source_cannot_claim_user_chat(self):
        o = w.parse_json(jorder(source="gpt"))
        self.assertEqual(o["source"], "untrusted")

    def test_bad_json_shapes(self):
        cases = [{"schema": "x"}, jorder(goals=[]), jorder(goals=[{"id": "BAD ID", "tasks": [{"text": "a"}]}])]
        d = jorder()
        d["goals"][0]["tasks"][1]["after"] = ["nope"]
        cases.append(d)
        d = jorder()
        d["goals"][1]["tasks"][0]["id"] = "ga.1"
        cases.append(d)
        d = jorder()
        d["goals"][0]["tasks"][0]["kind"] = "hack"
        cases.append(d)
        for c in cases:
            with self.assertRaises(w.PlanError):
                w.parse_json(c)

    def test_target_outside_goal_envelope(self):
        d = jorder()
        d["goals"][1]["targets"] = ["prototype/gb/"]
        d["goals"][1]["tasks"][0]["writes"] = ["rules/approval.md"]
        p, _ = w.run(d, REG, frozen_paths=FROZEN, freezes=FZ)
        self.assertIn("E8", p["tasks"]["gb.1"]["codes"])
        self.assertEqual(p["tasks"]["gb.1"]["state"], "BLOCKED")


class Conflicts(unittest.TestCase):
    def test_open_pr_overlap_is_conflict(self):
        d = jorder()
        p, s = w.run(d, REG, frozen_paths=FROZEN, freezes=FZ, open_pr_files={"prototype/gb/y.py": [311]})
        self.assertEqual(p["tasks"]["gb.1"]["state"], "CONFLICT")
        self.assertIn("prototype/gb/y.py←ai-hq#311", p["tasks"]["gb.1"]["pr_conflict"])
        self.assertNotIn("gb.1", [x["task"] for x in s["slots"]])

    def test_directory_claim_overlaps_file(self):
        self.assertTrue(w._overlap("prototype/g1/", "prototype/g1/a.py"))
        self.assertFalse(w._overlap("prototype/g1/", "prototype/g10/a.py"))

    def test_same_file_writes_never_run_together(self):
        d = jorder()
        d["goals"][1]["tasks"][0]["writes"] = ["prototype/ga/x.py"]
        d["goals"][0]["tasks"][1].pop("after")
        p, s = w.run(d, REG, frozen_paths=FROZEN, freezes=FZ)
        a = next(x for x in s["slots"] if x["task"] == "ga.2")
        b = next(x for x in s["slots"] if x["task"] == "gb.1")
        self.assertTrue(a["end"] <= b["start"] or b["end"] <= a["start"])
        self.assertEqual(s["components"], [["ga", "gb"]])

    def test_shared_ops_file_warns(self):
        text = "1. a\n- 로드맵 칸 갱신\n\n2. b\n- 로드맵 칸 갱신\n\n원칙\n- 추가 비용 $0"
        p, _ = plan_of(text)
        self.assertIn("W3", [c for c, _, _ in p["warnings"]])
        self.assertIn("W2", [c for c, _, _ in p["warnings"]])

    def test_isolation_redirects_ops_writes_to_drafts(self):
        text = "1. a\n- 조직 명부 등록 데이터 자동 생성\n\n원칙\n- 추가 비용 $0\n- 운영 연결은 분리한다"
        p, _ = plan_of(text)
        t = p["tasks"]["g1.t1"]
        self.assertEqual(t["writes"], ["prototype/g1/drafts/registry__units.yaml"])
        self.assertEqual(t["grade"], "B")

    def test_repo_lock_serialises_all_writers(self):
        p, s = w.run(json.dumps(jorder()), REG, frozen_paths=FROZEN, freezes=FZ, lock="repo")
        writers = sorted((x for x in s["slots"] if p["tasks"][x["task"]]["writes"]), key=lambda x: x["start"])
        for a, b in zip(writers, writers[1:]):
            self.assertLessEqual(a["end"], b["start"])


class Schedule(unittest.TestCase):
    def test_concurrency_never_exceeds_cap(self):
        text = "\n".join(f"{i}. 목표{i}\n- 자료 조사\n- 기능 구현" for i in range(1, 9)) + "\n\n원칙\n- 추가 비용 $0"
        for cap in (1, 2, 3, 7):
            p, s = plan_of(text, max_parallel=cap)
            eff = min(cap, 3)
            self.assertEqual(s["max_parallel"], eff)
            pts = sorted({x["start"] for x in s["slots"]})
            for t0 in pts:
                live = [x for x in s["slots"] if x["start"] <= t0 < x["end"]]
                self.assertLessEqual(len(live), eff)

    def test_dependencies_respected_in_time(self):
        p, s = plan_of()
        at = {x["task"]: x for x in s["slots"]}
        for tid, t in p["tasks"].items():
            for d in t["after"]:
                if tid in at and d in at:
                    self.assertLessEqual(at[d]["end"], at[tid]["start"], (d, tid))

    def test_parallel_faster_than_serial(self):
        _, s = plan_of()
        self.assertLess(s["makespan"], s["serial"])
        _, s1 = plan_of(max_parallel=1)
        self.assertEqual(s1["makespan"], s1["serial"])

    def test_deterministic_and_input_unchanged(self):
        o = w.parse_text(ORDER)
        before = copy.deepcopy(o)
        p1 = w.analyse(copy.deepcopy(o), REG, frozen_paths=FROZEN, freezes=FZ)
        p2 = w.analyse(copy.deepcopy(o), REG, frozen_paths=FROZEN, freezes=FZ)
        self.assertEqual(json.dumps(w.schedule(p1), sort_keys=True), json.dumps(w.schedule(p2), sort_keys=True))
        self.assertEqual(o, before)

    def test_held_tasks_never_scheduled(self):
        text = ORDER.replace("- 요약 화면 프로토타입", "- 요약 화면 배포")
        p, s = plan_of(text)
        sched = {x["task"] for x in s["slots"]}
        for tid, t in p["tasks"].items():
            self.assertEqual(tid in sched, t["state"] == "READY", tid)


class Output(unittest.TestCase):
    def test_spec_has_eleven_fields(self):
        p, _ = plan_of()
        need = {"업무 ID", "목표", "담당 역할·모델", "선행 업무", "변경 저장소·파일", "예상 비용", "예상 자원",
                "권한·승인 요구", "동결 영향", "완료 조건", "실패 시 복구"}
        for row in w.spec_rows(p):
            self.assertTrue(need <= set(row), row)

    def test_markdown_never_claims_permission(self):
        p, s = plan_of()
        md = w.to_markdown(p, s)
        self.assertIn("계획일 뿐 실행·머지 권한 아님", md)
        self.assertNotIn("승인됨", md)

    def test_states_vocabulary(self):
        p, _ = plan_of(ORDER.replace("- 묶음 기준 설계", "- 묶음 기준 삭제"), open_pr_files={"prototype/g3/": [1]})
        self.assertTrue({t["state"] for t in p["tasks"].values()} <= set(w.STATES))

    def test_reuse_catalog_points_to_existing_module(self):
        cat = w.reuse_catalog()
        self.assertTrue(all((HQ / c["path"]).exists() for c in cat))
        p, _ = plan_of("1. 목표\n- 업무 분해 결과 검사기\n\n원칙\n- 추가 비용 $0", reuse_catalog=cat)
        self.assertEqual(p["tasks"]["g1.t1"]["reuse"], "prototype/hq_chat/decompose_guard.py")


class Paths(unittest.TestCase):
    """GPT 12-15 #320 CONDITIONAL_GO 보완: 선언 경로를 정규화한 뒤 저장소 경계·동결·충돌을 같은 기준으로 검사."""

    def run_writes(self, writes, targets=None, **kw):
        d = jorder()
        d["goals"][1]["tasks"][0]["writes"] = writes
        if targets is not None:
            d["goals"][1]["targets"] = targets
        return w.run(d, REG, frozen_paths=FROZEN, freezes=FZ, **kw)[0]["tasks"]["gb.1"]

    def test_norm_path(self):
        self.assertEqual(w.norm_path("./prototype//gb/../gb/y.py"), ("prototype/gb/y.py", None))
        self.assertEqual(w.norm_path("prototype\\gb\\y.py"), ("prototype/gb/y.py", None))
        self.assertEqual(w.norm_path("ｐｒｏｔｏｔｙｐｅ/a/"), ("prototype/a/", None))
        for bad in ("/etc/passwd", "C:/x", "~/x", "../ai-securities/x", "a/../../x", "", "a" + chr(0) + "b"):
            self.assertIsNotNone(w.norm_path(bad)[1], bad)

    def test_outside_repo_is_blocked(self):
        for bad in ("../ai-securities/core/x.json", "/home/user/x.py", "C:\\x.py", "prototype/../../x"):
            t = self.run_writes([bad])
            self.assertEqual(t["state"], "BLOCKED", bad)
            self.assertIn("P1", t["codes"], bad)

    def test_frozen_disguised_paths_blocked(self):
        for alias in ("./dashboard/./discover.py", "dashboard/x/../discover.py", "dashboard\\discover.py", "Dashboard/Discover.py"):
            t = self.run_writes([alias])
            self.assertEqual(t["state"], "BLOCKED", alias)
            self.assertIn("E10", t["codes"], alias)

    def test_ops_path_disguise_still_grades_and_redirects(self):
        t = self.run_writes(["./registry/../registry/units.yaml"])
        self.assertEqual(t["writes"], ["registry/units.yaml"])
        self.assertEqual(t["grade"], "A")

    def test_envelope_compares_normalised(self):
        t = self.run_writes(["prototype/gb/../gb/y.py"], targets=["./prototype/gb/y.py"])
        self.assertNotIn("E8", t.get("codes", set()))
        t = self.run_writes(["prototype/gb/../../rules/approval.md"], targets=["prototype/gb/y.py"])
        self.assertIn("E8", t["codes"])

    def test_pr_conflict_matches_disguised_and_case(self):
        t = self.run_writes(["Prototype/GB/./y.py"], open_pr_files={"prototype/gb/y.py": [7]})
        self.assertEqual(t["state"], "CONFLICT")


class Integration1216(unittest.TestCase):
    """12-16 지시 3번: 원칙 절 번호 줄·목표 안 제약·동결 명부·다른 저장소 경로·PR 참조·열린 PR 중복."""
    FZ_ON = {"items": [
        {"id": "sec-freeze", "since": "2026-11-26", "until": "2026-12-19", "source_repo": "ai-securities", "prs": ["ai-securities-engine#23"]},
        {"id": "old", "since": "2026-12-01", "until": "2026-12-10", "source_repo": "price-tag-atlas"},
        {"id": "hq-rule", "since": "2026-12-01", "until": "2027-11-25", "source_repo": "ai-hq"},
        {"id": "open-ended", "since": "2026-12-01", "until": None, "source_repo": "oci-auto-retry"}]}
    Z = "\n\n원칙\n- 추가 비용 $0"

    def jrun(self, writes=None, text="구현", day="2026-12-16", **kw):
        d = jorder()
        t = d["goals"][1]["tasks"][0]
        t["text"] = text
        if writes is not None:
            t["writes"] = writes
        kw.setdefault("freezes", self.FZ_ON)
        return w.run(d, REG, frozen_paths=FROZEN, today=day, **kw)[0]

    def test_numbered_principles_are_not_goals(self):
        text = "Ⅱ. 과제\n\n1. 알림\n- 알림 조사\n\n2. 비용\n- 비용 분석\n\nⅢ. 실행 원칙\n\n1. 추가 비용 $0을 유지한다.\n2. 조건을 충족한 PR만 머지한다."
        o = w.parse_text(text)
        self.assertEqual([g["id"] for g in o["goals"]], ["g1", "g2"])
        self.assertTrue(o["constraints"]["paid_api_forbidden"] and o["constraints"]["no_merge_without_approval"])

    def test_repeated_goal_number_gets_unique_id(self):
        o = w.parse_text("1. a\n- 조사\n\n1. b\n- 조사")
        self.assertEqual([g["id"] for g in o["goals"]], ["g1", "g1-2"])

    def test_dont_bullets_become_goal_rules_not_tasks(self):
        text = "1. 협업\n- 동시 회신 검증\n- 차단 사항이 남아 있으면 머지하지 마라.\n- 실제 서버 재부팅은 하지 마라." + self.Z
        o = w.parse_text(text)
        g = o["goals"][0]
        self.assertEqual([t["text"] for t in g["tasks"]], ["동시 회신 검증"])
        self.assertEqual(len(g["rules"]), 2)
        p, _ = plan_of(text)
        self.assertEqual(p["tasks"]["g1.t1"]["state"], "READY")  # '머지' 낱말이 승인 업무로 둔갑하지 않음
        self.assertIn("rules", p["goals"][0])

    def test_repo_qualified_paths(self):
        self.assertEqual(w.norm_path("ai-hq:./a/b.py", {"ai-hq"}), ("a/b.py", None))
        self.assertEqual(w.norm_path("chart-ai:x/../y.py", {"chart-ai"}), ("chart-ai:y.py", None))
        self.assertIsNotNone(w.norm_path("evil-repo:a.py", {"ai-hq"})[1])
        self.assertIsNotNone(w.norm_path("chart-ai:../../a.py", {"chart-ai"})[1])
        t = self.jrun(["ghost-repo:a.py"])["tasks"]["gb.1"]
        self.assertIn("P1", t["codes"])

    def test_freeze_registry_blocks_unit_repos_but_not_isolated_workspace(self):
        for repo in ("ai-securities", "ai-securities-engine", "ai-securities-dashboard"):
            t = self.jrun([f"{repo}:agents/a.py"])["tasks"]["gb.1"]
            self.assertEqual(t["state"], "BLOCKED", repo)
            self.assertIn("E10", t["codes"], repo)
        self.assertEqual(self.jrun(["chart-ai:a.py"])["tasks"]["gb.1"]["state"], "READY")  # 하위 부서는 별개 명부 항목
        self.assertEqual(self.jrun(["prototype/gb/y.py"], text="증권사 격리 실험 구현")["tasks"]["gb.1"]["state"], "READY")

    def test_freeze_dates(self):
        self.assertEqual(self.jrun(["price-tag-atlas:a.py"])["tasks"]["gb.1"]["state"], "READY")  # 끝난 동결
        self.assertEqual(self.jrun(["oci-auto-retry:a.py"])["tasks"]["gb.1"]["state"], "BLOCKED")  # 끝 날짜 없음 = 걸림
        self.assertEqual(self.jrun(["ai-securities:a.py"], day="2026-12-20")["tasks"]["gb.1"]["state"], "READY")
        self.assertEqual(self.jrun(["ai-securities:a.py"], day="2026-11-01")["tasks"]["gb.1"]["state"], "READY")

    def test_frozen_pr_change_blocked_read_ok(self):
        t = self.jrun(text="ai-securities-engine#23 의존성 고정 구현")["tasks"]["gb.1"]
        self.assertIn("E10", t["codes"])
        d = jorder()
        d["goals"][1]["tasks"][0].update(text="ai-securities-engine#23 변경 내용 조사", kind="research")
        p, _ = w.run(d, REG, frozen_paths=FROZEN, freezes=self.FZ_ON, today="2026-12-16")
        self.assertNotIn("E10", p["tasks"]["gb.1"].get("codes", set()))

    def test_pr_reference_locks_its_files_without_self_conflict(self):
        opr = {"hq_core/queue.py": ["ai-hq#325"], "prototype/q/bench.py": [325], "dashboard/page.html": ["ai-hq#310"]}
        text = "1. 엔진\n- #325 대기열 병목 개선\n\n2. 대시보드\n- dashboard/page.html 정리 구현" + self.Z
        p, s = plan_of(text, open_pr_files=opr)
        a, b = p["tasks"]["g1.t1"], p["tasks"]["g2.t1"]
        self.assertEqual(a["pr_refs"], ["ai-hq#325"])
        self.assertTrue({"hq_core/queue.py", "prototype/q/bench.py"} <= set(a["writes"]))
        self.assertNotEqual(a["state"], "CONFLICT")
        self.assertEqual(b["state"], "CONFLICT")  # 남의 PR 파일
        self.assertEqual(a["grade"], "A")  # 운영 코드 PR 을 이어 고침

    def test_two_goals_changing_same_pr_warn_and_serialise(self):
        opr = {"prototype/x/a.py": [329]}
        text = "1. 통합\n- #329 의존성 정리 구현\n\n2. 재검토\n- #329 회귀 보강 구현" + self.Z
        p, s = plan_of(text, open_pr_files=opr)
        self.assertIn("W5", [c for c, _, _ in p["warnings"]])
        x = {sl["task"]: sl for sl in s["slots"]}
        a, b = x["g1.t1"], x["g2.t1"]
        self.assertTrue(a["end"] <= b["start"] or b["end"] <= a["start"])

    def test_unknown_pr_reference_is_noted(self):
        p, _ = plan_of("1. a\n- #9999 이어서 구현" + self.Z, open_pr_files={})
        self.assertTrue(any("열린 PR 자료에 없음" in r for r in p["tasks"]["g1.t1"]["reasons"]))

    def test_pr_refs_with_attached_particles(self):
        self.assertEqual(w.pr_refs("#325·#331·#339를 중심으로", {"ai-hq"}), {"ai-hq#325", "ai-hq#331", "ai-hq#339"})
        self.assertEqual(w.pr_refs("chart-ai-engine#15와 #7", {"ai-hq", "chart-ai-engine"}), {"chart-ai-engine#15", "ai-hq#7"})
        self.assertEqual(w.pr_refs("ghost#3", {"ai-hq"}), {"ai-hq#3"})  # 모르는 저장소 이름은 붙이지 않음
        self.assertEqual(w.pr_refs("##12 c#", {"ai-hq"}), set())

    def test_audit_test_does_not_wait_for_new_build(self):
        text = "1. 종결\n- 모든 프로젝트의 남은 업무와 기존 PR을 확인해라\n- 완료 상태 판정 구현\n- 판정 결과 검증" + self.Z
        p, _ = plan_of(text)
        self.assertEqual(p["tasks"]["g1.t1"]["after"], [])
        self.assertEqual(p["tasks"]["g1.t3"]["after"], ["g1.t2"])

    def test_duplicate_of_open_pr_title(self):
        titles = {"ai-hq#311": "본사 큐 장애·부하 합성 시험"}
        p, _ = plan_of("1. a\n- 본사 큐 장애 부하 합성 시험" + self.Z, open_pr_titles=titles)
        self.assertEqual(p["tasks"]["g1.t1"].get("dup_pr"), "ai-hq#311")
        self.assertIn("W4", [c for c, _, _ in p["warnings"]])
        p, _ = plan_of("1. a\n- #311 본사 큐 장애 부하 합성 시험" + self.Z, open_pr_titles=titles)
        self.assertIsNone(p["tasks"]["g1.t1"].get("dup_pr"))  # 그 PR 을 직접 이어 하면 중복 아님


if __name__ == "__main__":
    unittest.main()
