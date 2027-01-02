"""영상 검수 모델 연결의 사전 점검·비용 비교·결과 수집·기존 검사와 합치기 (격리 시제품, 운영 연결 0).

네트워크 호출이 없다. 모델에는 부르는 쪽이 넣어 주는 adapter.invoke() 로만 닿고, 기본 설정은 전부 막혀 있다.
영상 파일의 바이트는 읽지도 붙이지도 않는다.
- 실패·차단·중복 억제·비용 미확정·잘린 응답은 "문제 없음"이 아니다 (reviewed_scenes 가 비고 완료 증거가 되지 않는다).
- 기존의 결정적 검사 결과는 모델이 지우거나 낮추지 못한다. 모델 행은 언제나 review 등급이다.
- 검수 결과는 그것을 돌린 sha256 에만 유효하다.

시험: python -m unittest tests.test_gemini_video_review
"""
import copy
import dataclasses
import hashlib
import json
import math
import re

try:
    from .review_schema import (INSTRUCTIONS_VERSION, CATEGORIES, SEVERITIES, UNKNOWN, is_number, make_request,
                                matches_request, parse_response, validate_finding)
except ImportError:
    from review_schema import (INSTRUCTIONS_VERSION, CATEGORIES, SEVERITIES, UNKNOWN, is_number, make_request,
                               matches_request, parse_response, validate_finding)

DEFAULT_CONFIG = dict(enabled=False, allow_network=False, allow_paid_api=False,
                      allow_private_data=False, allow_external_upload=False,
                      allow_automatic_fallback=False, max_cash_cost_usd=0,
                      max_credit_usage_usd=0, max_sensitivity=0)

ENVELOPE_FIELDS = ("request_id", "task_id", "provider", "model", "capabilities", "input_type",
                   "data_classification", "estimated_cost", "actual_cost", "credit_usage",
                   "latency", "response_status", "output", "error_type", "retry_count",
                   "approval_status", "evidence_reference", "cost_path", "source")
_NONE_IS_A_VALUE = ("data_classification", "cost_path")

STATUS_FOR_REASON = {"disabled": "DISABLED", "network_not_allowed": "NETWORK_DISABLED",
                     "external_upload_not_allowed": "DATA_BLOCKED",
                     "unclassified_data": "DATA_BLOCKED", "sensitivity_too_high": "DATA_BLOCKED",
                     "cost_unknown": "COST_BLOCKED", "input_size_unknown": "UNSUPPORTED_INPUT", "over_budget": "COST_BLOCKED"}
_INGEST_STATUS = {"TIMEOUT": "provider_error", "PROVIDER_ERROR": "provider_error",
                  "CIRCUIT_OPEN": "provider_error", "INVALID_OUTPUT": "invalid_response",
                  "DUPLICATE_SUPPRESSED": "duplicate_suppressed", "PENDING_COST": "pending_cost"}


# 토큰 수는 Gemini API 문서의 공개 "Video understanding" 쪽에서 옮긴 값이다(기본 표본 1 프레임/초,
# 낮음·기본 해상도 프레임당 66 토큰, 그 밖은 258, 오디오 초당 32 토큰). 보관본 날짜 2026-11-02 —
# 도입을 결정할 때 다시 확인해야 한다. prompt_tokens_per_call 과 chars_per_token 은 우리 가정이다.
# 단가는 일부러 None 이다.
DOC_RATES = dict(fps=1.0, frames_per_scene=2, tokens_per_frame=66, tokens_per_frame_high=258,
                 tokens_per_audio_sec=32, prompt_tokens_per_call=500, chars_per_token=4,
                 micro_usd_per_million_input_tokens=None)

WINDOW_PAD_SEC = 2
_ANTONYMS = (("smiling", "frowning"), ("up", "down"), ("increase", "decrease"),
             ("higher", "lower"), ("present", "missing"))
_CROSS_SCENE = ("object_continuity", "character_appearance_change",
                "background_prop_mismatch", "time_continuity")


def _is_amount(v):
    return type(v) is int and v >= 0


