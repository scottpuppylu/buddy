"""夥伴控制面板。

七個分頁：她現在／聊天和個性／記憶／桌寵和電腦／語音／提醒和通知／系統和花費。
原本設定頁的每一個動作（op 名稱、值的格式）都搬過來，後端 line_web_panel.act 不變；
多的只有「系統和花費」的匯率（cost_rate，由 line_control_status.cost_act 處理）。

安全：畫面全部用 document.createElement＋textContent（append 字串）組，不用 innerHTML，
記憶、提醒等使用者資料不會被當成 HTML。金鑰在網址 # 後面，用 X-Panel-Key 標頭呼叫 /panel/api。
首頁每 30 秒讀一次 /panel/api/status（頁面在背景或不在首頁時暫停）；完整設定只在開頁和每次操作後讀。
"""
import her_name
from her_name import page
import panel_presets
import panel_theme
import settings_doc

PAGE = page(r"""<!doctype html>
<html lang="zh-Hant-TW"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex">
<title>{her}控制面板</title>
<style>
/*THEME_CSS*/
header{position:sticky;top:0;z-index:5;background:var(--bg);padding:12px 16px 0}
.top{display:flex;align-items:center;gap:10px;max-width:980px;margin:0 auto}
.top h1{font-size:var(--fs-title);margin:0;flex:1}
.top .when{font-size:var(--fs-meta);color:var(--ink-sub)}
nav{display:flex;flex-wrap:wrap;gap:6px;max-width:980px;margin:10px auto 0;padding-bottom:10px}
@media(max-width:640px){header{position:static}}
nav button{flex:none;border:0;background:var(--surface-2);color:var(--ink);padding:8px 14px;min-height:var(--hit);border-radius:var(--r-full);font:inherit;font-size:var(--fs-label);cursor:pointer}
nav button.on{background:var(--brand);color:var(--on-brand)}
main{max-width:980px;margin:0 auto;padding:4px 16px 60px}
.grid{display:grid;gap:12px;grid-template-columns:1fr}
@media (min-width:760px){.grid.two{grid-template-columns:1fr 1fr}.span{grid-column:1/-1}}
.card{background:var(--surface);border-radius:var(--r-lg);padding:16px;box-shadow:var(--shadow);border:1px solid var(--line);min-width:0}
.card h2{font-size:var(--fs-card-title);margin:0 0 10px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.card h2 small{font-weight:normal;color:var(--ink-sub);font-size:var(--fs-hint);margin-left:auto}
.hint{margin:2px 0 0}
.hero{display:flex;gap:16px;align-items:center;flex-wrap:wrap}
.face{width:84px;height:84px;border-radius:var(--r-full);background:var(--brand-soft);display:grid;place-items:center;font-size:44px;flex:none}
.hero .who{flex:1;min-width:200px}
.hero .big{font-size:var(--fs-title);font-weight:bold}
.meter{height:10px;background:var(--surface-2);border-radius:var(--r-full);overflow:hidden;margin:6px 0}
.meter i{display:block;height:100%;background:var(--brand);border-radius:var(--r-full)}
.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;margin-top:12px}
.fact{background:var(--surface-2);border-radius:var(--r-md);padding:8px 10px}
.fact b{display:block;font-size:var(--fs-hint);color:var(--ink-sub);font-weight:normal}
.lights{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px}
.light{display:flex;gap:8px;align-items:flex-start;background:var(--surface-2);border-radius:var(--r-md);padding:10px}
.dot{width:12px;height:12px;border-radius:var(--r-full);margin-top:5px;flex:none}
.ok{background:var(--ok)}.warn{background:var(--warn)}.bad{background:var(--bad)}.off{background:var(--line-strong)}
.light span{display:block;font-size:var(--fs-meta);color:var(--ink-sub)}
.money{display:flex;gap:10px;flex-wrap:wrap}
.money .n{flex:1;min-width:110px}
.money .n strong{font-size:var(--fs-number-big);display:block;font-variant-numeric:tabular-nums}
.bars{margin-top:10px}
.bar{display:grid;grid-template-columns:90px 1fr 54px;gap:8px;align-items:center;font-size:var(--fs-hint);margin:4px 0;font-variant-numeric:tabular-nums}
.bar .meter{margin:0;height:8px}
.stat{padding:6px 0}
.stat-h{display:flex;gap:8px;justify-content:space-between;align-items:baseline;font-size:var(--fs-hint)}
.stat-h span{min-width:0;overflow-wrap:anywhere}
.stat-h b{flex:none;max-width:60%;text-align:right;font-variant-numeric:tabular-nums}
.stat .meter{margin:4px 0 0;height:8px}
.tags{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}
.tags .tag{margin:0}
.card>.lights,.more>.lights,.card>.money{margin:6px 0}
.quick{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px}
.q{background:var(--surface-2);border-radius:var(--r-md);padding:10px;display:flex;flex-direction:column;gap:6px;align-items:flex-start}
.q .seg{align-self:stretch}
.q b{font-size:var(--fs-label)}
.seg{display:flex;background:var(--surface-2);border-radius:var(--r-md);padding:4px;gap:4px;flex-wrap:wrap}
.card .seg{background:var(--bg)}
.seg button{flex:1;border:0;background:transparent;color:var(--ink);padding:6px 8px;min-height:36px;border-radius:var(--r-sm);font:inherit;font-size:var(--fs-hint);cursor:pointer;white-space:nowrap}
.seg button.long{flex:1 1 100%;white-space:normal}
.seg button.on{background:var(--brand);color:var(--on-brand)}
.seg button:disabled{opacity:.5}
.row{display:flex;align-items:center;gap:12px;padding:10px 0;border-top:1px solid var(--line)}
.row:first-child{border-top:0}
.row .t{flex:1;min-width:0}
.row .t b{display:block;font-weight:normal}
.row select{width:auto;max-width:55%}
.tl{list-style:none;margin:0;padding:0}
.tl li{display:flex;gap:10px;padding:7px 0;border-top:1px dashed var(--line);font-size:var(--fs-label)}
.tl li:first-child{border-top:0}
.tl time{color:var(--ink-sub);width:82px;flex:none;font-size:var(--fs-hint);font-variant-numeric:tabular-nums}
.btn{border:0;background:var(--brand);color:var(--on-brand);border-radius:var(--r-md);padding:8px 14px;min-height:var(--hit);font:inherit;font-size:var(--fs-label);cursor:pointer}
.btn.ghost{background:var(--surface-2);color:var(--ink)}
.btn.small{padding:4px 10px;min-height:32px;font-size:var(--fs-hint)}
@media (pointer:coarse){.btn.small{min-height:var(--hit)}}
.btn.del{background:var(--surface-2);color:var(--danger)}
.btn:disabled{opacity:.5;cursor:default}
.btn.wide{width:100%;margin-top:8px}
.mem{display:flex;gap:8px;align-items:flex-start;padding:8px 0;border-top:1px solid var(--line)}
.mem:first-child{border-top:0}
.mem .x{flex:1;min-width:0;overflow-wrap:anywhere}
.mem .acts{display:flex;gap:4px;flex-wrap:wrap;justify-content:flex-end;flex:none;max-width:45%}
.tag{font-size:var(--fs-meta);border-radius:var(--r-sm);padding:1px 6px;background:var(--brand-soft);color:var(--brand);flex:none;margin-top:2px}
input[type=text],input[type=time],input[type=number],input:not([type]),select,textarea{width:100%;padding:8px 10px;min-height:var(--hit);border-radius:var(--r-md);border:1px solid var(--line-strong);background:var(--bg);color:var(--ink);font:inherit}
textarea{resize:vertical;line-height:1.5}
input[type=time]{width:auto}
.add{display:flex;gap:8px;margin-top:8px;align-items:center}
.add input,.add select{flex:1;min-width:0}
.lbl{font-size:var(--fs-label);margin:12px 0 4px}
.lbl .hint{display:inline}
.more{margin-top:10px;border-top:1px solid var(--line);padding-top:0}
.more>summary{cursor:pointer;color:var(--brand);font-size:var(--fs-label);padding:11px 0}
.more[open]>summary{margin-bottom:6px}
.scroll{max-height:340px;overflow:auto}
.empty{color:var(--ink-sub);font-size:var(--fs-label);padding:4px 0}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}
.chip{border:1px solid var(--line);background:var(--surface);color:var(--ink);border-radius:var(--r-full);padding:3px 10px;min-height:32px;font:inherit;font-size:var(--fs-hint);cursor:pointer}
pre{white-space:pre-wrap;background:var(--brand-soft);border-radius:var(--r-md);padding:10px;font-family:inherit;font-size:var(--fs-hint);line-height:1.5;margin:8px 0 0;overflow-wrap:anywhere}
.page{display:none}.page.on{display:block}
.busy{opacity:.55;pointer-events:none}
.split{border-top:1px solid var(--line);padding:8px 0}
.sbtn{flex:none;border:0;background:var(--surface-2);color:var(--ink);width:var(--hit);height:var(--hit);border-radius:var(--r-full);font:inherit;font-size:var(--fs-label);cursor:pointer}
.sbtn[aria-expanded=true]{background:var(--brand);color:var(--on-brand)}
.search{max-width:980px;margin:10px auto 0}
.scene-h{display:flex;gap:10px;align-items:center;margin-bottom:4px}
.scene-h h2{margin:0}
.scene-h .hint{margin:0}
.l1{margin-top:12px}
.l1t{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:var(--fs-label);margin-bottom:4px}
.l1t b{font-weight:600}
.l1t .btn{margin-left:auto}
.l1>.hint{margin:0 0 6px}
.l1.inline{display:flex;align-items:center;gap:12px}
.l1.inline .l1x{flex:1;min-width:0}
.l1.inline .l1t{margin-bottom:0}
.steps{display:flex;gap:12px;flex-wrap:wrap}
.steps .l1{margin-top:6px}
.scene-more{display:block;width:100%;margin-top:12px;border:0;border-top:1px solid var(--line);background:transparent;color:var(--brand);font:inherit;font-size:var(--fs-label);text-align:left;padding:10px 0 0;min-height:var(--hit);cursor:pointer}
.confirm ul{margin:6px 0;padding-left:20px;font-size:var(--fs-label)}
.confirm .acts{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
.undo{display:flex;align-items:center;gap:8px;flex-wrap:wrap;background:var(--surface-2);border-radius:var(--r-md);padding:8px 10px;margin-top:8px;font-size:var(--fs-label)}
.undo span{flex:1;min-width:120px}
.flash{outline:3px solid var(--brand);outline-offset:4px;border-radius:var(--r-md)}
.sres{display:block;width:100%;text-align:left;border:0;border-top:1px solid var(--line);background:transparent;color:var(--ink);font:inherit;padding:10px 0;min-height:var(--hit);cursor:pointer}
.sres:first-child{border-top:0}
.sres b{display:block;font-weight:600}
.sres .path{display:block;font-size:var(--fs-meta);color:var(--ink-sub)}
.sres .hint{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pause{margin:0 0 10px;padding:12px 16px}
.pause.on{border:2px solid var(--brand);background:var(--brand-soft)}
.pause .row{padding:0 0 4px}
.pmeter{display:block;width:100%;height:10px;-webkit-appearance:none;appearance:none;border:0;border-radius:var(--r-full);background:var(--surface-2);overflow:hidden;margin:4px 0 8px}
.pmeter::-webkit-progress-bar{background:var(--surface-2);border-radius:var(--r-full)}
.pmeter::-webkit-progress-value{background:var(--brand);border-radius:var(--r-full)}
.pmeter::-moz-progress-bar{background:var(--brand);border-radius:var(--r-full)}
.flt{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:0 0 10px}
.chip.on{background:var(--brand);color:var(--on-brand);border-color:var(--brand)}
</style></head>
<body><header><div class="top"><h1>🐟 {her}控制面板</h1><span class="when" id="when"></span><button type="button" class="sbtn" id="sbtn" aria-label="搜尋設定" aria-expanded="false" aria-controls="sbox">🔍</button></div><div class="search" id="sbox" hidden><input type="search" id="sq" placeholder="搜尋設定：例如 主動、語音、記憶" aria-label="搜尋設定" autocomplete="off"></div><nav id="tabs"></nav></header>
<main id="app"><p class="hint">讀取中…</p></main><div id="toast" role="status" aria-live="polite"></div>
<script>
"use strict";
/*SETTINGS_DOC*/
/*L1_META*/
const key=new URLSearchParams(location.hash.slice(1)).get("k")||"";
const PROPS=new Set(["value","checked","disabled","hidden","open","selected","title"]);
let S=null,ST=null,TAB="home",ME=null,memQ="",memMax=20,HOP=0,MP="",pollT=null,CHG_ONLY=false,CHG_AT=null;
const DR={},OP={};
const $=s=>document.querySelector(s);
try{const t=localStorage.getItem("xl_tab");if(t)TAB=t}catch(e){}
{const t=new URLSearchParams(location.hash.slice(1)).get("tab");if(t)TAB=t}  /* 桌寵右鍵「桌寵設定」直接開到桌寵那頁 */

/* ---------- 組畫面（只用 createElement／append 字串，資料不會被當成 HTML） ---------- */
function h(tag,props,...kids){const el=document.createElement(tag);
 for(const [k,v] of Object.entries(props||{})){if(v==null||v===false)continue;
  if(k=="class")el.className=v;
  else if(k.startsWith("on")){if(typeof v=="function")el.addEventListener(k.slice(2),v)}
  else if(PROPS.has(k))el[k]=v;
  else el.setAttribute(k,v===true?"":String(v))}
 for(const c of kids.flat(Infinity)){if(c==null||c===false||c==="")continue;el.append(c instanceof Node?c:String(c))}
 return el}
const tok=n=>{n=Number(n)||0;return n>=1e4?(n/1e4).toFixed(1)+" 萬":String(n)};
const dv=(id,saved)=>id in DR?DR[id]:(saved??"");
function card(title,small,kids,cls){return h("div",{class:"card"+(cls?" "+cls:""),"data-card":typeof title=="string"?title:null},h("h2",null,title,small?h("small",null,small):null),kids)}
function row(title,hint,control){return h("div",{class:"row"},h("div",{class:"t"},h("b",null,title),hint?h("p",{class:"hint"},hint):null),control)}
function hint(t){return t?h("p",{class:"hint"},t):null}
function lbl(t,sub){return h("div",{class:"lbl"},t,sub?h("span",{class:"hint"},"（"+sub+"）"):null)}
function empty(t){return h("div",{class:"empty"},t)}
function more(id,summary,kids){return h("details",{class:"more",id,"data-sum":typeof summary=="string"?summary:null,open:!!OP[id],ontoggle:e=>{OP[id]=e.target.open}},h("summary",null,summary),kids)}
function btn(label,fn,cls,extra){return h("button",{class:"btn "+(cls||""),type:"button",onclick:fn,...(extra||{})},label)}
function sw(on,op,value,ask){return h("button",{class:"sw"+(on?" on":""),type:"button","aria-pressed":on?"true":"false","data-doc":op,"data-cur":on?"on":"off",
 onclick:e=>act(op,value===undefined?!on:value,e.currentTarget,{ask})})}
function swOnOff(cur,op){return sw(cur=="on",op,cur=="on"?"off":"on")}
function seg(list,cur,op,opts){opts=opts||{};return h("div",{class:"seg","data-doc":op,"data-cur":String(cur??"")},(list||[]).map(([k,l])=>h("button",{type:"button",class:(String(k)==String(cur)?"on":"")+(String(l).length>20?" long":""),disabled:!!opts.disabled,
 onclick:e=>act(op,k,e.currentTarget,{ask:opts.ask})},l)))}
function sel(list,cur,onchange,id){const s=h("select",{id,onchange},(list||[]).map(([v,l])=>h("option",{value:String(v),selected:String(v)==String(cur)},l)));
 if((list||[]).some(([v])=>String(v)==String(cur)))s.value=String(cur);return s}
function selAct(list,cur,op,id){const s=sel(list,cur,e=>act(op,e.target.value,e.target),id);s.setAttribute("data-doc",op);s.setAttribute("data-cur",String(cur??""));return s}
function inp(id,saved,ph,max){return h("input",{type:"text",id,value:dv(id,saved),placeholder:ph||"",maxlength:max||null,oninput:e=>{DR[id]=e.target.value},
 onkeydown:e=>{if(e.key=="Enter"){e.preventDefault();const b=e.target.parentNode.querySelector("button");if(b)b.click()}}})}
function ta(id,saved,rows,ph,max){return h("textarea",{id,rows:rows||3,value:dv(id,saved),placeholder:ph||"",maxlength:max||null,oninput:e=>{DR[id]=e.target.value}})}
function save(op,id,label,cls){return btn(label||"儲存",e=>{const i=$("#"+id);act(op,(i?i.value:"").trim(),e.currentTarget,{clear:[id]})},cls,{"data-doc":op})}
function addRow(...kids){return h("div",{class:"add"},kids)}
function item(tag,text,sub,...acts){return h("div",{class:"mem"},tag?h("span",{class:"tag"},tag):null,
 h("div",{class:"x"},h("div",null,text),sub?h("p",{class:"hint"},sub):null),acts.length?h("div",{class:"acts"},acts):null)}
/* 圖形小元件（DESIGN.md「比較條 stat」「大數字 nums」「狀態燈」「一排標籤 tags」）：有數字就畫條、條旁邊一定有字；只看不調 */
const pctOf=v=>Math.max(0,Math.min(100,Number(v)||0)),LV=new Set(["ok","warn","bad","off"]);
function stat(name,text,p,sub){return h("div",{class:"stat"},h("div",{class:"stat-h"},h("span",null,name),h("b",null,text)),
 p==null?null:h("div",{class:"meter","aria-hidden":"true"},h("i",{style:"width:"+pctOf(p)+"%"})),sub?hint(sub):null)}
function stats(rows){const mx=Math.max(0,...rows.map(r=>Number(r[1])||0));return rows.map(([n,v,t,sub])=>stat(n,t,mx?(Number(v)||0)/mx*100:0,sub))}
function nums(list){return h("div",{class:"money"},list.filter(Boolean).map(([big,small])=>h("div",{class:"n"},h("strong",null,big),h("span",{class:"hint"},small))))}
function lights(list){return h("div",{class:"lights"},list.filter(Boolean).map(([n,t,lv])=>h("div",{class:"light"},h("i",{class:"dot "+(LV.has(lv)?lv:"off")}),h("div",null,n,h("span",null,t)))))}
function tags(list){list=list.filter(Boolean);return list.length?h("div",{class:"tags"},list.map(t=>h("span",{class:"tag"},t))):null}
function note(id,name,...t){return more(id,"說明："+name,t.filter(Boolean).map(x=>hint(x)))}

/* ---------- 連線 ---------- */
const RETRY=["127.0.0.1","localhost"].includes(location.hostname)?"沒有成功，稍後再試":"沒有成功。連線太久沒用會自己關，回 Discord 再按一次「⚙️ 設定頁」";
function toast(t){const e=$("#toast");e.textContent=t;e.classList.add("show");clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove("show"),3200)}
function dead(){clearTimeout(pollT);document.body.replaceChildren(h("main",null,h("div",{class:"card"},h("h2",null,"🔒 連結失效"),
 h("p",null,"連結失效，請到 Discord #設定 按「⚙️ 設定頁」重新打開"))))}
async function api(path,body){const r=await fetch("/panel/api/"+path,{method:body?"POST":"GET",headers:{"X-Panel-Key":key,"Content-Type":"application/json"},
 body:body?JSON.stringify(body):undefined,cache:"no-store"});
 if(r.status==403){dead();throw 0}
 if(!r.ok)throw new Error("HTTP "+r.status);return r.json()}
async function act(op,value,el,opts){opts=opts||{};if(opts.ask&&!confirm(opts.ask))return;
 const box=el&&el.closest&&el.closest(".card");if(box)box.classList.add("busy");
 if(op=="morning_now")MP="準備中…";
 try{const r=await api("act",{op,value});const bad=/不能|要有|格式|找不到|太長|不認得|不對|失敗/.test(r.notice||"");
  if(!bad){(opts.clear||[]).forEach(k=>delete DR[k]);if(opts.ok)opts.ok(r)}
  S=r.state;if(S&&S.status)ST=S.status;
  if(op=="morning_now")MP=r.preview||"";else if(r.notice)toast(r.notice);
  draw()}
 catch(e){if(e)toast(RETRY)}finally{if(box)box.classList.remove("busy")}}

/* ---------- 分頁 ---------- */
const PAGES=[["home","🏠 她現在"],["chat","💬 聊天和個性"],["mem","🧠 記憶"],["pet","🖥 桌寵和電腦"],["voice","🔊 語音"],
 ["remind","⏰ 提醒和通知"],["sys","⚙️ 系統和花費"]];
function go(id){TAB=id;CHG_ONLY=false;CHG_AT=null;try{localStorage.setItem("xl_tab",id)}catch(e){}draw();window.scrollTo(0,0);
 if(id=="home"&&(!ST||Date.now()/1000-ST.at>30))poll()}
function drawNav(){$("#tabs").replaceChildren(...PAGES.map(([id,l])=>h("button",{type:"button",class:id==TAB?"on":"",onclick:()=>go(id)},l)));
 $("#when").textContent=ST?ST.checked+" 更新":""}
const DRAW={home:drawHome,chat:drawChat,mem:drawMemPage,pet:drawPetPage,voice:drawVoice,remind:drawRemind,sys:drawSys};
function safeDraw(id){try{return DRAW[id]()}catch(e){console.error(e);return h("div",{class:"card"},h("p",{class:"hint"},"這一區讀不到，稍後再試。"))}}
function expWrap(id,summary,cards){const list=(Array.isArray(cards)?cards:[cards]).flat(Infinity).filter(Boolean);if(!list.length)return null;
 return h("details",{class:"more span",id,"data-sum":summary,open:!!OP[id],ontoggle:e=>{OP[id]=e.target.open}},
  h("summary",null,"🔧 更多進階與專家設定："+summary+"（"+list.length+" 組）"),h("div",{class:"grid two",style:"margin-top:8px"},list))}
function filterBar(){const n=changedItems().length;
 return h("div",{class:"flt"},
  h("button",{type:"button",class:"chip"+(CHG_ONLY?" on":""),"aria-pressed":CHG_ONLY?"true":"false",
   onclick:()=>{CHG_ONLY=!CHG_ONLY;CHG_AT=CHG_ONLY?TAB:null;draw()}},(CHG_ONLY?"✓ ":"")+"只看改過的（"+n+"）"),
  CHG_ONLY?hint("只列目前和預設不一樣的設定；點「去看看」會自動展開所屬區塊。"):null)}
function pauseCard(){const P=S&&S.pause;if(!P)return null;
 return h("div",{class:"card pause"+(P.on?" on":""),role:"status"},h("div",{class:"row"},h("div",{class:"t"},h("b",null,P.label),
   h("p",{class:"hint"},P.on?"開著（從 "+P.from+" 開始）":P.wrapping?"關掉了，正在收尾":"關著，照常記")),
  btn(P.on?"關掉，照常記":"打開",e=>act("pause_notes",!P.on,e.currentTarget),P.on?"":"ghost",{"aria-pressed":P.on?"true":"false","aria-label":P.label})),hint(P.about))}
function draw(){if(!PAGES.some(([id])=>id==TAB))TAB="home";if(CHG_ONLY&&CHG_AT&&CHG_AT!=TAB){CHG_ONLY=false;CHG_AT=null}
 const y=window.scrollY;drawNav();
 if(SQ.trim()){$("#app").replaceChildren(...[pauseCard(),drawSearch()].filter(Boolean));docTips($("#app"));return}
 const bar=filterBar();
 if(CHG_ONLY){$("#app").replaceChildren(...[pauseCard(),bar,drawChanged()].filter(Boolean));docTips($("#app"));window.scrollTo(0,y);return}
 $("#app").replaceChildren(...[pauseCard(),bar].concat(PAGES.map(([id])=>h("section",{class:"page"+(id==TAB?" on":""),id:"p_"+id},id==TAB?safeDraw(id):null))).filter(Boolean));
 drawMem();docTips($("#app"));window.scrollTo(0,y)}
function drawHomeOnly(){if(TAB!="home"||SQ.trim()||CHG_ONLY)return;const p=$("#p_home");if(p){p.replaceChildren(safeDraw("home"));docTips(p);drawNav()}}
function schedule(){clearTimeout(pollT);pollT=setTimeout(poll,30000)}
async function poll(){clearTimeout(pollT);if(document.hidden||TAB!="home"){schedule();return}
 try{ST=await api("status");drawHomeOnly()}catch(e){}schedule()}
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&TAB=="home")poll()});

/* ---------- 第一層：情境卡（卡片、鍵、預設組在 panel_presets.py，只用既有的鍵） ---------- */
let SQ="",SIX=null,SIXS=null,PRE=null,UNDO=null,IXING=false,CIX=null;
const onOff=v=>v===true||v=="on"||v=="開"||v=="開啟"?"on":v===false||v=="off"||v=="關"||v=="關閉"?"off":String(v??"");
const isNum=v=>String(v??"").trim()!==""&&!isNaN(v);
const same=(a,b)=>onOff(a)==onOff(b)||(isNum(a)&&isNum(b)&&Number(a)==Number(b));
const docName=op=>(L1.names||{})[op]||String(docTip(op)).split("：")[0]||op;  /* 名稱有冒號的由 L1.names 給 */
const docText=op=>{const s=String(docTip(op)),n=(L1.names||{})[op],i=n&&s.startsWith(n+"：")?n.length:s.indexOf("：");return i<0?"":s.slice(i+1)};
const nm=(list,cur)=>((list||[]).find(x=>String(x[0])==String(cur))||[])[1]||(cur==null?"":String(cur));
const show=(op,v)=>{if(op=="brain_model")return (((S.brain||{}).models||[]).find(m=>m.id==v)||{}).name||String(v);const o=onOff(v);return o=="on"?"開":o=="off"?"關":(v==null||v===""?"—":String(v)=="0"&&(L1.zero||{})[op]?L1.zero[op]:String(v)+((L1.units||{})[op]||""))};
const changed=(op,cur)=>op in L1.def&&cur!=null&&!same(cur,L1.def[op]);
const BOOL_OPS=new Set(["work","deep","spend_warn"]);  /* 這三個原本就送 true／false，其他開關送 on／off */
function defVal(op){const d=L1.def[op];if(BOOL_OPS.has(op))return onOff(d)=="on";const o=onOff(d);return o=="on"||o=="off"?o:String(d)}
const rawOf=v=>typeof v=="boolean"?(v?"on":"off"):String(v??"");
function resetBtn(op){return btn("↺ 預設",e=>act(op,defVal(op),e.currentTarget),"ghost small",{"aria-label":docName(op)+"：改回預設（"+show(op,L1.def[op])+"）"})}
function l1(op,cur,label,control,sub,inline){const ch=changed(op,cur);
 const head=h("div",{class:"l1t"},ch?h("span",{class:"changed-dot",role:"img","aria-label":"改過"}):null,h("b",null,label),ch?resetBtn(op):null);
 return inline?h("div",{class:"l1 inline","data-ops":op},h("div",{class:"l1x"},head,hint(sub)),control)
  :h("div",{class:"l1","data-ops":op},head,sub?hint(sub):null,control)}
function curOf(op){const I=S.inner||{},O=S.ownlife||{},X=S.xllife||{},A=S.spend||{};
 if(op=="reachout")return I.reachout;
 if(op.startsWith("discord_")||op=="notify_channel")return (S.discord_routes||{})[op];
 if(op.startsWith("dlv_"))return (S.deliver||{})[op.slice(4)];
 if(op.startsWith("rp_"))return (S.pacing||{})[op.slice(3)];
 if(op.startsWith("style_"))return (I.style||{})[op.slice(6)];
 if(op=="ownlife_on"){const s=(O.switches||[]).find(x=>x[0]=="on");return s?s[2]:null}
 if(op.startsWith("ownlife_")){const c=(O.choices||[]).find(x=>x[0]==op.slice(8));return c?c[2]:null}
 if(op.startsWith("spend_cap_")){const a=(A.accounts||[]).find(x=>(x.caps||[]).some(c=>"spend_"+c[0]==op));return a?(a.caps.find(c=>"spend_"+c[0]==op)[4]):null}
 if(op=="spend_warn_claude_sonnet"){const a=(A.accounts||[]).find(x=>x.key=="claude");return a&&a.caps?a.caps[2][4]:null}
 if(op=="spend_warn")return A.warn;
 if(op=="brain_model")return (S.brain||{}).model;
 if(op in X)return X[op];
 return S[op]}
/* 步進器：－ 值 ＋；prev／next 是按下去要送的值，null＝到邊界（按鈕變灰） */
function step(op,cur,prev,next,fmt){return h("div",{class:"step","data-doc":op,"data-cur":String(cur??"")},
 h("button",{type:"button",disabled:prev==null,"aria-label":docName(op)+"：減少"+(prev==null?"":"到 "+fmt(prev)),onclick:e=>act(op,String(prev),e.currentTarget)},"−"),
 h("output",null,fmt(cur)),
 h("button",{type:"button",disabled:next==null,"aria-label":docName(op)+"：增加"+(next==null?"":"到 "+fmt(next)),onclick:e=>act(op,String(next),e.currentTarget)},"＋"))}

/* 預設組：兩三檔；按了先出確認（列出舊 → 新），套用後可一鍵復原 */
function presetCur(id){const P=L1.presets[id];return (P.levels.find(l=>Object.entries(l[3]).every(([op,v])=>same(curOf(op),v)))||[])[0]||null}
function preset(id){const P=L1.presets[id];if(!P)return null;const cur=presetCur(id),lv=P.levels.find(l=>l[0]==cur);
 const pend=PRE&&PRE.id==id?P.levels.find(l=>l[0]==PRE.k):null;
 return h("div",{class:"l1","data-ops":Object.keys(P.levels[0][3]).join(" ")},
  h("div",{class:"l1t"},h("b",null,P.title)),
  h("div",{class:"preset",role:"group","aria-label":P.title},P.levels.map(([k,em,label])=>h("button",{type:"button",class:k==cur?"on":null,"aria-pressed":k==cur?"true":"false",
   onclick:()=>{PRE=k==cur?null:{id,k};UNDO=null;draw()}},h("span",{class:"em","aria-hidden":"true"},em),(k==cur?"✓ ":"")+label))),
  pend?confirmBox(id,pend):hint(lv?"「"+lv[2]+"」："+lv[4]:"目前是自訂（和上面幾檔都不一樣）；按一檔會先列出要改什麼，確認才套用。"),
  UNDO&&UNDO.id==id?h("div",{class:"undo",role:"status"},h("span",null,"已套用「"+UNDO.label+"」"),
   UNDO.items.length?btn("↩ 復原",e=>act("preset_apply",{label:"復原",items:UNDO.items},e.currentTarget,{ok:()=>{UNDO=null}}),"small"):null,
   btn("✕",()=>{UNDO=null;draw()},"ghost small",{"aria-label":"關掉這一行"})):null)}
function confirmBox(id,lv){const items=Object.entries(lv[3]).map(([op,v])=>[op,v,curOf(op)]),diff=items.filter(([op,v,c])=>!same(c,v));
 return h("div",{class:"confirm",role:"group","aria-label":"確認套用「"+lv[2]+"」"},
  h("b",null,"套用「"+lv[2]+"」會改這些："),
  h("ul",null,items.map(([op,v,c])=>h("li",null,docName(op)+"："+(same(c,v)?show(op,v)+"（不變）":show(op,c)+" → "+show(op,v))))),
  h("div",{class:"acts"},btn(diff.length?"套用（改 "+diff.length+" 項）":"已經是這樣了",e=>applyPreset(id,lv,diff,e.currentTarget),"",{disabled:!diff.length}),
   btn("取消",()=>{PRE=null;draw()},"ghost")))}
function applyPreset(id,lv,diff,el){const old=diff.filter(([op,v,c])=>c!=null).map(([op,v,c])=>[op,rawOf(c)]);
 act("preset_apply",{label:lv[2],items:diff.map(([op,v])=>[op,String(v)])},el,{ok:()=>{PRE=null;UNDO={id,label:lv[2],items:old}}})}
function scene(id,now,kids){const sc=L1.scenes.find(s=>s[0]==id);if(!sc)return null;const [,icon,title,ops,tab,anchor,count]=sc;
 const n=ops.filter(op=>changed(op,curOf(op))).length,tn=nm(PAGES,tab);
 return h("div",{class:"card scene","data-ops":ops.join(" ")},
  h("div",{class:"scene-h"},h("span",{class:"scene-ic","aria-hidden":"true"},icon),h("div",null,h("h2",null,title),hint(now))),
  kids,
  h("button",{type:"button",class:"scene-more",onclick:()=>jump(tab,anchor)},"細調 ▸（這類共 "+count+" 項，在「"+tn+"」）"+(n?"・這張卡改過 "+n+" 項":"")))}
const VOICE=[["off","關"],["auto","可以用，由她決定"]],voiceNow=()=>S.voice=="off"?"off":"auto";  // 舊資料的 on 在 Discord 就是可以用
const CORE_S={all:"全部帶",sections:"分塊挑",small:"只帶重要的",layered:"分層"},HIST_S={all:"整段",recent:"最近幾回合",batch:"分批截斷"};
function drawScenes(){const I=S.inner||{},Y=I.style||{},O=S.ownlife,X=S.xllife,A=S.spend,D=S.dsh,B=S.brain,out=[];
 out.push(scene("talk","語音："+nm(VOICE,voiceNow()),[
  l1("voice",voiceNow(),docName("voice"),seg(VOICE,voiceNow(),"voice")),
  S.brain?hint(S.brain.line):null,
  preset("human")]));
 out.push(scene("reach",nm(I.reachouts,I.reachout),[
  I.reachouts?l1("reachout",I.reachout,docName("reachout"),seg(I.reachouts,I.reachout,"reachout")):null,
  hint(I.reachout=="off"?"關著：她不會主動找你。":"開著：什麼時候找你、說什麼、幾則都是她自己決定。下面這幾檔限的是紀念日祝賀。"),
  preset("reach")]));
 out.push(scene("work",(S.work?"工作模式開著":"工作模式關著")+(S.deep?"・深度研究開著（很耗錢）":"")+(D?"・DSH "+(D.online?(D.busy?"正在做事":"在線"):"離線"):""),[
  l1("work",S.work,docName("work"),sw(S.work,"work"),"關著時她不能動電腦",true),
  B?l1("brain_model",B.model,docName("brain_model"),selAct(brainModels(),B.model,"brain_model","l1_brain_model"),B.problem||"聊天、做事、她自己的生活都用這一個"):null]));
 if(I.core_modes)out.push(scene("mem","記憶："+(CORE_S[Y.core_mode]||Y.core_mode||"—")+"・前情："+(HIST_S[Y.history_mode]||Y.history_mode||"—"),[
  l1("style_core_mode",Y.core_mode,docName("style_core_mode"),seg(I.core_modes.map(([k,l])=>[k,CORE_S[k]||l]),Y.core_mode,"style_core_mode"),nm(I.core_modes,Y.core_mode)),
  I.core_totals?l1("style_core_total",Y.core_total,docName("style_core_total"),seg(I.core_totals.map(v=>[v,Number(v).toLocaleString()+" 字"]),Y.core_total,"style_core_total"),"只在「全部帶」時用"):null,
  I.history_modes?l1("style_history_mode",Y.history_mode,docName("style_history_mode"),seg(I.history_modes.map(([k,l])=>[k,HIST_S[k]||l]),Y.history_mode,"style_history_mode"),nm(I.history_modes,Y.history_mode)):null,
  (I.style_labels||{}).certainty?l1("style_certainty",Y.certainty,docName("style_certainty"),swOnOff(Y.certainty,"style_certainty"),"記不清的會標「大概記得」",true):null]));
 if(A&&A.accounts)out.push(scene("spend",(A.month?A.month+"・":"")+A.accounts.map(a=>a.label+" "+a.pct+"%").join("・")+(A.stopped?"・⚠ 到上限，先停了":""),[
  A.accounts.map(a=>{const op="spend_cap_"+(a.cap_key||a.key),c=Number(a.cap)||0,lo=Number(a.cap_lo)||0,hi=Number(a.cap_hi)||1000,pct=Math.max(0,Math.min(100,Number(a.pct)||0));
   const prev=c<=lo?null:Math.max(lo,c-(c>50?10:1)),next=c>=hi?null:Math.min(hi,c+(c>=50?10:1));
   return l1(op,a.cap,a.label+"：這個月 US$"+Number(a.usd).toFixed(2)+"／"+(c?"US$"+c:"不設上限")+"（"+a.pct+"%）",[
    h("progress",{class:"pmeter",max:"100",value:String(pct),"aria-label":a.label+" 已用 "+a.pct+"%"}),
    step(op,c,prev,next,n=>Number(n)?"上限 $"+n:"不設")])}),
  l1("spend_warn",A.warn,A.warn_label||docName("spend_warn"),sw(A.warn,"spend_warn",!A.warn),"每個帳戶每個月只發一次",true)]));
 if(O||X){const on=curOf("ownlife_on"),T=(X&&X.today)||{};
  out.push(scene("life",(on===false?"關著":"開著")+(T.day?"・"+(T.asleep?"在睡":"醒著"):""),[
   O?l1("ownlife_on",on,docName("ownlife_on"),sw(on,"ownlife_on",on?"off":"on"),"每天自己找東西看、記筆記、長出興趣",true):null,
   X?[l1("life_on",X.life_on,"聊天時帶著她今天的事",swOnOff(X.life_on,"life_on"),"睡了沒、今天自己決定過什麼",true),
    T.day?hint(T.sleep):null]:null]))}
 return out}
/* 搜尋＋全頁控件索引：設定名稱＋白話說明（SETTINGS_DOC）、卡片標題、展開區標題、情境卡 */
function elCur(el,op){if(!el)return null;const d=el.dataset||{};
 if(op=="pet_manual"&&!d.cur){const M=S&&S.pet&&S.pet.health&&S.pet.health.manual;return (M&&M.mode)||"auto"}
 if(d.cur!==undefined)return d.cur;
 const tag=String(el.tagName||"").toUpperCase();if(tag=="SELECT")return el.value;
 if(tag=="BUTTON"&&el.parentNode&&el.parentNode.children&&el.parentNode.children.length>=2){
  const first=el.parentNode.children[0],ft=String((first&&first.tagName)||"").toUpperCase();
  if(first!==el&&(ft=="INPUT"||ft=="TEXTAREA"))return first.value}
 return curOf(op)}
function elText(el){if(!el)return "";const tag=String(el.tagName||"").toUpperCase();
 if(tag=="SELECT"){const o=Array.from(el.children||[]).find(k=>k.selected||(k.attrs&&"selected" in k.attrs));
  return o?((o.texts&&o.texts.join(""))||o.textContent||"").trim():""}
 if(String(el.className||"").split(/\s+/).includes("seg")){const b=Array.from(el.children||[]).find(k=>String(k.className||"").split(/\s+/).includes("on"));
  return b?((b.texts&&b.texts.join(""))||b.textContent||"").trim():""}
 return ""}
function walkIx(el,tab,path,ctx,add,addCtrl){if(!el||!el.children)return;const d=el.dataset||{};let c=ctx;
 if(d.card){c={card:d.card,sum:null,opens:(ctx.opens||[]).slice()};add(tab,path,d.card,"",d.card,c.opens,true)}
 if(String(el.tagName).toUpperCase()=="DETAILS"&&el.id){c={card:c.card,sum:d.sum||c.sum,opens:(c.opens||[]).concat(el.id)};if(d.sum)add(tab,path+(c.card?" › "+c.card:""),d.sum,"",el.id,c.opens,false,true)}
 if(d.doc&&docTip(d.doc)){const pth=path+(c.card?" › "+c.card:"")+(c.sum?" › "+c.sum:"");
  add(tab,pth,docName(d.doc),docText(d.doc),d.doc,c.opens||[]);
  if(addCtrl)addCtrl({tab,path:pth,label:docName(d.doc),op:d.doc,cur:elCur(el,d.doc),lbl:elText(el),opens:c.opens||[]})}
 for(const k of Array.from(el.children))walkIx(k,tab,path,c,add,addCtrl)}
function searchIndex(){if(SIX&&SIXS===S&&CIX)return SIX;const out=[],seen=new Set(),ctrls=[];
 const add=(tab,path,label,text,target,opens,isCard,isMore)=>{const k=tab+"|"+label+"|"+(target||"");if(seen.has(k))return;seen.add(k);
  out.push({tab,path,label,text,target,opens:opens||[],isCard:!!isCard,isMore:!!isMore,hay:(label+" "+text+" "+path).toLowerCase()})};
 const home=nm(PAGES,"home");
 for(const sc of L1.scenes){add("home",home,sc[1]+" "+sc[2],sc[3].filter(op=>docTip(op)).map(docName).join("、"),sc[0],[],false);
  for(const op of sc[3])if(docTip(op))add("home",home+" › "+sc[2],docName(op),docText(op),op,[])}
 IXING=true;try{for(const [tab,tn] of PAGES){if(tab=="home")continue;let root=null;try{root=DRAW[tab]()}catch(e){continue}walkIx(root,tab,tn,{card:null,sum:null,opens:[]},add,x=>ctrls.push(x))}}
 finally{IXING=false}
 SIX=out;SIXS=S;CIX=ctrls;return out}
function isDefMatch(x,defv,allForOp,alts){if(x.cur==null)return true;
 const hit=d=>same(x.cur,d)||(x.lbl&&same(x.lbl,d));
 if(hit(defv)||(alts||[]).some(hit))return true;  /* alts：別的模組用同一個鍵名時它的預設（all_def_alt） */
 if(x.op=="morning"){const p=String(defv).split(/\s+/),m=S&&S.morning;return onOff(x.cur)==onOff(p[0])&&(!p[1]||!m||m.at==p[1])}
 if(x.op=="notify"&&defv=="全部開")return allForOp.every(k=>onOff(k.cur)=="on");
 return false}
function changedItems(){searchIndex();const defMap=L1.all_def||{},altMap=L1.all_def_alt||{},byOp={},order=[];
 for(const x of (CIX||[])){if(!x.op||!(x.op in defMap))continue;
  if(!byOp[x.op]){byOp[x.op]=[];order.push(x.op)}byOp[x.op].push(x)}
 const out=[];
 for(const op of order){const list=byOp[op],defv=defMap[op];
  /* 同一個鍵出現在好幾處：任一處和預設不同就算改過（原本 some 會被沒改的那處蓋掉）。
     空值（沒填的「自訂」輸入框、自訂時沒亮的選項）不算訊號，除非每一處都是空的。 */
  const live=list.filter(x=>String(x.cur??"")!=="");
  const diff=(live.length?live:list).filter(x=>!isDefMatch(x,defv,list,altMap[op]));
  if(!diff.length)continue;
  out.push({...diff[0],defv})}
 return out}
function drawChanged(){const hits=changedItems();
 return h("div",{class:"grid"},card("🎛️ 和預設不一樣的設定",hits.length+" 項",[
  hits.length?hits.map(x=>item(nm(PAGES,x.tab),x.label,
   x.path+"｜現在："+show(x.op,x.cur)+"（預設 "+show(x.op,x.defv)+"）",
   x.op in L1.def?btn("↺ 預設",e=>act(x.op,defVal(x.op),e.currentTarget),"ghost small"):null,
   btn("去看看 ▸",()=>jump(x.tab,x.op,x),"small")))
  :empty("目前全部設定都和預設一樣。")
 ]))}
function drawSearch(){const q=SQ.trim().toLowerCase(),words=q.split(/\s+/).filter(Boolean),hits=searchIndex().filter(x=>words.every(w=>x.hay.includes(w))).map((x,i)=>[words.every(w=>x.label.toLowerCase().includes(w))?0:1,i,x]).sort((a,b)=>a[0]-b[0]||a[1]-b[1]).map(a=>a[2]);  /* 名稱對到的排前面 */
 return h("div",{class:"grid"},card("🔍 搜尋「"+SQ.trim()+"」","找到 "+hits.length+" 個",[
  hits.length?h("div",null,hits.slice(0,60).map(x=>h("button",{type:"button",class:"sres",onclick:()=>jump(x.tab,x.target,x)},
   h("b",null,x.label),h("span",{class:"path"},x.path),x.text?h("span",{class:"hint"},x.text):null)))
   :empty("找不到。換個說法試試，例如「主動」「語音」「記憶」「花費」。"),
  hits.length>60?hint("只列前 60 個，多打幾個字縮小範圍。"):null]))}
function closeSearch(){SQ="";const q=$("#sq"),b=$("#sbox"),t=$("#sbtn");if(q)q.value="";if(b)b.hidden=true;if(t)t.setAttribute("aria-expanded","false")}
const cssq=s=>String(s).replace(/["\\]/g,"\\$&");
/* 跳到某個設定：先展開它所在的「細部／專家區」，退出篩選，切頁，捲過去閃一下 */
function jump(tab,target,x){if(!x&&target)x=searchIndex().find(i=>i.tab==tab&&i.target==target&&!i.isCard)||searchIndex().find(i=>i.tab==tab&&i.target==target);
 ((x&&x.opens)||[]).forEach(id=>{OP[id]=true});CHG_ONLY=false;CHG_AT=null;closeSearch();go(tab);if(!target)return;
 const sel=x&&x.isCard?'[data-card="'+cssq(target)+'"]':x&&x.isMore?"#"+cssq(target):tab=="home"&&L1.scenes.some(s=>s[0]==target)?'[data-ops="'+cssq(L1.scenes.find(s=>s[0]==target)[3].join(" "))+'"]':'[data-doc="'+cssq(target)+'"]';
 const el=document.querySelector(sel)||document.querySelector('[data-ops~="'+cssq(target)+'"]');
 if(el&&el.scrollIntoView){el.scrollIntoView({block:"center"});el.classList.add("flash");setTimeout(()=>el.classList.remove("flash"),1600)}}

/* ---------- 🏠 她現在 ---------- */
function petSetting(name){const groups=(S.pet&&S.pet.groups)||[];for(const g of groups)for(const o of g[1])if(o[0]==name)return o[3];return null}
function money(sum){if(!sum)return null;if(sum.twd!=null)return "NT$"+Number(sum.twd).toFixed(1);if(sum.usd!=null)return "US$"+Number(sum.usd).toFixed(2);return null}
function drawHome(){const T=ST||{},M=T.mood,H=S.pet&&S.pet.health,man=(H&&H.manual&&H.manual.mode)||"auto",sp=T.spend||{};
 const hero=h("div",{class:"card span"},h("div",{class:"hero"},h("div",{class:"face"},(M&&M.emoji)||"💭"),
  h("div",{class:"who"},h("div",{class:"big"},M?M.headline:(ST?"讀不到她的心情":"讀取中…")),
   M&&M.since?hint("最近一次動靜："+M.since):null)),
  h("div",{class:"facts"},(T.facts||[]).map(([k,v])=>h("div",{class:"fact"},h("b",null,k),v))));
 const health=card("🚦 各部分正常嗎",ST?ST.checked+" 檢查":"",[lights((T.lights||[]).map(L=>[L.name,L.text,L.level])),
  btn("重新檢查",()=>poll(),"ghost small wide")]);
 const today=sp.today,month=sp.month;
 const spend=card("💰 今天花了多少",month?"近 30 天 "+(money(month)||tok(month.tokens)+" tokens"):"",[
  h("div",{class:"money"},
   h("div",{class:"n"},h("strong",null,today?today.replies+" 則":"—"),h("span",{class:"hint"},"她傳給你的")),
   h("div",{class:"n"},h("strong",null,today?(money(today)||tok(today.tokens)):"—"),h("span",{class:"hint"},today&&money(today)?"今天估計花費":"今天用的 tokens")),
   h("div",{class:"n"},h("strong",null,sp.balance||"讀不到"),h("span",{class:"hint"},"DeepSeek 餘額"))),
  h("div",{class:"bars"},(sp.bars||[]).map(([l,p])=>h("div",{class:"bar"},l,h("div",{class:"meter"},h("i",{style:"width:"+Math.max(0,Math.min(100,Number(p)||0))+"%"})),p+"%"))),
  (sp.bars||[]).length?null:empty("今天還沒有用量")]);
 const quick=card("⚡ 快速切換",null,[h("div",{class:"quick"},
  h("div",{class:"q"},h("b",null,"你在不在"),seg([["auto","自動"],["dnd1","勿擾 1h"],["away","不在"]],man=="dnd"?"dnd1":man,"pet_manual",{disabled:!H})),
  h("div",{class:"q"},h("b",null,"她看不看電腦"),seg([["on","開始用電腦"],["off","結束用電腦"]],petSetting("using"),"pet_s_using")))],"span");
 const jobs=(T.jobs||[]).length?card("⏳ 正在做的事",null,h("ul",{class:"tl"},T.jobs.map(j=>h("li",null,j))),"span"):null;
 const tl=card("🕒 最近發生的事",null,(T.timeline||[]).length?h("ul",{class:"tl"},T.timeline.map(x=>h("li",null,h("time",null,x.time),h("span",null,x.text))))
  :empty(ST?"最近沒有特別的事":"讀取中…"),"span");
 return h("div",{class:"grid two"},hero,...drawScenes(),health,spend,quick,jobs,tl)}

/* ---------- 💬 聊天和個性 ---------- */
function brainModels(){return S.brain.models.map(m=>[m.id,m.name+"・"+m.cost+(m.no_key?"（要先存金鑰）":"")])}
function brainBox(){const B=S.brain;if(!B)return null;
 return [lbl("模型"),selAct(brainModels(),B.model,"brain_model","brain_model"),
  lbl("思考程度","越高想得越深、越慢"),seg(B.efforts,B.effort,"brain_effort"),
  B.problem?hint("⚠ "+B.problem):null,hint(B.hint)]}
/* 換模型看得到一個月大概多少錢（brain_cost.py）：同一把尺比長短，原句收在「怎麼估的」 */
function monthCost(B){const all=B.models.filter(m=>m.month),ms=all.filter(m=>(m.month_usd||[]).length),mx=Math.max(0,...ms.flatMap(m=>m.month_usd.map(x=>x[1])));
 return [ms.length?lbl("每天聊幾則，一個月大概多少錢",B.month_basis):null,
  ms.map(m=>h("div",{class:"split"},h("b",null,m.name+(m.id==B.model?"（現在用）":"")),
   m.month_usd.map(([n,usd])=>h("div",{class:"bar"},n+" 則",h("div",{class:"meter","aria-hidden":"true"},h("i",{style:"width:"+(mx?pctOf(usd/mx*100):0)+"%"})),"US$"+(usd>=10?Math.round(usd):usd.toFixed(1)))),
   m.capped?h("p",{class:"hint warn-text"},"⚠ 她自己的事會先碰到每天上限、當天就停"):null)),
  all.length?more("brain_month","怎麼估的",all.map(m=>hint(m.name+"："+m.month))):null]}
function drawChat(){const B=S.brain,I=S.inner,D=S.dsh,N=S.hername,out=[],t3=[];
 if(N)out.push(card("🏷 "+N.label,N.now,[hint(N.hint),addRow(inp("her_name_in",N.value,"",N.max),save("her_name","her_name_in")),N.waiting?hint("已經存成「"+N.value+"」，重開她的服務後才會換。"):null]));
 out.push(card("🧠 她的大腦",null,[brainBox(),B?hint(B.line):null,...(B?monthCost(B):[])]));
 if(I&&I.mood)out.push(drawMood(I.mood));
 if(I)out.push(drawStyle(I),drawReach(I));
 if(S.xllife)out.push(drawXlLife(S.xllife));
 out.push(card("🛠 工作模式",null,[
  row("開啟工作模式","開著，{her}能在電腦上幫你做事；關著就不能動，聊天和查資料照常",sw(S.work,"work")),
  D&&D.online?null:hint("工作引擎"+(D?"沒有回應":"沒有連上")+"，現在不能交辦要動電腦的事。"),
  S.authz?drawAuthz(S.authz):null]));
 if(S.persona)t3.push(drawPersona(S.persona));
 if(S.xlhost)t3.push(drawXlHost(S.xlhost));
 if(S.xlturn)t3.push(drawXlTurn(S.xlturn));
 if(S.guard)t3.push(drawGuard(S.guard));
 if(S.obagents)t3.push(drawObAgents(S.obagents));
 if(I)t3.push(drawSelf(I),drawFeedback(I));
 if(S.deliver)t3.push(drawDeliver(S.deliver));
 if(S.pacing)t3.push(drawPacing(S.pacing));
 const exp=expWrap("exp_chat","人設分段、收發站、權限備援、子代理、口吻紀錄與送達",t3);if(exp)out.push(exp);
 return h("div",{class:"grid two"},out)}
function drawPersona(P){const num=(X,n)=>(X.choices[n]||[]).map(v=>[v,v]),C=P.scene;
 return card("🧬 人設三區・現場段","初版"+(P.initial?"已存":"還沒存")+"・這一代第 "+(P.applied??"–")+" 版・待併入 "+(P.pending||0),[
  hint("①原則唯讀；②她自己寫的區（下面的開關打開後她才能改）；③每改一次留一版、可以退回，下一代會話才生效。"),
  ["persona_self_write"].map(n=>row(P.labels[n],P.hints[n],swOnOff(P[n],n))),
  more("ch_persona","細部：字數上限、版本",[
   ["persona_section_max","persona_total_max","persona_weekly_delta_chars"].map(n=>[lbl(P.labels[n],P.hints[n]),seg(num(P,n),P[n],n)]),
   (P.versions||[]).map(v=>row("#"+v.id+" "+v.kind+"・"+v.author,v.note||"",seg([[String(v.id),"退回"]],"","persona_rollback")))]),
  C?more("ch_scene","每輪【現場】：說錯的事、記憶、預算",Object.keys(C.labels).map(n=>[lbl(C.labels[n],C.hints[n]),seg(num(C,n),C[n],n)])):null])}
/* 她回一則花的時間，每一段的中位和最慢一成（只有時間，沒有內容） */
function turnTimes(X){const sec=v=>v==null?"—":v.toFixed(1)+" 秒",L=(X&&X.stages)||[];
 return more("xl_times","她回一則的時間花在哪",L.length?[lbl("最近 "+X.days+" 天，"+X.n+" 則","「平常」是中位；「慢」是最慢那一成的起點，條也照它畫"),
  stats(L.map(s=>[s.label,s.p90,"平常 "+sec(s.p50)+"・慢 "+sec(s.p90)]))]:[hint("最近 7 天還沒有紀錄；她回過話就會開始有。")])}
function drawXlTurn(T){const num=n=>(T.choices[n]||[]).map(v=>[v,v]),R=T.off_reasons||{};
 return card("🧠 大腦每輪","她每一輪回話都照這裡",[
  hint("你連傳幾則、大腦還沒開始想時，排隊中的併成一輪（分段貼上照「收發站」那套）。"),
  Object.keys(T.labels).map(n=>T.choices[n].join()=="on,off"?row(T.labels[n],T.hints[n]+(R[n]?"・預設關："+R[n]:""),swOnOff(T[n],n)):[lbl(T.labels[n],T.hints[n]),seg(num(n),T[n],n)]),turnTimes(S.turntimes)])}
function drawXlLife(L){const num=n=>(L.choices[n]||[]).map(v=>[v,v]),T=L.today||{};
 return card("🌱 她自己的生活",T.day?(T.asleep?"在睡":"醒著"):"",[
  hint("什麼時候睡、什麼時候醒、滑什麼、寫什麼都是她自己決定，這裡只看不調。"),T.day?lights([[T.asleep?"在睡":"醒著",T.sleep,T.asleep?"off":"ok"]]):null,
  (T.items||[]).length?h("ul",{class:"tl"},T.items.map(x=>h("li",null,h("span",null,x)))):null,
  (L.hers||[]).length?[lbl("她自己調過的","按一下就改回她調之前的"),L.hers.map(x=>row(x.label+"："+x.old+" → "+x.new,tsf(x.at)+(x.why?"・"+x.why:""),seg([[x.old,"改回 "+x.old]],"",x.op)))]:null,
  more("ch_xllife","細部：主動找你、興趣分級",
   Object.keys(L.labels).map(n=>[lbl(L.labels[n],L.hints[n]||""),seg(num(n),L[n],n)])),diaryBox()])}
/* 📔 她的小日記：打開才讀（/panel/api/diary），只看不改；程式不推給你，想看就來這裡或在聊天跟她要 */
const tsf=s=>s?new Date(s*1000).toLocaleString("zh-TW",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false}):"—";
let DY=null,DYDAY="",DYVER=null,DYBUSY=false;
function dyFill(box){if(!DY){box.replaceChildren(hint(DYBUSY?"讀取中…":"打開就會讀"));return}
 if(!DY.ok){box.replaceChildren(hint("現在讀不到"),btn("再試一次",()=>loadDY(),"ghost"));return}
 const E=DY.entry,V=DY.versions||[];
 box.replaceChildren(...[hint("她自己寫的，長短、格式都是她決定；每一版都留著。程式不會把日記推給你，她想分享會自己說。"),
  DY.days.length?h("div",{class:"chips"},DY.days.slice(0,14).map(d=>btn(d.day.slice(5).replace("-","/")+(d.day==DY.day?" ●":""),()=>{DYDAY=d.day;DYVER=null;loadDY()},"ghost"))):hint("她還沒寫過日記。"),
  E?h("div",{class:"diary-text",style:"white-space:pre-wrap"},E.text||"（這一版是空的）"):null,
  E?hint(tsf(E.at)+"・第 "+(V.findIndex(v=>v.id==E.id)+1)+"／"+V.length+" 版"):null,
  V.length>1?h("div",{class:"chips"},V.map((v,i)=>btn("第 "+(i+1)+" 版",()=>{DYVER=v.id;loadDY()},"ghost"))):null,
  h("a",{href:"/panel/diary#k="+encodeURIComponent(key),target:"_blank",rel:"noopener noreferrer"},"在新分頁看（網頁連結）")].filter(Boolean))}
async function loadDY(){if(DYBUSY)return;DYBUSY=true;const b0=document.getElementById("diarybox");if(b0)dyFill(b0);
 try{DY=await api("diary",{day:DYDAY,version:DYVER})}catch(e){if(e===0)return;DY={ok:false}}
 DYBUSY=false;const b=document.getElementById("diarybox");if(b)dyFill(b)}
function diaryBox(){const box=h("div",{id:"diarybox"});dyFill(box);const d=more("xl_diary","📔 她的小日記",[box]);
 d.addEventListener("toggle",()=>{if(d.open&&!DY)loadDY()});if(OP.xl_diary&&!DY&&!DYBUSY&&!IXING)setTimeout(loadDY);return d}
function drawXlHost(X){const num=n=>(X.choices[n]||[]).map(v=>[v,v]),S=X.switches||[];
 return card("🚪 Discord 收發站","Discord 聊天走這裡",[
  hint("Discord 外殼和大腦中間的收發站：排隊、拆泡泡、記哪些送到了。Discord 一般聊天一律走這裡；收發站連不上時先回一句、排著等它回來再照順序回。"),
  S.map(n=>row(X.labels[n],X.hints[n],swOnOff(X[n],n))),
  more("ch_xlhost","細部：處理中…、拆泡泡、換會話",
   Object.keys(X.labels).filter(n=>!S.includes(n)).map(n=>[lbl(X.labels[n],X.hints[n]),seg(num(n),X[n],n)]))])}
function drawGuard(G){const num=n=>(G.choices[n]||[]).map(v=>[v,v]),F=G.fallback||{},R=G.reasons||{};
 const when=t=>t?new Date(t*1000).toLocaleString("zh-TW",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false}):"—";
 return card("🛡️ 大腦的權限和備援",F.active?"現在用備援中："+(R[F.reason]||F.reason||""):"",[
  hint("到每月花費上限只擋、不換便宜模型（上限在「💰 本月花費」）；DeepSeek 只在主腦出錯時備援。"),
  lights([["主腦",F.active?"沒在用："+(R[F.reason]||F.reason||""):"正常",F.active?"bad":"ok"],["備援",F.active?"從 "+when(F.since)+" 開始用；"+(F.until?when(F.until)+" 後再試主腦":"下一則就會再試主腦"):"待命，沒在用",F.active?"warn":"off"]]),
  row(G.labels.ob_fallback,G.hints.ob_fallback,swOnOff(G.ob_fallback,"ob_fallback")),
  more("ch_guard","細部：探測時間、最近換備援",[
   lbl(G.labels.ob_fallback_probe_min,G.hints.ob_fallback_probe_min),seg(num("ob_fallback_probe_min"),G.ob_fallback_probe_min,"ob_fallback_probe_min"),
   (F.log||[]).length?h("ul",{class:"tl"},F.log.map(x=>h("li",null,h("time",null,when(x.at)),h("span",null,(R[x.class]||x.class)+(x.note?"（"+x.note+"）":""))))):null])])}
function drawObAgents(O){const R=O.off_reasons||{};
 return card("🧩 大腦的子代理、快取、讀檔和搜尋",O.ob_subagents=="on"?"子代理有給":"子代理沒給",[
  hint("只有大腦的主腦和備援有子代理。改了下一輪生效，大腦會自己重開一次。"),
  Object.keys(O.labels).map(n=>O.choices[n].includes("on")?row(O.labels[n],O.hints[n]+(R[n]?"・預設關："+R[n]:""),swOnOff(O[n],n)):[lbl(O.labels[n],O.hints[n]),seg(O.choices[n].map(v=>[v,(O.words||{})[v]||v]),O[n],n)]),
  O.workdir?drawObWorkdir(O.workdir):null])}
function drawObWorkdir(W){const W2=W.words||{},custom=!(W.choices||[]).includes(W.value);
 return [lbl(W.label,W.hint),seg((W.choices||[]).map(v=>[v,W2[v]||v]),custom?"":W.value,"ob_workdir"),
  addRow(inp("ob_workdir_in",custom?W.value:"","或填一個本機資料夾的完整路徑",260),save("ob_workdir","ob_workdir_in","用這個資料夾","ghost small")),
  hint("現在實際用："+W.effective+(W.problem?"（⚠ 設定的資料夾不能用："+W.problem+"所以先用她自己的工作區）":"")),
  hint("預設理由："+W.reason)]}
function drawAuthz(A){const num=n=>(A.choices[n]||[]).map(v=>[v,v]);
 return [lbl("🔒 DSH 動東西前要你明確說"),
  ["authz_gate","authz_trash_words","authz_outbound","authz_voice"].map(n=>row(A.labels[n],A.hints[n],swOnOff(A[n],n))),
  more("ch_authz","細部：字數、按鈕時效、備份天數",
   ["authz_chars","authz_minutes","dsh_undo_days"].map(n=>[lbl(A.labels[n],A.hints[n]),seg(num(n),A[n],n)]))]}
function drawMood(M){const it=x=>item("#"+x.id,x.what,x.closure+(x.size?"・"+x.size+"事":"")+"・"+x.at+(x.quiet_days?"・"+x.quiet_days+" 天沒動靜":""));
 return card("🙂 她心裡的事","還沒收尾 "+M.open.length+" 件",[
  hint("她自己記下發生的事、自己想怎麼看、自己決定收尾；這裡只看。三個設定在「她自己的生活」。"),
  h("div",{class:"scroll"},M.open.length?M.open.map(it):empty("現在沒有")),
  M.watch.length?[lbl("一週提起比較多次的","只是觀察，不擋她說"),M.watch.map(w=>item("#"+w.id,w.why))]:null,
  more("mood_log","最近收尾的（"+M.closed.length+" 件）",h("div",{class:"scroll"},M.closed.length?M.closed.map(it):empty("還沒有")))])}
function drawSelf(I){return card("📝 她記得自己說過的",null,[
  row("記得自己說過的話","她說過的喜好、看法、答應你的事會記下來，之後前後一致",sw(I.selfmem_on=="on","inner_selfmem",I.selfmem_on=="on"?"off":"on")),
  more("in_self","她說過的（"+I.self_facts.length+" 條）",h("div",{class:"scroll"},I.self_facts.length?I.self_facts.map(x=>item(x.kind,x.text,null,
   btn("刪",e=>act("inner_self_del",x.id,e.currentTarget,{ask:"刪掉這條？她就不會再照這條講。"}),"del small"))):empty("還沒有")))])}
function drawStyle(I){const L=I.style_labels,Y=I.style;
 return card("🗣 說話的樣子",null,[
  [["cut_guard","style_cut_guard"],["to_traditional","style_to_traditional"]]
   .map(([k,op])=>row(L[k],null,sw(Y[k]=="on",op,Y[k]=="on"?"off":"on")))])}
function thumbs(up,down){up=Number(up)||0;down=Number(down)||0;return stats([["👍",up,up+" 次"],["👎",down,down+" 次"]])}
function drawFeedback(I){return card("👍 你給的評分",null,[
  lbl("回覆下面的 👍👎（你點的會存起來，之後拿來調她）"),seg(I.feedbacks,I.feedback,"feedback"),
  lbl("最近 30 天"),thumbs(I.fb_up,I.fb_down),
  I.fb_bad.length?more("in_bad","最近被 👎 的（"+I.fb_bad.length+"）",I.fb_bad.map(x=>item(null,x.reply,"你："+x.prompt+(x.reason?"・"+x.reason:"")))):null])}
function drawReach(I){return card("📨 她主動找你",null,[
  lbl("她主動找你","送到哪邊在「💬 Discord」的「主動訊息和通知送哪邊」選"),seg(I.reachouts,I.reachout,"reachout"),
  hint("她傳了你還沒回、或你在打電動、她在睡覺，就不會吵你；要不要傳、傳什麼是她自己決定。"),
  I.reach_log.length?more("in_reachlog","最近主動傳的（"+I.reach_log.length+"）",I.reach_log.map(x=>item(x.at,x.text))):null,
  hint("要不要找你、說什麼，是她閒著的時候自己決定的，所以沒有內容可以先看。")])}
function drawPacing(P){const n=(k,u)=>P.choices[k].map(v=>[v,(P.names[v]||v)+u]);const L=k=>P.labels[k];
 return card("🕰️ 擬人節奏",null,[
  hint("等你講完再回、引用回覆兩個開關預設都開。Discord 的「等你講完再回」、打字殘影、原生語音在 Discord 卡；引用回覆在這裡。"),
  row(L("quote_reply"),"你連傳好幾則、或隔一陣子才回時，偶爾用 Discord 的「回覆」引用你那一則再回",swOnOff(P.quote_reply,"rp_quote_reply")),
  lbl(L("quote_level")),seg(n("quote_level",""),P.quote_level,"rp_quote_level"),
  more("rp_tune","細部常數（"+(P.tuning||[]).length+" 項，預設＝原本的值）",(P.tuning||[]).map(k=>[lbl(L(k),(P.tuning_hints||{})[k]||""),seg(n(k,""),P[k],"rp_"+k)]))])}
function drawDeliver(V){const n=(k,u)=>V.choices[k].map(v=>[v,v=="0"&&(k=="proactive_gap"||k=="proactive_daily")?"不限":v+u]);
 return card("📬 送達",null,[
  row("分段貼上等貼完再回","一次貼很長的東西會變成好幾則；長訊息先等幾秒，你貼完再一起回",sw(V.paste_merge=="on","dlv_paste_merge",V.paste_merge=="on"?"off":"on")),
  row("閒聊拆成幾個泡泡","只拆閒聊：查資料、有來源、程式碼、電腦工作的回覆照舊一則",sw(V.chat_split=="on","dlv_chat_split",V.chat_split=="on"?"off":"on")),
  lbl("閒聊怎麼拆","她自己決定：她寫回覆時自己決定要不要分、分幾則；照句子切：舊做法，夠長就在句子邊界切"),seg(V.choices["chat_split_mode"].map(v=>[v,{self:"她自己決定",sentence:"照句子切"}[v]||v]),V.chat_split_mode,"dlv_chat_split_mode"),
  row("提醒、早報、到價通知換著說","幾組固定句型輪流用；數字照程式排好的，不讓模型改",sw(V.notice_vary=="on","dlv_notice_vary",V.notice_vary=="on"?"off":"on")),
  more("dlv_more","細部（8 項）",[lbl("閒聊最多拆成幾則"),seg(n("chat_parts"," 則"),V.chat_parts,"dlv_chat_parts"),
   lbl("最後一段進來後等幾秒才回"),seg(n("paste_wait"," 秒"),V.paste_wait,"dlv_paste_wait"),
   lbl("多長的訊息才等"),seg(n("paste_min"," 字"),V.paste_min,"dlv_paste_min"),
   lbl("主動訊息至少隔多久"),seg(n("proactive_gap"," 分鐘"),V.proactive_gap,"dlv_proactive_gap"),
   lbl("主動訊息 24 小時內最多幾則"),seg(n("proactive_daily"," 則"),V.proactive_daily,"dlv_proactive_daily"),
   hint("只限制紀念日祝賀（她主動說的話也算進次數，但她自己決定傳幾則、隔多久，不會被擋）；不限＝不擋（預設）；提醒和你自己設的通知不受限制。"),
   lbl("Discord 送不出去重試幾次","主動訊息、通知送 Discord 失敗時先存起來再試；用完還是不行就存著，你下次在 Discord 說話時自動補送。0＝不重試，直接存著"),seg(n("dc_retry"," 次"),V.dc_retry,"dlv_dc_retry"),
   lbl("Discord 重試間隔幾分鐘"),seg(n("dc_retry_gap"," 分鐘"),V.dc_retry_gap,"dlv_dc_retry_gap"),
   lbl("重開服務前最多等她回完幾分鐘","bridge 不正常要重啟時，她正在回話就先等她回完；卡超過這麼久照樣重啟。0＝不等（舊做法）"),seg(n("restart_wait"," 分鐘"),V.restart_wait,"dlv_restart_wait")]),
  more("dlv_hush","你說過別提的事（"+(V.hush||[]).length+" 件）",[h("div",{class:"scroll"},(V.hush||[]).length?V.hush.map(x=>item(null,x.topic,"還有 "+x.left+" 天",
    btn("刪",e=>act("hush_del",x.topic,e.currentTarget,{ask:"從清單拿掉？她就不會再看到「你說過別提」。"}),"del small"))):empty("沒有")),
   (V.hush||[]).length?btn("全部清掉",e=>act("hush_clear",1,e.currentTarget,{ask:"清空整份清單？"}),"ghost small wide"):null])])}

/* ---------- 🧠 記憶 ---------- */
function memMeta(x){if(!x.kind&&!x.since)return null;
 return (x.kind||"")+(x.since?"・"+x.since+" 起有效":"")+(x.quote?"・出處 "+(x.said||"")+"「"+x.quote+"」":x.origin?"・"+x.origin:"・沒有出處")}
function memItem(x){
 if(ME===x.id)return h("div",{class:"mem"},h("div",{class:"x"},h("textarea",{id:"me_text",rows:4,value:x.text}),hint(memMeta(x)),
  addRow(btn("儲存",e=>{const t=$("#me_text");ME=null;act("memory_edit",{id:x.id,text:t?t.value:""},e.currentTarget)},"small"),btn("取消",()=>{ME=null;drawMem()},"ghost small"))));
 return item(null,x.text,memMeta(x),
  S.memview?btn("編輯",()=>{ME=x.id;drawMem()},"ghost small"):null,
  S.memview?btn("失效",e=>act("memory_invalid",x.id,e.currentTarget,{ask:"標成失效？{her}不會再當成現在的事，問以前的事時才會想起（原文留著，可以還原）。"}),"ghost small"):null,
  btn("刪除",e=>act("memory_del",x.id,e.currentTarget,{ask:"確定刪掉這條記憶？刪了{her}就不記得了（原文留 14 天，可以從「最近的記憶變更」還原）。"}),"del small"))}
function drawMem(){const box=$("#memlist");if(!box||!S)return;const list=S.memview?S.memview.items:S.memories;if(!list){box.replaceChildren();return}
 const q=memQ.toLowerCase();const hits=list.filter(x=>!q||String(x.text).toLowerCase().includes(q)||String(x.kind||"").toLowerCase().includes(q));
 box.replaceChildren(...(hits.length?hits.slice(0,memMax).map(memItem):[empty(q?"找不到符合的記憶":"還沒有記憶")]),
  hits.length>memMax?btn("再顯示 "+Math.min(20,hits.length-memMax)+" 條（共 "+hits.length+"）",()=>{memMax+=20;drawMem()},"ghost wide"):"")}
function nightView(N){const kinds={same:"一字不差",duplicate:"幾乎重複",too_long:"太長",secret:"像密碼",contradiction:"互相矛盾"};
 const rv=Object.entries(N.review||{}),B=N.budget,sk=(B&&B.skipped)||[],lim=(u,m)=>m?u/m*100:null;
 return [nums([[N.last_day?String(N.last_day).slice(5).replace("-","/"):"還沒跑過","上次整理"],[N.diaries+" 天","有日記的日子"],[N.weeks+" 篇","週記"],N.unsourced!=null?[N.unsourced+" 條","沒有出處的記憶"]:null]),
  B?[lbl("上一晚叫模型"),stat("次數",B.calls+"／"+B.limit_calls+" 次",lim(B.calls,B.limit_calls)),stat("tokens",tok(B.tokens)+"／"+tok(B.limit_tokens),lim(B.tokens,B.limit_tokens)),
   sk.length?[hint("跳過沒做的："),tags(sk)]:null]:null,
  rv.length?[lbl("體檢找到、待確認的"),stats(rv.map(([k,v])=>[kinds[k]||k,v,v+" 件"]).sort((a,b)=>b[1]-a[1]))]:null,
  hint(N.layered?"核心區：分層模式不用這個，請用 L2 卡片的退回":"核心區 "+N.versions+" 版"+(N.active_at?"（目前用 "+N.active_at+" 那版）":""))]}
function drawMemPage(){const M=S.memories,V=S.memview,I=S.inner,out=[],t3=[];const list=V?V.items:M;
 out.push(card("🧠 她記得你什麼",list?list.length+" 條":"",[
  addRow(inp("remember","","記一件新的事，例：我對花生過敏"),save("remember","remember","記住")),
  list?[V?[stats([["現在有效",V.counts.stored,V.counts.stored+" 條"],["有出處的",V.counts.valid_db,V.counts.valid_db+" 條"],["已失效的舊版本",V.counts.invalid_db,V.counts.invalid_db+" 筆"]]),
    V.counts.stored!=V.counts.valid_db?hint("前兩個數字不一樣：新記憶下一輪對話會補上出處"):null]:null,
   h("input",{type:"text",id:"memq",value:memQ,placeholder:"搜尋記憶或分類（例：偏好）",style:"margin-top:10px",oninput:e=>{memQ=e.target.value;memMax=20;drawMem()}}),
   h("div",{id:"memlist",class:"scroll",style:"max-height:520px"})]
   :hint("讀不到記憶，稍後再試。")],"span"));
 const held=(V&&V.held)||[];
 if(V)out.push(card("🤔 待確認的新記憶",held.length?held.length+" 條":"沒有",[
  held.length?held.map(x=>item(null,x.text,[x.reason,x.at,x.quote?"你說：「"+x.quote+"」":""].filter(Boolean).join("・"),
   btn("記下",e=>act("memory_held_keep",x.id,e.currentTarget),"ghost small"),
   btn("丟掉",e=>act("memory_held_drop",x.id,e.currentTarget,{ask:"丟掉這條？"}),"ghost small"))):empty("沒有"),
  hint("從附件、轉傳或螢幕上的字整理出來的、推論出來你沒明說的、跟你鎖住的狀態不一樣的，先放這裡，不會被{her}拿來用。")]));
 const heldOld=(V&&V.held_expired)||[],hoSize=(V&&V.held_expired_page)||20,hoPages=Math.max(1,Math.ceil(heldOld.length/hoSize));
 HOP=Math.min(Math.max(0,HOP),hoPages-1);
 if(V&&heldOld.length)t3.push(card("🗃️ 過期的待確認",heldOld.length+" 條",[
  heldOld.slice(HOP*hoSize,HOP*hoSize+hoSize).map(x=>item(null,x.text,[x.reason,x.at,x.quote?"你說：「"+x.quote+"」":""].filter(Boolean).join("・"),
   btn("記下",e=>act("memory_held_keep",x.id,e.currentTarget),"ghost small"),
   btn("丟掉",e=>act("memory_held_drop",x.id,e.currentTarget,{ask:"丟掉這條？"}),"ghost small"))),
  hoPages>1?addRow(btn("上一頁",()=>{HOP--;draw()},"ghost small"),hint("第 "+(HOP+1)+"／"+hoPages+" 頁"),btn("下一頁",()=>{HOP++;draw()},"ghost small")):null,
  hint(V.held_expired_hint||"")]));
 const T=S.memtune;
 // 回憶題門檻和批次截斷的數值放在前情那段，不放在「近期焦點和記憶搜尋」區
 const GATE_NUM=/^(?:recall_lex_|history_batch_)/;
 const numRow=([k,l,v,lo,hi])=>[lbl(l,lo+"～"+hi),addRow(inp("mt_"+k,String(v)),save("memtune_"+k,"mt_"+k,"儲存","ghost small"))];
 if(T)t3.push(card("✅ 近期焦點和記憶搜尋",null,[more("memtune","細部設定",[
  (T.numbers||[]).filter(([k])=>!GATE_NUM.test(k)&&!/^l2_/.test(k)&&!/^month_/.test(k)).map(numRow)]),
  hint("近期生活焦點：你講過有日期的事（看牙、簡報、出國），剛過 2 天到往後幾天內的，她會記得關心。")]));
 // 分層核心（L2）：目前內容、退回上一版、影子統計
 const KL=S.layered;
 if(KL){const v=KL.version,sh=KL.shadow;
  t3.push(card("🧱 分層核心（L2）",KL.mode=="layered"?"使用中":"影子記錄中",[
   (KL.switches||[]).map(([k,l,on])=>row(l,null,sw(!!on,"k_sw_"+k,!on))),
   ((T&&T.numbers)||[]).filter(([k])=>/^l2_/.test(k)).map(numRow),
   lbl("目前 L2 內容"),
   v?[tags([v.at+" 那版","約 "+(v.tokens??"?")+" token",v.lines+" 行","共 "+v.count+" 版"]),
      h("pre",{style:"max-height:360px;overflow:auto;font-size:12px"},v.text),
      addRow(btn("退回上一版",e=>act("k_rollback","",e.currentTarget,{ask:"L2 退回上一版？今天不會再換版。"}),"ghost small"))]
    :hint("還沒有 L2 版本（下一輪一般對話或夜間整理會建一版）。"),
   sh?[lbl("影子統計（最近 "+sh.turns+" 輪平均）"),stats([["全部放（"+sh.all_count+" 行）",sh.all_tokens,"約 "+sh.all_tokens+" token"],["L2（"+sh.l2_count+" 條）",sh.l2_tokens,"約 "+sh.l2_tokens+" token"],["新記下的",sh.delta_tokens,"約 "+sh.delta_tokens+" token"]]),hint("每輪另外撈到 "+sh.recall+" 條，其中 "+sh.recall_in_l2+" 條 L2 已經有")]:null,
   (KL.hub||[]).length?more("k_hub","hub 候選（"+KL.hub.length+"）",stats(KL.hub.map(x=>[(x.text||x.id)+(x.promoted?"（已放進 L2）":""),x.mu,String(Math.round(x.mu*1000))]))):null,
   note("k_l2_note","L2 怎麼運作","分層核心（L2）：核心模式選「分層」時，每輪固定帶這一小份（身分與界線、現在的狀態每項一行、約定與偏好、常提到的事、其他重要的事，裝到上面的 token 數為止），每天最多換一版（夜間整理換，免得一直打破快取），白天新記下的放在每輪附註；其他記憶每輪照話題撈，L2 已經帶的不會重複撈。已經過了日期、被新值取代的舊值、技術記憶、像密碼的不放進 L2（照樣找得到）；沒有原話的舊記憶看上面那個開關：開著也放（標「只記得有這回事」），關掉就不放。核心模式還是「全部放」時，這裡是影子：每輪另算一份 L2 只記數字和 id，不改回覆。退回上一版之後當天不再換版。")]))}
 // 記憶零件（開源做法）：每項一個開關、閾值和天數、詞表、稱呼對照表、夜間整併報告與回滾
 const MR=S.memreuse;
 if(MR){const MC=MR.consolidate||{},MN=MC.nights||[];
  t3.push(card("🧩 記憶零件（開源做法）",null,[
   (MR.switches||[]).map(([k,l,on])=>row(l,null,sw(!!on,"memreuse_sw_"+k,!on))),
   more("mr_tune","閾值和天數",(MR.numbers||[]).map(([k,l,v,lo,hi])=>[lbl(l,lo+"～"+hi),addRow(inp("mr_n_"+k,String(v)),save("memreuse_n_"+k,"mr_n_"+k,"儲存","ghost small"))])),
   more("mr_words","詞表",(MR.words||[]).map(([k,l,v])=>[lbl(l),ta("mr_w_"+k,v,2),addRow(save("memreuse_w_"+k,"mr_w_"+k,"儲存","ghost small"),
    btn("改回預設",e=>act("memreuse_w_"+k,"default",e.currentTarget,{ask:"改回預設？",clear:["mr_w_"+k]}),"ghost small"))])),
   more("mr_alias_box","稱呼對照表",[hint("一行一組，同一組用「、」隔開，例如：{alias}；單字叫法不收。只用來找記憶，不改你的原話和記憶。"),
    ta("mr_alias",MR.alias||"",3),addRow(save("memreuse_alias","mr_alias","儲存","ghost small"))]),
   more("mr_alias_suggest","稱呼候選（"+(((MR.alias_suggest||{}).items||[]).length)+" 組待確認）",
    ((MR.alias_suggest||{}).items||[]).length?(MR.alias_suggest.items).map(x=>[hint("「"+(x.names||[]).join("、")+"」"+(x.why?"："+x.why:"")),
      addRow(btn("是同一個，加進對照表",e=>act("memreuse_alias_yes",String(x.id),e.currentTarget),"ghost small"),
             btn("不是",e=>act("memreuse_alias_no",String(x.id),e.currentTarget),"ghost small"))])
     :[hint((MR.alias_suggest||{}).on?"沒有待確認的候選。":"夜間找稱呼候選關著；打開後每晚列出可能是同一個人／東西的不同叫法，勾了才加進對照表。")]),
   more("mr_episodes","情節小卡",[(((MR.episodes||{}).cards||[]).length?(MR.episodes.cards).map(x=>hint(x.text))
     :[hint((MR.episodes||{}).on?"還沒有小卡。":"情節層關著：以前整理好的小卡也不帶。")]),
    hint("這裡是以前整理好的；現在不再寫新的，那天的事她寫在自己的日記。")]),
   more("mr_consolidate","以前的夜間整併（"+(MN.length?"最近 "+MN.length+" 晚":"沒有")+"）",
    MN.length?MN.map(n=>[lbl(n.night),tags([...Object.entries(n.counts||{}).map(([k,v])=>k+" "+v),n.applied?"已處理 "+n.applied+" 對":null]),
      (n.items||[]).map(x=>item(x.action+"・"+x.state,"「"+x.old+"」→「"+x.new+"」",x.why)),
      n.more?hint("另外 "+n.more+" 對沒列出"):null,
      n.applied?addRow(btn("回滾這次",e=>act("memreuse_revert",n.night,e.currentTarget,{ask:"回滾 "+n.night+" 這一晚的夜間整併？標失效的那幾條恢復成有效、多掛的出處拿掉；回滾過的之後不會再自動處理。"}),"ghost small")):null])
     :[hint("沒有以前的整併紀錄。")]),
   note("mr_note","這些零件怎麼運作","出處和授權見 stack/third_party/NOTICES.md。除了稱呼對照表，其他都預設開。很像的兩條夜裡只並排，是不是同一件由她醒來自己決定。以前夜間整併處理過的只標失效、不刪，可以整晚回滾。")]))}
 // 每晚合併了哪些重複的記憶（k_runs，唯讀；每晚一個「回滾這次」）
 const KR=S.kruns;
 if(KR&&KR.enabled){const KN=KR.nights||[];
  t3.push(card("🧹 合併了哪些重複的記憶",KN.length?"最近 "+KN.length+" 晚":"還沒合併過",[
   KN.length?KN.map(n=>[lbl(n.night+"・合併 "+n.count+" 對"+(n.open<n.count?"・已回滾 "+(n.count-n.open)+" 對":"")),
     n.items.map(x=>item(x.reverted?"↩ 已回滾":"合併",x.text||x.kept,"多掛 "+x.sources+" 筆出處")),
     n.more?hint("另外 "+n.more+" 對沒列出"):null,
     n.open?addRow(btn("回滾這次",e=>act("kmerge_revert",n.night,e.currentTarget,{ask:"回滾 "+n.night+" 這一晚的重複記憶合併？被併掉的那條恢復成有效、多掛的出處拿掉；回滾過的之後不會再自動合併。"}),"ghost small")):null])
    :hint("還沒有合併過（每晚整理時，一字不差的重複記憶會在這裡列出）。"),
   note("kr_note","合併怎麼做","設定「一字不差的重複記憶」選「加出處合併」時，每晚整理把完全一樣的兩條合成一條：留最早說的那條、內容一個字都不改，較新那條的出處（原話、時間）多掛到留下的那條，較新那條只標失效（原文留著，問「以前」時照樣找得到）。是狀態槽目前的值、或兩條狀態不一樣的不合併。")]))}
 // 月度章節：開關、字數和觸發詞、每月內容、退回上一版、這個月不要用、重寫
 const KM=S.month;
 if(KM){const cs=KM.chapters||[];
  t3.push(card("📅 月度章節",cs.length?cs.length+" 個月":"還沒有",[
   (KM.switches||[]).map(([k,l,on])=>row(l,null,sw(!!on,"k_sw_"+k,!on))),
   ((T&&T.numbers)||[]).filter(([k])=>/^month_/.test(k)).map(numRow),
   more("k_month_words","觸發詞",((T&&T.words)||[]).filter(([k])=>/^month_/.test(k)).map(([k,l,v])=>[lbl(l),ta("mt_"+k,v,2),
    addRow(save("memtune_"+k,"mt_"+k,"儲存","ghost small"),
     btn("改回預設",e=>act("memtune_"+k,"default",e.currentTarget,{ask:"改回預設？",clear:["mt_"+k]}),"ghost small"))])),
   cs.length?cs.map(c=>[lbl(c.month,c.at),tags([c.status_label,c.off?"這個月不用":null,"第 "+c.version+" 版","共 "+c.versions+" 版"+(c.rejected?"（"+c.rejected+" 版沒過）":""),c.sentences+" 句","檢核刪 "+c.dropped+" 句"]),c.reject?hint("⚠ 退回原因："+c.reject):null,
     c.text?h("pre",{style:"max-height:260px;overflow:auto;font-size:12px"},c.text):null,
     (c.reasons||[]).length?more("k_month_r_"+c.month,"刪掉的句子（"+c.reasons.length+"）",c.reasons.map(r=>hint(r))):null,
     addRow(c.status=="active"?btn("退回上一版",e=>act("k_month_rollback",c.month,e.currentTarget,{ask:c.month+" 的章節退回上一版？"+(c.has_prev?"":"（沒有更早的版本，這個月先不帶章節）")}),"ghost small"):null,
      c.off?btn("恢復使用",e=>act("k_month_on",c.month,e.currentTarget),"ghost small")
       :btn("這個月不要用",e=>act("k_month_off",c.month,e.currentTarget,{ask:c.month+" 這個月的章節不要用？"}),"ghost small"),
      btn("重寫",e=>act("k_month_redo",c.month,e.currentTarget,{ask:c.month+" 要請她重寫這個月嗎？她寫好之前先用現在這版。"}),"ghost small"))])
    :hint("還沒有月度章節（每個月初她會知道上個月的還沒寫，寫不寫由她決定）。"),
   note("km_note","章節怎麼來的","月度章節：每個月初，她會知道上個月的回顧還沒寫，寫不寫、寫什麼由她自己決定，寫了就整份存著，程式不改。平常不帶，只有你問到「上個月、那陣子、十月的時候」這類過去某段時間才帶那個月的章節。")]))}
 // 單值狀態槽、雙邊抽取、過期行程
 const SL=S.slots;
 if(SL)t3.push(card("🗂️ 狀態槽、誰說的、過期行程",SL.elapsed?"已過沒說結果 "+SL.elapsed+" 件":null,[
  (SL.switches||[]).map(([k,l,on])=>row(l,null,sw(!!on,"slots_sw_"+k,!on))),
  more("slots_list","單值狀態槽（"+(SL.slots||[]).length+" 個）",[
   (SL.slots||[]).map(s=>[row(s.label+(s.value?"："+s.value:""),
     [s.value?"（"+(s.since||"?")+" 起"+(s.past?"・以前 "+s.past+" 筆":"")+(s.locked?"・已鎖住":"")+"）":"（還沒有）",
      s.description,"換值："+s.update_description].join("　"),
     sw(!!s.enabled,"slots_enable_"+s.key,!s.enabled)),
    s.value?addRow(btn(s.locked?"解鎖":"鎖住（背景不能改）",e=>act("slots_"+(s.locked?"unlock_":"lock_")+s.key,"",e.currentTarget),"ghost small")):null,
    more("sl_d_"+s.key,"改名稱和說明",[ta("sl_def_"+s.key,[s.label,s.description,s.update_description].join("｜"),2),
     addRow(save("slots_def_"+s.key,"sl_def_"+s.key,"儲存","ghost small"))])]),
   lbl("加一個槽"),ta("sl_add","",2,"代號（英文小寫）｜名稱｜說明｜什麼時候換"),
   addRow(save("slots_add","sl_add","加入","ghost small"),
    btn("全部改回預設",e=>act("slots_reset","",e.currentTarget,{ask:"槽清單和說明全部改回預設？（槽裡記的值不會刪）"}),"ghost small"))]),
  more("slots_tune","細部設定",[
   (SL.numbers||[]).map(([k,l,v,lo,hi])=>[lbl(l,lo+"～"+hi),addRow(inp("sl_n_"+k,String(v)),save("slots_n_"+k,"sl_n_"+k,"儲存","ghost small"))])]),
  (SL.bot||[]).length?more("slots_bot","{her}自己說的（"+SL.bot.length+"）",SL.bot.map(([t,d])=>item(null,t,d))):null,
  note("slots_note","狀態槽怎麼運作","三個總開關預設開著；關掉就不用那一項。出差、暫住這類一陣子的事，整理時由她標成暫時的，就不換槽、另記一條。單值狀態槽：住哪、工作、感情這類一次只有一個答案的事，你說了新的，舊的標成「以前」留著、不刪；晚到的舊消息只進歷史；你按「鎖住」或在記憶清單手動改過的，背景整理不能改、新說法先放待確認。雙邊抽取：分清楚是你說的還是{her}說的，{her}的建議有沒有被你接受，由整理的她看整段判斷，接受了才記成兩人一起定的，{her}自己說的另外放、不當成你的事。過期行程：每晚不用模型、照日期把過了、沒說結果的行程標成「已過」，對話時寫成「（原訂 11/25，已過 3 天，結果沒聽你說）」。")]));
 if(I&&I.core_modes)out.push(card("📦 每次帶多少記憶給她",null,[
  lbl(I.style_labels.core_mode),seg(I.core_modes,I.style.core_mode,"style_core_mode"),
  lbl(I.style_labels.core_total),seg(I.core_totals.map(v=>[v,Number(v).toLocaleString()+" 字"]),I.style.core_total,"style_core_total"),
  I.style_labels.certainty?row(I.style_labels.certainty,"記不清的才標：大概記得／只記得有這回事／以前是這樣，照這個決定講得多肯定（只看出處，不看多久以前）",sw(I.style.certainty=="on","style_certainty",I.style.certainty=="on"?"off":"on")):null,
  I.core_items?more("cm_small","只帶最重要的、前情、話題",[
   lbl(I.style_labels.core_items),seg(I.core_items.map(v=>[v,v+" 條"]),I.style.core_items,"style_core_items"),
   lbl(I.style_labels.core_tokens),seg(I.core_tokens.map(v=>[v,"約 "+Number(v).toLocaleString()]),I.style.core_tokens,"style_core_tokens"),
   lbl(I.style_labels.small_recall),seg(I.small_recalls.map(v=>[v,v+" 條"]),I.style.small_recall,"style_small_recall"),
   hint("上面三個只在「只帶最重要的幾條」時有用：常駐的照重要度挑，其他的每輪照話題撈回來，同一句原話記成好幾條只帶一條。"),
   lbl(I.style_labels.history_mode),seg(I.history_modes,I.style.history_mode,"style_history_mode"),
   lbl(I.style_labels.history_turns),seg(I.history_turns.map(v=>[v,v+" 回合"]),I.style.history_turns,"style_history_turns"),
   lbl(I.style_labels.history_tokens),seg(I.history_tokens.map(v=>[v,"約 "+Number(v).toLocaleString()]),I.style.history_tokens,"style_history_tokens"),
   hint("只看最近幾回合：你看到的對話紀錄不變，只是她每輪讀的前情變短；更早的靠摘要和每輪撈回的舊對話片段。"),
   row(I.style_labels.topic_gate,"你說「先放著」、已經有結果的事，她每一輪都看得到，提不提由她決定",sw(I.style.topic_gate=="on","style_topic_gate",I.style.topic_gate=="on"?"off":"on")),
   I.topic_list?more("topic_list","話題狀態（"+I.topic_list.filter(x=>x.key!="active").length+" 件）",[h("div",{class:"scroll"},
    I.topic_list.filter(x=>x.key!="active").length?I.topic_list.filter(x=>x.key!="active").map(x=>item(x.state,x.topic,x.left=="永久"?"永久":"還有 "+x.left+" 天",
     btn("解除",e=>act("topic_release",x.topic,e.currentTarget,{ask:"解除這件事？之後{her}會照常聊它。"}),"small"))):empty("沒有")),
    hint("她看你的原話記下來的。解除後就當作還在進行；你自己又拿出來講，她也會改回進行中。")]):null,
   ((T&&T.numbers)||[]).filter(([k])=>GATE_NUM.test(k)).map(numRow),
   I.style_labels.review_closed?row(I.style_labels.review_closed,"打開後摘要會原樣保留「【已結束／勿再主動提】…」，關著時只標「已結束」",sw(I.style.review_closed=="on","style_review_closed",I.style.review_closed=="on"?"off":"on")):null]):null,
  hint("全部帶：每條還有效的記憶每一輪都放進去；總字數超過上限才改成挑跟話題有關的。改掉的舊說法只在你問「以前／之前」時才帶。")]));
 if(I&&I.night_ats)out.push(card("🌙 每晚整理",null,[
  S.nightly?nightView(S.nightly):null,
  btn("現在跑一次夜間整理",e=>act("nightly_now",1,e.currentTarget,{ask:"現在跑一次夜間整理？會照每晚上限叫便宜模型；今天跑完，凌晨那次就不再跑。"}),"ghost wide"),
  lbl(I.style_labels.night_at),seg(I.night_ats.map(v=>[v,v]),I.style.night_at,"style_night_at"),
  ["nightly_scan","weekly_note"].map(k=>row(I.style_labels[k],null,sw(I.style[k]=="on",k=="nightly_scan"?"style_nightly_scan":"style_weekly_note",I.style[k]=="on"?"off":"on"))),
  more("nt_more","細部",[lbl(I.style_labels.dup_merge),seg(I.dup_merges,I.style.dup_merge,"style_dup_merge"),
   S.nightly&&!S.nightly.layered&&S.nightly.versions>1?btn("核心區退回上一版",e=>act("core_rollback",1,e.currentTarget,{ask:"核心區退回上一版？（目前這版不會刪）"}),"ghost wide"):null]),
  hint("日記由{her}自己寫，夜裡不代寫；上週的「{her}這一週」也由她自己寫。夜間整理每晚體檢記憶。體檢找到的只列進待確認，不會自動刪。")]));
 if(S.mem_events&&S.mem_events.length)t3.push(card("↩️ 最近的記憶變更","可以還原",h("div",{class:"scroll"},S.mem_events.map(e=>item(e.when,e.text,e.label,
  e.undo?btn("還原",ev=>act("memory_undo",e.id,ev.currentTarget,{ask:"確定還原這筆變更？"}),"ghost small"):null)))));
 out.push(card("💾 備份",null,[
  lights([["每天自動備份",S.backup?"最近一次 "+S.backup.at+"（"+(S.backup.count??"?")+" 條），保留 "+S.backup.kept+" 天份":"還沒有備份；每天凌晨 4 點後會自動做",S.backup?"ok":"warn"],S.mirror?["另一顆硬碟",S.mirror.on?(S.mirror.last?"最近一次 "+S.mirror.last:"開著，還沒複製過"):"關著",S.mirror.on?(S.mirror.last?"ok":"warn"):"off"]:null]),
  S.backup_age?hint(S.backup_age.alert?"⚠ "+S.backup_age.alert:"電腦現在壞掉的話，最多會丟掉最近 "+Math.ceil(Math.max(S.backup_age.memories_h,S.backup_age.snapshot_h))+" 小時的資料。"):null,
  btn("現在備份一次",e=>act("backup_now",1,e.currentTarget),"ghost wide"),
  S.mirror?more("mirdet","鏡像備份到另一顆硬碟（"+(S.mirror.on?"開著":"關著")+"）",[
   row("每天複製一份到另一顆硬碟",S.mirror.last?"最近一次 "+S.mirror.last:"還沒複製過",sw(S.mirror.on,"mirror_on")),
   addRow(inp("mir_path",S.mirror.path),save("mirror_path","mir_path"))]):null]));
 if(V)t3.push(card("🔍 進階",null,[
  more("meminv","已失效的舊版本（"+V.counts.invalid_db+"）",[V.invalid.length?V.invalid.map(x=>item(null,x.text,x.reason+"・"+(x.from||"?")+" ～ "+(x.until||"?"))):empty("沒有失效的記憶"),
   hint("改過或標失效的舊說法留在這裡，{her}只在你問「以前／之前」時才會參考。")]),
  more("meminj","上一輪實際送給模型的記憶"+(V.injected?"（"+V.injected.at+"，"+Number(V.injected.chars).toLocaleString()+" 字）":""),
   V.injected?V.injected.parts.map(([t,x])=>[lbl(t),h("pre",{style:"max-height:360px;overflow:auto;font-size:12px"},x)]):hint("重新啟動後還沒有一般對話，下一輪聊天後就看得到。"))]));
 const exp=expWrap("exp_mem","過期待確認、近期焦點、L2 核心、記憶零件、合併、月度章節、狀態槽、記憶變更與檢視",t3);if(exp)out.push(exp);
 return h("div",{class:"grid two"},out)}

/* ---------- 🖥 桌寵和電腦 ---------- */
const PET_HINTS=[["泡泡","桌寵就是{her}本人：桌面聊天和泡泡跟 Discord 記在同一段對話。泡泡什麼時候冒由她自己決定。勿擾、玩遊戲、你不在電腦前或正在打字時先收著，之後再補；關掉「主動冒泡泡」就不冒（關掉「她主動找你」要不要一起停，看下面那格）。桌寵程式自己的碎碎念和夢話關著，會說話的只有她。"],
 ["表情","一行一個「心情=動作名」，動作名要跟桌寵裡的一樣；空白或讀不到心情就只留待機。"],
 ["讀什麼","都只在這台電腦的記憶體裡判斷，不寫 log、不進記憶。"]];
function petOne([n,l,opts,v]){return opts.length==2&&opts[0][0]=="on"?row(l,null,sw(v=="on","pet_s_"+n,v=="on"?"off":"on")):[lbl(l),seg(opts,v,"pet_s_"+n)]}
function petList([n,l,v]){return [lbl(l),ta("pet_l_"+n,v,n=="mood_map"?6:3),save("pet_l_"+n,"pet_l_"+n,"儲存","ghost small wide")]}
function petGroup([t,opts,lists],i){const tip=(PET_HINTS.find(([k])=>t.includes(k))||[])[1];
 return card(t,null,[opts.map(petOne),lists.length?more("pet_l"+i,"清單（"+lists.length+"）",lists.map(petList)):null,hint(tip)])}
/* 顯卡開關（旗標檔存在＝在玩遊戲、讓出顯卡）；Discord #設定 控制台同一組按鈕 */
function gpuCard(){const G=S.gpu;if(!G)return null;
 return card("🎮 顯卡",G.label,[lbl("顯卡怎麼決定","我在玩遊戲＝她想說的話等你玩完再傳，也先不自己醒來、不滑社群、不自己附語音；平常＝都照常（自動讓路開著時，偵測到在玩才這樣）；強制可用＝就算偵測到在玩也照常"),
  seg(G.modes||[],G.mode,"gpu_mode"),hint(G.auto_text),hint("Discord #設定 的控制台也有同一組按鈕，bot 狀態欄會跟著顯示。"),
  ...(G.switches||[]).filter(([k])=>k=="gpu_auto").map(([k,l,on])=>row(l,"開了以後偵測到遊戲會自動讓出顯卡；預設關，由你自己決定。",sw(on,k))),
  more("gpuauto","⚙️ 自動讓路的細節（怎麼判斷、多久換回來）",[
   ...(G.switches||[]).filter(([k])=>k!="gpu_auto").map(([k,l,on])=>row(l,null,sw(on,k))),
   ...(G.numbers||[]).flatMap(([k,l,v,lo,hi])=>[lbl(l,lo+"～"+hi),addRow(inp("gpu_n_"+k,v),save(k,"gpu_n_"+k))]),
   ...(G.words||[]).flatMap(([k,l,v])=>[lbl(l),ta("gpu_w_"+k,v,2),addRow(save(k,"gpu_w_"+k),btn("預設",e=>act(k,"default",e.currentTarget,{ask:"改回預設？"}),"ghost"))]),
   hint("判斷只看數字：別的程式的顯卡占用和顯存、整張卡剩多少、前景是不是全螢幕、名單上的程式有沒有在跑。不讀視窗標題、不記程式名稱；切換紀錄只有 PID 和數字。")])])}
function drawPetPage(){const T=S.pet;if(!T)return h("div",{class:"grid two"},gpuCard(),h("div",{class:"card"},h("h2",null,"🐟 桌寵"),hint("讀不到桌寵的設定（背景工作沒開或壞了）。")));
 const H=T.health,M=(H&&H.manual)||{mode:"auto"},st={active:"在用電腦",nearby:"在旁邊（或不確定，安靜）",away:"不在電腦前"},
  why={fullscreen:"全螢幕",locked:"鎖定",asleep:"電腦睡過",idle:"沒動",manual:"你說的",dnd:"勿擾",phone:"剛用手機傳訊息",start:"剛開始",off:"結束用電腦"},
  man={auto:"自動判斷",here:"你說在用電腦",away:"你說離開一下",dnd:"勿擾"};
 const now=H?(H.reachable?"連上了":(T.running?"開著，還沒連上":(H.on?"沒開":"總開關關著")))+"・"+(st[H.state]||H.state)+(why[H.reason]?"（"+why[H.reason]+"）":""):"背景工作沒開";
 const out=[gpuCard(),card("🐟 桌寵",now,[addRow(btn("開桌寵",e=>act("pet_start",1,e.currentTarget),"ghost"),btn("關桌寵",e=>act("pet_stop",1,e.currentTarget,{ask:"把桌寵關掉？"}),"ghost")),
  nums([[T.bubbles+" 次","今天冒泡泡"],[T.spent.pet_chat.calls+" 次","今天桌面對話"]]),
  lbl("今天用的 tokens"),stats([["泡泡（"+T.spent.pet.calls+" 次呼叫）",T.spent.pet.tokens,tok(T.spent.pet.tokens)],["桌面對話",T.spent.pet_chat.tokens,tok(T.spent.pet_chat.tokens)]]),
  hint("判斷你在不在只用本機程式，不叫模型。"),
  ...(T.quota?[hint(T.quota.text)]:[]),
  lbl("你在不在","現在："+(H?(man[M.mode]||M.mode)+(M.minutes_left!=null?" 還剩 "+M.minutes_left+" 分":""):"—")+"；手動的優先，勿擾時間到自動恢復"),
  seg(T.manuals.slice(0,3),"","pet_manual"),h("div",{style:"height:6px"}),seg(T.manuals.slice(3),"","pet_manual")])],t3=[];
 const nonVoice=T.groups.map((g,i)=>[g,i]).filter(([g])=>!g[0].includes("語音"));
 const mainPet=nonVoice.filter(([g])=>g[0].includes("開關")||g[0].includes("泡泡"));
 const t2Idx=new Set((mainPet.length?mainPet:nonVoice.slice(0,2)).map(([,i])=>i));
 nonVoice.forEach(([g,i])=>{(t2Idx.has(i)?out:t3).push(petGroup(g,i))});
 t3.push(h("div",{class:"card span"},petHist()));
 t3.push(h("div",{class:"card span"},hint("形象「溟月」：原設計 bilibili @上善无形、女僕版 @ZipZipPipe；桌寵程式 dsh-pet（github.com/PC2005-cloud/dsh-pet）。授權 CC BY-NC-SA 4.0，只限非商用。")));
 const exp=expWrap("exp_pet","電腦偵測、名單與手感、表情、外觀與聊天紀錄",t3);if(exp)out.push(exp);
 return h("div",{class:"grid two"},out)}

/* 💬 桌寵聊天紀錄：打開才讀（/panel/api/pet_chats），不放進 state */
let PH=null,PHN=30,PHB=false,PHBUSY=false;
function phFill(box){if(!PH){box.replaceChildren(hint(PHBUSY?"讀取中…":"打開就會讀"));return}
 if(!PH.ok){box.replaceChildren(hint("現在讀不到，等一下再試"),btn("再試一次",()=>loadPH(),"ghost"));return}
 const one=x=>h("div",{class:"split"},
  h("div",{class:"hint"},tsf(x.at)+(x.auto?"・她自己冒的泡泡":"")),
  x.auto?null:h("div",null,h("b",null,"你："),x.said),h("div",null,h("b",null,"{her}："),x.reply||"（沒有回）"));
 box.replaceChildren(hint("從 Discord 和桌寵共用的那段對話挑出來的（最近 4000 則訊息裡）；按過「新對話」之後，這裡從新的那段開始列。"),
  h("div",{class:"row"},h("div",null,"也顯示她自己冒的泡泡"),h("button",{class:"sw"+(PHB?" on":""),type:"button","aria-pressed":String(PHB),onclick:()=>{PHB=!PHB;loadPH()}})),
  PH.items.length?PH.items.map(one):hint("還沒有桌寵的對話。"),
  addRow(PH.items.length>=PHN&&PHN<200?btn("再顯示 30 筆",()=>{PHN=Math.min(200,PHN+30);loadPH()},"ghost"):null,btn("重新整理",()=>loadPH(),"ghost")))}
async function loadPH(){if(PHBUSY)return;PHBUSY=true;const b0=document.getElementById("pethistbox");if(b0)phFill(b0);
 try{PH=await api("pet_chats",{n:PHN,bubbles:PHB})}catch(e){if(e===0)return;PH={ok:false,items:[],counts:{chats:0,bubbles:0}}}
 PHBUSY=false;const b=document.getElementById("pethistbox");if(b){phFill(b);const s=b.parentNode&&b.parentNode.querySelector("summary");if(s)s.textContent=phTitle()}}
const phTitle=()=>"💬 桌寵聊天紀錄"+(PH&&PH.ok?"（"+PH.counts.chats+" 句・泡泡 "+PH.counts.bubbles+"）":"");
function petHist(){const box=h("div",{id:"pethistbox"});phFill(box);const d=more("pet_hist",phTitle(),[box]);
 d.addEventListener("toggle",()=>{if(d.open&&!PH)loadPH()});if(OP.pet_hist&&!PH&&!PHBUSY&&!IXING)setTimeout(loadPH);return d}

/* ---------- 🔊 語音 ---------- */
function latencyHint(L,cut){const names=[["total","錄完到開口"],["asr","聽寫"],["brain","想回話"],["tts","合成聲音"]];
 const sec=v=>v==null?"—":(v/1000).toFixed(1)+" 秒",has=names.filter(([k])=>L&&L[k]&&L[k].n),n=Math.max(0,...has.map(([k])=>L[k].n));
 return has.length?[lbl("講話要等多久","最近 "+n+" 輪；條是比較慢的時候，也就是 P90"),stats(has.map(([k,label])=>[label,L[k].p90,"平常 "+sec(L[k].p50)+"・慢 "+sec(L[k].p90)])),
  cut?hint("開機以來有 "+cut+" 則太長只念前面"):null]:null}
function drawVoice(){const out=[card("🔊 語音回覆",null,[seg(VOICE,voiceNow(),"voice"),
  hint("沒關的話，你傳語音來她預設用語音回，其他時候要不要用由她自己決定。文字先回，語音跟著到。你傳的語音一律會轉成文字回答。")])],t3=[];
 const groups=(S.pet&&S.pet.groups)||[];groups.forEach((g,i)=>{if(g[0].includes("語音"))t3.push(petGroup(g,i))});
 const V=S.pet&&S.pet.voice;
 out.push(card("🎙 按鍵說話和看螢幕",V?(V.hotkey?"快捷鍵 "+V.hotkey+" 可以用":"快捷鍵還沒註冊"):"",V?[
  h("div",{class:"money"},
   h("div",{class:"n"},h("strong",null,V.today_tts+" 則"),h("span",{class:"hint"},"今天她說話")),
   h("div",{class:"n"},h("strong",null,V.today_asr+" 次"),h("span",{class:"hint"},"今天聽你說")),
   h("div",{class:"n"},h("strong",null,V.shots+" 次"),h("span",{class:"hint"},"今天截圖給她看"))),
  nums([["US$"+Number(V.today_usd||0).toFixed(2),"Fish 今天約"],["US$"+Number(V.month_usd||0).toFixed(2),"Fish 本月約"]]),V.month_text?hint(V.month_text):null,
  lights([["Fish 聲音和聽寫",V.key?(V.error?"最近一次："+V.error:"可以用"):"還沒有金鑰，暫時不能用",V.key?(V.error?"warn":"ok"):"bad"],["快捷鍵",V.hotkey?V.hotkey+" 可以用":"還沒註冊",V.hotkey?"ok":"off"]]),
  latencyHint(V.latency,V.cut),
  hint(V.hotkey?"按 "+V.hotkey+" 跟她說話，她會順便看一下螢幕。":"快捷鍵還沒註冊：桌寵沒開、語音總開關關著，或被別的程式占用。快捷鍵可以在「語音＋看螢幕」改。"),
  note("voice_price","價格和讀字範圍","價格：s2.1-pro 每百萬位元組 US$15、聽寫每小時 US$0.36；截圖送模型一次約多一張圖的 token（兩個螢幕＝兩張）。平常定時讀字遇到隱私名單、無痕視窗、全螢幕遊戲就跳過，讀到的字只留在記憶體。")]
  :hint("讀不到語音用量（桌寵背景工作沒開）。"),"span"));
 const exp=expWrap("exp_voice","快捷鍵、聲音模型、聽寫與定時看螢幕細節",t3);if(exp)out.push(exp);
 return h("div",{class:"grid two"},out)}

/* ---------- ⏰ 提醒和通知 ---------- */
function drawRemind(){const m=S.morning;
 const notifyCard=card("🔔 她會主動通知你",null,[S.notify.map(n=>row(n.key,null,sw(n.on,"notify",{key:n.key,on:!n.on}))),
  hint("送到哪邊在「💬 Discord」的「主動訊息和通知送哪邊」選。")]);
 const out=[
  card("⏰ 提醒",S.reminders.length+" 個",[S.reminders.length?S.reminders.map(r=>item(r.when,r.text,null,btn("取消",e=>act("remind_del",r.id,e.currentTarget),"del small"))):empty("目前沒有提醒"),
   addRow(inp("remind","","例：明天早上 8 點繳電話費"),save("remind_add","remind","新增"))]),
  card("☀️ 每日早報",m.enabled?"每天 "+m.at:"關閉",[
   row("每天送早報","天氣＋你關注的股票和匯率",sw(m.enabled,"morning",m.enabled?"off":"on "+m.at)),
   row("時間",null,h("input",{type:"time",id:"mtime",value:m.at,onchange:e=>act("morning","time "+e.target.value,e.target)})),
   row("天氣城市",null,selAct(S.cities.concat(S.cities.includes(m.city)?[]:[m.city]).map(c=>[c,c]),m.city,"morning_city","mcity")),
   lbl("關注","股票代號或貨幣，空白分開"),addRow(inp("mwatch",m.watch,"2330 NVDA 美元"),save("morning_watch","mwatch")),
   btn("先看今天的",e=>act("morning_now",1,e.currentTarget),"ghost wide"),MP?h("pre",null,MP):null]),
  card("📈 到價通知",S.alerts.length+" 個",[S.alerts.length?S.alerts.map(a=>item(null,a.text,null,btn("取消",e=>act("alert_del",a.id,e.currentTarget),"del small"))):empty("目前沒有到價通知"),
   addRow(inp("alert","","例：台積電 2400、日圓低於 0.2"),save("alert_add","alert","新增"))])];
 const exp=expWrap("exp_remind","主動通知類別開關",[notifyCard]);if(exp)out.push(exp);
 return h("div",{class:"grid two"},out)}

/* 💰 本月花費：每個帳戶已用／上限／%、用途拆分、評測另列、未分類、價目表、上限、80% 提醒、100% 時「這個月先放行」 */
function drawSpend(P){const f=n=>"US$"+Number(n).toFixed(2);
 return card("💰 本月花費",P.month+(P.stopped?"・⚠ 到上限，先停了":""),[
  P.stopped?[hint("已擋下："+P.stopped_work.join("、")+"（不換便宜模型）；聊天和主動訊息也先停。"),
   addRow(btn("這個月先放行",e=>act("spend_release","all",e.currentTarget,{ask:"這個月先放行？聊天和背景工作會恢復，花費可能超過上限（下個月自動回到上限）。"}),"small"))]:null,
  P.accounts.map(a=>[stat(a.label,f(a.usd)+"／"+(a.cap?f(a.cap):"不設")+"（"+a.pct+"%）",a.pct,a.calls+" 次"+(a.long_calls?"・長輸入 "+a.long_calls+" 次":"")+(a.eval_calls?"・評測另計 "+f(a.eval_usd)+"（"+a.eval_calls+" 次，不算上限）":"")
    +(a.released?"・這個月已放行":a.stopped?"・⚠ 到上限，先停了":a.warned?"・⚠ 已提醒過":"")),
   a.purposes.length?more("sp_p_"+a.key,a.label+" 用途（"+a.purposes.length+" 項）",stats(a.purposes.map(([l,c,u])=>[l,u,f(u)+"・"+c+" 次"]))):null,
   a.caps.map(([k,l,lo,hi,v])=>[lbl(l+(k=="cap_"+a.cap_key&&a.caps.length>1?"・現在看這個":""),lo+"～"+hi+"，0＝不設"),addRow(inp("sp_"+k,String(v)),save("spend_"+k,"sp_"+k))])]),
  P.other.length?more("sp_other","未分類（不算上限，"+P.other.length+" 個模型）",P.other.map(([m,c,t])=>item(null,m,c+" 次・"+tok(t)+" tokens",
   btn("算 Claude",e=>act("spend_model",{model:m,account:"claude"},e.currentTarget),"small ghost"),
   btn("算 DeepSeek",e=>act("spend_model",{model:m,account:"deepseek"},e.currentTarget),"small ghost")))):null,
  P.skips.length?[lbl("這個月被上限擋下"),tags(P.skips.map(([l,n])=>l+" "+n+" 次"))]:null,
  row(P.warn_label,"每個帳戶每個月只發一次",sw(P.warn,"spend_warn",!P.warn)),
  more("sp_prices","價目表（美元／每百萬 tokens）",[hint("格式："+P.price_labels.join("、")+"，空白隔開。單次輸入（含快取）超過門檻，整次呼叫乘上倍率。改完馬上重算。"),
   ...P.prices.map(([k,n,...v],i)=>[lbl(n),addRow(inp("sp_pr_"+i,v.join(" ")),save("spend_price_"+k,"sp_pr_"+i),
    btn("預設",e=>act("spend_price_"+k,"default",e.currentTarget,{ask:"改回預設價錢？"}),"small ghost"))])]),
  note("sp_note","上限怎麼算","評測照記、不算上限。快到上限時提醒一次；到上限就先不做：聊天、主動訊息和背景工作都停，她會跟你說到上限了；按「這個月先放行」或調高上限就繼續，換月自動恢復。")])}
/* 心跳現況（模式；不是心跳要寫清楚、今天各通道送了幾則、下一輪大約幾點、最近幾輪） */
function drawHeart(H){const cut=x=>x.length>60?x.slice(0,60)+"…":x;
 return [lbl("💬 主動找你（心跳）","和「📨 她主動找你」那張卡是同一個設定"),seg(H.hb_modes,H.hb_mode,"reachout"),
  H.hb_notice?h("p",{class:"hint warn-text"},"⚠ "+H.hb_notice):null,
  H.hb_on?nums([[H.hb_today.discord+" 則","今天送 Discord"],[(H.hb_today.app||0)+" 則","今天送 App"]]):null,
  H.hb_on?hint("下一輪："+H.hb_next):null,
  lbl("今天各輪的結果"),Object.values(H.hb_rounds).some(n=>n)?stats(Object.entries(H.hb_rounds).filter(([,n])=>n).map(([k,n])=>[k,n,n+" 輪"])):empty("今天還沒有"),
  H.hb_log.length?more("ol_hb_log","最近幾輪（"+H.hb_log.length+"）："+H.hb_log[0].at+" "+H.hb_log[0].outcome+(H.hb_log[0].reason?"・"+H.hb_log[0].reason:""),
   H.hb_log.map(r=>item(r.outcome+(r.channels?"（"+r.channels+"）":""),r.text?"「"+cut(r.text)+"」":(r.reason||""),r.at+(r.text&&r.reason?"・"+r.reason:"")))):hint("心跳還沒跑過。")]}
/* 🌱 她自己的生活：每天額度、最低目標、來源、時間、篇數、模型、日常頻道、今天的筆記和興趣 */
function drawOwnlife(L){const t=L.today,f=n=>"US$"+Number(n).toFixed(3);
 return card("🌱 她自己的生活","今天 "+f(t.total)+"／US$"+t.cap,[
  L.enabled?null:hint("⚠ 這個功能還沒開，或開了還沒重啟。"),
  t.slow!=null?hint("這個月照目前花法大約 US$"+t.slow+"，她的生活額度先降到 US$"+t.cap+"；推估掉回來就自動恢復。"):null,
  stat("今天已用",f(t.total)+"／US$"+t.cap,t.cap?t.total/t.cap*100:0),stat("離最低目標",f(t.total)+"／US$"+t.min,t.min?t.total/t.min*100:100),
  lbl("今天花在哪"),stats([["醒著的時候（滑、讀、記）",t.read,f(t.read)],["日常貼文",t.post,f(t.post)]]),
  hint("用完只提醒她、不會擋；設成 0 她自己就先不醒。每月上限到了才真的停。"),
  t.post_status?hint("日常貼文："+t.post_status):null,
  t.post_text?h("pre",null,t.post_text):null,
  L.heartbeat?drawHeart(L.heartbeat):null,
  L.social?lights([["登入滑 IG／Threads",L.social.label+(L.social.reason?"（"+L.social.reason+"）":"")+(L.social.at?"・"+L.social.at:""),L.social.need_owner?"warn":L.social.state=="ok"?"ok":"off"]]):null,
  L.social&&(L.social.mine||[]).length?more("ol_scroll","她自己滑的（最近 7 天）",L.social.mine.map(x=>item(x))):null,
  L.social&&L.social.own&&L.social.own.who.length?hint(L.social.own.who.join("；")+(L.social.own.mail?"。"+L.social.own.mail:"")):null,
  L.social&&L.social.own&&L.social.own.fans.length?more("ol_fans","追蹤她的人，哪個是你？（"+L.social.own.fans.length+"）",L.social.own.fans.map(p=>item("@"+p.name,"按了她才會把這個帳號當成你",null,btn("這是我",e=>act("social_that_is_me",p.id,e.currentTarget))))):null,
  L.social&&L.social.own&&L.social.own.changes.length?more("ol_profile","她改過的自介和大頭貼（"+L.social.own.changes.length+"）",L.social.own.changes.map(c=>item(c.at,c.text,c.note||null,c.back?btn("改回舊的",e=>act("social_profile_back",c.id,e.currentTarget,{ask:"把她的 IG 改回這一筆之前的樣子？"})):null))):null,
  L.social&&L.social.runs.length?more("ol_social","最近幾次滑（"+L.social.runs.length+"）",L.social.runs.map(r=>item(r.state,"IG "+r.ig+"、Threads "+r.threads+"、筆記 "+r.notes+(r.blocked?"、攔下 "+r.blocked+" 個請求":""),r.at+(r.reason?"・"+r.reason:"")))):null,
  L.switches.map(([k,l,on,hn])=>row(l,hn,sw(on,"ownlife_"+k,on?"off":"on"))),
  more("ol_more","額度、最低目標、模型（"+L.choices.length+" 項）",L.choices.map(([k,l,v,opts,hn])=>[lbl(l,hn),seg(opts,v,"ownlife_"+k)])),
  L.texts.map(([k,l,v,hn])=>[lbl(l,hn),addRow(inp("ol_"+k,v),save("ownlife_"+k,"ol_"+k))]),
  more("ol_decisions","今天自己做的決定（"+(L.decisions||[]).length+"）",(L.decisions||[]).length?L.decisions.map(d=>item(d.hhmm+(d.stage=="after_read"?"・讀後":""),d.label+(d.topic?"（"+d.topic+"）":""),d.reason||null)):[empty("今天還沒有新的自主決定")]),
  more("ol_mind","心裡掛著的事（"+(L.mind||[]).length+"）",(L.mind||[]).length?L.mind.map(m=>item(m.kind+"・"+m.state,m.what,[m.domain,m.why].filter(Boolean).join("｜")||null)):[empty("目前沒有掛在心上的事")]),
  L.notes.length?more("ol_notes","今天的筆記（"+L.notes.length+"）",L.notes.map(n=>item(n.source+(n.liked?" ♥":""),n.note,"#"+n.id+"〈"+n.title+"〉・"+n.topic))):hint("今天還沒有筆記。"),
  L.interests.length?more("ol_int","她看得比較多的主題（"+L.interests.length+"）",stats(L.interests.map(i=>[i.topic,i.score,Number(i.score).toFixed(1)]))):null,
  L.past.length?[lbl("以前看過、這陣子沒再看的"),tags(L.past.map(i=>i.topic))]:null,
  t.log.length?more("ol_log","今天的紀錄（"+t.log.length+"）",h("ul",{class:"tl"},t.log.map(x=>h("li",null,h("span",null,x))))):null])}
/* ---------- ⚙️ 系統和花費 ---------- */
function drawSys(){const T=ST||{},sp=T.spend||{},out=[],t3=[];
 const t=sp.today,m=sp.month;
 out.push(card("💰 花費和額度",null,[
  nums([[t?(money(t)||tok(t.tokens)):"讀不到",t&&money(t)?"今天・"+tok(t.tokens)+" tokens":"今天的 tokens"],[m?(money(m)||tok(m.tokens)):"讀不到",m&&money(m)?"近 30 天・"+tok(m.tokens)+" tokens":"近 30 天的 tokens"],[sp.balance||"讀不到","DeepSeek 餘額（10 分鐘查一次）"]]),
  t&&t.unpriced_tokens&&money(t)?hint("另有 "+tok(t.unpriced_tokens)+" tokens 沒算進金額：不知道算 Claude 還是 DeepSeek，到「💰 本月花費」的「未分類」選"):null,
  (sp.bars||[]).length?[lbl("今天的 tokens 用在哪"),h("div",{class:"bars"},sp.bars.map(([l,p])=>h("div",{class:"bar"},l,h("div",{class:"meter","aria-hidden":"true"},h("i",{style:"width:"+pctOf(p)+"%"})),p+"%")))]:null,
  S.usage?[["今天",S.usage.today],["近 7 天",S.usage.week]].map(([l,u])=>stat(l+"的快取命中",u.hit_rate==null?"—":Math.round(u.hit_rate*100)+"%",(u.hit_rate||0)*100,"叫了模型 "+u.turns+" 次，輸入 "+tok(u.prompt)+" tokens，輸出 "+tok(u.completion))):null,
  S.usage&&S.usage.rows&&S.usage.rows.length?more("sys_rows","今天花在哪（"+S.usage.rows.length+" 項）",S.usage.rows.map(([l,c,tk,p])=>stat(l,p+"%",p,c+" 次・"+tok(tk)+" tokens"))):null]));
 if(S.spend)out.push(drawSpend(S.spend));
 if(S.ownlife)out.push(drawOwnlife(S.ownlife));
 if(S.discord)out.push(drawDiscord(S.discord,S.discord_routes));
 t3.push(card("💱 美元換台幣","花費畫面用",[lbl("匯率","1 美元＝幾元台幣；0＝只顯示美元。每個模型的價錢在「💰 本月花費」的「價目表」改"),addRow(inp("cost_rate_in",sp.rate==null?"":String(sp.rate),"例：32.5"),save("cost_rate","cost_rate_in"))]));
 t3.push(card("🛠 各部分詳細",T.checked?T.checked+" 檢查":null,[lights([...(T.lights||[]).map(L=>[L.name,L.text,L.level]),S.dsh?["工作引擎",S.dsh.online?"在線":"沒在線",S.dsh.online?"ok":"bad"]:null]),
  T.watchdog?more("sys_wd","看門狗最後回報 "+T.watchdog.at,tags(Object.entries(T.watchdog.fields).map(([k,v])=>k+"="+v))):hint("這一版不會自己重開；壞了先「關掉夥伴」再「打開夥伴」"),
  S.pet&&S.pet.health&&S.pet.health.version?hint("桌寵版本："+S.pet.health.version):null,
  S.nightly&&S.nightly.guard&&Object.keys(S.nightly.guard).length?[lbl("上次夜間整理前 24 小時，安全檢查記下幾次","有些是真的擋下，有些只是記下來給人抽查；規則的說明在 stack/GUARDS.md"),stats(Object.entries(S.nightly.guard).map(([k,v])=>[k,v,v+" 次"]))]:null,
  (T.jobs||[]).length?hint("正在做："+T.jobs.join("、")):hint("現在沒有在跑的工作"),
  hint((T.key_days!=null?"這個設定連結還能用 "+T.key_days+" 天（到期後在 Discord 按「⚙️ 設定頁」就會拿到新的）":"設定連結期限讀不到")+(T.remote?"・你現在從外面連進來":"・你現在在這台電腦上")),
  btn("重新檢查",async e=>{const b=e.currentTarget;b.disabled=true;try{ST=await api("status");draw()}catch(x){}b.disabled=false},"ghost wide")]));
 if(S.lookup)t3.push(drawLookup(S.lookup));
 if(S.evals)t3.push(drawEvals(S.evals));
 const exp=expWrap("exp_sys","模型價目表、各部分詳細、查資料設定",t3);if(exp)out.push(exp);
 return h("div",{class:"grid two"},out)}
function drawDiscordRoutes(R){if(!R)return [];
 const keep=k=>row(R.labels[k],null,selAct(R.choices[k].map(c=>[c,c]),R[k],k,k));
 return [lbl("#{her}（聊天）","頻道 ID，留空＝清掉"),addRow(inp("dc_chat",R.chat,"頻道 ID",30),save("discord_route_chat","dc_chat")),
  lbl("#設定（設定卡、狀態、通知）","頻道 ID，留空＝清掉"),addRow(inp("dc_settings",R.settings,"頻道 ID",30),save("discord_route_settings","dc_settings")),
  ...(R.labels.notify_channel?[keep("notify_channel"),hint("提醒、早報、主動找你送 #{her}；花費、健康、備份、週報這些系統通知送 #設定。暫時送不出去（還沒配對、頻道沒登記、連不上）會先存著再補送。「App」先送手機，沒收到才由 Discord 補送；「Discord＋App」兩邊都有。手機 App 沒打開或斷線時都走 Discord。手機 App 的開關和補送等幾分鐘在「多常找你、怎麼送」。")]:[]),
  ...(R.labels.discord_panel_idle?[keep("discord_panel_idle"),hint("手機按「⚙️ 設定頁」才會開一條臨時的對外連線，這麼久沒人用就自己關，連結跟著失效；在這台電腦上開設定頁不受影響。")]:[]),
  keep("discord_short_minutes"),keep("discord_notice_days"),
  ...(R.labels.discord_pace?[more("dc_pace","聊天分段慢慢送（6 項）",[keep("discord_pace"),keep("discord_pace_ms"),keep("discord_pace_min"),keep("discord_pace_max"),keep("discord_pace_total"),keep("discord_pace_jitter"),
   hint("聊天回覆分成幾則時，第一則馬上送，之後每則先顯示「輸入中…」再送；你又傳訊息就把剩下的直接送完。")])]:[]),
  ...(R.labels.discord_typing_every?[more("dc_typing","想的時候顯示「輸入中…」（2 項）",[keep("discord_typing_every"),keep("discord_typing_max"),
   hint("她在想的時候，Discord 會一直顯示「輸入中…」，答案送出、出錯或到上限就停。")])]:[]),
  ...(R.labels.discord_rp_timing?[more("dc_rp","擬人節奏、被打斷、原生語音（"+(R.labels.discord_react?11:10)+" 項）",[keep("discord_rp_timing"),keep("discord_rp_profile"),keep("discord_rp_max"),keep("discord_rp_parts"),keep("discord_rp_read_max"),keep("discord_rp_cps"),keep("discord_rp_typing_pause"),
   hint("擬人節奏、被打斷時留到下一輪、不留「輸入中」、原生語音預設都開。擬人節奏：等你講完再回，看到你在打字就先等；聊得熱回快一點，模型想很久就不再多等。"),
   keep("discord_rp_carry"),keep("discord_rp_typing_clean"),keep("discord_rp_voice"),
   hint("被打斷：分段送到一半你又傳，剩下的不一次送完，下一輪讓她自然帶上或放掉。原生語音要 bot 有「傳送語音訊息」權限，送不出去就照舊附 m4a。"),
   ...(R.labels.discord_react?[keep("discord_react")]:[])])]:[]),
  addRow(btn(R.pair_open?"重新送出配對卡":"配對 Discord",e=>act("discord_pair",1,e.currentTarget),"",{disabled:!R.can_pair}),
   btn("取消登記 Discord",e=>act("discord_unregister",1,e.currentTarget,{ask:"取消登記 Discord？之後要重新配對才能用。"}),"del",{disabled:!R.registered})),
  hint(R.registered?"已有主人，配對按鈕先關著。":R.settings?"按「配對 Discord」後，到 #設定 按「確認配對」（5 分鐘內有效）。":"先填 #設定 的頻道 ID，才能配對。")]}
function drawDiscord(D,R){
 return card("💬 Discord",D.on?D.state_label:"關閉",[
  row("收 Discord 的訊息",D.locked?"環境變數 DISCORD_ENABLED="+D.env+" 鎖住了，這裡改不動":"切換後當場生效，不用重啟",
   D.locked?h("span",null,D.on?"開":"關"):sw(D.saved,"discord_enabled")),
  lights([["登記",D.registered?"已登記":"還沒登記：按下面的「配對 Discord」，或在 #設定 貼上 /pair 那行",D.registered?"ok":"warn"],["連線",D.connected?"已連線":D.state_label,D.connected?"ok":D.on?"bad":"off"]]),
  ...drawDiscordRoutes(R),
  hint("Discord 標了年齡限制的頻道，她一律不收。")])}
function drawLookup(L){const days=list=>list.map(d=>[d,d+" 天"]),bad=Object.entries(L.trouble||{}),D=S.deepcfg;
 return card("🔎 查資料",bad.length?"⚠ 有官方資料源讀不到":null,[
  row("證據不夠或太舊就再查一次","換關鍵字（限近一個月、政府網站）再查一輪；會慢幾秒",sw(L.requery,"lookup_requery")),
  row("問台灣的事，丟掉只講別國的結果","例：問台灣失業率時，不拿中國的文章當證據",sw(L.anchor,"lookup_anchor")),
  more("lk_more","細部",[row("深度研究","平常問她就會自己查，用不到這個；很耗 token，平常關著",sw(S.deep,"deep")),
   row("時事多舊算過時",null,selAct(days(L.news_choices),L.news_days,"lookup_news_days","lookup_news_days")),
   row("月度統計多舊算過時",null,selAct(days(L.stat_choices),L.stat_days,"lookup_stat_days","lookup_stat_days")),
   D?[row("成稿再核對數字和否定詞","找不到出處的數字標「估計」，跟來源相反的句子拿掉",sw(D.recheck!==false,"deepcfg_recheck")),
    row("研究員每題最多",null,selAct(D.seconds_choices.map(d=>[d,d+" 秒"]),D.seconds,"deepcfg_seconds","deepcfg_seconds")),
     row("研究員每題最多用幾次工具",null,selAct(D.tools_choices.map(d=>[d,d+" 次"]),D.tools,"deepcfg_tools","deepcfg_tools")),
     row("引文通過不到多少算查證不足",null,selAct(D.ratio_choices.map(d=>[d,d+"%"]),D.ratio,"deepcfg_ratio","deepcfg_ratio"))]:null]),
  bad.length?lights(bad.map(([k,t])=>[({stat:"主計總處",quake:"氣象署地震"}[k]||k),"最近讀不到（"+t+"）","warn"])):null,
  hint("物價、失業率、薪資直接查主計總處；地震查氣象署；上市公司月營收查證交所；高鐵票價用交通部 TDX。")])}
/* 一次評測：比例畫條，個數用標籤，壞掉或退步用 ⚠ 句子；沒量到的不畫 */
function evalView(x){const a=x.search||{},p=x.persona||{},l=x.longmem,d=x.drift,has=v=>v!=null&&!isNaN(v),r=(n,v,sub)=>has(v)?stat(n,Math.round(v*100)+"%",v*100,sub):null,
  err=(n,e)=>h("p",{class:"hint warn-text"},"⚠ "+n+"："+e);
 return h("div",{class:"split"},h("b",null,x.at),hint(x.model),
  a.error?err("搜尋",a.error):[r("搜尋：搜得到",a.found),r("搜尋：講得對",a.right)],
  p.error?err("個性",p.error):[has(p.avg_in_character)?stat("個性像她",p.avg_in_character+"／5",p.avg_in_character*20):null,has(p.avg_taiwan_casual)?stat("台灣口語",p.avg_taiwan_casual+"／5",p.avg_taiwan_casual*20):null],
  l?(l.error?err("記憶",l.error):[r("記憶：答對",l.overall),r("記憶：找得到",l.retrieval_recall)]):null,
  d?(d.error?err("漂移",d.error):[r("漂移：還記得基本的事",d.anchor_recall,has(d.anchor_recall_base)?"基準 "+Math.round(d.anchor_recall_base*100)+"%":null)]):null,
  tags([has(a.unsupported_numbers)?"無來源數字 "+a.unsupported_numbers:null,has(p.avg_in_character)?null:p.error||!x.persona?null:"個性規則問題 "+(p.rule_problems??0)+" 個",has(p.fabrication)?"個性編造 "+p.fabrication:null,
   l&&has(l.fabrication)?"記憶編造 "+l.fabrication:null,d&&d.baseline_created?"已凍結基準":null,d&&has(d.drift_excess)?"漂移距離 "+d.drift_excess:null,d&&has(d.default_pull)?"往助理 "+d.default_pull:null]),
  l&&l.isolation_ok===false?err("記憶","沙盒沒有隔開"):null,(x.problems||[]).length?h("p",{class:"hint warn-text"},"⚠ "+x.problems.join("；")):null)}
function drawEvals(E){const model=(S.models.find(m=>m[0]==E.model)||[0,E.model])[1];
 return card("🧪 品質評測",(E.auto?"每"+E.days[E.day]:"關閉")+(E.running?"・執行中":""),[
  row("每週自動跑","搜尋查證、{her}個性、長期記憶、人格漂移；掉分就通知你",sw(E.auto,"eval_auto")),
  row("星期幾（凌晨 3 點後）",null,selAct(E.days.map((d,i)=>[i,d]),E.day,"eval_day","eval_day")),
  lbl("要測的模型"),hint(model+"（跟著她現在用的大腦，換大腦就跟著換）"),
  row("人格漂移量測","固定問題跟凍結的基準比，看{her}有沒有越來越像一般 AI 助理；超過門檻就通知你",sw(E.drift,"eval_drift")),
  E.drift?more("ev_drift","人格漂移的門檻和基準",[...(E.drift_choices||[]).map(([k,l,c])=>row(l,null,selAct(c.map(v=>[v,String(v)]),E[k],"eval_"+k,"eval_"+k))),
   row("下次重設基準","改過人設、確定新版是對的才開；跑完自動關",sw(E.drift_rebase,"eval_drift_rebase"))]):null,
  btn(E.running?"評測執行中…":"現在跑一次（約 30～45 分鐘）",e=>act("eval_now",1,e.currentTarget),"ghost wide",{disabled:!!E.running}),
  more("ev_hist","最近的結果（"+E.history.length+"）",E.history.length?E.history.map(evalView):empty("還沒有評測紀錄"))])}

/* ---------- 開始 ---------- */
document.addEventListener("submit",e=>e.preventDefault());
{const b=$("#sbtn"),box=$("#sbox"),q=$("#sq");  /* 頁首搜尋：🔍 打開／關上，打字就搜，Esc 關 */
 if(b&&box&&q){b.addEventListener("click",()=>{if(box.hidden){box.hidden=false;b.setAttribute("aria-expanded","true");q.focus()}else{closeSearch();if(S)draw()}});
  q.addEventListener("input",e=>{SQ=e.target.value;if(S)draw();window.scrollTo(0,0)});
  q.addEventListener("keydown",e=>{if(e.key=="Escape"){closeSearch();if(S)draw()}})}}
api("state").then(r=>{S=r;ST=r.status||null;draw();schedule()}).catch(e=>{if(e)$("#app").replaceChildren(h("div",{class:"card"},h("p",{class:"hint"},"讀不到設定，稍後再試。")))});
</script></body></html>""")

