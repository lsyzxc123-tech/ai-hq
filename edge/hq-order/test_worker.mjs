// hq 지시 접수 Worker 시험 (네트워크 없음): node --test edge/hq-order/test_worker.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';
import { hookTarget, handle, orderIdOf, verifyAccess, cleanText, titleOf, countOrders, LIMITS, STATUS_RE, _test } from './worker.js';

const subtle = webcrypto.subtle;
const TEAM = 'https://team-example.cloudflareaccess.com';
const AUD = 'aud-tag-example';
const OWNER_EMAIL = 'owner@example.com';
const ENV = {
  ALLOWED_ORIGIN: 'https://hq.leeyeomblockforge.dev', INBOX_REPO: 'lsyzxc123-tech/ai-hq-inbox', OWNER_LOGIN: 'lsyzxc123-tech',
  GH_TOKEN: 'gh-test-token', OWNER_EMAIL, TEAM_DOMAIN: TEAM, POLICY_AUD: AUD,
};
const NOW = Date.parse('2026-12-13T13:00:00Z');
const NOWS = Math.floor(NOW / 1000);

const enc = (o) => Buffer.from(typeof o === 'string' ? o : JSON.stringify(o)).toString('base64url');
const { publicKey, privateKey } = await subtle.generateKey(
  { name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['sign', 'verify']);
const other = await subtle.generateKey(
  { name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['sign', 'verify']);
const jwk = { ...(await subtle.exportKey('jwk', publicKey)), kid: 'k1' };

async function jwt(claims = {}, { kid = 'k1', alg = 'RS256', key = privateKey } = {}) {
  const h = enc({ alg, kid, typ: 'JWT' });
  const p = enc({ iss: TEAM, aud: [AUD], email: OWNER_EMAIL, exp: NOWS + 600, nbf: NOWS - 10, iat: NOWS - 10, ...claims });
  const sig = Buffer.from(await subtle.sign('RSASSA-PKCS1-v1_5', key, new TextEncoder().encode(h + '.' + p))).toString('base64url');
  return h + '.' + p + '.' + sig;
}

const FIRE = 'https://api.anthropic.com/v1/claude_code/routines/trig_01DTkJtB9t7Kd5vSrZ1otoMb/fire';
function fakeFetch({ issues = [], open = null, createStatus = 201, certsOk = true, fireStatus = 200 } = {}) {
  const calls = [];
  const f = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    const u = String(url);
    if (u === TEAM + '/cdn-cgi/access/certs') return new Response(JSON.stringify({ keys: [jwk] }), { status: certsOk ? 200 : 500 });
    if (u.startsWith('https://api.github.com/repos/lsyzxc123-tech/ai-hq-inbox/issues?state=open')) return new Response(JSON.stringify(open ?? issues.filter((i) => i.state === 'open')), { status: 200 });
    if (u.startsWith('https://api.github.com/repos/lsyzxc123-tech/ai-hq-inbox/issues?')) return new Response(JSON.stringify(issues), { status: 200 });
    if (u === FIRE && init.method === 'POST') return new Response('{}', { status: fireStatus });
    if (u === 'https://api.github.com/repos/lsyzxc123-tech/ai-hq-inbox/issues' && init.method === 'POST') {
      return new Response(JSON.stringify({ number: 87 }), { status: createStatus });
    }
    return new Response('{}', { status: 404 });
  };
  f.calls = calls;
  return f;
}

async function req({ token, origin = ENV.ALLOWED_ORIGIN, body = { text: '차트 AI 성적 정리해줘', rid: 'o20261213130000abcd' }, headers = {}, method = 'POST', path = '/api/order' } = {}) {
  const h = { 'content-type': 'application/json', 'x-hq-order': '1', origin, 'sec-fetch-site': 'same-origin', ...headers };
  if (token !== null) h['cf-access-jwt-assertion'] = token === undefined ? await jwt() : token;
  for (const k of Object.keys(h)) if (h[k] === undefined || h[k] === null) delete h[k];
  return new Request('https://hq.leeyeomblockforge.dev' + path, { method, headers: h, body: method === 'POST' ? (typeof body === 'string' ? body : JSON.stringify(body)) : undefined });
}

test('정상: 본인 JWT·같은 출처 → 이슈 1개, 제목 [지시], 토큰은 GitHub 로만', async () => {
  _test.reset();
  const f = fakeFetch();
  const r = await handle(await req(), ENV, f, NOW);
  assert.equal(r.status, 201);
  assert.deepEqual(await r.json(), { issue: 87, fired: false, fire: 'unset' });  // FIRE_* 없으면 깨우기 안 함
  const post = f.calls.find((c) => c.init.method === 'POST');
  assert.deepEqual(JSON.parse(post.init.body), { title: '[지시] 차트 AI 성적 정리해줘', body: '차트 AI 성적 정리해줘\n\n요청 id: o20261213130000abcd' });
  for (const c of f.calls) {
    const auth = c.init.headers && c.init.headers.authorization;
    if (auth) assert.ok(c.url.startsWith('https://api.github.com/repos/lsyzxc123-tech/ai-hq-inbox/'));
  }
  assert.equal(r.headers.get('cache-control'), 'no-store');
});

test('JWT 없음·다른 메일·다른 aud·다른 iss·만료·nbf 미래·다른 키·alg none → 403', async () => {
  _test.reset();
  const cases = [
    null,
    await jwt({ email: 'someone@example.com' }),
    await jwt({ aud: ['other-aud'] }),
    await jwt({ iss: 'https://evil.cloudflareaccess.com' }),
    await jwt({ exp: NOWS - 120 }),
    await jwt({ nbf: NOWS + 600 }),
    await jwt({}, { key: other.privateKey }),
    await jwt({}, { kid: 'unknown' }),
    enc({ alg: 'none', kid: 'k1' }) + '.' + enc({ iss: TEAM, aud: [AUD], email: OWNER_EMAIL, exp: NOWS + 600 }) + '.',
    'not.a.jwt',
  ];
  for (const token of cases) {
    const f = fakeFetch();
    const r = await handle(await req({ token }), ENV, f, NOW);
    assert.equal(r.status, 403, String(token).slice(0, 30));
    assert.ok(!f.calls.some((c) => c.init.method === 'POST'), '이슈를 만들면 안 됨');
  }
});

test('메일 대소문자·공백은 같은 사람으로', async () => {
  _test.reset();
  assert.equal(await verifyAccess(await jwt({ email: ' Owner@Example.com ' }), ENV, fakeFetch(), NOWS), OWNER_EMAIL);
});

test('CSRF: 다른 Origin·Origin 없음·cross-site·form 형식·사용자 헤더 없음 → 거부, GitHub 호출 0', async () => {
  _test.reset();
  const bad = [
    { origin: 'https://evil.example' },
    { origin: null },
    { headers: { 'sec-fetch-site': 'cross-site' } },
    { headers: { 'content-type': 'application/x-www-form-urlencoded' } },
    { headers: { 'x-hq-order': undefined } },
  ];
  for (const o of bad) {
    const f = fakeFetch();
    const r = await handle(await req(o), ENV, f, NOW);
    assert.ok([403, 415].includes(r.status), JSON.stringify(o));
    assert.equal(f.calls.length, 0);
  }
});

test('주소·메서드: /api/order POST 만', async () => {
  assert.equal((await handle(await req({ path: '/api/other' }), ENV, fakeFetch(), NOW)).status, 404);
  assert.equal((await handle(await req({ method: 'GET' }), ENV, fakeFetch(), NOW)).status, 405);
});

test('설정이 하나라도 빠지면 503 (무엇이 빠졌는지 안 알림)', async () => {
  for (const k of Object.keys(ENV)) {
    const env = { ...ENV, [k]: '' };
    const r = await handle(await req(), env, fakeFetch(), NOW);
    assert.equal(r.status, 503);
    assert.ok(!JSON.stringify(await r.json()).includes(k));
  }
});

test('글: 빈 글·2000자 초과·제로폭·제어 문자·JSON 아님·8KB 초과 → 거부', async () => {
  _test.reset();
  for (const body of [{ text: '' }, { text: '가'.repeat(2001) }, { text: '보통​글' }, { text: 'a\u0007b' }, { text: 3 }, 'not json', JSON.stringify({ text: 'a', pad: 'x'.repeat(9000) })]) {
    const f = fakeFetch();
    const r = await handle(await req({ body }), ENV, f, NOW);
    assert.ok([400, 413].includes(r.status), String(JSON.stringify(body)).slice(0, 40));
    assert.ok(!f.calls.some((c) => c.init.method === 'POST'));
  }
  assert.equal(cleanText('  둘\r\n줄  '), '둘\n줄');
  assert.equal(titleOf('가'.repeat(70)), '[지시] ' + '가'.repeat(60) + '…');
});

test('상한: 1시간 5개·열린 지시 10개 넘으면 429 (주인 [지시] 이슈만 셈)', async () => {
  _test.reset();
  const mk = (n, min, state = 'open', login = 'lsyzxc123-tech', title = '[지시] x') => ({ number: n, title, state, user: { login }, created_at: new Date(NOW - min * 60e3).toISOString() });
  const hour = [1, 2, 3, 4, 5].map((n) => mk(n, n * 5, 'closed'));
  assert.equal((await handle(await req(), ENV, fakeFetch({ issues: hour }), NOW)).status, 429);
  const open = Array.from({ length: 10 }, (_, i) => mk(i + 10, 120 + i));
  assert.equal((await handle(await req(), ENV, fakeFetch({ issues: open }), NOW)).status, 429);
  const noise = [mk(30, 1, 'open', 'someone'), mk(31, 2, 'open', 'lsyzxc123-tech', '메모'), { ...mk(32, 3), pull_request: {} }];
  assert.equal((await handle(await req(), ENV, fakeFetch({ issues: noise }), NOW)).status, 201);
  assert.deepEqual(countOrders(noise, noise, 'lsyzxc123-tech', NOW), { open: 0, lastHour: 0, dup: null, overflow: false });
  assert.equal(LIMITS.perHour, 5);
});

test('GitHub 실패·인증서 실패는 오류로 끝나고 토큰을 안 내보냄', async () => {
  _test.reset();
  const r1 = await handle(await req(), ENV, fakeFetch({ createStatus: 403 }), NOW);
  assert.equal(r1.status, 502);
  assert.ok(!JSON.stringify(await r1.json()).includes('gh-test-token'));
  _test.reset();
  assert.equal((await handle(await req(), ENV, fakeFetch({ certsOk: false }), NOW)).status, 403);
});

test('같은 요청 id 다시 보냄 → 새 이슈 없이 같은 번호 (두 번 누름·응답 끊김)', async () => {
  _test.reset();
  const prev = { number: 90, title: '[지시] 차트 AI 성적 정리해줘', body: '차트 AI 성적 정리해줘\n\n요청 id: o20261213130000abcd', state: 'open', user: { login: 'lsyzxc123-tech' }, created_at: new Date(NOW - 60e3).toISOString() };
  const f = fakeFetch({ issues: [prev] });
  const r = await handle(await req(), ENV, f, NOW);
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { issue: 90, again: true });
  assert.ok(!f.calls.some((c) => c.init.method === 'POST'));
  // 남이 쓴 같은 꼬리 글은 중복으로 안 봄
  const fake = { ...prev, user: { login: 'someone' } };
  assert.equal((await handle(await req(), ENV, fakeFetch({ issues: [fake] }), NOW)).status, 201);
});

