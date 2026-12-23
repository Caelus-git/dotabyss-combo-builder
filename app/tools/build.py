"""Builds the distributable program into build/. Publishes nothing, downloads nothing, writes nowhere else.

python tools/build.py            everything: checks, programs, app files, licences, check of the result, zip
python tools/build.py --check    only the check of the finished folder
NOTE_BUILD=<folder name>         instead of build/, for a rehearsal beside the real one. Also for tests/test_build.py and test_update.py

build/<name>/                    the folder a user gets
build/DotabyssComboBuilder-<version>-win64.zip and .sha256      what the updater of v0.1.2 looks for
build/build.json, build/files.csv                               size, versions, and the hash of every file
"""
import argparse
import ast
import csv
import hashlib
import html
from importlib.util import find_spec
import json
import marshal
import os
from pathlib import Path
import py_compile
import re
import shutil
import struct
import subprocess
import sys
import time
import zlib
from zipfile import ZIP_DEFLATED, ZipFile

import build_data
import bundle_calc
import lang

NEXT = Path(__file__).resolve().parents[1]
OUT = NEXT/os.environ.get("NOTE_BUILD","build")
WORK = OUT/"work"
RUST = bundle_calc.RESEARCH/"rust_sim/toolchain/share/doc"
FONT = "web/fonts/MaplestoryBold.ttf"
FONT_JA = "web/fonts/MochiyPopOne-Regular.ttf"        # from Google Fonts, unchanged
FONT_JA_SHA = "9e009430e1316c271a5f34759c6b65fc343c4e806f193042528887e7235a92c6"
CONFIG = json.loads((NEXT/"program/update.json").read_text(encoding="utf-8"))
NAME = CONFIG["exe"]             # of the files; the title on the screen is a text
TITLE = json.loads((NEXT/"web/strings.json").read_text(encoding="utf-8"))["app"]["name"]
FOLDER = OUT/NAME
ARCHIVE = OUT/f"DotabyssComboBuilder-{CONFIG['version']}-win64.zip"
LEFT_OUT = {"calculator_fake.json","fake_calculator.py","fake_gear.json","__pycache__"}      # tests only
PLUGINS = ["PIL.PngImagePlugin","PIL.JpegImagePlugin","PIL.WebPImagePlugin","PIL.BmpImagePlugin"]
# Parts of names that must not be in the folder: saved data, pictures of the game, tests, notes of the work.
UNWANTED = re.compile(r"(?i)userdata|samples?(?!_parties)|truth|before|(^|[/_])tests?([/_.]|$)|\.log$|shots?/|screenshot|"
                      r"progress|prompt|profile\.(bak\.)?json|settings\.json|instance\.lock|\.md$")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def modules():
    """Standard library and Pillow modules that the shipped source files import. PyInstaller cannot see those files."""
    sources = [f for f in (NEXT/"server").rglob("*.py") if f.name not in LEFT_OUT]
    own = {f.stem for f in sources}|{"precompute","scan","calc"}
    found = set(PLUGINS)
    for file in sources:
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8-sig"))):
            if isinstance(node,ast.Import):
                found |= {a.name for a in node.names}
            elif isinstance(node,ast.ImportFrom) and node.module and not node.level:
                found.add(node.module)
                found |= {f"{node.module}.{a.name}" for a in node.names}        # from ctypes import wintypes
    def real(name):
        try:
            return find_spec(name) is not None
        except (ImportError,ValueError):
            return False                    # a name inside a module, or not of this system
    return sorted(m for m in found if m.split(".")[0] not in own and m!="__future__" and real(m))


def version_file():
    numbers = tuple(int(n) for n in CONFIG["version"].split("."))+(0,)
    rows = dict(FileDescription=NAME,ProductName=NAME,FileVersion=CONFIG["label"],ProductVersion=CONFIG["label"])
    strings = ",".join(f"StringStruct({k!r},{v!r})" for k,v in rows.items())
    return (f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers},prodvers={numbers},mask=0x3f,flags=0,OS=0x40004,fileType=1,"
            f"subtype=0,date=(0,0)),kids=[StringFileInfo([StringTable('041204B0',[{strings}])]),"
            "VarFileInfo([VarStruct('Translation',[0x412,1200])])])")


