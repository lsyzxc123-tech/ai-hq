"""memory_index 합성 시험 (값 전부 가짜, 운영 증거 아님). 실제 보관함은 HQ_INBOX 가 있을 때만 읽는다."""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hq_core import memory_index as m  # noqa  # noqa: E402


def row(i, at, subject="s", **kw):
    return {"id": i, "at": at, "source_msg": "cmsg_" + i, "subject": subject, "ruling": "승인", "scope": "", **kw}


class Numbering(unittest.TestCase):
    def test_uid_stable_and_number_independent(self):
        a = row("D-20261211-03", "t")
        b = dict(a, id="D-20261211-09")
        self.assertEqual(m.uid(a), m.uid(b))
        self.assertNotEqual(m.uid(a), m.uid(dict(a, subject="x")))

    def test_order_issues(self):
        rows = [row("D-20261211-02", "09"), row("D-20261211-04", "10"), row("D-20261211-03", "11")]
        kinds = [k for k, *_ in m.order_issues(rows)]
        self.assertIn("GAP", kinds)
        self.assertIn("NUMBER_ORDER", kinds)

    def test_cross_branch_same_number_different_content(self):
        br = {"a": [row("D-20261211-05", "t", "x")], "b": [row("D-20261211-05", "t", "y")]}
        self.assertEqual(m.cross_branch_collisions(br)[0][0], "D-20261211-05")
        same = {"a": [row("D-20261211-05", "t")], "b": [row("D-20261211-05", "t")]}
        self.assertEqual(m.cross_branch_collisions(same), [])

    def test_next_free_fail_closed(self):
        main = [row("D-20261211-02", "t")]
        self.assertEqual(m.next_free(main, {"a": [row("D-20261211-05", "t")]}, "D-20261211-"), 6)
        self.assertIsNone(m.next_free(main, {"a": None}, "D-20261211-"))


class Bind(unittest.TestCase):
    T = {"repo": "r", "pr": 223, "head_sha": "af5b8be"}

    def d(self, **b):
        return {"bind": dict({"repo": "r", "pr": 223, "head_sha": "9799aa5", "expires_at": 100}, **b)}

    def test_cases(self):
        self.assertEqual(m.authority_for({}, self.T, 1), "HELD:NO_STRUCTURED_BIND")
        self.assertEqual(m.authority_for(self.d(), self.T, 1), "NOT_APPLICABLE:HEAD_CHANGED")
        self.assertEqual(m.authority_for(self.d(pr=1), self.T, 1), "NOT_APPLICABLE:TARGET")
        self.assertEqual(m.authority_for(self.d(head_sha="af5b8be"), self.T, 100), "NOT_APPLICABLE:EXPIRED")
        self.assertTrue(m.authority_for(self.d(head_sha="af5b8be"), self.T, 1).endswith("NOT_AUTHORITY_YET)"))

    def test_free_text_detect(self):
        self.assertEqual(m.unbound_but_mentions_target([row("D-1-1", "t", "PR #223 머지")]), ["D-1-1"])


class States(unittest.TestCase):
    def test_correction_and_discard(self):
        rows = [row("D-20261212-01", "1"), row("D-20261212-02", "2"), row("D-20261212-03", "3"),
                dict(row("D-20261212-04", "4", "정정"), correction_of=["D-20261212-01"]),
                dict(row("D-20261212-05", "5", "승인 철회"), correction_of="D-20261212-02")]
        st = m.decision_states(rows)
        self.assertEqual(st["D-20261212-01"], "CORRECTED")
        self.assertEqual(st["D-20261212-02"], "DISCARDED")
        self.assertEqual(st["D-20261212-03"], "CURRENT")
        self.assertEqual(st["D-20261212-04"], "CURRENT")

    def test_cycle_held(self):
        rows = [dict(row("D-20261212-01", "1"), correction_of=["D-20261212-02"]),
                dict(row("D-20261212-02", "2"), correction_of=["D-20261212-01"])]
        self.assertEqual(m.decision_states(rows)["D-20261212-01"], "HELD:CYCLE")

    def test_unknown_target_ignored(self):
        rows = [dict(row("D-20261212-01", "1"), correction_of=["D-19990101-01"])]
        self.assertEqual(m.decision_states(rows)["D-20261212-01"], "CURRENT")


class Facts(unittest.TestCase):
    def c(self, v, t, kind, doc):
        return {"key": "k", "value": v, "as_of": t, "kind": kind, "doc": doc}

    def test_rules(self):
        self.assertEqual(m.conflicts([self.c("a", 1, "memory", "m"), self.c("b", 2, "rules", "r")], 9)["k"]["value"], "b")
        self.assertEqual(m.conflicts([self.c("a", 5, "memory", "m1"), self.c("b", 5, "memory", "m2")], 9)["k"]["state"], "HELD:CONFLICT")
        self.assertEqual(m.conflicts([self.c("a", 20, "memory", "m")], 9)["k"]["state"], "UNVERIFIED_FUTURE")

    def test_duplicates_and_stale(self):
        items = [{"id": "a", "text": "A1 서버 접속 점검 통과"}, {"id": "b", "text": "A1 서버 접속 점검 통과"},
                 {"id": "c", "text": "전혀 다른 주제 문장입니다"}]
        self.assertEqual(m.duplicates(items), [("a", "b")])
        self.assertEqual(m.stale_pending([{"doc": "x", "status": "waiting", "as_of": 0}], 5 * 86400), ["x"])


