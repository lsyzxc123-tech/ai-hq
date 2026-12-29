// A1 박동 감시 외부 호출기 (Cloudflare Worker, Cron Trigger 15분). 초안 — 배포·토큰·시크릿은 S등급 = 대표 승인 뒤에만 (README.md).
// 하는 일: 15분 칸(slot)마다 hq-a1-watch 를 workflow_dispatch 로 1번 깨운다. 입력 = slot + HMAC 서명. 읽기·쓰기 그 외 없음.
// fetch(웹 요청) 핸들러 없음 → 밖에서 부를 주소가 없다.
const REPO = "lsyzxc123-tech/ai-hq";
const WORKFLOW = "hq-a1-watch.yml";
const SLOT_MIN = 15;

export function slotOf(ms) {
  const d = new Date(Math.floor(ms / (SLOT_MIN * 60000)) * SLOT_MIN * 60000);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}${p(d.getUTCMonth() + 1)}${p(d.getUTCDate())}T${p(d.getUTCHours())}${p(d.getUTCMinutes())}Z`;
}

export async function sign(key, slot) {
  const enc = new TextEncoder();
  const k = await crypto.subtle.importKey("raw", enc.encode(key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = await crypto.subtle.sign("HMAC", k, enc.encode("a1-tick|" + slot));
  return [...new Uint8Array(mac)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export async function tick(env, scheduledTime, fetchFn = fetch) {
  if (!env.GH_TOKEN || !env.TICK_KEY) return { ok: false, why: "NO_SECRET" };
  const slot = slotOf(scheduledTime);
  const res = await fetchFn(`https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GH_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "hq-a1-tick",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({ ref: "main", inputs: { slot, sig: await sign(env.TICK_KEY, slot) } }),
  });
  return { ok: res.status === 204, status: res.status, slot };
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(tick(env, event.scheduledTime).then((r) => { if (!r.ok) console.log("a1-tick 실패", r.status || r.why); }));
  },
};
