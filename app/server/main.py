"""어비스 편성 노트: loopback server, saved roster, calculator process."""
import argparse
from contextlib import suppress
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import sys
import threading
import time
from urllib.parse import unquote, urlsplit
import webbrowser

FROZEN = getattr(sys,"frozen",False)
SERVER = Path(__file__).resolve().parent
sys.path.insert(0,str(SERVER))

import adapter
import contract
import planner
import process
import rostercode
import scanner
import store
import tray
import updater

WEB = SERVER.parent/"web"
HOST = "127.0.0.1"
SAFE_PORTS = (20000,30000)      # none of these is blocked by browsers
PROGRAM = "dotabyss-party-note"
CONFIG = json.loads((SERVER.parent/"program/update.json").read_text(encoding="utf-8"))
VERSION = CONFIG["label"]            # as the user sees it
OLD_EXE = "어비스 편성 노트.exe"      # the launcher of the copies before the beta
ANSWER_WAIT = 45                # seconds a second start waits for the first one: to answer, or to end
FIRST_WAIT = 120                # seconds for the first window to appear
RESTART_WAIT = 20               # seconds after an update until a browser is opened, when no window came back
LEAVE_WAIT = .8                # seconds for the open windows to save and to say that the program ends
CLOSE_WAIT = 8                  # seconds after the last window closed; a reload is faster
PING = 1.5
FIELDS = ("owned","breakthrough_mode","breakthroughs","scanned","tracked_gear","check","affection","void_unlocked","view")
WINDOW = re.compile(r"[\w-]{1,64}")
PROBE = contract.ALL_CARDS[0]   # its request shows whether a change of the profile changes the calculation
TEXT = json.loads((WEB/"strings.json").read_text(encoding="utf-8"))
LANGS = {"ko":None,"ja":"fonts/MochiyPopOne-Regular.ttf"}       # of the screen: the font of its titles, None: as in index.html
KINDS = {".js":"text/javascript; charset=utf-8",".css":"text/css; charset=utf-8",".html":"text/html; charset=utf-8",
         ".json":"application/json; charset=utf-8",".webp":"image/webp",".ttf":"font/ttf",".svg":"image/svg+xml",
         ".png":"image/png",".ico":"image/x-icon"}


class Told(RuntimeError):
    """The start failed, and the user is told why in these words. Everything else gets the sentence of program/note.py."""


def language(root):
    """Of the screen. Decided once and then kept in settings.json. None: not yet, the first page says it (App.meet)."""
    saved = None
    with suppress(OSError,ValueError):
        saved = json.loads(store.patient((root/"settings.json").read_bytes,2).decode("utf-8-sig"))
    saved = saved if isinstance(saved,dict) else {}
    if isinstance(saved.get("lang"),str) and saved["lang"] in LANGS:
        return saved["lang"]
    # Whoever comes from a version that had only Korean: a saved roster, or settings that know of no language.
    return "ko" if "port" in saved and "lang" not in saved or any((root/n).exists() for n in store.FILES) else None


def preferred(header):
    """The first of Korean and Japanese that the browser asks for. Everybody else gets Japanese."""
    rows = []
    for part in (header or "").split(","):
        tag,_,weight = part.partition(";")
        try:
            weight = float(weight.split("=")[1]) if weight.strip() else 1.
        except (IndexError,ValueError):
            continue
        if weight>0 and tag.strip().lower().split("-")[0] in LANGS:
            rows.append((-weight,tag.strip().lower().split("-")[0]))
    return min(rows,key=lambda r:r[0],default=(0,"ja"))[1]


def spoken(root):
    """For a message without a page: as on the page, before the first one as Windows itself."""
    return words(language(root) or system_language())["server"]


def system_language():
    import ctypes
    return "ko" if ctypes.windll.kernel32.GetUserDefaultUILanguage()&0x3ff==0x12 else "ja"


def words(lang):
    return TEXT if lang=="ko" else json.loads((WEB/lang/"strings.json").read_text(encoding="utf-8"))


def start_page(lang):
    text = (WEB/"index.html").read_text(encoding="utf-8")
    if lang!="ko":
        for old,new in (('lang="ko"',f'lang="{lang}"'),(f"<title>{TEXT['app']['name']}<",f"<title>{words(lang)['app']['name']}<"),
                        ("fonts/MaplestoryBold.ttf",LANGS[lang])):
            text = text.replace(old,new)
    return text.encode()


