"""Builds the distributable program into build/. Publishes nothing, downloads nothing, writes nowhere else.

python tools/build.py            everything: checks, programs, app files, licences, check of the result, zip
python tools/build.py --check    only the check of the finished folder
NOTE_BUILD=<folder name>         instead of build/, beside another one. Also for tests/test_build.py and test_update.py
NOTE_REHEARSAL=1                 build although some code has not been reviewed (research/review/gate.py), into build_rehearsal/; the zip gets another name, which no updater takes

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
from types import CodeType
import zlib
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

import build_data
import bundle_calc
import copy_scan
import lang
import updater

sys.path.insert(0,str(bundle_calc.RESEARCH/"review"))
import gate

NEXT = Path(__file__).resolve().parents[1]
REHEARSAL = os.environ.get("NOTE_REHEARSAL")=="1"
OUT = NEXT/os.environ.get("NOTE_BUILD","build_rehearsal" if REHEARSAL else "build")
WORK = OUT/"work"
RUST = bundle_calc.RESEARCH/"rust_sim/toolchain/share/doc"
FONT = "web/fonts/MaplestoryBold.ttf"
FONT_JA = "web/fonts/MochiyPopOne-Regular.ttf"        # from Google Fonts, unchanged
FONT_JA_SHA = "9e009430e1316c271a5f34759c6b65fc343c4e806f193042528887e7235a92c6"
CONFIG = json.loads((NEXT/"program/update.json").read_text(encoding="utf-8"))
NAME = CONFIG["exe"]             # of the files; the title on the screen is a text
TITLE = json.loads((NEXT/"web/strings.json").read_text(encoding="utf-8"))["app"]["name"]
FOLDER = OUT/NAME
ARCHIVE = OUT/f"DotabyssComboBuilder-{CONFIG['version']}-win64{'-REHEARSAL' if REHEARSAL else ''}.zip"
LEFT_OUT = {"calculator_fake.json","calculator_fake_boss.json","fake_calculator.py","fake_boss.py","fake_gear.json","__pycache__"}      # tests only
CALCS = ("calc","calc_boss")         # the bundles required for a release
PLUGINS = ["PIL.PngImagePlugin","PIL.JpegImagePlugin","PIL.WebPImagePlugin","PIL.BmpImagePlugin"]
# Parts of names that must not be in the folder: saved data, pictures of the game, tests, notes of the work.
UNWANTED = re.compile(r"(?i)userdata|samples?(?!_parties)|truth|before|(^|[/_])tests?([/_.]|$)|\.log$|shots?/|screenshot|"
                      r"progress|prompt|profile\.(bak\.)?json|settings\.json|instance\.lock|\.md$|"
                      r"(?:^|/)(?:results|damaged|calc\.old|calc\.new)(?:/|$)|(?:^|/)profile(?:\.bak)?-[^/]+\.json$")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def modules():
    """Standard library and Pillow modules that the shipped source files import. PyInstaller cannot see those files."""
    sources = [f for f in (NEXT/"server").rglob("*.py") if f.name not in LEFT_OUT]
    own = {f.stem for f in sources}|{"precompute","scan",*CALCS}
    if overlap := sorted(own & sys.stdlib_module_names):
        raise SystemExit(f"bundled names also in the standard library: {overlap}")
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
        return [n for n in names if n in LEFT_OUT and not (n=="__pycache__" and {*CALCS}&{*Path(folder).parts})]
    shutil.copytree(NEXT/"server",target/"server",ignore=leave)
    shutil.copytree(NEXT/"web",target/"web")
    for file in (target/"server").rglob("*.py"):
        if not {*CALCS}&{*file.relative_to(target).parts}:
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
    for folder in (bundle_calc.RESEARCH/"rust_sim",bundle_calc.BOSS_RUST):
        if (folder/"Cargo.lock").read_text(encoding="utf-8").count("[[package]]")!=1:
            raise SystemExit(f"{folder.name}/Cargo.lock names other crates: add their licences")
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


def strings(value):
    """The names and constants of compiled code."""
    if isinstance(value,CodeType):
        value = value.co_filename,value.co_name,value.co_names,value.co_varnames,value.co_freevars,value.co_cellvars,value.co_consts
    if isinstance(value,(tuple,frozenset)):
        for part in value:
            yield from strings(part)
    elif isinstance(value,(str,bytes)):
        yield value if isinstance(value,str) else value.decode("utf-8","replace")


def as_text(code):
    return "\n".join(strings(code)).replace("\0"," ").encode("utf-8","replace")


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
                    if isinstance(code,CodeType):
                        yield f"{name}/{module} (strings)",as_text(code)
        else:
            yield name,archive.extract(name)
            if archive.toc[name][4] in ("s","m","M"):         # the first scripts of the program: compiled too
                yield f"{name} (strings)",as_text(marshal.loads(archive.extract(name)))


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


def local_names():
    return [re.escape(w.encode()) for w in (os.environ.get("USERNAME",""),os.environ.get("COMPUTERNAME","")) if len(w)>3]


def short_name(data):
    """The computer's name when it has at most three letters: local_names() leaves it out, because every large packed file has it by chance
    (34 times in the 400 MB of 1.0.0). It counts anywhere in a text, and in other data only inside 12 readable characters."""
    name = os.environ.get("COMPUTERNAME","")
    if not 0<len(name)<=3:
        return set()
    try:
        data = data.decode("utf-16" if data[:2] in (b"\xff\xfe",b"\xfe\xff") else "utf-8").encode()
        text = b"\0" not in data
    except UnicodeError:
        text = False
    before,after = rb"[\t\n\r -~]*\Z",rb"[\t\n\r -~]*"
    return {m[0] for m in re.finditer(rb"\b"+re.escape(name.encode())+rb"\b",data,re.I)
            if text or len(re.search(before,data[max(0,m.start()-12):m.start()])[0]+m[0]+re.match(after,data[m.end():m.end()+12])[0])>=12}


def personal():
    """This PC, its user, and their accounts. Taken from the environment, so nothing personal is written here."""
    words = local_names()
    return re.compile(rb"|".join([bundle_calc.PLACE.pattern,rb"abyss_data[\\/]+ABYSS_WIKI",*words]),re.I)


def check(sources=False):
    problems,foreign,pattern = [],set(),personal()
    names = local_names()
    own = re.compile(rb"|".join([rb"\bUtil\b",b"abyss",*names]),re.I)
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
                if own.search(found) or name.startswith("versions/") and "/app/" in name:
                    problems.append(f"{name} {part}: {found[:100]}")
                else:
                    foreign.add(f"{name} {part}: {found[:80]}")
            problems += [f"{name} {part}: {found}" for found in sorted(short_name(data))]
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
    problems += [f"for tests only: {f.name}" for f in (app/"server").rglob("*") if f.name in LEFT_OUT and f.name!="__pycache__"]
    if not REHEARSAL:               # what lies in the folder, not what lay in app/next when the build began
        problems += [f"not reviewed: {n}" for n in gate.unread(app,{"site/index.html"})]
        try:
            gate.sources([f for calc in calculators(app) for f in calc.rglob(gate.DLL) if f.is_file()],bundle_calc.RESEARCH)
        except SystemExit as error:
            problems.append(str(error))
    for calc in calculators(app):
        problems += [f"{calc.name}: {p}" for p in bundle_calc.check(calc,quick=True,source=sources)]
    if not all((app/"server"/name/"manifest.json").is_file() for name in CALCS) or not bundle_calc.has_ledger(app/"server/calc"):
        problems.append("a calculator is missing")
    if sources and copy_scan.sums(app/"server/scan")!=copy_scan.sums(copy_scan.TARGET):
        problems.append("the built scanner differs from the checked copy")
    return problems,sorted(foreign)


def calculators(app):
    return [app/"server"/n for n in CALCS if (app/"server"/n).exists()]


def check_zip(path,rows):
    want = {name:(size,digest) for name,size,digest in rows}
    try:
        with ZipFile(path) as z:
            names = z.namelist()
            if len(names)!=len(want) or set(names)!=want.keys():
                raise SystemExit("ZIP has different files from the list")
            for entry in z.infolist():
                with z.open(entry) as f:
                    if (entry.file_size,hashlib.file_digest(f,"sha256").hexdigest())!=want[entry.filename]:
                        raise SystemExit(f"ZIP differs from the list: {entry.filename}")
    except (BadZipFile,EOFError,OSError,RuntimeError,ValueError,zlib.error) as error:
        raise SystemExit(f"cannot read the ZIP: {error}") from error


def pack():
    rows = [(p.relative_to(FOLDER).as_posix(),p.stat().st_size,sha(p)) for p in sorted(FOLDER.rglob("*")) if p.is_file()]
    if len(rows)>30000 or sum(r[1] for r in rows)>4*updater.MAX_ARCHIVE:
        raise SystemExit("archive too large for the updater")
    temp = ARCHIVE.with_suffix(".zip.tmp")
    try:
        with ZipFile(temp,"w",compression=ZIP_DEFLATED,compresslevel=9) as z:
            for name,_,_ in rows:
                z.write(FOLDER/name,name)
        if temp.stat().st_size>updater.MAX_ARCHIVE:
            raise SystemExit("download too large for the updater")
        check_zip(temp,rows)
        temp.replace(ARCHIVE)
    finally:
        temp.unlink(missing_ok=True)
    ARCHIVE.with_name(ARCHIVE.name+".sha256").write_text(f"{sha(ARCHIVE)}  {ARCHIVE.name}\n",encoding="ascii",newline="\n")
    with (OUT/"files.csv").open("w",encoding="utf-8-sig",newline="") as f:
        csv.writer(f).writerows([("file","bytes","sha256"),*rows])
    app = FOLDER/f"versions/{CONFIG['version']}/_internal/app"
    calc = {c.name:json.loads((c/"manifest.json").read_text(encoding="utf-8"))["versions"] for c in calculators(app)}
    part = lambda name:sum(r[1] for r in rows if f"/app/server/{name}/" in r[0])
    guests = sum(part("calc/root/"+n) for n in bundle_calc.GUESTS.values())         # the files of the bosses in calc/
    facts = dict(version=CONFIG["label"],made=time.strftime("%Y-%m-%d %H:%M"),rehearsal=REHEARSAL,files=len(rows),bytes=sum(r[1] for r in rows),
                 calculator_bytes=dict(calc=part("calc")-guests,calc_boss=part("calc_boss")+guests),
                 zip=ARCHIVE.name,zip_bytes=ARCHIVE.stat().st_size,zip_sha256=sha(ARCHIVE),
                 longest_path=max(len(r[0]) for r in rows),calculator=calc["calc"],calculator_boss=calc.get("calc_boss"))
    (OUT/"build.json").write_text(json.dumps(facts,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return facts


def reviewed():
    unread = gate.missing(app=NEXT)
    if unread and not REHEARSAL:
        raise SystemExit(f"{len(unread)} files of the program have not been reviewed by another model than their author's: python research/review/gate.py status --bundled\n  "+
                         "\n  ".join(name for _,name,*_ in unread[:20]))


def check_scan():
    if subprocess.run([sys.executable,"-B","-X","utf8",str(Path(copy_scan.__file__)),"--check"]).returncode:
        raise SystemExit("run tools/copy_scan.py first")


def main():
    parse = argparse.ArgumentParser()
    parse.add_argument("--check",action="store_true",help="only look at the finished folder")
    args = parse.parse_args()
    if not args.check:
        if REHEARSAL and OUT.resolve().is_relative_to((NEXT/"build").resolve()):
            raise SystemExit("a rehearsal cannot write to build/")
        reviewed()
        if not all((NEXT/"server"/name/"manifest.json").is_file() for name in CALCS) or not bundle_calc.has_ledger(NEXT/"server/calc"):
            raise SystemExit("run tools/bundle_calc.py and tools/bundle_calc.py --boss first (both candidate sets are required)")
        problems = [f"{c.name}: {p}" for c in calculators(NEXT) for p in bundle_calc.check(c,source=True)]
        if problems:
            raise SystemExit("run tools/bundle_calc.py (--boss) first:\n"+"\n".join(problems))
        if (NEXT/"server/calc_boss").exists() and not all("boss" in json.loads((NEXT/f"web/{f}").read_text(encoding="utf-8")) for f in ("strings.json","ja/strings.json")):
            raise SystemExit("there is a calculator of the bosses, but its tab has no words in one of the languages")
        notes = json.loads((NEXT/"web/data/releases.json").read_text(encoding="utf-8"))
        if notes["versions"][0]["version"]!=CONFIG["version"] or notes["versions"][0]["label"]!=CONFIG["label"]:
            raise SystemExit(f"web/data/releases.json has no notes for {CONFIG['label']}")
        if lang.problems():
            raise SystemExit("the Japanese texts: "+"\n".join(lang.problems()))
        check_scan()
        programs()
        assemble()
        reviewed()              # the programs hold code that the check of the folder cannot read: no change since the beginning
    if args.check:
        check_scan()
    problems,foreign = check(sources=args.check)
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