test('목록이 넘치면(최근 50개가 다 1시간 안·열린 100개) 셀 수 없어 거절', async () => {
  _test.reset();
  const mk = (n, min, login = 'someone') => ({ number: n, title: 'x', state: 'closed', user: { login }, created_at: new Date(NOW - min * 60e3).toISOString() });
  const full = Array.from({ length: 50 }, (_, i) => mk(i + 1, 1 + i * 0.5));
  assert.equal((await handle(await req(), ENV, fakeFetch({ issues: full }), NOW)).status, 429);
  const openFull = Array.from({ length: 100 }, (_, i) => ({ ...mk(i + 200, 600), state: 'open' }));
  assert.equal((await handle(await req(), ENV, fakeFetch({ issues: [], open: openFull }), NOW)).status, 429);
  const oldFull = Array.from({ length: 50 }, (_, i) => mk(i + 1, 120 + i));
  assert.equal((await handle(await req(), ENV, fakeFetch({ issues: oldFull }), NOW)).status, 201);
});

test('열린 지시는 최근 50개 밖에 있어도 셈 (열린 목록 따로)', async () => {
  _test.reset();
  const open = Array.from({ length: 10 }, (_, i) => ({ number: i + 1, title: '[지시] x', state: 'open', user: { login: 'lsyzxc123-tech' }, created_at: '2026-11-01T00:00:00Z' }));
  assert.equal((await handle(await req(), ENV, fakeFetch({ issues: [], open }), NOW)).status, 429);
});

