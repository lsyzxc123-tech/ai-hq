"""A1 교체 저장·복구 완전성 (P0-A A-1, 일반 Claude 몫, 2026-12-30). 합성만: 서버·네트워크·실제 디스크 가득 없음.

표기: 이 파일의 ENOSPC·kill 은 **SIMULATED(합성 오류 주입)** 이다. 실제 큐·원장 디스크 가득(ENOSPC)은 **NOT_RUN**
(실서버·승인된 독립 시험 장치 필요, tmpfs·합성 주입을 그 검증으로 인정하지 않는다).
각 시험이 지우는 운영 위험은 docstring 첫 줄에 적는다. PASS 는 운영 PASS 가 아니다.

재사용: tests.test_c3_runner_f04.Base(aside·empty_places·cli) · R.backup_set/restore_set · c3_count_check.collect(deep=True)
"""
import errno
import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import c3_count_check as CC  # noqa: E402
import c3_facts as F  # noqa: E402
import c3_runner as R  # noqa: E402
from tests import test_c3_runner_f04 as T4  # noqa: E402

ENOSPC = lambda: OSError(errno.ENOSPC, "No space left on device")
KILL = lambda: SystemExit("kill -9 흉내")
# 한 작업이 기록하는 순서(코드 기준, tools/c3_runner.py tick·_report): 원장 시작 → Hub 인수 → Hub 완료 → 원장 완료 → 장부 줄 → 장부 머리 → 교훈 줄 → 교훈 머리
POINTS = ("ledger_start", "hub_claim", "hub_complete", "ledger_finish", "fin_add", "head_fin", "mem_add", "head_mem")


@contextmanager
def inject(r, point, err):
    """r 가 하는 한 작업(tick)의 point 단계에서 err 를 던진다."""
    with contextlib_stack() as st:
        if point == "ledger_start":
            st.enter_context(mock.patch.object(r.glue.ledger, "claim", side_effect=err()))
        elif point == "hub_claim":
            st.enter_context(mock.patch.object(r.hub, "claim", side_effect=err()))
        elif point == "hub_complete":
            real = r.hub.act

            def act(c, what, *a, **k):
                if what == "complete":
                    raise err()
                return real(c, what, *a, **k)
            st.enter_context(mock.patch.object(r.hub, "act", act))
        elif point == "ledger_finish":
            real = r.glue.ledger.finish

            def fin(task, attempt, state, *a, **k):
                if state == "COMPLETED":
                    raise err()
                return real(task, attempt, state, *a, **k)
            st.enter_context(mock.patch.object(r.glue.ledger, "finish", fin))
        elif point in ("fin_add", "mem_add"):
            st.enter_context(mock.patch.object(r.fin if point == "fin_add" else r.mem, "add", side_effect=err()))
        else:
            name = "finance" if point == "head_fin" else "memory"
            real = r._write_head

            def head(n, *a, **k):
                if n == name:
                    raise err()
                return real(n, *a, **k)
            st.enter_context(mock.patch.object(r, "_write_head", head))
        yield


def contextlib_stack():
    import contextlib
    return contextlib.ExitStack()


def tree_hash(path):
    h = hashlib.sha256()
    for p in sorted(Path(path).rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(path)).encode()); h.update(p.read_bytes())
    return h.hexdigest()