if her_name.OPEN:  # 可以選稱呼時：名字那張卡前面多一張「怎麼稱呼」；今天主動找你的多一格聊天頁
    _APP = '[(H.hb_today.app||0)+" 則","今天送 App"]'
    assert PAGE.count(_APP) == 1
    PAGE = PAGE.replace(_APP, _APP + ',...(H.hb_today.web?[[H.hb_today.web+" 則","今天送聊天頁"]]:[])')
    _CARD = ' if(N)out.push(card("🏷 "+N.label'
    if PAGE.count(_CARD) != 1:
        raise RuntimeError("line_control_page: the name card moved, the word card has no place")
    PAGE = PAGE.replace(_CARD, ' if(S.herword)out.push(card("💬 "+S.herword.label,S.herword.now,[hint(S.herword.hint),'
                               'seg(S.herword.words.map(w=>[w,w]),S.herword.value,"her_word"),S.herword.waiting?'
                               'hint("已經選了「"+S.herword.value+"」，重開"+S.herword.now+"的服務後才會換。"):null]));\n' + _CARD)

# 設定說明表（settings_doc_rows.py）：只幫控制項補 title 提示，不改版面。
PAGE = PAGE.replace("/*SETTINGS_DOC*/", settings_doc.page_js(), 1)
# 第一層情境卡的資料（只有控制頁用）
PAGE = PAGE.replace("/*L1_META*/", panel_presets.page_js(), 1)
# 主題 CSS
PAGE = panel_theme.embed(PAGE)

