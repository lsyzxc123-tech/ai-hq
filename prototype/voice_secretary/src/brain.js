// 뜻 풀이층: 말(글자)을 받아 '응답 v1'을 돌려준다. 화면은 이 모양만 안다.
// 지금: 글자 규칙(조회 4개 + 거절) + 비서실장 모의 어댑터. 나중: 비서실장 스레드의 결과를 같은 모양으로 바꿔 끼운다(CONTRACT.md).
// 이 층은 읽기만 한다. 승인·삭제·결제·실행 통로는 없다.
"use strict";
globalThis.VS = globalThis.VS || {};
(function () {
  const KINDS = ["answer", "draft", "need_card", "show_cards", "refuse", "error"];
  const DENY = /(승인|허가|거절|보류|삭제|지워|폐기|결제|송금|주문|매수|매도|실행|머지|병합|배포|공개|전송|서명|켜줘|꺼줘|재시작)/;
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

  // 로컬 모드 답: 이 PC 의 진행 요약 파일(비공개 보관함 status/progress.json)을 읽은 값. 읽기 전용, 승인·실행의 근거가 아님.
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
  function mineAnswer() {
    const L = VS.data.local(), P = L && L.progress;
    if (!P) return R("answer", `${CARDNOTE} 대표가 할 일 요약도 ${whyNoProgress()}. 채팅에서 결정 카드를 직접 확인해줘.`);
    const todo = P.todo_ceo.slice(0, 3).map(x => `${cut(x.what, 50)}${x.where ? "(" + cut(x.where, 20) + ")" : ""}`);
    const cards = P.cards.slice(0, 3).map(x => cut(x.title, 40));
    return R("answer", (P.headline ? P.headline + " " : "") + (todo.length ? "요약에 적힌 대표가 할 일은 " + todo.join(", ") + "이야." : "요약에는 대표가 할 일이 적혀 있지 않아.") +
      (cards.length ? " 승인 카드로는 " + cards.join(", ") + "이 적혀 있어." : "") + " " + CARDNOTE + " 승인은 채팅 카드에서만 눌러." + ageNote(VS.data.progressAgeMin()), { sources: lsrc() });
  }
  // 승인 대기 카드 보여 주기: 화면이 카드를 크게 띄운다(안내만). 승인은 채팅의 진짜 카드에서만.
  function cardsAnswer() {
    const list = VS.data.approvals();
    if (list === null) return R("answer", `${CARDNOTE} 승인 카드 요약도 ${whyNoProgress()}. 채팅에서 결정 카드를 직접 확인해줘.`);
    if (!list.length) return R("answer", `요약에 적힌 승인 대기 카드는 없어. ${CARDNOTE} 채팅에서도 한 번 확인해줘.` + ageNote(VS.data.progressAgeMin()), { sources: lsrc() });
    return R("show_cards", `승인 대기 카드가 ${list.length}건 요약에 있어. 급한 것부터 한 장씩 보여 줄게. 첫 번째는 ${cut(list[0].title, 40)}야. 승인은 이 화면에서 안 되고, 채팅의 진짜 카드에서만 눌러.` + ageNote(VS.data.progressAgeMin()), { cards: list, sources: lsrc() });
  }
  function suggestAnswer() {
    const P = VS.data.local() && VS.data.local().progress;
    if (!P || !(P.suggest || []).length) return R("answer", "추천 목록이 아직 없어. 지금 할 수 있는 건 서버 이전 상황, 대표가 할 일, 사업별 위치를 묻는 거야. " + (P ? "" : whyNoProgress() + "."));
    return R("answer", "할 게 없을 때 해 볼 만한 건 " + P.suggest.slice(0, 3).map(x => cut(x.what, 50)).join(", ") + "이야." + ageNote(VS.data.progressAgeMin()), { sources: lsrc() });
  }
  function upcomingText(P) { return (P.upcoming || []).slice(0, 3).map(x => `${cut(x.what, 30)} ${cut(x.when, 24)}`).join(", "); }
  function serverFromProgress() {
    const P = VS.data.local().progress, hit = P.doing.filter(x => /서버|이전|E[0-9]|C[0-9]/i.test(x.name + x.where));
    if (!hit.length) return null;
    const x = hit[0], up = (P.upcoming || []).find(u => /C3|이전/.test(u.what));
    return R("answer", `최신 요약으로는 ${cut(x.name, 30)}${eun(x.name)} 지금 ${cut(x.where, 50)}, 다음은 ${cut(x.next, 50) || "적힌 게 없어"}야.` + (up ? ` ${cut(up.what, 30)}은 ${cut(up.when, 24)}이야.` : "") + ageNote(VS.data.progressAgeMin()), { sources: lsrc() });
  }
  function workingAnswer() {
    const L = VS.data.local(), P = L && L.progress;
    if (P && P.doing.length) return R("answer", "지금 하는 일은 " + P.doing.slice(0, 3).map(x => `${cut(x.name, 40)}: ${cut(x.where, 40)}${x.next ? ", 다음은 " + cut(x.next, 40) : ""}`).join(" / ") + "이야." + ageNote(VS.data.progressAgeMin()), { sources: lsrc() });
    const D = VS.data.get(); if (D.read !== "ok" && D.read !== "sample") return null;
    return R("answer", "공개 로드맵 기준으로 말할게. " + D.rows.slice(0, 3).map(r => `${r[0]}${eun(r[0])} 지금 ${cut(r[2], 40)}, 다음은 ${cut(r[3], 40) || "적힌 게 없어"}`).join(". ") + ". 자세한 진행 요약: " + whyNoProgress() + "." + note(), { sources: src() });
  }

  function ruleBrain(text) {
    const t = text.replace(/\s+/g, "");
    if (!t) return R("error", "못 알아들었어. 다시 말해줘.");
    if (DENY.test(t) && !(/(대기|있어|있나|몇|뭐|확인|조회|알려|보여|읽어|띄워)/.test(t) && /(승인)/.test(t) && !/(해줘|해라|할게|하자|눌러)/.test(t)))
      return R("refuse", "그건 음성으로 못 해. 승인·삭제·결제·실행은 채팅 결정 카드에서만 받아.");
    if (/(승인|카드)/.test(t) && /(알려|보여|읽어|띄워|있어|있나|몇|뭐|할거|할것)/.test(t) && !/(해줘|해라|할게|하자|눌러)/.test(t)) return cardsAnswer();
    if (/(더할만|할만한|추천|심심|할게없|할거없|할일없|뭐하면좋|다음에뭐|더할거)/.test(t)) return suggestAnswer();
    if (/(승인|결정|카드|대기|할거|할일|할것|해야|뭐하면|뭘하면|내몫|숙제|할게있|내가뭐)/.test(t)) return mineAnswer();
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
    if (/(작업|일|진행|사업|뭐하|하고있|위치)/.test(t) && !DRAFTISH.test(t)) {
      const n = need(); if (n) return n;
      return R("answer", "사업별 지금 위치는 " + D.rows.slice(0, 4).map(r => `${r[0]} ${r[1]}퍼센트, 지금 ${cut(r[2], 30)}`).join(". ") + "." + note(), { sources: src() });
    }
    if (/(비용|돈|예산)/.test(t)) return R("answer", "추가 비용 0원 통제가 규칙이야. 실제 사용액은 이 화면에 안 붙였어.");
    if (/(도움|뭐할수|할수있|사용법|명령)/.test(t)) return R("answer", "서버 이전, 사업별 위치, 신호등, 승인 대기 위치, 비용 규칙을 물어볼 수 있어. '…만들어줘'처럼 말하면 지시 초안까지 만들어. 승인·삭제·실행은 못 해.");
    if (DRAFTISH.test(t)) return mockChief(text.trim());
    // 모르는 질문: '몰라'로 끝내지 않고, 지금 답할 수 있는 것 중 가장 가까운 걸 보여 준다 (맞는 척은 안 함).
    const near = (/(지금|요즘|상황|어떻|진행|돌|뭐)/.test(t) ? workingAnswer() : null) || (hasP() ? mineAnswer() : null);
    if (near) return R("answer", "그 질문은 정확히 못 알아들었어. 가장 가까운 걸 보여 줄게. " + near.text, { sources: near.sources });
    return R("answer", "그 질문은 아직 몰라. 지금 답할 수 있는 건 서버 이전 상황, 대표가 할 일, 지금 하는 일, 사업별 위치, 신호등이야. '…만들어줘'는 초안까지만 만들어.");
  }

  // 교체 입구: VS.brain.handle 하나. 비서실장 연결 땐 같은 모양을 돌려주는 함수로 바꾼다.
  async function handle(req) {
    let r;
    try { r = await (VS.brain.impl || ruleBrain)(String(req && req.text || "")); } catch (e) { r = R("error", "처리 중 오류가 났어."); }
    return validate(r) ? r : R("error", "뜻 풀이 결과 모양이 맞지 않아서 버렸어.");
  }
  VS.brain = { KINDS, validate, handle, ruleBrain, fromChiefReport, impl: null };
})();