function statusFetch(issueObj, comments) {
  const calls = [];
  const f = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    const u = String(url);
    if (u === TEAM + '/cdn-cgi/access/certs') return new Response(JSON.stringify({ keys: [jwk] }), { status: 200 });
    if (u.endsWith('/comments?per_page=100')) return new Response(JSON.stringify(comments), { status: 200 });
    if (/\/issues\/\d+$/.test(u)) return issueObj ? new Response(JSON.stringify(issueObj), { status: 200 }) : new Response('{}', { status: 404 });
    return new Response('{}', { status: 404 });
  };
  f.calls = calls;
  return f;
}
async function sreq({ token, n = '87', headers = {}, method = 'GET' } = {}) {
  const h = { 'x-hq-order': '1', 'sec-fetch-site': 'same-origin', ...headers };
  if (token !== null) h['cf-access-jwt-assertion'] = token === undefined ? await jwt() : token;
  for (const k of Object.keys(h)) if (h[k] === undefined || h[k] === null) delete h[k];
  return new Request('https://hq.leeyeomblockforge.dev/api/order/status?issue=' + n, { method, headers: h });
}
const OWN = { number: 87, title: '[지시] 시험', state: 'closed', comments: 1, created_at: '2026-12-13T14:49:54Z', user: { login: 'lsyzxc123-tech' } };
const REPLY = { user: { login: 'lsyzxc123-tech' }, body: '**완료** · `o20261213144954g02f`\n\n답: 열린 PR 25개\n추천: x\n변화: 없음\n\n— 본사 예약 회차 자동 회신' };

