"""Entry of the built program. The server and the calculator are shipped as plain files (app/), so a new calculator
replaces files and nothing here. Nothing leaves here as an exception: PyInstaller would show it in a window of its own."""
from contextlib import suppress
import multiprocessing
import json
import os
from pathlib import Path
import sys
import time
import traceback

NAME = "Abyss Party Note"
# broken.start of web/strings.json, which may be the missing file. The same line is in launcher.py
BROKEN = "프로그램 파일이 없거나 망가졌어요. 다시 내려받아 같은 폴더에 압축을 풀어 주세요. 저장한 보유 캐릭터와 돌파는 그대로 남아요."
BROKEN_JA = "アプリのファイルが見つからないか、壊れています。もう一度ダウンロードして、同じフォルダーに展開してください。保存した所持キャラと凸数はそのまま残ります。"
PARTS = ("--check","--worker","--scan","--multiprocessing-fork")        # started by another program, which reads the exit code


def broken():
    """The language as in server/main.py, which may be the damaged part: chosen, or Korean for an older roster, or as Windows itself."""
    import ctypes
    for root in (Path(sys.executable).resolve().parents[2],local_data()):
        saved = None
        with suppress(OSError,ValueError):
            saved = json.loads((root/"settings.json").read_text(encoding="utf-8-sig"))
        saved = saved if isinstance(saved,dict) else {}
        if saved.get("lang") in ("ko","ja"):
            return BROKEN if saved["lang"]=="ko" else BROKEN_JA
        if "port" in saved and "lang" not in saved or any((root/n).exists() for n in ("profile.json","profile.bak.json")):
            return BROKEN
    return BROKEN if ctypes.windll.kernel32.GetUserDefaultUILanguage()&0x3ff==0x12 else BROKEN_JA


def local_data():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home())/"dotabyss-party-note"


def box(text):
    import ctypes
    ctypes.windll.user32.MessageBoxW(None,text,NAME,16)


def failed(exc):
    """One line for the program that started this one, or the log and one sentence for the person who did."""
    if any(a in PARTS for a in sys.argv[1:3]):
        steps = traceback.extract_tb(exc.__traceback__)                 # the kind and the place, never what it says
        last = ([f for f in steps if Path(sys._MEIPASS) in Path(f.filename).parents] or steps)[-1:]
        line = f"{type(exc).__name__} {' '.join(f'{Path(f.filename).name}:{f.lineno}' for f in last)}\n"
        with suppress(OSError):
            os.write(2,line.encode("utf-8"))
        return
    for root in (Path(sys.executable).resolve().parents[2],local_data()):
        try:
            root.mkdir(parents=True,exist_ok=True)
            with (root/"program.log").open("a",encoding="utf-8") as log:
                log.write(time.strftime("%Y-%m-%d %H:%M:%S ERROR start\n")+"".join(traceback.format_exception(exc)))
            break
        except OSError:
            pass
    if "--no-browser" not in sys.argv and "NOTE_NO_BROWSER" not in os.environ:      # for tests: nobody looks at the screen
        box(str(exc) if type(exc).__name__=="Told" else broken())


if __name__=="__main__":
    try:
        multiprocessing.freeze_support()        # a worker process of the calculator never comes further than this
        sys.dont_write_bytecode = True
        sys.path.insert(0,os.path.join(sys._MEIPASS,"app","server"))
        import main
        main.main()
    except Exception as exc:
        failed(exc)
        os._exit(1)
