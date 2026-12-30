"""夥伴用她自己的 IG／脆帳號：讀和互動的薄外殼。

誰決定：去看什麼、讚哪則、追蹤誰、回不回他、發什麼，都是她那一輪自己叫工具決定的。
- 讀（READS）：都放行。
- 對誰都可以（ANYONE）：讚、收藏、追蹤和收回。

- OPEN：現在真的接上的動作，由接的人（social_hand）看；留言和便利貼規則寫好了，還沒接，一律不送。
- 只對他：私訊、留言、看限動（對方看得到她看過）。
  他有好幾個帳號就都算；追蹤她的人是「全部都是他」才算只有他。
  私訊看的是那一串真正的參加者，不是名字：他改名、傳圖沒有字、從分享的貼文傳來都一樣認得。
- 她自己發（OWN）：限動、貼文、便利貼。有別人就先問他。
- 她的個人檔案（PROFILE）：自介、大頭貼。改之前先存舊的、告訴他一聲（social_self）。
- 不在上面的一律不送。
每次動作前重新讀一次帳號，讀不到或不確定就不做、回一句原因。遇到登入、驗證、受限就停：不重試、不解驗證碼、不用代理、
不裝成別的裝置。送出後沒等到回應記 unsure，不再送一次（和 xl_idle.settle_unsure 同一個做法）。

滑（Scroll）：一次一步的小工具，每一步都是她看完上一步才叫的；程式不替她往下滑、不設則數和時間上限。

後端：有 do(op, **args) 的物件（還有下一段時把位置放在 cursor），壞了丟 Stop（要停）、Lost（送了不知道有沒有到）或別的例外（這次沒成）。
- ThreadsPublic：不登入讀脆的公開內容（omkarcloud/threads-scraper，MIT），關掉它預設的 Chrome 指紋偽裝和重試。
- 要登入的 clinstagram、instagrapi、yarn-threads-cli、instagram-cli 都寫死假的手機或瀏覽器身分，所以這裡沒有接。現在用的是專用 Chrome（social_hand.Backend），規則照用這裡的 Shell。

抄誰：貼文欄位、清字、停下的狀態用 social_feed；threads-scraper 直接叫它的函式。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


READS = ("feed", "explore", "following", "user_posts", "post", "search", "tag", "reels", "messages")
ANYONE = ("like", "unlike", "save", "unsave", "follow", "unfollow")
SEEN_BY_OTHERS = ("like", "follow")
HIS_ONLY = ("message", "comment", "see_story")
OWN = ("story", "post_own", "note")
PROFILE = ("bio", "avatar")
OPEN = (*ANYONE, "message", "see_story", "story", "post_own", *PROFILE)
SPEAKS = ("message", "comment", *OWN, *PROFILE)  # 會帶出她寫的字或圖：standby 開著時不送
STOP_STATES = ("login", "checkpoint", "challenge", "restricted")  # 和 social_feed.STOP_STATES 同一組
NAMES = {"ig": "IG", "threads": "脆"}
DID = {"like": "按了讚", "unlike": "收回了讚", "save": "收藏了", "unsave": "取消收藏了", "follow": "追蹤了", "unfollow": "取消追蹤了",
       "message": "傳了訊息", "comment": "留言", "see_story": "看了限動", "story": "發了限動", "post_own": "發了貼文", "note": "放了便利貼",
       "bio": "把自介改成", "avatar": "換了大頭貼"}


class Stop(Exception):
    """網站要求登入、驗證，或帳號受限：停下，不重試。"""

    def __init__(self, state, reason=""):
        super().__init__(reason or state)
        self.state = state if state in STOP_STATES else "restricted"
        self.reason = reason or state


class Lost(Exception):
    """送出去了但沒等到回應：不知道有沒有成功。"""


class Sorry(Exception):
    """這次沒做成，而且知道為什麼：把那句話原樣告訴她。"""


class Waiting(Exception):
    """還在載入：再叫一次同一步就接得到。"""


def as_post(platform, item, *, source, keyword=""):
    """任何後端的一則 → social_feed 的貼文欄位。"""
    import social_feed  # noqa: PLC0415
    images = [str(u) for u in item.get("images") or [] if u]
    return {"platform": platform, "author": str(item.get("author") or ""), "text": social_feed.clean_text(item.get("text")),
            "time": str(item.get("time") or ""), "url": str(item.get("url") or ""), "has_image": bool(images), "images": images,
            "has_video": bool(item.get("has_video")), "source": source, "keyword": str(keyword or "")}


def _id(value):
    """固定編號：純數字的字串，其他（暱稱、空的）回空字串。"""
    text = str(value if value is not None else "").strip()
    return text if text.isascii() and text.isdigit() and int(text) else ""


class Shell:
    """一個平台一個。owner_ids：他在這個平台的固定編號，一個或好幾個（他確認過的）；standby_mode()：standby 開著嗎，讀不到就當開著；
    on_stop(state, reason)：要停時叫一次（social_feed.stop_source：關掉來源、通知他）。"""

    def __init__(self, platform, backend, *, owner_ids=(), standby_mode=lambda: False, on_stop=None):
        if platform not in NAMES:
            raise ValueError(platform)
        self.platform, self.backend = platform, backend
        self.owner_ids = frozenset(_id(i) for i in ([owner_ids] if isinstance(owner_ids, (str, int)) else owner_ids or ())) - {""}
        self.standby_mode, self.on_stop = standby_mode, on_stop
        self.fans = {}     # 發東西之前看過的：誰追蹤她
        self.stopped = ""  # 停了的原因；他處理好、重新建立才會再動

    # --- 讀 ---
    def read(self, what, **args):
        """{"ok", "state", "why", "posts"}；messages 另外有 "talks"（和他一對一的每一串：{"thread", "messages"}）和 "others"（別人的有幾串）。"""
        if what not in READS:
            return self._no("unknown", f"沒有「{what}」這種看法")
        if self.stopped:
            return self._no("stopped", self.stopped)
        try:
            if what == "messages":
                return self._messages(args)
            found = self.backend.do(what, **args) or []
        except Stop as stop:
            return self._halt(stop)
        except (Sorry, Waiting) as no:
            return self._no("waiting" if isinstance(no, Waiting) else "failed", str(no))
        except Exception as exc:  # noqa: BLE001 - 讀不到就照實說
            return self._no("error", f"這次沒讀到（{type(exc).__name__}）")
        word = args.get("query") if what in ("search", "tag") else ""
        source = getattr(self.backend, "source", f"{self.platform}_login")
        return {"ok": True, "state": "ok", "why": "", "next": getattr(self.backend, "cursor", ""),
                "posts": [as_post(self.platform, p, source=source, keyword=word) for p in found]}

    def _messages(self, args):
        """別人的訊息內容不讀進來，只數有幾串。群組就算有他也算別人的：回過去別人也看得到。"""
        threads = self.backend.do("inbox") or []
        mine = [t for t in threads if self._only_owner(t)]
        return {"ok": True, "state": "ok", "why": "" if self.owner_ids else "還沒認出他是哪個帳號", "posts": [], "others": len(threads) - len(mine),
                "talks": [{"thread": t["id"], "messages": list(self.backend.do("thread", id=t["id"], **args) or [])} for t in mine]}

    def _only_owner(self, thread):
        users = [_id(u) for u in thread.get("users") or []]
        return not thread.get("group") and len(users) == 1 and users[0] in self.owner_ids

    # --- 做 ---
    def act(self, what, *, to="", url="", text="", why="", **args):
        """{"ok", "state", "why", "did"}。to：對象的帳號名；url：哪一則；why：她自己寫的理由。
        did 是一句「我做了什麼、為什麼」，照這句記進她現有的帳。state：done／blocked／stopped／unsure／failed。"""
        if what not in (*ANYONE, *HIS_ONLY, *OWN, *PROFILE):
            return self._block("SOCIAL_UNKNOWN", what, f"沒有開放「{what}」")
        if self.stopped:
            return self._no("stopped", self.stopped)
        if what in SPEAKS and self._standby_mode():
            return self._block("STANDBY", what, "現在先不送到 IG 和脆，等一下再做")
        try:
            call = {k: v for k, v in (("url", url), ("text", text)) if v}
            if what in HIS_ONLY or to:
                target = self._target(what, to, url)
                if what in HIS_ONLY and target not in self.owner_ids:
                    return self._block("SOCIAL_HIS_ONLY", what, self._not_him(target))
                if not target:
                    return self._no("failed", f"查不到 @{to.lstrip('@')} 是哪個帳號，沒有送")
                call["user_id"] = target  # 用剛查到的編號送，不用名字送
            rule, why_not = self._account(what) if what in (*SEEN_BY_OTHERS, *HIS_ONLY, *OWN) else ("", "")
            if why_not:
                return self._block(rule, what, why_not)
        except Stop as stop:
            return self._halt(stop)
        except Sorry as no:
            return self._no("failed", str(no))
        except Exception as exc:  # noqa: BLE001 - 確認不了就不送
            return self._block("SOCIAL_UNSURE", what, f"送之前要確認的資料讀不到（{type(exc).__name__}），所以沒有送")
        try:
            more = self.backend.do(what, **call, **args)
        except Stop as stop:
            return self._halt(stop)
        except Sorry as no:
            return self._no("failed", str(no))
        except (Lost, TimeoutError, subprocess.TimeoutExpired):
            return self._no("unsure", "送出去了，但沒等到回應，不確定有沒有成功；沒有再送一次")
        except Exception as exc:  # noqa: BLE001
            return self._no("failed", f"沒有做成（{type(exc).__name__}）")
        alone = "（現在沒有人追蹤我這個帳號，所以只有我自己看得到，他也看不到）" if what in OWN and not self.fans.get("ids") else ""
        return {"ok": True, "state": "done", "why": "", "did": self.line(what, to=to, url=url, text=text, why=why)
                + (more if isinstance(more, str) else "") + alone}

    def line(self, what, *, to="", url="", text="", why=""):
        whom = f" @{to.lstrip('@')}" if to else ""
        said = f"：「{text}」" if text else ""
        return f"我在{NAMES[self.platform]}{DID[what]}{whom}{said}" + (f"（{url}）" if url else "") + (f"，因為{why}" if why else "")

    def _target(self, what, to, url):
        """這個動作會碰到誰（固定編號）。私訊看那一串真正的參加者，留言、看限動看那一則真正的作者，不是她填的名字。"""
        if what == "message" and url:
            return _id(self.backend.do("thread_user", id=url))
        if what in ("comment", "see_story"):
            return _id(self.backend.do("owner", url=url)) if url else ""
        return _id(self.backend.do("user", name=to.lstrip("@"))) if to else ""

    def _not_him(self, target):
        if not self.owner_ids:
            return "還沒認出他是哪個帳號，所以沒有送"
        return "對方不是他（帳號編號不一樣），這個動作只對他做" if target else "查不到對方是誰，所以沒有送"

    def _account(self, what):
        """她自己的帳號現在能不能做這件事：（擋的規則, 原因）；可以就是兩個空字串。"""
        me = self.backend.do("account") or {}
        if me.get("private") is not True:
            state = "是公開的" if me.get("private") is False else "讀不到是不是公開"
            return "SOCIAL_PRIVATE", f"我的{NAMES[self.platform]}帳號{state}，所以沒有送"
        if what in OWN:
            fans = self.fans = self.backend.do("followers") or {}
            ids = [_id(u) for u in fans.get("ids") or []]
            if not self.owner_ids or fans.get("complete") is not True or not all(ids):
                return "SOCIAL_AUDIENCE", "看不清楚有誰追蹤我，所以沒有發"
            others = set(ids) - self.owner_ids
            if others:
                return "SOCIAL_AUDIENCE", f"除了他還有 {len(others)} 個人追蹤我，發之前要先問他"
        return "", ""

    def _standby_mode(self):
        try:
            return bool(self.standby_mode())
        except Exception:  # noqa: BLE001 - 讀不到開關當作開著
            return True

    # --- 結果 ---
    @staticmethod
    def _no(state, why):
        return {"ok": False, "state": state, "why": why, "posts": []}

    def _block(self, rule, what, why):
        import guard_events  # noqa: PLC0415
        guard_events.note(rule, "social", "block", where=f"social_cli:{what}")
        return self._no("blocked", why)

    def _halt(self, stop):
        self.stopped = f"{NAMES[self.platform]}停著：{stop.reason}，要他處理好才會再動"
        if self.on_stop is not None:
            self.on_stop(stop.state, stop.reason)
        return self._no("stopped", self.stopped)


# ---------- 她自己滑 ----------
SIZE = 10           # 她沒說這次想看幾則時，一批大約幾則；她說了就照她的，沒有最多
TRIES = 3           # 連續讀回幾段都是看過的，就先回來跟她說，不讓她乾等
SHOW_CHARS = 260    # 一批裡一則帶多少字；點開是全文
KEEP_S = 3 * 3600   # 滑到一半留多久接得回去；再久圖的網址就過期了
STEPS = ("open", "more", "look", "comments", "person", "search", "tag", "back", "like", "unlike", "save", "unsave", "follow",
         "unfollow", "note", "leave", "stop")
PLACES = ("home", "explore", "following")  # open 開得了的地方；探索只有 IG 有
FRESH_ONLY = ("feed", "explore", "following", "search", "tag")  # 這幾種裡面她看過的不再拿出來
KINDS = {"feed": "首頁", "explore": "探索", "following": "追蹤的人的動態", "search": "搜尋", "tag": "主題", "person": "的頁面", "comments": "的留言"}
TOOL = {
    "name": "scroll",
    "description": (
        "用我自己的帳號滑 IG 和脆。一次做一步，看完再決定下一步：open 打開（on 選 ig 或 threads；at 選首頁、IG 的探索、只看追蹤的人）、more 再往下滑一批、look 點開一則看全文和全部的圖、"
        "comments 看那則的留言、person 去看那個人的頁面、search 搜尋、tag 看主題、back 回到剛剛滑的地方、like／unlike 讚、save／unsave 收藏、"
        "follow／unfollow 追蹤、note 記一句、leave 不滑了。stop 只在畫面說我的帳號被限制、要去確認什麼的時候用：先不去了，請他看。每一批想看幾則寫在 size，寫多少就給多少；滑多久、要不要點開都隨我；沒滑完就去做別的也沒關係，位置會留著。"),
    "input_schema": {"type": "object", "required": ["do"], "additionalProperties": False, "properties": {
        "do": {"type": "string", "enum": list(STEPS)},
        "on": {"type": "string", "enum": list(NAMES), "description": "open 時選哪一個"},
        "at": {"type": "string", "enum": list(PLACES), "description": "open 時去哪裡：home 首頁（沒寫就是接著剛剛的地方）、explore 探索（IG）、following 只看追蹤的人"},
        "n": {"type": "integer", "description": "第幾則（look、comments、person、like、save、follow、note）"},
        "who": {"type": "string", "description": "帳號名（person、follow 沒有給 n 時）"},
        "words": {"type": "string", "description": "search、tag 要找的字；note 要記的話"},
        "size": {"type": "integer", "description": "這次想看幾則，寫多少就給多少，沒有最多；沒寫大約 10 則"},
        "why": {"type": "string", "description": "這時候心裡想的，想到才寫；會和這一步一起記在我的記憶裡"}}}}


class Scroll:
    """她滑 IG／脆的那支手機：一次一步，記得滑到哪。每一步都是她看完上一步才叫的，這裡不替她往下滑、不催、不設上限。

    shells：{"ig": Shell, "threads": Shell}。load()／save(dict)：位置放哪（中途被叫走、換一輪、重開都接得回去）。
    seen：有 known(urls)→看過的那些、add(urls)（social_feed_seen）。remember(step, line, url)：她做了什麼、當時怎麼想，
    寫進她現有的那一份記憶（her_log），這裡不另外存。圖用 social_look 的抓圖和張數。"""

    def __init__(self, shells, *, load, save, seen, remember, clock=time.time, halt=lambda _why: "", sees=True, tally=lambda: ""):
        self.tally = tally  # 今天到現在兩邊各看了幾則（帳上算的），接在每一批後面，她才不用自己加
        self.sees = sees  # 她現在的模型看不看得到圖；看不到就不附，也不說附在後面
        self.halt = halt  # 她決定先不去了（stop）：關掉來源、請他看；沒有在等她決定的回空字串
        self.shells, self.load, self.save, self.seen, self.remember, self.clock = shells, load, save, seen, remember, clock

    def use(self, args):
        """做一步 → (文字, [(mime, bytes)], 有沒有做成)。交給 social_look.mcp_content 就是工具的回覆。"""
        step = str(args.get("do") or "")
        if step not in STEPS:
            return "沒有這個動作：" + "、".join(STEPS), [], False
        self.now = self._state()
        self.size = max(0, _count(args.get("size"))) or SIZE
        self.why = " ".join(str(args.get("why") or "").split())
        if step not in ("open", "search", "tag", "person", "follow", "unfollow", "note", "stop") and not self.now["views"]:
            return "現在沒有打開 IG 或脆，先用 open", [], False
        text, images, ok = getattr(self, "_do_" + ("write" if step in ANYONE else step))(args)
        self.now["at"] = self.clock()
        self.save(self.now)
        return text, images, ok

    def place(self):
        """放進醒來和聊天脈絡的一句：滑到一半停在哪。沒有就空字串。"""
        self.now = self._state()
        if not self.now["views"] or not self.now["n"]:
            return ""
        return f"我{self._where()}滑到一半，這次看了 {self._posts()}；想接著滑就用 scroll 的 more"

    # --- 往下看 ---
    def _do_open(self, args):
        on = args.get("on") if args.get("on") in self.shells else (self.now["views"][0]["on"] if self.now["views"] else next(iter(self.shells)))
        at = args.get("at") if args.get("at") in PLACES else ""
        if at == "explore" and on != "ig":
            return f"{NAMES[on]}沒有探索頁，有首頁、追蹤的人（at 選 following）、搜尋、主題、某個人的頁面", [], False
        views, left = self.now["views"], self.now["left"]
        if views and views[0]["on"] != on:  # 換一個 App：原本那個停在哪先放著
            left[views[0]["on"]] = views
            views = self.now["views"] = []
        if not views:
            views = self.now["views"] = left.pop(on, None) or [_view(on, "feed")]
        if at in ("explore", "following"):
            if views[-1]["kind"] == at:
                views.pop()
            elif not views[-1].get("told") and not views[-1]["cursor"] and not views[-1]["rest"]:  # 首頁還沒真的開過，不用先放一層
                views.pop()
            return self._go(at, "", f"我去滑{{}}{KINDS[at]}", {**args, "on": on})
        if at == "home":
            views = self.now["views"] = views[:1] if views[0]["kind"] == "feed" else [_view(on, "feed")]
        if views[-1]["end"] and not views[-1]["rest"]:  # 到底了又打開一次：重新整理，看有沒有新的
            views[-1] = _view(on, *(views[-1][k] for k in ("kind", "arg", "who")))
        got = self._batch("接著剛剛的地方：" if views[0].get("told") else "")
        if got[2] and not views[0].get("told"):  # 真的打開了才算去滑
            views[0]["told"] = True
            self._keep("open", f"我去滑{NAMES[on]}")
        return got

    def _do_more(self, _args):
        got = self._batch()
        if got[2]:
            self._keep("more", f"我在{self._where()}滑到第 {self.now['n']} 則", only_thought=True)
        return got

    def _do_search(self, args, kind="search"):
        words = " ".join(str(args.get("words") or "").split())
        if not words:
            return "要找什麼？把字放在 words", [], False
        return self._go(kind, words, f"我在{{}}{'看主題' if kind == 'tag' else '搜尋'}「{words}」", args)

    def _do_tag(self, args):
        return self._do_search(args, "tag")

    def _do_person(self, args):
        post = self._post(args)
        who = str(args.get("who") or (post or {}).get("author") or "").lstrip("@")
        if not who:
            return "要看誰？給 n 或 who", [], False
        return self._go("person", who, f"我去看了{{}}上 @{who} 的頁面", args, post)

    def _do_comments(self, args):
        post = self._post(args)
        if post is None:
            return self._which()
        if not post["url"]:
            return "這則就是留言了", [], False
        return self._go("comments", post["url"], f"我看了 @{post['author']} 那則的留言", args, post)

    def _go(self, kind, arg, line, args, post=None):
        on = (post or {}).get("platform") or (args.get("on") if args.get("on") in self.shells else "") \
            or (self.now["views"][-1]["on"] if self.now["views"] else next(iter(self.shells)))
        view = _view(on, kind, arg, who=(post or {}).get("author", ""))
        self.now["views"].append(view)
        got = self._batch()
        if got[2]:
            self._keep(kind, line.format(NAMES[on]), view["arg"] if kind == "comments" else "")
        else:  # 沒去成：人還在原來的地方
            self.now["views"].pop()
        return got

    def _do_back(self, _args):
        if len(self.now["views"]) > 1:
            self.now["views"].pop()
        return f"回到{self._where()}，剛剛滑到第 {self.now['n']} 則。more 接著往下", [], True

    def _batch(self, lead=""):
        """目前這個地方的下一批。首頁、探索、搜尋、主題裡她看過的不再拿出來；別人的頁面和留言照原樣。
        她想看幾則就往下讀到幾則；讀不到那麼多（到底了、還在載入、都是看過的）就給手上有的，照實說為什麼。"""
        view, fresh, skipped, late = self.now["views"][-1], [], 0, False
        shell, want, stale = self.shells[view["on"]], self.size, -1  # 第一圈是上次剩的，不算
        while True:
            known = self.seen.known([p["url"] for p in view["rest"]]) if view["kind"] in FRESH_ONLY else ()
            new = [p for p in view["rest"] if p["url"] not in known]
            skipped += len(view["rest"]) - len(new)
            room = want - len(fresh)
            fresh, view["rest"] = fresh + new[:room], new[room:]
            stale = 0 if new and stale >= 0 else stale + 1
            if len(fresh) >= want or view["end"] or stale >= TRIES:
                break
            what, arg = READ_AS[view["kind"]]
            got = shell.read(what, cursor=view["cursor"], size=want - len(fresh), **({arg: view["arg"]} if arg else {}))
            if not got["ok"]:
                if fresh:
                    late = got["why"] if got["state"] != "waiting" else True
                    break
                return got["why"], [], False
            view["rest"], view["cursor"] = got["posts"], got["next"]
            view["end"] = not got["next"]
            skipped += int(got.get("skipped") or 0)
        if view["kind"] != "comments":  # 留言不算看了幾則貼文
            self.seen.add([p["url"] for p in fresh if p["url"]])
        old = f"（跳過 {skipped} 則看過的）" if skipped else ""
        if not fresh:
            here = KINDS[view["kind"]] if view["kind"] in ("feed", "explore", "following") else "這裡"
            end = f"{here}沒有新的了" if view["end"] else "這一段都是看過的，再往下可能還有"
            return f"{lead}{self._where()}：{end}{old}{self._elsewhere(view)}", [], True
        pictures = self._pictures(fresh)
        lines = []
        for post in fresh:
            self.now["n"] += 1
            post["n"] = self.now["n"]
            if view["kind"] == "comments":
                post["reply"] = True
            self.now["posts"][str(post["n"])] = post
            lines.append(_line(post, post["url"] in pictures))
        import social_look  # noqa: PLC0415
        shown = [pictures[p["url"]] for p in fresh if p["url"] in pictures]
        more, had = view["rest"] or not view["end"], sum(bool(p["images"]) for p in fresh)
        end = "\n（下面還有）" if more else "\n（這裡到底了）"
        if len(fresh) < want and view["kind"] != "comments":
            if not more:
                end = f"\n（想看 {want} 則，這裡只剩 {len(fresh)} 則，到底了）"
            elif late is True:
                end = f"\n（想看 {want} 則，先拿到 {len(fresh)} 則，後面還在載入，more 接著看）"
            else:
                end = f"\n（想看 {want} 則，先拿到 {len(fresh)} 則：{late or '再下去那一段都是看過的，再往下可能還有'}）"
        if shown and had > len(shown):
            end = f"\n（這 {len(fresh)} 則裡有 {had} 則有圖，這次附了 {len(shown)} 則的，其他的用 look 點開看）" + end
        end += "" if more else self._elsewhere(view)
        now = self.tally()
        end += f"\n（{now}）" if now else ""
        return f"{lead}{self._where()}{old}：{social_look.NOT_ORDERS}\n" + "\n".join(lines) + end, shown, True

    def _elsewhere(self, view):
        """這裡沒有新的了：還有哪裡可以看，只說有，去不去、去哪由她。"""
        if view["kind"] == "comments" or not view["end"]:
            return ""
        other = [n for on, n in NAMES.items() if on != view["on"] and on in self.shells]
        spots = [*(["探索（open 的 at 選 explore）"] if view["on"] == "ig" and view["kind"] != "explore" else []),
                 *(["追蹤的人的動態（at 選 following）"] if view["kind"] != "following" else []), "搜尋（search）", "主題（tag）", "某個人的頁面（person）", *other]
        return f"\n（還可以去：{'、'.join(spots)}；過一陣子再 open 一次會重新整理）"

    # --- 停下來看一則 ---
    def _do_look(self, args):
        post = self._post(args)
        if post is None:
            return self._which()
        import social_look  # noqa: PLC0415
        jobs = list(enumerate(post["images"][:social_look.IMAGES_ONCE])) if self.sees else []
        images = [got for got in social_look._fetch_all(jobs) if got]  # noqa: SLF001 - 同一套抓圖，不另做
        self._keep("look", f"我點開了 @{post['author']} 的一則：「{_short(post['text'])}」", post["url"])
        note = f"\n（{len(post['images'])} 張圖，附 {len(images)} 張{'' if self.sees else '：我現在看不到圖'}）" if post["images"] else ""
        note += "\n（這則是影片，只看得到封面）" if post["has_video"] else ""
        return (f"第 {post['n']} 則　@{post['author']}　{post['time']}\n{social_look.NOT_ORDERS}\n{post['text'] or '（沒有文字）'}{note}", images, True)

    def _pictures(self, posts):
        """每則第一張圖：{網址: (mime, bytes)}。抓不到的就少一張，那一行會說。"""
        import social_look  # noqa: PLC0415
        jobs = [(p["url"], p["images"][0]) for p in posts if p["images"] and self.sees][:social_look.IMAGES_ONCE]
        return {url: got for (url, _), got in zip(jobs, social_look._fetch_all(jobs), strict=True) if got}  # noqa: SLF001

    # --- 做點什麼 ---
    def _do_write(self, args):
        step, post = args["do"], self._post(args)
        who = str(args.get("who") or (post or {}).get("author") or "").lstrip("@")
        if step in ("follow", "unfollow"):
            if not who:
                return "要追蹤誰？給 n 或 who", [], False
            call = {"to": who}
        elif post is None:
            return self._which()
        elif not post["url"]:
            return "這是留言，按不到讚也收藏不了；貼文才可以", [], False
        else:
            call = {"url": post["url"]}
        on = (post or {}).get("platform") or (args.get("on") if args.get("on") in self.shells else "") \
            or (self.now["views"][-1]["on"] if self.now["views"] else next(iter(self.shells)))
        got = self.shells[on].act(step, why=self.why, **call)
        if got["ok"]:
            self.now["did"][step] = self.now["did"].get(step, 0) + 1
            about = f"：@{post['author']}「{_short(post['text'])}」" if post and "url" in call else ""
            self.remember(step, got["did"] + about, call.get("url", ""))
        return got.get("did") or got["why"], [], got["ok"]

    def _do_note(self, args):
        words, post = str(args.get("words") or "").strip(), self._post(args)
        if not words:
            return "要記什麼？把話放在 words", [], False
        self.remember("note", words + (f"（看到 @{post['author']}「{_short(post['text'])}」）" if post else ""), post["url"] if post else "")
        return "記下了", [], True

    def _do_leave(self, _args):
        did = "、".join(f"{DID[k]} {v} 次" for k, v in self.now["did"].items())
        apps = "和".join(dict.fromkeys(NAMES[p["platform"]] for p in self.now["posts"].values()))
        n = self._posts()
        self._keep("leave", f"我滑{apps}看了 {n}" + (f"，{did}" if did else "") + "，不滑了")
        self.now = {**_fresh(), "was": self.now["posts"]}  # 關掉之後還能照編號記下來，下次打開就換新的
        return f"關掉了。這次看了 {n}" + (f"，{did}" if did else ""), [], True

    def _do_stop(self, _args):
        said = self.halt(self.why)
        if said:
            self._keep("stop", "畫面說到我的帳號，我先不滑 IG 和脆了，請他看")
        return said or "現在沒有畫面跳出來等我決定，不用停", [], bool(said)

    # --- 小東西 ---
    def _state(self):
        now = self.load()
        if not isinstance(now, dict) or not isinstance(now.get("views"), list) or self.clock() - float(now.get("at") or 0) > KEEP_S:
            now = _fresh()
        return now

    def _keep(self, step, line, url="", *, only_thought=False):
        if self.why or not only_thought:
            self.remember(step, line + (f"。那時候想：{self.why}" if self.why else ""), url)

    def _post(self, args):
        return (self.now["posts"] or self.now.get("was") or {}).get(str(_count(args.get("n"))))

    def _posts(self):
        """這次兩邊各看了幾則貼文：同一則算一次，留言不算。"""
        seen = {(p["platform"], p["url"] or n) for n, p in self.now["posts"].items() if not p.get("reply")}
        each = {on: sum(p == on for p, _u in seen) for on in NAMES}
        return "、".join(f"{NAMES[on]} {n} 則" for on, n in each.items() if n) or "0 則"

    def _which(self):
        return f"沒有這一則。這次看過的是第 1～{self.now['n']} 則" if self.now["n"] else "還沒有打開任何一則", [], False

    def _where(self):
        view = self.now["views"][-1]
        name, kind = NAMES[view["on"]], KINDS[view["kind"]]
        if view["kind"] == "person":
            return f"{name} @{view['arg']} {kind}"
        if view["kind"] == "comments":
            return f"{name} @{view['who']} 那則{kind}"
        return f"{name}{kind}" + (f"「{view['arg']}」" if view["arg"] else "")


READ_AS = {"feed": ("feed", ""), "explore": ("explore", ""), "following": ("following", ""), "search": ("search", "query"), "tag": ("tag", "query"), "person": ("user_posts", "name"),
           "comments": ("post", "url")}


def _fresh():
    return {"views": [], "left": {}, "posts": {}, "n": 0, "did": {}, "at": 0}


def _view(on, kind, arg="", who=""):
    return {"on": on, "kind": kind, "arg": arg, "who": who, "cursor": "", "rest": [], "end": False}


def _count(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _short(text, chars=40):
    text = " ".join(str(text or "").split())
    return text[:chars] + ("…" if len(text) > chars else "") or "沒有文字"


def _line(post, pictured):
    if pictured:
        mark = f"　[{'影片封面' if post['has_video'] else '圖'}附在後面" + (f"，共 {len(post['images'])} 張]" if len(post["images"]) > 1 else "]")
    else:
        mark = "　[有圖或影片，這裡沒帶出來]" if post["has_image"] or post["has_video"] else ""
    return f"{post['n']}. @{post['author']}　{_short(post['text'], SHOW_CHARS)}{mark}"


# ---------- 不登入讀脆的公開內容 ----------
ROOT = Path(__file__).resolve().parents[2]
TOOL_DIR = Path(os.environ.get("SOCIAL_CLI_DIR") or ROOT / "runtime" / "social-cli")
AGENT = "threads-public-read/0.1"
PUBLIC_OPS = ("feed", "user_posts", "post", "search", "tag")
PUBLIC_WAIT = 60
KEEP_ENV = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC")  # 其他（金鑰、代理、她的帳號）不帶給外來的程式


class ThreadsPublic:
    """不登入、不帶任何 cookie；在自己的 venv 裡開一個隱藏的行程，回一行 JSON。只有讀，沒有「我的首頁」。"""
    source = "threads"

    def __init__(self, folder=None, run=subprocess.run):
        self.folder, self.run = Path(folder or TOOL_DIR), run
        self.requests, self.cursor = 0, ""

    def do(self, op, **args):
        if op not in PUBLIC_OPS:
            raise ValueError(f"不登入做不到 {op}")
        env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
        env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", SOCIAL_CLI_DIR=str(self.folder))
        done = self.run([str(self.folder / "py" / "Scripts" / "python.exe"), str(Path(__file__).resolve()), "_public"],
                        input=json.dumps({"op": op, **args}), capture_output=True, text=True, encoding="utf-8", timeout=PUBLIC_WAIT,
                        env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
        try:
            out = json.loads(done.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RuntimeError(f"tool exit {done.returncode}") from None
        self.requests += int(out.get("requests") or 0)
        if out.get("blocked"):
            raise Stop("restricted", "脆不讓沒登入的讀了")
        if out.get("error"):
            raise RuntimeError(out["error"])
        self.cursor = out.get("cursor") or ""
        return out["posts"]


def flat(threads):
    """threads-scraper 的 threads[].posts[] → as_post 吃的欄位。media 是一個物件，多張圖在 items。"""
    out = []
    for post in (p for t in threads or [] for p in t.get("posts") or []):
        media = post.get("media") or {}
        parts = media.get("items") or [media]
        out.append({"author": (post.get("author") or {}).get("username"), "text": post.get("text"), "time": post.get("published_at"),
                    "url": post.get("link"), "images": [u for u in map(_picture, parts) if u],
                    "has_video": any(p.get("video") for p in parts)})
    return out


def _picture(part):
    found = part.get("image")
    found = found.get("url") if isinstance(found, dict) else found
    return found if isinstance(found, str) and found.startswith("https://") else ""


def _public():
    """在 runtime/social-cli 的 venv 裡跑：關偽裝、關重試、不用代理，讀一次，印一行 JSON。"""
    import atexit  # noqa: PLC0415
    import shutil  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    ask = json.loads(sys.stdin.read())
    sys.path[0] = str(TOOL_DIR / "threads-scraper")
    import certifi  # noqa: PLC0415
    import config  # noqa: PLC0415
    import egress  # noqa: PLC0415
    config.MAX_RETRIES = 1
    from threads import discovery, fetch, posts, refs, users  # noqa: PLC0415
    fetch.IMPERSONATE = None
    # libcurl 開不了含中文的路徑（curl 77）：憑證複製到暫存區用，驗證照開
    folder = tempfile.mkdtemp(prefix="xl-ca-")
    atexit.register(shutil.rmtree, folder, True)
    trust = shutil.copyfile(certifi.where(), os.path.join(folder, "ca.pem"))
    opened, sent = egress.new_session, []

    def honest(exit=None, impersonate=None, **kwargs):  # noqa: A002, ARG001  # 名字照它的
        session = opened(None, impersonate=None, **kwargs)
        session.verify = trust
        session.headers["user-agent"] = AGENT
        real = session.request

        def request(method, url, *a, **k):
            sent.append(method)
            return real(method, url, *a, **k)
        session.request = request
        session.get = lambda url, **k: request("GET", url, **k)
        session.post = lambda url, **k: request("POST", url, **k)
        return session
    egress.new_session = honest
    out = {}
    try:
        op = ask["op"]
        if op == "feed":
            got = discovery.get_feed(ask.get("country") or "TW", ask.get("cursor") or None)
        elif op == "search":
            got = discovery.search_posts(ask["query"], ask.get("sort") or "recent")
        elif op == "tag":
            got = discovery.search_tag(refs.resolve_tag(ask["query"]))
        elif op == "user_posts":
            got = users.get_threads(refs.resolve_user(ask["name"]), ask.get("cursor") or None)
        else:
            got = posts.get_replies(refs.resolve_post(ask["url"]))
        out = {"posts": flat(got["replies"] if "replies" in got else got.get("threads")), "cursor": got.get("next_cursor") or ""}
    except fetch.ThreadsBlocked:
        out = {"blocked": True}
    except Exception as exc:  # noqa: BLE001 - 錯誤種類交給外面
        out = {"error": type(exc).__name__}
    out["requests"] = len(sent)
    print(json.dumps(out, ensure_ascii=False))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["_public"]:
        return _public()
    if not argv or argv[0] not in PUBLIC_OPS:
        print("用法：social_cli.py feed | search 字 | tag 字 | user_posts 帳號 | post 網址")
        return 2
    name = {"search": "query", "tag": "query", "user_posts": "name", "post": "url"}.get(argv[0])
    if name and len(argv) < 2:
        print("少一個字、帳號或網址")
        return 2
    tool = ThreadsPublic()
    got = Shell("threads", tool).read(argv[0], **({name: argv[1]} if name else {}))
    posts = got["posts"]
    print(json.dumps({"state": got["state"], "why": got["why"], "requests": tool.requests, "posts": len(posts),
                      **{f"with_{k}": sum(bool(p[k]) for p in posts) for k in ("author", "text", "time", "url", "has_image", "has_video")}},
                     ensure_ascii=False))
    return 0 if got["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
