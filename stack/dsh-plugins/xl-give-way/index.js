// 她做事做到一半，他傳訊息來，就停在乾淨的地方先回他。
// config.dir 底下兩個檔當開關，由 dsh_service 寫、每一輪開始和結束時清掉：
//   give_way.json   {"session"}                 下一步開始前停住（這一輪以 blocked 結束，前面做的都留在對話裡）
//   stop_step.json  {"session","calls","any"}   停掉手上這一步（以 aborted 結束）。正在跑的工具要全部列在 calls 裡才停：
//                                               會改東西的不會被列進來，就不會停在一半。any＝沒叫工具、只是在寫字也停（寫便條那輪）
//   stop_helper.json {"session"}                他在手機上停掉她派出去的一個分身（session 是那個分身的）。別的分身和她自己照做
//                                               引擎給她的通知只說「停在一半」，她會當成壞掉再叫回來；是他停的就在那則後面補一句
// 前兩個只認 session 那一個對話：她派出去的分身有自己的 session，不受影響。不碰 system、工具清單和已經在對話裡的訊息，快取不會變。
import { readFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';

export const name = 'xl-give-way';
const HIS = '不是它壞掉：是他剛剛在手機上按了停下來。';

const read = (path) => {
  try {
    return JSON.parse(readFileSync(path, 'utf8'));
  } catch {
    return null; // 沒有這個檔，或正寫到一半：下一次再看
  }
};

export function apply(ctx, config) {
  const wayFile = join(config.dir, 'give_way.json');
  const stopFile = join(config.dir, 'stop_step.json');
  const helperFile = join(config.dir, 'stop_helper.json');
  const every = config.everyMs ?? 300;
  const running = new Map(); // session id → { agent, calls }
  const his = new Set(); // 他停掉、還沒跟她說的分身

  ctx.on('agent/status', ({ agent, status }) => {
    if (status === 'running') running.set(agent.session.id, { agent, calls: new Set() });
    else running.delete(agent.session.id);
  });
  ctx.on('session/event', (session, event) => {
    const calls = running.get(session.id)?.calls;
    if (!calls) return;
    if (event.type === 'tool/call') calls.add(event.data.callId);
    else if (event.type === 'tool/result') calls.delete(event.data.message?.source?.callId ?? event.data.callId);
  });
  ctx.on('agent/pre-step', async (payload, next) => {
    // 第一步、或有新訊息進來的那一步照走：那是他的話，不能退掉
    if (payload.step > 1 && payload.messages.length === 0 && read(wayFile)?.session === payload.agent.session.id) {
      rmSync(wayFile, { force: true });
      return { kind: 'reject' };
    }
    const decision = await next();
    if (his.size === 0 || !decision?.messages) return decision;
    const messages = decision.messages.map((message) => {
      const { kind, stopReason, senderSessionId } = message.source ?? {};
      if (kind !== 'subagent-settled' || !his.delete(senderSessionId) || stopReason !== 'aborted') return message;
      return { ...message, content: [...message.content, { type: 'text', text: HIS }] };
    });
    return { ...decision, messages };
  });

  ctx.effect(() => {
    const timer = setInterval(() => {
      if (running.size === 0) return;
      const helper = read(helperFile);
      if (helper) {
        rmSync(helperFile, { force: true });
        const one = running.get(helper.session); // 不在了＝剛好做完
        if (one) his.add(helper.session);
        one?.agent.cancel({ kind: 'user' }, { keepInbox: true });
      }
      const ask = read(stopFile);
      const now = ask && running.get(ask.session);
      if (!now) return;
      const allowed = new Set(ask.calls ?? []);
      const open = [...now.calls];
      if (open.some((id) => !allowed.has(id)) || (open.length === 0 && ask.any !== true)) return;
      rmSync(stopFile, { force: true });
      now.agent.cancel({ kind: 'user' }, { keepInbox: true });
    }, every);
    timer.unref();
    return () => clearInterval(timer);
  });
}
