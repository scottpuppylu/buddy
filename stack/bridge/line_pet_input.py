"""桌寵右鍵「跟夥伴說話」開的小輸入框。

- 由 bridge 用 pythonw 開（沒有主控台視窗）；網址和權杖從環境變數拿，不寫檔、不印。
- 最上層、放右下角；Enter 送出、Esc 或關閉鈕取消。送出後就關，回覆由 bridge 放到桌寵泡泡。
- 打的字只送到本機 bridge（127.0.0.1），這裡不留任何紀錄。
"""
import json
import os
import urllib.request

from her_name import HER

LIMIT = 500


def send(url, token, text, timeout=5):
    """POST 到 bridge 的 /pet/chat；成功回 True。"""
    data = json.dumps({"text": text}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(f"{url.rstrip('/')}/pet/chat", data=data, method="POST",
                                     headers={"content-type": "application/json", "x-pet-token": token})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310  # 只連本機
            return bool(json.loads(response.read() or b"{}").get("ok"))
    except (OSError, ValueError):
        return False


def main():
    import tkinter as tk  # noqa: PLC0415 - 測試只測 send，不開視窗

    url, token = os.environ.get("BUDDY_PET_URL", ""), os.environ.get("BUDDY_PET_TOKEN", "")
    if not url.startswith("http://127.0.0.1") or not token:
        return 1
    root = tk.Tk()
    root.title(f"跟{HER}說話")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    width, height = 380, 76
    x = root.winfo_screenwidth() - width - 24
    y = root.winfo_screenheight() - height - 120
    root.geometry(f"{width}x{height}+{x}+{y}")
    hint = tk.Label(root, text="Enter 送出．Esc 取消", fg="#666666")
    hint.pack(anchor="w", padx=8, pady=(6, 0))
    entry = tk.Entry(root, width=48)
    entry.pack(fill="x", padx=8, pady=6)

    def submit(_event=None):
        text = " ".join(entry.get().split())[:LIMIT]
        if not text:
            root.destroy()
            return
        if send(url, token, text):
            root.destroy()
        else:
            hint.config(text=f"送不出去（{HER}的服務沒開？）Esc 關閉", fg="#b00020")

    entry.bind("<Return>", submit)
    root.bind("<Escape>", lambda _event: root.destroy())
    root.after(50, lambda: (root.focus_force(), entry.focus_set()))
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
