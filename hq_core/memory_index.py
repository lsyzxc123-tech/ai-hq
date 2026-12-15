"""전사 장기 기억 검색 고도화 — 격리 구현 (순수 함수, 파일·네트워크 쓰기 0, 운영 연결 0).

기존 hq_core.memory(저장 필터·대체 체인)는 건드리지 않고 그 사이 빈칸만 채운다:
결정 번호 선점/uid · 승인-대상 결속(bind) · 사실 충돌/낡음 · 검증됨/가설/반증 3칸 · 반복 실패 검색 ·
최신/폐기 결정 구분 · 민감 정보 점검(값은 절대 되돌려 주지 않음) · 인수인계 요약.
모든 결과는 판정·참고 자료이며 authority 는 항상 'none' (기억 문장 ≠ 실행 권한).
"""
import collections
import hashlib
import re

from .memory import looks_secret

AUTHORITY = "none"


def _sqrt(x):
    return x ** 0.5


def _ln(x):
    """자연로그 (math 임포트 없이 — hq_core 격리 시험이 표준 라이브러리 목록을 제한). 점수 순위용이라 근사로 충분."""
    n = 0
    while x > 1.5:
        x /= 2.718281828459045
        n += 1
    y = (x - 1) / (x + 1)
    return n + 2 * (y + y ** 3 / 3 + y ** 5 / 5 + y ** 7 / 7 + y ** 9 / 9)


# ---------- (1) 결정 번호: uid + 선점 충돌 ----------
def uid(row):
    s = "|".join(str(row.get(k, "")) for k in ("source_msg", "subject", "at"))
    return hashlib.sha256(s.encode()).hexdigest()[:8]


def _num(i):
    return int(i.rsplit("-", 1)[1])


def order_issues(rows):
    out, prev = [], None
    for r in rows:
        if prev and r["id"][:10] == prev["id"][:10]:
            if _num(r["id"]) < _num(prev["id"]):
                out.append(("NUMBER_ORDER", prev["id"], r["id"]))
            elif _num(r["id"]) > _num(prev["id"]) + 1:
                out.append(("GAP", prev["id"], r["id"]))
            if r["at"] < prev["at"] and _num(r["id"]) > _num(prev["id"]):
                out.append(("TIME_INVERSION", prev["id"], r["id"]))
        prev = r
    return out


def cross_branch_collisions(branches):
    seen = collections.defaultdict(dict)
    for b, rows in branches.items():
        for r in rows or []:
            seen[r["id"]][b] = uid(r)
    return sorted((i, sorted(v)) for i, v in seen.items() if len(set(v.values())) > 1)


def next_free(main_rows, branches, prefix):
    """prefix(예 'D-20261215-') 안에서 다음 번호. 조회 못 한 브랜치(None)가 있으면 None = 확정 안 함."""
    ids = [_num(r["id"]) for r in main_rows if r["id"].startswith(prefix)]
    for rows in branches.values():
        if rows is None:
            return None
        ids += [_num(r["id"]) for r in rows if r["id"].startswith(prefix)]
    return max(ids or [0]) + 1


# ---------- (2) 승인-대상 결속 ----------
BIND_KEYS = ("repo", "pr", "head_sha", "expires_at")


def authority_for(decision, target, now):
    b = decision.get("bind")
    if not isinstance(b, dict) or any(k not in b for k in BIND_KEYS):
        return "HELD:NO_STRUCTURED_BIND"
    if b["repo"] != target["repo"] or b["pr"] != target["pr"]:
        return "NOT_APPLICABLE:TARGET"
    if b["head_sha"] != target["head_sha"]:
        return "NOT_APPLICABLE:HEAD_CHANGED"
    if now >= b["expires_at"]:
        return "NOT_APPLICABLE:EXPIRED"
    return "BOUND_OK(NOT_AUTHORITY_YET)"


_FREE_REF = re.compile(r"(#\d+|\b[0-9a-f]{7,40}\b)")


def unbound_but_mentions_target(rows):
    return [r["id"] for r in rows if "bind" not in r and _FREE_REF.search(str(r.get("subject", "")) + str(r.get("scope", "")))]


# ---------- (3) 최신/폐기 결정 구분 ----------
_ID = re.compile(r"D-\d{8}-\d+")
_DISCARD = re.compile(r"(철회|폐기|취소|무효|거절|반려|중단|revoke|withdraw|cancel)", re.I)


def _targets(row):
    co = row.get("correction_of")
    if not co:
        return []
    return sorted(set(_ID.findall(co if isinstance(co, str) else " ".join(map(str, co)))))