def programs():
    bundle_calc.remove(WORK)
    WORK.mkdir(parents=True)
    (WORK/"facts.json").write_text(json.dumps(dict(name=NAME,modules=modules()),ensure_ascii=False),encoding="utf-8")
    (WORK/"version.txt").write_text(version_file(),encoding="utf-8")
    log = WORK/"pyinstaller.log"
    with log.open("w",encoding="utf-8") as f:
        code = subprocess.run([sys.executable,"-B","-X","utf8","-m","PyInstaller","--noconfirm","--clean","--distpath",str(WORK/"dist"),
                               "--workpath",str(WORK/"tmp"),str(NEXT/"program/note.spec")],stdout=f,stderr=f,
                              env=dict(os.environ,NOTE_WORK=str(WORK),PYINSTALLER_CONFIG_DIR=str(WORK/"cache"))).returncode
    if code:
        raise SystemExit(f"PyInstaller failed, see {log}")
    missing = [m for m in modules() if re.search(rf"Hidden import ['\"]{re.escape(m)}['\"] not found",log.read_text(encoding="utf-8"))]
    if missing:
        raise SystemExit(f"modules not found: {missing}")


def app_files(target):
    def leave(folder,names):
        return [n for n in names if n in LEFT_OUT and not (n=="__pycache__" and "calc" in Path(folder).parts)]
    shutil.copytree(NEXT/"server",target/"server",ignore=leave)
    shutil.copytree(NEXT/"web",target/"web")
    for file in (target/"server").rglob("*.py"):
        if "calc" not in file.relative_to(target).parts:
            py_compile.compile(str(file),dfile=file.relative_to(target).as_posix(),doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
    (target/"program").mkdir()
    shutil.copyfile(NEXT/"program/update.json",target/"program/update.json")
    # The updater of v0.1.2 refuses a release without this file. Nothing reads it.
    (target/"site").mkdir()
    (target/"site/index.html").write_text("<!doctype html><meta charset=\"utf-8\">\n",encoding="utf-8")


def package(name):
    """Version and licence text of an installed package."""
    from importlib.metadata import distribution
    dist = distribution(name)
    texts = [f.locate().read_text(encoding="utf-8",errors="replace") for f in dist.files if "licenses" in f.parts]
    if not texts:
        raise SystemExit(f"no licence text: {name}")
    return dist.version,"\n".join(texts)


def python_parts():
    """OpenSSL, zlib, expat and the rest inside Python. LICENSE.txt does not name them, its documentation does."""
    page = (Path(sys.base_prefix)/"Doc/html/license.html").read_text(encoding="utf-8")
    page = page[page.index('<section id="licenses-and-acknowledgements-for-incorporated-software">'):page.index('<div class="clearer">')]
    text = re.sub(r"\n{3,}","\n\n",html.unescape(re.sub(r"<[^>]+>","",page))).replace("¶","")
    if not all(w in text for w in ("OpenSSL","Apache License","zlib","expat")):
        raise SystemExit("Python's licence page has changed")
    return text.strip()


def licences():
    pillow,installer = package("pillow"),package("pyinstaller")
    font = (NEXT/"web/fonts/NOTICE.txt").read_text(encoding="utf-8")
    python = (Path(sys.base_prefix)/"LICENSE.txt").read_text(encoding="utf-8",errors="replace")
    rust = {n:(RUST/"cargo"/n).read_text(encoding="utf-8") for n in ("LICENSE-MIT","LICENSE-APACHE")}
    gcc = {n:(RUST/n).read_text(encoding="utf-8",errors="replace") for n in ("README.txt","COPYING.RUNTIME","COPYING3")}
    parts = [("메이플스토리 서체",font),
             ("Mochiy Pop One 서체 (일본어 화면의 제목, SIL Open Font License 1.1, 수정하지 않은 원본)",
              (NEXT/"web/fonts/OFL-MochiyPopOne.txt").read_text(encoding="utf-8")),
             (f"Python {sys.version.split()[0]} (libffi, bzip2, Microsoft 런타임 안내 포함)",python),
             ("Python에 들어 있는 OpenSSL, zlib, expat 등",python_parts()),
             (f"PyInstaller {installer[0]} (실행 파일의 시작 부분)",installer[1]),
             (f"Pillow {pillow[0]}",pillow[1]),
             ("Rust 표준 라이브러리 (계산 파일 abyss_sim.dll에 포함, MIT 또는 Apache-2.0. 외부 crate는 쓰지 않음)",
              rust["LICENSE-MIT"]+"\n\n"+rust["LICENSE-APACHE"]),
             ("GCC·MinGW-w64 런타임 (계산 파일 abyss_sim.dll에 포함, GPLv3와 GCC Runtime Library Exception)",
              gcc["README.txt"]+"\n\n"+gcc["COPYING.RUNTIME"]+"\n\n"+gcc["COPYING3"])]
    lock = (bundle_calc.RESEARCH/"rust_sim/Cargo.lock").read_text(encoding="utf-8")
    if lock.count("[[package]]")!=1:
        raise SystemExit("Cargo.lock names other crates: add their licences")
    line = "="*78
    return (f"{TITLE}에 함께 들어 있는 것과 그 라이선스\n\n"+"".join(f"{n}. {t}\n" for n,(t,_) in enumerate(parts,1))+
            "".join(f"\n\n{line}\n{n}. {t}\n{line}\n\n{body.strip()}\n" for n,(t,body) in enumerate(parts,1)))


def assemble():
    bundle_calc.remove(FOLDER)
    shutil.move(WORK/"dist/launcher",FOLDER)
    server = FOLDER/"versions"/CONFIG["version"]
    server.parent.mkdir()
    shutil.move(WORK/"dist/server",server)
    app_files(server/"_internal/app")
    text = licences()
    for place in (FOLDER,server/"_internal/app"):       # an update brings only the versions folder
        (place/"LICENSES.txt").write_text(text,encoding="utf-8-sig")
    (FOLDER/"current.txt").write_text(CONFIG["version"]+"\n",encoding="ascii",newline="\n")


def compiled(path):
    """Compressed code inside a built program: (name, bytes)."""
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(path))
    for name in archive.toc:
        if name.endswith(".pyz"):
            inner = archive.open_embedded_archive(name)
            for module in inner.toc:
                code = inner.extract(module)
                if code is not None:
                    yield f"{name}/{module}",code if isinstance(code,bytes) else marshal.dumps(code)
        else:
            yield name,archive.extract(name)


