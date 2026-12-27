"""Which card to calculate next. The viewed card first, then the same mode, then the rest.
The cards of the bosses have a calculator of their own and start when their tab is opened for the first time. Only one card at a
time is calculated. Another level of the bosses or of the characters makes other cards of the same names; the finished ones are saved
like all others and come back at once. In their tab the viewed mode comes first: the other crystal of the viewed boss, then the other
bosses. The other mode follows in the same order, then the main cards.
A card that is chosen on the screen is calculated at once, in place of the running one. Only a card of another boss or of another level that
needs no more than NEARLY seconds is finished first.
A card that was calculated without the fast library searched less. It stays on the screen, and after all others it is
calculated anew as soon as the library works. Whether it does shows with the first card of a start."""
import logging
import threading
import time

import adapter
import contract


NEARLY = 20


class Entry:
    def __init__(self,card,req,key):
        self.card,self.req,self.key = card,req,key
        self.state,self.view,self.progress,self.saved = "waiting",None,None,False
        self.slow = self.tried = False      # calculated the slow way; a new calculation has failed
        self.mean = None                    # never sent: only for _better()
        self.ends = None                    # monotonic time of the expected end, None while unknown

    def public(self):
        base = self.view or contract.empty(self.req)
        left = None
        if self.state=="running" and self.ends is not None:
            left = max(0,round(self.ends-time.monotonic()))
        levels = dict(levels=[self.req["boss_level"],self.req["level"]]) if "level" in self.req else {}         # as asked: the window knows which it wants
        return dict(base,**levels,card=self.card,state=self.state,progress=self.progress,seconds_left=left,saved=self.saved,
                    stages=self.req["breakthroughs"] if self.req.get("breakthrough_mode")=="custom" else None)


class Planner:
    def __init__(self,calculator,results,versions,boss=None,bond=False):
        """boss: (calculator, versions, lists of levels, bond) for the cards of the bosses, None: there are none.
        bond: whether the affection can be chosen."""
        self.calc,self.results,self.versions = calculator,results,versions
        self.boss,self.boss_versions,self.levels,self.boss_bond = boss or (None,None,None,False)
        self.bond = bond
        self.bosses = False             # their tab was open once since the start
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

    def _calc(self,entry):
        return self.boss if "boss" in entry.req else self.calc

    def plan(self,profile,focus):
        with self.cond:
            names = contract.card_names(profile["void_unlocked"])
            self.bosses |= bool(self.boss) and focus.startswith("boss-")
            if self.bosses:
                names += contract.boss_names(profile["void_unlocked"])
            self.entries = {name:self._entry(profile,name) for name in names}
            self.paused = False
            self._focus(focus)

    def _entry(self,profile,name):
        """The present one, if it asks for the same. Else a new one, with its saved result."""
        req = contract.request(profile,name,self.levels,self.boss_bond if name in contract.BOSS_CARDS else self.bond)
        key = contract.key(req,self.boss_versions if "boss" in req else self.versions)
        for old in (self.entries.get(name),"boss" in req and self.current):      # a level that comes back while its card still runs
            if old and old.key==key:
                return old
        entry = Entry(name,req,key)
        view,slow,mean = self.results.load(key,req)
        if view:
            entry.state,entry.view,entry.saved,entry.slow,entry.mean = view["state"],view,True,slow,mean
        return entry

    def look(self,profile,focus):
        """Another card on the screen, or another level. Never restarts what the user stopped."""
        with self.cond:
            self.entries = {n:self._entry(profile,n) if "boss" in e.req else e for n,e in self.entries.items()}
            self._focus(focus)

    def _focus(self,focus):
        self.focus = focus if focus in self.entries else next(iter(self.entries),None)
        entry = self.entries.get(self.focus)
        now = self.current
        gone = now and self.entries.get(now.card) is not now
        if now and (gone or entry and entry is not now and entry.state=="waiting" and not self.paused) and not self._nearly(now,entry,gone):
            self.cancel.set()
        self._changed()

    def _nearly(self,now,entry,gone):
        """Another boss or level was chosen and the running card is as good as there, by the time that the screen shows."""
        if entry is None or "boss" not in entry.req or "boss" not in now.req or now.ends is None or now.ends-time.monotonic()>NEARLY:
            return False
        if gone:                    # only for another level; its result is saved for the time when the level comes back
            same = self.entries.get(now.card)
            return bool(same) and {**same.req,"level":0,"boss_level":0}=={**now.req,"level":0,"boss_level":0}
        return now.req["boss"]!=entry.req["boss"]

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
            allowed = contract.card_names(False)+contract.boss_names(False)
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
            # busy: the name of the card that is calculated. It may show another state: an old card calculated anew, or one of another level.
            return dict(cards={n:dict(e.public(),again=self._again(e),better_crystal=self._better(e)) for n,e in self.entries.items()},paused=self.paused,
                        slow=(self._calc(self.current) if self.current else self.calc).slow,busy=self.current.card if self.current else None)

    def wait(self,version,timeout):
        with self.cond:
            self.cond.wait_for(lambda:self.version!=version or self.closing,timeout)
            return self.version

    def close(self):
        with self.cond:
            self.closing = True
            self.cancel.set()
            self._changed()
        for calc in filter(None,(self.calc,self.boss)):
            calc.close()
        self.thread.join(8)

    def _again(self,entry):
        return entry.slow and not entry.tried and not self._calc(entry).slow

    def _better(self,entry):
        """The other crystal if its first place is clearly stronger. Both cards are finished and none is calculated anew."""
        if "boss" in entry.req:
            return None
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
        return min(waiting,key=lambda e:(e.card!=self.focus,("boss" in e.req)!=("boss" in look),e.req["mode"]!=look["mode"],
                                         "boss" in look and e.req.get("boss")!=look["boss"],e.req["crystal"]!=look["crystal"],order.index(e.card)))

    def _hints(self,entry):
        """For a boss: the names of the first places that are there already, of the same boss and of the main cards of this roster."""
        return [contract.hint(e.view) for e in self.entries.values()
                if e is not entry and e.state=="done" and e.req.get("boss",entry.req["boss"])==entry.req["boss"]]

    def _alone(self,calc):
        """The other calculator waits with its processes in memory. Where that costs this one workers, it ends."""
        other = self.calc if calc is self.boss else self.boss
        if other and other.pid and not calc.pid and adapter.tight():
            logging.info("memory: the resting calculator ends")
            other.rest()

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
                calc = self._calc(entry)
                ask = dict(entry.req,hints=self._hints(entry)) if calc is self.boss else entry.req
                self._changed()

            def update(row):
                with self.cond:
                    if self.entries.get(entry.card) is not entry or self.cancel.is_set():
                        return
                    if row is None:
                        entry.ends = None
                        self._changed()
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
                self._alone(calc)
                kind,value = calc.run(ask,update,self.cancel,again)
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
                    slow = calc.slow and view["state"]=="done"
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
                    entry.view = contract.empty(entry.req,value)
                self._changed()
