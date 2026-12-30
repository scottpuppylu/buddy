// 設定說明表測試用：在 node 裡「真的」把設定頁畫一次，收集它會送給後端的動作名稱（op）。
// 用法：node panel_ops_harness.js page.html state.json  → stdout 印 JSON {ops:[...], errors:[...], titles:{...}, docs:[...]}
// 只用最小的假 DOM，不開瀏覽器、不連網路；fetch 一律回傳給定的假狀態。
"use strict";
const fs = require("fs");
const vm = require("vm");

const [pagePath, statePath] = process.argv.slice(2);
const STATES = require.main === module ? [].concat(JSON.parse(fs.readFileSync(statePath, "utf-8"))) : [null];  // 一個狀態或好幾個（不同條件才出現的欄位）；被 require 時由 setState 給
let STATE = STATES[0];
const errors = [];

function script(html) {
  const i = html.lastIndexOf("<script>"), j = html.lastIndexOf("</script>");
  return html.slice(i + 8, j);
}

function makeEnv() {
  const env = { all: [], html: [], ops: new Set(), ids: {}, docListeners: {} };
  const camel = s => s.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
  class El {
    constructor(tag) {
      this.tagName = String(tag || "div").toUpperCase(); this.children = []; this.attrs = {}; this.listeners = {};
      this.dataset = {}; this.style = {}; this._html = ""; this._value = ""; this._title = ""; this.textContent = "";
      this.hidden = false; this.parentNode = null; this.id = ""; this.className = ""; this.files = null; this.type = "";
      this.texts = [];  // append 進來的字串（給第三段測試讀畫面上的字；收集 op 不用）
      const cls = new Set();
      this.classList = { add: c => cls.add(c), remove: c => cls.delete(c), toggle: c => cls.has(c) ? cls.delete(c) : cls.add(c),
        contains: c => cls.has(c) };
      env.all.push(this);
    }
    append(...kids) { for (const c of kids) if (c instanceof El) { c.parentNode = this; this.children.push(c); } else if (c != null) this.texts.push(String(c)); }
    appendChild(c) { this.append(c); return c; }
    prepend(...kids) { this.append(...kids); }
    replaceChildren(...kids) { this.children = []; this.texts = []; this.append(...kids); }
    replaceWith() {}
    addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
    removeEventListener() {}
    setAttribute(k, v) {
      v = String(v); this.attrs[k] = v;
      if (k.startsWith("data-")) this.dataset[camel(k.slice(5))] = v;
      if (k === "id") { this.id = v; env.ids[v] = this; }
    }
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
    hasAttribute(k) { return k in this.attrs; }
    removeAttribute(k) { delete this.attrs[k]; }
    set value(v) { this._value = String(v == null ? "" : v); }  // 跟瀏覽器一樣：value、title 一律變字串
    get value() { return this._value; }
    set title(v) { this._title = String(v == null ? "" : v); }
    get title() { return this._title; }
    set innerHTML(v) { this._html = String(v); env.html.push(this._html); this.children = []; }
    get innerHTML() { return this._html; }
    querySelector(sel) { return find(sel); }
    querySelectorAll(sel) {  // 只支援 docTips 用到的簡單選擇器：[attr]、tag[attr]，逗號分開
      const parts = String(sel).split(",").map(s => /^\s*([a-z]*)\[([\w-]+)\]\s*$/i.exec(s)).filter(Boolean);
      const out = [];
      const walk = el => { for (const c of el.children) {
        if (parts.some(([, tag, attr]) => (!tag || c.tagName === tag.toUpperCase()) && (attr in c.attrs || (attr === "id" && c.id))))
          out.push(c);
        walk(c); } };
      walk(this);
      return out;
    }
    closest() { return null; }
    matches() { return false; }
    remove() {} click() {} focus() {} blur() {} scrollIntoView() {} select() {}
    get nextElementSibling() { return new El("button"); }
    get firstChild() { return this.children[0] || null; }
  }
  const cache = {};
  function find(sel) {
    const m = /^#([\w-]+)$/.exec(String(sel));
    if (m && env.ids[m[1]]) return env.ids[m[1]];
    return cache[sel] || (cache[sel] = new El("div"));
  }
  const document = {
    createElement: t => new El(t), body: new El("body"), hidden: false,
    querySelector: find, querySelectorAll: () => [], getElementById: id => find("#" + id),
    addEventListener: (t, f) => { (env.docListeners[t] = env.docListeners[t] || []).push(f); },
  };
  const later = [];
  const ctx = {
    console: { log() {}, warn() {}, error: e => errors.push(String(e && e.stack || e)) },
    document, Node: El, HTMLElement: El,
    window: { scrollY: 0, scrollTo() {}, addEventListener() {} },
    location: { hash: "#k=test", search: "", href: "http://127.0.0.1/panel#k=test", reload() {} },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    confirm: () => true, prompt: () => "x", alert() {},
    setTimeout: (f) => { later.push(f); return later.length; }, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    requestAnimationFrame: () => 0,
    URL: { createObjectURL: () => "blob:x", revokeObjectURL() {} }, URLSearchParams, Blob: class {}, FileReader: class {},
    navigator: { clipboard: { writeText: async () => {} } },
    fetch: async (url, opts) => {
      if (opts && opts.body) { try { const b = JSON.parse(opts.body); if (b && b.op) env.ops.add(b.op); } catch (e) {} }
      const copy = x => JSON.parse(JSON.stringify(x === undefined ? null : x));
      const data = /\/act/.test(url) ? { notice: "", state: copy(STATE) }
        : /\/status/.test(url) ? copy(STATE.status)
        : /\/pet_chats/.test(url) ? { ok: true, items: [], counts: { chats: 0, bubbles: 0 } } : copy(STATE);
      return { status: 200, ok: true, json: async () => data };
    },
    JSON, Math, Date, Number, String, Object, Array, Set, Map, Promise, RegExp, Error, Boolean, isNaN, parseInt, parseFloat,
    encodeURIComponent, decodeURIComponent, Intl,
  };
  ctx.window.document = document;
  env.ctx = vm.createContext(ctx);
  env.El = El;
  return env;
}

