// hq 지시 접수 Worker (Cloudflare Workers Free). 한 가지 일만 한다:
// hq 사이트의 '보내기' → 이 Worker(POST /api/order) → 비공개 보관함 ai-hq-inbox 에 '[지시] …' 이슈 1개 생성.
// 처리·회신은 지금처럼 예약 회차가 한다 (dashboard/orders.py import-issues → 처리 → issue-replies).
//
// 지키는 것
// - Cloudflare Access 가 앞에서 막고, 이 Worker 도 요청마다 Access JWT 를 직접 검증한다 (서명 RS256·iss·aud·exp·nbf·본인 메일).
//   Access 를 통과했다는 사실은 '접수 자격' 일 뿐 승인 근거가 아니다. 지시 글로 승인·돈·삭제·공개·비밀값은 안 된다 (지시처리.md 3절).
// - CSRF: Origin 이 hq 주소와 같아야 하고, Sec-Fetch-Site 가 있으면 same-origin, Content-Type application/json, 사용자 정의 헤더 X-HQ-Order: 1.
// - 상한: 최근 1시간에 만든 지시 이슈 수·열린 지시 이슈 수를 GitHub 에서 직접 세어 넘으면 429 (Cloudflare 저장소 안 씀). 목록이 넘치면 거절.
//   읽고 만드는 사이가 원자적이지 않아 동시 요청은 상한을 조금 넘을 수 있다(근사치) → 시범은 한 번에 하나.
// - 중복: 사이트가 보낸 요청 id(rid)를 본문 끝 줄에 남기고, 같은 rid 가 이미 있으면 새로 안 만들고 그 번호를 돌려준다.
// - 토큰: 보관함 하나에 Issues 읽기·쓰기만 있는 fine-grained 토큰(만료 있음)을 Worker 시크릿 GH_TOKEN 에만 둔다. 응답·로그에 안 나온다.
// - 글: 1~2000자, 제어 문자·보이지 않는 글자(제로폭·방향 제어·태그 문자) 거부. 이슈 본문 = 글 그대로.
// - 이 Worker 는 읽기(목록·이슈 하나·그 댓글)와 이슈 만들기 말고 GitHub 에 아무것도 안 한다. 댓글·닫기·머지·워크플로 실행 없음.
//
// 결정 버튼(승인·거절·보류·취소)은 /api/decision 으로 같은 방식의 '[결정]' 이슈만 만든다 (아래 decision 주석).
//
// 설정 (wrangler.toml vars + 시크릿): ALLOWED_ORIGIN, INBOX_REPO, OWNER_LOGIN / 시크릿 GH_TOKEN, OWNER_EMAIL, TEAM_DOMAIN, POLICY_AUD

export const TIMEOUT_MS = { gh: 10000, fire: 20000 };  // 응답 없는 외부 호출이 Worker 를 붙잡지 않게. GitHub 쓰기가 시간 초과여도 같은 rid 로 다시 보내면 중복 방지가 받아 줌
export const LIMITS = { maxText: 2000, maxBody: 8192, perHour: 5, maxOpen: 10, skewSec: 60, titleChars: 60, recent: 50, openPage: 100 };
export const REQ_RE = /^o[0-9]{14}[a-z0-9]{4}$/;  // 사이트가 만든 요청 id (같은 요청 다시 보내도 이슈 1개)
export const reqMark = (rid) => '\n\n요청 id: ' + rid;
const INVISIBLE = /[​-‏‪-‮⁠-⁤⁦-⁩﻿\u{e0000}-\u{e007f}]/u;
const CONTROL = /[\x00-\x08\x0b-\x1f\x7f]/;

let certCache = { at: 0, keys: null, url: '' };

const json = (status, obj) => new Response(JSON.stringify(obj), {
  status,
  headers: {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
    'x-content-type-options': 'nosniff',
    'referrer-policy': 'no-referrer',
  },
});

const b64url = (s) => {
  const t = s.replace(/-/g, '+').replace(/_/g, '/');
  const bin = atob(t + '='.repeat((4 - (t.length % 4)) % 4));
  return Uint8Array.from(bin, (c) => c.charCodeAt(0));
};
const dec = (u8) => new TextDecoder().decode(u8);

