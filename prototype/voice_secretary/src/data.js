// 자료층: 공개 저장소 로드맵을 읽기 전용 GET 1회로 읽는다. 못 읽거나 낡으면 그대로 드러낸다. 비공개 값은 이 층에 붙이지 않는다.
"use strict";
globalThis.VS = globalThis.VS || {};
(function () {
  const SRC = "https://raw.githubusercontent.com/lsyzxc123-tech/ai-hq/main/roadmap.md";
  const SAMPLE = { asOf: "예시", steps: [["예시 1단계", "done", 100], ["예시 2단계", "now", 0], ["예시 3단계", "todo", 0]], pct: 40,
    rows: [["예시 사업 A", 40, "예시 2단계", "예시 다음 일"], ["예시 사업 B", 70, "예시 4단계", "예시 다음 일"]], read: "sample", ageH: 0 };
  let D = { read: "loading", steps: [], rows: [], pct: null, asOf: null, ageH: null };

  function parseRoadmap(md) {
    const m = md.match(/마지막 갱신: \*\*(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d) KST\*\*/);
    if (!m) throw new Error("갱신 시각을 못 찾음");
    const asOf = `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]} KST`;
    const ageH = (Date.now() - Date.parse(`${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:00+09:00`)) / 36e5;
    const line = md.split("\n").find(l => l.startsWith("**A1 서버 이전**"));
    if (!line) throw new Error("서버 이전 줄을 못 찾음");
    const steps = line.split("·").slice(1).join("·").split("→").map(x => x.match(/(✅|▶|⬜|🔄)\s*\d+\.\s*(.+?)\s+(\d+)%/)).filter(Boolean)
      .map(x => [x[2], x[1] === "✅" ? "done" : x[1] === "▶" ? "now" : "todo", +x[3]]);
    if (!steps.length) throw new Error("단계를 못 읽음");
    const L = md.split("\n"), i = L.findIndex(l => l.startsWith("| 프로젝트 | 진행률"));
    const rows = [];
    for (let j = i + 2; j < L.length && L[j].startsWith("|"); j++) {
      const c = L[j].split("|").map(x => x.trim()); const p = (c[2] || "").match(/(\d+)%/);
      if (p) rows.push([c[1], +p[1], (c[3] || "").replace(/\s*\(\d+%\)\s*$/, ""), (c[5] || "").replace(/\s*\(너\)\s*$/, "")]);
    }
    const doneN = steps.filter(s => s[1] === "done").length;
    return { read: "ok", asOf, ageH, steps, rows, pct: Math.round(100 * doneN / steps.length) };
  }
  async function load() {
    try { const r = await fetch(SRC, { cache: "no-store" }); if (!r.ok) throw new Error("HTTP " + r.status); D = parseRoadmap(await r.text()); }
    catch (e) { D = { read: "fail", steps: [], rows: [], err: String(e.message || e).slice(0, 60) }; }
    return D;
  }
  // 로컬 모드: 대표 PC 의 local_server.py 가 준 /api/state (같은 주소에서만). 파일로 열었거나 서버가 없으면 null.
  let L = null, Lsig = "";
  async function loadLocal(fresh) {
    if (!/^https?:$/.test(location.protocol) || !/^(127\.0\.0\.1|localhost)$/.test(location.hostname)) return null;
    try {
      const r = await fetch("/api/state" + (fresh ? "?fresh=1" : ""), { cache: "no-store" }); const j = await r.json();
      L = j && j.source === "local" ? j : { gh: "error", progress: null, progressErr: "read_failed", generatedAt: Date.now() };
    } catch (e) { L = { gh: "error", progress: null, progressErr: "no_server", generatedAt: Date.now() }; }
    const sig = JSON.stringify([L.progress, L.brain, L.brainWhy, L.gh, L.progressErr, L.links]);
    L.changed = sig !== Lsig; Lsig = sig;  // 바뀐 게 없으면 화면을 다시 그리지 않는다
    return L;
  }
  // 맨 위 '지금 네 차례' 한 줄. 요약이 오래됐으면 '할 일 없음'이라고 말하지 않고 언제 자료인지 먼저 밝힌다.
  const AGE_OLD = 120, AGE_STALE = 360;  // 분: 2시간 넘으면 회색, 6시간 넘으면 빨강
  function ageWord(m) { return m == null ? "시각 모름" : m < 2 ? "방금" : m < 120 ? m + "분 전" : Math.round(m / 60) + "시간 전"; }
  function ageLevel(m) { return m == null || m > AGE_STALE ? "bad" : m > AGE_OLD ? "old" : "ok"; }
  function turnLine(P, m) {
    const cut = (x, n) => { x = String(x || "").trim(); return x.length > n ? x.slice(0, n - 1) + "…" : x; };
    if (!P) return { text: "요약을 못 읽었어 · 할 일이 있는지 몰라, 채팅에서 확인해줘", level: "bad", n: null };
    const ap = P.approvals || [], td = (P.todo_ceo || []).filter(x => x.now !== false && x.now !== "false"), n = ap.length + td.length;
    const first = ap.length ? ap[0].title : td.length ? td[0].what : "", lv = ageLevel(m), when = ageWord(m);
    if (lv !== "ok") return { text: `요약 ${when} 기준 · 그 뒤 카드는 못 봤어, 채팅 확인${n ? " · 그때 네 차례 " + n + "건" : ""}`, level: lv, n };
    if (n) return { text: `네 차례 ${n}건 · ${cut(first, 34)}`, level: "go", n };
    const nx = (P.upcoming || [])[0];
    return { text: `지금 네가 할 건 없어 (${when} 기준)${nx ? " · 다음: " + cut(nx.what, 20) + " " + cut(nx.when, 14) : ""}`, level: "ok", n: 0 };
  }
  const progressAgeMin = () => L && L.progress && Date.parse(L.progress.asOf.replace(" KST", "+09:00").replace(" ", "T")) ? Math.max(0, Math.round((Date.now() - Date.parse(L.progress.asOf.replace(" KST", "+09:00").replace(" ", "T"))) / 60000)) : null;
  const localAgeMin = () => L && L.generatedAt ? Math.max(0, Math.round((Date.now() - L.generatedAt) / 60000)) : null;
  function kst(s) { const m = String(s || "").match(/(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d)/); return m ? Date.parse(`${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:00+09:00`) : null; }
  // 승인 대기 카드 요약: 만료된 것은 빼고 급한 순. 요약 파일이 없으면 null(모름). 안내용이며 승인의 근거가 아니다.
  function approvals() {
    if (!L || !L.progress) return null;
    const now = Date.now();
    return (L.progress.approvals || []).filter(a => { const e = kst(a.expires); return !(e && e < now); })
      .sort((a, b) => (+a.urgency || 9) - (+b.urgency || 9) || (kst(a.expires) || 9e15) - (kst(b.expires) || 9e15));
  }
  // 어려운 이름 앞에 쉬운 뜻을 붙인다(처음 한 번만, 이미 뜻이 붙어 있으면 그대로).
  const GLOSS = { E4: "서버 자동 실행기 시험", C2: "격리 시험", C3: "제한 시범", C4: "전면 운영" };
  function plain(t) {
    t = String(t == null ? "" : t); const used = {};
    t = t.replace(/E4\s*서버 자동 실행기(?!\s*시험)/g, "서버 자동 실행기(E4)");
    return t.replace(/(^|[^A-Za-z0-9(])(E4|C2|C3|C4)(?![A-Za-z0-9])(?!\s*\()/g, (m, a, k) => used[k] || t.indexOf(GLOSS[k]) >= 0 ? m : (used[k] = 1, `${a}${GLOSS[k]}(${k})`));
  }
  // 문장 끝 '야' 앞에 받침이 있으면 '이야'
  const ya = t => { t = String(t).replace(/[)\s]+$/, ""); const c = t.slice(-1).charCodeAt(0); return (c >= 0xAC00 && c <= 0xD7A3 && (c - 0xAC00) % 28 === 0) ? t + "야" : t + "이야"; };
  const unparen = t => String(t || "").replace(/\s*[(（]([^)）]*)[)）]/g, " · $1").replace(/\s+/g, " ").trim();
  // 머리(Claude Code) 질문: 이 PC 서버가 켜 둔 경우에만. 답 글자만 받는다(읽기). 승인 전엔 서버가 404 를 돌려준다.
  const links = () => (L && L.links) || null;
  async function fetchFile(i) {
    const r = await fetch("/api/file?i=" + encodeURIComponent(i), { headers: { "X-Ask-Token": L.askToken } });
    if (!r.ok) throw new Error("file " + r.status);
    return r.text();
  }
  const brainOn = () => !!(L && L.brain && L.askToken);
  const brainUse = () => ({ used: (L && L.brainUsed) || 0, cap: (L && L.brainCap) || 0, version: (L && L.version) || "" });
  const brainWhy = () => (L && L.brainWhy) || "";
  async function askBrain(text, hist) {
    const r = await fetch("/api/ask?q=" + encodeURIComponent(text) + "&h=" + encodeURIComponent(JSON.stringify((hist || []).slice(-4))), { headers: { "X-Ask-Token": L.askToken } });
    if (!r.ok) throw new Error("brain " + r.status);
    return r.json();
  }
  // ── 이 PC 브라우저에만 저장하는 메모·화면 설정. 서버·GitHub 로 안 나간다. 정해진 키 두 개만. ──
  const ST = (() => { try { return globalThis.localStorage; } catch (e) { return null; } })();
  const KEYS = ["vs_memo_v1", "vs_prefs_v1"];
  const rd = (k, d) => { try { return KEYS.includes(k) && ST ? (JSON.parse(ST.getItem(k)) || d) : d; } catch (e) { return d; } };
  const wr = (k, v) => { try { if (KEYS.includes(k) && ST) ST.setItem(k, JSON.stringify(v)); } catch (e) { /* 저장 못 해도 화면은 돌아가게 */ } };
  const SECRETISH = /(비밀번호|비번|패스워드|password|passwd|토큰|token|api[_-]?key|secret|ghp_|github_pat_|sk-[A-Za-z0-9]|[A-Za-z0-9+\/_-]{32,}|\d{6,})/i;
  const memoList = () => (rd("vs_memo_v1", []) || []).filter(m => m && typeof m.text === "string").slice(0, 50);
  const memoSave = l => wr("vs_memo_v1", l.slice(0, 50));
  const memoAdd = t => { const l = memoList(); l.push({ text: String(t).slice(0, 200), done: false, at: Date.now() }); memoSave(l); };
  const memoDone = i => { const l = memoList(); if (l[i]) { l[i].done = !l[i].done; memoSave(l); } };
  const memoDel = i => { const l = memoList(); l.splice(i, 1); memoSave(l); };
  const PREF_DEF = { zoom: "m", hidden: [], rate: "m" };
  const prefs = () => { const p = rd("vs_prefs_v1", {}) || {}; return { zoom: ["s", "m", "l", "xl"].includes(p.zoom) ? p.zoom : "m", hidden: Array.isArray(p.hidden) ? p.hidden.filter(x => PANELS.includes(x)) : [], rate: ["slow", "m", "fast"].includes(p.rate) ? p.rate : "m" }; };
  const PANELS = ["sumHud", "resHud", "jobsHud", "memoHud", "lightsHud", "apprHud"];
  const prefSet = p => wr("vs_prefs_v1", p);
  VS.data = {
    memoList, memoAdd, memoDone, memoDel, looksSecret: t => SECRETISH.test(String(t)), prefs, prefSet, PANELS, sig: () => Lsig,
    brainOn, brainWhy, brainUse, askBrain, links, fetchFile,
    plain, unparen, ya,
    kst, approvals,
    loadLocal, local: () => L, localAgeMin, progressAgeMin, turnLine, ageWord, ageLevel,
    SRC, SAMPLE, parseRoadmap, load,
    get: () => D, set: x => { D = x; },
    stale: () => D.ageH != null && D.ageH > 72,
    aging: () => D.ageH != null && D.ageH > 24,
    ageText: () => D.ageH == null ? "" : D.ageH < 1 ? "방금" : D.ageH < 48 ? Math.round(D.ageH) + "시간 전" : Math.round(D.ageH / 24) + "일 전",
  };
})();
