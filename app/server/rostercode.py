"""Roster codes. New: "N2", owned characters, ticked items and breakthroughs. "N1": without breakthroughs. Old: v0.1.2 (site/js/store.js), a bit mask of the
characters that are NOT owned, without items.

N2.<block>-<highest known number>-<mask>-<one digit each, end zeros cut>. ... .<item codes or 0>.<d|c>.<check>
   block = id // 100000, place = id % 100000 - 1, d = default breakthroughs, c = typed ones
"""
import base64
import hashlib
import json
import math
from pathlib import Path
import re

WAYS = dict(default="d",custom="c")
ORDER = json.loads(Path(__file__).with_name("legacy_order.json").read_text(encoding="utf-8"))


def _b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _check(body):
    return _b64(hashlib.sha256(body.encode()).digest()[:3])


def make(owned,known,gear,mode="default",values={}):
    values = {int(k):v for k,v in values.items()}
    parts = ["N2"]
    for block in sorted({i//100000 for i in known}):
        top = max(i%100000 for i in known if i//100000==block)
        mask = sum(1<<(i%100000-1) for i in owned if i//100000==block)
        digits = "".join(str(values.get(block*100000+n+1,0)) for n in range(top)).rstrip("0") or "0"
        parts.append(f"{block}-{top}-{_b64(mask.to_bytes((top+7)//8,'little'))}-{digits}")
    body = ".".join([*parts,"-".join(sorted(gear)) or "0",WAYS[mode]])
    return f"{body}.{_check(body)}"


def read(text):
    """-> owned and covered ids, item codes, way and values. gear and mode are None when the code does not say.
    ValueError when it is not a valid code."""
    text = text.strip()
    if not text.startswith(("N1.","N2.")):
        owned,covered = decode(text)
        return dict(owned=owned,covered=covered,gear=None,mode=None,values={})
    body,_,check = text.rpartition(".")
    if len(text)>2000 or not text.isascii() or check!=_check(body):
        raise ValueError("check")
    version,*blocks,last = body.split(".")
    mode = None
    if version=="N2":
        mode = next(k for k,v in WAYS.items() if v==last) if last in WAYS.values() else None
        if mode is None or len(blocks)<2:
            raise ValueError("mode")
        *blocks,last = blocks
    owned,covered,values = [],[],{}
    for part in blocks:
        block,top,mask = part.split("-",2)
        block,top = int(block),int(top)
        if not 0<top<=2000:
            raise ValueError("block")
        digits = ""
        if version=="N2":
            mask,_,digits = mask.rpartition("-")
            if not digits.isdigit() or len(digits)>top:
                raise ValueError("digits")
        bits = int.from_bytes(base64.urlsafe_b64decode(mask+"="*(-len(mask)%4)),"little")
        if bits>>top:
            raise ValueError("bits")
        covered += [block*100000+n+1 for n in range(top)]
        owned += [block*100000+n+1 for n in range(top) if bits>>n & 1]
        values.update({block*100000+n+1:int(d) for n,d in enumerate(digits) if d!="0"})
    return dict(owned=owned,covered=covered,gear=[] if last=="0" else last.split("-"),mode=mode,values=values)


def decode(text,order=ORDER):
    """-> (owned ids, ids the code knows about). ValueError when it is not a valid code."""
    text = text.strip()
    if "#o=" in text:
        text = text.split("#o=",1)[1]
    match = re.fullmatch(r"(?:[12]\.([1-9]\d*)|1)\.([\w-]+)",text,re.ASCII)
    if not match:
        raise ValueError("code")
    value = match[2]
    if match[1]:
        revs = [r for r in order["history"] if r["version"]==int(match[1])]
    else:
        revs = [r for r in order["history"] if math.ceil(math.ceil(r["count"]/8)*4/3)==len(value)]
    if len(revs)!=1:
        raise ValueError("version")
    rev = revs[0]
    data = base64.urlsafe_b64decode(value+"="*(-len(value)%4))
    if len(data)!=math.ceil(rev["count"]/8) or _b64(data)!=value:
        raise ValueError("length")
    ids = order["ids"][:rev["count"]]
    active = [i for i in ids if i not in rev["deleted"]]
    off = set()
    for bit in range(len(data)*8):
        if data[bit>>3]>>(bit%8) & 1:
            if bit>=len(ids) or ids[bit] not in active:
                raise ValueError("bits")
            off.add(ids[bit])
    return [i for i in active if i not in off],active


def legacy(saved,order=ORDER):
    """The browser record of v0.1.2 ({version, off, fresh, opts}) as fields of the profile."""
    rev = next((r for r in order["history"] if r["version"]==saved["version"]),None)
    off = saved["off"]
    if rev is None or not isinstance(off,list) or not all(type(i) is int for i in off):
        raise ValueError("version")
    active = [i for i in order["ids"][:rev["count"]] if i not in rev["deleted"]]
    if not set(off)<=set(active):
        raise ValueError("off")
    opts = saved["opts"] if isinstance(saved.get("opts"),dict) else {}
    mode = "manual" if opts.get("mode")=="tap" else "idle"
    return dict(owned=[i for i in active if i not in set(off)],
                tracked_gear=[code for code,name in (("bow","blackBow"),("dress","blackDress")) if opts.get(name) is True],
                void_unlocked=opts.get("voidUnlocked") is not False,view=dict(mode=mode,crystal="붕괴",length=60))


def encode(off,order=ORDER):
    """Only for tests: the same bytes as store.js encode()."""
    rev = order["history"][-1]
    data = bytearray(math.ceil(rev["count"]/8))
    for bit,cid in enumerate(order["ids"][:rev["count"]]):
        if cid in off:
            data[bit>>3] |= 1<<(bit%8)
    return f"1.{rev['version']}.{_b64(bytes(data))}"