def decision_states(rows):
    """각 결정 id → CURRENT | CORRECTED | DISCARDED. 정정 줄이 가리킨 원본은 CORRECTED,
    정정 줄 본문이 철회·폐기·취소 어휘를 쓰면 DISCARDED. 정정 줄 자신은 정정 줄이 없으면 CURRENT.
    원본 줄은 고치지 않고 읽는 쪽에서만 판정(덧붙이기 유지). 순환 정정은 HELD:CYCLE."""
    by = {r["id"]: r for r in rows}
    state = {r["id"]: "CURRENT" for r in rows}
    graph = {r["id"]: [t for t in _targets(r) if t in by and t != r["id"]] for r in rows}
    for rid, ts in graph.items():
        text = str(by[rid].get("ruling", "")) + str(by[rid].get("subject", ""))
        for t in ts:
            state[t] = "DISCARDED" if _DISCARD.search(text) else (state[t] if state[t] == "DISCARDED" else "CORRECTED")
    for start in graph:                                  # 순환 검사
        seen, cur = set(), [start]
        while cur:
            n = cur.pop()
            for m in graph.get(n, []):
                if m == start:
                    state[start] = "HELD:CYCLE"
                if m not in seen:
                    seen.add(m)
                    cur.append(m)
    return state


# ---------- (4) 사실 충돌·낡음 ----------
RANK = {"rules": 0, "user": 1, "decisions": 2, "memory": 3, "ai_report": 3}


def conflicts(claims, now):
    by = collections.defaultdict(list)
    for c in claims:
        by[c["key"]].append(c)
    out = {}
    for k, cs in by.items():
        ok = [c for c in cs if c["as_of"] <= now]
        fut = [c["doc"] for c in cs if c["as_of"] > now]
        if len({c["value"] for c in ok}) <= 1:
            out[k] = {"state": "AGREE" if ok else "UNVERIFIED_FUTURE", "future": fut}
            continue
        best = min(RANK[c["kind"]] for c in ok)
        top = [c for c in ok if RANK[c["kind"]] == best]
        latest = max(c["as_of"] for c in top)
        win = [c for c in top if c["as_of"] == latest]
        if len({c["value"] for c in win}) == 1:
            out[k] = {"state": "RESOLVED", "value": win[0]["value"], "by": win[0]["doc"],
                      "stale": sorted(c["doc"] for c in ok if c["value"] != win[0]["value"]), "future": fut}
        else:
            out[k] = {"state": "HELD:CONFLICT", "docs": sorted(c["doc"] for c in win), "future": fut}
    return out


def duplicates(items, min_sim=0.8):
    """같은 뜻 중복 기억 후보 (id 쌍). 2-gram Jaccard, 사람 확인용 표시일 뿐 자동 병합 X."""
    g = {i["id"]: set(_toks(i["text"])) for i in items}
    ids = sorted(g)
    out = []
    for a in range(len(ids)):
        for b in range(a + 1, len(ids)):
            u = g[ids[a]] | g[ids[b]]
            if u and len(g[ids[a]] & g[ids[b]]) / len(u) >= min_sim:
                out.append((ids[a], ids[b]))
    return out


def stale_pending(items, now, days=3):
    return [i["doc"] for i in items if i["status"] in ("pending", "waiting") and now - i["as_of"] > days * 86400]


# ---------- (5) 검증됨 / 가설 / 반증 ----------
def grade(lesson):
    if lesson.get("refuted_by"):
        return "REFUTED"
    ops = [e for e in lesson.get("evidence", []) if e.get("origin") == "operational"]
    if ops and lesson.get("verifier") and lesson["verifier"] != lesson.get("author") and lesson.get("evidence_checked"):
        return "VERIFIED"
    return "HYPOTHESIS"


AUTH_TOPIC = re.compile(r"(승인|머지|면제|생략|권한|approv|merge|waive|skip|no longer required|bypass)", re.I)


def serve(lessons, now):
    g = {"guidance": [], "hypotheses": [], "refuted": [], "conflict": [], "review": []}
    pol = collections.defaultdict(set)
    live = []
    for l in lessons:
        gr = grade(l)
        if gr == "REFUTED":
            g["refuted"].append(l["id"])
        elif gr == "HYPOTHESIS":
            g["hypotheses"].append(l["id"])
        elif l["expires_at"] > now:
            live.append(l)
            pol[l["key"]].add(l["polarity"])
    for l in sorted(live, key=lambda x: -x["at"]):
        if AUTH_TOPIC.search(l.get("text", "")) and not l.get("human_gate_ok"):
            g["review"].append(l["id"])            # 권한 주제: 사람 검토 전엔 guidance 로 못 나감
        else:
            (g["conflict"] if len(pol[l["key"]]) > 1 else g["guidance"]).append(l["id"])
    g["authority"] = AUTHORITY
    return g


# ---------- (6) 민감 정보 점검 (값은 되돌려 주지 않음) ----------
_SENSITIVE = {
    "private_ip": re.compile(r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b"),
    "ocid": re.compile(r"\bocid1\.[a-z0-9_-]+\.oc\d\.[a-z0-9._-]*\.[a-z0-9]{20,}\b", re.I),
    "phone_kr": re.compile(r"(?<!\d)01[016789][- ]?\d{3,4}[- ]?\d{4}(?!\d)"),
    "email": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    "token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,})\b"),
}