async function accessKeys(env, fetchImpl, now) {
  const url = env.TEAM_DOMAIN.replace(/\/+$/, '') + '/cdn-cgi/access/certs';
  if (certCache.keys && certCache.url === url && now - certCache.at < 3600) return certCache.keys;
  const r = await fetchImpl(url, { headers: { accept: 'application/json' } });
  if (!r.ok) throw new Error('certs');
  const j = await r.json();
  if (!j || !Array.isArray(j.keys)) throw new Error('certs');
  certCache = { at: now, keys: j.keys, url };
  return j.keys;
}

// Access JWT 검증 → 메일(소문자) 또는 null. 문서: Cloudflare One 'Validate JWTs' (iss=팀 도메인, aud ∋ AUD 태그, RS256, kid 는 keys 에서)
export async function verifyAccess(token, env, fetchImpl = fetch, nowSec = Math.floor(Date.now() / 1000)) {
  if (typeof token !== 'string' || token.length > 8192) return null;
  const parts = token.split('.');
  if (parts.length !== 3) return null;
  let head, claims;
  try {
    head = JSON.parse(dec(b64url(parts[0])));
    claims = JSON.parse(dec(b64url(parts[1])));
  } catch (e) { return null; }
  if (!head || head.alg !== 'RS256' || typeof head.kid !== 'string') return null;
  let keys;
  try { keys = await accessKeys(env, fetchImpl, nowSec); } catch (e) { return null; }
  let jwk = keys.find((k) => k && k.kid === head.kid && k.kty === 'RSA');
  if (!jwk) {  // 키 교체 직후: 캐시 비우고 한 번만 다시 받음
    certCache = { at: 0, keys: null, url: '' };
    try { keys = await accessKeys(env, fetchImpl, nowSec); } catch (e) { return null; }
    jwk = keys.find((k) => k && k.kid === head.kid && k.kty === 'RSA');
    if (!jwk) return null;
  }
  let ok = false;
  try {
    const key = await crypto.subtle.importKey('jwk', { kty: 'RSA', n: jwk.n, e: jwk.e, alg: 'RS256', ext: true },
      { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' }, false, ['verify']);
    ok = await crypto.subtle.verify('RSASSA-PKCS1-v1_5', key, b64url(parts[2]),
      new TextEncoder().encode(parts[0] + '.' + parts[1]));
  } catch (e) { return null; }
  if (!ok || !claims || typeof claims !== 'object') return null;
  const iss = env.TEAM_DOMAIN.replace(/\/+$/, '');
  const aud = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (claims.iss !== iss || !aud.includes(env.POLICY_AUD)) return null;
  if (typeof claims.exp !== 'number' || claims.exp <= nowSec - LIMITS.skewSec) return null;
  if (typeof claims.nbf === 'number' && claims.nbf > nowSec + LIMITS.skewSec) return null;
  if (typeof claims.email !== 'string') return null;
  const email = claims.email.trim().toLowerCase();
  return email === String(env.OWNER_EMAIL || '').trim().toLowerCase() && email ? email : null;
}

export function cleanText(v) {
  if (typeof v !== 'string') return null;
  const t = v.replace(/\r\n/g, '\n').trim();
  if (!t || t.length > LIMITS.maxText || CONTROL.test(t) || INVISIBLE.test(t)) return null;
  return t;
}

export function titleOf(text) {
  const first = Array.from(text.split('\n')[0]);  // 글자(코드 포인트) 단위: UTF-16 로 자르면 이모지 한가운데서 끊겨 깨진 글자(U+FFFD)가 제목에 들어가고, 처리 쪽이 본문과 제목을 다른 글로 봐 지시가 두 번 적힘
  return '[지시] ' + (first.length > LIMITS.titleChars ? first.slice(0, LIMITS.titleChars).join('') + '…' : first.join(''));
}

// 지시 이슈인지 (계정 주인이 쓴 '[지시]' 이슈, PR 제외)
const isOrder = (it, owner, prefix = '[지시]') => !!it && !it.pull_request && !!it.user && it.user.login === owner && String(it.title || '').startsWith(prefix);

// 최근(1시간) 지시 수·같은 요청 id 이슈 찾기. recent = 만든 순 최근 목록, open = 열린 목록.
// 목록이 꽉 찼는데 가장 오래된 것도 1시간 안이면(넘침) 셀 수 없음 → 거절(fail closed). 열린 목록이 꽉 차도 거절.
export function countOrders(recent, open, owner, nowMs, rid = '', prefix = '[지시]') {
  const r = Array.isArray(recent) ? recent : [];
  const o = Array.isArray(open) ? open : [];
  let lastHour = 0, dup = null, oldest = Infinity;
  for (const it of r) {
    const t = Date.parse(it && it.created_at);
    if (Number.isFinite(t)) oldest = Math.min(oldest, t);
    if (!isOrder(it, owner, prefix)) continue;
    if (Number.isFinite(t) && nowMs - t < 3600e3) lastHour += 1;
    if (rid && dup === null && String(it.body || '').endsWith(reqMark(rid))) dup = it.number;
  }
  const overflow = (r.length >= LIMITS.recent && nowMs - oldest < 3600e3) || o.length >= LIMITS.openPage;
  return { open: o.filter((it) => isOrder(it, owner, prefix)).length, lastHour, dup, overflow };
}

const gh = (env, fetchImpl, path, init = {}) => fetchImpl('https://api.github.com/repos/' + env.INBOX_REPO + path, {
  ...init,
  signal: AbortSignal.timeout(TIMEOUT_MS.gh),
  headers: {
    accept: 'application/vnd.github+json',
    authorization: 'Bearer ' + env.GH_TOKEN,
    'user-agent': 'hq-order-worker',
    'x-github-api-version': '2022-11-28',
    ...(init.body ? { 'content-type': 'application/json' } : {}),
  },
});

const configured = (env) => ['ALLOWED_ORIGIN', 'INBOX_REPO', 'OWNER_LOGIN', 'GH_TOKEN', 'OWNER_EMAIL', 'TEAM_DOMAIN', 'POLICY_AUD'].every((k) => env[k]);

// 상태 조회 (GET /api/order/status?issue=N): hq 화면이 보낸 지시 하나의 상태·답만 몇 초 간격으로 읽는다.
// 같은 Access JWT·본인 메일 검사, 같은 출처(Sec-Fetch-Site same-origin 필수)·사용자 헤더. 계정 주인의 '[지시]' 이슈만,
// 답은 계정 주인이 쓴 회신 댓글(첫 줄 '**상태** · `id`') 하나만 돌려준다. GitHub 에는 읽기 2번뿐(이슈·댓글), 쓰기 없음.
// 이슈 → 지시 id (dashboard/orders.py issue_order_id 와 같은 규칙: o + 작성 시각 14자리 + g + 번호 36진수 3자리)
export function orderIdOf(it) {
  const n = it && it.number, at = String((it && it.created_at) || '');
  if (!Number.isInteger(n) || n <= 0 || n > 46655 || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(at)) return null;
  return 'o' + at.replace(/\D/g, '') + 'g' + n.toString(36).padStart(3, '0');
}
export const STATUS_RE = /^\*\*(완료|승인 필요|막힘|취소)\*\* · `o[0-9]{14}[a-z0-9]{4}`\n/;
async function status(request, env, fetchImpl, nowMs, url) {
  if (request.method !== 'GET') return json(405, { error: 'GET 만' });
  if (!configured(env)) return json(503, { error: '설정 빠짐' });
  if (request.headers.get('sec-fetch-site') !== 'same-origin') return json(403, { error: '출처 거부' });
  const origin = request.headers.get('origin');
  if (origin && origin !== env.ALLOWED_ORIGIN) return json(403, { error: '출처 거부' });
  if (request.headers.get('x-hq-order') !== '1') return json(403, { error: '헤더 없음' });
  const email = await verifyAccess(request.headers.get('cf-access-jwt-assertion'), env, fetchImpl, Math.floor(nowMs / 1000));
  if (!email) return json(403, { error: '본인 확인 실패' });
  const n = Number(url.searchParams.get('issue'));
  if (!Number.isInteger(n) || n <= 0 || n > 1e7) return json(400, { error: '이슈 번호 이상' });
  const ir = await gh(env, fetchImpl, '/issues/' + n);
  if (!ir.ok) return json(404, { error: '이슈 없음' });
  const it = await ir.json();
  if (!isOrder(it, env.OWNER_LOGIN)) return json(404, { error: '이슈 없음' });  // 지시 이슈가 아니면 내용을 안 보여 줌
  let answer = '', result = '';
  if ((it.comments || 0) > 0) {
    const cr = await gh(env, fetchImpl, '/issues/' + n + '/comments?per_page=100');
    if (!cr.ok) return json(502, { error: '댓글 조회 실패' });
    const list = await cr.json();
    const oid = orderIdOf(it);  // 이 이슈로 계산한 지시 id 와 정확히 같은 회신만 (다른 지시 id 댓글은 무시)
    const mine = (Array.isArray(list) ? list : []).filter((c) => {
      if (!oid || !c || !c.user || c.user.login !== env.OWNER_LOGIN) return false;
      const m = String(c.body || '').match(STATUS_RE);
      return !!m && m[0].slice(m[0].indexOf('`') + 1, -2) === oid;
    });
    if (mine.length) {
      const body = String(mine[mine.length - 1].body);
      result = body.match(STATUS_RE)[1];
      answer = body.split('\n\n').slice(1).join('\n\n').replace(/\n\n— 본사 예약 회차 자동 회신\s*$/, '').slice(0, 4000);
    }
  }
  return json(200, { issue: n, state: it.state === 'closed' ? 'closed' : 'open', result, answer });
}

export async function handle(request, env, fetchImpl = fetch, nowMs = Date.now(), cache = globalThis.caches && globalThis.caches.default) {
  const url = new URL(request.url);
  if (url.pathname === '/api/order/status') return status(request, env, fetchImpl, nowMs, url);
  if (url.pathname === '/api/gh-hook') return ghHook(request, env, fetchImpl, cache);
  if (url.pathname === '/api/decision') return decision(request, env, fetchImpl, nowMs);
  if (url.pathname !== '/api/order') return json(404, { error: '없는 주소' });
  if (request.method !== 'POST') return json(405, { error: 'POST 만' });
  if (!configured(env)) return json(503, { error: '설정 빠짐' });  // 어떤 값이 빠졌는지도 밖에 안 알림
  // CSRF
  if (request.headers.get('origin') !== env.ALLOWED_ORIGIN) return json(403, { error: '출처 거부' });
  const site = request.headers.get('sec-fetch-site');
  if (site && site !== 'same-origin') return json(403, { error: '출처 거부' });
  if (!(request.headers.get('content-type') || '').toLowerCase().startsWith('application/json')) return json(415, { error: 'JSON 만' });
  if (request.headers.get('x-hq-order') !== '1') return json(403, { error: '헤더 없음' });
  // 신원
  const email = await verifyAccess(request.headers.get('cf-access-jwt-assertion'), env, fetchImpl, Math.floor(nowMs / 1000));
  if (!email) return json(403, { error: '본인 확인 실패' });
  // 글
  const raw = await request.text();
  if (raw.length > LIMITS.maxBody) return json(413, { error: '너무 큼' });
  let body;
  try { body = JSON.parse(raw); } catch (e) { return json(400, { error: 'JSON 이 아님' }); }
  const text = cleanText(body && body.text);
  if (!text) return json(400, { error: '글 거부 (빈 글·2000자 초과·보이지 않는 글자)' });
  const rid = body && body.rid;
  if (typeof rid !== 'string' || !REQ_RE.test(rid)) return json(400, { error: '요청 id 없음' });
  // 같은 요청이면 이미 만든 이슈를 돌려줌(두 번 누름·응답 끊김 뒤 다시 보냄). 상한은 GitHub 기준 근사치 — 동시 요청은 시범에서 한 번에 하나만
  const lr = await gh(env, fetchImpl, '/issues?state=all&sort=created&direction=desc&per_page=' + LIMITS.recent);
  const or = await gh(env, fetchImpl, '/issues?state=open&per_page=' + LIMITS.openPage);
  if (!lr.ok || !or.ok) return json(502, { error: '보관함 조회 실패' });
  const c = countOrders(await lr.json(), await or.json(), env.OWNER_LOGIN, nowMs, rid);
  if (c.dup !== null) return json(200, { issue: c.dup, again: true });
  if (c.overflow) return json(429, { error: '최근 이슈가 너무 많아 셀 수 없음' });
  if (c.lastHour >= LIMITS.perHour) return json(429, { error: `1시간에 ${LIMITS.perHour}개까지` });
  if (c.open >= LIMITS.maxOpen) return json(429, { error: `처리 안 된 지시 ${LIMITS.maxOpen}개 이상` });
  // 이슈 만들기 (본문 끝에 요청 id 한 줄 — 처리 쪽은 이 줄을 빼고 읽음)
  const cr = await gh(env, fetchImpl, '/issues', { method: 'POST', body: JSON.stringify({ title: titleOf(text), body: text + reqMark(rid) }) });
  if (cr.status !== 201) return json(502, { error: '이슈 만들기 실패' });
  const made = await cr.json();
  if (!made || !Number.isInteger(made.number)) return json(502, { error: '이슈 번호 모름' });
  const f = await fire(env, fetchImpl, made.number);
  return json(201, { issue: made.number, fired: f === 'ok', fire: f });
}

// 취소도 '취소 요청' 일 뿐 실제 취소가 아니다 (화면 버튼은 승인 요청·거절·보류만 보이고, 취소 값은 Worker 만 받음).
// 결정 요청 접수 (POST /api/decision): 화면의 승인 요청·거절·보류·취소 버튼 → 보관함에 '[결정] 저장소#번호 결정' 이슈 1개.
// **효력 0**: 이 이슈는 '요청 카드' 일 뿐이다. 머지·원장 줄·decisions.csv 줄을 만들지 않고 만들 수도 없다 (Access 통과 ≠ 승인 근거, 지시와 같다).
// 지금 효력 있는 승인은 채팅 결정 카드 → 원장 chat_cited 뿐이고, 화면 버튼의 효력은 A1·서명 키 등록 뒤 서명 경로로만 (dashboard/decisions_web.py 머리말).
// 요청은 PR 의 head 40자리에 묶인다 (취소만 head 없이 가능). 접수 id 는 지시와 같은 o… 한 가지, 같은 id 는 이슈 1개, 상한은 지시와 따로 센다.
export const DECISIONS = ['승인', '거절', '보류', '취소'];
export const REPO_RE = /^[A-Za-z0-9._-]{1,60}$/;
export const decLimits = { perHour: 20, maxOpen: 30 };
export const decisionBody = (d) => `결정: ${d.decision}\n저장소: ${d.repo}\nPR: ${d.number}\nhead: ${d.head || '-'}` + reqMark(d.rid);
export function cleanDecision(b) {
  if (!b || typeof b !== 'object') return null;
  const { repo, number, decision, rid } = b;
  const head = typeof b.head === 'string' ? b.head.trim().toLowerCase() : '';
  if (typeof repo !== 'string' || !REPO_RE.test(repo) || repo === '.' || repo === '..') return null;
  if (!Number.isInteger(number) || number < 1 || number > 999999) return null;
  if (!DECISIONS.includes(decision)) return null;
  if (typeof rid !== 'string' || !REQ_RE.test(rid)) return null;
  if (decision === '취소') { if (head && !/^[0-9a-f]{40}$/.test(head)) return null; } else if (!/^[0-9a-f]{40}$/.test(head)) return null;  // 승인·거절·보류는 묶을 버전 필수
  return { repo, number, decision, head, rid };
}
async function decision(request, env, fetchImpl, nowMs) {
  if (request.method !== 'POST') return json(405, { error: 'POST 만' });
  if (!configured(env)) return json(503, { error: '설정 빠짐' });
  if (request.headers.get('origin') !== env.ALLOWED_ORIGIN) return json(403, { error: '출처 거부' });
  const site = request.headers.get('sec-fetch-site');
  if (site && site !== 'same-origin') return json(403, { error: '출처 거부' });
  if (!(request.headers.get('content-type') || '').toLowerCase().startsWith('application/json')) return json(415, { error: 'JSON 만' });
  if (request.headers.get('x-hq-order') !== '1') return json(403, { error: '헤더 없음' });
  const email = await verifyAccess(request.headers.get('cf-access-jwt-assertion'), env, fetchImpl, Math.floor(nowMs / 1000));
  if (!email) return json(403, { error: '본인 확인 실패' });
  const raw = await request.text();
  if (raw.length > 1024) return json(413, { error: '너무 큼' });
  let body;
  try { body = JSON.parse(raw); } catch (e) { return json(400, { error: 'JSON 이 아님' }); }
  const d = cleanDecision(body);
  if (!d) return json(400, { error: '결정 값 거부 (저장소·번호·결정·head 40자리·요청 id)' });
  const lr = await gh(env, fetchImpl, '/issues?state=all&sort=created&direction=desc&per_page=' + LIMITS.recent);
  const or = await gh(env, fetchImpl, '/issues?state=open&per_page=' + LIMITS.openPage);
  if (!lr.ok || !or.ok) return json(502, { error: '보관함 조회 실패' });
  const c = countOrders(await lr.json(), await or.json(), env.OWNER_LOGIN, nowMs, d.rid, '[결정]');
  if (c.dup !== null) return json(200, { issue: c.dup, again: true });
  if (c.overflow) return json(429, { error: '최근 이슈가 너무 많아 셀 수 없음' });
  if (c.lastHour >= decLimits.perHour) return json(429, { error: `1시간에 ${decLimits.perHour}개까지` });
  if (c.open >= decLimits.maxOpen) return json(429, { error: `처리 안 된 결정 ${decLimits.maxOpen}개 이상` });
  const cr = await gh(env, fetchImpl, '/issues', { method: 'POST', body: JSON.stringify({ title: `[결정] ${d.repo}#${d.number} ${d.decision}`, body: decisionBody(d) }) });
  if (cr.status !== 201) return json(502, { error: '이슈 만들기 실패' });
  const made = await cr.json();
  if (!made || !Number.isInteger(made.number)) return json(502, { error: '이슈 번호 모름' });
  return json(201, { issue: made.number });  // 깨우기·머지·원장 기록 없음. 효력 0 요청일 뿐 (예약 회차는 카드 상태만 보고, 사용자 채팅 결정·원장 승인 없이는 머지·실행 불가)
}

// 즉시 처리 깨우기 (선택): 이슈를 새로 만든 직후 한 번, 그 Claude 예약 작업의 API 트리거(/fire)를 부른다.
// GitHub 이벤트 전달이 안 와서(12-14 시험 #87·#88 실행 0) 쓰는 길. 토큰은 '이 작업 하나 깨우기' 전용(Worker 시크릿 FIRE_TOKEN).
// 보내는 글은 이슈 번호 한 줄뿐 — 지시 글은 보내지 않는다. 작업은 이슈를 GitHub 에서 다시 읽어 주인·[지시]·열림을 확인한다.
// 실패해도 이슈는 이미 접수됨(정기 회차가 처리) → 다시 시도하지 않는다. 같은 요청 id 재전송(200)에서는 부르지 않는다.
// 이 경로는 Claude 예약 작업 깨우기 1개뿐이고 모델 호출(종량제 Messages API)은 하지 않는다.
export const FIRE_RE = /^https:\/\/api\.anthropic\.com\/v1\/claude_code\/routines\/trig_[A-Za-z0-9]{10,40}\/fire$/;
// 돌려주는 값(진단용, 비밀값 없음): ok | unset(시크릿 없음) | bad_url(주소 모양 다름) | HTTP 상태 숫자 문자열 | timeout(시간 초과) | error(연결 실패)
async function fire(env, fetchImpl, n, text = 'issue ' + n) {
  const url = String(env.FIRE_URL || '').trim(), tok = String(env.FIRE_TOKEN || '').trim();
  if (!url || !tok) return 'unset';
  if (!FIRE_RE.test(url)) return 'bad_url';
  try {
    const r = await fetchImpl(url, {
      method: 'POST', redirect: 'manual', signal: AbortSignal.timeout(TIMEOUT_MS.fire),  // Workers 는 'error' 를 안 받음(예외) → manual: 넘김 응답(3xx)은 성공으로 안 침
      headers: {
        authorization: 'Bearer ' + tok,
        'anthropic-beta': 'experimental-cc-routine-2026-04-01',
        'anthropic-version': '2023-06-01',
        'content-type': 'application/json',
      },
      body: JSON.stringify({ text }),
    });
    return r.ok ? 'ok' : String(r.status);
  } catch (e) {
    return e && e.name === 'TimeoutError' ? 'timeout' : 'error';  // 진단용: 시간 초과와 연결 실패를 구분 (비밀값 없음)
  }
}

// F0-3 GPT → Claude 깨우기 (초안, 연결 = S 승인 뒤): 보관함 저장소 웹훅 → POST /api/gh-hook → 서명 확인 → 같은 /fire 1번.
// - 이 경로는 Access 를 거치지 않으므로(GitHub 는 Access 로그인 불가) 웹훅 비밀값 GH_HOOK_SECRET 의 HMAC-SHA256(X-Hub-Signature-256)이 유일한 문.
//   시크릿이 없으면 503(꺼짐). wrangler.toml 에 이 경로를 아직 넣지 않는다 → 배포해도 연결 0.
// - 이벤트 글은 데이터. 깨우는 글은 'bridge push <sha40>' / 'bridge pr <번호>' 한 줄뿐이고, 작업이 GitHub 에서 다시 읽어 검사기(F0-2)로 판정한다.
// - 깨우는 경우: 보관함 main 에 reports/YYYY-MM-DD-gpt-*.md 가 '추가'된 push, 또는 head gpt/·제목 [hq-bridge] PR opened. 나머지는 200 무시.
// - 재전송·폭주: 같은 깨우는 글(같은 sha·같은 PR)은 깨우기 성공 뒤 1시간 동안 Cache API 로 한 번만(최선 노력 — 데이터센터별·
//   비울 수 있음, 실패하면 그냥 깨움). 처리 중복은 작업 쪽 claim(reports_seen push 선점)이 최종으로 막고, 예약 작업 시간당 상한이 남용을 끊는다.
export const GPT_REPORT_RE = /^reports\/\d{4}-\d{2}-\d{2}-gpt-[a-z0-9-]{1,80}\.md$/;  // 검사기 PATH_RE 와 같은 모양(규칙 밖 이름은 깨우지 않음)
const SIG_RE = /^sha256=[0-9a-f]{64}$/;
async function hmacHex(secret, raw) {
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const mac = new Uint8Array(await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(raw)));
  return Array.from(mac, (b) => b.toString(16).padStart(2, '0')).join('');
}
function sameText(a, b) {  // 길이·내용 상수 시간 비교
  if (a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}
export function hookTarget(event, p, repo) {
  if (!p || typeof p !== 'object' || !p.repository || p.repository.full_name !== repo) return null;
  if (event === 'push') {
    if (p.ref !== 'refs/heads/main' || p.deleted || !/^[0-9a-f]{40}$/.test(p.after || '')) return null;
    const added = (Array.isArray(p.commits) ? p.commits : []).flatMap((c) => (c && Array.isArray(c.added) ? c.added : []));
    return added.some((f) => typeof f === 'string' && GPT_REPORT_RE.test(f)) ? 'bridge push ' + p.after : null;
  }
  if (event === 'pull_request') {
    const pr = p.pull_request || {};
    if (p.action !== 'opened' || !Number.isInteger(pr.number)) return null;
    if (!String((pr.head || {}).ref || '').startsWith('gpt/') || !String(pr.title || '').includes('[hq-bridge]')) return null;
    if (((pr.base || {}).repo || {}).full_name !== repo || ((pr.head || {}).repo || {}).full_name !== repo) return null;  // 포크 PR 무시
    return 'bridge pr ' + pr.number;
  }
  return null;
}
export const HOOK_DEDUPE_SEC = 3600;
function dedupeKey(request, text) {
  return new Request(new URL('/__hook-dedupe/' + encodeURIComponent(text), request.url).toString());
}
async function ghHook(request, env, fetchImpl, cache) {
  if (request.method !== 'POST') return json(405, { error: 'POST 만' });
  const secret = String(env.GH_HOOK_SECRET || '');
  if (!secret || !env.INBOX_REPO) return json(503, { error: '꺼짐' });
  const sig = request.headers.get('x-hub-signature-256') || '';
  const raw = await request.text();
  if (raw.length > 1048576) return json(413, { error: '너무 큼' });
  if (!SIG_RE.test(sig) || !sameText(sig.slice(7), await hmacHex(secret, raw))) return json(401, { error: '서명 거부' });
  const event = request.headers.get('x-github-event') || '';
  if (event === 'ping') return json(200, { ok: true });
  let p;
  try { p = JSON.parse(raw); } catch (e) { return json(400, { error: 'JSON 이 아님' }); }
  const text = hookTarget(event, p, env.INBOX_REPO);
  if (!text) return json(200, { ignored: true });
  const key = dedupeKey(request, text);
  try {
    if (cache && (await cache.match(key))) return json(200, { duplicate: true });
  } catch (e) { /* 캐시 실패 = 그냥 깨움 (처리 중복은 claim 이 막음) */ }
  const f = await fire(env, fetchImpl, 0, text);
  if (f === 'ok' && cache) {
    try {
      await cache.put(key, new Response('1', { headers: { 'cache-control': 'max-age=' + HOOK_DEDUPE_SEC } }));
    } catch (e) { /* 무시 */ }
  }
  return json(200, { fired: f === 'ok', fire: f });
}

export default {
  async fetch(request, env) {
    try {
      return await handle(request, env);
    } catch (e) {
      return json(500, { error: '내부 오류' });
    }
  },
};

export const _test = { reset: () => { certCache = { at: 0, keys: null, url: '' }; } };