def precheck(request, config=None, *, uses_network=True, input_bytes=None):
    """adapter 에 닿기 전의 점검. (ok, reason). 판정 권한은 adapter 에 있고, 여기는 그 앞의 한 겹이다.
    uses_network: 공급자가 네트워크를 쓰는지. 모르면 쓴다고 본다(닫힘 쪽)."""
    cfg = {**DEFAULT_CONFIG, **(config or {})}
    if cfg["enabled"] is not True:
        return False, "disabled"
    if uses_network is not False and cfg["allow_network"] is not True:
        return False, "network_not_allowed"
    if cfg["allow_external_upload"] is not True:
        return False, "external_upload_not_allowed"
    level = request.get("data_sensitivity")
    if level is None:
        return False, "unclassified_data"
    if type(level) is not int or level not in (0, 1, 2):
        level = 2
    if level > cfg["max_sensitivity"] or (level > 0 and cfg["allow_private_data"] is not True):
        return False, "sensitivity_too_high"
    estimate = request.get("estimate") or {}
    cash, credit = estimate.get("cash_micro_usd"), estimate.get("credit_micro_usd")
    # 유료 허용이어도 금액을 모르면 한도와 견줄 수 없으므로 막는다.
    if not (_is_amount(cash) and _is_amount(credit) and _is_amount(estimate.get("input_tokens"))):
        return False, "cost_unknown"
    if input_bytes is not None and not _is_amount(input_bytes):
        return False, "input_size_unknown"
    paid = cfg["allow_paid_api"] is True
    cash_limit = int(cfg["max_cash_cost_usd"] * 1_000_000) if paid else 0
    credit_limit = int(cfg["max_credit_usage_usd"] * 1_000_000) if paid else 0
    if cash > cash_limit or credit > credit_limit:
        return False, "over_budget"
    return True, "ok"


def _task_id(request):
    return f"video_review:{request['video_id']}:{request['version']}"


def adapter_request_fields(request, *, model, input_bytes, max_output_tokens=2048,
                           approval=None, tier_hint=None):
    payload = {k: request[k] for k in ("check_kind", "video_id", "version", "sha256", "mode",
                                       "segments", "scenes", "facts")}
    payload["instructions_version"] = INSTRUCTIONS_VERSION
    return {"request_id": request["request_id"], "task_id": _task_id(request),
            "input_type": "video", "mime": "video/mp4",
            "data_classification": request["data_sensitivity"], "model": model,
            "input_bytes": input_bytes,
            "input_tokens": request["estimate"].get("input_tokens", UNKNOWN),
            "max_output_tokens": max_output_tokens, "payload": copy.deepcopy(payload),
            "approval": approval, "tier_hint": tier_hint, "capabilities": ("video",)}


def _envelope(request, source):
    env = {}
    for key in ENVELOPE_FIELDS:
        value = source.get(key, UNKNOWN)
        env[key] = UNKNOWN if value is None and key not in _NONE_IS_A_VALUE else value
    env["request_id"] = request["request_id"]
    return env


def _as_dict(result):
    if isinstance(result, dict):
        return result
    if dataclasses.is_dataclass(result):
        return dataclasses.asdict(result)
    return vars(result)


def run_review(request, adapter, config=None, *, model=UNKNOWN, wrap=None, now=0,
               input_bytes=UNKNOWN, approval=None, tier_hint=None, max_output_tokens=2048):
    """adapter.invoke 를 많아야 한 번 부른다. wrap 에는 adapter 의 요청 클래스(GeminiRequest)를 넘긴다.
    input_bytes 는 검수할 파일 크기(바이트). 이 시제품은 파일을 읽거나 붙이지 않는다."""
    uses_network = getattr(getattr(adapter, "provider", None), "uses_network", True)
    ok, reason = precheck(request, config, uses_network=uses_network, input_bytes=input_bytes)
    if not ok:
        env = _envelope(request, {
            "task_id": _task_id(request), "model": model, "input_type": "video",
            "data_classification": request["data_sensitivity"], "actual_cost": 0,
            "response_status": STATUS_FOR_REASON[reason], "error_type": reason,
            "retry_count": 0, "source": "SIMULATED"})
        env.update(provider_calls=0, findings=[], requested_at=now)
        return env
    fields = adapter_request_fields(request, model=model, input_bytes=input_bytes, approval=approval,
                                    tier_hint=tier_hint, max_output_tokens=max_output_tokens)
    call = fields if wrap is None else wrap(**fields)
    try:
        raw = _as_dict(adapter.invoke(call))     # 한 번만. 자동 재시도·대체 호출 없음.
        env = _envelope(request, raw)
    except Exception as exc:  # noqa: BLE001 - adapter 의 어떤 실패도 결과로 남긴다
        timed_out = isinstance(exc, TimeoutError)
        env = _envelope(request, {
            "task_id": fields["task_id"], "model": model, "input_type": "video",
            "data_classification": request["data_sensitivity"],
            "response_status": "TIMEOUT" if timed_out else "PROVIDER_ERROR",
            "error_type": "timeout" if timed_out else "provider_failure", "retry_count": 0})
    env.update(provider_calls=1, requested_at=now)
    return env