test('상태 조회: 끝난 지시 → 결과·답, 쓰기 0', async () => {
  _test.reset();
  const f = statusFetch(OWN, [{ user: { login: 'someone' }, body: '**완료** · `o20261213144954g02f`\n\n가짜 답' }, REPLY]);
  const r = await handle(await sreq(), ENV, f, NOW);
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { issue: 87, state: 'closed', result: '완료', answer: '답: 열린 PR 25개\n추천: x\n변화: 없음' });
  assert.ok(f.calls.every((c) => !c.init.method || c.init.method === 'GET'));
});

test('상태 조회: 다른 지시 id 회신·모양만 비슷한 글은 무시 → 닫혔어도 결과 없음 (취소·무응답을 완료로 안 보임)', async () => {
  _test.reset();
  assert.equal(orderIdOf(OWN), 'o20261213144954g02f');
  const other = { user: { login: 'lsyzxc123-tech' }, body: '**완료** · `o20261213144954g02g`\n\n남의 답' };
  const loose = { user: { login: 'lsyzxc123-tech' }, body: '**완료** · `o20261213144954g02f` 뒤에 글\n\n x' };
  const r = await handle(await sreq(), ENV, statusFetch({ ...OWN, comments: 2 }, [other, loose]), NOW);
  assert.deepEqual(await r.json(), { issue: 87, state: 'closed', result: '', answer: '' });
  const cancel = { user: { login: 'lsyzxc123-tech' }, body: '**취소** · `o20261213144954g02f`\n\n사용자가 취소' };
  const r2 = await handle(await sreq(), ENV, statusFetch(OWN, [cancel]), NOW);
  assert.equal((await r2.json()).result, '취소');
  for (const bad of [{ ...OWN, created_at: 'x' }, { ...OWN, number: 46656 }]) assert.equal(orderIdOf(bad), null);
});

test('상태 조회: 처리 전(댓글 0) → open·답 없음, 댓글 조회 안 함', async () => {
  _test.reset();
  const f = statusFetch({ ...OWN, state: 'open', comments: 0 }, []);
  assert.deepEqual(await (await handle(await sreq(), ENV, f, NOW)).json(), { issue: 87, state: 'open', result: '', answer: '' });
  assert.ok(!f.calls.some((c) => c.url.includes('/comments')));
});

test('상태 조회: 지시 아닌 이슈·남의 이슈·없는 이슈 → 404, 번호 이상 → 400', async () => {
  _test.reset();
  for (const it of [{ ...OWN, title: '메모' }, { ...OWN, user: { login: 'x' } }, { ...OWN, pull_request: {} }, null]) {
    assert.equal((await handle(await sreq(), ENV, statusFetch(it, [REPLY]), NOW)).status, 404);
  }
  for (const n of ['0', '-1', 'abc', '1.5', '99999999']) assert.equal((await handle(await sreq({ n }), ENV, statusFetch(OWN, []), NOW)).status, 400);
});

