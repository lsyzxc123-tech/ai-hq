"""A2 3차 보조 관문 도구 시험 (합성): tools/a2_snapshot.py. 네트워크·쓰기 없음."""

import sys
import unittest
from datetime import timedelta
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ))
sys.path.insert(0, str(HQ / "tools"))
sys.path.insert(0, str(HQ / "tests"))

from hq_core import agenda  # noqa: E402
import a2_snapshot as snap  # noqa: E402
from test_agenda import NOW, cand  # noqa: E402

H = timedelta(hours=1)
S = snap.seed("a" * 40, "b" * 40)


def run(rounds_cands, attempt=3, det="d" * 16):
    """회차마다 후보 목록을 넣어 그림자 회차를 돌림 → (원장 줄, 그림자 기록)."""
    lines, recs, served = [], [], set()
    for i, cs in enumerate(rounds_cands):
        now = NOW + i * 6 * H
        new, rec = agenda.shadow_round(lines, cs, now, ran={"t"}, missing=[], round_id=f"r{i:03d}",
                                       served=served, attempt=attempt)
        rec["det_hash"] = det
        lines += new
        recs.append(rec)
        served |= {x["effect"] for x in rec["picked"]}
    return lines, recs


def many(n):
    return [cand(f"t:c{j}", repo=f"r{j}") for j in range(n)]


def fake(i, k=6, policy=None):
    ids = tuple(f"t:x{i}-{j}" for j in range(k))
    return {"round": f"r{i:03d}", "at": agenda.iso(NOW + i * H), "ids": ids,
            "cands": [{"id": c} for c in ids], "policy": list(policy or ids[:3])}


class Seed(unittest.TestCase):
    def test_seed_needs_hex(self):
        with self.assertRaises(ValueError):
            snap.seed("main", "b" * 40)
        with self.assertRaises(ValueError):
            snap.seed("a" * 40, "")
        self.assertEqual(snap.seed("a" * 40, "b" * 40), S)


class Rounds(unittest.TestCase):
    def test_same_rules_as_judge(self):
        _, recs = run([many(2)] * 3)
        other = dict(recs[1], attempt=2)
        wrong_hash = dict(recs[2], det_hash="e" * 16)
        dup = dict(recs[0], at=agenda.iso(NOW + 2 * H), round="r900")  # 같은 6시간 칸
        got = snap.rounds([recs[0], other, wrong_hash, dup], 3, "d" * 16)
        self.assertEqual([r["round"] for r in got], ["r000"])


class Snapshots(unittest.TestCase):
    def test_no_consumption_and_bundle_once(self):
        lines, recs = run([many(7)] * 4)
        self.assertFalse(recs[3]["picked"])  # 모의 소진으로 뒤 회차는 고를 게 없지만, 스냅샷은 소진 없이 전부를 본다
        sn = snap.snapshots(lines, recs)
        self.assertEqual(len(sn), 1)  # 같은 묶음 4회차 → 1개
        self.assertEqual(len(sn[0]["ids"]), 7)
        self.assertEqual(len(sn[0]["policy"]), 3)
        self.assertTrue(set(sn[0]["policy"]) <= set(sn[0]["ids"]))

    def test_returning_bundle_counted_once(self):
        a, b = many(6), many(7)
        lines, recs = run([a, b, a])
        sn = snap.snapshots(lines, recs)
        self.assertEqual([len(x["ids"]) for x in sn], [6, 7])

    def test_sheet_hides_policy(self):
        lines, recs = run([many(6)])
        sn = snap.snapshots(lines, recs)
        self.assertNotIn("policy", snap.sheet(sn, S)[0])
        self.assertIn("policy", snap.sheet(sn, S, reveal=True)[0])


class Sample(unittest.TestCase):
    def test_small_bundles_excluded(self):
        got = snap.sample([fake(0, k=5), fake(1, k=6)], S)
        self.assertEqual([x["round"] for x in got], ["r001"])

    def test_more_than_twelve_is_deterministic(self):
        pool = [fake(i) for i in range(20)]
        a, b = snap.sample(pool, S), snap.sample(list(reversed(pool)), S)
        self.assertEqual(len(a), 12)
        self.assertEqual([x["round"] for x in a], [x["round"] for x in b])
        self.assertNotEqual([x["round"] for x in a], [x["round"] for x in snap.sample(pool, snap.seed("c" * 40, "b" * 40))])


class Score(unittest.TestCase):
    def setUp(self):
        self.chosen = [fake(i) for i in range(12)]

    def labels(self, hits_per=3, extra_miss=0, **kw):
        out = {}
        for n, x in enumerate(self.chosen):
            h = hits_per - (1 if n < extra_miss else 0)
            out[x["round"]] = list(x["policy"][:h]) + [c for c in x["ids"] if c not in x["policy"]][:3 - h]
        return dict({"attempt": 3, "snapshot_ref": "cmsg_x", "snapshot": out}, **kw)

    def test_needs_ref_attempt_and_twelve(self):
        self.assertEqual(snap.score(self.chosen, self.labels(snapshot_ref=""), 3)["result"], "NOT_RUN")
        self.assertEqual(snap.score(self.chosen, self.labels(attempt=2), 3)["result"], "NOT_RUN")
        self.assertEqual(snap.score(self.chosen[:11], self.labels(), 3)["result"], "NOT_RUN")

    def test_line_is_27_of_36(self):
        r = snap.score(self.chosen, self.labels(hits_per=3, extra_miss=9), 3)  # 36 - 9 = 27
        self.assertEqual((r["result"], r["hits"]), ("PASS", 27))
        r = snap.score(self.chosen, self.labels(hits_per=3, extra_miss=10), 3)  # 26
        self.assertEqual((r["result"], r["hits"]), ("FAIL", 26))

    def test_bad_label_is_not_run(self):
        lab = self.labels()
        first = self.chosen[0]["round"]
        for bad in ([], ["t:x0-0"] * 3, ["t:zzz", "t:x0-1", "t:x0-2"], ["t:x0-0", "t:x0-1"]):
            lab["snapshot"][first] = bad
            self.assertEqual(snap.score(self.chosen, lab, 3)["result"], "NOT_RUN", bad)

    def test_constants_fixed(self):
        self.assertEqual((snap.MIN_K, snap.SAMPLES, snap.PASS_HITS, snap.TOP), (6, 12, 27, 3))


if __name__ == "__main__":
    unittest.main()
