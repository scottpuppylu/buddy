"""這一輪是誰觸發的：作者記號。

一輪是誰觸發的：
- owner：這一輪只有他的話 → 主 Session、工具全開（工具隨時都能用）。
- other：只有別人的話 → 受限 profile（只有聊天和記憶查詢）。換 profile 由 dsh_service 做（author == "other"）。
- mixed：他的話裡夾著別人的話（引用、群聊最近幾則）；照他的一輪跑。
- unknown：認不出來（id 缺、主人 id 不知道、格式不對）。
身分只用平台 id，不用暱稱（dsh-fish #180 認錯人）。
mixed、unknown 不另外限制工具：不然他一引用別人的話，她就少掉工具。

照抄（MIT，出處見 stack/third_party/NOTICES.md）：
- mochi-fish/fish-sessionless：作者記號 a/m/x 的規則（docs/zh/bridge/routing.md「作者記號」：批次取最嚴、
  認不出的算別人、不看暱稱）。
"""
import logging

LOG = logging.getLogger("line_audience")

AUTHORS = ("owner", "other", "mixed", "unknown")


# ---------- 作者記號 ----------

def _ident(value):
    """平台 id 一律當字串比；空的、不是字串或數字的回 None（認不出）。"""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip()
    return text or None


def _owner_set(event):
    raw = event.get("owner_ids", event.get("owner_id"))
    if isinstance(raw, (str, int)) and not isinstance(raw, bool):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return set()
    return {ident for ident in map(_ident, raw) if ident}


def classify(event) -> str:
    """event（dict）→ "owner"|"other"|"mixed"|"unknown"。

    欄位：
      sender_id    這一輪觸發者的平台 id（LINE userId、Discord user id；桌寵由 bridge 填主人 id）
      owner_ids    他在各平台的 id（字串或清單；也接受 owner_id）
      messages     （可省略）合併成一輪的多則訊息 [{"sender_id": …}, …]；每則的發話者都算觸發者
      context_ids  （可省略）這一輪一起送進去的別人的話的作者 id（引用、群聊最近幾則）；None＝認不出
    暱稱欄位（sender_name 等）一律不看。
    """
    try:
        if not isinstance(event, dict):
            return "unknown"
        owners = _owner_set(event)
        if not owners:
            return "unknown"
        speakers = []
        if "sender_id" in event or not event.get("messages"):
            speakers.append(_ident(event.get("sender_id")))
        for message in event.get("messages") or ():
            speakers.append(_ident(message.get("sender_id")) if isinstance(message, dict) else None)
        # 批次取最嚴（fish-sessionless）：有一則是認得出的別人 → other；有一則認不出 → unknown
        if any(speaker and speaker not in owners for speaker in speakers):
            return "other"
        if not speakers or any(speaker is None for speaker in speakers):
            return "unknown"
        context = event.get("context_ids") or ()
        if isinstance(context, (str, int)):
            context = [context]
        # 夾著的話只要有一句不是他的（含認不出的）就是 mixed
        if any(_ident(author) not in owners for author in context):
            return "mixed"
        return "owner"
    except Exception:  # noqa: BLE001 - 判不出就當 unknown
        LOG.warning("classify failed; treating the turn as unknown", exc_info=True)
        return "unknown"
