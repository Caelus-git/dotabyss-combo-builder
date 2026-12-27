"""Stable entry point: starts the version named in current.txt. An update changes that file, never this program.
Kept as in v0.1.2, whose installations go on using their own copy."""
import ctypes
import json
import os
from pathlib import Path
import re
import subprocess
import sys

# broken.start of web/strings.json, as in note.py
BROKEN = "프로그램 파일이 없거나 망가졌어요. 다시 내려받아 같은 폴더에 압축을 풀어 주세요. 저장한 보유 캐릭터와 돌파는 그대로 남아요."
BROKEN_JA = "アプリのファイルが見つからないか、壊れています。もう一度ダウンロードして、同じフォルダーに展開してください。保存した所持キャラと凸数はそのまま残ります。"


def broken():
    """The language as in server/main.py, which may be the damaged part: chosen, or Korean for an older roster, or as Windows itself."""
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home())/"dotabyss-party-note"
    for root in (Path(sys.executable).resolve().parent,local):
        try:
            saved = json.loads((root/"settings.json").read_text(encoding="utf-8-sig"))
        except (OSError,ValueError):
            saved = None
        saved = saved if isinstance(saved,dict) else {}
        if saved.get("lang") in ("ko","ja"):
            return BROKEN if saved["lang"]=="ko" else BROKEN_JA
        if "port" in saved and "lang" not in saved or any((root/n).exists() for n in ("profile.json","profile.bak.json")):
            return BROKEN
    return BROKEN if ctypes.windll.kernel32.GetUserDefaultUILanguage()&0x3ff==0x12 else BROKEN_JA


def launch():
    root = Path(sys.executable).resolve().parent
    ver = (root/"current.txt").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+",ver):
        raise ValueError("current.txt")
    server = root/"versions"/ver/"ComboServer.exe"
    # Do not let the launcher bootloader's DLL directory leak into the new program.
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    env = dict(os.environ,PYINSTALLER_RESET_ENVIRONMENT="1")
    subprocess.Popen([str(server),*sys.argv[1:]],cwd=server.parent,env=env)


if __name__=="__main__":
    try:
        launch()
    except Exception:
        if "--no-browser" not in sys.argv and "NOTE_NO_BROWSER" not in os.environ:      # for tests
            ctypes.windll.user32.MessageBoxW(None,broken(),"Abyss Party Note",16)
        os._exit(1)
