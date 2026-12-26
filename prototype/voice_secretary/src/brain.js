// 뜻 풀이층: 말(글자)을 받아 '응답 v1'을 돌려준다. 화면은 이 모양만 안다.
// 지금: 글자 규칙(조회 4개 + 거절) + 비서실장 모의 어댑터. 나중: 비서실장 스레드의 결과를 같은 모양으로 바꿔 끼운다(CONTRACT.md).
// 이 층은 읽기만 한다. 승인·삭제·결제·실행 통로는 없다.
"use strict";
globalThis.VS = globalThis.VS || {};
(function () {
  const KINDS = ["answer", "draft", "need_card", "show_cards", "refuse", "error"];
  const DENY = /(승인|허가|거절|보류|삭제|지워|폐기|결제|송금|주문|매수|매도|실행|머지|병합|배포|공개|전송|서명|켜줘|꺼줘|재시작)/;
  // '실행기 어디까지 왔어' 같은 상황 질문은 단어에 '실행'이 있어도 거절하지 않는다. 시키는 말투(해줘·눌러·지워…)가 섞이면 그대로 거절.
  const STATUSQ = /(어디까지|어디쯤|진행.*(상황|어때|됐)|상황.*(어때|알려))/;
  const IMPER = /(해줘|해라|할게(?!있|없|뭐|많|남)|하자|눌러|켜줘|꺼줘|지워|삭제해|결제해|보내|송금해|주문해|매수해|매도해|배포해|공개해|머지해|서명해)/;
  const UNSURE = /(왜|어케|어떻게|무슨|뭔데|뭐임|머임|뭐냐|뭐야$|달라|불가|막힌|못해|없는거지|없지\?|없나|얼른|빠르게|빨리|서둘|자도돼|중인게)/;
  const DRAFTISH = /(만들어줘|만들어|정리해줘|조사해줘|설계해줘|해줘)$|^지시[:：]?/;

  // 응답 v1 검사: 모르는 종류·빈 글·초안에 실행 표시가 붙은 응답은 버린다.
  function validate(r) {
    if (!r || r.v !== 1 || !KINDS.includes(r.kind) || typeof r.text !== "string" || !r.text) return false;
    if (typeof r.mock !== "boolean" || !Array.isArray(r.sources)) return false;
    if (r.kind === "draft" || r.kind === "need_card") { if (r.executed === true) return false; if (r.mock !== true && r.mock !== false) return false; }
    if (r.kind === "show_cards" && !(Array.isArray(r.cards) && r.cards.length)) return false;
    if (r.kind === "draft" && !(r.draft && Array.isArray(r.draft.tasks))) return false;
    return true;
  }
  const R = (kind, text, extra) => Object.assign({ v: 1, kind, text, sources: [], mock: false }, extra || {});
  const src = () => { const D = VS.data.get(); return D.read === "ok" ? [{ label: "공개 로드맵", asOf: D.asOf, stale: VS.data.stale() }] : D.read === "sample" ? [{ label: "예시 자료", asOf: "예시", stale: false }] : []; };
  const note = () => { const D = VS.data.get(); return D.read === "ok" ? ` (공개 로드맵 ${D.asOf} 기준${VS.data.stale() ? ", 낡은 자료야" : D.ageH > 2 ? ", " + Math.round(D.ageH) + "시간 전 값이라 최신이 아닐 수 있어" : ""})` : D.read === "sample" ? " (예시 자료야)" : ""; };

  // 비서실장 보고(prototype/chief_flow report 모양) → 응답 v1. 모의: 실제 연결 0.
  function fromChiefReport(rep, mock) {
    const cards = Array.isArray(rep["승인 필요"]) ? rep["승인 필요"] : [];
    const text = `${rep["한 일"] || "지시를 받았어"}. 실제 실행은 안 했어.` + (cards.length ? ` 승인이 필요한 일 ${cards.length}개는 채팅 결정 카드로 올려야 해.` : "");
    return R(cards.length ? "need_card" : "draft", text, {
      mock: !!mock, executed: false,
      draft: { title: String(rep["목표"] || "지시 초안"), tasks: cards.map(c => ({ text: String(c["대상"] || ""), grade: String(c["등급"] || "") })) },
      card: cards.length ? { reason: "승인 필요 업무 " + cards.length + "개" } : undefined,
    });
  }
  // 모의 보고: 비서실장 연결 전 자리 표시. 실제 연결 때 이 함수만 교체.
  function mockChief(text) {
    const risky = /(키|폐기|삭제|정리)/.test(text);
    return fromChiefReport({ "목표": text.slice(0, 40), "한 일": risky ? "업무 1개로 나눴고 승인이 필요한 업무가 있어" : "업무 3개로 나눴어",
      "승인 필요": risky ? [{ task: "t1", "대상": text.slice(0, 30), "등급": "S" }] : [] }, true);
  }

  // 로컬 모드 답: 이 PC 의 진행 요약 파일(비공개 보관함의 요약 파일)을 읽은 값. 읽기 전용, 승인·실행의 근거가 아님.
  const CARDNOTE = "채팅 결정 카드는 이 화면이 아직 직접 못 읽어.";
  const eun = w => { const c = String(w).trim().slice(-1).charCodeAt(0); return c >= 0xAC00 && c <= 0xD7A3 && (c - 0xAC00) % 28 === 0 ? "는" : "은"; };
  const cut = (x, n) => { x = String(x || "").trim(); return x.length > n ? x.slice(0, n - 1) + "…" : x; };
  function ageNote(m) { if (m == null) return ""; const t = m < 2 ? "방금" : m < 120 ? m + "분 전" : Math.round(m / 60) + "시간 전"; return ` (요약은 ${t} 기준${m > 360 ? ", 낡았을 수 있어" : ""})`; }
  function whyNoProgress() {
    const L = VS.data.local();
    if (!L) return "이 파일은 로컬 서버 없이 열려서 비공개 요약을 못 읽어. start.bat 으로 열어줘";
    if (L.gh === "missing") return "이 PC에 gh가 없어서 비공개 요약을 못 읽어";
    if (L.gh === "no_login") return "gh 로그인이 안 돼 있어서 비공개 요약을 못 읽어";
    if (L.progressErr === "no_access") return "gh 로그인은 됐는데 이 계정으로는 비공개 보관함이 안 보여. 계정이 맞는지 확인해줘";
    if (L.progressErr === "not_found") return "보관함은 보이는데 진행 요약 파일이 아직 없어";
    if (L.progressErr === "no_server") return "로컬 서버가 응답이 없어";
    return "진행 요약을 읽지 못했어";
  }
  const hasP = () => { const L = VS.data.local(); return !!(L && L.progress); };
  // 요약이 공개 로드맵보다 새것이면 요약을 먼저 쓴다.
  function progFresher() { if (!hasP()) return false; const D = VS.data.get(); const pm = VS.data.progressAgeMin(); return D.read !== "ok" || (pm != null && pm < D.ageH * 60); }
  const lsrc = () => { const L = VS.data.local(); return L && L.progress ? [{ label: "진행 요약(이 PC 조회)", asOf: L.progress.asOf, stale: (VS.data.progressAgeMin() || 0) > 360 }] : []; };
  const PL = VS.data.plain;
  const age1 = () => ageNote(VS.data.progressAgeMin());
  // 요약이 2시간 넘게 낡았으면 '없어'라고 단정하지 않도록 답 앞에 언제 자료인지 붙인다.
  function oldNote() { const L = VS.data.local(), t = L && L.progress && VS.data.kst(L.progress.asOf), m = t ? Math.max(0, Math.round((Date.now() - t) / 60000)) : null; return m != null && m > 120 ? `요약이 ${VS.data.ageWord(m)} 기준이야, 그 뒤 생긴 건 못 봤어. ` : ""; }
  function mineAnswer(asked) {
    const L = VS.data.local(), P = L && L.progress;
    if (!P) return R("answer", `비공개 요약을 못 읽었어. ${whyNoProgress()}.`);
    const todo = P.todo_ceo.slice(0, 2).map(x => PL(cut(x.what, 40)));
    const approving = /(승인|카드|결정)/.test(asked || "");
    return R("answer", oldNote() + (todo.length ? `대표가 할 일은 ${todo.join(", ")}${P.todo_ceo.length > 2 ? " 등 " + P.todo_ceo.length + "건" : ""}이야. 자세한 건 오른쪽 칸을 봐.` + (approving ? " " + CARDNOTE + " 승인은 채팅 카드에서만 눌러." : "") : "요약에는 대표가 할 일이 없어." + (approving ? " " + CARDNOTE : "")), { sources: lsrc() });
  }
  // 승인 대기 카드 보여 주기: 화면이 카드를 크게 띄운다(안내만). 승인은 채팅의 진짜 카드에서만.
  function cardsAnswer() {
    const list = VS.data.approvals();
    if (list === null) return R("answer", `${CARDNOTE} 승인 카드 요약도 ${whyNoProgress()}. 채팅에서 직접 확인해줘.`);
    if (!list.length) return R("answer", `${oldNote()}요약에 적힌 승인 대기 카드는 없어. ${CARDNOTE} 채팅에서도 한 번 확인해줘.`, { sources: lsrc() });
    return R("show_cards", `승인 대기 카드가 ${list.length}건 있어. 급한 것부터 한 장씩 보여 줄게. 승인은 이 화면에서 안 되고 채팅의 진짜 카드에서만 눌러.`, { cards: list, sources: lsrc() });
  }
  function suggestAnswer() {
    const P = VS.data.local() && VS.data.local().progress;
    if (!P || !(P.suggest || []).length) return R("answer", "추천 목록이 아직 없어." + (P ? "" : " " + whyNoProgress() + "."));
    return R("answer", "할 게 없으면 " + P.suggest.slice(0, 2).map(x => PL(cut(x.what, 40))).join(", ") + " 정도가 있어.", { sources: lsrc() });
  }
  // 날짜를 묻는 말은 요약의 '앞으로' 목록에서 바로 답한다. 항목 하나가 분명히 맞을 때만 답하고, 애매하면(여러 개가 비슷하거나 하나도 안 맞으면) null → 머리로 넘긴다.
  function dateAnswer(text) {
    const P = VS.data.local() && VS.data.local().progress;
    if (!P || !(P.upcoming || []).length || !/(언제|며칠|몇일|날짜|예정|일정)/.test(text)) return null;
    const q = text.replace(/[^가-힣A-Za-z0-9]+/g, "").toLowerCase();
    const toks = w => (String(w).match(/[가-힣A-Za-z0-9]{2,}/g) || []).map(x => x.toLowerCase());
    const scored = P.upcoming.map(u => { const t = toks(u.what), hit = t.filter(x => q.includes(x)).length; return { u, n: hit, need: Math.min(2, t.length) }; }).filter(x => x.n >= x.need && x.n > 0);
    if (scored.length !== 1) return null;  // 0개 또는 2개 이상이면 확신 못 함
    const best = scored[0].u, others = P.upcoming.filter(u => u !== best);
    if (others.some(o => { const t = toks(o.what); return t.length && t.every(x => q.includes(x)); })) return null;  // 다른 항목도 통째로 들어 있으면 애매
    if (!/\d/.test(best.when || "")) return null;
    return R("answer", `${cut(PL(best.what), 30)}${eun(best.what)} ${VS.data.ya(VS.data.unparen(best.when))}.`, { sources: lsrc() });
  }
  // '○○ 어디까지 왔어' 는 요약의 '하는 중' 항목 하나가 분명히 맞을 때만 그 줄을 그대로 읽어 준다(0초). 애매하면 null → 다른 답/머리로.
  function doingAnswer(text) {
    const P = VS.data.local() && VS.data.local().progress;
    if (!P || !(P.doing || []).length || !/(어디까지|어디쯤|진행.*(상황|어때|됐)|지금.*(상황|어때))/.test(text)) return null;
    const q = text.replace(/[^가-힣A-Za-z0-9]+/g, "").toLowerCase();
    const toks = w => (String(w).match(/[가-힣A-Za-z0-9]{2,}/g) || []).map(x => x.toLowerCase());
    const hit = P.doing.filter(x => { const t = toks(x.name); return t.length && t.filter(w => q.includes(w)).length >= Math.min(2, t.length); });
    if (hit.length !== 1 || !hit[0].where) return null;
    const x = hit[0];
    return R("answer", `${cut(x.name, 30)}${eun(x.name)} 지금 ${cut(x.where, 80)}${x.next ? ", 다음은 " + VS.data.ya(cut(x.next, 40)) : ""}.`, { sources: lsrc() });
  }
  // 자주 묻는 '뭘 하면 좋을까' 는 머리 없이 정리된 자료로 바로 답한다(0초, 비용 0).
  function nextAnswer() {
    const P = VS.data.local() && VS.data.local().progress, c = P && (P.next_candidates || []).find(x => x.recommend === "true" || x.recommend === true);
    if (!c) return null;
    return R("answer", `추천 하나: ${PL(cut(c.what, 60))}. 이유: ${cut(c.why, 60)}. 대표가 할 일: ${cut(c.who, 40)}.`, { sources: lsrc() });
  }
  function serverFromProgress() {
    const P = VS.data.local().progress, st = P.stages || [];
    if (st.length) {
      const doing = st.find(x => x.state === "doing"), done = st.filter(x => x.state === "done"), wait = st.filter(x => x.state === "wait");
      const nm = x => (x.plain ? x.plain + "(" + x.name + ")" : PL(x.name));
      return R("answer", `${done.length ? done.map(nm).join(", ") + " 끝, " : ""}${doing ? "지금 " + nm(doing) + (doing.note ? ", " + cut(doing.note, 30) : "") : "진행 중인 단계가 없어"}${wait.length ? ", 그다음 " + wait.map(nm).join(", ") + " 순서" : ""}야.`, { sources: lsrc() });
    }
    const hit = P.doing.filter(x => /서버|이전|E[0-9]|C[0-9]/i.test(x.name + x.where));
    if (!hit.length) return null;
    const x = hit[0];
    return R("answer", PL(`${cut(x.name, 30)}${eun(x.name)} 지금 ${cut(x.where, 40)}, 다음은 ${VS.data.ya(cut(x.next, 40) || "적힌 게 없어")}.`), { sources: lsrc() });
  }
  function workingAnswer() {
    const L = VS.data.local(), P = L && L.progress;
    if (P && P.doing.length) return R("answer", `지금 ${P.doing.length}가지를 하고 있어. 가장 앞은 ${PL(cut(P.doing[0].name, 30))}${eun(P.doing[0].name)} ${VS.data.ya(PL(cut(P.doing[0].where, 40)))}. 나머지는 왼쪽 칸을 봐.`, { sources: lsrc() });
    const D = VS.data.get(); if (D.read !== "ok" && D.read !== "sample") return null;
    return R("answer", "공개 로드맵 기준으로 말할게. " + D.rows.slice(0, 2).map(r => `${r[0]}${eun(r[0])} 지금 ${cut(r[2], 40)}`).join(". ") + "." + note(), { sources: src() });
  }


  // ── 대표 메모·화면 설정: 이 PC 브라우저에만 저장, 본사 지시·승인 아님. 정해진 말과 목록만 받는다(머리가 만든 글은 여기로 안 옴). ──
  const STOP = new Set(["메모", "할일", "일에", "목록", "완료", "끝냈어", "끝났어", "다했어", "체크", "해줘", "해", "줘", "지워줘", "삭제", "지워", "빼줘", "없애", "에서", "의", "를", "을", "은", "는", "이", "가", "내일"]);
  function pickMemo(text, list) {
    const toks = text.split(/[^가-힣A-Za-z0-9]+/).filter(w => w.length >= 2 && !STOP.has(w));
    let best = -1, score = 0;
    list.forEach((m, i) => { const n = toks.filter(w => m.text.includes(w)).length; if (n > score) { score = n; best = i; } });
    return best;
  }
  const SRC_MEMO = () => ({ sources: [{ label: "이 PC 메모 · 본사 지시 아님", asOf: "", stale: false }] });
  function memoCmd(text, t) {
    const hasMemo = /(메모|할일목록)/.test(t), addTrig = /(할일|메모)(에|로)?(넣|추가|적|기록|저장|올려|등록)/.test(t) || /메모해/.test(t);
    if ((!hasMemo && !addTrig) || /(칸|패널)/.test(t)) return null;
    const list = VS.data.memoList();
    if (/(메모|할일목록).*(뭐|보여|읽어|알려|있)/.test(t) && !addTrig) {
      const open = list.filter(m => !m.done);
      return R("answer", open.length ? "메모 " + open.length + "개야: " + open.slice(0, 4).map(m => cut(m.text, 24)).join(", ") + "." : "메모가 비어 있어.", SRC_MEMO());
    }
    if (/(완료|끝냈|끝났|다했|체크)/.test(t) && hasMemo) {
      const i = pickMemo(text, list);
      return i < 0 ? R("answer", "어떤 메모인지 못 찾았어. 메모 칸에서 직접 눌러도 돼.") : R("answer", (list[i].done ? "메모를 다시 열었어: " : "메모를 완료로 바꿨어: ") + cut(list[i].text, 24), Object.assign({ act: { type: "memo", op: "done", i } }, SRC_MEMO()));
    }
    if (/(지워|삭제|빼줘|없애)/.test(t) && hasMemo) {
      if (/(전부|모두|다)/.test(t)) return R("answer", "메모를 한꺼번에 지우는 건 말로는 안 해. 메모 칸에서 하나씩 지워줘.");
      const i = pickMemo(text, list);
      return i < 0 ? R("answer", "어떤 메모인지 못 찾았어. 메모 칸에서 직접 지워도 돼.") : R("answer", "메모를 지웠어: " + cut(list[i].text, 24), Object.assign({ act: { type: "memo", op: "del", i } }, SRC_MEMO()));
    }
    if (addTrig) {
      let c = text.replace(/\s+/g, " ").trim();
      const m = c.match(/^(.*?)\s*(?:을|를|은|는|도)?\s*(?:내일\s*)?(?:할\s*일(?:\s*목록)?|메모)(?:에|로)?\s*(?:넣어|추가|적어|기록|저장|올려|등록|해)/);
      c = m ? m[1].trim() : c.replace(/메모해?\s*줘?|메모\s*[:：]/g, "").trim();
      if (/내일/.test(text) && !/^내일/.test(c)) c = "내일: " + c;
      if (!c || c === "내일:") return R("answer", "무엇을 메모할지 같이 말해 줘. 예: 서버 경보 카드 보기를 할 일에 넣어줘.");
      if (VS.data.looksSecret(c)) return R("refuse", "비밀번호나 열쇠처럼 보이는 값이라 저장 안 했어. 그런 값은 메모하지 마.");
      if (VS.data.memoList().length >= 50) return R("answer", "메모가 50개라 가득 찼어. 하나 지워 줘.");
      return R("answer", "메모에 넣었어: " + cut(c, 40) + ". 이 PC에만 저장돼. 본사 지시는 아니야.", Object.assign({ act: { type: "memo", op: "add", text: c.slice(0, 200) } }, SRC_MEMO()));
    }
    return null;
  }
  const PANEL_WORDS = [["sumHud", /(요약|지금상황)/], ["resHud", /(결과)/], ["jobsHud", /(사업별|사업)/], ["memoHud", /(메모)/], ["lightsHud", /(신호등)/], ["apprHud", /(승인대기|대표가할것|할것칸)/]];
  const NEXT = { s: "s", m: "s", l: "m", xl: "l" }, UP = { s: "m", m: "l", l: "xl", xl: "xl" };
  function uiCmd(t) {
    const pr = VS.data.prefs();
    if (/(글씨|글자|화면).*(크게|키워|작게|줄여|보통|원래)/.test(t)) {
      const to = /(보통|원래)/.test(t) ? "m" : /(크게|키워)/.test(t) ? UP[pr.zoom] : NEXT[pr.zoom];
      return R("answer", { s: "글씨를 작게 했어.", m: "글씨를 보통 크기로 했어.", l: "글씨를 크게 했어.", xl: "글씨를 가장 크게 했어." }[to], { act: { type: "ui", op: "zoom", val: to } });
    }
    if (/(말|목소리|읽는).*(빠르게|빨리|느리게|천천히|보통|원래)/.test(t)) {
      const to = /(보통|원래)/.test(t) ? "m" : /(빠르게|빨리)/.test(t) ? "fast" : "slow";
      return R("answer", { slow: "말을 천천히 할게.", m: "말 속도를 보통으로 했어.", fast: "말을 빠르게 할게." }[to], { act: { type: "ui", op: "rate", val: to } });
    }
    const hide = /(숨겨|감춰|가려|치워)/.test(t), show = /(칸|패널).*(보여|켜|띄워|다시)/.test(t) || /(보여|켜|띄워|다시보).*(칸|패널)/.test(t);
    if (hide || show) {
      const hit = PANEL_WORDS.find(([, re]) => re.test(t));
      if (!hit) return /(음성|개인정보)/.test(t) ? R("answer", "음성·개인정보 칸은 안내라서 숨길 수 없어.") : null;
      return R("answer", hide ? "칸을 숨겼어. 다시 보려면 '칸 보여줘'라고 해." : "칸을 다시 보여 줄게.", { act: { type: "ui", op: hide ? "hide" : "show", val: hit[0] } });
    }
    return null;
  }
  function ruleBrain(text) {
    const t = text.replace(/\s+/g, "");
    if (!t) return R("error", "못 알아들었어. 다시 말해줘.");
    { const mc = memoCmd(text, t) || uiCmd(t); if (mc) return mc; }
    if (DENY.test(t) && !(STATUSQ.test(t) && !IMPER.test(t)) && !(/(대기|있어|있나|몇|뭐|확인|조회|알려|보여|읽어|띄워)/.test(t) && /(승인)/.test(t) && !/(해줘|해라|할게(?!있|없|뭐|많|남)|하자|눌러)/.test(t)))
      return R("refuse", "그건 음성으로 못 해. 승인·삭제·결제·실행은 채팅 결정 카드에서만 받아.");
    if (/^(하이|안녕|헬로|여보세요|ㅎㅇ|반가워|야|저기|비서)[!?.~]*$/.test(t)) return R("answer", "응, 대표. 뭐 알려 줄까?");
    if (/(고마워|고맙|감사|땡큐|ㄱㅅ)/.test(t) && t.length < 14) return R("answer", "응, 언제든 불러.");
    if (/(승인|카드)/.test(t) && /(알려|보여|읽어|띄워|있어|있나|몇|뭐|할거|할것)/.test(t) && !/(해줘|해라|할게(?!있|없|뭐|많|남)|하자|눌러)/.test(t)) return cardsAnswer();
    { const d = dateAnswer(text); if (d) return d; }
    { const d = doingAnswer(text); if (d) return d; }
    // 규칙이 확실히 못 푸는 말투(왜·어떻게·뜻 묻기·'없는거지' 같은 부정 확인·재촉)는 단어만 보고 답하지 않고 머리로 넘긴다.
    if (UNSURE.test(t)) return R("answer", "잘 못 알아들었어.", { unknown: true });
    if (/(발전|만들면|뭘.*하면좋|다음.*(개발|단계)|더.*개선|개발.*(추천|할만|뭘|뭐할)|개발할)/.test(t) && !DRAFTISH.test(t)) { const n = nextAnswer(); if (n) return n; }
    if (/(더할만|할만한|추천|심심|할게없|할거없|할일없|뭐하면좋|다음에뭐|더할거)/.test(t)) return suggestAnswer();
    if (/(승인|결정|카드|대기|할거|할건|할껀|할일|할것|해야|뭐하면|뭘하면|내몫|숙제|할게있|내가뭐)/.test(t)) return mineAnswer(t);
    if (/(뭐하|하고있|진행중|지금.*(작업|일)|돌고|돌아가|돌려|진행돼|어떻게돼|어떻게되|뭐해)/.test(t) && !DRAFTISH.test(t)) { const a = workingAnswer(); if (a) return a; }
    const D = VS.data.get();
    const need = () => D.read === "fail" ? R("error", "공개 로드맵을 못 읽어서 답할 값이 없어. 지어내진 않을게.") : D.read === "loading" ? R("answer", "아직 읽는 중이야. 잠깐만.") : null;
    if (/(서버|이전|A1|에이원|C2|C3|C4|어디까지)/i.test(t)) {
      if (progFresher()) { const f = serverFromProgress(); if (f) return f; }
      const n = need(); if (n) return n;
      const done = D.steps.filter(s => s[1] === "done").map(s => s[0]), now = D.steps.find(s => s[1] === "now");
      return R("answer", `서버 이전은 ${done.length ? done.join(", ") + " 끝, " : ""}${now ? "지금 " + now[0] + " 단계야" : "진행 중인 단계가 없어"}. 단계 기준 ${D.pct}퍼센트.` + ((D.rows.find(r => /서버 이전/.test(r[0])) || [])[3] ? " 다음은 " + cut(D.rows.find(r => /서버 이전/.test(r[0]))[3], 50) + "." : "") + note(), { sources: src() });
    }
    if (/(신호등|색|안전|괜찮|문제|경고|상태)/.test(t)) {
      const n = need();
      return D.read === "ok" ? R("answer", `자료 읽기는 성공했고, 신선도는 ${VS.data.stale() ? "빨강, 3일 넘게 낡았어" : VS.data.aging() ? "노랑, 하루 넘었어" : "초록"}이야. 승인 대기는 비공개라 회색이야.`, { sources: src() })
        : (n || R("answer", "예시 자료라 신호등 값은 의미 없어.", { sources: src() }));
    }
    if (/(작업|(?<![0-9])일(?![0-9])|진행|사업|뭐하|하고있|위치)/.test(t) && !DRAFTISH.test(t)) {
      const n = need(); if (n) return n;
      return R("answer", "사업별 지금 위치는 " + D.rows.slice(0, 4).map(r => `${r[0]} ${r[1]}퍼센트, 지금 ${cut(r[2], 30)}`).join(". ") + "." + note(), { sources: src() });
    }
    if (/(비용|돈|예산)/.test(t)) return R("answer", "추가 비용 0원 통제가 규칙이야. 실제 사용액은 이 화면에 안 붙였어.");
    if (/(도움|뭐할수|할수있|사용법|명령)/.test(t)) return R("answer", "서버 이전, 사업별 위치, 신호등, 승인 대기 위치, 비용 규칙을 물어볼 수 있어. '…만들어줘'처럼 말하면 지시 초안까지 만들어. 승인·삭제·실행은 못 해.");
    if (DRAFTISH.test(t) && !/(설명|알려|말해|보여|가르쳐|읽어)/.test(t)) return mockChief(text.trim());
    // 모르는 질문: 억지로 할 일을 읽지 않고 짧게 되묻는다. 머리(Claude Code)가 켜져 있으면 handle 이 그쪽으로 넘긴다.
    return R("answer", "잘 못 알아들었어. 한 번만 더 말해 줄래? 예: 서버 이전 어디까지 왔어, 승인할 거 있어.", { unknown: true });
  }

  // 교체 입구: VS.brain.handle 하나. 비서실장 연결 땐 같은 모양을 돌려주는 함수로 바꾼다.
  // 모델 답을 응답 v1 로 옮긴다. 허용 kind 는 answer/draft/refuse 뿐, 실행 표시는 항상 false.
  function fromModel(o) {
    if (!o || typeof o.text !== "string" || !o.text.trim()) return null;
    const meta = { sources: [{ label: "머리(Claude Code) · " + ((o.ms || 0) / 1000).toFixed(1) + "초" + (o.api_ms ? " (모델 " + (o.api_ms / 1000).toFixed(1) + " · 입력 " + (o.in_chars || 0) + "자 · " + (o.model || "기본") + ")" : ""), asOf: "", stale: false }] };
    if (o.kind === "refuse") return R("refuse", o.text, meta);
    if (o.kind === "draft" && o.draft && Array.isArray(o.draft.tasks)) return R("draft", o.text, Object.assign({ draft: o.draft }, meta));
    return R("answer", o.text, meta);
  }
  async function handle(req) {
    let r;
    const text = String(req && req.text || "");
    try {
      r = await (VS.brain.impl || ruleBrain)(text);
      if (r && r.unknown && VS.data.brainOn()) {
        try { const m = fromModel(await VS.data.askBrain(text, req.history)); if (m) r = m; } catch (e) { /* 머리 실패 → 짧은 되묻기 유지 */ }
      } else if (r && r.unknown && VS.data.local()) {
        // 머리가 꺼져 있으면 되묻지 않고 사실대로: 못 답하는 이유와 켜는 법
        const why = VS.data.brainWhy();
        r = R("answer", "이건 규칙으로 못 풀어. 머리(Claude)가 꺼져 있어서 답을 못 해. " + (why ? why.replace(/^꺼짐:?\s*/, "이유: ") + ". " : "") + "켜는 법: 폴더의 start_brain.bat 을 두 번 클릭.", { sources: [{ label: "머리 꺼짐", asOf: "", stale: false }] });
      }
    } catch (e) { r = R("error", "처리 중 오류가 났어."); }
    return validate(r) ? r : R("error", "뜻 풀이 결과 모양이 맞지 않아서 버렸어.");
  }
  VS.brain = { KINDS, validate, handle, ruleBrain, fromChiefReport, fromModel, impl: null };
})();
