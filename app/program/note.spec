# PyInstaller 6, two independent one-folder programs. tools/build.py calls this and adds app/ afterwards.
import json
import os
from pathlib import Path

here,work = Path(SPECPATH),Path(os.environ["NOTE_WORK"])
facts = json.loads((work/"facts.json").read_text(encoding="utf-8"))
common = dict(console=False,upx=False,exclude_binaries=True,icon=str(here.parent/"web/img/icon.ico"),
              version=str(work/"version.txt"))
unused = ["tkinter","PIL._avif","PIL.AvifImagePlugin","PIL._imagingcms","PIL._imagingft","PIL._imagingtk","PIL.ImageTk",
          "numpy","setuptools","pip","_pyrepl","pydoc_data"]

server = Analysis([str(here/"note.py")],hiddenimports=facts["modules"],excludes=unused)
# utf8: the calculator was measured with it, and a Korean or Japanese Windows must read its files the same way
server_exe = EXE(PYZ(server.pure),server.scripts,[("X utf8=1",None,"OPTION")],name="ComboServer",
                 contents_directory="_internal",**common)
COLLECT(server_exe,server.binaries,server.datas,upx=False,name="server")

launcher = Analysis([str(here/"launcher.py")],excludes=unused+["ssl","_ssl","_hashlib","PIL"])
launcher_exe = EXE(PYZ(launcher.pure),launcher.scripts,[("X utf8=1",None,"OPTION")],name=facts["name"],
                   contents_directory="_launcher",**common)
COLLECT(launcher_exe,launcher.binaries,launcher.datas,upx=False,name="launcher")
