"""裝完看一次：清單上的每個套件都在、版本對、真的匯得進來。setup.ps1 用裝好的那個環境跑它。

  <環境>\\Scripts\\python.exe -I -X utf8 stack\\setup\\verify.py stack\\setup\\requirements.txt
  <環境>\\Scripts\\python.exe -I -X utf8 stack\\setup\\verify.py --plugins stack\\setup\\downloads.json

只用標準庫、不寫檔、不連網。全部都好：結束碼 0。有問題：一行一個印出來，結束碼 1。
"""
import importlib
import importlib.metadata
import json
import re
import sys
from pathlib import Path

PIN = re.compile(r"^([A-Za-z0-9._-]+)==(\S+)")
USE = re.compile(r"^# import ([A-Za-z0-9_.]+)：")


def problems(path):
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        pin, use = PIN.match(line), USE.match(line)
        try:
            if pin:
                have = importlib.metadata.version(pin[1])
                if have != pin[2]:
                    out.append(f"{pin[1]} 是 {have}，要 {pin[2]}")
            elif use:
                importlib.import_module(use[1])
        except importlib.metadata.PackageNotFoundError:
            out.append(f"{pin[1]} 沒有裝")
        except Exception as error:  # noqa: BLE001 - 匯不進來的原因很多種（缺 DLL、檔案壞掉），照實說
            out.append(f"{(use or pin)[1]} 打不開（{type(error).__name__}：{error}）")
    return out


def plugin_problems(path):
    """downloads.json 裡有寫 version 的是引擎外掛：放好了、名字和版本就是那一個（xl_host 啟動前也看這個檔）。"""
    out, root = [], Path(path).resolve().parents[2]
    for item in json.loads(Path(path).read_text(encoding="utf-8"))["items"]:
        if "version" not in item:
            continue
        folder = root / item["to"]
        try:
            data = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            out.append(f"{folder.name} 沒有裝好（{type(error).__name__}）")
            continue
        if (data.get("name"), data.get("version")) != (folder.name, item["version"]):
            out.append(f"{folder.name} 是 {data.get('version')}，要 {item['version']}")
    return out


if __name__ == "__main__":
    plugins = sys.argv[1:2] == ["--plugins"]
    found = [row for name in sys.argv[1 + plugins:] for row in (plugin_problems if plugins else problems)(name)]
    print("\n".join(found))
    sys.exit(1 if found else 0)