def contents(path):
    data = path.read_bytes()
    yield "",data
    yield "(utf-16)",data[::2]+b"\0"+data[1::2]        # wide text becomes readable in one of the halves
    if path.suffix==".exe":
        yield from compiled(path)
    if path.suffix==".zip":
        with ZipFile(path) as z:
            for name in z.namelist():
                yield name,z.read(name)
    if path.suffix==".led":        # the candidates: compressed parts, unreadable from outside
        parts = ledger_parts(data)
        for n in range(0,len(parts),2000):
            yield "(unpacked)",b"\n".join(parts[n:n+2000])


def ledger_parts(data):
    """Every part of a ledger file, unpacked. Read by hand and strictly: bytes that nobody understands are an error."""
    at,parts = 16,[]
    while at<len(data):
        size = struct.unpack_from("<I",data,at+8)[0]
        if data[at:at+4]!=b"\xf5DAF":
            raise SystemExit("unknown bytes in a ledger file")
        parts.append(zlib.decompress(data[at+52:at+52+size]))
        at += 52+size
    return parts


def personal():
    """This PC, its user, and their accounts. Taken from the environment, so nothing personal is written here."""
    words = {os.environ.get("USERNAME",""),os.environ.get("COMPUTERNAME","")}
    words = [re.escape(w).encode() for w in words if len(w)>3]
    return re.compile(rb"|".join([bundle_calc.PLACE.pattern,rb"abyss_data[\\/]+ABYSS_WIKI",*words]),re.I)