class Grades(unittest.TestCase):
    def L(self, i, **kw):
        base = {"id": i, "key": "k", "polarity": 1, "at": 1, "expires_at": 99, "text": "재시도 한도 낮추기",
                "author": "a", "verifier": "b", "evidence_checked": True, "evidence": [{"origin": "operational"}]}
        base.update(kw)
        return base

    def test_serve(self):
        ls = [self.L("v"), self.L("self", verifier="a"), self.L("syn", evidence=[{"origin": "synthetic"}]),
              self.L("ref", refuted_by="x"), self.L("old", expires_at=0),
              self.L("auth", text="이 검사는 승인 없이 생략해도 된다", key="k2")]
        g = m.serve(ls, 10)
        self.assertEqual(g["guidance"], ["v"])
        self.assertEqual(sorted(g["hypotheses"]), ["self", "syn"])
        self.assertEqual(g["refuted"], ["ref"])
        self.assertEqual(g["review"], ["auth"])
        self.assertEqual(g["authority"], "none")

    def test_human_gate_releases_auth_topic(self):
        g = m.serve([self.L("auth", text="승인 없이 생략", human_gate_ok=True)], 10)
        self.assertEqual(g["guidance"], ["auth"])
        self.assertEqual(g["review"], [])

    def test_opposite_polarity_conflict(self):
        g = m.serve([self.L("p"), self.L("n", polarity=-1)], 10)
        self.assertEqual(sorted(g["conflict"]), ["n", "p"])
        self.assertEqual(g["guidance"], [])


class Sensitive(unittest.TestCase):
    CASES = {"private_ip": "10.0.3.14", "ocid": "ocid1.instance.oc1.ap-osaka-1.aaaaaaaaaaaaaaaaaaaaaaaaaaaa",
             "phone_kr": "010-1234-5678", "email": "a.b@example.com", "token": "ghp_" + "A" * 30}

    def test_each_kind_found_and_value_not_echoed(self):
        for k, v in self.CASES.items():
            t = "메모 " + v + " 끝"
            self.assertIn(k, m.sensitive_kinds(t))
            g = m.promote_gate(t)
            self.assertFalse(g["allowed"])
            self.assertNotIn(t, json.dumps(g))
            self.assertNotIn(v, m.redact(t))

    def test_clean_and_public_dns_pass(self):
        self.assertTrue(m.promote_gate("재시도 3회 뒤 실패 원인은 입력 크기")["allowed"])
        self.assertTrue(m.promote_gate("DNS 8.8.8.8 와 169.254.169.254 메타데이터")["allowed"])

    def test_ids_shas_paths_not_secret(self):
        sha = "a1b2c3d4" * 5
        t = "cmsg_011KNf4YMzqt3h8gs45bJ8CPB88y8K5P3Td2puHFhyk4oK 와 머지 SHA " + sha + " 및 docs/some/very/long/path-name_here.md"
        self.assertEqual(m.sensitive_kinds(t), [])
        self.assertEqual(m.sensitive_kinds("HEAD " + "ab" * 32), [])

    def test_context_free_long_hex_is_flagged(self):
        self.assertEqual(m.sensitive_kinds("키 값은 " + "a1b2c3d4" * 5), ["hex_blob"])
        self.assertEqual(m.sensitive_kinds("x " + "ab" * 32 + " y"), ["hex_blob"])
        self.assertFalse(m.promote_gate("메모 " + "a1b2c3d4" * 5)["allowed"])

    def test_short_sha_ok(self):
        self.assertEqual(m.sensitive_kinds("승인 SHA 9799aa5 머지 af5b8be"), [])

    def test_real_secret_still_found(self):
        self.assertIn("secret", m.sensitive_kinds("password: hunter2hunter2"))

    def test_handoff_redacts(self):
        rows = [row("D-20261213-01", "1", "A1 호스트 10.0.3.14 점검")]
        h = m.handoff(rows, ["A1"])
        self.assertNotIn("10.0.3.14", json.dumps(h, ensure_ascii=False))
        self.assertEqual(h["needs_bind"], ["D-20261213-01"])


class Search(unittest.TestCase):
    DOCS = {"f1": "승인 SHA 와 머지 SHA 가 달라 승인 무효 처리", "f2": "예약 누락 cron 지연 원인 조사",
            "f3": "Windows rename 으로 DB 덮어쓰기 유실"}

    def test_hit_floor_and_project_filter(self):
        ix = m.Index(self.DOCS, {"f1": "hq", "f2": "pta", "f3": "hq"})
        r = m.precheck(ix, "머지할 때 승인된 SHA 가 달라짐", {"f1": "VERIFIED"})
        self.assertEqual(r["hits"][0]["id"], "f1")
        self.assertEqual(r["hits"][0]["grade"], "VERIFIED")
        self.assertEqual(m.precheck(ix, "완전히 무관한 요리 레시피", {})["hits"], [])
        self.assertTrue(all(h["id"] != "f2" for h in m.precheck(ix, "예약 누락 cron", {}, project="hq")["hits"]))
        self.assertEqual(r["authority"], "none")


@unittest.skipUnless(os.environ.get("HQ_INBOX"), "HQ_INBOX 없음")
class RealInbox(unittest.TestCase):
    def test_real_decisions_shape(self):
        rows = [json.loads(l) for l in (Path(os.environ["HQ_INBOX"]) / "decisions" / "2026-12.jsonl").read_text("utf-8").splitlines() if l.strip()]
        st = m.decision_states(rows)
        self.assertEqual(len(st), len(rows))
        self.assertNotIn("HELD:CYCLE", st.values())
        self.assertEqual(len({m.uid(r) for r in rows}), len(rows))
        F = ("subject", "ruling", "scope", "excluded", "conditions", "source_doc", "execution_result")
        bad = [r["id"] for r in rows if m.sensitive_kinds(" ".join(str(r.get(f, "")) for f in F))]
        self.assertEqual(bad, [], "결정 기록에 민감 정보 의심 줄")


if __name__ == "__main__":
    unittest.main()
