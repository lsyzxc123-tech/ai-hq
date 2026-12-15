"""재난 복구 시험 (docs/DR_RUNBOOK.md 의 순서를 합성 자료로 그대로 밟는다, 네트워크·실제 저장소 없음).

1) 원장: 옛 백업으로 되돌리거나 기준점을 잃어도 이미 쓴 승인이 다시 통과하지 않고, 복구 절차(기준점 init → restored → 새 원문 승인)는 막히지 않는다.
2) 백업·복원 도구(tools/dr): 암호화 → 복원 왕복, 손상·잘림·목록 변조는 반쪽 복원 없이 실패, 원장 줄 수·hash 가 manifest 와 맞음.
   (2) 는 git 과 age 가 있을 때만 돈다 — 없는 CI 에서는 건너뜀.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HQ / "dashboard"))
sys.path.insert(0, str(HQ / "tools" / "dr"))

import ledger as L  # noqa: E402

T0 = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)
SHA = "a" * 40
TARGET = "ai-hq#999"
TASK = "dr-drill"


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def txt(p):
    return Path(p).read_text(encoding="utf-8")


class LedgerRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.w = Path(self.tmp.name)
        (self.w / "a1").mkdir()
        self.live = self.w / "ledger.jsonl"
        self.anchor = self.w / "a1" / "anchor.json"
        self._old = os.environ.get(L.ANCHOR_ENV)
        os.environ.pop(L.ANCHOR_ENV, None)

    def tearDown(self):
        if self._old is None:
            os.environ.pop(L.ANCHOR_ENV, None)
        else:
            os.environ[L.ANCHOR_ENV] = self._old
        self.tmp.cleanup()

    def approve(self, msg, req, t, hours=72):
        L.record(L.approval_entry(TASK, msg, req, "승인", "user", TARGET, SHA, "합성", 0, iso(t + timedelta(hours=hours)), at=iso(t)), self.live)

    def init_anchor(self, path=None):
        path = path or self.live
        _, n, head, _ = L._verify_rows(L._parse(txt(path)))
        os.environ[L.ANCHOR_ENV] = str(self.anchor)
        L.anchor(txt(path), init_expect=(n, head))

    def disaster(self):
        """승인 → 백업 → 백업 뒤 실행 완료(기준점 전진) → 원장을 백업 시점으로 되돌림. (백업 사본, 재난 전 전체 원장 글자) 를 돌려준다."""
        L.record(L.order_entry(TASK, "cmsg_DRILLorder0001", "합성 지시", at=iso(T0)), self.live)
        self.approve("cmsg_DRILLapprove001", "REQ-1", T0 + timedelta(minutes=1))
        self.init_anchor()
        backup = self.w / "backup.jsonl"
        shutil.copy(self.live, backup)
        ok, why = L.claim_at(TASK, TARGET, SHA, "try-1", 0, T0 + timedelta(hours=2), path=self.live)
        self.assertTrue(ok, why)
        L.finish(TASK, "try-1", "COMPLETED", TARGET, SHA, result="합성", path=self.live, at=iso(T0 + timedelta(hours=3)))
        L.anchor(txt(self.live))
        ok, _ = L.claim_at(TASK, TARGET, SHA, "try-2", 0, T0 + timedelta(hours=4), path=self.live)
        self.assertFalse(ok, "정상 원장에서는 같은 승인을 다시 못 씀")
        full = txt(self.live)
        shutil.copy(backup, self.live)
        return backup, full

    def test_lost_anchor_blocks_operational_paths(self):
        self.disaster()
        os.environ.pop(L.ANCHOR_ENV)
        ok, why = L.claim(TASK, TARGET, SHA, "try-3", 0, path=self.live)
        self.assertFalse(ok)
        self.assertIn("기준점", why)
        ok, why = L.check(TASK, TARGET, SHA, path=self.live, cost=0)
        self.assertFalse(ok)
        self.assertIn("기준점", why)

    def test_old_backup_with_live_anchor_blocks_claim_and_check(self):
        self.disaster()
        now = T0 + timedelta(hours=5)
        os.environ[L.ANCHOR_ENV] = str(self.anchor)
        ok, why = L.claim_at(TASK, TARGET, SHA, "try-4", 0, now, path=self.live)
        self.assertFalse(ok)
        self.assertIn("짧음", why)
        ok, why = L.check_at(TASK, TARGET, SHA, now, path=self.live, cost=0)  # 재난 복구 R2: 읽기 전용 확인도 막힘
        self.assertFalse(ok)
        self.assertIn("짧음", why)

    def test_anchor_cannot_move_back_or_be_recreated(self):
        backup, _ = self.disaster()
        os.environ[L.ANCHOR_ENV] = str(self.anchor)
        with self.assertRaises(L.LedgerError):
            L.anchor(txt(backup))
        with self.assertRaises(L.LedgerError):
            L.anchor(txt(backup), init_expect=(1, "x"))

    def test_documented_recovery_path(self):
        """DR_RUNBOOK 4절: 새 기준점 init → (복원 표시만 있으면 막힘) → restored → 옛 승인 무효 → 새 원문 승인은 통과."""
        backup, full = self.disaster()
        now = T0 + timedelta(hours=5)
        os.environ.pop(L.ANCHOR_ENV)
        self.anchor.unlink()  # 기준점도 잃음
        (self.w / "restore.json").write_text(json.dumps({"backup_created_at": iso(T0 + timedelta(hours=1)), "manifest_sha256": "f" * 64}))
        self.anchor = self.w / "a1" / "anchor2.json"
        self.init_anchor()
        ok, why = L.check_at(TASK, TARGET, SHA, now, path=self.live, cost=0)
        self.assertFalse(ok)
        self.assertIn("복원 줄 없음", why)
        with self.assertRaises(L.LedgerError):  # 원격(재난 전 전체 원장)이 더 길면 원격으로 먼저 맞추라고 거부
            L.restored(path=self.live, remote=full, at=iso(now))
        L.restored(path=self.live, remote=txt(self.live), at=iso(now))  # GitHub 를 통째로 잃어 백업이 곧 원격
        L.anchor(txt(self.live))
        ok, why = L.check_at(TASK, TARGET, SHA, now + timedelta(minutes=1), path=self.live, cost=0)
        self.assertFalse(ok, "복원 줄 앞 승인은 다시 못 씀")
        self.approve("cmsg_DRILLapprove002", "REQ-2", now + timedelta(minutes=2), 24)
        L.anchor(txt(self.live))
        ok, why = L.claim_at(TASK, TARGET, SHA, "try-5", 0, now + timedelta(minutes=3), path=self.live)
        self.assertTrue(ok, why)
        # 옛 원문 id 를 새 줄로 다시 적는 우회: 적는 건 되지만(기록은 덧붙이기만) 한 원문은 한 결정만이라 확인에서 막힘
        self.approve("cmsg_DRILLapprove001", "REQ-3", now + timedelta(minutes=4), 24)
        ok, why = L.check_at(TASK, TARGET, SHA, now + timedelta(minutes=5), path=self.live, cost=0)
        self.assertFalse(ok)
        self.assertIn("한 원문은 한 결정만", why)

    def test_tail_truncation_caught_by_anchor_not_by_chain(self):
        _, full = self.disaster()
        self.live.write_text(full, encoding="utf-8")  # 재난 전 정상 원장으로 돌려놓고 끝 줄 잘림만 본다
        os.environ[L.ANCHOR_ENV] = str(self.anchor)
        L.record(L.order_entry("t2", "cmsg_DRILLorder0002", "합성", at=iso(T0 + timedelta(hours=6))), self.live)
        L.anchor(txt(self.live))
        cut = self.w / "cut.jsonl"
        cut.write_text("\n".join(txt(self.live).splitlines()[:-1]) + "\n", encoding="utf-8")
        self.assertTrue(L.verify(cut)[0], "사슬 검사만으로는 끝 줄 잘림을 못 잡음(알려진 한계)")
        ok, why = L.check_at(TASK, TARGET, SHA, T0 + timedelta(hours=7), path=cut, cost=0)
        self.assertFalse(ok)
        self.assertIn("짧음", why)


def _have(cmd):
    return shutil.which(cmd) is not None


@unittest.skipUnless(_have("git") and _have("age") and _have("age-keygen"), "git·age 없음 — 백업 도구 시험 건너뜀")
class BackupRestoreTool(unittest.TestCase):
    TOOLS = HQ / "tools" / "dr"

    def run_tool(self, name, *args):
        return subprocess.run([sys.executable, "-I", str(self.TOOLS / name), *args], capture_output=True, text=True)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.w = Path(self.tmp.name)
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        self.env = env
        src = self.w / "src"
        src.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True, env=env)
        led = src / "synthetic-ledger.jsonl"
        for i in range(3):
            L.record(L.order_entry(f"t{i}", f"cmsg_TOOL{i:010d}", "합성", at=iso(T0 + timedelta(minutes=i))), led)
        (src / "README.md").write_text("합성\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(src), "add", "-A"], check=True, env=env)
        subprocess.run(["git", "-C", str(src), "commit", "-q", "-m", "합성"], check=True, env=env)
        self.cache = self.w / "mirrors"
        self.cache.mkdir()
        for name in ("ledger-repo", "other"):  # 캐시에 미리 둠 → --no-fetch (네트워크 없음)
            subprocess.run(["git", "clone", "-q", "--mirror", str(src), str(self.cache / f"{name}.git")], check=True, env=env)
        (self.w / "repos.txt").write_text("ledger-repo\nother\n", encoding="utf-8")
        key = self.w / "key.txt"
        r = subprocess.run(["age-keygen", "-o", str(key)], capture_output=True, text=True, check=True)
        self.pub = (r.stderr + r.stdout).split("ublic key:")[1].split()[0]
        self.key = key
        self.out = self.w / "out"
        b = self.run_tool("dr_backup.py", "--repos", str(self.w / "repos.txt"), "--cache", str(self.cache), "--out", str(self.out),
                          "--recipient", self.pub, "--no-fetch", "--owner", "owner-x", "--ledger-repo", "ledger-repo",
                          "--ledger-path", "synthetic-ledger.jsonl")
        self.assertEqual(b.returncode, 0, b.stderr)
        self.msha = json.loads(b.stdout)["manifest_sha256"]

    def tearDown(self):
        self.tmp.cleanup()

    def restore(self, src=None, msha=None, to="r"):
        return self.run_tool("dr_restore.py", "--in", str(src or self.out), "--identity", str(self.key), "--to", str(self.w / to),
                             "--manifest-sha", msha or self.msha)

    def test_roundtrip_and_ledger_head_in_manifest(self):
        man = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(man["ledger"]["lines"], 3)
        self.assertFalse(list(self.out.glob("*.bundle")), "평문 번들이 백업 폴더에 남으면 안 됨")
        r = self.restore()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        res = json.loads(r.stdout)
        self.assertTrue(res["ok"])
        self.assertEqual(res["ledger"]["restored_head_hash"], man["ledger"]["head_hash"])
        self.assertTrue(res["published"])
        marker = json.loads((self.w / "r" / "restore.json").read_text(encoding="utf-8"))
        self.assertEqual(marker["manifest_sha256"], self.msha)

    def test_corruption_truncation_and_manifest_swap_publish_nothing(self):
        """GPT 12-15 #312 HOLD: 실패한 복원은 최종 경로에 아무것도(저장소·restore.json·임시 폴더) 남기지 않는다. 한 곳만 깨져도 전부 게시 안 함."""
        enc = self.out / "other.bundle.age"
        raw = enc.read_bytes()
        enc.write_bytes(raw[:len(raw) // 2] + bytes([raw[len(raw) // 2] ^ 1]) + raw[len(raw) // 2 + 1:])
        r = self.restore(to="r1")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.w / "r1").exists(), "한 저장소가 깨지면 멀쩡한 저장소도 게시하지 않음")
        enc.write_bytes(raw[:-100])
        self.assertNotEqual(self.restore(to="r2").returncode, 0)
        self.assertFalse((self.w / "r2").exists())
        enc.write_bytes(raw)
        man = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        man["created_at"] = "2020-01-01T00:00:00Z"
        (self.out / "manifest.json").write_text(json.dumps(man, indent=1, sort_keys=True), encoding="utf-8")
        r = self.restore(to="r3")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("manifest sha256 불일치", r.stdout)
        self.assertFalse((self.w / "r3").exists())
        self.assertEqual([p.name for p in self.w.iterdir() if "stage" in p.name], [], "임시 폴더가 남지 않음")

    def test_refs_mismatch_after_clone_publishes_nothing(self):
        man = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        man["repos"]["other"]["refs"]["refs/heads/ghost"] = "0" * 40  # 목록과 실제 참조가 다름 → 복원 뒤 대조에서 걸림
        # 바뀐 manifest 의 sha 를 새로 계산해 그대로 넘긴다 (manifest 자체는 믿는 상황에서 내용 불일치만 본다)
        import hashlib
        data = json.dumps(man, indent=1, sort_keys=True)
        (self.out / "manifest.json").write_text(data, encoding="utf-8")
        sha = hashlib.sha256(data.encode("utf-8")).hexdigest()
        r = self.restore(msha=sha, to="r4")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.w / "r4").exists())

    def test_empty_or_unknown_selection_is_refused_without_marker(self):
        r = self.run_tool("dr_restore.py", "--in", str(self.out), "--identity", str(self.key), "--to", str(self.w / "e1"),
                          "--manifest-sha", self.msha, "--only", "no-such-repo")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.w / "e1").exists(), "빈 선택·모르는 이름은 성공 표식을 만들지 않음")

    def test_blank_explicit_selection_is_refused_not_turned_into_full_restore(self):
        for i, only in enumerate(("", ",", " , ,")):
            r = self.run_tool("dr_restore.py", "--in", str(self.out), "--identity", str(self.key), "--to", str(self.w / f"b{i}"),
                              "--manifest-sha", self.msha, "--only", only)
            self.assertNotEqual(r.returncode, 0, repr(only))
            self.assertFalse((self.w / f"b{i}").exists(), repr(only))

    def test_nonempty_destination_is_not_overwritten(self):
        dest = self.w / "busy"
        dest.mkdir()
        (dest / "keep.txt").write_text("x", encoding="utf-8")
        r = self.restore(to="busy")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual([p.name for p in dest.iterdir()], ["keep.txt"])

    def test_success_publishes_once_with_marker(self):
        r = self.restore(to="ok1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(p.name for p in (self.w / "ok1").iterdir()), ["ledger-repo.git", "other.git", "restore.json"])
        self.assertEqual([p.name for p in self.w.iterdir() if "stage" in p.name], [])


if __name__ == "__main__":
    unittest.main()