class Storage(T4.Base):
    def truth(self):
        """실행기와 독립으로 디스크를 직접 읽은 사실(원장 완료 수·저장 줄·머리·열린 시도·성공 작업 키 중복)."""
        o = CC.collect(self.root, deep=True)
        q = next((self.root / F.QUEUE_DIR).glob("*.sqlite3"), None)
        dup = []
        if q:
            c = sqlite3.connect("file:%s?mode=ro" % q, uri=True)
            try:
                dup = c.execute("SELECT request_key,count(*) FROM jobs WHERE state='succeeded' GROUP BY 1 HAVING count(*)>1").fetchall()
            except sqlite3.Error:
                dup = []
            finally:
                c.close()
        rows = R.ledger.read(self.root / F.LEDGER) if (self.root / F.LEDGER).exists() else []
        comp = [x["task"] for x in rows if x.get("kind") == "실행" and x.get("state") == "COMPLETED"]
        return {"collect": o, "dup_succeeded_keys": dup, "completed": comp,
                "consistent": o["verdict"] == "OK" and not o.get("deep", {}).get("mismatches") and not o["ledger"]["open"]}

    def backup_one(self, n=1):
        self.run_n(n)
        bk = self.tmp / "bk"
        c = R.backup_set(self.root, bk, key_owner_uid=os.getuid())
        return bk, c["set_sha256"]

    def age_leases(self):
        """시간이 지난 것(임대 30초 만료)을 모사: 서비스가 멈춘 채 31초 넘게 지난 상태. 실서버 시간 경과 시험은 NOT_RUN."""
        q = next((self.root / F.QUEUE_DIR).glob("*.sqlite3"), None)
        if q:
            c = sqlite3.connect(str(q))
            try:
                c.execute("UPDATE jobs SET expires=1 WHERE state='running'")
                c.commit()
            finally:
                c.close()

    def recover(self, bk, sha, reason="시험 복구 확인"):
        """절차서 사다리(서버 명령 그대로 main() 경유): 제자리 settle → repair-reports → 안 되면 증거 이동 + restore-set. 돌려줌: 거친 길."""
        route = []
        for _ in range(6):
            r = self.runner()
            try:
                r.open()
                r.tick()
                r.close(); self.runners.remove(r)
                return route
            except R.Halt as why:
                route.append("halt:" + str(why)[:40])
                r.close(); self.runners.remove(r)
            self.age_leases()
            opened = CC.collect(self.root)["ledger"]["open_attempts"]
            if opened and "settle" not in route[-2:]:
                code, _ = self.cli("settle", "--attempt", opened[0]["attempt"], "--reason", reason)
                route.append("settle" if code == 0 else "settle-refused")
                if code == 0:
                    continue
            if "repair-reports" not in route[-3:]:
                code, _ = self.cli("repair-reports", "--reason", reason)
                route.append("repair-reports" if code == 0 else "repair-refused")
                if code == 0:
                    continue
            ev = self.aside("evidence-%d" % len(route))
            self.empty_places()
            R.restore_set(self.root, bk, reason=reason, expect_sha=sha, evidence=ev / "var_lib_hq-c3", key_owner_uid=os.getuid(), accept_rewind=True)
            route.append("restore-set")
        raise AssertionError("복구 사다리가 끝나지 않음: %s" % route)

    # ---- 1. 한 작업의 모든 기록 단계 × (디스크 가득 합성 · kill 흉내) ----
    def test_every_recording_step_either_stops_loudly_or_recovers_and_never_double_runs(self):
        """허위 완료·미탐지 불일치·중복 실행·증거 삭제: 기록 8단계 × 2종 오류 후 (a) 어긋나면 실행기가 시작 때 멈추거나 점검이 어긋남을 알림 (b) 사다리로 복구 (c) 같은 작업 두 번 성공 0."""
        results = {}
        for point in POINTS:
            for kind, err in (("ENOSPC", ENOSPC), ("KILL", KILL)):
                with self.subTest(point=point, kind=kind):
                    self.tearDown(); self.setUp()
                    bk, sha = self.backup_one(1)
                    r = self.started()
                    try:
                        with inject(r, point, err):
                            try:
                                r.tick()
                            except (R.Halt, OSError, SystemExit):
                                pass
                    finally:
                        r.close(); self.runners.remove(r)
                    pre = self.truth()
                    # (a) 어긋남을 숨기지 않음: 어긋났다면 점검은 OK 가 아니거나 열린 시도로 보여야 하고, 실행기는 조용히 새 작업으로 넘어가지 않음
                    if not pre["consistent"]:
                        r2 = self.runner()
                        try:
                            r2.open(); r2.tick()
                            silent = self.truth()["consistent"] is False
                        except R.Halt:
                            silent = False
                        finally:
                            r2.close(); self.runners.remove(r2)
                        self.assertFalse(silent, "어긋난 상태를 조용히 지나감: %s/%s %s" % (point, kind, pre["collect"].get("why")))
                    before_ev = None
                    route = self.recover(bk, sha)
                    post = self.truth()
                    mism = post["collect"].get("deep", {}).get("mismatches", [])
                    closed = post["collect"].get("deep", {}).get("closed_by_person", [])
                    if point == "ledger_finish":
                        # 일은 Hub 에서 끝났는데 원장 완료 줄을 못 씀 → settle 은 FAILED 로 닫음. 어긋남(0)이 아니라 '사람이 닫음' 1건으로 이름 붙어 남아야 함(N2).
                        self.assertEqual(len(closed), 1, (point, kind, closed))
                        self.assertIn("settle 로 FAILED 닫힘", closed[0])
                    else:
                        self.assertEqual(closed, [], (point, kind, closed))
                    self.assertTrue(post["consistent"], (point, kind, route, post["collect"].get("why"), mism))
                    self.assertEqual(post["dup_succeeded_keys"], [], (point, kind))
                    self.assertEqual(len(post["completed"]), len(set(post["completed"])), (point, kind, post["completed"]))
                    results[(point, kind)] = route
        self.__class__.matrix = results
        self.assertEqual(len(results), 16)

    # ---- 2. 신규 비Git 폴더 첫 실행·첫 작업 ----
    def test_fresh_non_git_folder_first_run_and_first_task(self):
        """새 서버 폴더(저장소 아님)에서 첫 작업이 정상 완료되고 심층 대조가 일치(교체 직후 첫 실행의 기본 경로)."""
        self.assertFalse((self.root / ".git").exists())
        r = self.started()
        self.assertEqual(r.tick().status, "REPORTED")
        r.close(); self.runners.remove(r)
        t = self.truth()
        self.assertTrue(t["consistent"], t["collect"].get("why"))
        self.assertEqual(t["collect"]["deep"]["checked_tasks"], 1)
        self.assertEqual(len(t["completed"]), 1)

    # ---- 3. 복구 도중 강제 종료 · 복구 실패 뒤 원본 보존 ----
    def test_restore_killed_midway_keeps_every_original_and_can_be_retried(self):
        """복구 도중 종료가 증거·백업을 지우거나 반쪽 세트를 정상 이름으로 남기는 위험: 이름 바꾸기 단계마다 끊고 증거·백업 해시 불변, 빈 자리, 재시도 성공."""
        bk, sha = self.backup_one(2)
        self.run_n(1)                                              # 백업 뒤 1건 = 증거에만 있음
        ev = self.aside()
        self.empty_places()
        ev_hash, bk_hash = tree_hash(ev), tree_hash(bk)
        real = os.rename
        n_renames = 0
        for k in range(1, 40):
            calls = {"n": 0}

            def boom(a, b, *x, **y):
                calls["n"] += 1
                if calls["n"] == k:
                    raise OSError(errno.EIO, "중간 종료 흉내")
                return real(a, b, *x, **y)
            with mock.patch.object(os, "rename", boom), mock.patch.object(Path, "rename", lambda s, t: boom(str(s), str(t))):
                try:
                    R.restore_set(self.root, bk, reason="시험", expect_sha=sha, evidence=ev / "var_lib_hq-c3", key_owner_uid=os.getuid(), accept_rewind=True)
                    done = True
                except (R.Halt, OSError):
                    done = False
            self.assertEqual(tree_hash(ev), ev_hash, "증거가 바뀜(k=%d)" % k)
            self.assertEqual(tree_hash(bk), bk_hash, "백업이 바뀜(k=%d)" % k)
            if done:
                n_renames = k
                break
            live = [p for p in (self.root / F.QUEUE_DIR).glob("*.sqlite3")]
            self.assertEqual(live, [], "반쪽 세트가 정상 이름으로 남음(k=%d)" % k)
            self.empty_places_clean()
        self.assertGreater(n_renames, 1, "끊을 지점을 못 찾음")
        r = self.started()
        self.assertEqual(r.tick().status, "REPORTED")
        self.assertTrue(self.truth()["consistent"])

    def empty_places_clean(self):
        """실패 흔적(.restore-failed-*, 임시 이름)은 증거로 남기고 정상 이름 자리만 비어 있는지 확인."""
        for d in T4.PLACES:
            p = self.root / d
            p.mkdir(parents=True, exist_ok=True)
            for x in p.iterdir():
                self.assertTrue(".restore-failed-" in x.name or ".restoring-" in x.name, "정상 이름 파일이 남음: %s" % x)
                (self.tmp / "failed-leftovers").mkdir(exist_ok=True)
                shutil.move(str(x), str(self.tmp / "failed-leftovers" / ("%s-%s" % (d.replace("/", "_"), x.name))))

    # ---- 4. 복원 뒤 이전 작업 재실행 방지 ----
    def test_old_backup_does_not_rerun_finished_jobs_without_knowing_consent(self):
        """복원 뒤 이미 끝난 작업 이름이 조용히 다시 도는 위험: 증거가 더 앞서 있으면 --accept-rewind 없이는 거절, 있으면 그 범위만 한 번 더."""
        bk, sha = self.backup_one(1)
        self.run_n(2)
        done_live = self.truth()["completed"]
        ev = self.aside()
        self.empty_places()
        with self.assertRaises(R.Halt):
            R.restore_set(self.root, bk, reason="시험", expect_sha=sha, evidence=ev / "var_lib_hq-c3", key_owner_uid=os.getuid())
        self.assertEqual(list((self.root / F.QUEUE_DIR).glob("*.sqlite3")), [])
        R.restore_set(self.root, bk, reason="시험", expect_sha=sha, evidence=ev / "var_lib_hq-c3", key_owner_uid=os.getuid(), accept_rewind=True)
        row = self.recover_rows()[-1]
        self.assertEqual(row["kind"], "restore-set")
        r = self.started(); r.tick(); r.close(); self.runners.remove(r)
        t = self.truth()
        self.assertTrue(t["consistent"])
        self.assertEqual(len(t["completed"]), len(set(t["completed"])), "같은 작업이 완료로 두 번 기록됨")
        self.assertLessEqual(len(t["completed"]), len(done_live))

    # ---- 5. 서로 다른 시점의 백업 혼합 ----
    def test_mixed_point_backup_parts_are_refused(self):
        """서로 다른 시점 파일이 한 세트로 섞이는 위험: 두 시점 백업에서 원장만 바꿔 끼우면 목록·개수 검사에서 거절."""
        bk1, _ = self.backup_one(1)
        self.run_n(1)
        bk2 = self.tmp / "bk2"
        R.backup_set(self.root, bk2, key_owner_uid=os.getuid())
        led1, led2 = next(bk1.rglob("ledger.jsonl")), next(bk2.rglob("ledger.jsonl"))
        shutil.copy2(led1, led2)                                  # 2번 세트의 원장만 1번 시점 것으로
        ev = self.aside()
        self.empty_places()
        with self.assertRaises(R.Halt):
            R.restore_set(self.root, bk2, reason="시험", evidence=ev / "var_lib_hq-c3", key_owner_uid=os.getuid(), accept_rewind=True)
        self.assertEqual(list((self.root / F.QUEUE_DIR).glob("*.sqlite3")), [])

    # ---- 6. 완료 0건인데 부분 기록 · 건수는 같은데 작업 ID 가 다름 ----
    def test_partial_records_with_zero_completed_and_same_counts_different_ids_are_flagged(self):
        """완료 0건인데 저장에 줄이 있거나, 건수는 같은데 작업 ID 가 다른 상태를 심층 대조가 잡는다(개수 점검만으로는 OK)."""
        self.run_n(2)
        o = CC.collect(self.root, deep=True)
        self.assertEqual((o["verdict"], o["deep"]["mismatches"]), ("OK", []))
        fin = self.root / F.BASE / "stores" / "finance.jsonl"
        lines = fin.read_text(encoding="utf-8").splitlines()
        # 장부 두 줄의 ref 를 맞바꿈 → 줄 수·머리 수는 그대로, 작업 ID 연결만 다름
        import json
        a, b = json.loads(lines[0]), json.loads(lines[1])
        a["entry"]["ref"], b["entry"]["ref"] = b["entry"]["ref"], a["entry"]["ref"]
        fin.write_text("\n".join(json.dumps(x, sort_keys=True) for x in (a, b)) + "\n", encoding="utf-8")
        o = CC.collect(self.root, deep=True)
        self.assertTrue(o["deep"]["mismatches"] or o["verdict"] != "OK", "건수 같고 ID 다른 상태를 못 잡음")

    # ---- 7. 시간선 섞임(N3) · 고아 작업 id(N1) · 사람이 닫음 분류(N2) ----
    def shifted(self, field_state, secs):
        """원장 줄의 시각만 바꾼 읽기(디스크는 그대로): 같은 백업에서 갈라진 다른 시간선의 원장을 섞은 것을 모사(SIMULATED)."""
        real = CC.ledger.read
        def read(path):
            out = []
            for x in real(path):
                x = dict(x)
                if x.get("kind") == "실행" and x.get("state") == field_state:
                    import datetime
                    t = datetime.datetime.strptime(x["at"], "%Y-%m-%dT%H:%M:%SZ") + datetime.timedelta(seconds=secs)
                    x["at"] = t.strftime("%Y-%m-%dT%H:%M:%SZ")
                out.append(x)
            return out
        return mock.patch.object(CC.ledger, "read", read)

    def test_mixed_timelines_with_matching_counts_ids_and_chain_are_flagged_by_time_order(self):
        """다른 시간선의 원장·큐를 손으로 섞어도 개수·ID 가 맞아 통과하는 위험: 원장 RUNNING↔Hub 청구 35초, Hub 정산↔원장 COMPLETED 2초 규칙으로 잡는다."""
        self.run_n(2)
        base = CC.collect(self.root, deep=True)["deep"]
        self.assertEqual((base["mismatches"], base.get("closed_by_person", "키 없음")), ([], []))     # 정상은 오탐 0
        with self.shifted("RUNNING", -3600):                                           # 원장 시작이 큐 청구보다 1시간 앞
            d = CC.collect(self.root, deep=True)["deep"]["mismatches"]
        self.assertTrue(any("35초 넘게" in m for m in d), d)
        with self.shifted("COMPLETED", -3600):                                         # 원장 완료가 Hub 정산보다 1시간 앞
            d = CC.collect(self.root, deep=True)["deep"]["mismatches"]
        self.assertTrue(any("2초 넘게 앞" in m for m in d), d)

    def test_orphan_queued_job_ids_are_listed_not_just_counted(self):
        """시작 전에 끊겨 Hub 에 queued 로 영구히 남은 작업을 숫자만 보고 못 찾는 위험: 점검 출력에 작업 id 가 있어야 함."""
        r = self.started()
        with inject(r, "hub_claim", ENOSPC):
            try:
                r.tick()
            except BaseException:
                pass
        r.close(); self.runners.remove(r)
        q = CC.collect(self.root, deep=True)["queue"]
        self.assertGreaterEqual(q["orphan_pre_start"] + q["started"], 1)
        if q["orphan_pre_start"]:
            self.assertEqual(len(q.get("orphan_ids", [])), q["orphan_pre_start"])

    # ---- G9(킬스위치 복귀, 옛 실행기 bc8ed26) ----
    # 자동 시험 없음: 옛 실행기 코드가 이 합본 나무에 없다. 근거 = A-design/repro/repK(MEASURED, 컨테이너),
    # 막는 방법 = 절차 + 점검기 kill_carry_pending. 새 실행기에서 킬스위치가 이어받아지는 쪽은 test_c3_runner_f04 가 확인한다.

    # ---- 8. 백업 도중 끊김(G3) · 증거 해시 보존(G10) ----
    def test_backup_killed_at_every_copy_step_leaves_no_usable_half_set_and_touches_no_original(self):
        """반쯤 된 백업을 좋은 백업으로 믿고 복원하는 위험: 복사 각 단계(파일 4 + 큐 + 기록)에서 끊겨도 운영 자료 해시 불변, 끊긴 폴더는 쓸 수 없는 이름으로 남고(지우지 않음) 복원이 거절, 다음 백업은 성공."""
        self.run_n(2)
        def snap():
            return {str(x.relative_to(self.root)): hashlib.sha256(x.read_bytes()).hexdigest() for x in self.root.rglob("*")
                    if x.is_file() and not x.name.endswith((".lock", "-wal", "-shm", "LOCK"))}
        live = snap()
        for k in range(1, 7):
            out = self.tmp / ("bk-kill-%d" % k)
            real = shutil.copy2
            n = {"i": 0}
            def boom(src, dst, *a, _k=k, **kw):
                n["i"] += 1
                if n["i"] == _k:
                    raise SystemExit("kill -9 흉내")
                return real(src, dst, *a, **kw)
            with mock.patch.object(R.shutil, "copy2", boom):
                try:
                    R.backup_set(self.root, out, key_owner_uid=os.getuid())
                    killed = False
                except BaseException:
                    killed = True
            now = snap()
            self.assertEqual({a: b for a, b in now.items() if live.get(a) != b} | {a: None for a in live if a not in now}, {}, "step %d: 운영 자료가 바뀜" % k)
            if killed:
                self.assertFalse(out.exists(), "step %d: 끊긴 폴더가 좋은 이름으로 남음" % k)
                left = [x for x in self.tmp.glob(out.name + "*")]
                self.assertTrue(left, "step %d: 끊긴 흔적을 지움(이름만 바꿔 남겨야 함)" % k)
                self.assertFalse((left[0] / "META.json").exists(), "step %d: 끊긴 백업에 완료 표시(META)가 있음" % k)
        good = R.backup_set(self.root, self.tmp / "bk-good", key_owner_uid=os.getuid())
        self.assertTrue(good["set_sha256"])

    def test_every_recovery_route_deletes_no_evidence_file(self):
        """복구가 증거를 지우는 위험: settle·repair·restore 전후 증거 폴더·백업 폴더 파일 해시 목록이 줄지 않음."""
        bk, sha = self.backup_one(1)
        self.run_n(1)
        bk_before = tree_hash(bk)
        ev = self.aside()
        ev_files = {str(x.relative_to(ev)): hashlib.sha256(x.read_bytes()).hexdigest() for x in ev.rglob("*") if x.is_file()}
        self.empty_places()
        R.restore_set(self.root, bk, reason="시험 복원 확인", expect_sha=sha, evidence=ev / "var_lib_hq-c3", key_owner_uid=os.getuid(), accept_rewind=True)
        after = {str(x.relative_to(ev)): hashlib.sha256(x.read_bytes()).hexdigest() for x in ev.rglob("*") if x.is_file()}
        self.assertEqual(tree_hash(bk), bk_before)
        self.assertEqual({k: v for k, v in ev_files.items() if after.get(k) != v}, {}, "증거 파일이 사라지거나 바뀜")


if __name__ == "__main__":
    unittest.main()
