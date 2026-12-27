"""One scan at a time: starts the reading process, follows it, checks what it says, ends it."""
from contextlib import suppress
import json
import logging
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time

from process import FROZEN,KillJob

CODES = ("ok","not_found","several","minimized","closed","covered","off_screen","blank","failed","not_list","small")
FINISH = 22                          # seconds to end after "finish"; the reader itself takes up to 15
HOLD = 900                          # seconds in which an unfinished scan can be gone on with
READING = 3                         # pictures that wait: missing rows may be among them
SILENT = 3                          # seconds without news: the reader leaves pictures out that it no longer needs and says nothing
GONE = 3                            # seconds without the window that started it; a lost connection comes back faster
PICTURES,PICTURE_BYTES,TOTAL_BYTES = 30,20*2**20,80*2**20
CROP = re.compile(r"data:image/png;base64,[A-Za-z0-9+/=]{1,200000}")


class Busy(Exception):
    pass


def picture(data):
    """PNG, JPEG or WebP by its first bytes."""
    return data[:8]==b"\x89PNG\r\n\x1a\n" or data[:3]==b"\xff\xd8\xff" or (data[:4]==b"RIFF" and data[8:12]==b"WEBP")


def level(value):
    return value if type(value) is int and 0<=value<=9 else None


def spans(rows):
    return [[int(a),int(b)] for a,b in rows or []]


def near(rows,known):
    """What surrounds the rows that are missing, from the reader. None: a reader that does not say it."""
    who = lambda ids:[i if type(i) is int and i in known else None for i in ids or []][:12]
    return None if rows is None else [dict(kind="again" if n.get("kind")=="again" else "gap",count=int(n["rows"][1])-int(n["rows"][0])+1,
        above=who(n.get("above")),below=who(n.get("below")),row=who(n.get("row")),
        above_off=int(n.get("above_off") or 1),below_off=int(n.get("below_off") or 1)) for n in rows[:40]]


def progress(row,known,before):
    """What the page may show of a running scan."""
    values,asks = row.get("values") or {},row.get("unsure") or []
    rows,place = row.get("rows"),row.get("position")
    top,bottom = (before["top"],before["bottom"]) if before.get("rows") in (None,rows) else (False,False)
    if place:
        top,bottom = top or place[0]<.015,bottom or place[1]>.985
    waiting,dropped = row.get("waiting") or 0,row.get("dropped") or 0
    return dict(code=row.get("state") if row.get("state") in CODES else "failed",
                known=sum(int(i) in known for i in values),ask=len(asks),rows=rows,gaps=spans(row.get("gaps")),
                again=[int(r) for r in row.get("again") or []],top=top,bottom=bottom,seen_all=row.get("seen_all"),
                filter=row.get("filter"),hdr=row.get("hdr"),done=row.get("done"),
                near=near(row.get("near"),known),columns=row.get("columns"),
                reading=waiting>=READING,dropped=dropped,
                behind=dropped>before.get("dropped",0) or bool(before.get("behind")) and waiting>=5)     # pictures were thrown away


def result(row,known):
    """The checked result. unsure: characters with a doubtful value; cards: nobody could be named."""
    values,unsure,cards,unknown = {},{},[],set()
    for i,value in (row.get("values") or {}).items():
        if int(i) not in known:
            unknown.add(int(i))
        elif level(value) is None:
            unsure[int(i)] = dict(id=int(i),value=None,crop=None)
        else:
            values[int(i)] = value
    for ask in row.get("unsure") or []:
        ids = [int(g["id"]) for g in ask.get("guesses") or []]
        crop = ask.get("crop")
        crop = crop if isinstance(crop,str) and CROP.fullmatch(crop) else None
        if ask.get("id_sure") and ids:
            if ids[0] not in known:
                unknown.add(ids[0])
            elif ids[0] not in values:
                unsure.setdefault(ids[0],dict(id=ids[0],value=level(ask.get("value")),crop=crop))
        else:
            cards.append(dict(guesses=[i for i in ids if i in known][:3],value=level(ask.get("value")),crop=crop))
    return dict(values={str(i):v for i,v in values.items()},unsure=list(unsure.values()),cards=cards,unknown=len(unknown),
                complete=row.get("complete") is True and not cards,seen_all=row.get("seen_all"),filter=row.get("filter"),
                gaps=spans(row.get("gaps")),hdr=row.get("hdr"),bad=int(row.get("bad") or 0),
                near=near(row.get("near"),known),columns=row.get("columns"),go_on=None)


