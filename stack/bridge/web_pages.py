"""第一次設定頁和電腦聊天頁的畫面。動作在 first_setup.py、web_chat.py。

- 樣子和設定頁同一份主題（panel_theme、DESIGN.md）。全部用 createElement＋textContent 組，她的話和他的話都不會被當成網頁程式。
- 鑰匙放在網址 # 後面（不會送進伺服器紀錄），用 X-Panel-Key 標頭帶，和 /panel 同一把。
- CSP 只准這一頁自己的程式和樣式（照 app_gateway._page），不從外部網址載入任何東西。
- 聊天頁的圖和語音用鑰匙拿回來才顯示（blob:）；其他檔案只能存下來，不在瀏覽器裡打開。
"""
import base64
import hashlib
import re

import panel_theme
from her_name import page

SHARED = r"""
"use strict";
const key=new URLSearchParams(location.hash.slice(1)).get("k")||"",$=s=>document.querySelector(s);
function h(tag,props,...kids){const el=document.createElement(tag);
 for(const [k,v] of Object.entries(props||{})){if(v==null||v===false)continue;
  if(k=="class")el.className=v;else if(k.startsWith("on"))el.addEventListener(k.slice(2),v);
  else if(k=="value"||k=="disabled"||k=="hidden"||k=="checked")el[k]=v;else el.setAttribute(k,v===true?"":String(v))}
 for(const c of kids.flat(Infinity))if(c!=null&&c!==false&&c!=="")el.append(c instanceof Node?c:String(c));
 return el}
const LOST="這個網址不能用了（鑰匙 30 天會換新）。到安裝的資料夾按兩下「打開夥伴」。";
async function call(path,body){
 const r=await fetch(path,{method:"POST",cache:"no-store",headers:{"X-Panel-Key":key,"Content-Type":"application/json"},body:JSON.stringify(body||{})});
 let data={};try{data=await r.json()}catch(e){}
 return {ok:r.ok,status:r.status,...data}}
function toast(t){const e=$("#toast");e.textContent=t;e.classList.add("show");clearTimeout(toast.t);toast.t=setTimeout(()=>e.classList.remove("show"),4000)}
function code(text){return h("div",{class:"code"},h("code",null,text),h("button",{type:"button",class:"btn ghost",
 onclick:e=>navigator.clipboard.writeText(text).then(()=>{e.target.textContent="複製好了"},()=>toast("複製不了，請自己選起來複製"))},"複製"))}
"""

HEAD = r"""<!doctype html>
<html lang="zh-Hant-TW"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><meta name="referrer" content="no-referrer"><meta name="robots" content="noindex">
<title>@TITLE@</title><style>/*THEME_CSS*/
main{max-width:720px;margin:0 auto;padding:16px 16px 48px}
h1{font-size:var(--fs-title);margin:8px 0}
.card{background:var(--surface);border:1px solid var(--line);border-radius:var(--r-lg);padding:16px;margin:12px 0}
.card h2{font-size:var(--fs-card-title);margin:0 0 8px}
.card p{margin:6px 0}
input[type=text],textarea{width:100%;padding:8px 10px;min-height:var(--hit);border-radius:var(--r-md);border:1px solid var(--line-strong);background:var(--bg);color:var(--ink);font:inherit}
textarea{resize:vertical;line-height:1.6;field-sizing:content}
.btn{border:0;background:var(--brand);color:var(--on-brand);border-radius:var(--r-md);padding:8px 14px;min-height:var(--hit);font:inherit;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center}
.btn.ghost{background:var(--surface-2);color:var(--ink)}
.btn:disabled{opacity:.5;cursor:default}
.code{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:8px 0}
.code code{flex:1 1 260px;background:var(--surface-2);border-radius:var(--r-sm);padding:8px 10px;overflow-wrap:anywhere;user-select:all}
.warn{color:var(--warn-text)}
@CSS@
</style></head>"""

