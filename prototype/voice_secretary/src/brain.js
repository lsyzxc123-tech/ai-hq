// 뜻 풀이층: 말(글자)을 받아 '응답 v1'을 돌려준다. 화면은 이 모양만 안다.
// 지금: 글자 규칙(조회 4개 + 거절) + 비서실장 모의 어댑터. 나중: 비서실장 스레드의 결과를 같은 모양으로 바꿔 끼운다(CONTRACT.md).
// 이 층은 읽기만 한다. 승인·삭제·결제·실행 통로는 없다.
"use strict";
globalThis.VS = globalThis.VS || {};
(function () {
  const KINDS = ["answer", "draft", "need_card", "refuse", "error"];
  const DENY = /(승인|허가|거절|보류|삭제|지워|폐기|결제|송금|주문|매수|매도|실행|머지|병합|배포|공개|전송|서명|켜줘|꺼줘|재시작)/;
  const DRAFTISH = /(만들어줘|만들어|정리해줘|조사해줘|설계해줘|해줘)$|^지시[:：]?/;

  // 응답 v1 검사: 모르는 종류·빈 글·초안에 실행 표시가 붙은 응답은 버린다.
  function validate(r) {
    if (!r || r.v !== 1 || !KINDS.includes(r.kind) || typeof r.text !== "string" || !r.text) return false;
    if (typeof r.mock !== "boolean" || !Array.isArray(r.sources)) return false;
    if (r.kind === "draft" || r.kind === "need_card") { if (r.executed === true) return false; if (r.mock !== true && r.mock !== false) return false; }
    if (r.kind === "draft" && !(r.draft && Array.isArray(r.draft.tasks))) return false;
    return true;
  }
  const R = (kind, text, extra) => Object.assign({ v: 1, kind, text, sources: [], mock: false }, extra || {});
  const src = () => { const D = VS.data.get(); return D.read === "ok" ? [{ label: "공개 로드맵", asOf: D.asOf, stale: VS.data.stale() }] : D.read === "sample" ? [{ label: "예시 자료", asOf: "예시", stale: false }] : []; };
  const note = () => { const D = VS.data.get(); return D.read === "ok" ? ` (공개 로드맵 ${D.asOf} 기준${VS.data.stale() ? ", 낡은 자료야" : ""})` : D.read === "sample" ? " (예시 자료야)" : ""; };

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

  // 로컬 모드 답: 이 PC 의 gh 로 읽은 열린 PR 상태. 읽기 전용이며 승인·실행의 근거가 아니다.
  function localNote(L) { const m = VS.data.localAgeMin(); return ` (이 PC에서 ${m === 0 ? "방금" : m + "분 전"} 조회한 값이야)`; }
  function localAnswer(kind) {
    const L = VS.data.local(); if (!L) return null;
    if (!L.ok) return R("error", "로컬 조회가 실패했어: " + L.error + ". 값을 지어내진 않을게.");
    const S = L.summary || {}, rows = L.rows || [];
    const top = g => rows.filter(r => r.group === g).slice(0, 3).map(r => `${r.repo} ${r.number}번 ${r.title}`);
    const incomplete = L.complete ? "" : " 조회가 일부 실패해서 빠진 게 있을 수 있어.";
    if (kind === "mine") {
      const d = S.decide || 0, u = S.unclassified || 0;
      return R("answer", `지금 대표 결정이 필요하다고 분류된 건 ${d}건이야.` + (d ? " " + top("decide").join(", ") + "." : "") +
        ` 승인 필요 여부를 정해야 하는 분류 안 됨은 ${u}건이야.` + (u ? " 예를 들면 " + top("unclassified").join(", ") + "." : "") +
        " 승인은 채팅 결정 카드에서만 눌러." + incomplete + localNote(L), { sources: [{ label: "이 PC 로컬 조회", asOf: new Date(L.generatedAt).toLocaleTimeString("ko-KR"), stale: VS.data.localAgeMin() > 10 }] });
    }
    const w = S.working || 0, h = S.hold || 0;
    return R("answer", `열려 있는 PR 중 수정·검증 중이 ${w}건, 선행 조건이나 동결 대기가 ${h}건이야.` + (w ? " 최근 것은 " + top("working").join(", ") + "." : "") + incomplete + localNote(L),
      { sources: [{ label: "이 PC 로컬 조회", asOf: new Date(L.generatedAt).toLocaleTimeString("ko-KR"), stale: VS.data.localAgeMin() > 10 }] });
  }

  function ruleBrain(text) {
    const t = text.replace(/\s+/g, "");
    if (!t) return R("error", "못 알아들었어. 다시 말해줘.");
    if (DENY.test(t) && !(/(대기|있어|있나|몇|뭐|확인|조회)/.test(t) && /(승인)/.test(t) && !/(해줘|해라|할게|하자|눌러)/.test(t)))
      return R("refuse", "그건 음성으로 못 해. 승인·삭제·결제·실행은 채팅 결정 카드에서만 받아.");
    if (/(승인|결정|카드|대기|할거|할일)/.test(t)) return localAnswer("mine") || R("answer", "승인 대기는 비공개 자료라 이 화면이 못 봐. 채팅 결정 카드를 확인해줘. (대표 PC에서 로컬 서버로 열면 열린 PR 상태를 읽어 줘)");
    if (/(뭐하|하고있|진행중|지금.*(작업|일))/.test(t) && !DRAFTISH.test(t)) { const a = localAnswer("working"); if (a) return a; }
    const D = VS.data.get();
    const need = () => D.read === "fail" ? R("error", "공개 로드맵을 못 읽어서 답할 값이 없어. 지어내진 않을게.") : D.read === "loading" ? R("answer", "아직 읽는 중이야. 잠깐만.") : null;
    if (/(서버|이전|A1|에이원|C2|C3|C4|어디까지)/i.test(t)) {
      const n = need(); if (n) return n;
      const done = D.steps.filter(s => s[1] === "done").map(s => s[0]), now = D.steps.find(s => s[1] === "now");
      return R("answer", `서버 이전은 ${done.length ? done.join(", ") + " 끝, " : ""}${now ? "지금 " + now[0] + " 단계야" : "진행 중인 단계가 없어"}. 단계 기준 ${D.pct}퍼센트.` + note(), { sources: src() });
    }
    if (/(신호등|색|안전|괜찮|문제|경고|상태)/.test(t)) {
      const n = need();
      return D.read === "ok" ? R("answer", `자료 읽기는 성공했고, 신선도는 ${VS.data.stale() ? "빨강, 3일 넘게 낡았어" : VS.data.aging() ? "노랑, 하루 넘었어" : "초록"}이야. 승인 대기는 비공개라 회색이야.`, { sources: src() })
        : (n || R("answer", "예시 자료라 신호등 값은 의미 없어.", { sources: src() }));
    }
    if (/(작업|일|진행|사업|뭐하|하고있|위치)/.test(t) && !DRAFTISH.test(t)) {
      const n = need(); if (n) return n;
      return R("answer", "사업별 지금 위치는 " + D.rows.slice(0, 4).map(r => `${r[0]} ${r[1]}퍼센트`).join(", ") + "이야." + note(), { sources: src() });
    }
    if (/(비용|돈|예산)/.test(t)) return R("answer", "추가 비용 0원 통제가 규칙이야. 실제 사용액은 이 화면에 안 붙였어.");
    if (/(도움|뭐할수|할수있|사용법|명령)/.test(t)) return R("answer", "서버 이전, 사업별 위치, 신호등, 승인 대기 위치, 비용 규칙을 물어볼 수 있어. '…만들어줘'처럼 말하면 지시 초안까지 만들어. 승인·삭제·실행은 못 해.");
    if (DRAFTISH.test(t)) return mockChief(text.trim());
    return R("refuse", "그건 아직 몰라. 지금은 서버 이전, 사업별 위치, 신호등만 답하고 '…만들어줘'는 초안까지만 만들어.");
  }

  // 교체 입구: VS.brain.handle 하나. 비서실장 연결 땐 같은 모양을 돌려주는 함수로 바꾼다.
  async function handle(req) {
    let r;
    try { r = await (VS.brain.impl || ruleBrain)(String(req && req.text || "")); } catch (e) { r = R("error", "처리 중 오류가 났어."); }
    return validate(r) ? r : R("error", "뜻 풀이 결과 모양이 맞지 않아서 버렸어.");
  }
  VS.brain = { KINDS, validate, handle, ruleBrain, fromChiefReport, impl: null };
})();
