import assert from "node:assert/strict";
import test from "node:test";
import { streamAnswer, setCurrentDemoUser } from "../src/lib/api.ts";

globalThis.window = { setTimeout, setInterval, clearInterval, matchMedia: () => ({ matches: false }) };
globalThis.document = { hidden: false };
const line = (type, data) => JSON.stringify({ type, data }) + "\n";
const headers = { "Content-Type": "application/x-ndjson" };

test("decodes split UTF-8, publishes before completion and discards a superseded draft", async t => {
  let writer;
  const body = new ReadableStream({ start(controller) { writer = controller; } });
  setCurrentDemoUser("u-admin");
  const fetch = t.mock.method(globalThis, "fetch", async (_, init) => {
    assert.equal(init.headers.get("Accept"), headers["Content-Type"]);
    assert.equal(init.headers.get("X-Demo-User"), "u-admin");
    return new Response(body, { headers });
  });
  const seen = [];
  const first = Promise.withResolvers();
  const result = streamAnswer("/api/ai/chat", {}, { update: ({ text }) => {
    seen.push(text);
    if (text === "旧稿") first.resolve();
  }});
  const encoder = new TextEncoder();
  for (const byte of encoder.encode(line("delta", "旧稿"))) writer.enqueue(Uint8Array.of(byte));
  await first.promise;
  const summary = "已核对\n📦 库存为 10 件。";
  writer.enqueue(encoder.encode(line("reset", "") + line("delta", summary) + line("result", { summary })));
  writer.close();
  assert.deepEqual(await result, { summary });
  assert.equal(seen.at(-1), summary);
  assert.equal(fetch.mock.callCount(), 1);
});

test("a truncated reply and a late permission rejection never produce a final answer", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => new Response(line("delta", "半句"), { headers }));
  const ask = () => streamAnswer("/api/ai/chat", {}, { update() {} });
  await assert.rejects(ask(), /中断/);
  fetch.mock.mockImplementation(async () => new Response(line("error", { detail: "权限变化" }), { headers }));
  await assert.rejects(ask(), /权限变化/);
  assert.equal(fetch.mock.callCount(), 2);
});
