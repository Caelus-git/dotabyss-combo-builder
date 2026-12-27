"""One calculator process at BelowNormal priority, inside job objects that kill its whole tree and limit its processor time."""
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

import adapter

FROZEN = getattr(sys,"frozen",False)
SOFT_CANCEL = 2.5   # seconds a calculator gets to notice a cancel
SILENCE = 300       # seconds without any message before it counts as hung
JUMP = 5            # a round of the waiting loop takes a moment. Longer: the PC slept, and nobody was silent meanwhile


class Job:
    """A Windows job object: a limit for processes and all that they start."""
    def __init__(self):
        self.handle = None
        if os.name!="nt":
            return
        import ctypes
        from ctypes import wintypes as w
        k = self.k = ctypes.WinDLL("kernel32",use_last_error=True)
        k.CreateJobObjectW.restype = w.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p,w.LPCWSTR]
        k.SetInformationJobObject.argtypes = [w.HANDLE,ctypes.c_int,ctypes.c_void_p,w.DWORD]
        k.AssignProcessToJobObject.argtypes = [w.HANDLE,w.HANDLE]
        k.TerminateJobObject.argtypes = [w.HANDLE,w.UINT]
        k.CloseHandle.argtypes = [w.HANDLE]
        self.handle = k.CreateJobObjectW(None,None)
        self._check(self.handle)

    @staticmethod
    def _check(ok):
        if not ok:
            import ctypes
            raise ctypes.WinError(ctypes.get_last_error())

    def _set(self,kind,info):
        import ctypes
        self._check(self.k.SetInformationJobObject(self.handle,kind,ctypes.byref(info),ctypes.sizeof(info)))

    def add(self,proc):
        if self.handle:
            self._check(self.k.AssignProcessToJobObject(self.handle,int(proc._handle)))