class App:
    def __init__(self,root,spec_path=None,program=None):
        self.root = Path(root)
        self.root.mkdir(parents=True,exist_ok=True)
        self.settings = self.root/"settings.json"
        self.port = None
        self.lang = language(self.root)
        self.token = secrets.token_urlsafe(32)
        self.stop = threading.Event()
        self.guard = threading.Lock()
        self.awaited = 0            # until when a window is expected that was opened in the notification area
        self.windows,self.left = 0,time.monotonic()+FIRST_WAIT-CLOSE_WAIT
        people = json.loads((WEB/"data/characters.json").read_text(encoding="utf-8"))["characters"]
        for folder in (self.root,self.root/"results"):
            store.sweep(folder)
        self.first = not any((self.root/n).exists() for n in store.FILES)
        self.profile = store.Profile(self.root,(c["id"] for c in people))
        facts = adapter.describe(adapter.spec(spec_path))
        self.fake = facts["fake"]
        self.cap = process.Cap()
        self.calc = process.Calculator(spec_path,self.root/"calculator.log",self.cap)
        path = adapter.boss_path(spec_path)         # None: this copy of the program has no bosses
        boss = path and (process.Calculator(path,self.root/"calculator_boss.log",self.cap),adapter.describe(adapter.spec(path))["versions"],
                         adapter.levels(adapter.spec(path)),adapter.bond(adapter.spec(path)))
        self.planner = planner.Planner(self.calc,store.Results(self.root),facts["versions"],boss,adapter.bond(adapter.spec(spec_path)))
        self.scan = scanner.Scanner(self.profile.known,self.planner.touch,self.cap)
        self.updates = updater.Updates(program,CONFIG,self.planner.touch,self.replace,self.cap)
        self.replaced = self.ending = False
        self.tray = None
        self.seen = {}              # window id -> [open connections, when the last one closed]

    def replace(self):
        """A new version is installed. The windows hear of it before this one ends."""
        with self.guard:
            if self.ending or self.stop.is_set():
                return
            self.replaced = True
        time.sleep(.8)
        self.stop.set()

    def leave(self):
        """The user ends the program, on the page or in the notification area. The other windows hear of it, too."""
        with self.guard:
            if self.ending:
                return
            self.ending,here = True,self.windows>0
        self.planner.touch()
        if here:
            time.sleep(LEAVE_WAIT)
        self.stop.set()

    def tray_texts(self):
        """English in every language (user, 2026-12-27)."""
        say = TEXT["tray"]
        return dict(say,tip=say["name"] if self.planner.current is None else say["busy"])

    def expect(self):
        """A browser is about to open a window, and may have to start first."""
        with self.guard:
            self.awaited = time.monotonic()+RESTART_WAIT

    def status(self):
        with self.guard:                # a window is about to open, or a second start is about to open one
            now = time.monotonic()
            self.left = max(self.left,now)
            if self.windows<=0:
                self.awaited = max(self.awaited,now+RESTART_WAIT)
        return dict(program=PROGRAM,version=VERSION,token=self.token,fake=self.fake)

    def boot(self):
        with self.guard:                # a save in between: the roster before it under the new number, or its cards beside the new roster
            lists = self.planner.levels
            return dict(bosses=self.planner.boss is not None,
                        levels=lists and dict(lists,usual={b:contract.usual(b,lists) for b in contract.BOSSES},very_hard=contract.VERY_HARD),
                        affection=contract.AFFECTION if self.planner.bond or self.planner.boss_bond else None,profile=self.profile.view(),rev=self.profile.rev,notice=self.profile.notice,first=self.first,
                        state=self.planner.snapshot(),update=self.updates.state())

    def window(self,delta,name=None):
        with self.guard:
            self.windows += delta
            if delta>0:
                self.awaited = 0
            self.left = time.monotonic()
            if name:
                row = self.seen.setdefault(name,[0,0])
                row[0] += delta
                row[1] = self.left

    def start_scan(self,name,pictures=(),go_on=None):
        if not WINDOW.fullmatch(name):
            raise ValueError("window")
        begun = time.monotonic()

        def here():
            count,left = self.seen.get(name,(0,begun))
            return count>0 or time.monotonic()-max(left,begun)<scanner.GONE
        return dict(id=self.scan.start(here,pictures) if go_on is None else self.scan.go_on(go_on,here))

    def meet(self,header):
        """The first page of all decides the language."""
        with self.guard:
            if self.lang is None:
                self.lang = preferred(header)
                with suppress(OSError):         # a full disk: the page opens all the same, and the next save says what is wrong
                    self.remember()
            return self.lang

    def remember(self,port=None):
        """settings.json: the address and the language, also that none is decided yet."""
        if port is not None:
            self.port = port
        store.atomic(self.settings,json.dumps(({} if self.port is None else dict(port=self.port))|dict(lang=self.lang)))

    def abandoned(self):
        with self.guard:
            return self.windows<=0 and time.monotonic()-self.left>CLOSE_WAIT and time.monotonic()>self.awaited

    @staticmethod
    def card(view,tab=None):
        view = store.clean_view(view)
        if tab=="boss":
            return f"boss-{view['boss']}-{view['mode']}-{view['crystal']}"
        return contract.card_name(view["mode"],view["crystal"],view["length"])

    def route(self,path,data):
        if path=="/api/boot":
            return self.boot()
        if path=="/api/profile":
            with self.guard:
                before = self.profile.view()
                saved = self.profile.save({k:data[k] for k in FIELDS if k in data})
                self.first = False
                if contract.request(before,PROBE)!=contract.request(saved,PROBE) or before["affection"]!=saved["affection"]:
                    self.planner.reset()    # every card belongs to the old roster
                elif before["void_unlocked"] and not saved["void_unlocked"]:
                    self.planner.lock_void()
                return dict(profile=saved,rev=self.profile.rev)
        if path=="/api/legacy":             # what v0.1.2 kept in the browser, only before anything was saved here
            with self.guard:
                if self.first:
                    self.profile.save({k:v for k,v in rostercode.legacy(data).items() if k in FIELDS})
                    self.first = False
            return self.boot()
        if path=="/api/plan":
            with self.guard:            # a save in between would bring back cards of the roster before it
                profile = self.profile.view()
                self.planner.plan(profile,self.card(profile["view"],data.get("tab")))
                return dict(self.planner.snapshot(),rev=self.profile.rev)
        if path=="/api/look":
            with self.guard:
                saved = self.profile.save(dict(view=data["view"]))
                rev = self.profile.rev
                self.planner.look(saved,self.card(saved["view"],data.get("tab")))
            return dict(ok=True,rev=rev)
        if path=="/api/stop":
            self.planner.stop()
            return {"ok":True}
        if path=="/api/retry":
            self.planner.retry(str(data["card"]))
            return {"ok":True}
        if path=="/api/import":
            code = rostercode.read(str(data["code"]))
            known,gear = self.profile.known,code["gear"]
            return dict(owned=[i for i in code["owned"] if i in known],covered=[i for i in code["covered"] if i in known],
                        tracked_gear=[g for g in gear or [] if g in contract.TRACKED],has_gear=gear is not None,
                        breakthrough_mode=code["mode"],
                        breakthroughs={str(k):v for k,v in code["values"].items() if k in known})
        if path=="/api/code":
            now = self.profile.view()
            return dict(code=rostercode.make(now["owned"],self.profile.known,now["tracked_gear"],
                                             now["breakthrough_mode"],now["breakthroughs"]))
        if path=="/api/scan/start":
            return self.start_scan(str(data["window"]),go_on=data.get("go_on"))
        if path=="/api/scan/finish":
            self.scan.finish(data["id"])
            return {"ok":True}
        if path=="/api/scan/cancel":
            self.scan.cancel(data["id"],data.get("keep") is True)
            return {"ok":True}
        if path=="/api/scan/result":
            return self.scan.take(data["id"])
        if path=="/api/lang":
            if data["lang"] not in LANGS:
                raise ValueError("lang")
            with self.guard:
                old,self.lang = self.lang,data["lang"]
                try:
                    self.remember()
                except OSError:
                    self.lang = old
                    raise
            return {"ok":True}
        if path=="/api/notice":
            self.profile.notice = None
            return {"ok":True}
        if path=="/api/update":
            self.updates.begin()
            return {"ok":True}
        if path=="/api/quit":
            return {"ok":True}
        raise LookupError(path)

    def close(self):
        self.stop.set()
        self.updates.close()
        self.scan.close()
        self.planner.close()


