// NEXUS AI 보조 알람 (Cloudflare Workers 무료 요금제, 카드 등록 불필요)
// 매분 깨어나서 ① 15분마다 엔진 실행 ② 텔레그램 질문이 오면 바로 엔진 실행 ③ 1시간 넘게 멈추면 알림.
// 매매 판단과 답변은 전부 GitHub의 파이썬 엔진이 하고, 여기서는 깨우기만 한다.
// 변수: REPO(예: ddskdj3-sudo/-)   비밀값: GH_TOKEN, TG_TOKEN, TG_USER
export default {
  async scheduled(event, env, ctx) { ctx.waitUntil(wake(env, new Date(event.scheduledTime))); },
  async fetch() { return new Response("NEXUS AI 알람 작동 중", { headers: { "content-type": "text/plain; charset=utf-8" } }); },
};

export async function wake(env, t) {
  const m = t.getUTCMinutes(), sec = t.getTime() / 1000;
  let run = false, age = null;
  if (env.TG_TOKEN) {
    // offset을 보내지 않으므로 메시지를 소비하지 않는다. 실제 처리는 엔진이 한다.
    const r = await tg(env, "getUpdates", { limit: 30, timeout: 0, allowed_updates: ["message"] });
    const mine = (r?.result || []).map(u => u.message).filter(x => x && x.chat?.type === "private" &&
      (env.TG_USER ? String(x.from?.id) === String(env.TG_USER) : (x.text || "").startsWith("/start")));
    run = mine.some(x => sec - x.date < 100) || (mine.length > 0 && m % 5 === 0);
  }
  if (m % 15 === 2 || m % 30 === 0) {
    try {
      const h = await (await fetch(`https://raw.githubusercontent.com/${env.REPO}/state/heartbeat.json?t=${Math.floor(sec / 60)}`, { cf: { cacheTtl: 0 } })).json();
      age = sec - h.last_run;
    } catch { age = null; }
    if (m % 15 === 2 && (age === null || age > 600)) run = true;
    if (m % 30 === 0 && age !== null && age > 3600 && env.TG_TOKEN && env.TG_USER) {
      await tg(env, "sendMessage", { chat_id: env.TG_USER, text: `[시스템] 엔진 중단 경고\n마지막 실행이 ${Math.round(age / 60)}분 전입니다. 지금 다시 실행을 요청했습니다.` });
      run = true;
    }
  }
  if (!run) return "idle";
  const r = await fetch(`https://api.github.com/repos/${env.REPO}/actions/workflows/trade.yml/dispatches`, {
    method: "POST", body: JSON.stringify({ ref: "main", inputs: { source: "cloudflare" } }),
    headers: { authorization: `Bearer ${env.GH_TOKEN}`, accept: "application/vnd.github+json", "user-agent": "nexus-alarm", "content-type": "application/json" },
  });
  if (!r.ok) console.log("GitHub 실행 요청 실패", r.status);
  return r.ok ? "run" : "fail";
}

async function tg(env, method, body) {
  try {
    const r = await fetch(`https://api.telegram.org/bot${env.TG_TOKEN}/${method}`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    return r.ok ? await r.json() : null;
  } catch { return null; }
}
