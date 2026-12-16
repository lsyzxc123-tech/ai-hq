"""훈련 하네스 자체 시험 (합성). 사용: python -m unittest tests.test_micro_watch_drill"""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "prototype" / "micro_watch_drill"))
import drill


class T(unittest.TestCase):
    def test_normal_silent(self):
        for v in ("V0", "V1"):
            r = drill.run("S1 정상", v)
            self.assertEqual((r["total"], r["fp"], r["fn"]), (0, 0, 0))

    def test_hole_both_down_v0(self):   # 핵심 발견: 설계 그대로면 둘 다 다운 시 아무도 모름
        self.assertEqual(drill.run("S5b 둘 다 다운", "V0")["fn"], 1)

    def test_hole_closed_v1(self):
        r = drill.run("S5b 둘 다 다운", "V1")
        self.assertEqual(r["fn"], 0)
        self.assertTrue(all(l <= 150 for l in r["latency"].values()))

    def test_flicker_v1_silent(self):
        self.assertEqual(drill.run("S6 깜빡임", "V1")["total"], 0)

    def test_flicker_v0_false_alarms(self):
        self.assertGreater(drill.run("S6 깜빡임", "V0")["fp"], 0)

    def test_micro_clock_false_alarm_v0(self):
        r = drill.run("S7a Micro 시계 +50분", "V0")
        self.assertGreater(r["fp"], 40)

    def test_partition_not_called_a1_down(self):   # Micro 만 못 볼 때 'A1 다운' 이라 나가면 오탐
        self.assertEqual(drill.run("S4 Micro 만 단절", "V1")["fp"], 0)


if __name__ == "__main__":
    unittest.main()
