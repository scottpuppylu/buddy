// 在 node 裡把 App 版設定頁真的畫一次，看每個分頁有哪些控制項、按得動的會送什麼、關 App 自己的開關前有沒有問。
// 用法：node app_page_harness.js page.html answers.json → stdout 印 JSON。answers：[{data}, …]。假 DOM 和 panel_ops_harness.js 共用。
"use strict";
const fs = require("fs"), vm = require("vm");
const { makeEnv, script, tick, fire, errors } = require("./panel_ops_harness.js");
const [page, answers] = process.argv.slice(2);
const copy = x => JSON.parse(JSON.stringify(x));

async function draw(html, answer) {
  const env = makeEnv(), sent = [], live = new Set(), shut = {}, tabs = {}, words = new Set();
  env.El.prototype.after = function (...kids) { if (this.parentNode) this.parentNode.append(...kids); };
  const classes = el => String(el.attrs.class || el.className).split(" ");
  const find = env.El.prototype.querySelector;
  env.El.prototype.querySelector = function (sel) {   // ".t,.x" 這種在自己底下找，其他照共用的
    const want = sel.split(",").map(s => s.trim());
    if (!want.every(s => /^\.[\w-]+$/.test(s))) return find.call(this, sel);
    for (const kid of this.children) {
      if (want.some(s => classes(kid).includes(s.slice(1)))) return kid;
      const deeper = kid.querySelector(sel); if (deeper) return deeper;
    }
    return null;
  };
  env.El.prototype.closest = function (sel) {
    const want = sel.split(",").map(s => s.trim());
    for (let el = this; el; el = el.parentNode)
      if (want.some(s => s[0] === "." ? classes(el).includes(s.slice(1)) : el.tagName === s.toUpperCase())) return el;
    return null;
  };
  let offline = true;   // 第一次開剛好斷線：要說得出來，按「再試一次」就好
  env.ctx.fetch = () => { errors.push("App 版不能自己連網"); return Promise.reject(new Error("fetch")); };
  env.ctx.XlApp = { postMessage: text => {
    const m = JSON.parse(text); sent.push(m);
    const answered = offline ? { ok: false, why: "offline", say: "連不上電腦。" } : m.op === "panel_state" ? { ok: true, ...copy(answer) } : m.op === "panel_status" ? { ok: true, data: copy(answer.data.status) }
      : m.op === "panel_diary" ? { ok: true, data: { ok: true, day: "2026-12-20", days: [{ day: "2026-12-20", versions: 1, at: 1766188800 }],
        entry: { id: 7, day: "2026-12-20", at: 1766188800, text: "假日記" }, versions: [{ id: 7, at: 1766188800, by: "her", rollback_of: null }] } }
      : m.op === "panel_pet_chats" ? { ok: true, data: { ok: true, items: [], counts: { chats: 0, bubbles: 0 } } }
      : { ok: false, why: "locked", say: "假的回答" };
    setImmediate(() => env.ctx.window.xlReceive({ id: m.id, answer: answered })); } };
  vm.runInContext(script(html), env.ctx, { filename: "app_page.js" });
  for (let i = 0; i < 6; i++) await tick();
  const texts = env.all.flatMap(el => el.texts), retry = env.all.find(el => el.texts.includes("再試一次"));
  offline = false;
  if (retry) { fire(env, retry, "click"); for (let i = 0; i < 6; i++) await tick(); }
  const recovered = texts.includes("連不上電腦。") && vm.runInContext("!!S", env.ctx);
  // 她的小日記：展開要畫得出字，也要有「整頁看」
  vm.runInContext("loadDY().then(()=>dyFill(h('div',{})))", env.ctx);
  for (let i = 0; i < 6; i++) await tick();
  const diary = ["假日記", "📔 整頁看"].every(t => env.all.some(el => el.texts.includes(t)));
  // 關 App 自己的開關：先說不要，再說要
  const door = { asked: [], sent: [] }, keep = env.ctx.confirm;
  let say = false;
  env.ctx.confirm = text => { door.asked.push(text); return say; };
  const mark = sent.length, press = (op, value) => vm.runInContext(`act(${JSON.stringify(op)},${JSON.stringify(value)})`, env.ctx);
  press("xl_app_on", "off"); say = true; press("xl_app_on", "off"); press("xl_app_on", "on"); press("voice", "off");
  door.sent = sent.slice(mark).filter(m => m.op === "panel_act").map(m => [m.body.op, m.body.value]);
  env.ctx.confirm = keep;
  for (let i = 0; i < 6; i++) await tick();
  let now = null;
  env.ctx.act = (op, value) => { if (now) now.push([op, value === undefined ? null : value]); return Promise.resolve(); };
  const list = vm.runInContext("PAGES.map(([id])=>id)", env.ctx);
  for (const tab of list) {
    env.all = [];
    try { vm.runInContext(`CHG_ONLY=false;SQ="";TAB=${JSON.stringify(tab)};draw()`, env.ctx); } catch (e) { errors.push(tab + ": " + (e.stack || e)); }
    tabs[tab] = env.all.length;
    for (let round = 0; round < 3 && env.all.length; round++) {
      const made = env.all; env.all = [];  // 看過就放掉：按一輪會重畫幾百次，全留著記憶體會爆
      for (const el of made) {
        for (const word of [...el.texts, ...Object.values(el.attrs)]) words.add(word);
        const off = el.disabled === true || "disabled" in el.attrs;
        now = [];
        if (el.tagName === "SELECT" && !el.value) el.value = "x";
        if (el.listeners.click) fire(env, el, "click");
        if (el.listeners.change) fire(env, el, "change");
        const ops = now; now = null;
        for (const [op, value] of ops) if (off) shut[op] = el.closest("[data-lock]") || true; else live.add(JSON.stringify([op, value]));
      }
      for (let i = 0; i < 3; i++) await tick();
    }
  }
  // 捲到一半打字搜尋：結果要從最上面看起。
  env.ctx.window.scrollY = 900;
  env.ctx.window.scrollTo = (_x, y) => { env.ctx.window.scrollY = y; };
  const box = vm.runInContext('$("#sq")', env.ctx);
  env.ctx.draw = () => {};  // 只看捲動
  box.value = "提醒"; fire(env, box, "input");
  const searchedAt = env.ctx.window.scrollY;
  return { tabs, recovered, diary, door, searchedAt, sent: [...new Set(sent.map(m => m.op + ":" + JSON.stringify(m.body)))], live: [...live].map(x => JSON.parse(x)),
    shut: Object.keys(shut), words: [...words] };
}

(async () => {
  const html = fs.readFileSync(page, "utf-8"), out = [];
  for (const answer of JSON.parse(fs.readFileSync(answers, "utf-8"))) out.push(await draw(html, answer));
  process.stdout.write(JSON.stringify({ out, errors }));
})();