def _requested(request):
    return [s["scene_id"] for s in request["scenes"] if s["scene_id"] in request["segments"]]


def _result(request, status, findings=(), rejected=(), problems=()):
    every = [s["scene_id"] for s in request["scenes"]]
    reviewed = _requested(request) if status == "ok" else []
    missed = [i for i in every if i not in reviewed]
    modalities = ["frames"] if request["mode"] == "C" else ["video", "audio"]
    return {"status": status, "findings": list(findings), "rejected": list(rejected),
            "problems": list(problems), "request_id": request["request_id"],
            "sha256": request["sha256"],
            "coverage": {"reviewed_scenes": reviewed, "not_reviewed_scenes": missed,
                         "complete": not missed, "mode": request["mode"],
                         "modalities": modalities}}


def _flag(finding, name):
    finding["flags"] = sorted(set(finding["flags"]) | {name})
    finding["requires_human_review"] = True


def _opposite(a, b):
    def has(text, word):
        return re.search(rf"\b{word}\b", text, re.IGNORECASE) is not None

    for x, y in _ANTONYMS:
        for p, q in ((x, y), (y, x)):
            if has(a, p) and not has(a, q) and has(b, q) and not has(b, p):
                return True
    return False


def _same_spot(a, b):
    return a["scene_id"] == b["scene_id"] and a["category"] == b["category"]


def _is_duplicate(a, b):
    if not _same_spot(a, b) or _opposite(a["observed"], b["observed"]):
        return False
    common = min(a["end_sec"], b["end_sec"]) - max(a["start_sec"], b["start_sec"])
    shorter = min(a["end_sec"] - a["start_sec"], b["end_sec"] - b["start_sec"])
    return common > shorter / 2


def _dedupe(findings):
    order = sorted(range(len(findings)),
                   key=lambda i: (-SEVERITIES.index(findings[i]["severity"]), i))
    kept = {}
    for i in order:
        twin = next((k for k in kept if _is_duplicate(kept[k], findings[i])), None)
        if twin is None:
            kept[i] = findings[i]
            continue
        winner = kept[twin]
        winner["merged_count"] = winner.get("merged_count", 1) + 1
        for name in [*findings[i]["flags"], "merged_duplicates"]:
            _flag(winner, name)
    return [kept[i] for i in sorted(kept)]


def ingest(request, envelope, *, state=None):
    called = str(envelope.get("response_status", UNKNOWN)).upper()
    if called != "OK":
        problems = [str(envelope.get("error_type") or called)]
        if called == "PENDING_COST":
            problems.append("do_not_recall_until_cost_confirmed")
        return _result(request, _INGEST_STATUS.get(called, "blocked"), problems=problems)
    obj, error = parse_response(envelope.get("output"))
    if error:
        return _result(request, "invalid_response", problems=[error])
    if not matches_request(obj, request):
        return _result(request, "version_mismatch", problems=["version_mismatch"])
    seq = request["review_seq"]
    if state:
        # 더 새 회차(seq 가 큼)의 새 버전은 받는다. 같은·옛 회차인데 sha 가 다르면 지난 결과다.
        latest = state.get("latest_seq", seq)
        other_sha = state.get("latest_sha256", request["sha256"]) != request["sha256"]
        if latest > seq or (latest == seq and other_sha):
            return _result(request, "superseded", problems=["superseded"])

    findings, rejected, problems = [], [], []
    for raw in obj["findings"]:
        finding, why = validate_finding(raw, request)
        if finding is None:
            rejected.append({"raw": raw, "reasons": why})
        else:
            findings.append(finding)
    findings = _dedupe(findings)

    scene_ok = obj.get("scene_ok", [])
    if not isinstance(scene_ok, list):
        scene_ok = []
        problems.append("bad_scene_ok")
    for i, f in enumerate(findings):
        if f["scene_id"] in scene_ok:
            _flag(f, "contradictory")
        for g in findings[i + 1:]:
            if _same_spot(f, g) and _opposite(f["observed"], g["observed"]):
                _flag(f, "contradictory")
                _flag(g, "contradictory")

    if state is not None:
        state.update(latest_seq=seq, latest_sha256=request["sha256"])
    return _result(request, "ok", findings, rejected, problems)


