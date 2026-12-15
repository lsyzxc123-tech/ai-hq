// 실시간 관제 시제품 화면 시험용 브라우저 조종기. test_live_browser.py 가 줄 단위 JSON 으로 시킨다.
const { chromium } = require('playwright');
const readline = require('readline');
const port = process.argv[2], stale = process.argv[3] || '2000', mobile = process.argv[4] === 'mobile';
(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext(mobile ? { bypassCSP: true, viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true } : { bypassCSP: true }); // 조종기가 문자열 조건을 쓰려면 필요. CSP 헤더 자체는 test_live_state 가 따로 확인
  const p = await ctx.newPage();
  const external = [];
  p.on('request', r => { const u = r.url(); if (!u.startsWith('http://127.0.0.1:' + port) && !u.startsWith('data:')) external.push(u); });
  const errs = []; p.on('pageerror', e => errs.push(String(e)));
  await p.goto(`http://127.0.0.1:${port}/?stale=${stale}`);
  await p.evaluate(() => { window.__marker = 1; });
  const snap = () => p.evaluate(() => ({
    units: Object.fromEntries([...document.querySelectorAll('.unit')].map(e => [e.dataset.unit, e.dataset.state])),
    tasks: Object.fromEntries([...document.querySelectorAll('tr.t')].map(e => [e.dataset.unit + '/' + e.dataset.task, e.dataset.state])),
    down: document.body.classList.contains('down'), bannerShown: getComputedStyle(document.getElementById('banner')).display !== 'none',
    conn: document.getElementById('conn').textContent, verify: document.getElementById('verify').textContent,
    srcs: Object.fromEntries([...document.querySelectorAll('.src')].map(e => [e.dataset.src, e.textContent])),
    marker: window.__marker, mode: window.__live && window.__live.mode, digest: window.__live && window.__live.digest,
  }));
  const rl = readline.createInterface({ input: process.stdin });
  const reply = o => console.log(JSON.stringify(o));
  reply({ ready: true });
  for await (const line of rl) {
    const c = JSON.parse(line);
    try {
      if (c.cmd === 'snap') reply({ snap: await snap(), external, errs });
      else if (c.cmd === 'wait') {   // c.js: 화면 안에서 true 가 될 때까지
        await p.waitForFunction(c.js, null, { timeout: c.timeout || 8000 });
        reply({ ok: true, snap: await snap(), external, errs });
      } else if (c.cmd === 'eval') reply({ value: await p.evaluate(c.js) });
      else if (c.cmd === 'shot') { await p.screenshot({ path: c.path }); reply({ ok: true }); }
      else if (c.cmd === 'quit') { await b.close(); process.exit(0); }
    } catch (e) { reply({ ok: false, error: String(e).slice(0, 300), snap: await snap().catch(() => null) }); }
  }
})();