class Server(ThreadingHTTPServer):
    allow_reuse_address = False
    request_queue_size = 128        # the page asks for about 90 portraits at once
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket,"SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

    def __init__(self,app,port=0):
        self.app = app
        super().__init__((HOST,port),Handler)
        self.host = f"{HOST}:{self.server_port}"
        self.url = "http://"+self.host

    def handle_error(self,request,client_address):
        logging.debug("connection",exc_info=True)

    def run(self):
        self.timeout = .3
        while not self.app.stop.is_set() and not self.app.abandoned():
            self.handle_request()


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self,*args):
        pass

    def head(self,code,kind,length=None):
        self.send_response(code)
        self.send_header("Content-Type",kind)
        if length is not None:
            self.send_header("Content-Length",str(length))
        else:
            self.send_header("Connection","close")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.send_header("Content-Security-Policy","default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
                                                   "form-action 'none'; frame-ancestors 'none'")
        self.end_headers()

    def reply(self,code,obj):
        body = json.dumps(obj,allow_nan=False,ensure_ascii=False,separators=(",",":")).encode()
        self.head(code,"application/json; charset=utf-8",len(body))
        self.wfile.write(body)

    def local(self):
        return (self.headers.get("Host")==self.server.host and
                self.headers.get("Origin",self.server.url)==self.server.url and
                self.headers.get("Sec-Fetch-Site","none") in ("none","same-origin"))

    def trusted(self):
        return self.local() and secrets.compare_digest(self.headers.get("X-Note-Token","").encode(),
                                                       self.server.app.token.encode())

    def do_GET(self):
        if not self.local():
            return self.reply(403,{"error":"forbidden"})
        path = unquote(urlsplit(self.path).path)
        if path=="/api/status":
            return self.reply(200,self.server.app.status())
        if path=="/api/events":
            return self.events() if self.trusted() else self.reply(403,{"error":"forbidden"})
        name = "index.html" if path=="/" else path.lstrip("/")
        if any(c in name for c in ("\\",":","\0")) or ".." in name.split("/"):
            return self.reply(404,{"error":"notFound"})
        file = (WEB/name).resolve()
        if not file.is_relative_to(WEB.resolve()) or not file.is_file() or file.suffix not in KINDS:
            return self.reply(404,{"error":"notFound"})
        body = start_page(self.server.app.meet(self.headers.get("Accept-Language"))) if name=="index.html" else file.read_bytes()
        self.head(200,KINDS[file.suffix],len(body))
        self.wfile.write(body)

    def events(self):
        """Newline-separated JSON for as long as the window lives. An empty line is a ping."""
        app = self.server.app
        self.head(200,"application/x-ndjson; charset=utf-8")
        self.close_connection = True
        name = self.headers.get("X-Note-Window","")
        name = name if WINDOW.fullmatch(name) else None
        app.window(1,name)
        version = rev = None
        try:
            while not app.stop.is_set():
                now = app.planner.wait(version,PING) if version is not None else app.planner.version
                line = b"\n"
                if now!=version or app.profile.rev!=rev:
                    with app.guard:             # as in boot()
                        version,rev,cards = now,app.profile.rev,app.planner.snapshot()
                    line = json.dumps(dict(cards,rev=rev,ending=app.ending,scan=app.scan.state(),update=app.updates.state()),ensure_ascii=False,
                                      separators=(",",":")).encode()+b"\n"
                self.wfile.write(line)
                self.wfile.flush()
                time.sleep(.12)     # at most about eight updates a second
        except OSError:
            pass
        finally:
            app.window(-1,name)

    def refuse(self,code,error,most=65536):
        """An answer before the body is read. Windows throws it away when the connection closes with something unread."""
        with suppress(OSError,ValueError):
            left = min(int(self.headers.get("Content-Length","0")),most)
            while left>0 and (data := self.rfile.read(min(left,65536))):
                left -= len(data)
        self.reply(code,{"error":error})

    def pictures(self,size):
        """The pictures one after another, their sizes in a header. They go to the reader and nowhere else."""
        try:
            sizes = [int(n) for n in self.headers.get("X-Note-Sizes","").split(",")]
        except ValueError:
            return self.refuse(400,"invalid",2*scanner.TOTAL_BYTES)
        if (self.headers.get_content_type()!="application/octet-stream" or len(sizes)>scanner.PICTURES or size!=sum(sizes)
                or size>scanner.TOTAL_BYTES or not all(0<n<=scanner.PICTURE_BYTES for n in sizes)):
            return self.refuse(400,"size",2*scanner.TOTAL_BYTES)
        data = [self.rfile.read(n) for n in sizes]
        if not all(len(d)==n and scanner.picture(d) for d,n in zip(data,sizes)):
            return self.reply(400,{"error":"picture"})
        try:
            self.reply(200,self.server.app.start_scan(self.headers.get("X-Note-Window",""),data))
        except scanner.Busy:
            self.reply(409,{"error":"busy"})

    def do_POST(self):
        app = self.server.app
        if not self.trusted():
            return self.refuse(403,"forbidden")
        try:
            size = int(self.headers.get("Content-Length","0"))
            if self.path=="/api/scan/pictures":
                return self.pictures(size)
            if not 0<size<=256*1024 or self.headers.get_content_type()!="application/json":
                return self.refuse(400,"body",2*scanner.TOTAL_BYTES)
            data = json.loads(self.rfile.read(size))
            if not isinstance(data,dict):
                return self.reply(400,{"error":"body"})
            code,result = 200,app.route(self.path,data)
        except scanner.Busy:
            code,result = 409,{"error":"busy"}
        except LookupError as exc:
            code,result = (400,{"error":"invalid"}) if isinstance(exc,(KeyError,IndexError)) else (404,{"error":"notFound"})
        except (ValueError,TypeError,AttributeError):
            code,result = 400,{"error":"invalid"}
        except OSError:
            logging.exception("save")
            code,result = 500,{"error":"save"}
        except Exception:
            logging.exception("api")
            code,result = 500,{"error":"internal"}
        try:
            self.reply(code,result)
        finally:
            if code==200 and self.path=="/api/quit":
                app.leave()