test('상태 조회: JWT 없음·남의 메일·cross-site·헤더 없음·다른 Origin·POST → 거부, GitHub 호출 0', async () => {
  _test.reset();
  const cases = [{ token: null }, { token: await jwt({ email: 'x@example.com' }) }, { headers: { 'sec-fetch-site': 'cross-site' } },
    { headers: { 'sec-fetch-site': null } }, { headers: { 'x-hq-order': null } }, { headers: { origin: 'https://evil.example' } }, { method: 'POST' }];
  for (const c of cases) {
    const f = statusFetch(OWN, [REPLY]);
    const r = await handle(await sreq(c), ENV, f, NOW);
    assert.ok([403, 405].includes(r.status), JSON.stringify(c));
    assert.ok(!f.calls.some((x) => x.url.startsWith('https://api.github.com')));
  }
  assert.ok(STATUS_RE.test(REPLY.body));
});

test('깨우기: 새 이슈 뒤 /fire 1번, 글은 이슈 번호만, 토큰은 그 주소로만 · 재전송·실패·잘못된 주소는 안 부름', async () => {
  _test.reset();
  const env = { ...ENV, FIRE_URL: FIRE, FIRE_TOKEN: 'fire-test-token' };
  let f = fakeFetch();
  let r = await handle(await req(), env, f, NOW);
  assert.equal(r.status, 201);
  assert.deepEqual(await r.json(), { issue: 87, fired: true, fire: 'ok' });
  const fires = f.calls.filter((c) => c.url === FIRE);
  assert.equal(fires.length, 1);
  assert.deepEqual(JSON.parse(fires[0].init.body), { text: 'issue 87' });
  assert.equal(fires[0].init.headers.authorization, 'Bearer fire-test-token');
  assert.equal(fires[0].init.redirect, 'manual');  // Cloudflare Workers fetch 는 redirect 'error' 를 거부(예외)
  for (const c of f.calls) if (c.url !== FIRE && c.init.headers) assert.notEqual(c.init.headers.authorization, 'Bearer fire-test-token');
  // 실패해도 접수는 성공
  r = await handle(await req(), env, fakeFetch({ fireStatus: 401 }), NOW);
  assert.deepEqual(await r.json(), { issue: 87, fired: false, fire: '401' });
  // 시크릿 앞뒤 공백·줄바꿈은 무시
  f = fakeFetch();
  r = await handle(await req(), { ...env, FIRE_URL: ' ' + FIRE + '\n', FIRE_TOKEN: 'fire-test-token\n' }, f, NOW);
  assert.deepEqual(await r.json(), { issue: 87, fired: true, fire: 'ok' });
  assert.equal(f.calls.find((c) => c.url === FIRE).init.headers.authorization, 'Bearer fire-test-token');
  // 같은 요청 id 재전송 → 깨우지 않음
  const dupe = { number: 5, state: 'open', title: '[지시] x', body: 'x\n\n요청 id: o20261213130000abcd', created_at: '2026-12-13T12:59:00Z', user: { login: 'lsyzxc123-tech', type: 'User' }, author_association: 'OWNER' };
  f = fakeFetch({ issues: [dupe] });
  r = await handle(await req(), env, f, NOW);
  assert.equal(r.status, 200);
  assert.equal(f.calls.filter((c) => c.url === FIRE).length, 0);
  // 다른 주소(모델 호출 등)는 거부
  for (const bad of ['https://api.anthropic.com/v1/messages', 'https://evil.example/v1/claude_code/routines/trig_01DTkJtB9t7Kd5vSrZ1otoMb/fire', FIRE + '?x=1']) {
    f = fakeFetch();
    r = await handle(await req(), { ...env, FIRE_URL: bad }, f, NOW);
    assert.deepEqual(await r.json(), { issue: 87, fired: false, fire: 'bad_url' });
    assert.equal(f.calls.filter((c) => c.url === bad).length, 0);
  }
});

