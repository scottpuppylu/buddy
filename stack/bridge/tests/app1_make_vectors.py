"""產生 tests/app1_vectors.json。重跑會換一批金鑰和亂數；平常不用跑，手機端照現有的檔案測。
用法（stack/bridge 底下）：python -X utf8 -m tests.app1_make_vectors <輸出檔>
金鑰全是測試用的，和正式環境無關。"""
import json
import sys
from pathlib import Path

import app_crypto as ac


def build():
    pair_key, key, other = ac.new_key(), ac.new_key(), ac.new_key()
    device, code = "d.TESTdevice000001", "TESTcode00000001"
    install, jti = "6f1c2a52-7d0e-4c58-9a53-1d6f0a3b9c11", "0b7a5f0e-3a44-4d0e-8f57-5f0f6b1f2a01"
    address = "https://example-words.trycloudflare.com"

    def case(name, with_key, kid, typ, path, payload, expect=True, token=None, why=""):
        token = token or ac.seal(with_key, kid, typ, path, payload, jti)
        return {"name": name, "key": ac.b64(with_key), "kid": kid, "typ": typ, "htu": path, "jti": jti,
                "token": token, "ok": expect, **({"payload": payload} if expect else {"why": why})}

    message = {"id": "2f0d8a3e-91b7-4a38-8a0c-0f4f8f4fd001", "text": "明天要去看牙 😖\n記得提醒我", "quote": None,
               "files": [], "sent_at": 1797600000}
    item = {"seq": 123, "key": "xlh-app-1:0", "role": "her", "kind": "reply", "request_id": "xlh-app-1",
            "text": "剛剛看到一隻很胖的貓", "part": 0, "total": 2, "files": [], "at": 1797600000,
            "actions": [{"type": "approve", "label": "✅ 照這樣做", "token": "0a1b2c3d"}]}
    events = {"box": "TESTbox1", "items": [item], "more": False, "last_seq": 123, "typing": False, "addr": None}
    good = [
        case("pair 請求", pair_key, "pair." + code, ac.REQUEST, "/app/v1/pair", {"install": install, "device": "Pixel 8"}),
        case("pair 回應", pair_key, "pair." + code, ac.RESPONSE, "/app/v1/pair",
             {"device_id": device, "key": ac.b64(key), "box": "TESTbox1", "last_seq": 120}),
        case("messages 請求", key, device, ac.REQUEST, "/app/v1/messages", message),
        case("messages 回應", key, device, ac.RESPONSE, "/app/v1/messages", {"ok": True, "duplicate": False, "seq": 121}),
        case("events 回應", key, device, ac.RESPONSE, "/app/v1/events", events),
        case("換網址", key, device, ac.ADDRESS, "addr", {"url": address, "n": 5}),
    ]
    # 第二輪加的，排在最後面：前面的順序不動
    guard = {"id": "7d9f2b64-5c1e-4b7a-9f10-2a6e8c3d4b55", "last_at": 1797600000,
             "counts": {"bad_response": 2, "bad_pair_link": 0, "bad_addr_link": 1, "bad_item": 3}}
    asked = {"box": "TESTbox1", "after": 120, "wait": 25, "typing": False, "addr_n": 3}
    more = [
        case("events 請求（帶 guard）", key, device, ac.REQUEST, "/app/v1/events", {**asked, "guard": guard}),
        case("events 回應（帶 guard_ok）", key, device, ac.RESPONSE, "/app/v1/events",
             {**events, "items": [], "last_seq": 120, "guard_ok": guard["id"]}),
    ]
    sealed = good[2]["token"]
    head, empty, iv, body, tag = sealed.split(".")
    flip = ("B" if body[0] == "A" else "A") + body[1:]
    bad = [
        case("密文改一個字", key, device, ac.REQUEST, "/app/v1/messages", None, False,
             ".".join((head, empty, iv, flip, tag)), "decrypt"),
        case("別把金鑰加的", key, device, ac.REQUEST, "/app/v1/messages", None, False,
             ac.seal(other, device, ac.REQUEST, "/app/v1/messages", message, jti), "decrypt"),
        case("拿 messages 的包當 ack", key, device, ac.REQUEST, "/app/v1/ack", None, False, sealed, "binding"),
        case("拿請求當回應", key, device, ac.RESPONSE, "/app/v1/messages", None, False, sealed, "binding"),
        case("別支手機的包", key, "d.OTHERdevice00001", ac.REQUEST, "/app/v1/messages", None, False, sealed, "binding"),
    ]
    link = ac.pair_link(pair_key, code, [address], "小星")
    forged = ac.seal(other, device, ac.ADDRESS, "addr", {"url": "https://evil.example", "n": 99}, jti)
    old = ac.seal(key, device, ac.ADDRESS, "addr", {"url": "https://old.trycloudflare.com", "n": 4}, jti)
    plain = ac.seal(key, device, ac.ADDRESS, "addr", {"url": "http://example-words.trycloudflare.com", "n": 9}, jti)
    return {
        "note": "測試用金鑰，和正式環境無關。格式見 stack/bridge/APP1_PROTOCOL.md。ok=true 要解得開且等於 payload；ok=false 一律要拒絕。",
        "version": 1,
        "open": good + bad + more,
        "pair_links": [
            {"text": link, "ok": True, "key": ac.b64(pair_key), "code": code, "name": "小星", "addresses": [address]},
            {"text": link.replace("v=1", "v=2"), "ok": False},
            {"text": link.replace("buddy://pair", "dshgo://pair"), "ok": False},
            {"text": link.replace("k=" + ac.b64(pair_key), "k=" + ac.b64(pair_key)[:-4]), "ok": False},
            {"text": "https://example.com/", "ok": False},
        ],
        "address_updates": [
            {"name": "比較新，換", "key": ac.b64(key), "device_id": device, "known_n": 4, "token": good[5]["token"],
             "result": {"url": address, "n": 5}},
            {"name": "同一個號碼重播，不換", "key": ac.b64(key), "device_id": device, "known_n": 5,
             "token": good[5]["token"], "result": None},
            {"name": "舊的重播，不換", "key": ac.b64(key), "device_id": device, "known_n": 5, "token": old, "result": None},
            {"name": "假造的，不換", "key": ac.b64(key), "device_id": device, "known_n": 4, "token": forged, "result": None},
            {"name": "不是 https，不換", "key": ac.b64(key), "device_id": device, "known_n": 4, "token": plain,
             "result": None},
        ],
    }


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(json.dumps(build(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print("ok")
