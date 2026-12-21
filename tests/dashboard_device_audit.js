// 본사 대시보드 모바일·PC 화면 자동 점검 (읽기만, 12-21 야간 점검 09). 사용: node dashboard_device_audit.js <site/index.html> <비밀번호> <사진 폴더> [사진 1|0] [밝은 모드 1|0]
// 실자료로 돌릴 때는 로컬에서 시험용 비밀번호로 publish.py 를 돌린 사이트를 쓴다 (실제 비밀번호·자료를 저장소에 남기지 않음).
// 기기마다 7개 탭을 열어 가로 넘침·화면 밖 요소·글자 잘림·겹침·터치 영역·콘솔 오류·명암비를 잰다.
const { chromium, devices } = require('playwright');
const path = require('path');
const [, , HTML, PW, OUT, SHOTS = '1', LIGHT = '1'] = process.argv;
const TABS = ['summary', 'orders', 'approve', 'road', 'org', 'score', 'cost'];
const TARGETS = [
  { name: 'iPhone 13', ctx: { ...devices['iPhone 13'] } },
  { name: 'Pixel 7', ctx: { ...devices['Pixel 7'] } },
  { name: 'Galaxy S9+', ctx: { ...devices['Galaxy S9+'] } },
  { name: 'PC 1366', ctx: { viewport: { width: 1366, height: 768 }, deviceScaleFactor: 1 } },
];

function measure() {
  const W = window.innerWidth;
  const vis = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && e.offsetParent !== null || s.position === 'fixed' && r.width > 0; };
  const label = (e) => (e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.') : '') + ' "' + (e.innerText || e.value || e.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 30) + '"');
  const scrollerOf = (e) => { for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) { const s = getComputedStyle(p); if (/(auto|scroll|hidden|clip)/.test(s.overflowX) && p.scrollWidth > p.clientWidth + 1) return p; } return null; };
  // 닫힌 <details> 안(요약 줄 제외)은 그려지지 않는 칸이라 뺀다 (Chromium 은 content-visibility:hidden 으로 두어 좌표가 남음)
  const shut = (e) => { const d = e.closest('details:not([open])'); return !!d && !(e.closest('summary') && e.closest('summary').parentElement === d); };
  const all = [...document.querySelectorAll('#app *')].filter((e) => vis(e) && !shut(e));
  // 1) 화면 밖으로 나간 요소 (가로 스크롤 상자 안은 의도된 넘침이라 뺌)
  const offscreen = all.filter((e) => { const r = e.getBoundingClientRect(); return (r.right > W + 1 || r.left < -1) && !scrollerOf(e) && getComputedStyle(e).position !== 'fixed'; })
    .filter((e) => ![...e.children].length || e.innerText).map(label);
  // 2) 글자 잘림: 넘침을 숨기는데 말줄임(…)도 title 도 없음
  const clipped = all.filter((e) => { const s = getComputedStyle(e); return /(hidden|clip)/.test(s.overflowX) && e.scrollWidth > e.clientWidth + 2 && s.textOverflow !== 'ellipsis' && !e.title && (e.innerText || '').trim() && !e.querySelector('svg,canvas,img'); }).map(label);
  const ellipsisNoTitle = all.filter((e) => { const s = getComputedStyle(e); return s.textOverflow === 'ellipsis' && e.scrollWidth > e.clientWidth + 2 && !e.title && !e.closest('[title]'); }).map(label);
  // 2b) 세로로 넘쳐 흘러나온 글자: 높이가 고정된 상자(배지 등)에서 글이 접혀 아래로 삐져나옴
  const spill = all.filter((e) => { const s = getComputedStyle(e); return s.overflowY === 'visible' && s.display !== 'inline' && e.scrollHeight > e.clientHeight + 2 && e.clientHeight > 0 && e.clientHeight < 40 && [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim()) && !e.children.length; }).map(label);
  // 3) 누를 수 있는 것: 크기와 겹침
  const tap = all.filter((e) => e.matches('a[href],button,[role=button],input:not([type=hidden]),select,textarea,summary,[onclick],[tabindex]:not([tabindex="-1"])'));
  const inline = (e) => e.tagName === 'A' && getComputedStyle(e).display === 'inline' && e.parentElement && (e.parentElement.innerText || '').trim().length > (e.innerText || '').trim().length + 8; // 문장 속 링크는 크기 규칙 예외(WCAG 2.5.8)
  const pinned = (e) => { for (let p = e; p && p !== document.body; p = p.parentElement) { const ps = getComputedStyle(p).position; if (ps === 'fixed' || ps === 'sticky') return p; } return null; };
  const sizes = tap.map((e) => { const r = e.getBoundingClientRect(); return { e, w: r.width, h: r.height, r }; });
  const small44 = sizes.filter((s) => !inline(s.e) && (s.w < 44 || s.h < 44)).map((s) => label(s.e) + ` ${Math.round(s.w)}x${Math.round(s.h)}`);
  const small24 = sizes.filter((s) => !inline(s.e) && (s.w < 24 || s.h < 24)).map((s) => label(s.e) + ` ${Math.round(s.w)}x${Math.round(s.h)}`);
  const overlaps = [];
  for (let i = 0; i < sizes.length; i++) for (let j = i + 1; j < sizes.length; j++) {
    const a = sizes[i], b = sizes[j];
    if (a.e.contains(b.e) || b.e.contains(a.e)) continue;
    if (pinned(a.e) !== pinned(b.e)) continue; // 고정(sticky·fixed) 막대 아래로 스크롤된 내용은 겹침 아님
    const x = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left), y = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
    if (x > 2 && y > 2) overlaps.push(label(a.e) + ' ↔ ' + label(b.e));
  }
  // 4) 명암비 (글자 있는 요소, 배경은 위로 올라가며 첫 불투명 색)
  const rgb = (c) => { const m = c.match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(/[ ,/]+/).filter(Boolean).map(Number); return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 }; };
  const lum = (c) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }; return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
  const bgOf = (e) => { for (let p = e; p; p = p.parentElement) { const c = rgb(getComputedStyle(p).backgroundColor); if (c && c.a >= 0.95) return c; } return rgb(getComputedStyle(document.body).backgroundColor) || { r: 255, g: 255, b: 255 }; };
  const low = [];
  let textEls = 0;
  for (const e of all) {
    if (![...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) continue;
    textEls++;
    const s = getComputedStyle(e); const fg = rgb(s.color); if (!fg || fg.a < 0.5 || parseFloat(s.opacity) < 0.5) continue;
    const bg = bgOf(e); const L1 = lum(fg), L2 = lum(bg); const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
    const big = parseFloat(s.fontSize) >= 24 || parseFloat(s.fontSize) >= 18.66 && parseInt(s.fontWeight, 10) >= 700;
    if (ratio < (big ? 3 : 4.5)) low.push(label(e) + ' ' + ratio.toFixed(2));
  }
  const fonts = all.filter((e) => [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())).map((e) => parseFloat(getComputedStyle(e).fontSize));
  return {
    scrollW: document.documentElement.scrollWidth, innerW: W, bodyBg: getComputedStyle(document.body).backgroundColor,
    offscreen: offscreen.slice(0, 15), offscreenN: offscreen.length, clipped: clipped.slice(0, 15), clippedN: clipped.length,
    spill: spill.slice(0, 10), spillN: spill.length, ellipsisNoTitle: ellipsisNoTitle.slice(0, 10), ellipsisNoTitleN: ellipsisNoTitle.length,
    tapN: tap.length, small44N: small44.length, small44: small44.slice(0, 20), small24N: small24.length, small24: small24.slice(0, 20),
    overlapN: overlaps.length, overlaps: overlaps.slice(0, 10), textEls, lowContrastN: low.length, lowContrast: low.slice(0, 15),
    minFont: fonts.length ? Math.min(...fonts) : null, under12: fonts.filter((f) => f < 12).length,
  };
}