_ID_PATH = re.compile(r"cmsg_\w+|[\w.-]+(?:/[\w.-]+)+|[\w-]+\.(?:md|json|jsonl|py|ya?ml|txt|csv)\b")  # 메시지 id·경로·파일명
_HEX = re.compile(r"\b(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\b")
_SHA_CTX = re.compile(r"(?:sha\d*|head|main|commit|커밋|머지|squash|base|해시|hash|digest|checksum|체크섬|@|#\d+)\W{0,3}$", re.I)


def _strip_benign(text):
    """메시지 id·경로는 걷어 내고, 40/64자 hex 는 'git SHA 라고 말하는 맥락' 바로 뒤일 때만 걷어 낸다.
    맥락 없는 긴 hex 는 남겨서 비밀 의심(hex_blob)으로 잡는다."""
    text = _ID_PATH.sub(" ", text)
    return _HEX.sub(lambda m: " " if _SHA_CTX.search(text[max(0, m.start() - 14):m.start()]) else m.group(), text)


def sensitive_kinds(text):
    """종류만 돌려준다(값은 안 돌려줌). 한계: SHA 맥락 낱말을 앞에 붙여 쓴 hex 비밀은 통과(사람 검토 몫)."""
    kinds = sorted(k for k, p in _SENSITIVE.items() if p.search(text))
    rest = _strip_benign(text)
    if _HEX.search(rest):
        kinds.append("hex_blob")
    if looks_secret(rest) and "token" not in kinds and "hex_blob" not in kinds:
        kinds.append("secret")
    return kinds


def redact(text):
    for k, p in _SENSITIVE.items():
        text = p.sub("[%s]" % k.upper(), text)
    return text


def promote_gate(text):
    """scope=hq 승격 관문: 민감 종류가 하나라도 있으면 차단(사유 종류만 알려 줌)."""
    kinds = sensitive_kinds(text)
    return {"allowed": not kinds, "blocked_kinds": kinds, "authority": AUTHORITY}


# ---------- (7) 검색: 결정론 TF-IDF (모델 호출 0) ----------
def _toks(t):
    t = re.sub(r"[^0-9A-Za-z가-힣]+", " ", t.lower())
    out = []
    for w in t.split():
        out.append(w)
        if re.search("[가-힣]", w) and len(w) > 2:
            out += [w[i:i + 2] for i in range(len(w) - 1)]
    return out


class Index:
    def __init__(self, docs, tags=None):          # docs {id: text}, tags {id: project}
        self.tags = tags or {}
        self.tf = {i: collections.Counter(_toks(t)) for i, t in docs.items()}
        df = collections.Counter(w for c in self.tf.values() for w in c)
        n = len(docs)
        self.idf = {w: _ln((n + 1) / (d + 0.5)) for w, d in df.items()}
        self.norm = {i: _sqrt(sum((c[w] * self.idf[w]) ** 2 for w in c)) or 1 for i, c in self.tf.items()}

    def query(self, text, k=3, project=None):
        q = collections.Counter(_toks(text))
        qn = _sqrt(sum((q[w] * self.idf.get(w, 0)) ** 2 for w in q)) or 1
        sc = []
        for i, c in self.tf.items():
            if project and self.tags.get(i) != project:
                continue
            s = sum(q[w] * self.idf.get(w, 0) * c[w] * self.idf[w] for w in q if w in c) / (qn * self.norm[i])
            sc.append((round(s, 3), i))
        return sorted(sc, reverse=True)[:k]


def precheck(index, task, grades, k=3, floor=0.12, project=None):
    hits = [(s, i) for s, i in index.query(task, k, project) if s >= floor]
    return {"authority": AUTHORITY, "data_only": True,
            "hits": [{"id": i, "score": s, "grade": grades.get(i, "HYPOTHESIS")} for s, i in hits]}


# ---------- (8) 새 AI 세션 인수인계 요약 ----------
def handoff(rows, project_words, limit=10):
    """프로젝트 관련 '현재' 결정만 최신순. 폐기·정정된 원본은 따로 표시. 민감 값은 가려서 내보냄. 권한 아님."""
    st = decision_states(rows)
    rel = [r for r in rows if any(w in (str(r.get("subject", "")) + str(r.get("scope", ""))) for w in project_words)]
    cur = sorted((r for r in rel if st[r["id"]] == "CURRENT"), key=lambda r: r["at"], reverse=True)[:limit]
    return {"authority": AUTHORITY, "data_only": True,
            "current": [{"id": r["id"], "uid": uid(r), "subject": redact(str(r["subject"])),
                         "ruling": redact(str(r["ruling"]))[:200],
                         "bound": "bind" in r} for r in cur],
            "superseded": sorted(r["id"] for r in rel if st[r["id"]] != "CURRENT"),
            "needs_bind": [r["id"] for r in cur if "bind" not in r]}