# 她的小日記的網頁連結（/panel/diary#k=…）：只是殼，內容帶 key 打 /panel/api/diary（只讀）。
# 她寫的字一律用 textContent 放，不當 HTML。
DIARY_PAGE = page(r"""<!doctype html>
<html lang="zh-Hant-TW"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>{her}的小日記</title><style>/*DIARY_THEME*/
.days{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}.text{white-space:pre-wrap;line-height:1.7;margin:12px 0}
</style></head><body><main><div class="card"><h2>📔 {her}的小日記</h2>
<p class="hint">她自己寫的，長短、格式都是她決定；每一版都留著。只能看，不能改。</p>
<div class="days" id="days"></div><div class="text" id="text"></div><p class="hint" id="meta"></p>
<div class="days" id="vers"></div></div></main>
<script>
const key=new URLSearchParams(location.hash.slice(1)).get("k")||"";
function el(tag,cls,text,fn){const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;
 if(fn){e.type="button";e.addEventListener("click",fn)}return e}
async function load(day,version){
 const r=await fetch("/panel/api/diary",{method:"POST",cache:"no-store",
  headers:{"X-Panel-Key":key,"Content-Type":"application/json"},body:JSON.stringify({day:day||"",version:version||null})});
 if(r.status==403){document.getElementById("text").textContent="連結失效，請到 Discord #設定 按「⚙️ 設定頁」重新打開。";return}
 const D=await r.json(),E=D.entry,V=D.versions||[];
 document.getElementById("days").replaceChildren(...D.days.map(d=>el("button","btn ghost",d.day+(d.day==D.day?" ●":""),()=>load(d.day))));
 document.getElementById("text").textContent=E?(E.text||"（這一版是空的）"):(D.days.length?"這一天沒有日記。":"她還沒寫過日記。");
 document.getElementById("meta").textContent=E?new Date(E.at*1000).toLocaleString("zh-TW",{hour12:false})+"・第 "+(V.findIndex(v=>v.id==E.id)+1)+"／"+V.length+" 版":"";
 document.getElementById("vers").replaceChildren(...(V.length>1?V.map((v,i)=>el("button","btn ghost","第 "+(i+1)+" 版",()=>load(D.day,v.id))):[]))}
load().catch(()=>{document.getElementById("text").textContent="讀不到，稍後再試。"});
</script></body></html>""")
DIARY_PAGE = panel_theme.embed(DIARY_PAGE.replace("/*DIARY_THEME*/", panel_theme.MARK, 1))  # 原始檔只能有一個佔位（test_uifix_contrast）
