// 말층: 듣기(브라우저 음성 인식, 기본 꺼짐)와 읽어 주기(이 기기 목소리만). 뜻은 모르고 글자만 넘긴다.
"use strict";
globalThis.VS = globalThis.VS || {};
(function () {
  const SR = globalThis.SpeechRecognition || globalThis.webkitSpeechRecognition;
  let rec = null, holding = false;

  function pickVoice() {
    if (!("speechSynthesis" in globalThis)) return null;
    // 원격 목소리(소리 전송 가능)는 쓰지 않는다.
    return speechSynthesis.getVoices().filter(v => v.lang && v.lang.toLowerCase().startsWith("ko") && v.localService)[0] || null;
  }
  // 읽기: 시작·끝 콜백만. 목소리가 없으면 글자 길이로 시간을 흉내 내 입 모양만 움직인다.
  const RATE = { slow: .85, m: 1.05, fast: 1.3 }; let rateKey = "m";
  const setRate = k => { if (RATE[k]) rateKey = k; };
  function speak(text, onStart, onEnd) {
    const v = pickVoice();
    if (!v) { onStart(); setTimeout(onEnd, Math.min(6000, 900 + text.length * 70)); return; }
    const u = new SpeechSynthesisUtterance(text); u.voice = v; u.lang = "ko-KR"; u.rate = RATE[rateKey];
    u.onstart = onStart; u.onend = u.onerror = onEnd;
    speechSynthesis.cancel(); speechSynthesis.speak(u);
  }
  function cancelSpeak() { if ("speechSynthesis" in globalThis) speechSynthesis.cancel(); }

  // 듣기: 누르고 있는 동안만. onInterim(글자), onDone(최종 글자 or ""), onFail().
  function startListen(h) {
    if (!SR || holding) return false;
    holding = true; cancelSpeak();
    rec = new SR(); rec.lang = "ko-KR"; rec.interimResults = true; rec.continuous = false;
    let fin = "", last = "";
    rec.onresult = e => { let s = ""; for (const r of e.results) { s += r[0].transcript; if (r.isFinal) fin = s; } last = s; h.onInterim(s); };
    rec.onerror = () => { holding = false; h.onFail(); };
    rec.onend = () => { if (holding) { holding = false; h.onDone(fin || last); } };
    try { rec.start(); } catch (_) { holding = false; h.onFail(); }
    rec._get = () => fin || last;
    return true;
  }
  function stopListen(h) {
    if (!holding) return; holding = false;
    const r = rec; let txt = ""; try { txt = r._get(); r.onend = null; r.stop(); } catch (_) {}
    h.onDone(txt);
  }
  VS.speech = { supported: !!SR, setRate, speak, cancelSpeak, startListen, stopListen, isHolding: () => holding };
})();
