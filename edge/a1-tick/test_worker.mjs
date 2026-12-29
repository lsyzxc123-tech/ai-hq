import test from "node:test";
import assert from "node:assert/strict";
import { slotOf, sign, tick } from "./worker.js";

test("slot 은 UTC 15분 칸", () => {
  assert.equal(slotOf(Date.UTC(2026, 11, 30, 6, 29, 59)), "20261230T0615Z");
  assert.equal(slotOf(Date.UTC(2026, 11, 30, 6, 30, 0)), "20261230T0630Z");
});

test("서명은 파이썬 검증기와 같은 값(교차 시험 벡터)", async () => {
  assert.equal(await sign("test-key", "20261230T0615Z"), "15f65fd8b89c14e0244e144eda851fcaef6f940fc7e125eec29eb39ef8081c85");
});

test("dispatch 요청 모양: 저장소·워크플로·main·slot·sig 만, 토큰은 헤더에만", async () => {
  let got;
  const r = await tick({ GH_TOKEN: "t0k", TICK_KEY: "test-key" }, Date.UTC(2026, 11, 30, 6, 16), async (url, init) => { got = { url, init }; return { status: 204 }; });
  assert.equal(r.ok, true);
  assert.equal(got.url, "https://api.github.com/repos/lsyzxc123-tech/ai-hq/actions/workflows/hq-a1-watch.yml/dispatches");
  const body = JSON.parse(got.init.body);
  assert.deepEqual(Object.keys(body).sort(), ["inputs", "ref"]);
  assert.equal(body.ref, "main");
  assert.deepEqual(Object.keys(body.inputs).sort(), ["sig", "slot"]);
  assert.equal(body.inputs.slot, "20261230T0615Z");
  assert.ok(!got.init.body.includes("t0k") && !got.init.body.includes("test-key"));
  assert.equal(got.init.headers.Authorization, "Bearer t0k");
});

test("시크릿이 없으면 아무것도 보내지 않음, 204 가 아니면 실패로 표시", async () => {
  let called = false;
  assert.equal((await tick({}, Date.now(), async () => { called = true; return { status: 204 }; })).ok, false);
  assert.equal(called, false);
  assert.equal((await tick({ GH_TOKEN: "a", TICK_KEY: "b" }, Date.now(), async () => ({ status: 403 }))).ok, false);
});