FIRST = HEAD.replace("@TITLE@", "{her}：第一次設定").replace("@CSS@", r"""
.picks{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:8px;margin:8px 0}
.pick{border:2px solid var(--line);background:var(--surface);color:var(--ink);border-radius:var(--r-md);padding:10px;min-height:var(--hit);font:inherit;text-align:left;cursor:pointer}
.pick[aria-pressed=true]{border-color:var(--brand);background:var(--brand-soft)}
.old{white-space:pre-wrap;overflow-wrap:anywhere;border-left:3px solid var(--line-strong);padding:4px 10px;margin:8px 0}
label.one{display:flex;gap:8px;align-items:flex-start;padding:8px 0;min-height:var(--hit)}
.end{display:flex;gap:8px;flex-wrap:wrap;align-items:center}""") + r"""
<body><main id="app"><p class="hint">讀取中…</p></main><div id="toast" role="status" aria-live="polite"></div>
<script>""" + SHARED + r"""
let S=null,PICK="",OWN="",REPLACE="";
const T=t=>t.replaceAll("{they}",S.word);  /* 這一頁邊選邊換，所以字裡寫 {they}，不寫死；只包程式的字，不包他填的 */
function field(id,title,hint,value,max,ph){return h("section",{class:"card"},h("h2",null,h("label",{for:id},title)),
 h("input",{type:"text",id,value:value||"",maxlength:max,placeholder:ph,autocomplete:"off"}),h("p",{class:"hint"},hint))}
function wording(){return h("section",{class:"card"},h("h2",{id:"wl"},"怎麼稱呼這個夥伴"),
 h("div",{class:"picks",role:"group","aria-labelledby":"wl"},S.words.map(w=>h("button",{type:"button",class:"pick word","data-id":w,"aria-pressed":w==S.word?"true":"false",onclick:()=>{
  Object.assign(S,{word:w,name:$("#name").value,call:$("#call").value,about:$("#about").value,text:$("#text").value});const m=$("input[name=model]:checked");if(m)S.model=m.value;
  draw();$('.word[data-id="'+w+'"]').focus()}},w))),
 h("p",{class:"hint"},"畫面和通知都用這個字。你說過的話和記憶不會動。"))}
function choose(id){const box=$("#text"),known=S.picks.some(p=>p.text==box.value.trim());
 if(!known)OWN=box.value;
 PICK=id;const p=S.picks.find(p=>p.id==id);box.value=p?p.text:OWN;
 document.querySelectorAll(".pick:not(.word)").forEach(b=>b.setAttribute("aria-pressed",b.dataset.id==id?"true":"false"));
 if(!p)box.focus()}
function persona(){
 const now=S.picks.find(p=>p.text==S.text);PICK=now?now.id:S.text?"own":"";OWN=now?"":S.text;
 return h("section",{class:"card"},h("h2",null,T("{they}是什麼樣的人")),
  h("p",{class:"hint"},T("選一個當開頭，再改成你要的樣子；或按「自己寫」。寫{they}喜歡什麼、有什麼小毛病就好，不用寫{they}該怎麼回話。相處久了，{they}自己也會變。")),
  h("div",{class:"picks"},[...S.picks,{id:"own",title:"自己寫"}].map(p=>h("button",{type:"button",class:"pick","data-id":p.id,
   "aria-pressed":p.id==PICK?"true":"false",onclick:()=>choose(p.id)},p.title))),
  h("textarea",{id:"text",rows:10,maxlength:S.text_max,"aria-label":T("{they}是什麼樣的人"),value:S.text||""}),
  S.hers?h("p",{class:"hint"},T("上面這段是{they}後來自己改的。")):null)}
const KEYLINE={anthropic:"AnthropicKey",deepseek:"DeepSeekKey"},KEYNAME={anthropic:"Anthropic（Claude）",deepseek:"DeepSeek"};
function brain(){const k=S.keys;if(!k)return null;
 const have=Object.keys(KEYNAME).filter(n=>k[n]),title=h("h2",null,T("{they}用哪一家的模型"));
 if(!have.length)return h("section",{class:"card"},title,h("p",{class:"warn"},T("還沒有金鑰，{they}現在不能回話。")),
  h("p",null,"金鑰是模型公司給你的一串字。到其中一家的網站申請、儲值，然後在安裝的資料夾打開 PowerShell，貼上那一家的這一行，照它問的把金鑰貼進去："),
  Object.keys(KEYNAME).map(n=>[h("p",null,KEYNAME[n]+"：",h("a",{href:n=="anthropic"?"https://console.anthropic.com/":"https://platform.deepseek.com/",target:"_blank",rel:"noopener noreferrer"},"申請的網站")),
   code("powershell -ExecutionPolicy Bypass -File .\\Line.ps1 -Action "+KEYLINE[n])]),
  h("p",{class:"hint"},"金鑰不要貼在這個網頁上。"));
 if(have.length==1)return h("section",{class:"card"},title,h("p",null,"你存了 "+KEYNAME[have[0]]+" 的金鑰，就用它："+S.model_name+"。"));
 return h("section",{class:"card"},title,h("p",{class:"hint"},"兩家的金鑰都有，選一個。之後可以在設定頁換。"),
  S.models.map(m=>h("label",{class:"one"},h("input",{type:"radio",name:"model",value:m.id,checked:m.id==S.model}),h("span",null,m.name+(m.cost?"（"+m.cost+"）":"")))))}
function draw(){$("#app").replaceChildren(
 h("h1",null,S.done?"名字和個性":"第一次設定"),
 h("p",null,S.done?"想改什麼就改，改完按最下面的儲存。":"填好這一頁就可以開始聊。不想現在填的可以空著，之後再回來改。"),
 field("name",T("{they}叫什麼名字"),S.name_range+T("。{they}自己和畫面上都用這個名字，不填就叫「夥伴」。"),S.name,S.name_max,"例如：小雨"),
 wording(),
 field("call",T("{they}怎麼叫你"),"不填也可以。",S.call,S.name_max,"例如：阿明"),
 field("about","關於你","不填也可以。寫一行你想讓夥伴知道的，照你寫的原文放在夥伴看得到的地方。",S.about,S.about_max,"例如：我是女生，在念書"),
 persona(),brain(),h("section",{class:"card",id:"end"},ending()))}
function ending(){return [h("div",{class:"end"},h("button",{type:"button",class:"btn",id:"save",onclick:save},"儲存"),
 S.done&&S.running?h("a",{class:"btn ghost",href:"/talk#k="+encodeURIComponent(key)},"回去聊天"):null),h("div",{id:"said",role:"status"})]}
async function save(){const b=$("#save"),m=$("input[name=model]:checked");b.disabled=true;
 try{const r=await call("/first/api/save",{name:$("#name").value,call:$("#call").value,word:S.word,about:$("#about").value,text:$("#text").value,model:m?m.value:"",replace:REPLACE});
  REPLACE="";
  if(r.status==403)return $("#said").replaceChildren(h("p",{class:"warn"},LOST));
  if(r.hers)return $("#said").replaceChildren(h("p",{class:"warn"},T("還沒有存。「{they}是什麼樣的人」這一段，{they}後來自己改成這樣：")),h("div",{class:"old"},r.hers),
   h("p",null,T("存下去，這一段會換成你現在填的。{they}寫的那份會留著，之後可以在設定頁退回。")),
   h("div",{class:"end"},h("button",{type:"button",class:"btn",onclick:()=>{REPLACE=r.sha;save()}},"換成我填的"),
    h("button",{type:"button",class:"btn ghost",onclick:()=>{$("#text").value=r.hers;save()}},T("留著{they}寫的"))));
  if(!r.ok||!r.saved)return $("#said").replaceChildren(h("p",{class:"warn"},r.say||"沒有存成功，再按一次。"));
  S=r.state;const out=[h("p",null,"存好了。")];
  if(!S.running)out.push(h("p",null,T("接下來回到剛才的那個視窗。{they}開好之後會自動打開聊天頁，這一頁可以關掉。")));
  else{if(S.restart)out.push(h("p",null,T("{they}要重開一次，才會用你剛剛填的。到安裝的資料夾，按兩下「關掉夥伴」，等那個視窗自己關掉，再按兩下「打開夥伴」。")));
   if(!S.keys||Object.values(S.keys).some(Boolean))out.push(h("a",{class:"btn",href:"/talk#k="+encodeURIComponent(key)},S.restart?"重開好了，去聊天":"開始聊天"));
   else out.push(h("p",{class:"warn"},"還沒有金鑰，照上面的步驟貼好才能聊。"))}
  $("#said").replaceChildren(...out)}
 catch(e){$("#said").replaceChildren(h("p",{class:"warn"},"連不上，沒有存。看一下剛才的那個視窗還在不在，再按一次。"))}
 finally{b.disabled=false}}
call("/first/api/state").then(r=>{if(!r.ok)throw r;S=r;draw();setInterval(()=>call("/first/api/ping").catch(()=>{}),30000)})
 .catch(r=>{$("#app").replaceChildren(h("p",{class:"warn"},r&&r.status==403?LOST:"連不上，稍後重新整理。"))});
</script></body></html>"""

