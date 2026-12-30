"""C3 종료 관문 통제 주입 훈련·추출기 (tools/c3_exit_drill.py): 실제 Hub 를 통과한 기록만 사실 파일이 되고, 가짜는 판정 도구가 FAIL 한다.
판정 도구(tools/c3_exit_proof.py, #484)가 이 저장소 가지에 없으면 건너뜀(스택으로 합쳐진 뒤 실행). 합성 시간 가속 = 실제 경과 증거 아님."""
import datetime
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "dashboard"), str(ROOT)]
import c3_exit_drill as D  # noqa: E402

try:
    import c3_exit_proof as ep  # noqa: E402
except ImportError:
    ep = None

EPOCH = int(datetime.datetime(2026, 12, 29, 1, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
BASE = {"criteria_version": "v1", "effective_at": "2026-12-26T00:00:00Z", "blames": ["RESOURCE", "EXECUTOR", "UNIT", "TASK", "QUOTA", "CONTROL", "UNKNOWN"],
        "backoff_window_s": 21600, "backoff_base_s": 60, "backoff_cap_s": 3600, "escalate_after": 4, "evidence_ttl_hours": 720,
        "blame_window_s": 600, "fault_limit": 3, "evidence_sides": ["securities", "pta"]}
FP = "f" * 64


def params(**kw):
    body = dict({"n_evidence": 10, "n_blame": 2, "n_time": 1, "decided_at": "2026-12-27T12:00:00Z"}, **kw)
    line = json.dumps({"id": "D-T-1", "at": body["decided_at"], "actor": "사용자(이성윤), 결정 카드 선택", "source_msg": "cmsg_test",
                       "c3_exit_params_sha256": hashlib.sha256(ep.canonical(body)).hexdigest()}).encode()
    inj = json.dumps({"id": "D-T-INJ", "at": "2026-12-27T00:00:00Z", "actor": "사용자(이성윤), 결정 카드 선택", "source_msg": "cmsg_test",
                      "kind": "c3_exit_injection", "from_ms": EPOCH - 10 ** 6, "to_ms": EPOCH + 10 ** 10, "resources": ["sub"]}).encode()
    lines = {"D-T-1": line, "D-T-INJ": inj}
    return dict(body, decision={"id": "D-T-1", "line_sha256": hashlib.sha256(line).hexdigest()}), (lambda i: lines.get(i))


def status(kind, rows, **kw):
    p, led = params()
    f = D.facts(kind.replace("c3_", ""), rows, FP, "D-T-INJ")
    f.update(kw)
    return ep.evaluate(kind, f, p, BASE, led)


@unittest.skipIf(ep is None, "c3_exit_proof(#484) 없음 — 스택 합쳐진 뒤 실행")
class Drill(unittest.TestCase):
    def drill(self):
        d = D.Drill(tempfile.mkdtemp(), D.FakeTime(wall=EPOCH))
        self.addCleanup(d.close)
        return d

    def test_evidence_from_real_hub_records_passes_and_is_always_injection(self):
        d = self.drill()
        d.evidence_day("1")
        rows = D.evidence_rows(d.q.db)
        f = D.facts("evidence", rows, FP, "D-T-INJ")
        self.assertEqual(f["source"], "controlled_injection")
        self.assertEqual(sum(1 for r in rows if r.get("evidence_from")), 10)
        self.assertEqual(status("c3_evidence", rows)[1], "PASS")
        self.assertEqual(len({(r["kind"], r["model"], r["runner"], r["size"], r["limit"]) for r in rows}), 2)   # 묶음 2개

    def test_fake_sides_fail_even_if_the_rows_look_right(self):
        d = self.drill()
        d.evidence_day("1")
        rows = D.evidence_rows(d.q.db)
        honest_same = D.evidence_rows(d.q.db, side_map={"securities": "securities", "media": "securities"})   # 추출기는 같은 쪽을 인용하지 않음
        self.assertFalse(any(r.get("evidence_from") for r in honest_same))
        self.assertEqual(status("c3_evidence", honest_same)[1], "NOT_RUN")
        same = [dict(r, side="securities", audit_subject="securities") for r in rows]                                            # 인용은 두고 side 만 같게 위조
        self.assertEqual(status("c3_evidence", same)[1], "FAIL")
        forged = [dict(r, audit_id=rows[0]["audit_id"]) for r in rows]                     # 감사 ID 중복
        self.assertEqual(status("c3_evidence", forged)[1], "FAIL")
        cross = [dict(r) for r in rows]
        k = next(i for i, r in enumerate(cross) if r.get("evidence_from"))
        cross[k]["limit"] += 1                                                              # 다른 묶음을 증거로
        self.assertEqual(status("c3_evidence", cross)[1], "FAIL")
        self.assertNotEqual(status("c3_evidence", rows)[1], "FAIL")

    def test_sides_are_baseline_ids_and_every_row_carries_subject_and_unique_audit_hash(self):
        import re
        d = self.drill()
        d.evidence_day("1")
        rows = D.evidence_rows(d.q.db)
        self.assertEqual({r["side"] for r in rows}, {"securities", "pta"})                   # 큐 부서 이름(media)이 아니라 허용 id
        self.assertTrue(all(r["audit_subject"] == r["side"] for r in rows))
        shas = [r["audit_sha256"] for r in rows]
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{64}", x) for x in shas))
        self.assertEqual(len(set(shas)), len(shas))
        raw = D.evidence_rows(d.q.db, side_map={})                                          # 큐 이름 그대로 = 허용 목록 밖
        self.assertEqual(status("c3_evidence", raw)[1], "FAIL")
        for k in ("audit_subject", "audit_sha256"):
            cut = [{x: v for x, v in r.items() if x != k} for r in rows]
            self.assertEqual(status("c3_evidence", cut)[1], "FAIL", k)
        dup = [dict(r) for r in rows]
        dup[1]["audit_sha256"] = dup[0]["audit_sha256"]
        self.assertEqual(status("c3_evidence", dup)[1], "FAIL")

    def test_blame_rows_from_two_days(self):
        d = self.drill()
        d.blame_day("d1")
        d.t.sleep(24 * 3_600_000, d.beat)
        d.blame_day("d2")
        rows = D.blame_rows(d.q.db)
        self.assertEqual(sum(1 for r in rows if not r["ok"]), 4)
        self.assertEqual(status("c3_blame", rows)[1], "PASS")
        self.assertEqual(status("c3_blame", rows, injection_ref="NOT-IN-LEDGER")[1], "FAIL")   # 대표 결정 원장 줄 없는 주입은 FAIL

    def test_backoff_rows_with_real_cooldowns(self):
        d = self.drill()
        d.backoff(reopens=4)
        rows = D.backoff_rows(d.q.db)
        self.assertEqual([r["cooldown_s"] for r in rows], [60, 120, 240, 480])
        self.assertEqual(status("c3_backoff", rows)[1], "PASS")
        d2 = self.drill()
        d2.backoff(reopens=3)
        self.assertEqual(status("c3_backoff", D.backoff_rows(d2.q.db))[1], "NOT_RUN")      # 3번이면 통과 못 함


class Plain(unittest.TestCase):
    def test_drill_never_makes_a_natural_source_or_touches_the_runner(self):
        src = (ROOT / "tools" / "c3_exit_drill.py").read_text(encoding="utf-8")
        self.assertIn('"source": "controlled_injection"', src)
        self.assertNotIn('"natural"', src)
        self.assertNotIn("c3_runner", src.replace("그림자 실행기(c3_runner)", ""))

    def test_no_paid_resource_is_created(self):
        d = D.Drill(tempfile.mkdtemp(), D.FakeTime(wall=EPOCH))
        self.addCleanup(d.close)
        self.assertEqual([tuple(r) for r in d.q.db.execute("SELECT id,kind FROM resources")], [("sub", "subscription")])