// F0-3 웹훅 (GPT 보고서 → Claude 깨우기)
async function hookReq(event, payload, { secret = 'hook-secret', sig = null, method = 'POST' } = {}) {
  const raw = JSON.stringify(payload);
  const key = await subtle.importKey('raw', new TextEncoder().encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const mac = Buffer.from(await subtle.sign('HMAC', key, new TextEncoder().encode(raw))).toString('hex');
  return new Request('https://hq.leeyeomblockforge.dev/api/gh-hook', {
    method, headers: { 'x-github-event': event, 'x-hub-signature-256': sig ?? 'sha256=' + mac, 'content-type': 'application/json' },
    body: method === 'POST' ? raw : undefined,
  });
}
const REPO = { full_name: 'lsyzxc123-tech/ai-hq-inbox' };
const SHA = 'a'.repeat(40);
const pushP = (added, extra = {}) => ({ ref: 'refs/heads/main', after: SHA, repository: REPO, commits: [{ added }], ...extra });
const prP = (extra = {}) => ({ action: 'opened', repository: REPO, pull_request: { number: 9, title: '[hq-bridge] 회신', head: { ref: 'gpt/x', repo: REPO }, base: { repo: REPO }, ...extra } });

test('웹훅: 서명 맞고 GPT 보고서 추가 push 면 /fire 1번, 글은 sha 한 줄', async () => {
  const env = { ...ENV, GH_HOOK_SECRET: 'hook-secret', FIRE_URL: FIRE, FIRE_TOKEN: 'fire-test-token' };
  const f = fakeFetch();
  const r = await handle(await hookReq('push', pushP(['reports/2026-12-14-gpt-review-257.md'])), env, f, NOW);
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { fired: true, fire: 'ok' });
  const fires = f.calls.filter((c) => c.url === FIRE);
  assert.equal(fires.length, 1);
  assert.deepEqual(JSON.parse(fires[0].init.body), { text: 'bridge push ' + SHA });
  assert.equal(f.calls.filter((c) => c.url !== FIRE).length, 0);  // GitHub 등 다른 호출 없음
});

test('웹훅: 서명 없음·틀림·다른 비밀값·시크릿 없음·GET 은 거부, 깨우기 0', async () => {
  const env = { ...ENV, GH_HOOK_SECRET: 'hook-secret', FIRE_URL: FIRE, FIRE_TOKEN: 'fire-test-token' };
  const p = pushP(['reports/2026-12-14-gpt-a.md']);
  for (const [rq, e, code] of [
    [await hookReq('push', p, { sig: '' }), env, 401],
    [await hookReq('push', p, { sig: 'sha256=' + '0'.repeat(64) }), env, 401],
    [await hookReq('push', p, { secret: 'other' }), env, 401],
    [await hookReq('push', p), { ...env, GH_HOOK_SECRET: '' }, 503],
    [await hookReq('push', p, { method: 'GET' }), env, 405],
  ]) {
    const f = fakeFetch();
    const r = await handle(rq, e, f, NOW);
    assert.equal(r.status, code);
    assert.equal(f.calls.length, 0);
  }
});

test('웹훅 대상 판정: GPT 보고서 추가·gpt/ [hq-bridge] PR 만, 나머지 무시', () => {
  const repo = REPO.full_name;
  assert.equal(hookTarget('push', pushP(['reports/2026-12-14-gpt-x.md']), repo), 'bridge push ' + SHA);
  assert.equal(hookTarget('push', pushP(['reports/2026-12-14-gpt-Bad_Name.md']), repo), null);  // 검사기 이름 규칙 밖
  assert.equal(hookTarget('push', pushP(['reports/2026-12-14-claude-x.md']), repo), null);  // Claude 자기 파일 → 서로 반응 루프 방지
  assert.equal(hookTarget('push', pushP(['orders.jsonl', 'reports/x-gpt-y.md']), repo), null);
  assert.equal(hookTarget('push', pushP(['reports/2026-12-14-gpt-x.md'], { ref: 'refs/heads/gpt/x' }), repo), null);
  assert.equal(hookTarget('push', pushP(['reports/2026-12-14-gpt-x.md'], { repository: { full_name: 'evil/ai-hq-inbox' } }), repo), null);
  assert.equal(hookTarget('push', pushP(['reports/2026-12-14-gpt-x.md'], { deleted: true }), repo), null);
  assert.equal(hookTarget('push', { ref: 'refs/heads/main', after: SHA, repository: REPO, commits: [{ modified: ['reports/2026-12-14-gpt-x.md'] }] }, repo), null);  // 수정만은 무시
  assert.equal(hookTarget('pull_request', prP(), repo), 'bridge pr 9');
  assert.equal(hookTarget('pull_request', { ...prP(), action: 'synchronize' }, repo), null);
  assert.equal(hookTarget('pull_request', prP({ title: '회신' }), repo), null);
  assert.equal(hookTarget('pull_request', prP({ head: { ref: 'claude/x', repo: REPO } }), repo), null);
  assert.equal(hookTarget('pull_request', prP({ head: { ref: 'gpt/x', repo: { full_name: 'fork/ai-hq-inbox' } } }), repo), null);
  assert.equal(hookTarget('issues', pushP(['reports/2026-12-14-gpt-x.md']), repo), null);
});

