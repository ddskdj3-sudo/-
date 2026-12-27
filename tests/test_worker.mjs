import assert from "node:assert";
import { readFileSync } from "node:fs";
const { wake } = await import("data:text/javascript;base64," + readFileSync(new URL("../ops/cloudflare-worker.js", import.meta.url)).toString("base64"));
const env = { REPO: "a/b", GH_TOKEN: "g", TG_TOKEN: "t", TG_USER: "42" };
async function go(min, { age = 100, msgs = [], e = env, hb = true } = {}) {
  const t = new Date(Date.UTC(2026, 11, 28, 3, min)), s = t / 1000, log = [];
  globalThis.fetch = async (u, o) => { log.push(u + (o?.body || ""));
    if (u.includes("heartbeat")) { if (!hb) throw 1; return { json: async () => ({ last_run: s - age }) }; }
    if (u.includes("getUpdates")) return { ok: true, json: async () => ({ result: msgs.map(([id, ago, type = "private"]) => ({ message: { from: { id }, chat: { type }, date: s - ago, text: "/start" } })) }) };
    return { ok: true, status: 204, json: async () => ({}) }; };
  return [await wake(e, t), log];
}
assert.equal((await go(3))[0], "idle");
assert.equal((await go(2, { age: 900 }))[0], "run");
assert.equal((await go(2, { age: 60 }))[0], "idle", "방금 실행됐으면 중복 실행하지 않는다");
assert.equal((await go(2, { hb: false }))[0], "run");
assert.equal((await go(3, { msgs: [[42, 20]] }))[0], "run", "내 메시지는 바로 처리");
assert.equal((await go(3, { msgs: [[7, 20]] }))[0], "idle", "다른 사람 메시지는 무시");
assert.equal((await go(3, { msgs: [[42, 20, "group"]] }))[0], "idle");
let [r, l] = await go(30, { age: 7200 }); assert.equal(r, "run"); assert(l.some(x => x.includes("120분 전")));
assert.equal((await go(30, { age: 7200, e: { REPO: "a/b", GH_TOKEN: "g" } }))[0], "idle");
assert.equal((await go(3, { msgs: [[7, 20]], e: { ...env, TG_USER: "" } }))[0], "run", "ID 등록 전에는 /start로 ID 안내");
console.log("알람 테스트 통과");