class Scan:
    def __init__(self,serial,pictures,here):
        self.id,self.pictures,self.here = serial,pictures,here
        self.kind = "pictures" if pictures else "game"
        self.phase = "running"      # running, finishing, done, cancelled, error
        self.view = progress(dict(state="ok"),(),dict(top=False,bottom=False))
        self.last = self.result = None
        self.finish,self.cancel,self.go = threading.Event(),threading.Event(),threading.Event()
        self.holding = False        # a part is over, the reader waits and keeps what it knows
        self.again = self.quiet = False     # a later part; nobody wants the result of this part

    def public(self):
        return dict(self.view,id=self.id,kind=self.kind,phase=self.phase,total=len(self.pictures))


class Scanner:
    def __init__(self,known,changed=lambda:None,cap=None):
        self.known,self.changed,self.cap = set(known),changed,cap
        self.guard = threading.Lock()
        self.now,self.serial,self.closed = None,0,False
        self.held = None            # taken by the page, can be gone on with
        self.thread = None

    def state(self):
        with self.guard:
            now = self.now
            return now and now.public()

    def start(self,here,pictures=()):
        """here(): is the window that asked still open?"""
        with self.guard:
            old,self.held = self.held or self.now,None
            if old and (old.holding or old.cancel.is_set()):
                old.cancel.set()
                thread = self.thread
            else:
                old = None
        if old:
            thread.join(5)                          # it is only being cleared away
        with self.guard:
            if self.closed or self.now and self.now.phase in ("running","finishing"):
                raise Busy
            self.serial += 1
            scan = self.now = Scan(self.serial,list(pictures),here)
            self.thread = threading.Thread(target=self._run,args=(scan,),daemon=True)
            self.thread.start()
        self.changed()
        return scan.id

    def go_on(self,serial,here):
        """The same scan once more: the reader still knows every row that it has seen. -> its new number"""
        until = time.monotonic()+FINISH
        while True:
            with self.guard:
                scan,now = self.held,self.now
                if scan and scan.id==serial and scan.holding:
                    self.held,self.now = None,scan
                    self.serial += 1
                    scan.id,scan.here,scan.phase,scan.again,scan.holding = self.serial,here,"running",True,False
                    scan.view = dict(scan.view,reading=False,behind=False)      # nothing waits yet
                    scan.go.set()
                    break
                ending = now and now.id==serial and now.quiet and now.phase in ("running","finishing")
            if not ending or time.monotonic()>until:
                raise LookupError("scan")
            time.sleep(.05)
        self.changed()
        return scan.id

    def _get(self,serial):
        scan = self.now
        if not scan or scan.id!=serial:
            raise LookupError("scan")
        return scan

    def finish(self,serial):
        with self.guard:
            self._get(serial).finish.set()

    def cancel(self,serial,keep=False):
        """keep: the page closes a later part. It can be gone on with once more."""
        with self.guard:
            held = self.held
            if held and held.id==serial:
                self.held = None
                held.cancel.set()
                return
            scan = self._get(serial)
            if keep and scan.again and scan.phase in ("running","finishing"):
                scan.quiet = True
                scan.finish.set()
                return
            scan.cancel.set()
            if scan.phase not in ("done","error"):
                return
            self.now = None
        self.changed()

    def take(self,serial):
        """The result, once. Nothing of the scan stays here afterwards."""
        with self.guard:
            scan = self._get(serial)
            if scan.phase!="done":
                raise ValueError("phase")
            self.now = None
            if scan.holding:
                self.held = scan
                return dict(scan.result,go_on=scan.id)
        return scan.result

    def close(self):
        with self.guard:
            self.closed = True
            scan,thread = self.now or self.held,self.thread
            if scan:
                scan.cancel.set()
        if thread:
            thread.join(8)

    def _run(self,scan):
        proc = job = None
        phase = "error"
        try:
            main = Path(__file__).with_name("main.py")
            cmd = [sys.executable] if FROZEN else [sys.executable,"-B","-X","utf8",str(main)]
            flags = (subprocess.BELOW_NORMAL_PRIORITY_CLASS|subprocess.CREATE_NO_WINDOW) if os.name=="nt" else 0
            proc = subprocess.Popen([*cmd,"--scan"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL,creationflags=flags)
            if self.cap:
                self.cap.add(proc)
            job = KillJob()
            job.add(proc)
            proc.stdin.write(json.dumps(dict(pictures=[len(p) for p in scan.pictures])).encode()+b"\n")
            for data in scan.pictures:
                proc.stdin.write(data)
            proc.stdin.flush()
            scan.pictures = [None]*len(scan.pictures)       # only the number is needed from here on
            lines = queue.Queue()
            threading.Thread(target=self._pump,args=(proc.stdout,lines),daemon=True).start()
            phase = self._follow(scan,proc,lines)
            while phase=="done" and self._hold(scan):
                proc.stdin.write(b"go\n")
                proc.stdin.flush()
                phase = self._follow(scan,proc,lines)
        except Exception as exc:
            phase = "error"
            logging.error("scan: %s",type(exc).__name__)
        finally:
            if job:
                job.close()
            if proc:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(5)
                for pipe in (proc.stdin,proc.stdout):
                    try:
                        pipe.close()
                    except OSError:
                        pass
        scan.pictures = [None]*len(scan.pictures)
        if phase=="error" and scan.last and (scan.view["known"] or scan.view["ask"]):
            try:
                scan.result,phase = result(dict(scan.last,complete=False,seen_all=False),self.known),"done"     # what was read is not lost
            except Exception as exc:
                logging.error("scan: %s",type(exc).__name__)
        with self.guard:
            scan.last,scan.phase = None,phase
        self.changed()

    @staticmethod
    def _pump(pipe,lines):
        with suppress(ValueError):          # closed
            for line in pipe:
                lines.put(line)
        lines.put(None)

    def _hold(self,scan):
        """Something was not seen. The reader takes no pictures now, and nothing is lost. -> go on?"""
        if scan.kind!="game" or scan.result["seen_all"] is True:
            return False
        with self.guard:
            scan.finish.clear()
            scan.holding,scan.phase = True,"done"
            if scan.quiet:
                scan.quiet,self.now,self.held = False,None,scan
        self.changed()
        until = time.monotonic()+HOLD
        while time.monotonic()<until and not scan.cancel.is_set() and scan.here():
            if scan.go.wait(.1):
                break
        with self.guard:
            scan.holding = False
            if self.held is scan:
                self.held = None
            if not scan.go.is_set():
                return False
            scan.go.clear()
            return True

    def _follow(self,scan,proc,lines):
        until,news = None,time.monotonic()
        while True:
            if scan.view["reading"] and time.monotonic()-news>SILENT:
                scan.view = dict(scan.view,reading=False,behind=False)
                self.changed()
            if scan.cancel.is_set() or not scan.here():
                return "cancelled"
            if scan.finish.is_set() and until is None:
                with self.guard:
                    until,scan.phase = time.monotonic()+FINISH,"finishing"
                proc.stdin.write(b"finish\n")
                proc.stdin.flush()
                self.changed()
            if until and time.monotonic()>until:
                logging.error("scan: no answer")
                return "error"
            try:
                line = lines.get(timeout=.1)
            except queue.Empty:
                continue
            row = json.loads(line) if line else dict(error="ended")
            if "update" in row:
                scan.last,news = row["update"],time.monotonic()
                scan.view = progress(scan.last,self.known,scan.view)
                self.changed()
            elif "result" in row:
                scan.result = result(row["result"],self.known)
                return "done"
            else:
                logging.error("scan: %s",str(row["error"])[:60])
                return "error"