test('웹훅: ping 은 200·깨우기 0, 대상 아님은 200 ignored', async () => {
  const env = { ...ENV, GH_HOOK_SECRET: 'hook-secret', FIRE_URL: FIRE, FIRE_TOKEN: 'fire-test-token' };
  let f = fakeFetch();
  let r = await handle(await hookReq('ping', { zen: 'x' }), env, f, NOW);
  assert.equal(r.status, 200);
  assert.equal(f.calls.length, 0);
  f = fakeFetch();
  r = await handle(await hookReq('push', pushP(['reports/2026-12-14-claude-x.md'])), env, f, NOW);
  assert.deepEqual(await r.json(), { ignored: true });
  assert.equal(f.calls.length, 0);
});

function fakeCache({ broken = false } = {}) {
  const m = new Map();
  return {
    m,
    async match(req) { if (broken) throw new Error('x'); return m.has(req.url) ? new Response('1') : undefined; },
    async put(req, res) { if (broken) throw new Error('x'); m.set(req.url, res); },
  };
}

test('웹훅: 같은 깨우는 글 재전송은 1시간 캐시로 한 번만 깨움, 다른 sha 는 따로', async () => {
  const env = { ...ENV, GH_HOOK_SECRET: 'hook-secret', FIRE_URL: FIRE, FIRE_TOKEN: 'fire-test-token' };
  const c = fakeCache();
  const f = fakeFetch();
  const p = pushP(['reports/2026-12-14-gpt-review-257.md']);
  assert.equal((await (await handle(await hookReq('push', p), env, f, NOW, c)).json()).fired, true);
  assert.deepEqual(await (await handle(await hookReq('push', p), env, f, NOW, c)).json(), { duplicate: true });
  assert.equal(f.calls.filter((x) => x.url === FIRE).length, 1);
  const p2 = pushP(['reports/2026-12-14-gpt-review-258.md'], { after: 'b'.repeat(40) });
  assert.equal((await (await handle(await hookReq('push', p2), env, f, NOW, c)).json()).fired, true);
  assert.equal(f.calls.filter((x) => x.url === FIRE).length, 2);
});

test('웹훅: 캐시 고장이면 그냥 깨움(fail open, 처리 중복은 claim 이 막음), 깨우기 실패는 캐시에 안 넣음', async () => {
  const env = { ...ENV, GH_HOOK_SECRET: 'hook-secret', FIRE_URL: FIRE, FIRE_TOKEN: 'fire-test-token' };
  const p = pushP(['reports/2026-12-14-gpt-review-257.md']);
  const f = fakeFetch();
  assert.equal((await (await handle(await hookReq('push', p), env, f, NOW, fakeCache({ broken: true }))).json()).fired, true);
  const c = fakeCache();
  const bad = { ...env, FIRE_TOKEN: '' };
  const r = await (await handle(await hookReq('push', p), bad, fakeFetch(), NOW, c)).json();
  assert.equal(r.fired, false);
  assert.equal(c.m.size, 0);  // 실패는 재전송으로 다시 깨울 수 있어야 함
});

// ---- 결정 버튼 (/api/decision) ----
const H40 = 'a'.repeat(40);
const DEC = { repo: 'ai-hq', number: 262, decision: '승인', head: H40, rid: 'o20261214000000abcd' };
const dreq = (over = {}, o = {}) => req({ path: '/api/decision', body: { ...DEC, ...over }, ...o });

test('결정: 정상 → [결정] 이슈 1개, 본문에 결정·저장소·PR·head·요청 id, 깨우기·머지 호출 없음', async () => {
  _test.reset();
  const f = fakeFetch();
  const r = await handle(await dreq(), ENV, f, NOW);
  assert.equal(r.status, 201);
  assert.deepEqual(await r.json(), { issue: 87 });
  const post = f.calls.find((c) => c.init.method === 'POST' && c.url.endsWith('/issues'));
  assert.deepEqual(JSON.parse(post.init.body), { title: '[결정] ai-hq#262 승인', body: `결정: 승인\n저장소: ai-hq\nPR: 262\nhead: ${H40}\n\n요청 id: o20261214000000abcd` });
  assert.equal(f.calls.filter((c) => c.url.includes('anthropic.com') || c.url.includes('/merge') || c.url.includes('/pulls')).length, 0);
});

test('결정: 거절·보류 접수, 취소는 head 없이도 접수', async () => {
  for (const [decision, head] of [['거절', H40], ['보류', H40], ['취소', '']]) {
    _test.reset();
    const r = await handle(await dreq({ decision, head }), ENV, fakeFetch(), NOW);
    assert.equal(r.status, 201, decision);
  }
});

