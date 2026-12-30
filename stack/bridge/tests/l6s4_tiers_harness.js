// 用法：node l6s4_tiers_harness.js page.html pristine_state.json mutated_state.json sys_op
"use strict";
const fs = require("fs");
const vm = require("vm");
const H = require("./panel_ops_harness.js");

const [pagePath, pristinePath, mutatedPath, sysOp] = process.argv.slice(2);  // sysOp：「系統」那一頁第三層的一個設定
const html = fs.readFileSync(pagePath, "utf-8");
const pristine = JSON.parse(fs.readFileSync(pristinePath, "utf-8"));
const mutated = JSON.parse(fs.readFileSync(mutatedPath, "utf-8"));

const walk = (el, f) => { f(el); for (const c of el.children) walk(c, f); };
const all = root => { const out = []; walk(root, e => out.push(e)); return out; };
const text = el => { let s = ""; walk(el, e => { s += e.texts.join(""); }); return s; };
const hasClass = (el, c) => String(el.className || "").split(/\s+/).includes(c);

(async () => {
  const out = { errors: H.errors };

  // 1. Pristine 狀態下檢查 6 分頁三層結構與預設 0 改過
  H.setState(pristine);
  const env0 = H.makeEnv();
  vm.runInContext(H.script(html), env0.ctx, { filename: "line_control_page.js" });
  for (let i = 0; i < 5; i++) await H.tick();
  const R0 = code => vm.runInContext(code, env0.ctx);

  out.pristine_changed = R0("changedItems().map(x=>x.op)");
  out.exp_sections = {};
  for (const [tab, expId] of [
    ["chat", "exp_chat"], ["mem", "exp_mem"], ["pet", "exp_pet"],
    ["voice", "exp_voice"], ["remind", "exp_remind"], ["sys", "exp_sys"],
  ]) {
    R0(`TAB=${JSON.stringify(tab)};draw()`);
    const root = R0('$("#app")');
    const details = all(root).filter(e => e.tagName === "DETAILS" && e.id === expId);
    const topCards = all(root).filter(e => hasClass(e, "card"));
    const insideExp = details[0] ? all(details[0]).filter(e => hasClass(e, "card")) : [];
    const docsInside = details[0] ? all(details[0]).filter(e => e.attrs["data-doc"]).map(e => e.attrs["data-doc"]) : [];
    out.exp_sections[tab] = {
      found: details.length,
      open_by_default: !!(details[0] && details[0].open),
      total_cards: topCards.length,
      tier3_cards: insideExp.length,
      tier2_cards: topCards.length - insideExp.length,
      docs_inside_count: docsInside.length,
    };
  }


  // 2. 搜尋第三層設定會帶上外層 exp_<tab>，點擊 jump() 會自動展開並切換分頁
  const targets = {};
  for (const [q, expectOp, expectTab, expectExp] of [
    ["探測時間", "ob_fallback_probe_min", "chat", "exp_chat"],
    ["月度章節", "k_sw_month_chapter", "mem", "exp_mem"],
    ["重力", "pet_s_n1_gravity", "pet", "exp_pet"],
    ["Fish 聲音模型", "pet_s_tts_model", "voice", "exp_voice"],
    ["評價", sysOp, "sys", "exp_sys"],
  ]) {
    R0(`SQ=${JSON.stringify(q)};SIX=null;draw()`);
    const ix = R0("searchIndex()");
    const hit = ix.find(x => x.target === expectOp);
    targets[expectOp] = hit ? { tab: hit.tab, opens: hit.opens } : null;
  }
  out.tier3_search_targets = targets;

  R0('SQ="評測自動跑";SIX=null;draw()');
  R0(`jump("sys",${JSON.stringify(sysOp)})`);
  out.after_jump_eval = { tab: R0("TAB"), exp_sys_open: R0("!!OP.exp_sys"), sq: R0("SQ") };

  // 3. Mutated 狀態
  H.setState(mutated);
  const env1 = H.makeEnv();
  vm.runInContext(H.script(html), env1.ctx, { filename: "line_control_page.js" });
  for (let i = 0; i < 5; i++) await H.tick();
  const R1 = code => vm.runInContext(code, env1.ctx);

  out.mutated_changed = R1("changedItems().map(x=>({op:x.op,tab:x.tab,opens:x.opens,cur:x.cur,defv:x.defv}))");
  R1('TAB="chat";draw()');
  const chgBtn = all(R1('$("#app")')).find(e => e.tagName === "BUTTON" && text(e).includes("只看改過的"));
  out.chg_btn_label = chgBtn ? text(chgBtn) : "";
  if (chgBtn) {
    H.fire(env1, chgBtn, "click");
    await H.tick();
  }
  out.chg_view_text = text(R1('$("#app")'));
  const goSee = all(R1('$("#app")')).filter(e => e.tagName === "BUTTON" && text(e).includes("去看看"));
  out.go_see_count = goSee.length;
  // 按「去看看」其中一個在 Tier 3 的 (sysOp)
  const evalRowIdx = out.mutated_changed.findIndex(x => x.op === sysOp);
  if (evalRowIdx >= 0 && goSee[evalRowIdx]) {
    H.fire(env1, goSee[evalRowIdx], "click");
    await H.tick();
  }
  out.after_gosee = { tab: R1("TAB"), chg_only: R1("CHG_ONLY"), exp_sys_open: R1("!!OP.exp_sys") };

  // ownlife decisions & mind 卡片 + xllife 文案
  R1('TAB="sys";OP.ol_decisions=true;OP.ol_mind=true;draw()');
  out.sys_text = text(R1('$("#app")'));
  R1('TAB="chat";draw()');
  out.chat_xllife_text = text(R1('$("#app")'));

  process.stdout.write(JSON.stringify(out));
})().catch(e => { process.stdout.write(JSON.stringify({ fatal: String(e && e.stack || e) })); });
