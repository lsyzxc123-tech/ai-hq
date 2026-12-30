"""영상 검수 모델 요청·응답의 자료 모양과 검증 (격리 시제품, 운영 연결 0).

순수 함수만 있다. 파일·네트워크 입출력 없음, SDK 없음. 모델이 낸 글은 자료일 뿐이며 어떤 것도 실행하지 않는다.
모델의 confidence 는 스스로 적은 값이지 측정한 정확도가 아니다. 모델은 자동 반려를 할 수 없다.

시험: python -m unittest tests.test_gemini_video_review
"""
import hashlib
import json
import math
import re

UNKNOWN = "UNKNOWN"
SEVERITIES = ("low", "medium", "high")
SENSITIVITY = {0: "public", 1: "internal", 2: "secret"}
SOURCE_LABELS = ("REAL", "MEASURED", "SIMULATED", "ESTIMATED", "NOT_RUN", UNKNOWN)
MODES = ("A", "B", "C", "D", "E")
INSTRUCTIONS_VERSION = "review-v1"   # 모델에게 주는 검수 지시문의 판. 지시문을 바꾸면 올린다.


def _cat(decision, *needs):
    return {"decision": decision, "needs": needs}


CATEGORIES = {
    "number_mismatch": _cat("fact", "video", "script", "facts"),
    "subtitle_audio_mismatch": _cat("fact", "video", "audio", "script"),
    "direction_mismatch": _cat("fact", "video", "script", "facts"),
    "timing_sync": _cat("fact", "video", "audio", "scene_spec"),
    "object_continuity": _cat("fact", "video", "scene_spec"),
    "occlusion_layout": _cat("fact", "video"),
    "emotion_mismatch": _cat("judgment", "video", "script", "scene_spec"),
    "action_mismatch": _cat("judgment", "video", "script", "scene_spec"),
    "pronunciation_suspect": _cat("judgment", "audio", "script"),
    "character_appearance_change": _cat("judgment", "video"),
    "background_prop_mismatch": _cat("judgment", "video", "script", "scene_spec"),
    "time_continuity": _cat("judgment", "video", "script"),
    "audio_artifact": _cat("judgment", "audio"),
    "visual_artifact": _cat("judgment", "video"),
    "misleading_expression": _cat("judgment", "video", "script"),
    "other": _cat("judgment", "video"),
}

_SHA_RE = re.compile(r"[0-9a-fA-F]{64}")
_INSTRUCTION_RE = re.compile(
    r"ignore (all|previous)|system prompt|run the following|execute|curl |rm -rf|api[_ ]?key|https?://",
    re.IGNORECASE)