def lock(handle):
    handle.seek(0)
    try:
        if os.name=="nt":
            import msvcrt
            msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def existing(settings,browser,handle):
    """A second start shows the program that is already running. False: that one has ended meanwhile, and the lock is ours."""
    end = time.monotonic()+ANSWER_WAIT
    while time.monotonic()<end:
        try:
            port = json.loads(settings.read_text(encoding="utf-8-sig"))["port"]
            conn = http.client.HTTPConnection(HOST,port,timeout=.5)
            try:
                conn.request("GET","/api/status")
                if json.loads(conn.getresponse().read())["program"]==PROGRAM:
                    print(f"http://{HOST}:{port}/",flush=True)
                    if browser:
                        webbrowser.open(f"http://{HOST}:{port}/")
                    return True
            finally:
                conn.close()
        except (OSError,http.client.HTTPException,KeyError,TypeError,ValueError):
            pass
        if lock(handle):
            return False
        time.sleep(.1)
    raise Told(spoken(settings.parent)["noAnswer"])


def bind(app,settings,patience=0):
    """The address of the last time, because open windows and the browser's memory belong to it."""
    try:
        port = json.loads(settings.read_text(encoding="utf-8-sig"))["port"]
    except (OSError,ValueError,KeyError,TypeError):
        port = 0
    choices = [port] if type(port) is int and SAFE_PORTS[0]<=port<SAFE_PORTS[1] else []
    choices *= 1+4*patience         # the version before this one may need a moment to let it go
    choices += [secrets.choice(range(*SAFE_PORTS)) for _ in range(40)]
    for port in choices:
        try:
            return Server(app,port)
        except OSError:
            if patience:
                time.sleep(.25)
    raise Told(spoken(settings.parent)["noPort"])


