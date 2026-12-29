"""C3-0 그림자 실행기 tools/c3_runner.py 합성 시험 (Claude, 2026-12-17). 서버·운영 연결·네트워크 없음.

대표 결정 4개(그림자 전용 제한 승인 · 대표 PC 개인 키 · 큐 자체 점검+증권사 합성 리플레이 · hq-c3-run 전용 계정)가
코드에서 지켜지는지와, 실행기가 남긴 파일을 tools/c3_facts.py 의 고정 기준(R5·S2~S4)이 그대로 받는지 본다.
시험용 승인 키는 여기서 새로 만든다(대표 키 아님). PASS 는 운영 PASS 가 아니다."""
import base64
import datetime
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import c3_facts as F  # noqa: E402
import c3_runner as R  # noqa: E402

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:                       # pragma: no cover
    Ed25519PrivateKey = None

TODAY = datetime.datetime.now(datetime.timezone.utc).date()


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography 없음")
@unittest.skipIf(os.name != "posix", "A1(리눅스) 전용 실행기: 파일 주인·권한·계정 확인이 POSIX 전제")
class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.root = self.tmp / "root"
        self.key = Ed25519PrivateKey.generate()
        raw = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.pub = self.tmp / "approver.pub"
        self.pub.write_text("%s\nref cmsg_C3RUNNERTEST0001\n" % base64.b64encode(raw).decode(), encoding="ascii")
        policy = json.loads(R.POLICY.read_text(encoding="utf-8"))
        policy["approver_fp"] = hashlib.sha256(raw).hexdigest()[:16]
        self.policy = policy
        self.write_policy()
        for d in (F.QUEUE_DIR, F.BASE + "/ledger", F.BASE + "/stores", F.HEADS, "etc/hq-c3", "etc/hq-c3-run"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        R.keygen(self.root / F.KEYS)
        (self.root / F.OWNERS).write_text(json.dumps({k: "a1" for k in policy["kinds"]}), encoding="utf-8")
        os.chmod(self.root / F.OWNERS, 0o644)
        self.approve()
        self.runners = []

    def tearDown(self):
        for r in self.runners:
            r.close()

    def write_policy(self, **over):
        self.policy.update(over)
        self.policy_path = self.tmp / "c3_shadow.json"
        self.policy_path.write_text(json.dumps(self.policy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.version = R.policy_version(self.policy_path)

    def line(self, seq=1, what=R.WHAT, scope=None, version=None, at=None, until=None, ref="cmsg_C3RUNNERAPPROVE01"):
        from gates import approval_message
        at = at or TODAY.isoformat()
        until = until or (TODAY + datetime.timedelta(days=30)).isoformat()
        scope, version = scope or self.policy["scope"], version or self.version
        sig = self.key.sign(approval_message(seq, what, at, ref, scope, version, until))
        return json.dumps({"v": 2, "seq": seq, "what": what, "scope": scope, "version": version, "until": until,
                           "at": at, "ref": ref, "sig": base64.b64encode(sig).decode()}, sort_keys=True)

    def approve(self, text=None):
        (self.root / F.APPROVAL).write_text((text if text is not None else self.line()) + "\n", encoding="utf-8")

    def runner(self, today=None):
        r = R.ShadowRunner(self.root, key_owner_uid=os.getuid(), policy_path=self.policy_path, key_path=self.pub,
                           today=today, out=lambda *_: None)
        self.runners.append(r)
        return r

    def started(self):
        r = self.runner()
        r.open()
        return r


class Signature(Base):
    def test_pure_python_verify_agrees_with_cryptography(self):
        raw = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        msg = b"hq shadow approval"
        sig = self.key.sign(msg)
        self.assertTrue(R.ed25519_ok(raw, msg, sig))
        self.assertFalse(R.ed25519_ok(raw, msg + b"!", sig))
        self.assertFalse(R.ed25519_ok(raw, msg, sig[:63] + bytes([sig[63] ^ 1])))
        self.assertFalse(R.ed25519_ok(raw, msg, b"\0" * 64))
        with mock.patch.dict(sys.modules, {"cryptography.exceptions": None}):      # A1 에 패키지가 없을 때의 길
            self.assertTrue(R._sig_ok(raw, msg, sig))
            self.assertFalse(R._sig_ok(raw, msg + b"!", sig))

    def test_the_signed_shadow_approval_passes(self):
        aid, until = R.check_approval(self.line(), self.policy, self.version, TODAY.isoformat(), self.pub)
        self.assertTrue(aid.startswith("1:"))
        self.assertEqual(until, (TODAY + datetime.timedelta(days=30)).isoformat())

    def test_anything_else_is_refused(self):
        other = Ed25519PrivateKey.generate()
        good = json.loads(self.line())
        forged = dict(good, sig=base64.b64encode(other.sign(b"x")).decode())
        cases = {
            "다른 대상": self.line(what="C3"),
            "다른 환경": self.line(scope="other-env"),
            "다른 정책 지문": self.line(version="0" * 16),
            "만료": self.line(at=(TODAY - datetime.timedelta(days=40)).isoformat(),
                            until=(TODAY - datetime.timedelta(days=1)).isoformat()),
            "아직 시작 전": self.line(at=(TODAY + datetime.timedelta(days=1)).isoformat(),
                                until=(TODAY + datetime.timedelta(days=5)).isoformat()),
            "90일 초과": self.line(until=(TODAY + datetime.timedelta(days=91)).isoformat()),
            "서명 바꿔치기": json.dumps(forged),
            "내용 바꿔치기": json.dumps(dict(good, until=(TODAY + datetime.timedelta(days=60)).isoformat())),
            "두 줄": self.line() + "\n" + self.line(seq=2),
            "빈 파일": "",
            "JSON 아님": "{",
        }
        for name, text in cases.items():
            with self.subTest(name):
                with self.assertRaises(R.Halt):
                    R.check_approval(text, self.policy, self.version, TODAY.isoformat(), self.pub)

    def test_the_key_must_be_the_one_the_policy_names(self):
        p = dict(self.policy, approver_fp="0" * 16)
        with self.assertRaisesRegex(R.Halt, "지문"):
            R.check_approval(self.line(), p, self.version, TODAY.isoformat(), self.pub)

    def test_changing_the_policy_needs_a_new_signature(self):
        old = self.version
        self.write_policy(max_jobs=self.policy["max_jobs"] + 1)
        self.assertNotEqual(old, self.version)
        with self.assertRaises(R.Halt):
            self.runner()                                           # 승인 줄은 옛 지문

    def test_approve_tool_prints_the_same_version(self):
        import approve
        self.assertEqual(approve.version_of(R.WHAT), R.policy_version())

    def test_the_real_policy_is_cost_zero_and_bound_to_the_registered_key(self):
        p = R.load_policy()
        self.assertEqual((p["cost_usd"], p["paid_models"], p["network"], p["external_effects"]), (0, False, "none", "none"))
        self.assertEqual(sorted(p["kinds"]), ["queue_selfcheck", "replay_synthetic"])
        import gates
        self.assertEqual(p["approver_fp"], gates.approver_fingerprint()[0])


class HostFiles(Base):
    def test_keys_file_is_made_once_and_never_printed(self):
        k = self.root / F.KEYS
        self.assertEqual(stat.S_IMODE(os.lstat(k).st_mode) & 0o037, 0)          # 그룹 읽기까지만
        with self.assertRaises(FileExistsError):
            R.keygen(k)                                             # 덮어쓰지 않음
        out = []
        with mock.patch("builtins.print", lambda *a, **_: out.append(" ".join(map(str, a)))):
            R.main(["keygen", "--out", str(self.tmp / "k2.json")])
        secret = json.loads((self.tmp / "k2.json").read_text())
        self.assertFalse(any(v in " ".join(out) for v in secret.values()))

    def test_keys_the_runner_could_change_are_refused(self):
        k = self.root / F.KEYS
        for mode in (0o666, 0o660, 0o644):
            with self.subTest(oct(mode)):
                os.chmod(k, mode)
                with self.assertRaises(R.Halt):
                    R.load_keys(k, os.getuid())
        os.chmod(k, 0o640)
        with self.assertRaises(R.Halt):
            R.load_keys(k, os.getuid() + 1)                         # root 가 아닌 주인
        link = self.tmp / "link.json"
        try:
            link.symlink_to(k)
        except OSError:
            self.skipTest("링크를 못 만듦")
        with self.assertRaises(R.Halt):
            R.load_keys(link, os.getuid())

    def test_owners_table_must_match_the_policy(self):
        p = self.root / F.OWNERS
        for body in ({"queue_selfcheck": "a1"}, {"queue_selfcheck": "a1", "replay_synthetic": "pc"},
                     {"queue_selfcheck": "a1", "replay_synthetic": "a1", "publish": "a1"}):
            with self.subTest(body):
                p.write_text(json.dumps(body))
                with self.assertRaises(R.Halt):
                    R.load_owners(p, self.policy)
        p.write_text(json.dumps({k: "a1" for k in self.policy["kinds"]}))
        os.chmod(p, 0o664)
        with self.assertRaises(R.Halt):
            R.load_owners(p, self.policy)

    def test_no_approval_file_no_runner(self):
        (self.root / F.APPROVAL).unlink()
        with self.assertRaisesRegex(R.Halt, "승인 파일 없음"):
            self.runner()
        with mock.patch("sys.stderr"):
            self.assertEqual(R.main(["check", "--root", str(self.root)]), R.HALT)


class Runs(Base):
    def test_three_jobs_leave_exactly_what_the_fixed_criteria_ask(self):
        r = self.started()
        runs = [r.tick() for _ in range(3)]
        self.assertEqual([x.status for x in runs], ["REPORTED"] * 3)
        self.assertEqual([x.kind for x in runs], ["queue_selfcheck", "replay_synthetic", "queue_selfcheck"])
        t = F._trace(self.root)
        self.assertEqual((t["error"], t["claims"], t["violations"], t["ledger_ok"]), (None, 3, [], True))
        for name in F.STORES:
            s = F._store(self.root, name)
            self.assertEqual((s["error"], s["lines"], s["chain_ok"], s["mac_all"], s["sig_ok"], s["head_match"]),
                             (None, 3, True, True, True, True), name)
        rows = R.ledger.read(self.root / F.LEDGER)
        claims = [x for x in rows if x.get("state") == "RUNNING"]
        self.assertTrue(all(x["basis"] == "shadow" and x["shadow_approval"] == r.approval_id and x["cost_usd"] == 0
                            for x in claims))
        self.assertEqual([x["state"] for x in rows], ["RUNNING", "COMPLETED"] * 3)
        lessons = [json.loads(x)["entry"]["lesson"] for x in (self.root / F.BASE / "stores" / "memory.jsonl").read_text().splitlines()]
        self.assertTrue(all(x["approved_by"] is None for x in lessons))     # 그림자 교훈은 사람 승인을 주장하지 않음
        spent = r.hub.db.execute("SELECT coalesce(sum(actual),0), count(*) FROM reservations").fetchone()
        self.assertEqual(tuple(spent), (0, 3))

    def test_restart_reopens_the_same_files_and_keeps_counting(self):
        r = self.started()
        r.tick()
        r.close()
        self.runners.remove(r)
        r2 = self.started()
        self.assertEqual(r2.tick().task, "c3s-r-2")
        self.assertEqual(F._trace(self.root)["claims"], 2)

    def test_approval_limit_is_enforced_by_the_ledger(self):
        self.write_policy(max_jobs=2)
        self.approve()
        r = self.started()
        r.tick(), r.tick()
        with self.assertRaisesRegex(R.Halt, "소진"):
            r.tick()
        self.assertEqual(F._trace(self.root)["claims"], 2)            # 큐는 세 번째를 집지 않음

    def test_expired_approval_stops_the_runner(self):
        r = self.started()
        r.tick()
        r.today = lambda: (TODAY + datetime.timedelta(days=31)).isoformat()
        with self.assertRaisesRegex(R.Halt, "만료"):
            r.tick()

    def test_unknown_outcome_blocks_every_later_claim_even_after_restart(self):
        r = self.started()
        r.tick()                                                       # 1번 = 자체 점검(정상)
        with mock.patch.object(R, "replay", side_effect=[123, RuntimeError("crash mid run")]):   # 기대값 계산 뒤 실행 중 죽음
            with self.assertRaisesRegex(R.Halt, "UNKNOWN_OUTCOME"):
                r.tick()
        with self.assertRaisesRegex(R.Halt, "끝나지 않은 시도"):
            r.tick()
        r.close()
        self.runners.remove(r)
        r2 = self.started()
        with self.assertRaisesRegex(R.Halt, "끝나지 않은 시도"):
            r2.tick()
        t = F._trace(self.root)
        self.assertEqual((t["claims"], t["violations"]), (2, []))

    def test_cost_above_zero_is_refused_by_the_ledger_and_the_hub(self):
        r = self.started()
        led = R.ShadowLedger(r.approval_id, r.until, r.policy)
        ok, why = led.claim("c3s-q-99", "c3shadow#99", "a" * 40, "c3s-q-99-a1", 0.01, path=self.root / F.LEDGER)
        self.assertEqual((ok, "비용 0" in why), (False, True))
        ok, why = led.claim("c3s-x-99", "c3shadow#99", "a" * 40, "c3s-x-99-a1", 0, path=self.root / F.LEDGER)
        self.assertEqual((ok, "종류" in why), (False, True))
        grant = r.hub.db.execute("SELECT max_cost FROM grants").fetchall()
        self.assertEqual([g[0] for g in grant], [0])

    def test_a_cut_store_tail_halts_at_open(self):
        r = self.started()
        r.tick(), r.tick()
        r.close()
        self.runners.remove(r)
        p = self.root / F.BASE / "stores" / "memory.jsonl"
        lines = p.read_text().splitlines(keepends=True)
        p.write_text("".join(lines[:-1]))
        with self.assertRaisesRegex(R.Halt, "서명 저장"):
            self.started()

    def test_a_broken_ledger_chain_halts(self):
        r = self.started()
        r.tick()
        p = self.root / F.LEDGER
        p.write_text(p.read_text().replace("RUNNING", "COMPLETED", 1))
        with self.assertRaises(R.Halt):
            r.tick()

    def test_a_job_not_through_the_glue_is_not_taken(self):
        """G8: 실행기 밖에서 같은 Hub 객체로 바로 claim 해도 경계가 막는다(접착 함수를 거친 claim 만)."""
        r = self.started()
        from hq_core.policy import sign
        from hq_core.router import Router
        task = {"kind": R.TASK_KIND, "difficulty": 1, "risk": 1, "quality": 1, "sensitivity": 0}
        args = Router.route_args("c3s-q-50", {"value": 50}, "c3shadow", "shadow", task, 0, False)
        n = R._nonce()
        r.hub.request_model("c3s-q-50", {"value": 50}, requester=R.REQ_ID, unit="c3shadow", action="shadow", task=task,
                            max_cost=0, nonce=n, signature=sign(r.keys[R.REQ_ID], "route", args, n, r.hub.instance),
                            allow_paid=False)
        self.assertIsNone(r.hub.claim(r.worker))

    def test_reboot_halts_and_only_a_person_lifts_restart(self):
        r = self.started()
        r.tick()
        r.close()
        self.runners.remove(r)
        with mock.patch.object(R.ShadowRunner, "boot", staticmethod(lambda: "other-boot")):
            with self.assertRaisesRegex(R.Halt, "restart"):
                self.started()                                         # 재부팅 뒤 스스로 시작하지 않음
            r2 = self.runner()
            with self.assertRaisesRegex(R.Halt, "restart"):
                r2.resume_restart("restore")                           # 확인 문구가 다르면 안 풂
            r2.close()
            r3 = self.runner()
            with mock.patch("hq_core.queue.CLOCK_STABLE_MS", 0):
                self.assertTrue(r3.resume_restart("restart"))
            r3.close()
            r4 = self.started()
            self.assertEqual(r4.tick().status, "REPORTED")
        self.assertEqual(F._trace(self.root)["violations"], [])

    def test_serve_loop_runs_until_stopped(self):
        r = self.started()
        calls = iter([False, False, True, True])
        R._serve(r, 0, lambda: next(calls))
        self.assertEqual(r.jobs_done(), 2)

    def test_serve_beats_at_most_a_third_of_the_worker_ttl(self):
        from hq_core import queue as Q
        self.assertLessEqual(R.HEARTBEAT_S * 3 * 1000, Q.WORKER_TTL)
        clock = [0.0]
        sleeps = []
        beats = []

        class Fake:
            worker = "w"
            policy = {"interval_s": 900}
            class hub:
                @staticmethod
                def heartbeat(w):
                    beats.append(clock[0])
                    return True
                @staticmethod
                def clock_status():
                    return {"halted": None}
            def tick(self):
                return None

        def sleep(t):
            sleeps.append(t)
            clock[0] += t
        with mock.patch.object(R.time, "sleep", sleep), mock.patch.object(R.time, "monotonic", lambda: clock[0]):
            R._serve(Fake(), 900, lambda: clock[0] >= 900)
        self.assertTrue(sleeps and max(sleeps) <= R.HEARTBEAT_S)
        gaps = [b - a for a, b in zip([0.0] + beats, beats)]
        self.assertLessEqual(max(gaps), R.HEARTBEAT_S)

    def test_serve_halts_when_the_worker_signal_is_refused(self):
        clock = [0.0]

        class Fake:
            worker = "w"
            class hub:
                @staticmethod
                def heartbeat(w):
                    return False
            def tick(self):
                return None

        def sleep(t):
            clock[0] += t
        with mock.patch.object(R.time, "sleep", sleep), mock.patch.object(R.time, "monotonic", lambda: clock[0]):
            with self.assertRaises(R.Halt):
                R._serve(Fake(), 900, lambda: clock[0] > 5000)   # finite even if the guard is missing

    def test_reformatting_the_same_approval_does_not_reset_its_count(self):
        self.write_policy(max_jobs=1)
        self.approve()
        r = self.started()
        r.tick()
        aid = r.approval_id
        x = json.loads((self.root / F.APPROVAL).read_text())
        self.approve(json.dumps(x, separators=(",", ": "), sort_keys=False))       # 같은 서명, 다른 글자 모양
        r.close()
        self.runners.remove(r)
        r2 = self.started()
        self.assertEqual(r2.approval_id, aid)
        with self.assertRaisesRegex(R.Halt, "소진"):
            r2.tick()

    def test_refusals_happen_before_a_hub_job_is_made(self):
        self.write_policy(max_jobs=1)
        self.approve()
        r = self.started()
        r.tick()
        for _ in range(3):
            with self.assertRaises(R.Halt):
                r.tick()
        self.assertEqual(r.jobs_done(), 1)                              # 고아 작업 없음

    def test_head_behind_the_store_halts_at_open(self):
        r = self.started()
        r.tick()
        real = R.ShadowRunner._write_head

        def crash_on_memory(self_, name, store):
            if name == "memory":
                raise OSError("crash")
            return real(self_, name, store)
        with mock.patch.object(R.ShadowRunner, "_write_head", crash_on_memory):
            with self.assertRaises(OSError):
                r.tick()                                                # 장부 머리는 씀, 교훈 머리 쓰기 전에 죽음
        r.close()
        self.runners.remove(r)
        with self.assertRaisesRegex(R.Halt, "머리 기록이 저장 끝과 다름"):
            self.started()

    def test_wrong_account_is_refused(self):
        with mock.patch.object(R.os, "geteuid", lambda: os.getuid() + 1):
            with self.assertRaisesRegex(R.Halt, "hq-c3-run"):
                self.runner()
        with mock.patch.object(R.os, "getegid", lambda: os.getgid() + 1):
            with self.assertRaisesRegex(R.Halt, "키 파일"):
                self.runner()

    def test_a_person_settles_an_unknown_attempt_then_work_goes_on(self):
        r = self.started()
        with mock.patch.object(R, "selfcheck_crash", True, create=True), \
                mock.patch.object(R.ShadowRunner, "selfcheck", side_effect=RuntimeError("crash")):
            with self.assertRaisesRegex(R.Halt, "UNKNOWN_OUTCOME"):
                r.tick()
        att = [x for x in R.ledger.read(self.root / F.LEDGER) if x["state"] == "RUNNING"][0]["attempt"]
        with self.assertRaises(R.Halt):
            r.settle("c3s-q-9-a1", "없는 시도")
        self.assertEqual(r.settle(att, "로그 확인, 외부 효과 없음"), "c3s-q-1")
        self.assertEqual(r.tick().status, "REPORTED")
        self.assertEqual(F._trace(self.root)["violations"], [])

    def test_settle_after_a_crash_without_reboot_expires_the_dead_lease_first(self):
        r = self.started()
        with mock.patch.object(R.ShadowRunner, "selfcheck", side_effect=RuntimeError("crash")):
            with self.assertRaisesRegex(R.Halt, "UNKNOWN_OUTCOME"):
                r.tick()
        att = [x for x in R.ledger.read(self.root / F.LEDGER) if x["state"] == "RUNNING"][0]["attempt"]
        # 프로세스가 아예 죽었으면 작업은 running 으로 남고 리스만 지나감(가상 서버 실험): 그 상태로 되돌림
        r.hub.db.execute("UPDATE jobs SET state='running', worker=?, expires=1 WHERE state='blocked'", (r.worker,))
        r.hub.db.commit()
        with mock.patch.object(r.hub, "recover", wraps=r.hub.recover) as rec:
            self.assertEqual(r.settle(att, "프로세스 죽음 확인, 외부 효과 없음"), "c3s-q-1")
        self.assertTrue(rec.called)
        self.assertEqual(r.tick().status, "REPORTED")

    def test_settle_closes_an_attempt_whose_completion_line_could_not_be_written(self):
        r = self.started()
        real = r.glue.ledger.finish

        def full_disk(task, attempt, state, *a, **kw):
            if state == "COMPLETED":
                raise OSError(28, "No space left on device")
            return real(task, attempt, state, *a, **kw)
        with mock.patch.object(r.glue.ledger, "finish", full_disk):
            with self.assertRaisesRegex(R.Halt, "completion not recorded"):
                r.tick()
        att = [x for x in R.ledger.read(self.root / F.LEDGER) if x["state"] == "RUNNING"][0]["attempt"]
        self.assertEqual(r.hub.db.execute("SELECT state FROM jobs ORDER BY id DESC").fetchone()[0], "succeeded")
        with self.assertRaisesRegex(R.Halt, "끝나지 않은 시도"):
            r.tick()                                                    # 사람이 닫기 전엔 새 claim 없음
        self.assertEqual(r.settle(att, "디스크 가득 확인, 공간 확보"), "c3s-q-1")
        self.assertEqual(r.tick().status, "REPORTED")

    def test_replay_is_deterministic_and_fixed(self):
        self.assertEqual(R.replay(1, 250), R.replay(1, 250))
        self.assertEqual([R.replay(s, 250) for s in (1, 2, 3)], GOLDEN)
        self.assertNotEqual(R.replay(1, 250), R.replay(1, 249))


GOLDEN = [955062, 8473, 999943]  # 처음 고정한 값 — replay() 를 바꾸면 일부러 같이 바꿔야 함


class Isolation(unittest.TestCase):
    def test_runner_imports_no_network_or_process_tools(self):
        src = (ROOT / "tools" / "c3_runner.py").read_text(encoding="utf-8")
        for bad in ("import socket", "import urllib", "import http", "import subprocess", "import requests", "os.system"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()


class Consistency(Base):
    """장애 시험(12-28): 원장·큐·저장은 한 세트라 일부만 되돌려지면 조용히 돌지 않고 멈춘다. 킬스위치는 재시작 금지(Halt)."""

    def test_old_ledger_alone_is_refused_at_open(self):
        import shutil
        r = self.started()
        r.tick(); r.tick()
        old = self.tmp / "old-ledger.jsonl"
        shutil.copy(self.root / F.LEDGER, old)
        r.tick(); r.tick()
        r.close(); self.runners.remove(r)
        shutil.copy(old, self.root / F.LEDGER)
        with self.assertRaisesRegex(R.Halt, "개수가 서로 다름") as ctx:
            self.started()
        for must in ("증거 폴더에 옮겨", "restore-set", "지우지 않음"):     # 복구 문구: 증거 보관 → 같은 시점 세트 복원 → 삭제 금지
            self.assertIn(must, str(ctx.exception))

    def test_open_attempt_is_not_a_count_mismatch(self):
        r = self.started()
        r.tick()
        with mock.patch.object(R, "replay", side_effect=[123, RuntimeError("crash mid run")]):
            with self.assertRaisesRegex(R.Halt, "UNKNOWN_OUTCOME"):
                r.tick()
        r.close(); self.runners.remove(r)
        r2 = self.started()          # 열기는 통과, 새 claim 만 막힘
        with self.assertRaisesRegex(R.Halt, "끝나지 않은 시도"):
            r2.tick()

    def test_kill_switch_is_a_halt_not_a_restart_loop(self):
        r = self.started()
        r.tick()
        r.hub.kill(R.REQ_ID, "test")
        with self.assertRaisesRegex(R.Halt, "거부"):
            r.tick()
        self.assertEqual(R.main.__name__, "main")

    def test_orphan_queued_job_after_a_crash_before_claim_is_not_a_mismatch(self):
        from unittest import mock as _m
        from hq_core.glue import Glue
        r = self.started()
        r.tick()
        with _m.patch.object(Glue, "full_digest", side_effect=KeyboardInterrupt("crash")):
            with self.assertRaises(KeyboardInterrupt):
                r.tick()                               # 큐엔 작업이 생겼지만 원장 claim 전에 죽음
        r.close(); self.runners.remove(r)
        r2 = self.started()                            # 거짓 정지 없이 열림
        self.assertEqual(r2.tick().status, "REPORTED")


class SingleRunner(Base):
    """05: 실행기(run/once)는 한 번에 하나만. check·settle 은 잠금 없이 무해."""

    def test_second_exclusive_open_is_refused_and_released_on_close(self):
        a = self.runner()
        a.open(exclusive=True)
        b = self.runner()
        with self.assertRaisesRegex(R.Halt, "이미 이 큐를 쓰는 중"):
            b.open(exclusive=True)
        a.close()
        self.runners.remove(a)
        c = self.runner()
        c.open(exclusive=True)            # 첫째가 닫히면 풀림

    def test_non_exclusive_open_is_still_allowed_for_check_and_settle(self):
        a = self.runner()
        a.open(exclusive=True)
        b = self.runner()
        b.open()                          # 잠금 안 씀(점검용)

    def test_the_lock_dies_with_a_killed_process(self):
        import subprocess
        code = ("import sys,os;sys.path[:0]=[%r,%r];import c3_runner as R;"
                "r=R.ShadowRunner(%r,key_owner_uid=os.getuid(),policy_path=%r,key_path=%r,out=lambda *_:None);"
                "r.open(exclusive=True);os._exit(9)") % (str(R.__file__).rsplit('/',1)[0], str(Path(R.__file__).resolve().parents[1]),
                                                         str(self.root), str(self.policy_path), str(self.pub))
        self.assertEqual(subprocess.run([sys.executable, "-c", code]).returncode, 9)
        self.runner().open(exclusive=True)   # 죽은 프로세스의 잠금은 남지 않음


class RepairReports(Base):
    """02/04: 완료 줄은 있는데 저장 줄·머리가 덜 쓰인 채 죽음 → 정지 → repair_reports 로만 마무리. 억지 맞춤 금지."""

    def crash_in_report(self, where):
        r = self.started()
        r.tick()
        if where == "head1":      # 재무 줄 뒤, 재무 머리 전
            patch = mock.patch.object(R.ShadowRunner, "_write_head", side_effect=KeyboardInterrupt("crash"))
        elif where == "mem":      # 재무 줄·머리 뒤, 교훈 줄 전
            patch = mock.patch.object(r.mem, "add", side_effect=KeyboardInterrupt("crash"))
        else:                     # 완료 줄 뒤, 저장 전부 전
            patch = mock.patch.object(R.ShadowRunner, "_report", side_effect=KeyboardInterrupt("crash"))
        with patch:
            with self.assertRaises(KeyboardInterrupt):
                r.tick()
        r.close()
        self.runners.remove(r)

    def check_repair(self, where):
        self.crash_in_report(where)
        with self.assertRaises(R.Halt):
            self.started()                           # 재시작은 멈춤(조용히 안 돎)
        r = self.runner()
        after = r.repair_reports("시험: 저장 도중 종료 확인")
        self.assertEqual(after["finance"], [2, 2])
        self.assertEqual(after["memory"], [2, 2])
        r.close()
        self.runners.remove(r)
        r2 = self.started()                          # 이제 열림
        self.assertEqual(r2.tick().status, "REPORTED")
        t = F._trace(self.root)
        self.assertEqual(t["violations"], [])
        log = (self.root / F.LEDGER).with_name("recover.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(log), 1)
        self.assertIn("저장 도중", log[0])

    def test_killed_between_finance_line_and_its_head(self):
        self.check_repair("head1")

    def test_killed_between_finance_and_lesson(self):
        self.check_repair("mem")

    def test_killed_after_completed_line_before_any_store_line(self):
        self.check_repair("none")

    def test_ledger_rolled_back_cannot_be_forced_to_match(self):
        r = self.started()
        for _ in range(4):
            r.tick()
        r.close(); self.runners.remove(r)
        rows = (self.root / F.LEDGER).read_text(encoding="utf-8").splitlines(True)
        (self.root / F.LEDGER).write_text("".join(rows[:4]), encoding="utf-8")     # 원장만 2건으로 되돌림
        r = self.runner()
        with self.assertRaisesRegex(R.Halt, "한 줄 넘게 다름"):
            r.repair_reports("시험: 억지로 맞추면 안 됨")
        self.assertEqual(len((self.root / F.LEDGER).read_text(encoding="utf-8").splitlines()), 4)

    def test_open_attempt_must_be_settled_first(self):
        r = self.started()
        r.tick()
        with mock.patch.object(R, "replay", side_effect=[123, RuntimeError("crash mid run")]):
            with self.assertRaisesRegex(R.Halt, "UNKNOWN_OUTCOME"):
                r.tick()
        r.close(); self.runners.remove(r)
        r2 = self.runner()
        with self.assertRaisesRegex(R.Halt, "열린 시도"):
            r2.repair_reports("시험: 열린 시도 있음")


class ClockRecovery(Base):
    """01: 시계가 튀어 멈춘 뒤 사람이 풀 수 있다(서명·안정 5초 필요, 이유 기록). restore 는 못 푼다."""

    def test_clock_jump_halt_can_be_lifted_by_a_person_with_a_reason(self):
        import time as _t
        real = _t.time_ns
        off = [0]
        with mock.patch("time.time_ns", lambda: real() + off[0]):
            r = self.started()
            r.tick()
            off[0] = 3_000_000_000                                  # 벽시계 +3초 (이후 유지)
            with self.assertRaises(R.Halt):
                r.tick()
            r.close(); self.runners.remove(r)
            with self.assertRaisesRegex(R.Halt, "clock jump"):
                self.started()
            r2 = self.runner()
            with self.assertRaisesRegex(R.Halt, "--reason"):
                r2.resume_restart("clock")                          # 이유 없으면 안 풂
            with self.assertRaisesRegex(R.Halt, "--confirm clock"):
                r2.resume_restart("restart", reason="x" * 5)        # 종류가 다르면 안 풂
            _t.sleep(6)                                            # 안정 5초
            self.assertTrue(r2.resume_restart("clock", reason="시험: 시계 단계 확인"))
            r2.close(); self.runners.remove(r2)
            log = (self.root / F.LEDGER).with_name("recover.jsonl").read_text(encoding="utf-8")
            self.assertIn("시계 단계 확인", log)
            r3 = self.started()                                     # 이제 열림 (열린 시도가 있으면 settle 이 먼저)
            rows = R.ledger.read(self.root / F.LEDGER)
            for o in R.ShadowLedger.open_attempts(rows):
                r3.settle(o["attempt"], "시험: 시계 점프로 못 시작한 작업")
            self.assertEqual(r3.tick().status, "REPORTED")

    def test_restore_halt_is_not_lifted_by_this_command(self):
        r = self.runner()
        r._open_hub()
        r.hub.db.execute("UPDATE clock_guard SET halted='restore', stable_since=1 WHERE id=1")
        r.hub.db.commit()
        with self.assertRaisesRegex(R.Halt, "restore"):
            r.resume_restart("restart")


class BackupSet(Base):
    """03: 큐·원장·저장·머리는 한 세트로 백업·복원한다. 큐만 되돌린 상태는 억지로 못 푼다(설계). 덮어쓰기·삭제 없음."""

    def run_n(self, n):
        r = self.started()
        for _ in range(n):
            r.tick()
        r.close(); self.runners.remove(r)

    def move_live_aside(self):
        ev = self.tmp / "evidence"
        ev.mkdir()
        for rel in ("var/lib/hq-c3", "var/lib/hq-c3-heads"):
            shutil.move(str(self.root / rel), str(ev / rel.replace("/", "_")))
        return ev

    def test_backup_then_restore_set_continues_without_duplicates(self):
        self.run_n(3)
        bk = self.tmp / "bk"
        counts = R.backup_set(self.root, bk)
        self.assertEqual((counts["completed"], counts["ok"]), (3, True))
        self.run_n(2)                                        # 백업 뒤 2건 = 허용 손실 범위
        self.move_live_aside()
        self.assertEqual(R.restore_set(self.root, bk)["completed"], 3)
        r = self.started()
        self.assertEqual(r.tick().status, "REPORTED")
        done = [x["task"] for x in R.ledger.read(self.root / F.LEDGER) if x["state"] == "COMPLETED"]
        self.assertEqual(len(done), len(set(done)))
        self.assertEqual(done[-1], "c3s-r-4")
        self.assertEqual(F._trace(self.root)["violations"], [])

    def test_queue_only_restore_stays_halted_and_the_set_restore_is_the_way_out(self):
        self.run_n(2)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk)
        self.run_n(2)
        q = next((self.root / "var/lib/hq-c3/queue").glob("*.sqlite3"))
        for e in ("-wal", "-shm"):
            if Path(str(q) + e).exists():
                Path(str(q) + e).unlink()
        shutil.copy(next((bk / "var/lib/hq-c3/queue").glob("*.sqlite3")), q)
        with self.assertRaisesRegex(R.Halt, "restore"):
            self.started()
        self.move_live_aside()
        R.restore_set(self.root, bk)
        self.assertEqual(self.started().tick().status, "REPORTED")

    def test_restore_refuses_a_non_empty_target_and_a_tampered_backup(self):
        self.run_n(1)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk)
        with self.assertRaisesRegex(R.Halt, "비어 있지 않음"):
            R.restore_set(self.root, bk)
        with self.assertRaisesRegex(R.Halt, "이미 있음"):
            R.backup_set(self.root, bk)                      # 덮어쓰기 없음
        (bk / "var/lib/hq-c3/ledger/ledger.jsonl").write_text("x\n", encoding="utf-8")
        self.move_live_aside()
        with self.assertRaisesRegex(R.Halt, "목록과 다름"):
            R.restore_set(self.root, bk)

    def test_backup_records_time_hashes_and_every_component(self):
        self.run_n(2)
        bk = self.tmp / "bk"
        c = R.backup_set(self.root, bk)
        meta = json.loads((bk / "META.json").read_text(encoding="utf-8"))
        names = set(meta["files"])
        for must in ("sqlite3", "ledger.jsonl", "finance.jsonl", "memory.jsonl", "finance.head", "memory.head", "queue.anchor"):
            self.assertTrue(any(n.endswith(must) for n in names), must)          # 큐·장부·저장·머리·anchor 전부
        self.assertRegex(meta["created_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(meta["set_sha256"], c["set_sha256"])
        self.assertTrue(all(len(v["sha256"]) == 64 and v["size"] > 0 or v["size"] == 0 for v in meta["files"].values()))
        (bk / "META.json").write_text(json.dumps(dict(meta, set_sha256="0" * 64)), encoding="utf-8")
        self.move_live_aside()
        with self.assertRaisesRegex(R.Halt, "세트 해시"):
            R.restore_set(self.root, bk)

    def tree(self):
        return sorted((str(p.relative_to(self.root)), p.stat().st_size) for p in (self.root / "var").rglob("*") if p.is_file())

    def test_restore_failing_midway_leaves_no_half_set_and_deletes_nothing(self):
        self.run_n(3)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk)
        ev = self.move_live_aside()
        before_ev = sorted((str(p.relative_to(ev)), p.stat().st_size) for p in ev.rglob("*") if p.is_file())
        real = os.rename
        calls = {"n": 0}
        def flaky(a, b, *x, **k):
            if ".restoring-" in str(a):
                calls["n"] += 1
                if calls["n"] == 4:
                    raise OSError("disk full (simulated)")
            return real(a, b, *x, **k)
        with mock.patch.object(R.os, "rename", flaky):
            with self.assertRaises(OSError):
                R.restore_set(self.root, bk)
        live = [n for n, _ in self.tree() if ".restoring-" not in n and ".restore-failed-" not in n]
        self.assertEqual(live, [], live)                     # 정식 이름으로는 아무것도 없음(반쪽 세트 없음)
        kept = [n for n, _ in self.tree() if ".restore-failed-" in n or ".restoring-" in n]
        self.assertTrue(kept)                                # 지우지 않고 이름만 바뀜
        self.assertEqual(sorted((str(p.relative_to(ev)), p.stat().st_size) for p in ev.rglob("*") if p.is_file()), before_ev)
        self.assertTrue(all((bk / n).is_file() for n in json.loads((bk / "MANIFEST.json").read_text(encoding="utf-8"))))   # 백업 그대로
        # 실패 잔여물만 다른 곳으로 옮기면 다시 복원이 된다
        junk = self.tmp / "junk"
        junk.mkdir()
        for n, _ in self.tree():
            shutil.move(str(self.root / n), str(junk / n.replace("/", "_")))
        self.assertEqual(R.restore_set(self.root, bk)["completed"], 3)
        self.assertEqual(self.started().tick().status, "REPORTED")

    def test_failed_backup_is_renamed_not_deleted(self):
        self.run_n(1)
        bk = self.tmp / "bk"
        with mock.patch.object(R, "_set_counts", return_value={"ok": False}):
            with self.assertRaises(R.Halt):
                R.backup_set(self.root, bk)
        self.assertFalse(bk.exists())
        left = [p for p in self.tmp.iterdir() if p.name.startswith("bk.FAILED-")]
        self.assertEqual(len(left), 1)
        self.assertTrue((left[0] / "MANIFEST.json").exists())

    def test_backup_refuses_while_a_runner_is_running(self):
        r = self.runner()
        r.open(exclusive=True)
        with self.assertRaisesRegex(R.Halt, "이미 이 큐를 쓰는 중"):
            R.backup_set(self.root, self.tmp / "bk")
        self.assertFalse((self.tmp / "bk").exists())


class SetVerify(Base):
    """백업·복원은 개수뿐 아니라 사슬·서명까지 본다. 복원은 잠금을 잡고, 덮어쓰지 않고, 기록을 남긴다."""

    def run_n(self, n):
        r = self.started()
        for _ in range(n):
            r.tick()
        r.close(); self.runners.remove(r)

    def aside(self, name="evidence"):
        ev = self.tmp / name
        ev.mkdir()
        for rel in ("var/lib/hq-c3", "var/lib/hq-c3-heads"):
            shutil.move(str(self.root / rel), str(ev / rel.replace("/", "_")))
        return ev

    def live(self):
        return sorted(str(p.relative_to(self.root)) for p in (self.root / "var").rglob("*") if p.is_file())

    def flip_ledger(self):
        p = self.root / F.LEDGER
        rows = p.read_text(encoding="utf-8").splitlines()
        row = json.loads(rows[1]); row["target"] = row["target"] + "9"
        rows[1] = json.dumps(row, ensure_ascii=False, sort_keys=True)
        p.write_text("\n".join(rows) + "\n", encoding="utf-8")                # 줄 수는 그대로

    def flip_store(self):
        p = self.root / "var/lib/hq-c3/stores/finance.jsonl"
        rows = p.read_text(encoding="utf-8").splitlines()
        rows[1] = rows[1].replace("C3-0", "C3-9", 1)
        p.write_text("\n".join(rows) + "\n", encoding="utf-8")

    def flip_audit(self):
        q = next((self.root / "var/lib/hq-c3/queue").glob("*.sqlite3"))
        c = sqlite3.connect(str(q))
        trgs = c.execute("select name, sql from sqlite_master where type='trigger' and tbl_name='audit'").fetchall()
        for name, _ in trgs:                                                  # 파일을 직접 고친 손상·변조 흉내
            c.execute("drop trigger %s" % name)
        rid = c.execute("select min(id)+2 from audit").fetchone()[0]
        c.execute("update audit set decision=decision||'x' where id=?", (rid,))
        for _, sql in trgs:
            c.execute(sql)
        c.commit(); c.close()

    def assert_backup_refused(self, word):
        bk = self.tmp / "bk"
        with self.assertRaises(R.Halt) as e:
            R.backup_set(self.root, bk, key_owner_uid=os.getuid())
        self.assertIn(word, str(e.exception))
        self.assertFalse(bk.exists())                                         # 정상 이름으로 안 남음
        self.assertTrue(list(self.tmp.glob("bk.FAILED-*")))                   # 지우지 않고 표시만

    def test_backup_refuses_a_broken_ledger_chain_even_when_counts_agree(self):
        self.run_n(4); self.flip_ledger()
        self.assertTrue(R._set_counts(self.root)["ok"])                       # 개수만으로는 못 잡는 손상
        self.assert_backup_refused("원장 사슬")

    def test_backup_refuses_a_tampered_signed_store(self):
        self.run_n(4); self.flip_store()
        self.assertTrue(R._set_counts(self.root)["ok"])
        self.assert_backup_refused("서명 저장")

    def test_backup_refuses_a_broken_queue_audit_chain(self):
        self.run_n(4); self.flip_audit()
        self.assertTrue(R._set_counts(self.root)["ok"])
        self.assert_backup_refused("감사 사슬")

    def test_backup_says_what_it_checked_and_never_claims_stores_without_keys(self):
        self.run_n(2)
        full = R.backup_set(self.root, self.tmp / "bk1", key_owner_uid=os.getuid())
        self.assertEqual(full["verify"], {"ledger_chain": "ok", "queue_quick_check": "ok", "queue_audit_chain": "ok",
                                          "stores": "ok(strict)"})
        self.assertEqual(json.loads((self.tmp / "bk1" / "META.json").read_text(encoding="utf-8"))["verify"], full["verify"])
        nokey = R.backup_set(self.root, self.tmp / "bk2", key_owner_uid=os.getuid() + 1)      # 키를 못 읽는 계정
        self.assertTrue(nokey["verify"]["stores"].startswith("NOT_CHECKED"))
        with self.assertRaises(R.Halt):                                       # 명령줄은 키 없으면 백업 안 함
            R.backup_set(self.root, self.tmp / "bk3", key_owner_uid=os.getuid() + 1, require_keys=True)
        for bk in ("bk1", "bk2"):                                             # 백업 폴더엔 목록의 파일과 기록 3개뿐
            have = sorted(str(p.relative_to(self.tmp / bk)) for p in (self.tmp / bk).rglob("*") if p.is_file())
            want = sorted(list(json.loads((self.tmp / bk / "MANIFEST.json").read_text(encoding="utf-8")))
                          + ["MANIFEST.json", "COUNTS.json", "META.json"])
            self.assertEqual(have, want)                                      # -wal/-shm 같은 뒤늦은 파일 없음

    def test_a_wrong_account_leaves_nothing_behind(self):
        self.run_n(1)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk)
        ev = self.aside()
        with self.assertRaises(R.Halt):                                       # 키를 못 읽는 계정(root 로 잘못 돌린 경우)
            R.restore_set(self.root, bk, reason="시험", key_owner_uid=os.getuid() + 1, require_keys=True)
        self.assertFalse((self.root / "var/lib/hq-c3").exists())              # 폴더·잠금 파일도 안 만듦
        self.assertTrue((ev / "var_lib_hq-c3").is_dir())

    def test_restore_reads_a_backup_without_writing_into_it(self):
        self.run_n(2)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk)
        before = sorted((str(p.relative_to(bk)), p.stat().st_size, p.stat().st_mtime_ns) for p in bk.rglob("*") if p.is_file())
        self.aside()
        self.assertEqual(R.restore_set(self.root, bk, reason="시험")["completed"], 2)
        after = sorted((str(p.relative_to(bk)), p.stat().st_size, p.stat().st_mtime_ns) for p in bk.rglob("*") if p.is_file())
        self.assertEqual(after, before)                                       # 쓰기 금지 매체의 백업도 복원 가능

    def test_restore_refuses_a_set_that_open_would_refuse(self):
        self.run_n(3); self.flip_ledger()
        bk = self.tmp / "bk"
        with mock.patch.object(R, "_set_verify", lambda *a, **k: {"skipped": "old tool"}):    # 검증 없던 때 만든 백업
            R.backup_set(self.root, bk)
        self.aside()
        with self.assertRaises(R.Halt) as e:
            R.restore_set(self.root, bk, key_owner_uid=os.getuid())
        self.assertIn("원장 사슬", str(e.exception))
        self.assertFalse((self.root / "var/lib/hq-c3").exists())              # 자리는 빈 채(폴더·잠금 파일도 안 만듦)

    def test_restore_leaves_a_record_and_checks_the_expected_set_hash(self):
        self.run_n(3)
        bk = self.tmp / "bk"
        sha = R.backup_set(self.root, bk, key_owner_uid=os.getuid())["set_sha256"]
        self.aside()
        with self.assertRaises(R.Halt):
            R.restore_set(self.root, bk, reason="시험", expect_sha="0" * 64, key_owner_uid=os.getuid())
        self.assertEqual(self.live(), [])
        out = R.restore_set(self.root, bk, reason="시험: 같은 시점 복원", expect_sha=sha, key_owner_uid=os.getuid())
        self.assertEqual(out["completed"], 3)
        row = json.loads((self.root / "var/lib/hq-c3/ledger/recover.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((row["kind"], row["reason"], row["after"]["set_sha256"], row["after"]["expect_sha"]),
                         ("restore-set", "시험: 같은 시점 복원", sha, "matched"))
        self.assertEqual(row["before"], {"evidence": "NOT_GIVEN"})
        self.assertEqual(self.started().tick().status, "REPORTED")            # 기록 줄이 실행을 막지 않음

    def test_restore_refuses_a_backup_behind_the_evidence_unless_accepted(self):
        self.run_n(3)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk)
        self.run_n(2)                                                         # 백업 뒤 2건 더
        ev = self.aside()
        with self.assertRaises(R.Halt) as e:
            R.restore_set(self.root, bk, reason="시험", evidence=ev / "var_lib_hq-c3")
        self.assertIn("2건 뒤처짐", str(e.exception))
        self.assertEqual(self.live(), [])
        with self.assertRaises(R.Halt) as e:                                  # 경로를 잘못 적으면 대조 없이 지나가지 않음
            R.restore_set(self.root, bk, reason="시험", evidence=ev / "no-such-folder")
        self.assertIn("찾을 수 없음", str(e.exception))
        R.restore_set(self.root, bk, reason="시험: 2건 손실을 알고 되감음", evidence=ev / "var_lib_hq-c3", accept_rewind=True)
        row = json.loads((self.root / "var/lib/hq-c3/ledger/recover.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((row["before"]["behind"], row["before"]["behind_first"]), (2, ["c3s-r-4", "c3s-q-5"]))

    def test_a_runner_cannot_start_under_a_restore(self):
        self.run_n(2)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk)
        self.aside()
        real, seen = shutil.copy2, []
        def copy(src, dst, **k):
            if not seen:                                                      # 복원 도중 자동 재시작된 실행기
                r = self.runner()
                try:
                    r.open(exclusive=True)
                    seen.append("started")
                except R.Halt as why:
                    seen.append(str(why))
            return real(src, dst, **k)
        with mock.patch.object(R.shutil, "copy2", copy):
            self.assertEqual(R.restore_set(self.root, bk, reason="시험")["completed"], 2)
        self.assertIn("잠금", seen[0])
        self.assertEqual(self.started().tick().status, "REPORTED")

    def test_restore_never_overwrites_a_file_that_appeared_meanwhile(self):
        self.run_n(2)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk)
        self.aside()
        led = self.root / F.LEDGER
        real, seen = shutil.copy2, []
        def copy(src, dst, **k):
            out = real(src, dst, **k)
            if not seen:                                                      # 잠금을 안 쥐는 옛 실행기가 새 원장을 씀
                seen.append(1)
                led.parent.mkdir(parents=True, exist_ok=True)
                led.write_text("someone else's new ledger\n", encoding="utf-8")
            return out
        with mock.patch.object(R.shutil, "copy2", copy):
            with self.assertRaises(R.Halt) as e:
                R.restore_set(self.root, bk, reason="시험")
        self.assertIn("덮어쓰지 않음", str(e.exception))
        self.assertEqual(led.read_text(encoding="utf-8"), "someone else's new ledger\n")       # 남의 파일 그대로
        self.assertEqual([n for n in self.live() if ".restoring-" not in n and ".restore-failed-" not in n],
                         [str(led.relative_to(self.root))])                    # 반쪽 세트 없음, 잠금 파일도 안 남김

    def test_a_bare_folder_without_a_key_file_restores_and_says_stores_were_not_checked(self):
        self.run_n(2)
        bk = self.tmp / "bk"
        R.backup_set(self.root, bk)
        bare = self.tmp / "bare"
        bare.mkdir()
        out = R.restore_set(bare, bk, reason="시험: 훈련용 빈 폴더", require_keys=True)
        self.assertTrue(out["verify"]["stores"].startswith("NOT_CHECKED"))
        row = json.loads((bare / "var/lib/hq-c3/ledger/recover.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertTrue(row["after"]["verify"]["stores"].startswith("NOT_CHECKED"))


class LockFile(Base):
    def test_a_lock_file_that_cannot_be_opened_halts(self):
        with mock.patch.object(R.os, "open", side_effect=PermissionError("runner.lock")):
            with self.assertRaises(R.Halt) as e:
                R._take_lock(self.root / "var/lib/hq-c3/queue")
        self.assertIn("잠금 파일을 열 수 없음", str(e.exception))


class UnreadableQueue(Base):
    """큐 파일이 큐로 안 읽히면 정지(3). 안 잡힌 오류(1)로 나가 자동 재시작 고리에 들어가지 않는다."""

    def damaged(self, how):
        r = self.started()
        r.tick()
        r.close(); self.runners.remove(r)
        q = next((self.root / "var/lib/hq-c3/queue").glob("*.sqlite3"))
        for e in ("-wal", "-shm"):
            if Path(str(q) + e).exists():
                Path(str(q) + e).unlink()
        how(q)
        with self.assertRaises(R.Halt) as e:
            self.runner().open(exclusive=True)
        self.assertIn("큐 파일을 큐로 읽을 수 없음", str(e.exception))

    def test_wrong_schema(self):
        def how(q):
            c = sqlite3.connect(str(q)); c.execute("ALTER TABLE workers ADD COLUMN extra TEXT"); c.commit(); c.close()
        self.damaged(how)

    def test_not_a_database(self):
        self.damaged(lambda q: q.write_bytes(b"\x00" * 4096 + q.read_bytes()[4096:]))

    def test_cut_short(self):
        self.damaged(lambda q: q.write_bytes(q.read_bytes()[: q.stat().st_size // 2]))

    def test_empty_file(self):
        self.damaged(lambda q: q.write_bytes(b""))


class ApprovalFileChange(Base):
    """승인 줄은 청구의 근거: 도는 중에 치우면 다음 작업은 안 돌고, 미리 넣은 갱신 줄은 옛 만료일에 멈추지 않고 읽힌다."""

    def test_a_removed_approval_stops_the_next_job_and_the_restart_halts(self):
        r = self.started()
        self.assertEqual(r.tick().status, "REPORTED")
        os.rename(self.root / F.APPROVAL, str(self.root / F.APPROVAL) + ".revoked")
        with self.assertRaises(R.Retry):
            r.tick()
        self.assertEqual(len([x for x in R.ledger.read(self.root / F.LEDGER) if x["state"] == "RUNNING"]), 1)   # 새 청구 없음
        r.close(); self.runners.remove(r)
        with self.assertRaises(R.Halt) as e:                                  # 다시 뜨면 정지(3): 승인 파일 없음
            self.runner()
        self.assertNotIsInstance(e.exception, R.Retry)

    def test_a_renewed_approval_is_picked_up_by_the_restart(self):
        r = self.started()
        r.tick()
        self.approve(self.line(seq=2, ref="cmsg_C3RUNNERAPPROVE02", until=(TODAY + datetime.timedelta(days=60)).isoformat()))
        with self.assertRaises(R.Retry):
            r.tick()
        old = r.approval_id
        r.close(); self.runners.remove(r)
        r2 = self.started()
        self.assertNotEqual(r2.approval_id, old)
        self.assertEqual(r2.tick().status, "REPORTED")
        self.assertEqual(r2.glue.ledger.used(R.ledger.read(self.root / F.LEDGER)), 1)          # 새 승인으로 센 첫 청구

    def test_an_unchanged_approval_is_not_a_reason_to_stop(self):
        r = self.started()
        self.approve()                                                        # 같은 줄을 다시 씀(내용 동일)
        self.assertEqual(r.tick().status, "REPORTED")


class RetryAndExpiry(Base):
    """07: 작업 사이 신호 만료는 종료 코드 4(재시작이 새로 등록), 프로세스가 스스로 재등록하지 않음.
    10: 승인이 만료돼도 복구 명령(settle·resume-clock·repair-reports)은 쓸 수 있고, 작업은 못 돌림."""

    def test_idle_heartbeat_loss_exits_with_retry_code_and_a_restart_registers_a_new_worker(self):
        r = self.started()
        r.tick()
        with mock.patch.object(r.hub, "heartbeat", return_value=False):
            with self.assertRaises(R.Retry):
                R._beat(r)
        log = (self.root / F.LEDGER).with_name("recover.jsonl").read_text(encoding="utf-8")
        self.assertIn("worker-expired", log)
        r.close(); self.runners.remove(r)
        r2 = self.started()                                   # 재시작 = 열기 검사 전부 다시 + 새 작업자
        self.assertEqual(r2.tick().status, "REPORTED")
        done = [x["task"] for x in R.ledger.read(self.root / F.LEDGER) if x["state"] == "COMPLETED"]
        self.assertEqual(done, ["c3s-q-1", "c3s-r-2"])        # 중복·유실 없음

    def test_retry_is_not_the_halt_exit_code(self):
        self.assertEqual((R.HALT, R.RETRY), (3, 4))
        self.assertTrue(issubclass(R.Retry, R.Halt))

    def test_expired_approval_still_allows_recovery_commands_but_never_a_job(self):
        r = self.started()
        r.tick()
        r.close(); self.runners.remove(r)
        far = (TODAY + datetime.timedelta(days=400)).isoformat()
        with self.assertRaises(R.Halt):
            R.ShadowRunner(self.root, key_owner_uid=os.getuid(), policy_path=self.policy_path, key_path=self.pub,
                           today=lambda: far, out=lambda *_: None)
        rec = R.ShadowRunner(self.root, key_owner_uid=os.getuid(), policy_path=self.policy_path, key_path=self.pub,
                             today=lambda: far, out=lambda *_: None, recovery=True)
        self.runners.append(rec)
        self.assertEqual(rec.repair_reports("시험: 승인 만료 뒤 복구 명령"), {"finance": [1, 1], "memory": [1, 1]})
        with self.assertRaisesRegex(R.Halt, "복구 전용"):
            rec.tick()

    def test_a_bad_signature_is_still_refused_in_recovery_mode(self):
        self.approve(self.line(ref="cmsg_C3RUNNERAPPROVE01").replace('"seq": 1', '"seq": 2'))
        with self.assertRaises(R.Halt):
            R.ShadowRunner(self.root, key_owner_uid=os.getuid(), policy_path=self.policy_path, key_path=self.pub,
                           today=lambda: TODAY.isoformat(), out=lambda *_: None, recovery=True)


class BeatClockHalt(unittest.TestCase):
    """_beat 는 시계 가드가 멈췄으면 다음 작업 전에도 Halt(재시작이 풀지 못함, resume-clock 필요)."""

    def test_halted_clock_stops_at_the_beat(self):
        class Hub:
            @staticmethod
            def heartbeat(*a, **k):
                return True
            @staticmethod
            def clock_status():
                return {"halted": "clock jump"}
        class FakeRunner:
            hub = Hub()
            worker = "w"
            def _recover_log(self, *a, **k):
                pass
        with self.assertRaises(R.Halt) as ctx:
            R._beat(FakeRunner())
        self.assertNotIsInstance(ctx.exception, R.Retry)
