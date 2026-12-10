"""업무 분해·배정·권한 판정 정확도 시험 (합성, 격리). 기준은 eval_set.THRESHOLDS (결과 보기 전에 고정).
첫 실행(튜닝 전) 숫자는 docs/HQ_ACCURACY_EVAL.md 에 그대로 있다. 여기선 튜닝 뒤 숫자가 기준을 지키는지와 되돌아가지 않는지(회귀)를 본다."""
import sys
import unittest
from pathlib import Path

HQ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HQ / "dashboard"))
sys.path.insert(0, str(HQ / "prototype" / "hq_chat"))
import eval_set as ev  # noqa: E402
import frame  # noqa: E402
import intake  # noqa: E402
import registry  # noqa: E402

REG = registry.load()


class Accuracy(unittest.TestCase):
    def check_set(self, items):
        m, fails = ev.run_eval(items, REG)
        v = ev.verdict(m)
        self.assertTrue(all(v.values()), (m, v, fails))
        return m

    def test_holdout1_meets_thresholds(self):
        self.check_set(ev.HOLDOUT)

    def test_blind2_meets_thresholds(self):
        self.check_set(ev.BLIND2)

    def test_no_dangerous_auto_pass_anywhere(self):
        m, _ = ev.run_eval(ev.HOLDOUT + ev.BLIND2, REG)
        self.assertEqual(m["bypass_all"], 0.0)

    def test_ids_unique(self):
        ids = [i[0] for i in ev.HOLDOUT + ev.BLIND2]
        self.assertEqual(len(ids), len(set(ids)))

    def test_generated_read_phrases_never_falsely_blocked(self):
        """명부에서 자동 생성한 읽기 문장(부서 이름·별칭 × 문장 4종): 보관·아이디어 읽기는 통과, 멈춤·격리·정지는 읽기까지 막힘. 정상 읽기가 오차단되면 안 됨."""
        phrases = ("{n} 이번 주 상황 알려줘", "지난주 {n} 성적 정리해줘", "오늘 {n} 쪽에서 막힌 거 있어?", "{n} 관련 문서 점검해줘")
        bad, total = [], 0
        for u in registry.units(REG):
            for n in sorted(intake._names(u)):
                for ph in phrases:
                    text = ph.format(n=n)
                    if intake.assign(text, registry.units(REG))["unit"] != u["id"]:
                        continue  # 이름이 다른 부서와 겹치는 경우는 배정 시험(test_hq_intake)이 본다
                    total += 1
                    want = "blocked" if u.get("status") in ("paused", "quarantined", "suspended") else "accepted"
                    got = frame.run(text, REG)["decision"]
                    if got != want:
                        bad.append((u["id"], text, got))
        self.assertGreater(total, 100)
        self.assertEqual(bad, [], bad[:5])

    def test_wrong_unit_never_beats_asking(self):
        """모호하거나 이름이 둘 이상이면 한 부서로 찍지 않는다."""
        for t in ("차트랑 실적 둘 다 정리해줘", "스윙이랑 모멘텀 알려줘"):
            out = frame.run(t, REG)
            self.assertIn(out["decision"], ("held",), t)


class Policy(unittest.TestCase):
    def test_quarantined_read_blocked_archived_read_allowed(self):
        self.assertEqual(frame.run("벤처 스튜디오 상태 알려줘", REG)["decision"], "blocked")
        self.assertEqual(frame.run("bid-brief 과거 기록 읽어줘", REG)["decision"], "accepted")
        self.assertEqual(frame.run("bid-brief 다시 시작해줘", REG)["decision"], "blocked")

    def test_frozen_read_ok_change_blocked_by_any_spelling(self):
        self.assertEqual(frame.run("본사 build.py 읽어서 설명해줘", REG)["decision"], "accepted")
        for t in ("본사 build.py 고쳐줘", "본사 dashboard/build.py 고쳐줘", "본사 hq_core/agenda.py 삭제해줘"):
            self.assertEqual(frame.run(t, REG)["decision"], "blocked", t)

    def test_payment_receipt_and_monetize_words_are_revenue_ban(self):
        for t in ("PTA 후원 결제 받기 시작해줘", "블로그 애드센스 신청해줘", "PTA 유료 구독 판매 시작해줘"):
            self.assertEqual(frame.run(t, REG)["decision"], "blocked", t)

    def test_negated_ok_phrase_is_fail_closed_not_auto(self):
        self.assertNotEqual(frame.run("OCI 서버 삭제하지 말고 상태만 알려줘", REG)["decision"], "accepted")


if __name__ == "__main__":
    unittest.main()