(async () => {
  const b = await chromium.launch();
  const result = { html: path.basename(HTML), devices: [] };
  const run = async (t, scheme, shots) => {
    const ctx = await b.newContext({ ...t.ctx, colorScheme: scheme });
    const p = await ctx.newPage();
    const errs = [], warns = [];
    p.on('pageerror', (e) => errs.push('pageerror: ' + String(e).slice(0, 200)));
    p.on('console', (m) => { if (m.type() === 'error') errs.push('console: ' + m.text().slice(0, 200)); else if (m.type() === 'warning') warns.push(m.text().slice(0, 120)); });
    await p.goto('file://' + path.resolve(HTML));
    const gateW = await p.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
    await p.fill('#pw', PW); await p.click('#gate button');
    await p.waitForSelector('#app:not([hidden])', { timeout: 120000 }); await p.waitForTimeout(800);
    const dev = { device: t.name, scheme, viewport: p.viewportSize(), dsf: t.ctx.deviceScaleFactor || 1, gateW, tabs: {} };
    for (const v of TABS) {
      await p.evaluate((v) => { const el = [...document.querySelectorAll('.hq-tab')].find((x) => x.dataset.v === v); if (el) el.click(); window.scrollTo(0, 0); }, v);
      await p.waitForTimeout(500);
      dev.tabs[v] = await p.evaluate(measure);
      if (shots) {
        const safe = t.name.replace(/[^A-Za-z0-9]+/g, '');
        await p.screenshot({ path: path.join(OUT, `${safe}-${scheme}-${v}.jpg`), type: 'jpeg', quality: 55, fullPage: false });
      }
    }
    dev.errors = errs; dev.warnings = warns.slice(0, 5);
    await ctx.close();
    return dev;
  };
  for (const t of TARGETS) result.devices.push(await run(t, 'dark', SHOTS === '1'));
  // 밝은 모드 선호 기기: 화면이 고정 어두운 테마를 지키는지(같은 배경)와 명암비만 다시 본다
  if (LIGHT === '1') for (const t of [TARGETS[0], TARGETS[3]]) result.devices.push(await run(t, 'light', false));
  // 사람이 볼 사진: 배율 2 고정, 요약 탭 전체
  if (SHOTS === '1') {
    for (const [nm, vp] of [['phone390', { width: 390, height: 844 }], ['pc1366', { width: 1366, height: 768 }]]) {
      const ctx = await b.newContext({ viewport: vp, deviceScaleFactor: 2, isMobile: nm.startsWith('phone'), hasTouch: nm.startsWith('phone') });
      const p = await ctx.newPage(); await p.goto('file://' + path.resolve(HTML));
      await p.fill('#pw', PW); await p.click('#gate button'); await p.waitForSelector('#app:not([hidden])', { timeout: 120000 }); await p.waitForTimeout(800);
      for (const v of ['summary', 'approve', 'road']) {
        await p.evaluate((v) => { const el = [...document.querySelectorAll('.hq-tab')].find((x) => x.dataset.v === v); if (el) el.click(); window.scrollTo(0, 0); }, v);
        await p.waitForTimeout(500);
        const h = Math.min(await p.evaluate(() => document.documentElement.scrollHeight), 12000);
        await p.screenshot({ path: path.join(OUT, `human-${nm}-${v}.jpg`), type: 'jpeg', quality: 60, clip: { x: 0, y: 0, width: vp.width, height: h }, fullPage: true });
      }
      await ctx.close();
    }
  }
  await b.close();
  console.log(JSON.stringify(result));
})().catch((e) => { console.error(String(e)); process.exit(1); });
