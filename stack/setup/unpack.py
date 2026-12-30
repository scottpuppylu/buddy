"""解開 .tgz 裡指定的幾個檔。setup.ps1 用：Windows 內建的只會解 .zip。

  python -I -X utf8 stack\\setup\\unpack.py 壓縮檔 放哪 檔名 [檔名…]

檔名從壓縮檔的第一層資料夾（npm 的都叫 package）裡面算起。只寫列到的檔，其他的不解；少一個就停。
內容對不對由 setup.ps1 比雜湊，這裡不管。只用標準庫、不連網。
"""
import sys
import tarfile
from pathlib import Path


def unpack(archive, folder, names):
    with tarfile.open(archive, "r:gz") as tar:
        inside = {member.name.partition("/")[2]: member for member in tar if member.isfile()}
        for name in names:
            if name not in inside:
                raise SystemExit(f"壓縮檔裡沒有 {name}")
            target = Path(folder) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tar.extractfile(inside[name]).read())


if __name__ == "__main__":
    unpack(sys.argv[1], sys.argv[2], sys.argv[3:])
