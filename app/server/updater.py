"""A newer release of this program: looked for once at the start, installed only after a click. As in v0.1.2.

It reads the public release page and sends nothing about the user. A new version is a new folder beside the old one;
current.txt names it last, after everything was checked. Whatever fails before leaves the old version as it is."""
from contextlib import contextmanager, nullcontext
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryFile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request
from zipfile import ZipFile

from store import atomic

NAME = "DotabyssComboBuilder"
SERVER = "ComboServer.exe"
MAX_ARCHIVE = 512*1024**2
PART = "update-"
STARTS = 180                    # seconds a new version gets to show that it starts
HELD = 10                       # seconds a virus scanner may keep one of the new files
HOSTS = {"api.github.com","github.com","release-assets.githubusercontent.com","objects.githubusercontent.com",
         "github-releases.githubusercontent.com"}


def version(tag):
    match = re.fullmatch(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)",tag)
    if not match:
        raise ValueError("release version")
    return tuple(map(int,match.groups()))


def canonical(tag):
    return ".".join(map(str,version(tag)))


def asset_name(ver):
    return f"{NAME}-{canonical(ver)}-win64.zip"


@contextmanager
def part(root):
    """A folder beside the versions, away again at the end. Not from tempfile: that tries two billion names where nothing may
    be written, and closes the folder, and so the version that comes out of it, to the other users of the PC."""
    folder = root/"versions"/f"{PART}{os.getpid()}-{secrets.token_hex(4)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder,ignore_errors=True)


def move(source,target,closing):
    end = time.monotonic()+HELD
    while True:
        try:
            return source.rename(target)
        except PermissionError:
            if time.monotonic()>=end or closing.wait(.25):
                raise


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


# ---------------------------------------------------------------- network
def check_url(url):
    parsed = urlsplit(url)
    if parsed.scheme!="https" or parsed.netloc not in HOSTS:
        raise ValueError("download host")


class Redirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        check_url(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def fetch(url,limit,closing):
    check_url(url)
    opener = build_opener(ProxyHandler({}),Redirect())
    with opener.open(Request(url,headers={"User-Agent":NAME}),timeout=25) as src:
        for chunk in iter(lambda:src.read(256*1024),b""):
            limit -= len(chunk)
            if limit<0:
                raise ValueError("download too large")
            if closing.is_set():
                raise InterruptedError("closed")
            yield chunk


def download(url,path,limit,closing):
    with path.open("xb") as out:
        for chunk in fetch(url,limit,closing):
            out.write(chunk)


def latest(config,closing):
    """-> (version, address of its files), or None when there is nothing newer."""
    owner,repo = config["owner"],config["repo"]
    data = json.loads(b"".join(fetch(f"https://api.github.com/repos/{owner}/{repo}/releases/latest",2*1024**2,closing)))
    if data.get("draft") or data.get("prerelease"):
        return None
    tag = data["tag_name"]
    if version(tag)<=version(config["version"]):
        return None
    ver,name = canonical(tag),asset_name(tag)
    prefix = f"https://github.com/{owner}/{repo}/releases/download/{tag}/"
    assets = {x["name"]:x["browser_download_url"] for x in data["assets"]}
    if any(assets.get(n)!=prefix+n for n in (name,name+".sha256")):
        raise ValueError("release files")
    return ver,prefix


# ---------------------------------------------------------------- installation
def verify(path,checksum):
    words = checksum.read_text(encoding="ascii").split()
    if (len(words) not in (1,2) or (len(words)==2 and words[1].lstrip("*")!=path.name)
            or not re.fullmatch("[0-9A-Fa-f]{64}",words[0]) or digest(path)!=words[0].lower()):
        raise ValueError("SHA-256")


def unpack(z,prefix,stage,closing):
    if sum(i.file_size for i in z.infolist())>4*MAX_ARCHIVE or len(z.infolist())>30000:
        raise ValueError("archive too large")
    for info in z.infolist():
        name = info.filename
        if not name.startswith(prefix) or info.is_dir():
            continue
        if closing.is_set():
            raise InterruptedError("closed")
        parts = PurePosixPath(name[len(prefix):]).parts
        if (not parts or stat.S_ISLNK(info.external_attr>>16) or
                any(p in ("..",".") or p.endswith((".", " ")) or re.search(r'[\\/:<>|"?*\x00-\x1f]',p)
                    or re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?",p) for p in parts)):
            raise ValueError("path in archive")
        out = stage.joinpath(*parts)
        out.parent.mkdir(parents=True,exist_ok=True)
        with z.open(info) as src,out.open("xb") as dst:
            shutil.copyfileobj(src,dst)
            dst.flush()
            os.fsync(dst.fileno())          # current.txt must not outlive the files it names when the power goes


def starts(folder,closing):
    """The new version runs on this PC. The launcher knows only one version, so this is asked before it is named."""
    flags = getattr(subprocess,"CREATE_NO_WINDOW",0)
    with TemporaryFile(dir=folder) as said:
        proc = subprocess.Popen([str(folder/SERVER),"--check"],cwd=folder,env=dict(os.environ,PYINSTALLER_RESET_ENVIRONMENT="1"),
                                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=said,creationflags=flags)
        end = time.monotonic()+STARTS
        while proc.poll() is None and time.monotonic()<end and not closing.is_set():
            time.sleep(.1)
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
            raise InterruptedError("the new version was still starting")
        if proc.returncode:
            said.seek(max(0,said.seek(0,os.SEEK_END)-2000))
            line = said.read(2000).decode("utf-8","replace").strip()[-200:]     # note.py: the kind of error and its place
            raise RuntimeError(f"the new version does not start: {proc.returncode} {line}")


def same(a,b,closing):
    def files(folder):
        found = {}
        for path in folder.rglob("*"):
            if closing.is_set():
                raise InterruptedError("closed")
            if path.is_file():
                found[path.relative_to(folder)] = digest(path)
        return found
    return files(a)==files(b)


def install(root,ver,archive,checksum,closing):
    """Only the folder of this version is added. The launcher and the running version stay untouched."""
    ver = canonical(ver)
    current = canonical((root/"current.txt").read_text(encoding="utf-8").strip())
    if version(ver)<=version(current) or archive.name!=asset_name(ver):
        raise ValueError("unexpected release")
    verify(archive,checksum)
    dest = root/"versions"/ver
    with part(root) as tmp:
        stage = tmp/ver
        with ZipFile(archive) as z:
            if z.read("current.txt").decode("ascii").strip()!=ver:
                raise ValueError("version of the archive")
            unpack(z,f"versions/{ver}/",stage,closing)
        config = stage/"_internal/app/program/update.json"
        if not (stage/SERVER).is_file() or json.loads(config.read_text(encoding="utf-8"))["version"]!=ver:
            raise ValueError("incomplete release")
        starts(stage,closing)
        # Left there by a manual step back or a power cut. An identical copy is used again.
        if not (dest.exists() and same(dest,stage,closing)):
            if dest.exists():
                if Path(sys.executable).resolve().is_relative_to(dest.resolve()):
                    raise ValueError("this version is running")
                move(dest,root/"versions"/f"{PART}old-{ver}-{secrets.token_hex(4)}",closing)       # the next update removes it
            move(stage,dest,closing)
    atomic(root/"previous.txt",current+"\n")
    atomic(root/"current.txt",ver+"\n")


def update(root,release,closing):
    ver,prefix = release
    name = asset_name(ver)
    for left in (root/"versions").glob(PART+"*"):       # the PC went off in the middle of an earlier update
        shutil.rmtree(left,ignore_errors=True)
    with part(root) as tmp:
        archive,checksum = tmp/name,tmp/(name+".sha256")
        download(prefix+checksum.name,checksum,1024,closing)
        download(prefix+name,archive,MAX_ARCHIVE,closing)
        install(root,ver,archive,checksum,closing)


# ---------------------------------------------------------------- what the window shows
def can_install(root):
    probe = root/f"{PART}{os.getpid()}-{secrets.token_hex(4)}.tmp"
    try:
        with probe.open("xb"):
            pass
        probe.unlink()
        with part(root):
            pass
    except OSError:
        return False
    return True


class Updates:
    """phase: None (nothing to show), offer, manual, loading, failed, ready."""
    def __init__(self,root,config,on_change,on_ready,cap=None):
        self.root,self.config,self.on_change,self.on_ready = root,config,on_change,on_ready
        self.release = self.phase = self.thread = None
        self.install,self.cap = update,cap
        self.guard,self.closing = threading.Lock(),threading.Event()

    def look(self):
        threading.Thread(target=self._look,daemon=True).start()

    def _look(self):
        try:
            self.release = latest(self.config,self.closing)
        except Exception as exc:        # mostly no network: nothing to tell anybody
            logging.info("release check: %s",exc.__class__.__name__)
        if self.release:
            self._set("offer" if can_install(self.root) else "manual")

    def pretend(self,fake):
        """For tests of the page. fake: {version, fails, seconds}. Nothing is read or written."""
        def install(root,release,closing):
            closing.wait(fake.get("seconds",.5))
            if fake.get("fails"):
                raise RuntimeError("fake")
        self.release,self.install = (fake["version"],""),install
        self._set("offer")

    def _set(self,phase):
        self.phase = phase
        self.on_change()

    def state(self):
        return dict(version=self.release[0],phase=self.phase) if self.phase else None

    def begin(self):
        with self.guard:
            if self.phase not in ("offer","failed"):
                raise ValueError("nothing to install")
            self.phase = "loading"
        self.on_change()
        self.thread = threading.Thread(target=self._install,daemon=True)
        self.thread.start()

    def _install(self):
        try:
            with self.cap.less() if self.cap else nullcontext():
                self.install(self.root,self.release,self.closing)
        except Exception:
            logging.exception("update")
            return self._set("failed")
        if self.closing.is_set():
            return
        self._set("ready")
        if not self.closing.is_set():
            self.on_ready()

    def close(self):
        """A closed program stops a running update. It is offered again at the next start."""
        self.closing.set()
        if self.thread:
            self.thread.join(30)


def restart(root,names):
    """Through the launcher, whose name depends on the version that was installed first."""
    import ctypes
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    program = next(p for p in (*(root/n for n in names),root/"versions"/(root/"current.txt").read_text().strip()/SERVER) if p.is_file())
    # The open windows find the new program at the same address, so it opens none itself.
    subprocess.Popen([str(program)],cwd=root,env=dict(os.environ,PYINSTALLER_RESET_ENVIRONMENT="1",NOTE_RESTARTED="1"))
