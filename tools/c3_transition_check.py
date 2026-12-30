"""C3 실행기 교체 전·후 **읽기 전용** 점검 v3 (Claude, 2026-12-30, P0-A A-3. 설계: project-files p0-1230/A-design/A-3_교체전후_증거대조_설계.md).

구버전 실행기의 정상 증거(E4CHK 결과·서명·원장 건수)가 신규 실행기의 승인 근거로 잘못 쓰이는 것을 막는다.
운영 승인 권한이 없다(operational_authorization 은 항상 false). 공식 관문(dashboard/gates.py·registry/stages.json)을 대체하지 않는다.
증거 폴더 사본만 읽는다(서버·네트워크·비밀값 없음, 살아 있는 운영 폴더를 직접 읽지 않음). 원본에 쓰기 0.
원칙: 비교에 쓰는 칸이 없으면 `missing:<칸>`, UTC 로 못 읽으면 UNKNOWN. 못 읽은 값을 0 으로 바꿔 비교하지 않는다.

사용:
  python tools/c3_transition_check.py --preflight  --evidence-dir <폴더> --expected-runner <40자리 커밋> [--repo <ai-hq>] --json
  python tools/c3_transition_check.py --postflight --evidence-dir <폴더> --expected-runner <40자리 커밋> [--repo <ai-hq>] --json
  python tools/c3_transition_check.py collect --stage old|staged|new --out <증거 폴더> [--root /] [--code-dir /opt/hq/ai-hq] [--expected-runner <40hex>]
종료 코드: 0 = 요청한 쪽의 다음 단계 조건 충족(preflight: STOP_CONFIRMED / postflight: E4_READY·SIGNED) / 1 = 막힘·아직 부족 / 2 = UNKNOWN

수집(collect, 읽기 전용 — 서버에서 돌리는 것은 대표 승인 대상): 증거 폴더에만 쓰고 이미 있으면 거절. 외부 명령은 `TZ=UTC systemctl show`·
`pgrep -af`·`git rev-parse/status` 뿐. 순서: ① 옛 실행기 정지 뒤 `collect --stage old`(정지 시각·pgrep·코드 목록·개수 점검·정지 상태·승인 줄)
② 준비 폴더에서 `--stage staged` ③ `c3_runner.py backup-set --out <증거>/boundary` ④ 새 실행기 작업 3건 이상 뒤 `backup-set --out <증거>/post`
⑤ 그 뒤에 `--stage new --expected-runner <커밋>`(유닛 상태 수집 시각이 뒤 세트보다 늦어야 함·index.json) ⑥ E4CHK 사실·결과 5종을 e4/ 에 넣음.

수집이 중간에 실패하면 이미 쓴 파일 때문에 재실행이 '이미 있음'으로 거절된다(증거 삭제 금지) → **새 폴더 이름으로 다시** 받는다.

증거 폴더 (설계 7절):
  index.json            {"epoch": <경계 세트 B 의 set_sha256>, "expected_runner": <40hex>}
  old/unit.show  old/pgrep.txt  old/code.sha256  old/count_deep.json  old/stop_state.json
  staged/code.sha256    준비 폴더 코드 목록
  boundary/             교체 직전 backup-set 폴더 그대로 (B)
  new/unit.show  new/code.sha256  new/heads.ls
  post/                 새 실행기 작업 뒤 backup-set 폴더 (P)
  approval/shadow.json  그림자 승인 줄 사본 (공개 서명 줄)
  e4/*.json (5종 + facts.json)  signed.jsonl
code.sha256 줄 모양: `# DIR <절대경로>` · `# HEAD <40hex>` · `# STATUS clean|dirty` · `<sha256>  <경로>  <수정시각 epoch초>` (CODE_FILES + hq_core 전체)
unit.show: `TZ=UTC systemctl show` 의 Key=Value (ActiveState·SubState·MainPID·User·ExecStart·DropInPaths·Active/InactiveEnterTimestamp 필수)
  + 마지막 줄 `# COLLECTED <UTC 시각>`(new 는 뒤 세트 P 보다 늦어야 함). 이 형식은 서버 실제 출력으로 확인한 것이 아님(NOT_RUN).
E4 결과: 지문 = registry/stages.json 등록 환경 지문, 결과 안 `(사실 <facts.json sha256 앞 16자>)` 인용. 사실을 인용하지 않는 종류는
  시각으로 못 묶는 한계가 있어 출력 e4_evidence.binding_note 에 항상 표기한다.

한계: 서버 시계·수집 출력의 진위는 증명하지 못한다(대표 서명 attest 가 보증). 원장 `at` 은 초 단위라 B 생성·T0·첫 작업이 같은 초면
'B.created_at <= T0 <= 첫 작업 at' 로 본다(엄격한 < 는 아님).
"""
import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "dashboard"), str(ROOT / "tools"), str(ROOT)]

import c3_count_check  # noqa: E402
import c3_facts  # noqa: E402,F401
import c3_runner  # noqa: E402
import ledger  # noqa: E402

SHA40 = re.compile(r"[0-9a-f]{40}")
KINDS = ("sidefx", "single", "sign", "store", "migrate")      # prototype/c3_sign/e4_sign.py E4 와 같은 5종
ENV = "c2-oci-osaka"
MIN_NEW_JOBS = 3
OLD_SEQS = range(15, 20)                                       # 서명 번호 15~19 재사용 금지
CODE_FILES = ("tools/c3_runner.py", "tools/c3_facts.py", "tools/c3_count_check.py", "tools/c2_host.py", "dashboard/gates.py", "dashboard/ledger.py",
              "registry/c3_shadow.json", "deploy/a1/hq-c3-runner.service")