def check():
    problems,foreign,pattern = [],set(),personal()
    server = FOLDER/"versions"/CONFIG["version"]
    app = server/"_internal/app"
    for path in sorted(p for p in FOLDER.rglob("*") if p.is_file()):
        name = path.relative_to(FOLDER).as_posix()
        if not name.isascii():              # not every Windows unpacks such a name
            problems.append(f"name with other letters: {name}")
        if UNWANTED.search(name):
            problems.append(f"does not belong here: {name}")
        for part,data in contents(path):
            for found in {m[0] for m in pattern.finditer(data)}:
                # Third parties leave the folder of their own build machine in their libraries.
                own = re.search(rb"(?i)\bUtil\b|abyss|"+re.escape(os.environ.get("USERNAME","?")).encode(),found)
                if own or name.startswith("versions/") and "/app/" in name:
                    problems.append(f"{name} {part}: {found[:100]}")
                else:
                    foreign.add(f"{name} {part}: {found[:80]}")
    if sha(app/FONT)!=sha(build_data.FONT) or sha(NEXT/FONT)!=sha(build_data.FONT):
        problems.append("the font is not the original file")
    if sha(app/FONT_JA)!=FONT_JA_SHA:
        problems.append("the Japanese font is not the original file")
    for file in (FOLDER/"LICENSES.txt",app/"LICENSES.txt",app/"web/fonts/NOTICE.txt",app/"web/fonts/OFL-MochiyPopOne.txt",server/"ComboServer.exe",
                 FOLDER/f"{NAME}.exe",app/"site/index.html"):
        if not file.is_file():
            problems.append(f"missing: {file.relative_to(FOLDER)}")
    if json.loads((app/"program/update.json").read_text(encoding="utf-8"))!=CONFIG:
        problems.append("update.json")
    problems += [f"calculator: {p}" for p in bundle_calc.check(app/"server/calc",quick=True)]
    return problems,sorted(foreign)


def pack():
    rows = [(p.relative_to(FOLDER).as_posix(),p.stat().st_size,sha(p)) for p in sorted(FOLDER.rglob("*")) if p.is_file()]
    with ZipFile(ARCHIVE,"w",compression=ZIP_DEFLATED,compresslevel=9) as z:
        for name,_,_ in rows:
            z.write(FOLDER/name,name)
    ARCHIVE.with_name(ARCHIVE.name+".sha256").write_text(f"{sha(ARCHIVE)}  {ARCHIVE.name}\n",encoding="ascii",newline="\n")
    with (OUT/"files.csv").open("w",encoding="utf-8-sig",newline="") as f:
        csv.writer(f).writerows([("file","bytes","sha256"),*rows])
    calc = json.loads((FOLDER/f"versions/{CONFIG['version']}/_internal/app/server/calc/manifest.json").read_text(encoding="utf-8"))
    facts = dict(version=CONFIG["label"],made=time.strftime("%Y-%m-%d %H:%M"),files=len(rows),bytes=sum(r[1] for r in rows),
                 calculator_bytes=sum(r[1] for r in rows if "/app/server/calc/" in r[0]),
                 zip=ARCHIVE.name,zip_bytes=ARCHIVE.stat().st_size,zip_sha256=sha(ARCHIVE),
                 longest_path=max(len(r[0]) for r in rows),calculator=calc["versions"])
    (OUT/"build.json").write_text(json.dumps(facts,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return facts


def main():
    parse = argparse.ArgumentParser()
    parse.add_argument("--check",action="store_true",help="only look at the finished folder")
    args = parse.parse_args()
    if not args.check:
        problems = bundle_calc.check(NEXT/"server/calc")
        if problems:
            raise SystemExit("run tools/bundle_calc.py first:\n"+"\n".join(problems))
        notes = json.loads((NEXT/"web/data/releases.json").read_text(encoding="utf-8"))
        if notes["versions"][0]["version"]!=CONFIG["version"] or notes["versions"][0]["label"]!=CONFIG["label"]:
            raise SystemExit(f"web/data/releases.json has no notes for {CONFIG['label']}")
        if lang.problems():
            raise SystemExit("the Japanese texts: "+"\n".join(lang.problems()))
        programs()
        assemble()
    problems,foreign = check()
    print("other people's build folders inside their libraries:",len(foreign),*foreign[:20],sep="\n  ")
    if problems:
        print("\n".join(problems[:60]))
        return 1
    if not args.check:
        print(json.dumps(pack(),ensure_ascii=False,indent=1))
        bundle_calc.remove(WORK)
    print("ok")
    return 0


if __name__=="__main__":
    sys.exit(main())
