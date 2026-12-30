// 在 node 裡把控制頁首頁畫出來，真的按情境卡上的按鈕，記下送給後端的 {op, value}。
// 用法：node l6s3_scenes_harness.js page.html state.json → stdout 印 JSON（每一步看到什麼、送了什麼）。
// 共用 panel_ops_harness.js 的假 DOM；不開瀏覽器、不連網路。
"use strict";
const fs = require("fs");
const vm = require("vm");
const H = require("./panel_ops_harness.js");

const [pagePath, statePath] = process.argv.slice(2);
H.setState(JSON.parse(fs.readFileSync(statePath, "utf-8")));

const walk = (el, f) => { f(el); for (const c of el.children) walk(c, f); };
const all = root => { const out = []; walk(root, e => out.push(e)); return out; };
const text = el => { let s = ""; walk(el, e => { s += e.texts.join(""); }); return s; };
const hasClass = (el, c) => String(el.className || "").split(/\s+/).includes(c);

(async () => {
  const env = H.makeEnv(), sent = [];
  const fetch0 = env.ctx.fetch;
  env.ctx.fetch = async (url, opts) => {
    if (opts && opts.body) { const b = JSON.parse(opts.body); if (b && b.op) sent.push(b); }
    return fetch0(url, opts);
  };
  vm.runInContext(H.script(fs.readFileSync(pagePath, "utf-8")), env.ctx, { filename: "line_control_page.js" });
  for (let i = 0; i < 5; i++) await H.tick();
  const R = code => vm.runInContext(code, env.ctx);
  const app = () => R('$("#app")');
  const settle = async () => { for (let i = 0; i < 5; i++) await H.tick(); };
  const click = async el => { H.fire(env, el, "click"); await settle(); };
  const byOps = (op) => all(app()).find(e => String(e.attrs["data-ops"] || "").split(" ").includes(op) && hasClass(e, "l1"));
  const out = { errors: H.errors };

  R('TAB="home";draw()');
  const scenes = all(app()).filter(e => hasClass(e, "scene"));
  out.scenes = scenes.map(e => text(e.children[0]));
  out.scene_more = scenes.map(e => text(e.children[e.children.length - 1]));
  out.dots = all(app()).filter(e => hasClass(e, "changed-dot")).map(e => e.attrs["aria-label"]);
  out.step_ops = all(app()).filter(e => hasClass(e, "step")).map(e => e.attrs["data-doc"]);
  out.quick = text(all(app()).find(e => e.attrs["data-card"] === "⚡ 快速切換") || app());

  // 改過的記號：改過的那一個有圓點和「↺ 預設」，按了送說明表的預設值
  const ch = byOps("voice");
  const reset = ch && all(ch).find(e => e.tagName === "BUTTON" && text(e).includes("預設"));
  out.voice_dot = !!(ch && all(ch).some(e => hasClass(e, "changed-dot")));
  if (reset) { sent.length = 0; await click(reset); out.reset_sent = sent.slice(); }

  // 步進器：Claude 上限 80 → － 送 70、＋ 送 90
  const stepOf = op => all(app()).find(e => hasClass(e, "step") && e.attrs["data-doc"] === op);
  for (const [op, which] of [["spend_cap_claude", 0], ["spend_cap_claude", 2]]) {
    R('TAB="home";draw()');
    const st = stepOf(op);
    if (st) { sent.length = 0; await click(st.children[which]); (out.step_sent = out.step_sent || []).push(sent.slice()); }
  }

  // 預設組：按「安靜一點」先出確認（不送），按「套用」才送 preset_apply；成功後出「↩ 復原」，按了送回原值
  R('TAB="home";draw()');
  const group = all(app()).find(e => hasClass(e, "preset") && String(e.attrs["aria-label"]) === "她多常找你");
  sent.length = 0;
  await click(group.children[0]);
  out.after_pick_sent = sent.slice();
  const conf = all(app()).find(e => hasClass(e, "confirm"));
  out.confirm = conf ? all(conf).filter(e => e.tagName === "LI").map(text) : null;
  const apply = conf && all(conf).find(e => e.tagName === "BUTTON" && text(e).startsWith("套用"));
  sent.length = 0;
  if (apply) await click(apply);
  out.apply_sent = sent.slice();
  const undo = all(app()).find(e => hasClass(e, "undo"));
  out.undo_text = undo ? text(undo) : null;
  const back = undo && all(undo).find(e => e.tagName === "BUTTON" && text(e).includes("復原"));
  sent.length = 0;
  if (back) await click(back);
  out.undo_sent = sent.slice();
  out.undo_after = !!all(app()).find(e => hasClass(e, "undo"));

  // 搜尋：打「主動」→ 結果有名稱、路徑、說明；按一個結果就切頁、清掉搜尋
  R('SQ="主動";SIX=null;draw()');
  const res = all(app()).filter(e => hasClass(e, "sres"));
  out.search_n = res.length;
  out.search = res.slice(0, 80).map(e => ({ label: text(e.children[0]), path: text(e.children[1]) }));
  out.search_index_n = R("searchIndex().length");
  R('SQ="xyz不存在的字";draw()');
  out.search_empty = text(app());
  R('SQ="語音回覆";draw()');
  const hit = all(app()).find(e => hasClass(e, "sres") && text(e.children[1]).includes("語音"));
  if (hit) { await click(hit); out.jump = R("({tab:TAB,sq:SQ})"); }
  process.stdout.write(JSON.stringify(out));
})().catch(e => { process.stdout.write(JSON.stringify({ fatal: String(e && e.stack || e) })); });