FIELDS = ("phase", "runner_commit", "expected_runner_commit", "runner_match", "completed_unique_jobs", "open_attempts",
          "duplicate_attempts", "deep_reconciliation", "e4_evidence", "signature_verified", "blocking_reasons", "next_action",
          "operational_authorization")


# ---------- 작은 읽기 도구 ----------
def _json(path):
    try:
        v = json.loads(Path(path).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def _kv(path):
    out = {}
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            k, sep, v = line.partition("=")
            if sep:
                out[k.strip()] = v.strip()
    except OSError:
        return None
    return out


def _ts(s):
    """UTC 표기만 받는다: systemd 'Wed 2026-12-30 10:00:00 UTC' 또는 ISO '2026-12-30T10:00:00Z' → epoch 초. 그 밖(KST 등)·못 읽음은 None.
    수집 줄은 `TZ=UTC systemctl show …` 로 만들 것."""
    s = (s or "").strip()
    m = re.fullmatch(r"(?:\w{3} )?(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d):(\d\d)(?: UTC|Z)", s)
    if not m:
        return None
    return int(datetime.datetime(*map(int, m.groups()), tzinfo=datetime.timezone.utc).timestamp())


def _is_date(v):
    """YYYY-MM-DD 모양의 실제 날짜 문자열만(글자 비교로 'None' 같은 값이 통과하지 않게)."""
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", v):
        return False
    try:
        datetime.date.fromisoformat(v)
    except ValueError:
        return False
    return True


def _pos_int(v):
    return isinstance(v, str) and v.isdigit() and int(v) > 0


def _need_ts(kv, key, why, unknown, label):
    """비교에 쓰는 시각 칸: 없으면 missing:<label>, UTC 로 못 읽으면 UNKNOWN(timestamp_not_utc). 못 읽은 값을 0 으로 바꿔 비교하지 않는다."""
    raw = (kv or {}).get(key)
    if not raw:
        why.append("missing:%s" % label)
        return None
    t = _ts(raw)
    if t is None:
        why.append("timestamp_not_utc")
        unknown.append("%s 표기가 UTC 가 아니거나 읽을 수 없음" % label)
    return t


def _collected(path):
    """unit.show 안의 `# COLLECTED <UTC 시각>` 줄(수집 시각). 여러 줄이면 가장 이른 것. 없거나 못 읽으면 None."""
    try:
        ts = [_ts(l[len("# COLLECTED "):]) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.startswith("# COLLECTED ")]
    except OSError:
        return None
    return min(ts) if ts and all(t is not None for t in ts) else None


def classify_unit(show, prev_restarts=None, stop_recorded=False):
    """`systemctl show` 여러 칸으로 유닛 상태 분류 (A-2 설계 3절). Result 하나로 HALT·RESTART_LIMIT 를 가르지 않는다.
    show = {키: 값(문자열)}. 칸이 빠지면 UNKNOWN(DOWN 으로 올려 적지 않음). 읽기 전용 분류일 뿐 허가가 아니다."""
    if not show or any(k not in show for k in ("ActiveState", "SubState", "MainPID")):
        return "UNKNOWN"
    es = show.get("ExecStart")
    if es is not None and "c3_runner" not in es:
        return "NOT_RUNNER"
    st, sub, pid = show["ActiveState"], show["SubState"], show["MainPID"]
    code, res = show.get("ExecMainStatus"), show.get("Result")
    nr = show.get("NRestarts")
    try:
        pid_n = int(pid)
        nr_n = int(nr) if nr not in (None, "") else None
    except ValueError:
        return "UNKNOWN"
    if st == "active" and sub == "running":
        if pid_n <= 0:
            return "UNKNOWN"
        if prev_restarts is not None and nr_n is not None and nr_n > prev_restarts:
            return "RESTARTED"
        return "RUNNING"
    if st == "activating" and sub == "auto-restart":
        return "RESTART_SCHEDULED"
    if st == "failed":
        if code is None:
            return "UNKNOWN"
        if code == "3":
            return "HALT"
        if res in ("exit-code", "start-limit-hit", "signal"):
            return "RESTART_LIMIT"
        return "UNKNOWN"
    if st == "inactive" and sub == "dead" and code == "0":
        return "STOPPED_CLEAN" if stop_recorded else "STOPPED_UNEXPECTED"
    return "UNKNOWN"


def _code(path):
    """code.sha256 → {head, status, files{path:(sha,mtime)}} 또는 None."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    out = {"head": None, "status": None, "dir": None, "files": {}}
    for line in text.splitlines():
        if line.startswith("# DIR "):
            out["dir"] = line[6:].strip()
        elif line.startswith("# HEAD "):
            out["head"] = line[7:].strip()
        elif line.startswith("# STATUS "):
            out["status"] = line[9:].strip()
        elif line.strip() and not line.startswith("#"):
            p = line.split()
            if len(p) >= 2:
                out["files"][p[1]] = (p[0], int(p[2]) if len(p) > 2 and p[2].isdigit() else None)
    return out


def norm_sha(raw):
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def expected_hashes(repo, expected):
    """expected 커밋의 코드 파일 해시 {경로: sha}. 커밋이 저장소에 없으면 None(UNKNOWN)."""
    def git(*a):
        return subprocess.run(["git", "-C", str(repo)] + list(a), capture_output=True, timeout=60)
    try:
        if git("cat-file", "-e", expected + "^{commit}").returncode != 0:
            return None
        paths = list(CODE_FILES) + git("ls-tree", "-r", "--name-only", expected, "hq_core").stdout.decode().split()
        out = {}
        for p in paths:
            r = git("show", "%s:%s" % (expected, p))
            out[p] = norm_sha(r.stdout) if r.returncode == 0 else None
        return out
    except (OSError, subprocess.SubprocessError):
        return None


def registered_fingerprint(repo, env=ENV):
    try:
        v = json.loads((Path(repo) / "registry" / "stages.json").read_text(encoding="utf-8"))
        return v["environments"][env]["fingerprint"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def policy_interval(repo):
    try:
        return int(json.loads((Path(repo) / "registry" / "c3_shadow.json").read_text(encoding="utf-8"))["interval_s"])
    except (OSError, ValueError, KeyError, TypeError):
        return 900


def _snapshot(*dirs):
    out = []
    for d in dirs:
        d = Path(d)
        if d.exists():
            for p in sorted(d.rglob("*")):
                if p.is_file():
                    st = p.stat()
                    h = hashlib.sha256(p.read_bytes()).hexdigest() if st.st_size <= 256 * 1024 * 1024 else None
                    out.append((str(p), st.st_size, st.st_mtime_ns, h))
    return out


def _set(dirp):
    """백업 세트 폴더 점검(재사용: c3_runner._set_counts·_set_verify·_set_sha). {ok, why[], set_sha, created_at, rows, open, completed, recover_lines}."""
    d = Path(dirp)
    out = {"ok": False, "why": [], "set_sha": None, "created_at": None, "rows": [], "open": [], "completed": None, "recover_lines": 0}
    man, meta = _json(d / "MANIFEST.json"), _json(d / "META.json")
    if man is None or meta is None:
        out["why"].append("set_hash_mismatch")
        return out
    for rel, dig in man.items():
        f = d / rel
        if not f.is_file() or hashlib.sha256(f.read_bytes()).hexdigest() != dig:
            out["why"].append("set_hash_mismatch")
            return out
    out["set_sha"] = c3_runner._set_sha(man)
    out["created_at"] = _ts(meta.get("created_at"))
    if meta.get("set_sha256") != out["set_sha"]:
        out["why"].append("set_hash_mismatch")
        return out
    try:
        counts = c3_runner._set_counts(d)
        c3_runner._set_verify(d, None)
    except (c3_runner.Halt, OSError, ValueError, KeyError) as e:
        out["why"].append("set_hash_mismatch")
        out["detail"] = str(e)[:120]
        return out
    p = c3_runner.Paths(d)
    out["rows"] = ledger.read(p.ledger) if p.ledger.exists() else []
    out["open"] = [{"task": r.get("task"), "attempt": r.get("attempt")} for r in c3_runner.ShadowLedger.open_attempts(out["rows"])]
    out["completed"] = counts["completed"]
    rec = p.ledger.with_name("recover.jsonl")
    out["recover_lines"] = len(rec.read_text(encoding="utf-8").splitlines()) if rec.exists() else 0
    out["ok"] = bool(counts["ok"])
    if not counts["ok"]:
        out["why"].append("deep_mismatch")
    return out


def _e4(ev, expected, old_head, t0, exp_hash, env_fp=None):
    d = ev / "e4"
    rows, bad = {}, {}
    for k in KINDS:
        p = d / ("e-%s-e4.json" % k)
        if p.is_file():
            raw = p.read_bytes()
            j = _json(p) or {}
            rows[k] = {"sha256": hashlib.sha256(raw).hexdigest(), "j": j}
            if j.get("commit") != expected:
                bad[k] = j.get("commit")
    present = sorted(rows)
    state = "NONE"
    if present:
        if bad and len(bad) == len(present) and old_head and set(bad.values()) == {old_head}:
            state = "OLD_ONLY"
        elif bad:
            state = "MIXED"
        else:
            state = "NEW_COMPLETE" if len(present) == len(KINDS) else "NEW_PARTIAL"
    out = {"state": state, "commit": expected, "kinds": present, "mismatch": bad, "signed": {}, "problems": []}
    if state != "NEW_COMPLETE":
        return out, rows
    for k, r in rows.items():
        j = r["j"]
        if j.get("result") != "PASS" or j.get("tool") != "c2_host" or j.get("kind") != k:
            out["problems"].append("e4_not_pass")
    if len({r["j"].get("fingerprint") for r in rows.values()}) != 1:
        out["problems"].append("e4_fingerprint_mixed")
    out["tool_sha"] = sorted({r["j"].get("tool_sha") for r in rows.values()}, key=str)
    want = (exp_hash or {}).get("tools/c2_host.py")
    if want and out["tool_sha"] != [want]:
        out["problems"].append("e4_tool_sha_mismatch")
    facts = _json(d / "facts.json") or {}
    if env_fp is None or {r["j"].get("fingerprint") for r in rows.values()} != {env_fp}:
        out["problems"].append("e4_fingerprint_not_registered")
    try:
        f16 = hashlib.sha256((d / "facts.json").read_bytes()).hexdigest()[:16]
    except OSError:
        f16 = None
    cited = set()
    for r in rows.values():
        cited |= set(re.findall(r"사실 ([0-9a-f]{16})", json.dumps(r["j"], ensure_ascii=False)))
    if not f16 or not cited or cited != {f16}:
        out["problems"].append("e4_not_bound_to_facts")
    out["binding_note"] = ("사실 파일 해시를 인용하지 않는 E4 종류는 시각으로 못 묶음(커밋·지문·tool_sha 만 같으면 교체 전 격리 인스턴스 결과와 구분 불가) — "
                           "사실 인용 종류: %d/%d" % (sum(1 for r in rows.values() if "사실 %s" % f16 in json.dumps(r["j"], ensure_ascii=False)), len(rows)))
    if facts.get("commit") != expected:
        out["problems"].append("e4_facts_commit_mismatch")
    if t0 is not None and not (isinstance(facts.get("collected_at"), int) and facts["collected_at"] >= t0):
        out["problems"].append("e4_before_activation")
    out["problems"] = sorted(set(out["problems"]))
    return out, rows


def _sig(rows, expected, signed_path, key_path, today, out):
    import gates
    ok, seqs = {}, {}
    try:
        good, _ = gates._ledger(key_path, signed_path) if Path(signed_path).is_file() else ([], 0)
    except Exception:
        good = []
    for k, r in rows.items():
        try:
            ok[k] = bool(Path(signed_path).is_file() and gates.attest_check(r["sha256"], ENV, expected, today=today, key_path=key_path, ledger=signed_path))
        except Exception:
            ok[k] = False
        seqs[k] = [x["seq"] for x in good if x.get("what") == "evidence:" + r["sha256"]]
    out["signed"] = ok
    reused = [k for k, s in seqs.items() if any(n in OLD_SEQS for n in s)]
    return len(ok) == len(KINDS) and all(ok.values()), reused


# ---------- 본 점검 ----------
def check(phase, evidence_dir, expected, repo=None, key_path=None, today=None, exp_hash=None, env_fp=None):
    ev = Path(evidence_dir)
    repo = Path(repo) if repo else ROOT
    why, unknown = [], []
    res = {k: None for k in FIELDS}
    res.update({"expected_runner_commit": expected, "operational_authorization": False, "evidence_origin": "READ_ONLY_COPY",
                "blocking_reasons": why, "open_attempts": [], "duplicate_attempts": [], "runner_match": False,
                "signature_verified": False})

    def finish(ph, action):
        res["phase"], res["next_action"] = ph, action
        res["operational_authorization"] = False
        if unknown or ph == "UNKNOWN":
            res["phase"] = "UNKNOWN"
            return res, 2
        ok = ph in (("STOP_CONFIRMED",) if phase == "preflight" else ("E4_READY", "SIGNED"))
        return res, (0 if ok else 1)

    if not SHA40.fullmatch(expected or ""):
        why.append("runner_commit_mismatch")
        return finish("BLOCKED", "--expected-runner 는 40자리 소문자 커밋(실행기 커밋)이어야 함. 서명 묶음 커밋·tool_sha 가 아님")
    before = _snapshot(ev)
    today = today or datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    index = _json(ev / "index.json") or {}
    if index.get("expected_runner") not in (None, expected):
        why.append("runner_commit_mismatch")
        return finish("BLOCKED", "--expected-runner 가 증거 색인(index.json)의 실행기 커밋과 다름")
    exp_hash = exp_hash if exp_hash is not None else expected_hashes(repo, expected)
    env_fp = env_fp if env_fp is not None else registered_fingerprint(repo)
    if exp_hash is None:
        why.append("missing:expected_commit_object")
        unknown.append("expected 커밋이 도구 저장소에 없음")
        return finish("UNKNOWN", "도구 저장소에 expected 커밋을 받아 다시 실행")
    try:
        import gates
        key_path = key_path or gates.APPROVER_KEY
    except ImportError:
        key_path = None

    old_unit = _kv(ev / "old" / "unit.show")
    old_code = _code(ev / "old" / "code.sha256")
    old_head = (old_code or {}).get("head")
    approval = _json(ev / "approval" / "shadow.json")
    if approval is None:
        why.append("missing:approval")
    elif not _is_date(approval.get("until")):
        why.append("missing:approval_until")
    elif str(approval["until"]) < today:
        why.append("approval_expired")

    if old_unit is not None and "SubState" not in old_unit:
        why.append("missing:old_substate")

    def code_ok(c, name):
        if c is None:
            why.append("missing:%s" % name)
            return None
        return not [p for p, h in exp_hash.items() if h is not None and c["files"].get(p, (None,))[0] != h]

    # ===== 교체 전 =====
    if phase == "preflight":
        staged = _code(ev / "staged" / "code.sha256")
        sc = code_ok(staged, "staged_code")
        if sc is False:
            why.append("runner_file_mismatch")
        if staged and (staged["head"] != expected or staged["status"] != "clean"):
            why.append("runner_commit_mismatch")
        res["runner_commit"] = staged["head"] if staged and staged["status"] == "clean" else None
        res["runner_match"] = bool(sc and staged and staged["head"] == expected and staged["status"] == "clean")
        deep = _json(ev / "old" / "count_deep.json")
        if deep is None:
            why.append("missing:old_count_deep")
        elif not isinstance(deep.get("deep"), dict) or not isinstance(deep["deep"].get("checked_tasks"), int) \
                or not isinstance(deep["deep"].get("mismatches"), list):
            why.append("missing:old_count_deep")                 # 심층 없이 돌린 개수 점검은 증거가 아님
        else:
            mism = (deep.get("deep") or {}).get("mismatches", [])
            res["deep_reconciliation"] = {"verdict": deep.get("verdict"), "mismatches": len(mism), "checked_tasks": (deep.get("deep") or {}).get("checked_tasks")}
            res["open_attempts"] = (deep.get("ledger") or {}).get("open_attempts", [])
            if deep.get("verdict") != "OK" or mism:
                why.append("deep_mismatch")
            if res["open_attempts"] or (deep.get("ledger") or {}).get("open"):
                why.append("boundary_has_open_attempt")
            if not deep.get("anchor_present"):
                why.append("missing:anchor")
        ss = _json(ev / "old" / "stop_state.json")
        if ss is None:
            why.append("missing:stop_state")
        elif not {"kill", "halted", "frozen"} <= set(ss):
            why.append("missing:stop_state")
        elif ss.get("kill") is not False or ss.get("halted") is not None or ss.get("frozen") != []:
            why.append("kill_state_not_clear")
        old_e4 = sorted(p.name for p in (ev / "e4").glob("e-*-e4.json")) if (ev / "e4").is_dir() else []
        res["e4_evidence"] = {"state": "OLD_ONLY" if old_e4 else "NONE", "commit": old_head, "kinds": old_e4,
                              "note": "교체 전의 E4 는 구버전 전용이며 신규 승인 근거가 아님"}
        hard = [w for w in why if not w.startswith("missing:")]
        if hard:
            return finish("BLOCKED", "막힌 이유를 해소하고 다시 실행(교체 금지)")
        if why:
            return finish("PRECHECK_PENDING", "없는 증거(missing:*)를 모아서 다시 실행")
        stopped = bool(old_unit is not None and old_unit.get("ActiveState") in ("inactive", "failed")
                       and old_unit.get("MainPID") == "0" and old_unit.get("SubState") in ("dead", "failed")
                       and (ev / "old" / "pgrep.txt").is_file() and not (ev / "old" / "pgrep.txt").read_text(encoding="utf-8").strip())
        if not stopped:
            why.append("old_runner_not_stopped")
            return finish("PRECHECK_READY", "기존 실행기를 정지하고 정지 증거(unit.show·pgrep)를 모아 다시 실행")
        b = _set(ev / "boundary") if (ev / "boundary").is_dir() else None
        if b is None:
            why.append("boundary_missing")
            return finish("PRECHECK_READY", "정지 뒤 경계 backup-set 을 만들어 boundary/ 에 넣고 다시 실행")
        why.extend(b["why"])
        if b["open"]:
            why.append("boundary_has_open_attempt")
        stop_t = _need_ts(old_unit, "InactiveEnterTimestamp", why, unknown, "old_stop_time")
        if b["created_at"] is None:
            why.append("missing:boundary_created_at")
        elif stop_t is not None and b["created_at"] < stop_t:
            why.append("boundary_before_stop")
        if deep and b["completed"] is not None and b["completed"] != (deep.get("ledger") or {}).get("completed"):
            why.append("boundary_count_differs_from_precheck")
        res["completed_unique_jobs"] = b["completed"]
        res["boundary_set_sha256"] = b["set_sha"]
        if _snapshot(ev) != before:
            unknown.append("changed")
            why.append("evidence_changed_during_check")
            return finish("UNKNOWN", "원본이 안 바뀐 상태에서 다시 실행")
        if why:
            return finish("PRECHECK_READY", "경계 세트 문제를 해소")
        return finish("STOP_CONFIRMED", "신규 실행기 시작(폴더 이름 교체 방식, 설계 6절) — 이 도구는 허가가 아님")

    # ===== 교체 후 =====
    b = _set(ev / "boundary") if (ev / "boundary").is_dir() else None
    if b is None:
        why.append("boundary_missing")
        return finish("BLOCKED", "교체 직전 경계 세트(boundary/)가 없으면 구·신 작업을 가를 수 없음")
    why.extend(b["why"])
    if b["open"]:
        why.append("boundary_has_open_attempt")
    if not index:
        why.append("missing:index")
    elif index.get("epoch") != b["set_sha"]:
        why.append("evidence_from_previous_epoch")
    elif index.get("expected_runner") != expected:
        why.append("evidence_from_previous_epoch")
    # 옛 실행기 정지 증거는 교체 뒤에도 필수(옛 실행기는 잠금을 안 쥐어서 살아 있으면 그 줄이 새 작업으로 세짐)
    pg = ev / "old" / "pgrep.txt"
    if old_unit is None:
        why.append("missing:old_unit")
    if not pg.is_file():
        why.append("missing:old_pgrep")
    if (old_unit is not None and not (old_unit.get("ActiveState") in ("inactive", "failed") and old_unit.get("MainPID") == "0"
                                      and old_unit.get("SubState") in ("dead", "failed"))) \
            or (pg.is_file() and pg.read_text(encoding="utf-8").strip()):
        why.append("old_runner_not_stopped")
    nu = _kv(ev / "new" / "unit.show")
    res["unit_class"] = {"old": classify_unit(old_unit, stop_recorded=True) if old_unit else None, "new": classify_unit(nu) if nu else None}
    ncode = _code(ev / "new" / "code.sha256")
    if nu is None:
        why.append("missing:new_unit")
    if ncode is None:
        why.append("missing:new_code")
    raw_t0 = (nu or {}).get("ActiveEnterTimestamp")
    t0 = _ts(raw_t0)
    if nu is not None and raw_t0 and t0 is None:
        unknown.append("가동 시각 표기가 UTC 가 아니거나 읽을 수 없음")
        why.append("timestamp_not_utc")
    elif nu is not None and not raw_t0:
        why.append("missing:new_activation_time")
    if nu is not None and "SubState" not in nu:
        why.append("missing:new_substate")
    active = bool(nu and nu.get("ActiveState") == "active" and nu.get("SubState") == "running" and _pos_int(nu.get("MainPID")))
    if nu is not None and not active:
        why.append("new_runner_not_active")
    if nu is not None:
        if "User" not in nu:
            why.append("missing:new_user")
        elif nu["User"] != c3_facts.SERVICE_USER:
            why.append("service_user_mismatch")
        es = nu.get("ExecStart")
        m = re.search(r"(/\S*?)/tools/c3_runner\.py", es or "")
        if not es:
            why.append("missing:new_exec_start")
        elif ncode is not None and not ncode.get("dir"):
            why.append("missing:code_dir")
        elif m and ncode is not None and m.group(1) != ncode["dir"]:
            why.append("exec_dir_mismatch")
        elif not m:
            why.append("exec_dir_mismatch")
    clean = bool(ncode and ncode["status"] == "clean" and ncode["head"] == expected)
    res["runner_commit"] = ncode["head"] if ncode and ncode["status"] == "clean" else None
    rollback = False
    hashes_ok = code_ok(ncode, "new_code") if ncode else None
    nomtime = sorted(pth for pth in (exp_hash or {}) if ncode and pth in ncode["files"] and ncode["files"][pth][1] is None)
    if nomtime:
        why.append("missing:code_mtime")
        res["code_without_mtime"] = nomtime
    older = bool(ncode and t0 is not None and any(m is not None and m > t0 for _, m in ncode["files"].values()))
    if hashes_ok is False:
        why.append("runner_file_mismatch")
        rollback = active
    if older:
        why.append("process_older_than_code")
        rollback = True
    if ncode and ncode["status"] == "clean" and ncode["head"] != expected:
        why.append("runner_commit_mismatch")
    res["runner_match"] = bool(hashes_ok and clean and not older)
    if nu is not None and "DropInPaths" not in nu:
        why.append("missing:new_dropins")
    install_ok = bool(nu is not None and "DropInPaths" in nu and not (nu.get("DropInPaths") or "").strip() and clean)
    if b["created_at"] is not None and t0 is not None and b["created_at"] > t0:
        why.append("rows_before_current_activation")
    if old_unit is not None:
        old_act = _need_ts(old_unit, "ActiveEnterTimestamp", why, unknown, "old_active_time")
        _need_ts(old_unit, "InactiveEnterTimestamp", why, unknown, "old_stop_time")
        if b["created_at"] is None:
            why.append("missing:boundary_created_at")
        elif old_act is not None and old_act > b["created_at"]:
            why.append("old_runner_active_after_boundary")
    coll = _collected(ev / "new" / "unit.show")
    res["unit_collected_at"] = coll
    if nu is not None and coll is None:
        why.append("missing:new_unit_collected")
    heads = ev / "new" / "heads.ls"
    if not heads.is_file():
        why.append("missing:new_heads")
    else:
        names = set(heads.read_text(encoding="utf-8").split())
        if not {"finance.head", "memory.head", "queue.anchor"} <= names:
            why.append("missing:new_heads")                     # 빈·잘린 목록을 '킬 표식 없음'으로 읽지 않음
        elif "kill-carry.json" in names:
            why.append("kill_carry_pending")

    post = _set(ev / "post") if (ev / "post").is_dir() else None
    new_jobs = []
    res["completed_unique_jobs"] = 0
    if post is not None:
        why.extend(post["why"])
        n = len(b["rows"])
        if post["rows"][:n] != b["rows"]:
            why.append("ledger_not_extension_of_boundary")
        else:
            added = post["rows"][n:]
            if any(_ts(r.get("at")) is None for r in added if r.get("kind") == "실행"):
                why.append("missing:row_time")
                unknown.append("원장 시각을 UTC 로 못 읽음")
            elif t0 is not None and any(_ts(r.get("at")) < t0 for r in added if r.get("kind") == "실행"):
                why.append("rows_before_current_activation")
            names_b = {r.get("task") for r in b["rows"] if r.get("kind") == "실행"}
            per = {}
            for r in added:
                if r.get("kind") == "실행":
                    per.setdefault(r.get("task"), []).append(r)
            dup, failed = [], False
            for task, rs in per.items():
                attempts = {r.get("attempt") for r in rs}
                comp = [r for r in rs if r.get("state") == "COMPLETED"]
                if task in names_b or len(attempts) > 1 or len(comp) > 1:
                    dup.append(task)
                    continue
                if any(r.get("state") == "FAILED" for r in rs):
                    failed = True
                    continue
                if comp and any(r.get("state") == "RUNNING" for r in rs):
                    ats = [_ts(r.get("at")) for r in rs if r.get("state") == "RUNNING"]
                    if None in ats:
                        why.append("missing:row_time")
                        continue
                    new_jobs.append((min(ats), task))
            gap = policy_interval(repo) / 2
            spaced, last = [], None
            for at, task in sorted(new_jobs):
                if last is None or at - last >= gap:
                    spaced.append(task)
                    last = at
            if len(spaced) < len(new_jobs):
                why.append("jobs_too_close")
            new_jobs = spaced
            res["duplicate_attempts"] = dup
            if dup:
                why.append("duplicate_attempts")
            if failed or post["open"]:
                why.append("failed_or_open_in_window")
            if post["recover_lines"] > b["recover_lines"]:
                why.append("recover_row_in_window")
        res["open_attempts"] = post["open"]
        if coll is not None and post["created_at"] is not None and coll < post["created_at"]:
            why.append("unit_state_older_than_post_set")       # 유닛 상태를 뒤 세트보다 먼저 떠서 그 사이 재시작·교체를 못 봄
        if post["created_at"] is None:
            why.append("missing:post_created_at")
        dr = c3_count_check.collect(str(ev / "post"), deep=True)
        mism = (dr.get("deep") or {}).get("mismatches", [])
        res["deep_reconciliation"] = {"verdict": dr["verdict"], "mismatches": len(mism), "checked_tasks": (dr.get("deep") or {}).get("checked_tasks")}
        if dr["verdict"] == "UNKNOWN":
            unknown.append("P 개수 점검 UNKNOWN")
        elif dr["verdict"] != "OK" or mism:
            why.append("deep_mismatch")
            rollback = not post["why"]          # 세트 자체가 깨졌으면(해시 불일치) 증거 부족이지 운영 자료 이상이 아님 → BLOCKED
        if "failed_or_open_in_window" not in why:
            res["completed_unique_jobs"] = len(new_jobs)

    e4, rows = _e4(ev, expected, old_head, t0, exp_hash, env_fp)
    res["e4_evidence"] = e4
    if e4["state"] in ("OLD_ONLY", "MIXED"):
        why.append("e4_commit_mismatch")
    why.extend(sorted(set(e4["problems"]) & {"e4_before_activation", "e4_facts_commit_mismatch", "e4_tool_sha_mismatch",
                                             "e4_fingerprint_not_registered", "e4_not_bound_to_facts"}))

    if _snapshot(ev) != before:
        unknown.append("changed")
        why.append("evidence_changed_during_check")
        return finish("UNKNOWN", "원본이 안 바뀐 상태에서 다시 실행")
    hard = [w for w in why if w not in ("duplicate_attempts", "jobs_too_close")]
    if rollback and hard:
        return finish("ROLLBACK_REQUIRED", "정지 → 복귀 판단(경우 A/B), 킬 표식 확인. 도구는 복귀를 지시하지 않음")
    if hard:
        return finish("BLOCKED", "막힌 이유를 해소하고 다시 실행")
    n = res["completed_unique_jobs"]
    if n < MIN_NEW_JOBS:
        why.append("fewer_than_3_new_jobs")
        if n == 0 and active and not res["duplicate_attempts"] and not why.count("failed_or_open_in_window"):
            return finish("NEW_STARTED", "신규 작업이 3건 이상 독립적으로 끝날 때까지 관측")
        return finish("OBSERVING", "신규 작업이 3건 이상 독립적으로 끝날 때까지 관측")
    if not install_ok:
        why.append("install_form_not_e4_capable")
        return finish("E4_PENDING", "정식 설치(깨끗한 git 체크아웃·드롭인 없음) 뒤 E4CHK 를 신규 SHA 로 수집(설계 6절)")
    if e4["state"] != "NEW_COMPLETE" or e4["problems"]:
        why.extend(w for w in e4["problems"] if w not in why)
        return finish("E4_PENDING", "서버에서 E4CHK 5종을 신규 SHA·정식 설치 상태에서 수집(사실 수집은 가동 시각 뒤)")
    signed, reused = _sig(rows, expected, ev / "signed.jsonl", key_path, today, e4)
    if reused:
        why.append("signature_number_reused")
        return finish("E4_READY", "서명 번호 15~19 는 재사용 금지 — 새 번호로 대표 서명")
    res["signature_verified"] = signed
    if signed:
        return finish("SIGNED", "공식 관문(gates.py) 판정으로 넘김 — 이 도구는 승인이 아님")
    return finish("E4_READY", "대표 서명 대기(AI 는 서명하지 않음). 서명 도구 e4_sign.py 는 bc8ed26 고정이라 새 도구 필요")


# ---------- 서버 증거 수집 (읽기 전용, 증거 폴더에만 씀) ----------
UNIT_PROPS = ("ActiveState", "SubState", "MainPID", "ExecMainStatus", "Result", "NRestarts", "User", "ExecStart", "DropInPaths",
              "ActiveEnterTimestamp", "InactiveEnterTimestamp")
STAGES = ("old", "staged", "new")


def _run(argv, env_extra=None):
    """수집이 부르는 외부 명령은 이 함수 하나로만(시험이 가로챔). 읽기 전용 명령만: systemctl show · pgrep · git rev-parse/status."""
    import os
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC"}
    env.update(env_extra or {})
    r = subprocess.run(argv, capture_output=True, timeout=60, env=env)
    return r.returncode, r.stdout.decode("utf-8", "replace")


def _put(path, text):
    path = Path(path)
    if path.exists():
        raise SystemExit("이미 있음(덮어쓰지 않음): %s" % path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%a %Y-%m-%d %H:%M:%S UTC")


def collect_unit(unit, run=_run, now=_utc_now):
    """`TZ=UTC systemctl show <유닛> -p …` + 마지막 줄 `# COLLECTED <UTC>`(수집 시각). 유닛 상태는 이 줄 시각 이전의 것."""
    argv = ["systemctl", "show", unit] + ["--property=" + k for k in UNIT_PROPS]
    code, out = run(argv)
    if code != 0:
        raise SystemExit("systemctl show 실패(종료 %s)" % code)
    return out.rstrip("\n") + "\n# COLLECTED %s\n" % now()


def collect_code(code_dir, run=_run):
    """code.sha256: `# DIR <절대경로>` `# HEAD` `# STATUS` + `<sha256>  <경로>  <수정시각 epoch초>` (CODE_FILES + hq_core 전체)."""
    d = Path(code_dir).resolve()
    c, head = run(["git", "-C", str(d), "rev-parse", "HEAD"])
    head = head.strip() if c == 0 and SHA40.fullmatch(head.strip()) else "unknown"
    c, st = run(["git", "-C", str(d), "status", "--porcelain", "--untracked-files=all"])
    status = "clean" if c == 0 and not st.strip() else "dirty"
    paths = list(CODE_FILES)
    hq = d / "hq_core"
    if hq.is_dir():
        paths += sorted(str(x.relative_to(d)) for x in hq.rglob("*") if x.is_file() and "__pycache__" not in x.parts)
    lines = ["# DIR %s" % d, "# HEAD %s" % head, "# STATUS %s" % status]
    for rel in paths:
        f = d / rel
        if f.is_file():
            lines.append("%s  %s  %d" % (norm_sha(f.read_bytes()), rel, int(f.stat().st_mtime)))
    return "\n".join(lines) + "\n"


def collect_pgrep(run=_run, own_pid=None):
    import os
    own = str(own_pid or os.getpid())
    code, out = run(["pgrep", "-af", "tools/c3_runner[.]py"])      # [.] 로 이 명령 자신은 안 걸림
    if code not in (0, 1):                                          # 0 = 있음, 1 = 없음. 그 밖은 오류라 '없음' 증거가 아님
        raise SystemExit("pgrep 오류(종료 %s) — 증거로 쓰지 않음" % code)
    return "".join(l + "\n" for l in out.splitlines() if l.strip() and l.split()[0] != own and "c3_transition_check" not in l)


def collect_stage(stage, out, root="/", code_dir="/opt/hq/ai-hq", unit=None, expected=None, run=_run, now=_utc_now):
    """증거 폴더 <out> 에 단계별 파일을 만든다(이미 있으면 거절). 서버 자료는 읽기만 하고, 백업 세트(boundary·post)는 기존
    `c3_runner.py backup-set` 명령이 만든다(이 도구가 대신 만들지 않음). 반환: 만든 파일 목록."""
    unit = unit or c3_facts.RUNNER
    out = Path(out)
    made = []

    def put(rel, text):
        _put(out / rel, text)
        made.append(rel)
    if stage == "old":
        # 옛 실행기를 정지한 뒤에 실행(정지 시각·pgrep 비어 있음이 증거)
        put("old/unit.show", collect_unit(unit, run, now))
        put("old/pgrep.txt", collect_pgrep(run))
        put("old/code.sha256", collect_code(code_dir, run))
        put("old/count_deep.json", json.dumps(c3_count_check.collect(str(root), deep=True), ensure_ascii=False, default=str, sort_keys=True))
        put("old/stop_state.json", json.dumps(c3_runner._stop_state(Path(root)), ensure_ascii=False, default=str, sort_keys=True))
        ap = Path(root) / c3_facts.APPROVAL
        if ap.is_file():
            put("approval/shadow.json", ap.read_text(encoding="utf-8"))
    elif stage == "staged":
        put("staged/code.sha256", collect_code(code_dir, run))
    elif stage == "new":
        # 새 실행기가 작업 3건 이상을 마치고 뒤 세트(post/)를 만든 뒤에 실행: 유닛 수집 시각이 뒤 세트보다 늦어야 함
        put("new/unit.show", collect_unit(unit, run, now))
        put("new/code.sha256", collect_code(code_dir, run))
        heads = Path(root) / c3_facts.HEADS
        if not heads.is_dir():
            raise SystemExit("머리 폴더 없음(--root 확인): %s" % heads)
        put("new/heads.ls", "".join(n + "\n" for n in sorted(x.name for x in heads.iterdir())))
        meta = _json(out / "boundary" / "META.json")
        if meta and expected and not (out / "index.json").exists():
            put("index.json", json.dumps({"epoch": meta.get("set_sha256"), "expected_runner": expected}, sort_keys=True))
    else:
        raise SystemExit("단계는 %s 중 하나" % "|".join(STAGES))
    return made


def collect_main(argv):
    ap = argparse.ArgumentParser(prog="c3_transition_check collect",
                                 description="서버 읽기 전용 수집. 증거 폴더에만 씀. 백업 세트는 c3_runner.py backup-set 이 만든다.")
    ap.add_argument("--stage", required=True, choices=STAGES)
    ap.add_argument("--out", required=True)
    ap.add_argument("--root", default="/")
    ap.add_argument("--code-dir", default="/opt/hq/ai-hq")
    ap.add_argument("--unit", default=None)
    ap.add_argument("--expected-runner", default=None, help="new 단계: index.json 에 적을 신규 실행기 40자리 커밋")
    a = ap.parse_args(argv)
    if a.expected_runner and not SHA40.fullmatch(a.expected_runner):
        raise SystemExit("--expected-runner 는 40자리 소문자 16진")
    made = collect_stage(a.stage, a.out, a.root, a.code_dir, a.unit, a.expected_runner)
    print("만든 파일(%d): %s" % (len(made), ", ".join(made)))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "collect":
        return collect_main(argv[1:])
    ap = argparse.ArgumentParser(prog="c3_transition_check")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--preflight", action="store_true")
    g.add_argument("--postflight", action="store_true")
    ap.add_argument("--evidence-dir", required=True)
    ap.add_argument("--expected-runner", required=True)
    ap.add_argument("--repo", help="ai-hq 작업 트리(expected 커밋의 코드 해시를 읽을 곳, 기본: 이 파일의 저장소)")
    ap.add_argument("--approver-key", help="공개 키 파일(기본 registry/approver.pub)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res, code = check("preflight" if a.preflight else "postflight", a.evidence_dir, a.expected_runner, repo=a.repo, key_path=a.approver_key)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1, sort_keys=True, default=str))
    else:
        print("단계: %s (운영 승인 아님)" % res["phase"])
        for b in res["blocking_reasons"]:
            print("  - %s" % b)
        print("다음: %s" % res["next_action"])
    return code


if __name__ == "__main__":
    sys.exit(main())
