"""Saved roster and saved results. A damaged file is kept aside, never overwritten."""
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import threading
import time

import contract

SCHEMA = 1
FILES = ("profile.json","profile.bak.json")
LOCKED = 6          # seconds that another program may keep the roster at the start
VIEW = dict(mode="idle",crystal="붕괴",length=60,boss=contract.BOSSES[0],level=None,boss_levels={})


def atomic(path,text):
    temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        binary = isinstance(text,bytes)
        with temp.open("wb" if binary else "w",encoding=None if binary else "utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(6):
            try:
                os.replace(temp,path)
                return
            except PermissionError:      # a virus scanner can hold the file for a moment
                if attempt==5:
                    raise
                time.sleep(.05*2**attempt)
    except BaseException:
        with suppress(OSError):
            temp.unlink(missing_ok=True)
        raise


def sweep(folder):
    """What atomic() left behind when the PC went off. Only for the one program that holds the lock."""
    for path in Path(folder).glob("*.tmp"):
        if re.fullmatch(r".+\.\d+\.\d+\.tmp",path.name):
            with suppress(OSError):
                path.unlink()


class Locked(OSError):
    """The file is there and nobody knows what is in it. Not damage: it stays where it is."""


def patient(action,seconds):
    """action(), again for some seconds while another program keeps the file."""
    end = time.monotonic()+seconds
    while True:
        try:
            return action()
        except FileNotFoundError:
            raise
        except OSError as exc:
            if time.monotonic()>=end:
                raise Locked(*exc.args) from exc
            time.sleep(.1)


def fresh():
    return dict(schema=SCHEMA,owned=[],breakthrough_mode="custom",breakthroughs={},scanned=False,tracked_gear=[],check=[],affection=min(contract.AFFECTION),
                void_unlocked=False,view=dict(VIEW))


def clean_view(view):
    view = view if isinstance(view,dict) else {}
    level = lambda n:type(n) is int and 0<n<1000        # which ones there are, only the calculator knows: contract.levels()
    here = view.get("boss_levels") if isinstance(view.get("boss_levels"),dict) else {}
    if view.get("length")==180:         # an older version had this card too
        view = dict(view,length=120)
    return dict(mode=view.get("mode") if view.get("mode") in contract.MODES else VIEW["mode"],
                crystal=view.get("crystal") if view.get("crystal") in contract.CRYSTALS else VIEW["crystal"],
                length=view.get("length") if view.get("length") in contract.LENGTHS else VIEW["length"],
                boss=view.get("boss") if view.get("boss") in contract.BOSSES else VIEW["boss"],
                level=view["level"] if level(view.get("level")) else None,          # of the characters, for every boss; None: the usual mean
                boss_levels={b:here[b] for b in contract.BOSSES if level(here.get(b))})


def parse(data):
    """Strict where the roster is concerned, forgiving for the view."""
    if not isinstance(data,dict) or data.get("schema")!=SCHEMA:
        raise ValueError("schema")
    owned = data["owned"]
    if not isinstance(owned,list) or not all(type(i) is int and i>0 for i in owned):
        raise ValueError("owned")
    mode,values = data.get("breakthrough_mode","default"),data.get("breakthroughs",{})
    if mode not in ("default","custom") or not isinstance(values,dict):
        raise ValueError("breakthroughs")
    values = {str(int(k)):v for k,v in values.items()}
    if not all(type(v) is int and 0<=v<=9 for v in values.values()) or type(data.get("void_unlocked",False)) is not bool:
        raise ValueError("breakthroughs")
    gear = data.get("tracked_gear",[])          # older files do not have it: nothing ticked
    if not isinstance(gear,list) or not all(isinstance(g,str) for g in gear):
        raise ValueError("tracked_gear")
    check = data.get("check")                   # read by a scan, not confirmed yet; a help only, so never a reason to refuse
    return dict(schema=SCHEMA,owned=sorted(set(owned)),breakthrough_mode=mode,breakthroughs=values,
                scanned=data.get("scanned") is True,         # only for the name of a button
                tracked_gear=sorted(set(gear)),
                affection=data["affection"] if type(data.get("affection")) is int and data["affection"] in contract.AFFECTION else min(contract.AFFECTION),
                check=sorted({i for i in check if type(i) is int}) if isinstance(check,list) else [],
                void_unlocked=data.get("void_unlocked",False),view=clean_view(data.get("view")))


class Profile:
    """profile.json + profile.bak.json (the last file that was read or written correctly)."""
    def __init__(self,root,known):
        self.root,self.known = Path(root),set(known)
        self.path,self.backup = self.root/"profile.json",self.root/"profile.bak.json"
        self.notice = None           # {code, file}
        self.rev = 0
        self.data = self._load()

    def _load(self):
        if not self.path.exists() and not self.backup.exists():
            return fresh()
        found = self._read(self.path)
        if found:
            return found
        saved = self._read(self.backup)         # before anything is moved: it can be locked too
        kept = self._set_aside(self.path)
        if saved:
            self.notice = dict(code="restored_backup",file=kept)
        else:
            saved = self._salvage(kept)
            kept_backup = self._set_aside(self.backup)
            if not saved["owned"] and kept_backup:
                earlier = self._salvage(kept_backup)
                if not kept or earlier["owned"]:
                    saved = earlier
            self.notice = dict(code="salvaged" if saved["owned"] else "roster_lost",file=kept or kept_backup)
        atomic(self.path,json.dumps(saved,ensure_ascii=False))
        return saved

    @staticmethod
    def _read(path,seconds=LOCKED,raw=False):
        """None: there is no file, or a damaged one. Locked: it could not be read."""
        try:
            data = patient(path.read_bytes,seconds)
        except FileNotFoundError:
            return None
        try:
            parsed = parse(json.loads(data.decode("utf-8-sig")))
            return data if raw else parsed
        except (ValueError,KeyError,TypeError):
            return None

    def _set_aside(self,path):
        if not path.exists():
            return None
        folder = self.root/"damaged"
        folder.mkdir(exist_ok=True)
        base = f"{path.stem}-{time.strftime('%Y%m%d-%H%M%S')}"
        target,n = folder/f"{base}.json",1
        while target.exists():
            target,n = folder/f"{base}-{n}.json",n+1
        patient(lambda:os.replace(path,target),LOCKED)
        return str(target)

    def _salvage(self,kept):
        """Character ids that are still readable inside the "owned" list of a cut or broken file."""
        result = fresh()
        if kept:
            text = patient(Path(kept).read_bytes,LOCKED).decode("utf-8","ignore")
            part = re.search(r'"owned"\s*:\s*\[([^\]"{}]*)',text)
            if part:
                result["owned"] = sorted({int(x) for x in re.findall(r"\b\d{7}\b",part[1])} & self.known)
            part = re.search(r'"breakthroughs"\s*:\s*\{([^{}\]]*)',text)
            if part:
                result["breakthroughs"] = {k:int(v) for k,v in re.findall(r'"(\d{7})"\s*:\s*(\d)\b',part[1])
                                           if int(k) in self.known}
            part = re.search(r'"breakthrough_mode"\s*:\s*"(custom|default)"',text)
            if part:
                result["breakthrough_mode"] = part[1]
            result["scanned"] = bool(re.search(r'"scanned"\s*:\s*true',text))
            part = re.search(r'"tracked_gear"\s*:\s*\[([^\]{}]*)',text)
            if part:
                result["tracked_gear"] = sorted(set(re.findall(r'"(\w+)"',part[1])) & set(contract.TRACKED))
            part = re.search(r'"affection"\s*:\s*(\d+)\b',text)
            if part and int(part[1]) in contract.AFFECTION:
                result["affection"] = int(part[1])
            result["void_unlocked"] = bool(re.search(r'"void_unlocked"\s*:\s*true',text))
        return result

    def view(self):
        """For the screen: characters and items this version does not know stay in the file but are not shown."""
        return dict(self.data,owned=[i for i in self.data["owned"] if i in self.known],
                    breakthroughs={k:v for k,v in self.data["breakthroughs"].items() if int(k) in self.known},
                    tracked_gear=[g for g in self.data["tracked_gear"] if g in contract.TRACKED],
                    check=[i for i in self.data["check"] if i in self.known])

    def save(self,changes):
        data = dict(self.data)
        if "owned" in changes:
            unknown = [i for i in self.data["owned"] if i not in self.known]
            if not set(changes["owned"])<=self.known:
                raise ValueError("owned")
            data["owned"] = [*changes["owned"],*unknown]
        if "tracked_gear" in changes:
            if not set(changes["tracked_gear"])<=set(contract.TRACKED):
                raise ValueError("tracked_gear")
            data["tracked_gear"] = [*changes["tracked_gear"],
                                    *(g for g in self.data["tracked_gear"] if g not in contract.TRACKED)]
        if "breakthroughs" in changes:       # also of characters that are not owned: owning again keeps the value
            values = {int(k):v for k,v in changes["breakthroughs"].items()}
            if not set(values)<=self.known:
                raise ValueError("breakthroughs")
            data["breakthroughs"] = {**{k:v for k,v in self.data["breakthroughs"].items() if int(k) not in self.known},
                                     **{str(k):values[k] for k in sorted(values)}}
        for field in ("breakthrough_mode","scanned","check","affection","void_unlocked","view"):
            if field in changes:
                data[field] = changes[field]
        data = parse(data)
        if data!=self.data:
            previous = self._read(self.path,1,raw=True)         # locked: not saved, the window tries again
            if previous is not None:
                atomic(self.backup,previous)
            atomic(self.path,json.dumps(data,ensure_ascii=False))
            self.data = data
            self.rev += 1
        return self.view()


class Results:
    """Finished cards, one file per request key."""
    KEEP = 600

    def __init__(self,root):
        self.root = Path(root)/"results"
        self.root.mkdir(parents=True,exist_ok=True)

    def load(self,key,req):
        """-> (card for the screen, whether it was calculated the slow way, its mean for the server) or (None,False,None)"""
        path = self.root/f"{key}.json"
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            if row["request"]!=req or row["card"]["status"] not in ("done","impossible"):
                raise ValueError("request")
            card,mean = contract.public(row["card"],req),contract.mean(row["card"])
        except OSError:                      # none, or locked
            return None,False,None
        except (ValueError,KeyError,TypeError):
            with suppress(OSError):
                path.unlink(missing_ok=True)     # derived data: calculating again is the repair
            return None,False,None
        with suppress(OSError):
            os.utime(path)
        return card,bool(row.get("slow")),mean

    def save(self,key,req,card,slow=False):
        atomic(self.root/f"{key}.json",json.dumps(dict(request=req,card=card,slow=slow),ensure_ascii=False))
        with suppress(OSError):              # tidying up is no reason to call this card unsaved
            files = sorted(self.root.glob("*.json"),key=lambda p:p.stat().st_mtime)
            for old in files[:-self.KEEP]:
                old.unlink(missing_ok=True)