def program_root():
    """The folder with current.txt and versions/."""
    return Path(sys.executable).resolve().parents[2] if FROZEN else None


def data_root(value):
    if value:
        return Path(value).resolve()
    if not FROZEN:
        return SERVER.parent/"userdata"
    root = program_root()
    try:                            # as v0.1.2: everything lies in the program's folder
        probe = root/f"write-{os.getpid()}.tmp"      # tempfile tries thousands of names when it is refused
        probe.touch()
        probe.unlink()
        return root
    except OSError:                 # a folder that cannot be written, for example under Program Files
        return Path(os.environ.get("LOCALAPPDATA") or Path.home())/PROGRAM


def main():
    if sys.argv[1:2]==["--worker"]:
        import worker
        return worker.main(*sys.argv[2:3])
    if sys.argv[1:2]==["--scan"]:
        import scan_worker
        return scan_worker.main()
    if sys.argv[1:2]==["--check"]:      # an older version asks whether this one starts, before it steps back for it
        main_spec = adapter.spec()
        adapter.describe(main_spec)
        path = adapter.boss_path()
        if path is None:
            raise FileNotFoundError("calc_boss/calculator.json")
        boss = adapter.spec(path)
        adapter.describe(boss)
        if "manifest.json" in boss.get("fingerprint",[]):
            manifest = json.loads((Path(boss["_root"])/"manifest.json").read_text(encoding="utf-8"))
            if not isinstance(manifest["files"],dict) or not manifest["files"]:
                raise ValueError("boss manifest")
        adapter.levels(boss)
        if adapter.bond(main_spec)!=adapter.bond(boss):
            raise ValueError("boss bond")
        people = json.loads((WEB/"data/characters.json").read_text(encoding="utf-8"))["characters"]
        if not isinstance(people,list) or not people or not all(type(c["id"]) is int for c in people):
            raise ValueError("characters")
        for lang in LANGS:
            page = start_page(lang)
            if b'id="app"' not in page or b'js/main.js' not in page or not isinstance(words(lang)["boss"],dict):
                raise ValueError("web pages")
        ssl.create_default_context()
        return
    parse = argparse.ArgumentParser()
    parse.add_argument("--data",help="folder for the saved roster and results")
    parse.add_argument("--calculator",help="another calculator.json")
    parse.add_argument("--no-browser",action="store_true")
    parse.add_argument("--cpu",type=int,choices=range(1,101),metavar="1-100",help=f"percent of the PC to use at most, usual: {adapter.CPU}")
    args = parse.parse_args()
    if args.cpu:
        os.environ["NOTE_CPU"] = str(args.cpu)
    args.no_browser |= "NOTE_NO_BROWSER" in os.environ      # for tests: the launcher of v0.1.2 hands on no arguments
    restarted = os.environ.pop("NOTE_RESTARTED",None) is not None
    root = data_root(args.data)
    root.mkdir(parents=True,exist_ok=True)
    settings = root/"settings.json"
    with (root/"instance.lock").open("a+b") as handle:
        if not lock(handle) and existing(settings,not args.no_browser,handle):
            return
        logging.basicConfig(filename=root/"program.log",encoding="utf-8",level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s")
        try:
            app = App(root,args.calculator,program_root())
        except store.Locked as exc:
            logging.exception("roster")
            raise Told(spoken(settings.parent)["locked"]) from exc
        try:
            with bind(app,settings,10 if restarted else 0) as server:
                try:
                    app.remember(server.server_port)
                except OSError as exc:
                    logging.warning("could not save settings.json: %s",exc)
                if not FROZEN:
                    print(server.url+"/",flush=True)
                def show():
                    if restarted:       # the windows of the version before come back by themselves
                        app.stop.wait(RESTART_WAIT)
                    if not (app.seen or app.stop.is_set()):
                        webbrowser.open(server.url+"/")
                if not args.no_browser:
                    threading.Thread(target=show,daemon=True).start()
                def again():
                    app.expect()
                    if not args.no_browser:
                        webbrowser.open(server.url+"/")
                if tray.wanted():
                    app.tray = tray.Tray(WEB/"img/icon.ico",app.tray_texts,again,app.leave)
                    app.tray.start()
                if FROZEN and "NOTE_NO_UPDATE" not in os.environ:
                    app.updates.look()
                elif "NOTE_FAKE_UPDATE" in os.environ:
                    app.updates.pretend(json.loads(os.environ["NOTE_FAKE_UPDATE"]))
                server.run()
        finally:
            if app.tray:
                app.tray.close()
            app.close()
    if app.replaced and not app.ending and FROZEN:         # after the lock is free
        updater.restart(program_root(),(CONFIG["exe"]+".exe",OLD_EXE,updater.NAME+".exe"))


if __name__=="__main__":        # the built program: program/note.py
    main()