def merge_with_existing(request, ingest_result, existing):
    scenes = {s["scene_id"]: s for s in request["scenes"]}
    rows = []
    for e in existing:
        scene = scenes.get(e.get("scene_id"), {})
        grade = e.get("grade") if e.get("grade") in ("confirmed", "review", "pass") else "review"
        start, end = e.get("start_sec"), e.get("end_sec")
        rows.append({"scene_id": e.get("scene_id"),
                     "start_sec": scene.get("start_sec") if start is None else start,
                     "end_sec": scene.get("end_sec") if end is None else end,
                     "source": e.get("source", UNKNOWN), "category": e.get("category"),
                     "severity": None, "grade": grade, "summary": e.get("msg", ""),
                     "flags": [], "requires_human_review": grade == "review",
                     "automatic_rejection": False})
    deterministic = list(rows)
    # 다른 버전의 검수 결과는 이 영상의 표에 섞지 않는다.
    model = ingest_result["findings"] if ingest_result.get("sha256") == request["sha256"] else []
    for f in model:
        row = {"scene_id": f["scene_id"], "start_sec": f["start_sec"], "end_sec": f["end_sec"],
               "source": "model", "category": f["category"], "severity": f["severity"],
               "grade": "review", "summary": f"expected: {f['expected']} / observed: {f['observed']}",
               "flags": list(f["flags"]), "requires_human_review": f["requires_human_review"],
               "automatic_rejection": False}
        for d in deterministic:
            if not _same_spot(row, d):
                continue
            if d["grade"] != "pass":
                row.setdefault("corroborated_by", d["source"])
            elif CATEGORIES[row["category"]]["decision"] == "fact":
                _flag(row, "disagrees_with_deterministic")
        rows.append(row)
    return sorted(rows, key=lambda r: (r["start_sec"] is None, r["start_sec"] or 0,
                                       str(r["scene_id"])))


def completion_evidence(request, ingest_result):
    coverage = ingest_result.get("coverage", {})
    why = None
    if ingest_result.get("status") != "ok":
        why = f"status_not_ok:{ingest_result.get('status', UNKNOWN)}"
    elif ingest_result.get("sha256") != request["sha256"]:
        why = "sha256_mismatch"
    elif not coverage.get("complete"):
        why = "coverage_incomplete"
    elif coverage.get("mode") == "C":
        why = "frames_only_review"
    elif coverage.get("mode") not in ("A", "B"):
        why = "mode_not_full_review"
    elif ingest_result.get("rejected"):
        why = "has_rejected_findings"
    if why:
        return {"complete": False, "why": why}
    return {"complete": True, "sha256": request["sha256"],
            "request_id": ingest_result["request_id"]}


