"""C3 진입 운영 사실 수집·판정(tools/c3_facts.py) 합성 시험 (Claude, 2026-12-17).

판정 기준을 결과 전에 고정한 것이 실제로 그렇게 동작하는지 본다: 진짜 접착 함수(hq_core/glue.py)로 돌린 큐·원장에서
R5 가 PASS, 원장 없이 claim 한 줄이 끼면 FAIL, 실행기 템플릿이 없으면 NOT_RUN(관문 기준을 낮추지 않음),
경보 예약·훈련 기록·서명 저장 사슬·머리 기록이 하나라도 틀리면 FAIL, 다른 커밋·부팅·계정·오래된 사실 파일은 FAIL.
전부 가짜 뿌리 폴더 안: 실제 systemd·사용자·부팅 id·서버 없음."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import c3_facts as F  # noqa: E402
import test_hq_glue_ops as ops  # noqa: E402
from hq_core.policy import canonical  # noqa: E402
from hq_core.signed_log import GENESIS, _digest  # noqa: E402

SHA = "a" * 40
UID = 4242
RUNNER_TEXT = b"[Service]\nUser=hq-c3-run\nExecStart=/usr/bin/true\n"


def store_rows(n, mac=True, sig=True, nonce=True, approver=False):
    rows, prev = [], GENESIS
    for i in range(1, n + 1):
        entry = dict({"entry_id": "e%d" % i}, **({"approved_by": "owner"} if approver else {}))
        r = {"seq": i, "prev": prev, "entry": entry, "nonce": "n%d" % i if nonce else None, "sig": "s" * 64 if sig else None}
        r["hash"] = _digest(r)
        if mac:
            r["mac"] = "m" * 64
        rows.append(r)
        prev = r["hash"]
    return rows, prev


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name) / "root"
        self.root.mkdir()
        self.tpl = Path(t.name) / "tpl"
        shutil.copytree(ROOT / "deploy" / "a1", self.tpl)
        (self.tpl / F.RUNNER).write_bytes(RUNNER_TEXT)          # the runner template does not exist yet in the repo
        units = self.root / F.UNITS_DIR
        units.mkdir(parents=True)
        for p in self.tpl.iterdir():
            shutil.copyfile(p, units / p.name)
        self.show = {F.RUNNER: {"ActiveState": "active", "SubState": "running", "MainPID": "321", "User": "hq-c3-run",
                                "UnitFileState": "enabled"},
                     "hq-c3-disk.timer": {"ActiveState": "active", "UnitFileState": "enabled"},
                     "hq-c3-disk.service": {"Result": "success", "ExecMainStatus": "0", "UnitFileState": "static"},
                     "hq-c3-disk-drill.service": {"Result": "success", "ExecMainStatus": "0", "UnitFileState": "static"}}
        for unit, show in self.show.items():
            show.update(FragmentPath="/" + F.UNITS_DIR + "/" + unit, DropInPaths="")
        (self.root / F.OWNERS).parent.mkdir(parents=True)
        (self.root / F.OWNERS).write_text(json.dumps({"shadow-replay": "a1"}))
        (self.root / F.SPOOL).parent.mkdir(parents=True)
        (self.root / F.SPOOL).write_text("🚨 디스크 여유 900MB < 기준 99999999MB: hq-c3 — 큐·원장 쓰기가 막힐 수 있음\n", encoding="utf-8")
        (self.root / F.BASE / "stores").mkdir(parents=True)
        (self.root / F.HEADS).mkdir(parents=True)
        for name in F.STORES:
            rows, last = store_rows(2)
            (self.root / F.BASE / "stores" / (name + ".jsonl")).write_text("".join(canonical(r) + "\n" for r in rows))
            (self.root / F.HEADS / (name + ".head")).write_text(json.dumps([2, last]))
        (self.root / F.QUEUE_DIR).mkdir(parents=True)
        (self.root / F.LEDGER).parent.mkdir(parents=True)
        (self.root / F.LEDGER).write_text("")
        self.facts_owner = (UID, 0o644)
        self.ownership = {}          # path suffix -> (uid, mode) the fake lstat reports
        for k in (F.QUEUE_DIR, F.LEDGER):
            self.ownership[k] = (UID, 0o700 if k == F.QUEUE_DIR else 0o600)
        self.ownership[F.OWNERS] = (0, 0o644)
        for name in F.STORES:
            self.ownership[F.BASE + "/stores/" + name + ".jsonl"] = (UID, 0o600)
        self.last_trigger = 999_400 * 10 ** 6
        self.patches = [mock.patch.object(F, "SHOW_UNIT", lambda unit, props: dict(self.show.get(unit, {}))),
                        mock.patch.object(F, "LAST_TRIGGER_US", lambda unit: self.last_trigger),
                        mock.patch.object(F, "BOOT", lambda: "boot-1"), mock.patch.object(F, "UPTIME_US", lambda: 10_000 * 10 ** 6),
                        mock.patch.object(F, "UID_OF", lambda name: UID), mock.patch.object(F, "NOW", lambda: 1_000_000),
                        mock.patch.object(F, "_git_head", lambda: SHA), mock.patch.object(F.os, "getuid", lambda: UID, create=True),
                        mock.patch.object(F, "_template", lambda name: F.norm_sha((self.tpl / name).read_bytes())
                                          if (self.tpl / name).is_file() else None),
                        mock.patch.object(F, "_stat", self.fake_stat)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    real_stat = staticmethod(F._stat)

    def fake_stat(self, p):
        st = self.real_stat(p)
        if self.root not in Path(p).parents:              # a facts file: written by the service account
            if st.get("exists"):
                st["uid"], st["mode"] = self.facts_owner
            return st
        rel = Path(p).relative_to(self.root).as_posix()
        if st.get("exists") and rel in self.ownership:
            st["uid"], st["mode"] = self.ownership[rel]
        return st

    def facts(self):
        out = Path(self.root.parent) / ("facts-%d.json" % len(list(self.root.parent.glob("facts-*"))))
        out.write_text(json.dumps(F.collect(self.root)))
        return out

    def judge(self, **kw):
        return {k: v[0] for k, v in F.evaluate(self.facts(), kw.pop("commit", SHA), now=kw.pop("now", 1_000_000),
                                                 boot=kw.pop("boot", "boot-1")).items()}


class GlueTrace(ops.Ops):
    """R5 on a queue and ledger written by the real glue."""

    def operate(self, n=3):
        for i in range(n):
            run, _ = self.approved("cmsg_C3FACTS%019d" % i)
            self.go(run)
            self.assertEqual(run.status, "EXECUTED", run.why)

    def place(self, root):
        qdir = root / F.QUEUE_DIR
        qdir.mkdir(parents=True)
        dst = sqlite3.connect(str(qdir / F.QUEUE_FILE))
        try:
            self.q.db.backup(dst)
        finally:
            dst.close()
        (root / F.LEDGER).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.path, root / F.LEDGER)

    def test_claims_through_the_glue_have_the_ledger_line_first(self):
        self.operate(3)
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            self.place(root)
            got = F._trace(root)
        self.assertEqual((got["error"], got["ledger_ok"], got["claims"], got["violations"]), (None, True, 3, []))

    def test_a_claim_without_its_ledger_line_is_a_violation(self):
        self.operate(3)
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            self.place(root)
            db = sqlite3.connect(str(root / F.QUEUE_DIR / F.QUEUE_FILE))
            job = db.execute("SELECT job FROM events WHERE state='running' LIMIT 1").fetchone()[0]
            db.execute("UPDATE authorizations SET digest=? WHERE job=?", ("f" * 64, job))   # claimed, no ledger line for it
            db.commit()
            db.close()
            got = F._trace(root)
        self.assertEqual(len(got["violations"]), 1)
        self.assertEqual(got["violations"][0]["why"], "no ledger line")

    def test_a_ledger_line_written_after_the_claim_is_a_violation(self):
        self.operate(3)
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            self.place(root)
            db = sqlite3.connect(str(root / F.QUEUE_DIR / F.QUEUE_FILE))
            db.execute("UPDATE events SET at=0 WHERE state='running'")                      # claims long before the ledger
            db.commit()
            db.close()
            got = F._trace(root)
        self.assertEqual({v["why"] for v in got["violations"]}, {"ledger after claim"})

    def test_a_second_claim_of_the_same_job_needs_its_own_ledger_line(self):
        """재시도(같은 지문의 두 번째 claim)는 첫 시도의 원장 줄로 덮이지 않는다."""
        self.operate(3)
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            self.place(root)
            db = sqlite3.connect(str(root / F.QUEUE_DIR / F.QUEUE_FILE))
            job, at, gen = db.execute("SELECT job, at, generation FROM events WHERE state='running' LIMIT 1").fetchone()
            db.execute("INSERT INTO events(job,previous,state,generation,at,reason) VALUES(?,?,?,?,?,?)",
                       (job, "retry_wait", "running", gen + 1, at + 1000, "retry"))
            db.commit()
            db.close()
            got = F._trace(root)
        self.assertEqual(got["claims"], 4)
        self.assertEqual([v["why"] for v in got["violations"]], ["no ledger line"])

    def test_last_trigger_is_read_raw_from_the_bus(self):
        """systemd < 259 의 `systemctl show` 는 LastTriggerUSec 를 지역 날짜로 찍는다 → busctl 원값(µs)만 받는다."""
        seen = []
        outs = {"t 1734431000123456\n": 1734431000123456, "t 0\n": 0, "Thu 2026-12-17 10:00:00 KST\n": None, "": None}
        for text, want in outs.items():
            class Out:
                returncode, stdout = 0, text
            with mock.patch.object(F.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or Out()):
                self.assertEqual(F._last_trigger_us("hq-c3-disk.timer"), want, text)
        self.assertEqual(seen[0][:2], ["busctl", "get-property"])
        self.assertEqual(seen[0][3], "/org/freedesktop/systemd1/unit/hq_2dc3_2ddisk_2etimer")
        self.assertEqual(seen[0][4:], ["org.freedesktop.systemd1.Timer", "LastTriggerUSec"])

    def test_missing_queue_is_an_error_not_a_pass(self):
        with tempfile.TemporaryDirectory() as t:
            got = F._trace(Path(t))
        self.assertIsNotNone(got["error"])
        self.assertEqual(got["claims"], 0)


for _name in dir(ops.Ops):            # only the trace tests here: the glue's own tests run in test_hq_glue_ops
    if _name.startswith("test_") and _name not in GlueTrace.__dict__:
        setattr(GlueTrace, _name, None)


class Judge(Base):
    def setUp(self):
        super().setUp()
        self.trace = {"claims": 3, "violations": [], "ledger_ok": True, "error": None}
        p = mock.patch.object(F, "_trace", lambda root: dict(self.trace))
        p.start()
        self.addCleanup(p.stop)

    def test_everything_in_place_passes(self):
        self.assertEqual(self.judge(), {"glue_in_operation": True, "disk_alarm": True, "store_in_operation": True})

    def test_no_runner_template_in_the_repo_stays_not_run(self):
        (self.tpl / F.RUNNER).unlink()
        got = self.judge()
        self.assertEqual((got["glue_in_operation"], got["store_in_operation"], got["disk_alarm"]), (None, None, True))

    def test_the_real_repo_runner_template_is_the_shadow_runner(self):
        """C3-0 그림자 실행기 템플릿(12-17 대표 결정 4): 전용 계정 hq-c3-run 으로 tools/c3_runner.py run, 네트워크 없음,
        막힘(종료 코드 3)은 다시 띄우지 않음, 쓰기 경로는 실행기 폴더만."""
        text = (ROOT / "deploy" / "a1" / F.RUNNER).read_text(encoding="utf-8")
        for line in ("User=%s" % F.SERVICE_USER, "Group=%s" % F.SERVICE_USER, "PrivateNetwork=yes",
                     "RestrictAddressFamilies=AF_UNIX", "RestartPreventExitStatus=3", "NoNewPrivileges=yes",
                     "ProtectSystem=strict", "UMask=0077",
                     "ExecStart=/usr/bin/python3 -I /opt/hq/ai-hq/tools/c3_runner.py run",
                     "ReadWritePaths=/var/lib/hq-c3/queue /var/lib/hq-c3/ledger /var/lib/hq-c3/stores /var/lib/hq-c3-heads"):
            self.assertIn("\n" + line + "\n", text, line)
        self.assertNotIn("/var/lib/hq-c3/alerts", text)                       # 경보 기록은 경보 계정 몫
        for name in F.DISK:
            self.assertTrue((ROOT / "deploy" / "a1" / name).is_file(), name)
            if name.endswith(".service"):
                self.assertIn("\nUser=hq-c3\n", (ROOT / "deploy" / "a1" / name).read_text(encoding="utf-8"))
        self.assertEqual(F.LEDGER.rsplit("/", 1)[0] + "/", F.BASE + "/ledger/")

    def test_runner_facts(self):
        cases = {
            "unit differs from template": lambda: (self.root / F.UNITS_DIR / F.RUNNER).write_bytes(RUNNER_TEXT + b"#x\n"),
            "not running": lambda: self.show[F.RUNNER].update(SubState="exited"),
            "another user": lambda: self.show[F.RUNNER].update(User="root"),
            "queue readable by group": lambda: self.ownership.update({F.QUEUE_DIR: (UID, 0o750)}),
            "ledger owned by another": lambda: self.ownership.update({F.LEDGER: (1, 0o600)}),
            "owners writable by group": lambda: self.ownership.update({F.OWNERS: (0, 0o664)}),
            "owners not root": lambda: self.ownership.update({F.OWNERS: (UID, 0o644)}),
            "two executors": lambda: (self.root / F.OWNERS).write_text(json.dumps({"a": "a1", "b": "github"})),
            "owners empty": lambda: (self.root / F.OWNERS).write_text("{}"),
            "too few claims": lambda: self.trace.update(claims=2),
            "a violation": lambda: self.trace.update(violations=[{"job": 1, "why": "no ledger line"}]),
            "ledger broken": lambda: self.trace.update(ledger_ok=False),
            "trace error": lambda: self.trace.update(error="OperationalError"),
            "drop-in overrides the runner": lambda: self.show[F.RUNNER].update(DropInPaths="/etc/systemd/system/x.d/o.conf"),
            "runner loaded from elsewhere": lambda: self.show[F.RUNNER].update(FragmentPath="/run/systemd/x"),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                change()
                self.assertIs(self.judge()["glue_in_operation"], False, name)

    def test_disk_alarm_facts(self):
        cases = {
            "timer differs": lambda: (self.root / F.UNITS_DIR / "hq-c3-disk.timer").write_text("x"),
            "drill unit missing": lambda: (self.root / F.UNITS_DIR / "hq-c3-disk-drill.service").unlink(),
            "timer disabled": lambda: self.show["hq-c3-disk.timer"].update(UnitFileState="disabled"),
            "timer inactive": lambda: self.show["hq-c3-disk.timer"].update(ActiveState="inactive"),
            "never fired": lambda: setattr(self, "last_trigger", 0),
            "unknown (busctl failed)": lambda: setattr(self, "last_trigger", None),
            "fired too long ago": lambda: setattr(self, "last_trigger", 990_000 * 10 ** 6),
            "fired in the future": lambda: setattr(self, "last_trigger", 1_001_000 * 10 ** 6),
            "drop-in on the alarm": lambda: self.show["hq-c3-disk.service"].update(DropInPaths="/etc/x.conf"),
            "only an unreadable-disk line": lambda: (self.root / F.SPOOL).write_text("🚨 디스크 여유를 못 읽음: hq-c3 — 경고\n", encoding="utf-8"),
            "a normal floor alert, not the drill": lambda: (self.root / F.SPOOL).write_text("🚨 디스크 여유 900MB < 기준 1024MB: hq-c3\n", encoding="utf-8"),
            "service failed": lambda: self.show["hq-c3-disk.service"].update(Result="exit-code"),
            "no drill alert": lambda: (self.root / F.SPOOL).write_text(""),
            "no spool": lambda: (self.root / F.SPOOL).unlink(),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                change()
                self.assertIs(self.judge()["disk_alarm"], False, name)

    def test_store_facts(self):
        def path(n):
            return self.root / F.BASE / "stores" / (n + ".jsonl")

        def rewrite(n, rows):
            path(n).write_text("".join(canonical(r) + "\n" for r in rows))
        rows, last = store_rows(2)
        cut = rows[:1]
        tampered = [dict(rows[0]), rows[1]]
        tampered[0]["entry"] = {"entry_id": "changed"}
        cases = {
            "cut tail (head says 2)": lambda: rewrite("finance", cut),
            "changed line": lambda: rewrite("memory", tampered),
            "no mac (not strict)": lambda: rewrite("finance", store_rows(2, mac=False)[0]),
            "nonce without sig": lambda: rewrite("finance", store_rows(2, sig=False)[0]),
            "empty": lambda: path("memory").write_text(""),
            "missing": lambda: path("memory").unlink(),
            "head missing": lambda: (self.root / F.HEADS / "finance.head").unlink(),
            "head wrong": lambda: (self.root / F.HEADS / "finance.head").write_text(json.dumps([2, "0" * 64])),
            "group writable": lambda: self.ownership.update({F.BASE + "/stores/finance.jsonl": (UID, 0o664)}),
            "runner down": lambda: self.show[F.RUNNER].update(ActiveState="failed"),
            "memory line without signature": lambda: rewrite("memory", store_rows(2, sig=False, nonce=False)[0]),
            "finance approver line without signature": lambda: rewrite("finance", store_rows(2, sig=False, nonce=False, approver=True)[0]),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                change()
                self.assertIs(self.judge()["store_in_operation"], False, name)

    def test_symlinked_store_is_refused(self):
        p = self.root / F.BASE / "stores" / "finance.jsonl"
        real = p.with_name("real.jsonl")
        p.rename(real)
        try:
            os.symlink(real, p)
        except (OSError, NotImplementedError):
            self.skipTest("이 호스트는 심볼릭 링크를 못 만듦(Windows 권한)")
        self.assertIs(self.judge()["store_in_operation"], False)

    def test_wrong_facts_file_fails_every_fact(self):
        cases = {"other commit": {"commit": "b" * 40}, "stale": {"now": 1_000_000 + F.MAX_AGE_S + 1},
                 "future": {"now": 1_000_000 - 10}, "other boot": {"boot": "boot-2"}, "unknown boot": {"boot": None}}
        for name, kw in cases.items():
            with self.subTest(name):
                if kw.get("boot", 1) is None:
                    with mock.patch.object(F, "BOOT", lambda: None):
                        got = self.judge(**kw)
                else:
                    got = self.judge(**kw)
                self.assertEqual(set(got.values()), {False}, name)

    def test_finance_settlement_line_needs_no_signature(self):
        p = self.root / F.BASE / "stores" / "finance.jsonl"
        rows, last = store_rows(2, sig=False, nonce=False)
        p.write_text("".join(canonical(r) + "\n" for r in rows))
        (self.root / F.HEADS / "finance.head").write_text(json.dumps([2, last]))
        self.assertIs(self.judge()["store_in_operation"], True)

    def test_facts_file_owned_by_another_or_writable_fails(self):
        for owner in ((0, 0o644), (UID, 0o666)):
            with self.subTest(owner):
                self.facts_owner = owner
                self.assertEqual(set(self.judge().values()), {False})

    def test_collected_by_another_account_fails(self):
        with mock.patch.object(F.os, "getuid", lambda: 0, create=True):
            f = self.facts()
        got = F.evaluate(f, SHA, now=1_000_000, boot="boot-1")
        self.assertEqual({v[0] for v in got.values()}, {False})
        self.assertIn("서비스 계정", got["disk_alarm"][1])

    def test_garbage_and_foreign_files_fail(self):
        for name, body in {"not json": "{", "list": "[]", "other tool": json.dumps({"tool": "x", "version": 1}),
                           "missing parts": None}.items():
            with self.subTest(name):
                p = self.root.parent / ("g-%s.json" % hashlib.sha256(name.encode()).hexdigest()[:6])
                if body is None:
                    f = json.loads(self.facts().read_text())
                    del f["units"]
                    body = json.dumps(f)
                p.write_text(body)
                got = F.evaluate(p, SHA, now=1_000_000, boot="boot-1")
                self.assertEqual({v[0] for v in got.values()}, {False}, name)
        missing = F.evaluate(self.root.parent / "none.json", SHA, now=1_000_000, boot="boot-1")
        self.assertEqual({v[0] for v in missing.values()}, {False})

    def test_collect_reads_no_key_files(self):
        """수집기는 고정된 경로만 연다: 키 이름이 들어간 파일은 읽지 않는다."""
        opened = []
        real = Path.read_bytes, Path.read_text

        def rb(p, *a, **k):
            opened.append(str(p))
            return real[0](p, *a, **k)

        def rt(p, *a, **k):
            opened.append(str(p))
            return real[1](p, *a, **k)
        (self.root / F.BASE / "chain.key").write_bytes(os.urandom(32))
        with mock.patch.object(Path, "read_bytes", rb), mock.patch.object(Path, "read_text", rt):
            F.collect(self.root)
        self.assertFalse([p for p in opened if "key" in Path(p).name.lower()], opened)

    def test_collect_cli_writes_a_new_file_only(self):
        out = self.root.parent / "cli.json"
        out.write_text("x")
        with self.assertRaises(SystemExit):
            F.main(["collect", "--out", str(out), "--root", str(self.root)])
        out.unlink()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(F.main(["collect", "--out", str(out), "--root", str(self.root)]), 0)
        self.assertEqual(json.loads(out.read_text())["tool"], "c3_facts")


class KindsWithFacts(unittest.TestCase):
    """c2_host 의 C3 진입 종류가 --facts 를 받으면 NOT_RUN 자리를 사실 판정으로 바꾸고, 없으면 그대로 NOT_RUN."""

    def test_fact_helper(self):
        import c2_host
        self.assertIsNone(c2_host._fact("disk_alarm", {"commit": SHA}))
        with mock.patch.object(F, "evaluate", lambda path, commit: {"disk_alarm": (True, "ok " + commit)}):
            self.assertEqual(c2_host._fact("disk_alarm", {"facts": "/x", "commit": SHA}), (True, "ok " + SHA))

    def test_glue_and_disk_checks_use_the_fact(self):
        import c2_host
        with tempfile.TemporaryDirectory() as t:
            for value in (True, False, None):
                with mock.patch.object(F, "evaluate", lambda path, commit, v=value: {
                        "glue_in_operation": (v, "g"), "disk_alarm": (v, "d"), "store_in_operation": (v, "s")}):
                    want = {True: "PASS", False: "FAIL", None: "NOT_RUN"}[value]
                    cfg = {"facts": "/x", "commit": SHA}
                    self.assertEqual(c2_host._glue_check(Path(t), cfg)[0]["result"], want)
                    self.assertEqual(c2_host._disk_alarm(Path(t), cfg)[0]["result"], want)
            self.assertEqual(c2_host._glue_check(Path(t), {"commit": SHA})[0]["result"], "NOT_RUN")
            self.assertEqual(c2_host._disk_alarm(Path(t), {"commit": SHA})[0]["result"], "NOT_RUN")

    def test_a_broken_alarm_function_fails_even_with_a_passing_fact(self):
        import c2_host
        with tempfile.TemporaryDirectory() as t, \
                mock.patch.object(F, "evaluate", lambda path, commit: {"disk_alarm": (True, "d")}), \
                mock.patch("dashboard.watchdog.disk_alerts", lambda paths, floor: []):
            self.assertEqual(c2_host._disk_alarm(Path(t), {"facts": "/x", "commit": SHA})[0]["result"], "FAIL")

    def test_cli_accepts_facts_only_for_the_five_kinds(self):
        import c2_host
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            c2_host.main(["anchor", "--data", "d", "--commit", SHA, "--expect", "e", "--out", "o", "--facts", "f"])


if __name__ == "__main__":
    unittest.main()
