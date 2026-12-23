"""Which card to calculate next. The viewed card first, then the same mode, then the rest.
A card that was calculated without the fast library searched less. It stays on the screen, and after all others it is
calculated anew as soon as the library works. Whether it does shows with the first card of a start."""
import logging
import threading
import time

import contract


class Entry:
    def __init__(self,card,req,key):
        self.card,self.req,self.key = card,req,key
        self.state,self.view,self.progress,self.saved = "waiting",None,None,False
        self.slow = self.tried = False      # calculated the slow way; a new calculation has failed
        self.mean = None                    # never sent: only for _better()
        self.ends = None                    # monotonic time of the expected end, None while unknown

    def public(self):
        base = self.view or dict(best=None,tied=None,position=None,assault=None,survival=None,def_down=None,mob=None,mob_all=None,dealer=None,relaxed=[],warnings=[],
                                 shortage=None,reason=None)
        left = None
        if self.state=="running" and self.ends is not None:
            left = max(0,round(self.ends-time.monotonic()))
        return dict(base,card=self.card,state=self.state,progress=self.progress,seconds_left=left,saved=self.saved,
                    stages=self.req["breakthroughs"] if self.req.get("breakthrough_mode")=="custom" else None)


class Planner:
    def __init__(self,calculator,results,versions,on_active=lambda:None):
        self.calc,self.results,self.versions = calculator,results,versions
        self.cond = threading.Condition(threading.RLock())
        self.entries,self.focus,self.paused,self.closing = {},None,False,False
        self.current,self.cancel = None,threading.Event()
        self.version = 0
        self.thread = threading.Thread(target=self._loop,daemon=True)
        self.thread.start()

    def _changed(self):
        self.version += 1
        self.cond.notify_all()

    def touch(self):
        """Something else changed that the windows should hear about at once."""
        with self.cond:
            self._changed()

    def plan(self,profile,focus):
        with self.cond:
            names = contract.card_names(profile["void_unlocked"])
            entries = {}
            for name in names:
                req = contract.request(profile,name)
                key = contract.key(req,self.versions)
                entry = self.entries.get(name)
                if entry is None or entry.key!=key:
                    entry = Entry(name,req,key)
                    view,slow,mean = self.results.load(key,req)
                    if view:
                        entry.state,entry.view,entry.saved,entry.slow,entry.mean = view["state"],view,True,slow,mean
                entries[name] = entry
            self.entries = entries
            self.paused = False
            self._focus(focus)

    def look(self,focus):
        """Another card on the screen. Never restarts what the user stopped."""
        with self.cond:
            self._focus(focus)

    def _focus(self,focus):
        self.focus = focus if focus in self.entries else next(iter(self.entries),None)
        entry = self.entries.get(self.focus)
        now = self.current
        if now and (self.entries.get(now.card) is not now or
                    (entry and entry is not now and entry.state=="waiting" and not self.paused)):
            self.cancel.set()
        self._changed()

    def stop(self):
        with self.cond:
            self.paused = True
            self.cancel.set()
            self._changed()

    def reset(self):
        """The roster, items or breakthroughs changed: no old card may be shown as current. plan() starts again."""
        with self.cond:
            self.entries,self.focus,self.paused = {},None,False
            self.cancel.set()
            self._changed()

    def lock_void(self):
        """허공 was switched off: its cards are neither shown nor calculated. The others go on."""
        with self.cond:
            allowed = contract.card_names(False)
            self.entries = {n:e for n,e in self.entries.items() if n in allowed}
            self._focus(self.focus)

    def retry(self,card):
        with self.cond:
            entry = self.entries.get(card)
            if entry and entry.state=="error":
                entry.state,entry.view,entry.progress = "waiting",None,None
            self.paused = False
            self._changed()

    def snapshot(self):
        with self.cond:
            return dict(cards={n:dict(e.public(),again=self._again(e),better_crystal=self._better(e)) for n,e in self.entries.items()},paused=self.paused,
                        slow=self.calc.slow,busy=self.current is not None)

    def wait(self,version,timeout):
        with self.cond:
            self.cond.wait_for(lambda:self.version!=version or self.closing,timeout)
            return self.version

    def close(self):
        with self.cond:
            self.closing = True
            self.cancel.set()
            self._changed()
        self.calc.close()
        self.thread.join(8)

    def _again(self,entry):
        return entry.slow and not entry.tried and not self.calc.slow

    def _better(self,entry):
        """The other crystal if its first place is clearly stronger. Both cards are finished and none is calculated anew."""
        name,crystal = contract.other_crystal(entry.card)
        other = self.entries.get(name)
        if not other or any(e.state!="done" or e.mean is None or self._again(e) for e in (entry,other)):
            return None
        return crystal if other.mean>entry.mean*(1+contract.BETTER) else None

    def _next(self):
        if self.paused:
            return None
        waiting = [e for e in self.entries.values() if e.state=="waiting"] or \
            [e for e in self.entries.values() if self._again(e)]
        if not waiting:
            return None
        look = self.entries[self.focus].req
        order = list(self.entries)
        return min(waiting,key=lambda e:(e.card!=self.focus,e.req["mode"]!=look["mode"],
                                         e.req["crystal"]!=look["crystal"],order.index(e.card)))

    def _loop(self):
        while True:
            with self.cond:
                self.cond.wait_for(lambda:self.closing or self._next())
                if self.closing:
                    return
                entry = self.current = self._next()
                self.cancel.clear()
                again = entry.state!="waiting"          # its old card stays until the new one is there
                if not again:
                    entry.state,entry.ends = "running",None
                self._changed()

            def update(row):
                with self.cond:
                    if self.entries.get(entry.card) is not entry or self.cancel.is_set():
                        return
                    if again:
                        return self._changed()
                    row = row if isinstance(row,dict) else {}
                    # A whole running card, or only its progress part.
                    part = row.get("progress") if "progress" in row else row
                    value = contract.fraction(part)
                    if value is not None:
                        entry.progress = max(entry.progress or 0,value)
                        left = contract.seconds_left(part)
                        entry.ends = None if left is None else time.monotonic()+left
                    if row.get("status")=="running":
                        try:
                            entry.view = contract.public(row,entry.req)
                        except (contract.BadResult,ValueError,TypeError):
                            logging.exception("running card %s",entry.card)
                    self._changed()

            saved = slow = False
            try:
                kind,value = self.calc.run(entry.req,update,self.cancel,again)
                view = None
                if kind=="result":
                    try:
                        view = contract.public(value,entry.req)
                        if view["state"]=="running":
                            raise contract.BadResult("running as final")
                    except (contract.BadResult,ValueError,TypeError):
                        logging.exception("card %s",entry.card)
                        kind,value = "error","bad_result"
                if view and view["state"] in ("done","impossible"):
                    slow = self.calc.slow and view["state"]=="done"
                    try:
                        self.results.save(entry.key,entry.req,value,slow)
                        saved = True
                    except OSError:
                        logging.exception("result file")
            except Exception:
                logging.exception("planner")
                kind,value,view = "error","calculator_failed",None
            with self.cond:
                self.current = None
                if again and not (view and view["state"] in ("done","impossible")):
                    if kind not in ("cancelled","slow"):
                        logging.error("card %s, calculated again: %s",entry.card,value)
                        entry.tried = True
                elif view:
                    entry.state,entry.view,entry.progress = view["state"],view,None
                    entry.saved,entry.slow,entry.mean = saved or again and entry.saved,slow,contract.mean(value)
                elif kind=="cancelled":
                    entry.state,entry.progress = "waiting",None
                else:
                    logging.error("card %s: %s",entry.card,value)
                    entry.state,entry.progress = "error",None
                    entry.view = dict(best=None,tied=None,position=None,assault=None,survival=None,def_down=None,mob=None,mob_all=None,dealer=None,relaxed=[],warnings=[],
                                      shortage=None,reason=value)
                self._changed()