test('결정: 잘못된 값은 400 (결정 값·head 없음/짧음/대문자 외 모양·저장소 경로 문자·번호·요청 id)', async () => {
  const bad = [{ decision: '머지' }, { decision: '승인', head: '' }, { head: 'abc1234' }, { head: 'g'.repeat(40) },
    { repo: '../x' }, { repo: 'a/b' }, { repo: '' }, { number: 0 }, { number: '262' }, { number: 1.5 }, { rid: 'd20261214000000abcd' }, { rid: 'x' }];
  for (const over of bad) {
    _test.reset();
    const f = fakeFetch();
    const r = await handle(await dreq(over), ENV, f, NOW);
    assert.equal(r.status, 400, JSON.stringify(over));
    assert.equal(f.calls.filter((c) => c.init.method === 'POST' && c.url.endsWith('/issues')).length, 0);
  }
});

test('결정: JWT 없음·다른 출처·헤더 없음·GET → 이슈 안 만듦', async () => {
  const cases = [
    [await dreq({}, { token: null }), 403], [await dreq({}, { origin: 'https://evil.example' }), 403],
    [await dreq({}, { headers: { 'x-hq-order': null } }), 403], [await dreq({}, { headers: { 'sec-fetch-site': 'cross-site' } }), 403],
    [await dreq({}, { headers: { 'content-type': 'text/plain' } }), 415], [await req({ path: '/api/decision', method: 'GET' }), 405],
  ];
  for (const [rq, st] of cases) {
    _test.reset();
    const f = fakeFetch();
    const r = await handle(rq, ENV, f, NOW);
    assert.equal(r.status, st);
    assert.equal(f.calls.filter((c) => c.init.method === 'POST' && c.url.endsWith('/issues')).length, 0);
  }
});

test('결정: 같은 요청 id 다시 → 새 이슈 없이 같은 번호, 시간당·열린 상한 429, 지시 이슈는 안 셈', async () => {
  const mk = (n, title, body, at = '2026-12-13T12:59:00Z', state = 'open') => ({ number: n, title, body, state, created_at: at, user: { login: 'lsyzxc123-tech' } });
  _test.reset();
  let f = fakeFetch({ issues: [mk(70, '[결정] ai-hq#262 승인', `x\n\n요청 id: ${DEC.rid}`)] });
  let r = await handle(await dreq(), ENV, f, NOW);
  assert.deepEqual(await r.json(), { issue: 70, again: true });
  assert.equal(r.status, 200);
  _test.reset();
  f = fakeFetch({ issues: Array.from({ length: 20 }, (_, i) => mk(10 + i, '[결정] ai-hq#1 보류', 'x')) });
  assert.equal((await handle(await dreq({ rid: 'o20261214000001abcd' }), ENV, f, NOW)).status, 429);
  _test.reset();
  f = fakeFetch({ issues: Array.from({ length: 5 }, (_, i) => mk(10 + i, '[지시] 아무거나', 'x')) });
  assert.equal((await handle(await dreq({ rid: 'o20261214000002abcd' }), ENV, f, NOW)).status, 201);  // 지시 5개(지시 상한)는 결정에 영향 없음
});

test('제목 자르기: 이모지 한가운데서 끊지 않음(깨진 글자 0), 60글자 단위', () => {
  const t = titleOf('😀'.repeat(61));
  assert.equal(t, '[지시] ' + '😀'.repeat(60) + '…');
  assert.ok(!t.includes('�') && !/[\ud800-\udbff](?![\udc00-\udfff])/.test(t));
  assert.equal(titleOf('a😀'.repeat(29) + 'b'), '[지시] ' + 'a😀'.repeat(29) + 'b');
});

test('외부 호출마다 시간 제한 신호가 붙음, 깨우기가 매달려도(중단) 접수는 201', async () => {
  _test.reset();
  const env = { ...ENV, FIRE_URL: FIRE, FIRE_TOKEN: 'tok-test' };
  const base = fakeFetch();
  const f = async (url, init = {}) => {
    if (String(url) === FIRE) { f.calls.push({ url: String(url), init }); throw new DOMException('timed out', 'TimeoutError'); }
    return base(url, init);
  };
  f.calls = [];
  const r = await handle(await req(), env, f, NOW);
  assert.equal(r.status, 201);
  assert.deepEqual(await r.json(), { issue: 87, fired: false, fire: 'timeout' });
  const all = [...base.calls, ...f.calls].filter((c) => !c.url.includes('cloudflareaccess'));
  assert.ok(all.length >= 4);
  for (const c of all) assert.ok(c.init.signal instanceof AbortSignal, c.url);
});
