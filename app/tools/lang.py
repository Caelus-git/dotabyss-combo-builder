"""web/ja/ from lang_ja/, where the texts are written and checked. python tools/lang.py [--check]"""
import json
from pathlib import Path
import subprocess
import sys

NEXT = Path(__file__).resolve().parents[1]
SOURCE = NEXT/"lang_ja"
NAMES = ("strings","characters","equipment","releases")


def text(name):
    return json.dumps(json.loads((SOURCE/f"{name}.ja.json").read_text(encoding="utf-8")),ensure_ascii=False,indent=1)+"\n"


def problems():
    """What keeps a build from being made: a Korean text that changed since it was translated, or an old copy."""
    done = subprocess.run([sys.executable,"-B","-X","utf8",str(SOURCE/"check.py")],capture_output=True,text=True,encoding="utf-8")
    rows = [done.stdout+done.stderr] if done.returncode else []
    return rows+[f"web/ja/{n}.json is not the one of lang_ja" for n in NAMES
                 if not (NEXT/f"web/ja/{n}.json").is_file() or (NEXT/f"web/ja/{n}.json").read_text(encoding="utf-8")!=text(n)]


if __name__=="__main__":
    if "--check" not in sys.argv:
        (NEXT/"web/ja").mkdir(exist_ok=True)
        for n in NAMES:
            (NEXT/f"web/ja/{n}.json").write_text(text(n),encoding="utf-8",newline="\n")
    rows = problems()
    print("\n".join(rows) or "ok")
    sys.exit(bool(rows))
