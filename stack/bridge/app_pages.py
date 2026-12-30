"""手機 App 裡的設定頁和小日記。頁面就是 line_control_page 那一份，沒有第二份設定頁：
送給 App 時只換三件事——連線改走 App 的加密通道、關 App 自己的開關前先問一句、分頁由 App 決定。

- 換字用「剛好出現一次」的整句比對。設定頁改了那一句，build() 就丟錯、測試會紅，不會送出半套的頁面。
- 和電腦上那一頁一樣，每一項都能改。
"""
import asyncio
import functools
import hashlib
import json

import app_locks
import line_control_page
from xl_app import fail


# 頁面 → App 的唯一一條路（協定「頁面和 App 怎麼講話」）
BRIDGE = """const XLW={};let XLN=0;
function xlAsk(op,body){return new Promise(done=>{XLW[++XLN]=done;XlApp.postMessage(JSON.stringify({id:XLN,op,body:body||{}}))})}
async function xlData(op,body){const r=await xlAsk(op,body);if(r&&r.ok)return r;
 const e=new Error((r&&r.why)||"empty");e.say=(r&&r.say)||"電腦那邊沒有回應，等一下再試。";throw e}
"""
PANEL_BRIDGE = BRIDGE + """window.xlReceive=m=>{if(!m)return;if(m.id in XLW){const done=XLW[m.id];delete XLW[m.id];done(m.answer)}
 else if(PAGES.some(([id])=>id==m.tab)){if(S)go(m.tab);else TAB=m.tab;xlTab()}};
const xlTab=()=>{const on=document.querySelector("#tabs .on");if(on&&on.scrollIntoView)on.scrollIntoView({inline:"center",block:"nearest"})};
"""
DIARY_BRIDGE = BRIDGE + "window.xlReceive=m=>{if(m&&m.id in XLW){const done=XLW[m.id];delete XLW[m.id];done(m.answer)}};\n"
API = """async function api(path,body){const r=await xlData("panel_"+path,body);return r.data}
"""
# 關 App 自己的開關：關了手機就連不上，按下去前先問一句（取消就畫回原樣，確定就照做）
LAST_DOOR_JS = """/* ---------- 手機 App：關掉就連不上的那一個 ---------- */
{const a=act;act=(op,value,el,opts)=>op==%s&&onOff(value)!="on"&&!confirm(%s)?draw():a(op,value,el,opts)}

""" % (json.dumps(app_locks.LAST_DOOR), json.dumps(app_locks.LAST_DOOR_ASK, ensure_ascii=False))


def _swap(html, *pairs):
    for old, new in pairs:
        if html.count(old) != 1:
            raise ValueError(f"設定頁改過了，App 版對不上（{html.count(old)} 處）：{old[:60]}")
        html = html.replace(old, new)
    return html


def _between(html, first, last):
    """first 到 last 前面那一段原文（頁面上一整塊，拿來整塊拿掉）。"""
    start = html.index(first)
    return html[start:html.index(last, start)]


def panel():
    """App 版的設定頁。"""
    html = line_control_page.PAGE
    api = _between(html, "function dead(){", "async function act(")
    return _swap(
        html,
        ('const key=new URLSearchParams(location.hash.slice(1)).get("k")||"";\n', PANEL_BRIDGE),
        (api, API),
        ("  S=r.state;if(S&&S.status)", "  S=r.state||S;if(S&&S.status)"),
        ('catch(e){if(e)toast(RETRY)}finally{', 'catch(e){if(e)toast(e.say||"沒有成功，稍後再試");if(e&&e.say)draw()}finally{'),
        ('h("a",{href:"/panel/diary#k="+encodeURIComponent(key),target:"_blank",rel:"noopener noreferrer"},"在新分頁看（網頁連結）")',
         'btn("📔 整頁看",()=>xlAsk("open",{page:"diary"}),"ghost")'),
        ('  hint((T.key_days!=null?"這個設定連結還能用 "+T.key_days+" 天（到期後在 Discord 按「⚙️ 設定頁」就會拿到新的）":"設定連結期限讀不到")'
         '+(T.remote?"・你現在從外面連進來":"・你現在在這台電腦上")),\n', ""),
        ('api("state").then(r=>{S=r;ST=r.status||null;draw();schedule()}).catch(e=>{', 'const xlStart=()=>api("state").then(r=>{S=r;ST=r.status||null;draw();schedule()}).catch(e=>{'),
        ('h("p",{class:"hint"},"讀不到設定，稍後再試。")))});',
         'h("p",{class:"hint"},e.say||"讀不到設定，稍後再試。"),btn("再試一次",()=>xlStart())))});xlStart();'),
        ("/* ---------- 開始 ---------- */", LAST_DOOR_JS + "/* ---------- 開始 ---------- */"))


def diary():
    """App 版的小日記整頁。"""
    html = line_control_page.DIARY_PAGE
    ask = _between(html, ' const r=await fetch("/panel/api/diary"', " const D=await r.json(),")
    return _swap(
        html,
        ('const key=new URLSearchParams(location.hash.slice(1)).get("k")||"";\n', DIARY_BRIDGE),
        (ask, ""), ("</style></head>", "body{padding:var(--sp-page-x)}\n</style></head>"),
        (" const D=await r.json(),", ' const D=(await xlData("panel_diary",{day:day||"",version:version||null})).data,'),
        ('load().catch(()=>{document.getElementById("text").textContent="讀不到，稍後再試。"});',
         'load().catch(e=>{document.getElementById("text").textContent=e.say||"讀不到，稍後再試。"});'))


@functools.lru_cache(maxsize=None)
def built(name):
    """(頁面, 版本)。開著的時候程式不會變，組一次就好。"""
    html = diary() if name == "diary" else panel()
    return html, hashlib.sha256(html.encode()).hexdigest()[:16]


class Pages:
    """panel_* 六支。hooks（app.app_panel 給）：state()、status()、act(op, value)、diary(day, version)、pet_chats(n, bubbles)、known(op)。"""

    def __init__(self, hooks):
        self.hooks = hooks

    async def panel_page(self, want):
        html, version = await asyncio.to_thread(built, want["name"])
        return {"version": version, **({} if want["have"] == version else {"html": html})}

    async def _state(self):
        return await self.hooks["state"]()

    async def panel_state(self, _want):
        return {"data": await self._state()}

    async def panel_status(self, _want):
        return {"data": await self.hooks["status"]()}

    async def panel_act(self, want):
        op, value = want["op"], want["value"]
        stopped = app_locks.check(op, self.hooks["known"])
        if stopped:
            why, say = stopped
            return fail(why, say) if say else fail(why)
        try:
            said = await self.hooks["act"](op, value)
        except (ValueError, TypeError):
            return fail("bad_request")
        try:
            state = await self._state()
        except Exception:  # noqa: BLE001 - 已經做好了，只是重讀失敗：不能說成沒做，他會再按一次
            state = None
        return {"data": {"state": state, "preview" if op == "morning_now" else "notice": said}}

    async def panel_diary(self, want):
        return {"data": await asyncio.to_thread(self.hooks["diary"], want["day"], want["version"])}

    async def panel_pet_chats(self, want):
        return {"data": await asyncio.to_thread(self.hooks["pet_chats"], want["n"], want["bubbles"])}

    def asks(self):
        return {name: getattr(self, name) for name in ("panel_page", "panel_state", "panel_status", "panel_act",
                                                       "panel_diary", "panel_pet_chats")}
