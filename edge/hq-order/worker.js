// hq 지시 접수 Worker (Cloudflare Workers Free). 한 가지 일만 한다:
// hq 사이트의 '보내기' → 이 Worker(POST /api/order) → 비공개 보관함 ai-hq-inbox 에 '[지시] …' 이슈 1개 생성.
// 처리·회신은 지금처럼 예약 회차가 한다 (dashboard/orders.py import-issues → 처리 → issue-replies).
//
// 지키는 것
// - Cloudflare Access 가 앞에서 막고, 이 Worker 도 요청마다 Access JWT 를 직접 검증한다 (서명 RS256·iss·aud·exp·nbf·본인 메일).
//   Access 를 통과했다는 사실은 '접수 자격' 일 뿐 승인 근거가 아니다. 지시 글로 승인·돈·삭제·공개·비밀값은 안 된다 (지시처리.md 3절).
// - CSRF: Origin 이 hq 주소와 같아야 하고, Sec-Fetch-Site 가 있으면 same-origin, Content-Type application/json, 사용자 정의 헤더 X-HQ-Order: 1.
// - 상한: 최근 1시간에 만든 지시 이슈 수·열린 지시 이슈 수를 GitHub 에서 직접 세어 넘으면 429 (Cloudflare 저장소 안 씀, 전 세계 공통 기준).
// - 토큰: 보관함 하나에 Issues 읽기·쓰기만 있는 fine-grained 토큰(만료 있음)을 Worker 시크릿 GH_TOKEN 에만 둔다. 응답·로그에 안 나온다.
// - 글: 1~2000자, 제어 문자·보이지 않는 글자(제로폭·방향 제어·태그 문자) 거부. 이슈 본문 = 글 그대로.
// - 이 Worker 는 읽기(목록)와 이슈 만들기 말고 GitHub 에 아무것도 안 한다. 댓글·닫기·머지·워크플로 실행 없음.
//
// 설정 (wrangler.toml vars + 시크릿): ALLOWED_ORIGIN, INBOX_REPO, OWNER_LOGIN / 시크릿 GH_TOKEN, OWNER_EMAIL, TEAM_DOMAIN, POLICY_AUD

export const LIMITS = { maxText: 2000, maxBody: 8192, perHour: 5, maxOpen: 10, skewSec: 60, titleChars: 60 };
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
  const first = text.split('\n')[0];
  return '[지시] ' + (first.length > LIMITS.titleChars ? first.slice(0, LIMITS.titleChars) + '…' : first);
}

// 열린·최근 지시 이슈 세기 (계정 주인이 쓴 '[지시]' 이슈만, PR 제외). → {open, lastHour}
export function countOrders(issues, owner, nowMs) {
  let open = 0, lastHour = 0;
  for (const it of Array.isArray(issues) ? issues : []) {
    if (!it || it.pull_request || !it.user || it.user.login !== owner) continue;
    if (!String(it.title || '').startsWith('[지시]')) continue;
    if (it.state === 'open') open += 1;
    const t = Date.parse(it.created_at);
    if (Number.isFinite(t) && nowMs - t < 3600e3) lastHour += 1;
  }
  return { open, lastHour };
}

const gh = (env, fetchImpl, path, init = {}) => fetchImpl('https://api.github.com/repos/' + env.INBOX_REPO + path, {
  ...init,
  headers: {
    accept: 'application/vnd.github+json',
    authorization: 'Bearer ' + env.GH_TOKEN,
    'user-agent': 'hq-order-worker',
    'x-github-api-version': '2022-11-28',
    ...(init.body ? { 'content-type': 'application/json' } : {}),
  },
});

export async function handle(request, env, fetchImpl = fetch, nowMs = Date.now()) {
  const url = new URL(request.url);
  if (url.pathname !== '/api/order') return json(404, { error: '없는 주소' });
  if (request.method !== 'POST') return json(405, { error: 'POST 만' });
  for (const k of ['ALLOWED_ORIGIN', 'INBOX_REPO', 'OWNER_LOGIN', 'GH_TOKEN', 'OWNER_EMAIL', 'TEAM_DOMAIN', 'POLICY_AUD']) {
    if (!env[k]) return json(503, { error: '설정 빠짐' });  // 어떤 값이 빠졌는지도 밖에 안 알림
  }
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
  // 상한 (GitHub 기준, 최근 50개)
  const lr = await gh(env, fetchImpl, '/issues?state=all&sort=created&direction=desc&per_page=50');
  if (!lr.ok) return json(502, { error: '보관함 조회 실패' });
  const { open, lastHour } = countOrders(await lr.json(), env.OWNER_LOGIN, nowMs);
  if (lastHour >= LIMITS.perHour) return json(429, { error: `1시간에 ${LIMITS.perHour}개까지` });
  if (open >= LIMITS.maxOpen) return json(429, { error: `처리 안 된 지시 ${LIMITS.maxOpen}개 이상` });
  // 이슈 만들기
  const cr = await gh(env, fetchImpl, '/issues', { method: 'POST', body: JSON.stringify({ title: titleOf(text), body: text }) });
  if (cr.status !== 201) return json(502, { error: '이슈 만들기 실패' });
  const made = await cr.json();
  if (!made || !Number.isInteger(made.number)) return json(502, { error: '이슈 번호 모름' });
  return json(201, { issue: made.number });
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
