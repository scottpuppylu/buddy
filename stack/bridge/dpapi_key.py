"""用 Windows DPAPI（目前使用者）包一把 32 位元組的金鑰，包好的才寫進檔案。

開頭的標記和錯誤訊息不能改：已經存在的金鑰檔要照樣解得開。換一個 Windows 帳號或重灌系統就解不開。
不是 Windows 時退回不包（檔案權限由寫檔的人設 0600）。這裡不寫檔、不記 log、不印金鑰。
"""
from __future__ import annotations

import sys

KEY_BYTES = 32
_DPAPI_TAG = b"DPAPI1:"  # 金鑰檔開頭：DPAPI 保護過的
_RAW_TAG = b"RAW1:"  # 金鑰檔開頭：非 Windows 的退路（0600 檔）


def _dpapi(data, protect):
    """用 Windows DPAPI（目前使用者）保護或解開一段資料。"""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(bytes(data), len(data))
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    out = Blob()
    if protect:
        fn = crypt32.CryptProtectData
        fn.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.POINTER(Blob), ctypes.c_void_p,
                       ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        fn.restype = wintypes.BOOL
        ok = fn(ctypes.byref(source), "wrapped key", None, None, None, 0x1, ctypes.byref(out))
    else:
        fn = crypt32.CryptUnprotectData
        fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob), ctypes.c_void_p,
                       ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        fn.restype = wintypes.BOOL
        ok = fn(ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(out))  # 0x1：不跳視窗
    if not ok:
        raise OSError(f"DPAPI {'protect' if protect else 'unprotect'} failed ({ctypes.GetLastError()})")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def _wrap_key(key):
    if sys.platform == "win32":
        return _DPAPI_TAG + _dpapi(key, True)
    return _RAW_TAG + key


def _unwrap_key(data):
    if data.startswith(_DPAPI_TAG):
        key = _dpapi(data[len(_DPAPI_TAG):], False)
    elif data.startswith(_RAW_TAG):
        key = data[len(_RAW_TAG):]
    else:
        raise ValueError("unknown wrapped key file format")
    if len(key) != KEY_BYTES:
        raise ValueError("wrapped key has the wrong length")
    return key