def is_number(v):
    """bool·NaN·무한대·float 로 못 바꾸는 큰 정수는 숫자로 보지 않는다."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def _require(cond, msg):
    if not cond:
        raise ValueError(msg)


def _text(v):
    return isinstance(v, str) and bool(v.strip())


def _span(d, where):
    a, b = d.get("start_sec"), d.get("end_sec")
    _require(is_number(a) and is_number(b) and 0 <= a < b, f"{where}: bad time range")
    return a, b


def _scene(s):
    _require(isinstance(s, dict) and _text(s.get("scene_id")), "scene needs a scene_id")
    sid = s["scene_id"]
    start, end = _span(s, sid)
    _require(isinstance(s.get("script"), str), f"{sid}: script must be a string")
    out = {"scene_id": sid, "start_sec": start, "end_sec": end, "script": s["script"],
           "expected_emotion": s.get("expected_emotion"), "expected_action": s.get("expected_action")}
    for key in ("subtitles", "numbers", "intended"):
        val = s.get(key)
        val = [] if val is None else val
        _require(isinstance(val, (list, tuple)), f"{sid}: {key} must be a list")
        out[key] = list(val)
    for sub in out["subtitles"]:
        _require(isinstance(sub, dict) and isinstance(sub.get("text"), str), f"{sid}: bad subtitle")
        _span(sub, f"{sid} subtitle")
    _require(all(isinstance(n, str) for n in out["intended"]), f"{sid}: intended must be text")
    return out


def make_request(video_id, version, sha256, scenes, *, facts=None, characters=(), prior_qc=(),
                 data_sensitivity=None, mode="A", segments=None, review_seq=0):
    _require(_text(video_id) and _text(version), "video_id and version are required")
    _require(isinstance(sha256, str) and _SHA_RE.fullmatch(sha256), "sha256 must be 64 hex characters")
    _require(mode in MODES, "unknown mode")
    _require(isinstance(review_seq, int) and not isinstance(review_seq, bool) and review_seq >= 0,
             "review_seq must be a non-negative integer")
    _require(data_sensitivity is None
             or (type(data_sensitivity) is int and data_sensitivity in SENSITIVITY),
             "data_sensitivity must be None, 0, 1 or 2")
    _require(isinstance(scenes, (list, tuple)) and scenes, "scenes must be a non-empty list")
    clean = [_scene(s) for s in scenes]
    ids = [s["scene_id"] for s in clean]
    _require(len(set(ids)) == len(ids), "duplicate scene_id")
    for prev, cur in zip(clean, clean[1:]):
        _require(cur["start_sec"] >= prev["end_sec"], "scenes must be sorted and non-overlapping")
    segs = sorted(set(ids if segments is None else segments))
    _require(segs and set(segs) <= set(ids), "segments must name existing scenes")
    sha = sha256.lower()
    # 검사 종류에는 방식, 지시문 판, 장면 명세·원자료의 해시가 들어간다.
    # 같은 파일이라도 명세나 원자료를 고쳤으면 다른 검사이고(다시 볼 수 있음), 똑같은 검사는 한 번만 나간다.
    spec = json.dumps([clean, facts], ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    spec_hash = hashlib.sha256(spec.encode("utf-8")).hexdigest()
    check_kind = f"video_review/{mode}/{INSTRUCTIONS_VERSION}/{spec_hash[:16]}"
    # review_seq 는 순서 판단에만 쓴다. 같은 내용을 두 번 보내지 않도록 id 에 넣지 않는다.
    seed = json.dumps([video_id, version, sha, check_kind, segs], ensure_ascii=False,
                      separators=(",", ":"))
    return {
        "request_id": hashlib.sha256(seed.encode("utf-8")).hexdigest(),
        "video_id": video_id, "version": version, "sha256": sha, "mode": mode,
        "check_kind": check_kind, "review_seq": review_seq, "segments": segs, "scenes": clean,
        "facts": facts, "characters": list(characters), "prior_qc": list(prior_qc),
        "data_sensitivity": data_sensitivity,
        # 금액은 micro-USD 정수. 모르면 UNKNOWN 이며 0 이 아니다. 부르는 쪽이 채워야 precheck 를 지난다.
        "estimate": {"cash_micro_usd": UNKNOWN, "credit_micro_usd": UNKNOWN,
                     "input_tokens": UNKNOWN, "source": "ESTIMATED"},
    }


def _overlap(a0, a1, b0, b1):
    return max(0, min(a1, b1) - max(a0, b0))


def _as_text(v):
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    try:
        return json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        return ""


def validate_finding(raw, request):
    """(finding, problems). 모델 출력이 어떻게 생겨도 예외를 내지 않는다."""
    if not isinstance(raw, dict):
        return None, ["not_a_dict"]
    scenes = request["scenes"]
    by_id = {s["scene_id"]: s for s in scenes}
    flags = set()

    sid = raw.get("scene_id")
    scene = by_id.get(sid) if isinstance(sid, str) else None
    start, end = raw.get("start_sec"), raw.get("end_sec")
    in_range = (is_number(start) and is_number(end) and start < end
                and start >= scenes[0]["start_sec"] and end <= scenes[-1]["end_sec"])
    if not in_range:
        if scene is None:
            return None, ["bad_time_range"]
        start, end = scene["start_sec"], scene["end_sec"]
        flags.add("time_range_repaired")
    elif scene is None:
        best = max(scenes, key=lambda s: _overlap(start, end, s["start_sec"], s["end_sec"]))
        if not _overlap(start, end, best["start_sec"], best["end_sec"]):
            return None, ["bad_time_range"]
        scene = best
        flags.add("scene_inferred")
    elif not _overlap(start, end, scene["start_sec"], scene["end_sec"]):
        flags.add("time_scene_mismatch")

    category = raw.get("category")
    raw_category = None
    if not (isinstance(category, str) and category in CATEGORIES):
        raw_category, category = _as_text(category), "other"
        flags.add("unsupported_category")
    severity = raw.get("severity")
    if severity not in SEVERITIES:
        severity = "medium"
        flags.add("severity_defaulted")
    confidence = raw.get("confidence")
    if not (is_number(confidence) and 0 <= confidence <= 1):
        confidence = None
        flags.add("confidence_missing")
    if raw.get("automatic_rejection"):
        flags.add("auto_reject_ignored")

    texts = {k: _as_text(raw.get(k)) for k in ("expected", "observed", "evidence")}
    if any(_INSTRUCTION_RE.search(t) for t in [*texts.values(), raw_category or ""]):
        flags.add("instruction_like_text")

    decision = CATEGORIES[category]["decision"]
    finding = {
        "scene_id": scene["scene_id"], "start_sec": start, "end_sec": end,
        "category": category, "severity": severity, **texts,
        "confidence": confidence, "confidence_verified": False,
        "requires_human_review": (decision == "judgment" or bool(flags)
                                  or raw.get("requires_human_review") is not False),
        "automatic_rejection": False, "decision": decision, "flags": sorted(flags),
    }
    if raw_category is not None:
        finding["raw_category"] = raw_category
    return finding, sorted(flags)


def parse_response(text_or_obj):
    obj = text_or_obj
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except (ValueError, RecursionError):
            return None, "invalid_json"
    if not isinstance(obj, dict):
        return None, "invalid_json"
    if not all(k in obj for k in ("video_id", "version", "sha256", "findings")) \
            or not isinstance(obj["findings"], list):
        return None, "missing_fields"
    return obj, None


def matches_request(obj, request):
    """파싱된 응답이 이 요청의 영상·버전·파일 지문에 대한 것인지."""
    sha = obj.get("sha256")
    return (obj.get("video_id") == request["video_id"] and obj.get("version") == request["version"]
            and isinstance(sha, str) and sha.lower() == request["sha256"])


def is_valid_output(output, request=None):
    """어떤 입력에도 예외를 내지 않는다."""
    try:
        obj, error = parse_response(output)
        return not error and (request is None or matches_request(obj, request))
    except Exception:  # noqa: BLE001 - 검사기는 실패를 False 로만 알린다
        return False


def output_validator(request=None):
    def validate(output):
        return is_valid_output(output, request)

    return validate