TALK = HEAD.replace("@TITLE@", "{her}").replace("@CSS@", r"""
body{height:100dvh;display:flex;flex-direction:column;margin:0}
header{display:flex;gap:12px;align-items:center;padding:10px 16px;border-bottom:1px solid var(--line);background:var(--surface)}
header h1{flex:1;margin:0}
header a{color:var(--brand);font-size:var(--fs-label);padding:8px 0}
#pause{display:flex;gap:4px 12px;align-items:center;flex-wrap:wrap;padding:6px 16px;border-bottom:1px solid var(--line);font-size:var(--fs-hint)}
#pause[hidden]{display:none}
#pause.on{background:var(--brand-soft);border-bottom:2px solid var(--brand)}
#pause b{font-weight:600}
#pause .btn{min-height:36px;padding:4px 12px;font-size:var(--fs-hint)}
#pause p{flex:1 1 100%;margin:0;color:var(--ink-sub);line-height:1.5}
#pause.on p{color:var(--ink)}
#list{flex:1;overflow-y:auto;padding:12px 16px;overscroll-behavior:contain}
.in{max-width:720px;margin:0 auto;display:flex;flex-direction:column;gap:6px}
.m{max-width:85%;border-radius:var(--r-lg);padding:8px 12px;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.6;background:var(--surface);border:1px solid var(--line);align-self:flex-start}
.m.me{align-self:flex-end;background:var(--brand-soft)}
.t{font-size:var(--fs-meta);color:var(--ink-sub);align-self:flex-start;display:flex;gap:2px;align-items:center}
.do{border:0;background:none;color:inherit;font:inherit;cursor:pointer;padding:4px 6px;min-height:28px;border-radius:var(--r-sm)}
.do:hover,.do[aria-expanded=true]{background:var(--surface-2);color:var(--ink)}
@media(pointer:coarse){.do{min-height:36px;padding:4px 10px}}
.rate{display:inline-flex;align-items:center;margin-left:10px}
.marks,.faces{display:flex;gap:4px;flex-wrap:wrap;align-self:flex-start}
.marks.me{align-self:flex-end}
.marks:empty{display:none}
.mark{border:1px solid var(--line);background:var(--surface);border-radius:var(--r-lg);padding:1px 8px;font:inherit;line-height:1.5}
button.mark{border-color:var(--brand);background:var(--brand-soft);cursor:pointer}
.faces{background:var(--surface);border:1px solid var(--line);border-radius:var(--r-md);padding:2px}
.faces button{border:0;background:none;font-size:22px;line-height:1;width:44px;height:var(--hit);max-width:15vw;border-radius:var(--r-sm);cursor:pointer}
.faces button:hover{background:var(--surface-2)}
.faces button[aria-pressed=true]{background:var(--brand-soft)}
.q{display:block;width:100%;text-align:left;border:0;border-left:3px solid var(--line-strong);background:none;color:var(--ink-sub);font:inherit;font-size:var(--fs-hint);cursor:pointer;padding:0 0 0 8px;margin:2px 0 6px}
.q span{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;white-space:normal;overflow-wrap:anywhere}
.m.here{outline:2px solid var(--brand)}
#re{display:flex;gap:8px;align-items:center;max-width:720px;width:calc(100% - 32px);margin:0 auto 6px;background:var(--surface-2);border-radius:var(--r-md);padding:2px 2px 2px 10px;font-size:var(--fs-hint)}
#re[hidden]{display:none}
#re span{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#re .btn{flex:none}
.t.me{align-self:flex-end}
.day{align-self:center;font-size:var(--fs-meta);color:var(--ink-sub);margin:10px 0 4px}
.b{display:flex;gap:6px;flex-wrap:wrap}
.m.note{background:var(--surface-2);font-size:var(--fs-hint)}
.m.f{display:flex;flex-direction:column;gap:8px;white-space:normal}
.m img{display:block;max-width:100%;height:auto;border-radius:var(--r-sm);background:var(--surface-2);cursor:zoom-in}
.m img.big{cursor:zoom-out}
.m audio{max-width:100%}
.file{display:flex;gap:8px;align-items:center;justify-content:space-between}
.file span{min-width:0;overflow-wrap:anywhere}
.file .btn{flex:none}
.pre{margin:6px 0;border-radius:var(--r-md);background:var(--surface-2);border:1px solid var(--line)}
.pre pre{margin:0;padding:8px 10px;overflow-x:auto;white-space:pre;font-family:ui-monospace,Consolas,"Cascadia Mono",monospace;tab-size:4}
.pre .btn{border-top:1px solid var(--line);border-radius:0 0 var(--r-md) var(--r-md);width:100%;justify-content:center}
.m:has(.pre){min-width:min(85%,280px)}
#files{display:flex;gap:6px;flex-wrap:wrap;max-width:752px;width:100%;margin:0 auto;padding:0 16px}
.chip{display:flex;gap:6px;align-items:center;max-width:100%;background:var(--surface-2);border-radius:var(--r-md);padding:2px 2px 2px 10px;margin-bottom:6px;font-size:var(--fs-hint)}
.chip span{min-width:0;overflow-wrap:anywhere}
.chip .btn{flex:none}
body.drop #list{outline:2px dashed var(--brand);outline-offset:-8px}
#more{align-self:center}
#state{max-width:752px;width:100%;margin:0 auto;padding:4px 16px;min-height:28px;font-size:var(--fs-hint);color:var(--ink-sub)}
form{display:flex;gap:8px;align-items:flex-end;max-width:752px;width:100%;margin:0 auto;padding:0 16px 16px}
form textarea{flex:1;max-height:40dvh}
form .btn{flex:none}
@media(max-width:560px){form{flex-wrap:wrap}form textarea{flex:1 1 100%;order:-1}#go{margin-left:auto}}""") + r"""
<body><header><h1>{her}</h1><a id="who">名字和個性</a><a id="set">設定</a></header>
<div id="pause" role="status" hidden><button type="button" class="btn ghost" id="hold" aria-pressed="false">@PAUSE@</button><b></b><p>@ABOUT@</p></div>
<div id="list"><div class="in" id="in"></div></div><div id="state" role="status" aria-live="polite">讀取中…</div>
<div id="re" hidden><span></span><button type="button" class="btn ghost">取消回覆</button></div>
<div id="files"></div><input type="file" id="pick" multiple hidden>
<form id="f"><button type="button" class="btn ghost" id="add" aria-label="附圖或檔案">附檔</button><button type="button" class="btn ghost" id="menu">選單</button><textarea id="say" rows="2" maxlength="@MAX@" aria-label="訊息" placeholder="打字，Enter 送出，Shift＋Enter 換行"></textarea><button class="btn" id="go">送出</button></form>
<div id="toast" role="status" aria-live="polite"></div>
<script>""" + SHARED + r"""
const list=$("#list"),box=$("#in"),say=$("#say"),KEPT="web_talk_wait";
const TITLE=document.title,NEW=new Set(),PICKED=[],FILES=@FILES@,BYTES=@BYTES@;
let LOOKING=false,GO=false;
let LAST=0,MARK=0,NEXT="",TYPING=false,WAITING=false,OFF="",RUN=0,DAY="",SENDING=false,HID=0;
const SEEN=new Set(),RIDS=new Set(),WAIT=new Map();
$("#who").href="/first#k="+encodeURIComponent(key);$("#set").href="/panel#k="+encodeURIComponent(key);
const uid=()=>crypto.randomUUID?crypto.randomUUID():Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,"0")).join("");
const day=at=>new Date(at*1000).toLocaleDateString("zh-TW",{month:"long",day:"numeric",weekday:"short"});
const clock=at=>new Date(at*1000).toLocaleTimeString("zh-TW",{hour:"2-digit",minute:"2-digit",hour12:false});
function words(text){return text.split(/(https?:\/\/[^\s<>"'（）「」，。]+)/).map((part,i)=>i%2?h("a",{href:part,target:"_blank",rel:"noopener noreferrer"},part):part)}
function copy(e,text){navigator.clipboard.writeText(text).then(()=>{e.target.textContent="複製好了";setTimeout(()=>{e.target.textContent="複製"},2000)},()=>toast("複製不了，請自己選起來複製"))}
function body(text){return text.split(/^```[^\n`]*\n([\s\S]*?)\n?```[ \t]*$/m).map((part,i)=>i%2?
 h("div",{class:"pre"},h("pre",{tabindex:"0"},h("code",null,part)),h("button",{type:"button",class:"btn ghost",onclick:e=>copy(e,part)},"複製")):words(part.replace(i?/^\n/:/^(?!)/,"").replace(/\n$/,"")))}
const size=n=>n<1024?n+" B":n<1048576?Math.round(n/1024)+" KB":(n/1048576).toFixed(1)+" MB";
async function blob(f){const r=await fetch("/talk/file/"+encodeURIComponent(f.id),{method:"POST",cache:"no-store",headers:{"X-Panel-Key":key}});
 if(!r.ok)throw r;return r.blob()}
async function save(e,f){const b=e.target;b.disabled=true;
 try{const url=URL.createObjectURL(await blob(f)),a=h("a",{href:url,download:f.name});document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),60000)}
 catch(x){toast(x.status==404?"這個檔已經不在電腦上了":"拿不到，再按一次")}finally{b.disabled=false}}
const NEAR=new IntersectionObserver(all=>{for(const one of all)if(one.isIntersecting){NEAR.unobserve(one.target);load(one.target)}},{root:list,rootMargin:"400px"});
async function load(el){try{const url=URL.createObjectURL(await blob(el.f));if(el.tagName=="IMG")el.onload=()=>URL.revokeObjectURL(url);el.src=url}
 catch(x){el.replaceWith(h("p",{class:"hint"},x.status==404?"這個檔已經不在電腦上了":"拿不到，重新整理再看一次"))}}
function fit(f,big){return Math.max(1,Math.round(f.w*Math.min(1,big?1:320/f.h,big?1:480/f.w)))}
function files(all){return all.map(f=>{let top=null;
 if(f.kind=="image"&&f.w&&f.h)top=h("img",{alt:f.name,width:fit(f),height:Math.max(1,Math.round(fit(f)*f.h/f.w)),
  onclick:e=>{const big=e.target.classList.toggle("big");e.target.width=fit(f,big);e.target.height=Math.max(1,Math.round(fit(f,big)*f.h/f.w))}});
 if(f.kind=="voice")top=h("audio",{controls:true,preload:"none"});
 if(top){top.f=f;NEAR.observe(top)}
 return [top,h("div",{class:"file"},h("span",null,f.name+"（"+size(f.size)+"）"),h("button",{type:"button",class:"btn ghost",onclick:e=>save(e,f)},"存檔"))]})}
const FACES=["❤️","👍","😂","😮","😢","🙏"],HER=$("header h1").textContent,WHO={her:HER,me:"你",note:"通知"};
let REPLY=null;
const of=(name,key)=>box.querySelector("["+name+'="'+CSS.escape(key)+'"]');
const quoted=q=>q.who?WHO[q.who]+"："+q.text:"（那一句已經不在了）";
function jump(q){const el=of("data-key",q.key);if(!el)return toast(q.who?"那一句在更早的地方，往上找找看":"那一句已經不在了");
 el.scrollIntoView({block:"center"});el.classList.add("here");setTimeout(()=>el.classList.remove("here"),1500)}
function reply(m){REPLY=m&&{key:m.key,who:m.kind=="note"?"note":m.role,text:m.text||(m.files||[]).map(f=>f.name).join("、")};
 $("#re").hidden=!REPLY;$("#re span").textContent=REPLY?"回覆 "+quoted(REPLY):"";if(m)say.focus()}
function tags(m){return [m.marks.her.map(e=>h("span",{class:"mark",role:"img",title:HER+"按的","aria-label":HER+"按了 "+e},e)),
 m.marks.me.map(e=>h("button",{type:"button",class:"mark",title:"你按的，再按一次拿掉","aria-label":"你按了 "+e+"，再按一次拿掉",onclick:()=>react(m,e,false)},e))].flat()}
function marks(key,now){const el=of("data-marks",key);if(!el)return;const stick=bottom(),m=el.m;m.marks=now;el.replaceChildren(...tags(m));
 const open=of("data-faces",m.key);if(open)open.replaceWith(faces(m));if(stick)list.scrollTop=list.scrollHeight}
async function react(m,emoji,on){try{const r=await call("/talk/api/react",{key:m.key,emoji,on});
  if(r.ok){const open=of("data-faces",m.key);if(open)open.remove();const b=of("data-more",m.key);if(b)b.setAttribute("aria-expanded","false");marks(m.key,r.marks)}else toast(r.say||"沒按到，再按一次")}
 catch(e){toast("沒按到，再按一次")}}
function faces(m){return h("div",{class:"faces",role:"group","aria-label":"選一個表情","data-faces":m.key},FACES.map(e=>{const on=m.marks.me.includes(e);
 return h("button",{type:"button","aria-pressed":on?"true":"false","aria-label":(on?"拿掉 ":"按 ")+e,onclick:()=>react(m,e,!on)},e)}))}
function pick(b,m){const open=of("data-faces",m.key),stick=bottom();if(open)open.remove();else b.parentNode.after(faces(m));
 b.setAttribute("aria-expanded",open?"false":"true");if(stick)list.scrollTop=list.scrollHeight}
let CUT="";
function whole(m){if(m.role=="me"||!m.rid||!m.text)return m;   // 太長被切成兩則的程式碼：下一則接著當程式碼
 const text=(m.rid==CUT?"```\n":"")+m.text,cut=(text.match(/^```/gm)||[]).length%2;CUT=cut?m.rid:"";return {...m,text:text+(cut?"\n```":"")}}
const HOW={first:"她先說的・",copy:"她先說的・",note:"通知・"};
function said(m,attr){const me=m.role=="me"?" me":"",all=m.files||[],words=m.text||!all.length;
 const q=m.quote?h("button",{type:"button",class:"q",title:"跳到那一句",onclick:()=>jump(m.quote)},h("span",null,quoted(m.quote))):null;
 return [words?h("div",{class:"m"+me+(m.kind=="note"?" note":""),...attr},q,body(m.text)):null,
  all.length?h("div",{class:"m f"+me,...attr},words?null:q,files(all)):null]}
const RATE={"👍":"這樣回很好","👎":"這樣回不好"};   // 給整句的評分，不是表情：小小的放在同一行
function choices(m,cls){return h("span",{class:cls,"data-for":m.key},cls=="rate"?"這樣回":null,m.buttons.map((label,n)=>h("button",{type:"button",class:cls=="b"?"btn ghost":"do",
 title:RATE[label],"aria-label":RATE[label],onclick:e=>tap(e,m.key,n)},label)))}
function bubble(m){const all=m.buttons||[],rate=all.length&&all.every(b=>RATE[b]),me=m.role=="me"?" me":"",on=h("div",{class:"marks"+me,"data-marks":m.key},tags(m));on.m=m;
 return [...said(m,{"data-key":m.key}),on,
  all.length&&!rate?choices(m,"b"):null,
  h("div",{class:"t"+me,"data-t":m.key},(m.from?m.from+"・":"")+(HOW[m.kind]||"")+clock(m.at),
   h("button",{type:"button",class:"do",onclick:()=>reply(m)},"回覆"),
   m.role=="her"&&m.kind!="note"?h("button",{type:"button",class:"do","aria-expanded":"false","data-more":m.key,onclick:e=>pick(e.target,m)},"表情"):null,rate?choices(m,"rate"):null)].filter(Boolean)}
const bottom=()=>list.scrollHeight-list.scrollTop-list.clientHeight<120;
function title(){document.title=(document.hidden&&NEW.size?"("+NEW.size+") ":"")+TITLE}
async function looked(){title();if(document.hidden||LOOKING||!NEW.size)return;
 LOOKING=true;const upto=Math.max(...NEW);let ok=false;
 try{ok=(await call("/talk/api/seen",{upto})).ok}catch(e){}
 LOOKING=false;if(ok)for(const n of [...NEW])if(n<=upto)NEW.delete(n);
 if(NEW.size)setTimeout(looked,ok?0:3000)}
function put(items,opened){const stick=bottom();
 for(const m of items){if(SEEN.has(m.key))continue;SEEN.add(m.key);
  if(m.seq&&m.role=="her"&&!m.seen){NEW.add(m.seq);if(opened){opened=false;m.mark=true}}if(m.seq&&m.rid)RIDS.add(m.rid);
  if(WAIT.delete(m.key)){keep();box.querySelectorAll('[data-wait="'+CSS.escape(m.key)+'"]').forEach(e=>e.remove())}
  const d=day(m.at);if(d!=DAY){DAY=d;box.append(h("div",{class:"day"},d))}
  if(m.mark)box.append(h("div",{class:"day"},"下面是你還沒看過的"));
  const first=box.querySelector("[data-wait]");for(const e of bubble(whole(m)))first?first.before(e):box.append(e)}
 if(stick)list.scrollTop=list.scrollHeight;looked()}
function old(items){const from=list.scrollHeight,mark=$("#more"),at=mark?mark.nextSibling:box.firstChild;let d="";
 for(const m of items){if(SEEN.has(m.key)||m.rid&&RIDS.has(m.rid))continue;SEEN.add(m.key);
  if(day(m.at)!=d){d=day(m.at);box.insertBefore(h("div",{class:"day"},d),at)}
  for(const e of bubble(m))box.insertBefore(e,at)}
 list.scrollTop+=list.scrollHeight-from}
function more(on){const b=$("#more");if(b)b.remove();
 if(on)box.prepend(h("button",{type:"button",class:"btn ghost",id:"more",onclick:async e=>{e.target.disabled=true;
  try{const r=await call("/talk/api/older",{before:NEXT});if(!r.ok)throw r;NEXT=r.next;old(r.items);more(r.more)}catch(x){e.target.disabled=false;toast("讀不到，再按一次")}}},"看更早的"))}
function show(){$("#state").textContent=OFF||(WAITING?"她還沒準備好，你說的話會等著交給她。":GO?"檔案傳好就會送出。":TYPING?"正在輸入…":"")}
let PAUSE=null;
function held(p){const was=PAUSE,b=$("#hold");PAUSE=p||null;$("#pause").hidden=!PAUSE;if(!PAUSE)return false;
 $("#pause").className=PAUSE.on?"on":"";b.setAttribute("aria-pressed",PAUSE.on?"true":"false");b.className=PAUSE.on?"btn":"btn ghost";b.textContent=PAUSE.on?"關掉，照常記":"@PAUSE@";
 $("#pause b").textContent=PAUSE.on?"@PAUSE@：開著（從 "+PAUSE.from+" 開始）":PAUSE.wrapping?"關掉了，正在收尾":"關著，照常記";
 return !!was&&(was.on||was.wrapping)&&!PAUSE.on&&!PAUSE.wrapping}   // 收好了：那段從這一頁清掉，重畫一次
$("#hold").addEventListener("click",async()=>{const b=$("#hold");if(!PAUSE)return;b.disabled=true;
 try{const r=await call("/talk/api/pause",{on:!PAUSE.on});if(!r.ok)throw r;if(held(r.pause))open()}catch(e){toast(e&&e.say||"沒按到，再按一次")}finally{b.disabled=false}});
function keep(){try{sessionStorage.setItem(KEPT,JSON.stringify([...WAIT]))}catch(e){}}
function wait(id,text,all,quote){WAIT.set("m"+id,{id,text,files:all,quote});box.append(...said({role:"me",text,files:all,quote},{"data-wait":"m"+id}).filter(Boolean),h("div",{class:"t me","data-wait":"m"+id},"傳送中…"))}
async function flush(){if(SENDING)return;SENDING=true;
 try{for(const [k,m] of [...WAIT]){if(m.sent)continue;const r=await call("/talk/api/send",{id:m.id,text:m.text,files:m.files.map(f=>f.id),quote:m.quote?m.quote.key:null});
   if(r.status==403){OFF=LOST;show();return}
   if(r.status==400){WAIT.delete(k);keep();box.querySelectorAll('[data-wait="'+CSS.escape(k)+'"]').forEach(e=>e.remove());say.value=[m.text,say.value].filter(Boolean).join("\n");toast(r.say||"這則傳不出去");continue}
   if(!r.ok)throw r;m.sent=true}}
 catch(e){setTimeout(flush,3000);box.querySelectorAll(".t[data-wait]").forEach(e=>{e.textContent="還沒傳出去，會自己再試"})}
 finally{SENDING=false}
 if([...WAIT.values()].some(m=>!m.sent)&&!OFF)setTimeout(flush,300)}
function chips(){$("#files").replaceChildren(...PICKED.map(p=>h("div",{class:"chip"},h("span",null,p.name+(p.meta?"":p.bad?"：沒傳上來":"：傳送中…")),
  p.bad?h("button",{type:"button",class:"btn ghost",onclick:()=>up(p)},"再傳一次"):null,
  h("button",{type:"button",class:"btn ghost","aria-label":"拿掉 "+p.name,onclick:()=>{const n=PICKED.indexOf(p);if(n>=0)PICKED.splice(n,1);chips();ready()}},"拿掉"))));show()}
function ready(){if(GO&&PICKED.every(p=>p.meta)){GO=false;show();send()}}
async function up(p){p.bad=false;chips();
 try{const r=await fetch("/talk/put",{method:"POST",cache:"no-store",headers:{"X-Panel-Key":key,"X-Id":p.id,"X-Name":encodeURIComponent(p.name),"X-Type":p.file.type,"Content-Type":"application/octet-stream"},body:p.file});
  let d={};try{d=await r.json()}catch(e){}
  if(r.status==403){OFF=LOST;throw r}
  if(r.status==400){const n=PICKED.indexOf(p);if(n>=0)PICKED.splice(n,1);GO=false;toast(d.say||"這個檔收不了")}
  else if(!r.ok)throw r;else{p.meta=d;p.file=null}}
 catch(e){p.bad=true;GO=false}
 chips();ready()}
function attach(all){for(const file of all){
  if(PICKED.length>=FILES){toast("一次最多 "+FILES+" 個檔");break}
  if(file.size>BYTES){toast("「"+file.name+"」太大了，一個最多 "+BYTES/1048576+" MB。");continue}
  const p={id:uid(),name:file.name||"檔案",file};PICKED.push(p);up(p)}
 say.focus()}
function send(){const text=say.value.trim();if(!text&&!PICKED.length)return;
 if(PICKED.some(p=>p.bad)){toast("有檔案沒傳上來，再傳一次或拿掉");return}
 if(PICKED.some(p=>!p.meta)){GO=true;show();return}
 const all=PICKED.splice(0).map(p=>p.meta);chips();say.value="";wait(uid(),text,all,REPLY);reply(null);keep();list.scrollTop=list.scrollHeight;flush()}
async function tap(e,k,n){const bar=e.target.parentNode;bar.querySelectorAll("button").forEach(b=>{b.disabled=true});
 try{const r=await call("/talk/api/tap",{id:uid(),key:k,n});if(r.ok)bar.remove();else throw r}
 catch(x){bar.querySelectorAll("button").forEach(b=>{b.disabled=false});toast(x&&x.say||"沒按到，再按一次")}}
$("#f").addEventListener("submit",e=>{e.preventDefault();send()});
$("#re button").addEventListener("click",()=>{reply(null);say.focus()});
say.addEventListener("keydown",e=>{if(e.key=="Escape"&&REPLY&&!e.isComposing)reply(null);if(e.key=="Enter"&&!e.shiftKey&&!e.isComposing&&e.keyCode!=229){e.preventDefault();send()}});
$("#add").addEventListener("click",()=>$("#pick").click());
$("#menu").addEventListener("click",async e=>{const b=e.currentTarget;b.disabled=true;
 try{const r=await call("/talk/api/menu",{id:uid()});if(!r.ok)throw r;list.scrollTop=list.scrollHeight}catch(x){toast("沒按到，再按一次")}finally{b.disabled=false}});
$("#pick").addEventListener("change",e=>{attach([...e.target.files]);e.target.value=""});
document.addEventListener("paste",e=>{const all=[...e.clipboardData.files];if(all.length&&!e.clipboardData.getData("text/plain")){e.preventDefault();attach(all)}});
const holds=e=>e.dataTransfer&&[...e.dataTransfer.types].includes("Files");
document.addEventListener("dragover",e=>{if(holds(e)){e.preventDefault();document.body.classList.add("drop")}});
document.addEventListener("dragleave",e=>{if(!e.relatedTarget)document.body.classList.remove("drop")});
document.addEventListener("drop",e=>{document.body.classList.remove("drop");if(holds(e)){e.preventDefault();attach([...e.dataTransfer.files])}});
async function open(){const mine=++RUN;let slow=1000;
 while(mine==RUN){
  try{let r=await call("/talk/api/open");
   if(r.status==403){OFF=LOST;return show()}
   if(!r.ok)throw r;
   if(mine!=RUN)return;
   box.replaceChildren();SEEN.clear();RIDS.clear();DAY="";for(const m of r.items)if(m.seq&&m.rid)RIDS.add(m.rid);
   const waiting=[...WAIT.values()];put(r.items,true);
   for(const m of waiting)if(WAIT.has("m"+m.id)){m.sent=false;wait(m.id,m.text,m.files,m.quote)}
   LAST=r.last;MARK=r.mark;NEXT=r.next;more(r.more);TYPING=r.typing;WAITING=r.waiting;held(r.pause);OFF="";show();list.scrollTop=list.scrollHeight;flush();slow=1000;
   while(mine==RUN){r=await call("/talk/api/new",{after:LAST,mark:MARK,typing:TYPING,pause:PAUSE,wait:20});
    if(r.status==403){OFF=LOST;return show()}
    if(!r.ok||!r.items)throw r;
    if(mine!=RUN)return;
    put(r.items);for(const k in r.marks)marks(k,r.marks[k]);
    LAST=r.last;MARK=r.mark;TYPING=r.typing;WAITING=r.waiting;if(held(r.pause))return open();OFF="";show()}}
  catch(e){if(mine!=RUN)return;OFF="連不上，正在重試…";show();await new Promise(ok=>setTimeout(ok,slow));slow=Math.min(slow*2,10000)}}}
document.addEventListener("visibilitychange",()=>{if(document.hidden)HID=Date.now();else{looked();if(HID&&Date.now()-HID>60000)open()}});
try{for(const [k,m] of JSON.parse(sessionStorage.getItem(KEPT)||"[]"))WAIT.set(k,{id:m.id,text:m.text,files:m.files||[],quote:m.quote||null})}catch(e){}
open();
</script></body></html>"""


def _sha(text):
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


BLOBS = "img-src blob:; media-src blob:; "


def made(raw, more_policy="", **more):
    """(整頁, 標頭)。more_policy：這一頁還要放行的 CSP。"""
    for name, value in more.items():
        raw = raw.replace(f"@{name}@", str(value))
    text = panel_theme.embed(page(raw))
    style, script = (re.search(rf"<{tag}>(.*?)</{tag}>", text, re.S)[1] for tag in ("style", "script"))
    return text, {"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
                  "X-Frame-Options": "DENY", "Content-Security-Policy": f"default-src 'none'; style-src {_sha(style)}; script-src {_sha(script)}; "
                  f"{more_policy}connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'"}