def _scene_hash(scene):
    keys = ("script", "subtitles", "numbers", "expected_emotion", "expected_action", "intended",
            "start_sec", "end_sec")
    blob = json.dumps([scene[k] for k in keys], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def carry_over(prev_request, prev_result, new_request):
    """이전 버전 결과는 어떤 경우에도 완료 증거로 넘기지 않는다. 바뀐 장면만 알려 준다."""
    comparable = (prev_request["video_id"] == new_request["video_id"]
                  and prev_request["facts"] == new_request["facts"])
    before = {s["scene_id"]: _scene_hash(s) for s in prev_request["scenes"]} if comparable else {}
    unchanged, changed = [], []
    for s in new_request["scenes"]:
        (unchanged if before.get(s["scene_id"]) == _scene_hash(s) else changed).append(s["scene_id"])
    return {"reusable_as_completion": False, "unchanged_scene_ids": unchanged,
            "changed_scene_ids": changed}


def _windows(flagged, lo, hi):
    spans = []
    for w in flagged:
        a, b = (w["start_sec"], w["end_sec"]) if isinstance(w, dict) else w
        a, b = max(lo, a - WINDOW_PAD_SEC), min(hi, b + WINDOW_PAD_SEC)
        if a < b:
            spans.append((a, b))
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def plan_modes(request_scenes, *, flagged_windows=(), changed_scene_ids=(), rates=None):
    """A~E 방식의 입력량·비용 어림. 출력 토큰은 넣지 않았다. 전부 ESTIMATED."""
    r = {**DOC_RATES, **(rates or {})}
    scenes = list(request_scenes)
    lo, hi = scenes[0]["start_sec"], scenes[-1]["end_sec"]

    def chars(s):
        parts = [s["script"], *(x["text"] for x in s["subtitles"]), *map(str, s["numbers"]),
                 *s["intended"], s["expected_emotion"] or "", s["expected_action"] or ""]
        return sum(len(p) for p in parts)

    def row(calls, durations, frames, audio, used, missed, loss):
        video = sum(durations)
        text = math.ceil(sum(chars(s) for s in used) / r["chars_per_token"])
        rest = (audio * r["tokens_per_audio_sec"] + text
                + calls * r["prompt_tokens_per_call"])
        tokens = math.ceil(frames * r["tokens_per_frame"] + rest)
        price = r["micro_usd_per_million_input_tokens"]
        return {"calls": calls, "video_seconds": video, "frames": frames, "audio_seconds": audio,
                "text_tokens": text, "est_tokens": tokens,
                "est_tokens_high": math.ceil(frames * r["tokens_per_frame_high"] + rest),
                "est_cash_micro_usd": (UNKNOWN if price is None
                                       else math.ceil(tokens * price / 1_000_000)),
                "source_label": "ESTIMATED",
                "can_detect": [c for c in CATEGORIES if calls and c not in missed],
                "cannot_detect": [c for c in CATEGORIES if not calls or c in missed],
                "context_loss": loss}

    def clips(durations, used, missed, loss):
        frames = sum(math.ceil(d * r["fps"]) for d in durations)
        return row(len(durations), durations, frames, sum(durations), used, missed, loss)

    durations = [s["end_sec"] - s["start_sec"] for s in scenes]
    no_audio = {c for c, v in CATEGORIES.items() if "audio" in v["needs"]} | {"action_mismatch"}
    windows = _windows(flagged_windows, lo, hi)
    in_windows = [s for s in scenes
                  if any(a < s["end_sec"] and b > s["start_sec"] for a, b in windows)]
    changed = [s for s in scenes if s["scene_id"] in set(changed_scene_ids)]
    plans = {
        "A": clips([hi - lo], scenes, set(), "none by splitting; frame sampling can miss brief events"),
        "B": clips(durations, scenes, set(_CROSS_SCENE), "no comparison between scenes"),
        "C": row(1, [], r["frames_per_scene"] * len(scenes), 0, scenes, no_audio,
                 "no audio and no motion between representative frames"),
        "D": clips([b - a for a, b in windows], in_windows, set(_CROSS_SCENE),
                   "sees only windows already flagged by existing checks"),
        "E": clips([s["end_sec"] - s["start_sec"] for s in changed], changed, set(_CROSS_SCENE),
                   "sees only scenes changed since the last reviewed version"),
    }
    for mode in ("D", "E"):
        plans[mode]["cannot_detect"].append("outside_selected_windows")
    return plans


def from_scene_record(record, *, video_id, version, sha256, data_sensitivity=None, mode="A"):
    """렌더 전 장면 기록을 요청으로 바꾼다."""
    scenes = []
    for s in record["scenes"]:
        numbers = [n for card in s.get("cards") or []
                   for n in re.findall(r"\d+(?:[.,]\d+)*", str(card.get("text", "")))]
        scenes.append({
            "scene_id": s["id"], "start_sec": s["t0"], "end_sec": s["t1"], "script": s["speech"],
            "subtitles": [{"text": x["text"], "start_sec": x["t0"], "end_sec": x["t1"]}
                          for x in s.get("subtitles") or []],
            "numbers": numbers,
            "expected_emotion": "not_positive" if s.get("bad_windows") else None,
            "expected_action": None,
            "intended": [v for v in (s.get("intent") or {}).values() if isinstance(v, str)],
        })
    return make_request(video_id, version, sha256, scenes, facts=record.get("facts"),
                        data_sensitivity=data_sensitivity, mode=mode)