const tick = () => new Promise(r => setImmediate(r));

function fire(env, el, type) {
  for (const f of el.listeners[type] || []) {
    const ev = { type, currentTarget: el, target: el, preventDefault() {}, stopPropagation() {}, key: "Enter" };
    try { const r = f(ev); if (r && r.catch) r.catch(() => {}); } catch (e) { /* 純畫面按鈕壞了不影響收集 */ }
  }
}

async function render(html) {
  const env = makeEnv();
  vm.runInContext(script(html), env.ctx, { filename: "line_control_page.js" });
  for (let i = 0; i < 5; i++) await tick();
  const recorder = (op) => { env.ops.add(op); return Promise.resolve(); };
  env.ctx.act = recorder;  // act 是頂層 function 宣告：換成紀錄器，不真的送出
  const tabs = vm.runInContext("PAGES.map(([id])=>id)", env.ctx);
  const titles = {}, docs = new Set();
  for (const tab of tabs) {
    const start = env.all.length;
    try { vm.runInContext(`TAB=${JSON.stringify(tab)};CHG_ONLY=false;draw()`, env.ctx); } catch (e) { errors.push(tab + ": " + e); }
    const made = env.all.slice(start);
    for (const el of made) {
      const op = el.attrs["data-doc"];
      if (op) { env.ops.add(op); docs.add(op); if (el.title) titles[op] = el.title; }
    }
    for (const el of made) { fire(env, el, "click"); fire(env, el, "change"); }
    for (let i = 0; i < 3; i++) await tick();
  }
  return { ops: env.ops, titles, docs };
}

module.exports = { makeEnv, script, tick, fire, setState: s => { STATE = s; }, errors };  // 第三段的情境卡測試（l6s3_scenes_harness.js）共用

if (require.main === module) (async () => {
  const out = { errors, titles: {} }, ops = new Set(), docs = new Set();
  const page = fs.readFileSync(pagePath, "utf-8");
  for (const st of STATES) {
    STATE = st;
    try { const r = await render(page); r.ops.forEach(x => ops.add(x)); Object.assign(out.titles, r.titles); r.docs.forEach(x => docs.add(x)); }
    catch (e) { errors.push(String(e && e.stack || e)); }
  }
  out.ops = [...ops].sort(); out.docs = [...docs].sort();
  process.stdout.write(JSON.stringify(out));
})();