class KillJob(Job):
    """Windows closes the last handle even when the server crashes; the tree dies with it."""
    def __init__(self):
        super().__init__()
        if not self.handle:
            return
        import ctypes
        from ctypes import wintypes as w

        class Basic(ctypes.Structure):
            _fields_ = [("a",ctypes.c_int64),("b",ctypes.c_int64),("LimitFlags",w.DWORD),("c",ctypes.c_size_t),
                        ("d",ctypes.c_size_t),("e",w.DWORD),("f",ctypes.c_size_t),("PriorityClass",w.DWORD),("g",w.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic",Basic),("io",ctypes.c_uint64*6),("m",ctypes.c_size_t*4)]

        info = Extended()
        info.Basic.LimitFlags = 0x2000|0x20      # KILL_ON_JOB_CLOSE | PRIORITY_CLASS
        info.Basic.PriorityClass = 0x4000        # BELOW_NORMAL, also for the calculator's own children
        self._set(9,info)

    def close(self):
        if self.handle:
            self.k.TerminateJobObject(self.handle,1)
            self.k.CloseHandle(self.handle)
            self.handle = None


class Cap(Job):
    """The processes in it get at most adapter.cpu() percent of the PC, all together. It never ends or stops anything: where
    Windows refuses it, the number of workers and their low priority are left. The server is not in it, so the page
    always answers; while the server itself works hard, less() leaves one core for it."""
    def __init__(self):
        self.lost = 0
        try:
            super().__init__()
            self._rate()
        except OSError as exc:
            logging.warning("no limit for the processor: %s",exc)
            self.handle = None

    def _rate(self):
        if self.handle:
            import ctypes
            percent = max(min(10,adapter.cpu()),adapter.cpu()-self.lost)
            self._set(15,(ctypes.c_uint32*2)(1|4,round(percent*100)))        # CpuRateControl: ENABLE | HARD_CAP, 1/100 percent

    def add(self,proc):
        """Before any other job of this process: only then the other one lies inside this one."""
        try:
            super().add(proc)
        except OSError as exc:
            logging.warning("no limit for the processor: %s",exc)

    @contextmanager
    def less(self):
        self._lose(100/(os.cpu_count() or 1))
        try:
            yield
        finally:
            self._lose(0)

    def _lose(self,percent):
        self.lost = percent
        try:
            self._rate()
        except OSError as exc:
            logging.warning("limit for the processor: %s",exc)


class Calculator:
    def __init__(self,spec_path=None,log=None,cap=None):
        self.spec_path,self.log,self.cap = spec_path,log,cap
        self.proc = self.job = None
        self.serial = 0
        self.slow = False               # the last card was calculated without the fast library
        self.died = self.one = False    # a worker died in the last card; twice in a row: one worker from now on
        self.guard = threading.Lock()
        self.closed = False

    @property
    def pid(self):
        return self.proc.pid if self.proc and self.proc.poll() is None else None

    def start(self):
        with self.guard:
            if self.closed:
                raise OSError("closed")
            if self.pid:
                return
            self._kill()
            main = Path(__file__).with_name("main.py")
            cmd = [sys.executable] if FROZEN else [sys.executable,"-B","-X","utf8",str(main)]
            cmd += ["--worker"]+([str(self.spec_path)] if self.spec_path else [])
            flags = (subprocess.BELOW_NORMAL_PRIORITY_CLASS|subprocess.CREATE_NO_WINDOW) if os.name=="nt" else 0
            err = open(self.log,"ab") if self.log else subprocess.DEVNULL
            try:
                self.proc = subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=err,
                                             creationflags=flags)
            finally:
                if self.log:
                    err.close()
            # The worker does nothing before its first line, so it cannot have children yet.
            try:
                if self.cap:
                    self.cap.add(self.proc)
                self.job = KillJob()
                self.job.add(self.proc)
            except OSError:
                self._kill()
                raise
            self.lines = queue.Queue()
            threading.Thread(target=self._pump,args=(self.proc,self.lines),daemon=True).start()

    @staticmethod
    def _pump(proc,lines):
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    def _kill(self):
        if self.job:
            self.job.close()
        if self.proc:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(5)
            for pipe in (self.proc.stdin,self.proc.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass
        self.proc = self.job = None

    def close(self):
        with self.guard:
            self.closed = True
            self._kill()

    def rest(self):
        """Ends the process until the next card: its memory is needed. Never while it calculates."""
        with self.guard:
            self._kill()

    def _write(self,row):
        self.proc.stdin.write(json.dumps(row,ensure_ascii=False).encode()+b"\n")
        self.proc.stdin.flush()

    def _ask(self,jid,request,fast):
        self.start()
        self._write(dict(id=jid,request=request,fast=fast,one=self.one))
        return self.proc,self.lines

    def _look_after(self,card):
        """A worker died, for example without memory, and one worker finished the card. It would stay alone, so the next card
        gets a new calculator, which counts the free memory again."""
        audit = card.get("audit") if isinstance(card,dict) else None
        died = isinstance(audit,dict) and bool(audit.get("workers_restarted"))
        if died and not self.one:
            self.one = self.died
            logging.warning("a worker died: %s",audit["workers_restarted"])
            with self.guard:
                self._kill()
        self.died = died

    def run(self,request,on_update,cancel,fast=False):
        """-> ("result",card) | ("cancelled",None) | ("error",code) | ("slow",None): asked for the fast way, which does not work"""
        self.serial += 1
        jid,asked = self.serial,None
        heard = last = time.monotonic()
        try:
            proc,lines = self._ask(jid,request,fast)
            while True:
                now = time.monotonic()
                if now-last>JUMP:
                    heard = min(now,heard+now-last)
                    asked = asked and min(now,asked+now-last)
                    on_update(None)       # time estimates from before sleep are stale
                last = now
                if cancel.is_set() and asked is None:
                    asked = now
                    self._write(dict(cancel=jid))
                if (asked and now-asked>SOFT_CANCEL) or now-heard>SILENCE:
                    with self.guard:
                        self._kill()
                    return ("cancelled",None) if asked else ("error","calculator_silent")
                try:
                    line = lines.get(timeout=.05)
                except queue.Empty:
                    continue
                if line is None:
                    # The pipe closes a moment before the process is gone. Clear it, or the next card meets it.
                    with self.guard:
                        self._kill()
                    logging.error("calculator ended, code %s",proc.poll())
                    return ("cancelled",None) if asked or self.closed else ("error","calculator_stopped")
                heard = now
                row = json.loads(line)
                if row.get("id")!=jid:
                    continue
                if "slow" in row:
                    self.slow = bool(row["slow"])
                    on_update({})
                elif "update" in row:
                    if asked is None:
                        on_update(row["update"])
                elif "result" in row:
                    self._look_after(row["result"])
                    return "result",row["result"]
                elif "still" in row:
                    return "slow",None
                elif "restart" in row:
                    with self.guard:
                        self._kill()
                    if cancel.is_set():
                        return "cancelled",None
                    proc,lines = self._ask(jid,request,fast)
                elif "cancelled" in row:
                    return "cancelled",None
                else:
                    with self.guard:            # what broke it may still be in there, its number of workers for example
                        self._kill()
                    return "error",row.get("error","calculator_failed")
        except (OSError,ValueError,AttributeError):
            logging.exception("calculator")
            with self.guard:
                self._kill()
            return ("cancelled",None) if cancel.is_set() or self.closed else ("error","calculator_stopped")
