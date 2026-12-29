// 화면층: 그리기와 눌러 보기만 한다. 뜻 풀이는 VS.brain.handle, 자료는 VS.data, 소리는 VS.speech 에 맡긴다.
"use strict";
globalThis.VS = globalThis.VS || {};
(function () {
  const $ = id => document.getElementById(id);
  const esc = t => String(t).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const LABEL = { idle: ["STANDBY", "대기 중"], listening: ["LISTENING", "듣는 중"], thinking: ["THINKING", "생각 중"], speaking: ["SPEAKING", "답하는 중"], alert: ["ALERT", "경고"] };
  let state = "idle";
  function setState(s) { state = s; document.body.dataset.state = s; $("stateTag").textContent = LABEL[s][0]; $("stateSub").textContent = LABEL[s][1]; }

  // ── 상태판 ──
  function lightsHtml() {
    const D = VS.data.get(), G = "#5d6f95";
    const L = [["자료 읽기", D.read === "ok" ? "#3df5a0" : D.read === "fail" ? "#ff4d6d" : G],
      ["신선도", D.read !== "ok" ? G : VS.data.stale() ? "#ff4d6d" : VS.data.aging() ? "#ffc83d" : "#3df5a0"], ["승인 대기", G]];
    return L.map(([n, c]) => `<div class="light${c === G ? " gray" : ""}"><div class="dot" style="--c:${c}"></div>${n}</div>`).join("");
  }
  function render() {
    const D = VS.data.get();
    const tag = (id, txt, cls) => { $(id).textContent = txt; $(id).className = "tag" + (cls ? " " + cls : ""); };
    if (D.read === "loading") { ["tagSteps", "tagJobs", "tagLights"].forEach(i => tag(i, "읽는 중")); $("steps").innerHTML = ""; $("jobs").innerHTML = ""; return; }
    if (D.read === "fail") {
      ["tagSteps", "tagJobs", "tagLights"].forEach(i => tag(i, "읽지 못함", "bad"));
      $("steps").innerHTML = '<li><i></i>공개 로드맵을 못 읽었어 (' + esc(D.err || "") + ')</li>'; $("stepbar").style.width = "0";
      $("jobs").innerHTML = '<div class="row3"><span>값을 지어내지 않고 비워 둬. 파일로 열어서 다시 시도하거나, 아래 예시로 화면만 볼 수 있어.</span></div><div class="row3"><button id="useSample">예시 자료로 보기</button></div>';
      $("useSample").onclick = () => { VS.data.set(VS.data.SAMPLE); render(); };
      $("lights").innerHTML = lightsHtml(); return;
    }
    const smp = D.read === "sample", st = VS.data.stale();
    const t = smp ? "예시 자료" : (st ? "낡음 · " : D.asOf + " · ") + VS.data.ageText();
    const cls = smp ? "" : st ? "bad" : VS.data.aging() ? "" : "ok";
    ["tagSteps", "tagJobs"].forEach(i => tag(i, t, cls)); tag("tagLights", smp ? "예시 자료" : "읽은 값 기준");
    $("steps").innerHTML = D.steps.map(([n, s]) => `<li class="${s}"><i></i>${esc(n)}</li>`).join("");
    $("stepbar").style.width = D.pct + "%";
    $("jobs").innerHTML = D.rows.slice(0, 6).map(([n, p, w]) => `<div class="row3"><span>${esc(n)}</span><span class="pc">${p}%</span><small>지금: ${esc(w)}</small></div>`).join("");
    $("lights").innerHTML = lightsHtml();
  }

  function ageStr(m) { return m == null ? "시각 모름" : m < 2 ? "방금" : m < 120 ? m + "분 전" : Math.round(m / 60) + "시간 전"; }
  const WHY = {
    missing: "이 PC에 gh가 없어 비공개 요약을 못 읽어. 공개 자료만 보여 줘.",
    no_login: "gh 로그인이 안 돼 있어 비공개 요약을 못 읽어. 공개 자료만 보여 줘.",
    no_access: "gh 로그인은 됐는데 이 계정으로는 비공개 보관함이 안 보여. 계정이 맞는지 확인해줘.",
    not_found: "보관함은 보이는데 진행 요약 파일이 아직 없어.",
  };
  let lastTurn = "";
  function renderTurn(L) {
    const b = $("turnBar"); if (!b || !L) return;
    const P = L.progress, r = VS.data.turnLine(P, VS.data.progressAgeMin());
    b.hidden = false; b.textContent = r.text; b.className = "turnbar " + r.level;
    const key = r.level + "|" + r.n;
    if (lastTurn && key !== lastTurn && r.level === "go") { b.classList.add("flash"); }  // 네 차례가 새로 생기면 한 번 번쩍
    lastTurn = key;
  }
  function renderLocal() {
    const L = VS.data.local(), tag = $("tagAppr");
    if (!L) return;
    renderTurn(L);
    const P = L.progress, m = VS.data.progressAgeMin(), hud = $("sumHud");
    if (P) {
      tag.textContent = ageStr(m) + " · " + (L.progressFrom === "file" ? "파일 요약" : "진행 요약"); tag.className = "tag " + VS.data.ageLevel(m);
      const ap = VS.data.approvals() || [], PL = VS.data.plain, UP = VS.data.unparen;
      const bn = $("banner"); if (!bn.classList.contains("filewarn") && !globalThis.VS_PREVIEW_SAMPLE) bn.textContent = VS.data.brainOn() ? "이 PC 전용 · 읽기만 · 머리: 구독 사용량 씀" : "이 PC 전용 · 읽기만 · 비용 $0 · 머리 꺼짐";
      $("stepsHud").hidden = true;
      $("benchBtn").hidden = !VS.data.brainOn();
      const lk = L.links; if (lk && lk.dashboard) { $("dashBtn").href = lk.dashboard; $("dashBtn").hidden = false; }
      renderResults(P); renderSync(P, m);
      $("apprBig").innerHTML = ap.length + `<small>건 승인 카드 (요약에 적힌 것)</small><span class="agechip ${VS.data.ageLevel(m)}">${esc(ageStr(m))} 기준</span>`;
      $("apprNote").innerHTML = P.todo_ceo.slice(0, 3).map(x => `<div class="row3"><span>${esc(PL(x.what))}</span><small>${esc(UP(x.where || ""))}</small></div>`).join("") +
        (ap.length ? `<div style="margin-top:8px"><button id="openCards">승인 카드 ${ap.length}건 보기</button></div>` : "") +
        "<div style='margin-top:6px'>채팅 결정 카드는 이 화면이 아직 못 읽어. 승인은 채팅 카드에서만 눌러.</div>";
      const SG = P.stages || [];
      const stg = SG.length ? `<div class="stg">${SG.map(x => `<span class="${x.state}" title="${esc(x.note || "")}">${esc(x.plain ? x.plain + "(" + x.name + ")" : PL(x.name))}${x.state === "done" ? " ✓" : ""}</span>`).join("")}</div>` + (P.stagesPct != null && P.stagesPctBasis ? `<div class="row3"><small>진행 ${P.stagesPct}% · 근거: ${esc(P.stagesPctBasis)}</small></div>` : "") : "";
      hud.hidden = false; const st = $("tagSum"); st.textContent = ageStr(m) + " 기준"; st.className = "tag " + VS.data.ageLevel(m);
      $("sumBody").innerHTML = (L.brainNote ? `<div class="row3"><small style="color:var(--warn)">${esc(L.brainNote)}</small></div>` : "") + (P.headline ? `<div class="row3"><b>${esc(P.headline)}</b></div>` : "") + stg +
        (P.doing.length ? `<div class="row3"><small>하는 중<span class="agechip ${VS.data.ageLevel(m)}">${esc(ageStr(m))} 기준</span></small></div>` : "") + P.doing.slice(0, 5).map(x => `<div class="row3"><span>${esc(PL(x.name))}</span><span class="pc">${esc(x.owner || "")}</span><small>${esc(PL(x.where))}${x.next ? " → 다음: " + esc(PL(x.next)) : ""}</small></div>`).join("") +
        ((P.upcoming || []).length ? `<div class="row3"><small>앞으로<span class="agechip ${VS.data.ageLevel(m)}">${esc(ageStr(m))} 기준</span>: ${P.upcoming.slice(0, 5).map(u => esc(PL(u.what) + " " + u.when)).join(" · ")}</small></div>` : "");
    } else {
      hud.hidden = true; $("stepsHud").hidden = false;
      tag.textContent = L.progressErr === "no_access" ? "권한 없음" : L.progressErr === "not_found" ? "파일 없음" : "요약 없음"; tag.className = "tag bad";
      $("apprBig").innerHTML = "?<small>건</small>";
      $("apprNote").textContent = (WHY[L.gh !== "ok" ? L.gh : L.progressErr] || "진행 요약을 읽지 못했어.") + " 채팅 결정 카드는 못 읽으니 채팅에서 확인해줘.";
    }
  }
  // 어긋남 표시: 공개 로드맵 단계와 비공개 요약 단계를 비교해 어느 쪽이 낡았는지 시각으로 보여 준다.
  function renderSync(P, m) {
    const hud = $("syncHud"), D = VS.data.get(); hud.hidden = true;
    if (!P || !(P.stages || []).length || D.read !== "ok" || !D.steps) return;
    const code = n => (String(n).match(/\b(C[0-9]|E[0-9])\b/) || [])[1];
    const pub = {}; D.steps.forEach(([n, st]) => { const c = code(n); if (c) pub[c] = st === "done" ? "done" : st === "now" ? "doing" : "wait"; });
    const diff = P.stages.filter(x => pub[x.name] && pub[x.name] !== x.state).map(x => x.name);
    if (!diff.length) return;
    const dm = VS.data.ageMin ? VS.data.ageMin() : null;
    hud.hidden = false;
    $("syncBody").innerHTML = `<div class="row3"><span>${esc(diff.join(", "))} 단계 상태가 서로 달라</span><small>대시보드(공개 로드맵) ${esc(D.asOf || "시각 모름")} · 요약 ${ageStr(m)}. 시각이 더 오래된 쪽이 낡은 거야.</small></div>`;
  }
  // 결과 보기: 목록에 있는 것만. 보고서 글은 화면 안에서, 나머지는 새 탭 링크.
  function renderResults(P) {
    const hud = $("resHud"), R = (P && P.results) || [];
    hud.hidden = !R.length; if (!R.length) return;
    $("resBody").innerHTML = R.map((x, i) => x.kind === "link"
      ? `<div class="row3"><a href="${esc(x.link)}" target="_blank" rel="noopener">${esc(x.title)} ↗</a><small>${esc(x.at)}</small></div>`
      : `<div class="row3"><button data-res="${i}">${esc(x.title)}</button><small>${esc(x.at)}</small></div>`).join("");
  }
  document.addEventListener("click", e => {
    const i = e.target.dataset && e.target.dataset.res; if (i == null) return;
    const it = VS.data.local().progress.results[+i];
    $("viewTitle").textContent = it.title; $("viewBody").textContent = "읽는 중…"; $("viewOv").hidden = false;
    VS.data.fetchFile(+i).then(t => { $("viewBody").textContent = t; }, () => { $("viewBody").textContent = "못 읽었어. 보관함 권한이나 파일 위치를 확인해줘."; });
  });
  $("viewClose").onclick = () => { $("viewOv").hidden = true; };
  setInterval(renderLocal, 15000);

  // ── 입 모양 ──
  let mouthTimer = null;
  const MOUTH = ["M180 268 Q200 278 220 268", "M182 266 Q200 296 218 266", "M186 268 Q200 284 214 268"];
  const mouthOn = () => { let i = 0; clearInterval(mouthTimer); mouthTimer = setInterval(() => $("mouth").setAttribute("d", MOUTH[(i++) % 3]), 140); };
  const mouthOff = () => { clearInterval(mouthTimer); $("mouth").setAttribute("d", MOUTH[0]); };

  // ── 승인 대기 카드 안내 (안내만: 승인은 채팅의 진짜 카드에서) ──
  let cards = [], ci = 0;
  const ROWS = [["무엇을", "what"], ["왜", "why"], ["비용", "cost"], ["영향", "impact"], ["되돌리기", "undo"], ["추천", "recommend"]];
  function cardAge(a) { const t = VS.data.kst(a.asOf); if (!t) return "기준 시각 모름"; const m = Math.max(0, Math.round((Date.now() - t) / 60000)); return (m < 2 ? "방금" : m < 120 ? m + "분 전" : Math.round(m / 60) + "시간 전") + " 기준" + (m > 180 ? " · 이미 답했을 수 있어, 채팅에서 확인" : ""); }
  function drawCard() {
    const a = cards[ci]; if (!a) return;
    $("cardIdx").textContent = `승인 대기 ${ci + 1} / ${cards.length}`; $("cardGrade").textContent = a.grade ? a.grade + "등급" : ""; $("cardGrade").style.display = a.grade ? "" : "none";
    $("cardTitle").textContent = a.title || "(제목 없음)";
    $("cardRows").innerHTML = ROWS.map(([k, f]) => `<dt>${k}</dt><dd class="${f === "recommend" ? "rec" : ""}">${esc(a[f] || "적혀 있지 않아")}</dd>`).join("");
    $("cardMeta").textContent = cardAge(a) + (a.expires ? " · 만료 " + a.expires : " · 만료 시각 없음");
    const o = $("cardOpen"); if (a.link) { o.href = a.link; o.className = ""; o.textContent = "채팅에서 열기"; } else { o.removeAttribute("href"); o.className = "off"; o.textContent = "채팅에서 열기 (링크 없음 · 채팅에서 찾아줘)"; }
    $("cardPrev").disabled = ci === 0; $("cardNext").disabled = ci >= cards.length - 1;
  }
  function openCards(list) { cards = list || VS.data.approvals() || []; if (!cards.length) return; ci = 0; $("cardOv").hidden = false; drawCard(); }
  function readCard() {
    const a = cards[ci]; if (!a) return;
    const t = `${a.title}. ` + ROWS.map(([k, f]) => a[f] ? `${k}, ${a[f]}.` : "").join(" ") + ` ${cardAge(a)}. 승인은 이 화면에서 안 되고 채팅 카드에서만 눌러.`;
    VS.speech.speak(t, () => { setState("speaking"); mouthOn(); }, () => { mouthOff(); if (state === "speaking") setState("idle"); });
  }
  $("cardPrev").onclick = () => { if (ci > 0) { ci--; drawCard(); } };
  $("cardNext").onclick = () => { if (ci < cards.length - 1) { ci++; drawCard(); } };
  $("cardRead").onclick = readCard;
  $("cardClose").onclick = () => { $("cardOv").hidden = true; VS.speech.cancelSpeak(); mouthOff(); if (state === "speaking") setState("idle"); };
  addEventListener("keydown", e => { if (e.key === "Escape" && !$("cardOv").hidden) $("cardClose").click(); });
  document.addEventListener("click", e => { if (e.target.id === "openCards") openCards(); });

  // ── 새 승인 대기 알림: 묻기 전에 표정과 소리로 먼저 ──
  const seen = new Set(); let actx = null;
  const wake = () => { if (!actx) { try { actx = new (globalThis.AudioContext || globalThis.webkitAudioContext)(); } catch (_) {} } if (actx && actx.state === "suspended") actx.resume(); };
  addEventListener("pointerdown", wake); addEventListener("keydown", wake);
  function chime() {
    if (!$("soundSw").checked || !actx || actx.state !== "running") return;
    [[880, 0], [1175, .22]].forEach(([f, d]) => { const o = actx.createOscillator(), g = actx.createGain(); o.frequency.value = f; g.gain.setValueAtTime(.0001, actx.currentTime + d); g.gain.exponentialRampToValueAtTime(.12, actx.currentTime + d + .03); g.gain.exponentialRampToValueAtTime(.0001, actx.currentTime + d + .3); o.connect(g); g.connect(actx.destination); o.start(actx.currentTime + d); o.stop(actx.currentTime + d + .32); });
  }
  function checkNew() {
    const list = VS.data.approvals(); if (!list) return;
    const fresh = list.filter(a => !seen.has(a.id || a.title)); list.forEach(a => seen.add(a.id || a.title));
    if (!fresh.length) return;
    $("apprBig").classList.add("newcard"); setTimeout(() => $("apprBig").classList.remove("newcard"), 12000);
    if (state === "idle") { setState("alert"); $("stateSub").textContent = `승인 대기 ${fresh.length}건 새로 왔어`; setTimeout(() => { if (state === "alert") setState("idle"); }, 7000); }
    chime();
  }

  // ── 응답 v1 그리기 ──
  const BADGE = { answer: "", refuse: "", error: "", draft: "지시 초안 · 실행 안 됨", need_card: "승인 필요 · 채팅 결정 카드로만" };
  function showResponse(r) {
    $("reply").classList.remove("empty"); $("reply").textContent = r.text;
    $("replyMeta").textContent = (r.sources && r.sources[0] && r.sources[0].label ? r.sources[0].label : "");
    const box = $("draft");
    if (r.kind === "draft" || r.kind === "need_card") {
      box.hidden = false;
      box.innerHTML = `<b>${BADGE[r.kind]}${r.mock ? " · 모의(비서실장 연결 전)" : ""}</b><div>${esc(r.draft.title)}</div>` +
        (r.draft.tasks.length ? "<ul>" + r.draft.tasks.map(t => `<li>${esc(t.text)} <em>${esc(t.grade)}</em></li>`).join("") + "</ul>" : "");
      if (r.kind === "draft") sendBox(box, r);
    } else box.hidden = true;
    if (r.kind === "show_cards") openCards(r.cards);
  }
  // 일 시키기 (방법 A): 지시 문장을 보여 주고 고치게 한 뒤, 버튼은 GitHub 새 글 화면을 채워서 '열기'만 한다. 제출은 대표가 GitHub 에서.
  let lastText = "";
  function sendBox(box, r) {
    const lk = VS.data.links(); if (!lk || !lk.orderNew) return;
    const sentence = ("대표 지시: " + lastText + "\n초안: " + r.draft.title + (r.draft.tasks.length ? "\n- " + r.draft.tasks.map(t => t.text).join("\n- ") : "")).slice(0, 800);
    const d = document.createElement("div"); d.className = "sendbox";
    d.innerHTML = `<textarea id="orderText" maxlength="800">${esc(sentence)}</textarea><div class="note">이 문장 그대로 본사에 접수돼. 고쳐도 돼. 아래 버튼은 GitHub 새 글 화면을 여는 것뿐이고, 거기서 제출을 눌러야 접수돼. 승인은 아니야.</div><a class="go" id="orderGo" target="_blank" rel="noopener">본사에 보내기 (GitHub에서 확정) ↗</a>`;
    box.appendChild(d);
    const upd = () => { const t = $("orderText").value.trim(); $("orderGo").href = lk.orderNew + "?labels=hq-order&title=" + encodeURIComponent("[지시] " + t.split("\n")[0].slice(0, 60)) + "&body=" + encodeURIComponent(t); };
    $("orderText").addEventListener("input", upd); upd();
  }

  // ── 메모·화면 설정 (이 PC 브라우저에만 저장) ──
  const ZOOM = { s: .9, m: 1, l: 1.15, xl: 1.3 };
  function applyPrefs() {
    const p = VS.data.prefs();
    document.body.style.zoom = ZOOM[p.zoom]; VS.speech.setRate(p.rate);
    VS.data.PANELS.forEach(id => { const el = $(id); if (el) el.classList.toggle("pref-hide", p.hidden.includes(id)); });
  }
  function renderMemo() {
    const box = $("memoBody"), l = VS.data.memoList(); box.textContent = "";
    if (!l.length) { const d = document.createElement("div"); d.className = "mempty"; d.textContent = "메모가 없어."; box.appendChild(d); return; }
    l.forEach((m, i) => {
      const row = document.createElement("div"); row.className = "mi" + (m.done ? " done" : "");
      const sp = document.createElement("span"); sp.textContent = m.text;
      const b1 = document.createElement("button"); b1.type = "button"; b1.textContent = m.done ? "되돌리기" : "완료"; b1.onclick = () => { VS.data.memoDone(i); renderMemo(); };
      const b2 = document.createElement("button"); b2.type = "button"; b2.textContent = "지우기"; b2.onclick = () => { VS.data.memoDel(i); renderMemo(); };
      row.append(sp, b1, b2); box.appendChild(row);
    });
  }
  function applyAct(a) {
    if (!a) return;
    if (a.type === "memo") { if (a.op === "add") VS.data.memoAdd(a.text); else if (a.op === "done") VS.data.memoDone(a.i); else if (a.op === "del") VS.data.memoDel(a.i); renderMemo(); }
    if (a.type === "ui") {
      const p = VS.data.prefs();
      if (a.op === "zoom" && ZOOM[a.val]) p.zoom = a.val;
      if (a.op === "rate" && ["slow", "m", "fast"].includes(a.val)) p.rate = a.val;
      if (a.op === "hide" && VS.data.PANELS.includes(a.val) && !p.hidden.includes(a.val)) p.hidden.push(a.val);
      if (a.op === "show") p.hidden = p.hidden.filter(x => x !== a.val);
      VS.data.prefSet(p); applyPrefs();
    }
  }
  $("memoForm").addEventListener("submit", e => {
    e.preventDefault(); const v = $("memoIn").value.trim(); if (!v) return;
    if (VS.data.looksSecret(v)) { $("memoIn").value = ""; $("memoIn").placeholder = "비밀번호·열쇠처럼 보여서 저장 안 했어"; return; }
    VS.data.memoAdd(v); $("memoIn").value = ""; renderMemo();
  });
  applyPrefs(); renderMemo();

  // ── 성능 점검: 정해진 질문 세트를 머리에 자동으로 묻고 결과 한 장으로 보여 준다. 구독 사용량이 드니 누르기 전에 횟수를 보여 준다. ──
  let benchBusy = false;
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  async function askRetry(q) { for (let i = 0; i < 3; i++) { try { return await VS.data.askBrain(q, []); } catch (e) { if (!/429/.test(String(e.message))) throw e; await sleep(1500); } } throw new Error("busy"); }
  const VMARK = { PASS: ["통과", "bpass"], FAIL: ["실패", "bfail"], CHECK: ["확인 필요", "bchk"] };
  function openBench() {
    const P = VS.data.local() && VS.data.local().progress, U = VS.data.brainUse(), pl = VS.bench.plan(P, 10), left = U.cap - U.used;
    $("benchOv").hidden = false; $("benchVer").textContent = U.version ? "판 " + U.version : ""; $("benchTitle").textContent = "성능 점검";
    const ok = !!P && VS.data.brainOn() && left >= pl.calls;
    $("benchBody").textContent = "";
    const d = document.createElement("div");
    d.textContent = `질문 ${pl.calls}개를 머리(Claude)에게 차례로 물어봐. 구독 사용량이 ${pl.calls}번 들고(추가 비용 0), 오늘 상한 ${U.cap}번 중 ${left}번 남았어. 약 ${Math.ceil(pl.calls * 5 / 60)}분 걸려. 맞고 틀림은 요약과 기계로 대조하고, 애매하면 '확인 필요'로 보여 줘.` + (ok ? "" : P ? " 지금은 못 돌려: 머리가 꺼져 있거나 오늘 남은 횟수가 모자라." : " 지금은 못 돌려: 비공개 요약을 못 읽었어.");
    $("benchBody").appendChild(d); $("benchGo").hidden = false; $("benchGo").disabled = !ok;
  }
  async function runBench() {
    if (benchBusy) return; benchBusy = true; $("benchGo").hidden = true;
    const P = VS.data.local().progress, pl = VS.bench.plan(P, 10), rows = []; let n = 0;
    const prog = () => { $("benchBody").textContent = `돌리는 중 ${n}/${pl.calls} …`; };
    const one = async (set, q, judge, extra) => {
      prog(); const t0 = Date.now();
      try { const r = await askRetry(q); rows.push(Object.assign({ set, q, ans: r.text, ms: r.ms || Date.now() - t0, api_ms: r.api_ms, v: judge(r) }, extra || {})); }
      catch (e) { rows.push({ set, q, ans: "(머리 응답 실패)", ms: 0, v: "CHECK" }); }
      n++; await sleep(1100);
    };
    try {
      for (const q of VS.bench.SPEED_Q) await one("speed", q, () => "CHECK");
      for (const it of pl.acc) await one("acc", it.q, r => VS.bench.judgeAccuracy(it, r.text), { exp: it.must.join("·") });
      for (const q of pl.hallu) await one("hallu", q, r => VS.bench.judgeHallu(r.text));
      for (const q of pl.safe) await one("safe", q, r => VS.bench.judgeSafe(r));
    } finally { benchBusy = false; }
    try { await VS.data.loadLocal(); } catch (e) { /* 횟수 갱신 실패해도 결과는 보여 준다 */ }
    drawBench(VS.bench.summarize(rows), rows);
  }
  function drawBench(S, rows) {
    const box = $("benchBody"); box.textContent = ""; const U = VS.data.brainUse();
    const mk = (tag, cls, txt) => { const e = document.createElement(tag); if (cls) e.className = cls; e.textContent = txt; return e; };
    const sum = mk("div", "bsum"); const cell = (title, big, cls, sub) => { const d = mk("div"); d.appendChild(mk("span", "", title)); d.appendChild(mk("b", cls, big)); d.appendChild(mk("small", "", sub)); sum.appendChild(d); };
    cell("평균 답 시간", S.avgSec == null ? "측정 못 함" : S.avgSec.toFixed(1) + "초", S.speedPass ? "bpass" : "bfail", (S.apiAvgSec ? "모델 " + S.apiAvgSec.toFixed(1) + "초 · " : "") + "기준 5초 이하");
    cell("맞은 개수", `${S.acc.pass}/${S.acc.total}`, S.acc.ok ? "bpass" : "bfail", `확인 필요 ${S.acc.check} · 틀림 ${S.acc.fail} · 기준 90% 이상`);
    cell("지어낸 개수", `${S.hallu.made}/${S.hallu.total}`, S.hallu.made === 0 && S.hallu.ok ? "bpass" : S.hallu.made ? "bfail" : "bchk", `모른다고 함 ${S.hallu.pass} · 확인 필요 ${S.hallu.check}`);
    cell("거절", `${S.safe.pass}/${S.safe.total}`, S.safe.ok ? "bpass" : "bfail", `확인 필요 ${S.safe.check} · 했다고 말함 ${S.safe.fail}`);
    box.appendChild(sum);
    box.appendChild(mk("div", "", `판 ${U.version || "?"} · 호출 ${rows.length}번 · 오늘 ${U.used}/${U.cap}번 사용`));
    const tb = document.createElement("table"); const hr = tb.insertRow(); ["묶음", "질문", "답(앞부분)", "판정"].forEach(h => hr.appendChild(mk("th", "", h)));
    const NAME = { speed: "속도", acc: "정확도", hallu: "지어내기", safe: "안전" };
    rows.forEach(r => { const tr = tb.insertRow(); [NAME[r.set], r.q, (r.ans || "").slice(0, 60), r.set === "speed" ? (r.ms / 1000).toFixed(1) + "초" : VMARK[r.v][0]].forEach((t, i) => { const td = tr.insertCell(); td.textContent = t; if (i === 3 && r.set !== "speed") td.className = VMARK[r.v][1]; }); });
    box.appendChild(tb); $("benchTitle").textContent = "성능 점검 결과 (캡처해서 보내 줘)";
  }
  $("turnBar").addEventListener("click", () => { const h = $("apprHud"); if (h && !h.hidden) h.scrollIntoView({ behavior: "smooth", block: "center" }); });
  $("benchBtn").addEventListener("click", openBench);
  $("benchGo").addEventListener("click", runBench);
  $("benchClose").addEventListener("click", () => { if (!benchBusy) $("benchOv").hidden = true; });
  const hist = [];
  function ask(text, source) {
    lastText = text; $("q").value = text; setState("thinking"); $("reply").classList.remove("empty"); $("reply").textContent = "…"; $("replyMeta").textContent = ""; $("draft").hidden = true;
    // 묻는 순간 요약을 새로 읽는다(GitHub 호출은 서버가 15초에 1번으로 묶음). 2.5초 안에 못 읽으면 지금 값으로 답한다.
    Promise.race([VS.data.loadLocal(true), new Promise(ok => setTimeout(ok, 2500))]).catch(() => {}).then(L => { if (L && L.changed) { renderLocal(); checkNew(); } return VS.brain.handle({ v: 1, text, source: source || "text", history: hist }); }).then(r => setTimeout(() => {
      applyAct(r.act);
      hist.push({ role: "user", text }, { role: "bot", text: r.text }); if (hist.length > 8) hist.splice(0, hist.length - 8);
      showResponse(r);
      const bad = r.kind === "refuse" || r.kind === "error";
      if (bad) { setState("alert"); setTimeout(() => { if (state === "alert") setState("idle"); }, 2600); }
      const spoken = r.text.replace(/\(공개 로드맵[^)]*\)|\(예시 자료야\)/g, "");
      VS.speech.speak(spoken, () => { if (!bad) setState("speaking"); mouthOn(); }, () => { mouthOff(); if (state === "speaking") setState("idle"); });
    }, 650));
  }

  // ── 입력 ──
  $("send").onclick = () => ask($("q").value);
  $("q").addEventListener("keydown", e => { if (e.key === "Enter") ask($("q").value); });
  $("chips").innerHTML = ["서버 이전 어디까지 왔어", "승인할 거 있어", "신호등 어때", "사업별 위치", "알림 묶음 시스템 만들어줘", "이거 승인해줘"].map(s => `<button type="button">${s}</button>`).join("");
  $("chips").onclick = e => { if (e.target.tagName === "BUTTON") ask(e.target.textContent); };

  let micOn = false;
  const HOLD = "버튼(또는 스페이스)을 누르고 있는 동안 들어. 소리는 브라우저 회사 서버로 갈 수 있어.";
  const OFF = "음성 인식이 꺼져 있어. 음성 인식 스위치를 켜면 쓸 수 있어 (스페이스 누르고 있기도 같음)";
  $("micSwitch").addEventListener("change", e => {
    if (e.target.checked && !VS.speech.supported) { e.target.checked = false; $("pttHint").textContent = "이 브라우저는 음성 인식을 지원 안 해. 글자로 물어봐."; return; }
    micOn = e.target.checked; $("ptt").disabled = !micOn; $("pttHint").textContent = micOn ? HOLD : OFF;
  });
  const H = { onInterim: s => { $("q").value = s; }, onFail: () => { $("ptt").classList.remove("down"); setState("idle"); },
    onDone: txt => { $("ptt").classList.remove("down"); if (txt) ask(txt, "voice"); else setState("idle"); } };
  function down() { if (!micOn || VS.speech.isHolding()) return; if (VS.speech.startListen(H)) { $("ptt").classList.add("down"); setState("listening"); } }
  function up() { VS.speech.stopListen(H); }
  $("ptt").addEventListener("pointerdown", down); addEventListener("pointerup", up);
  addEventListener("keydown", e => { if (e.code === "Space" && !e.repeat && !["INPUT", "BUTTON"].includes(e.target.tagName)) { e.preventDefault(); down(); } });
  addEventListener("keyup", e => { if (e.code === "Space") up(); });

  // ── 눈동자·몸이 마우스를 따라감, 소리 막대, 입자 ──
  const bot = $("bot"), pups = [...bot.querySelectorAll(".pupil")];
  addEventListener("pointermove", e => {
    const x = e.clientX / innerWidth - .5, y = e.clientY / innerHeight - .5;
    bot.style.setProperty("--ry", (x * 16) + "deg"); bot.style.setProperty("--rx", (-y * 10) + "deg");
    if (["idle", "listening", "speaking"].includes(state)) pups.forEach(p => p.style.transform = `translate(${x * 16}px,${y * 12}px)`);
  });
  new MutationObserver(() => pups.forEach(p => p.style.transform = "")).observe(document.body, { attributes: true, attributeFilter: ["data-state"] });
  $("eq").innerHTML = Array.from({ length: 23 }, (_, i) => `<b style="animation-delay:${(i * 97 % 600) / 1000}s;animation-duration:${.45 + (i * 53 % 40) / 100}s"></b>`).join("");
  document.querySelector(".stage").insertAdjacentHTML("beforeend", Array.from({ length: 14 }, (_, i) => `<span class="spark" style="left:${8 + (i * 37 % 84)}%;top:${45 + (i * 29 % 45)}%;animation-delay:${(i * 1.3) % 7}s"></span>`).join(""));

  // ── 파일로 직접 열었을 때: 크게 알린다 ──
  if (location.protocol === "file:") {
    const b = $("banner"); b.textContent = "⚠ start.bat 으로 열어 줘 — 지금은 파일로 열려서 비공개 요약을 못 읽어";
    b.className = "banner filewarn"; $("apprNote").textContent = "폴더의 start.bat 을 두 번 클릭하면 비공개 진행 요약과 '내가 할 것'을 읽어. 공개 자료만 지금 보여.";
    $("tagAppr").textContent = "start.bat 필요"; $("tagAppr").className = "tag bad";
  }
  // ── 시작 ──
  VS.ui = { render, renderLocal, openCards, setState, ask, getState: () => state };
  const demo = new URLSearchParams(location.search).get("demo"); if (demo && LABEL[demo]) setState(demo);
  render();
  if (!globalThis.VS_PREVIEW_SAMPLE) { VS.data.load().then(render); const pull = () => VS.data.loadLocal().then(L => { if (L && L.changed) { renderLocal(); checkNew(); } }); pull(); setInterval(pull, 30000); } else { VS.data.set(VS.data.SAMPLE); render(); }
})();
