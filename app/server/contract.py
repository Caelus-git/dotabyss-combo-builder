"""Result format v1 (research/precompute/RESULT_SCHEMA_KO.md): requests, keys, validation, public view."""
import hashlib
import json
import math
from pathlib import Path

SCHEMA = 1
BETTER = 0.15                   # the other crystal must be this much stronger before a card points to it (user, 2026-12-23)
MODES = ("idle","manual")
CRYSTALS = ("붕괴","허공")
LENGTHS = (60,120)             # 180 is gone since 2026-12-23 (user); 120 stands for every longer fight
STATUSES = ("running","done","impossible","error")
UNSAID = {"hard_to_play"}       # the calculator warns, the app does not (user, 2026-12-23): every party is ranked alike
LANE_MAX = dict(front=2,back=6,assist=3)
# The items the user ticks: {code: item numbers}. All other recommended equipment is taken as owned.
_ROWS = json.loads((Path(__file__).resolve().parents[1]/"web/data/equipment.json").read_text(encoding="utf-8"))["tracked"]
TRACKED = {row["code"]:set(row["ids"]) for row in _ROWS}
SINGLE = {row["code"] for row in _ROWS if row["single"]}        # one holder; of the others there are as many as needed
SURVIVAL = ("healer","tank")
LEAVES = ("area","single","other")      # who makes room for the healer or the tank
BY = ("heal","damage")                  # why this healer: heals the most, or costs the least damage
# Strong against many small enemies, {field: who may come in}: 엘렉트라 or 히마리; 크리스티, who hits every enemy.
MOB = dict(mob={1300008,1200017},mob_all={1300037})


class BadResult(ValueError):
    pass


def card_name(mode,crystal,length):
    return f"{mode}-{crystal}-{length}"


def card_names(void_unlocked):
    gems = CRYSTALS if void_unlocked else CRYSTALS[:1]
    return [card_name(m,c,n) for m in MODES for c in gems for n in LENGTHS]


ALL_CARDS = card_names(True)


def request(profile,card):
    """Only what changes the calculation: values of characters that are not owned stay in the profile.
    void_unlocked is always True: card_names() has 허공 cards only when it is unlocked, and a 붕괴 card must not depend on it."""
    _need(card in ALL_CARDS,"card")
    mode,crystal,length = card.split("-")
    owned = {str(i) for i in profile["owned"]}
    return dict(schema=SCHEMA,owned=sorted(profile["owned"]),breakthrough_mode=profile["breakthrough_mode"],
                breakthroughs={str(k):v for k,v in sorted(profile["breakthroughs"].items(),key=lambda x:int(x[0]))
                               if v and str(k) in owned}
                if profile["breakthrough_mode"]=="custom" else {},
                tracked_gear=sorted(profile["tracked_gear"]),void_unlocked=True,mode=mode,crystal=crystal,length=int(length))


def key(req,versions):
    text = json.dumps([req,versions],ensure_ascii=False,sort_keys=True,separators=(",",":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _need(ok,what):
    if not ok:
        raise BadResult(what)


def _ids(value,limit,what):
    _need(isinstance(value,list) and len(value)<=limit,what)
    ids = [int(i) for i in value if i is not None]
    _need(len(set(ids))==len(ids),what)
    return ids


def party(value,owned,ticked=(),what="party"):
    """A party for the screen: only known fields, only owned characters and ticked items, one holder for a SINGLE one."""
    if value is None:
        return None
    _need(isinstance(value,dict),what)
    lanes = {lane:_ids(value.get(lane,[]),limit,f"{what}.{lane}") for lane,limit in LANE_MAX.items()}
    _need(lanes["front"] and lanes["back"],f"{what}.empty")
    members = [i for ids in lanes.values() for i in ids]
    _need(len(set(members))==len(members) and set(members)<=owned,f"{what}.members")
    gear = value.get("gear") or {}
    _need(isinstance(gear,dict) and all(isinstance(v,list) and all(type(g) is int for g in v) for v in gear.values()),
          f"{what}.gear")
    used = [g for v in gear.values() for g in v]
    for code,ids in TRACKED.items():
        held = sum(g in ids for g in used)
        _need(not held or code in ticked and (held==1 or code not in SINGLE),f"{what}.gear.{code}")
    mantle = value.get("mantle_order")
    mantle = [] if mantle is None else mantle        # results from before it stay valid
    _need(isinstance(mantle,list) and all(type(i) is int for i in mantle) and len(set(mantle))==len(mantle)
          and set(mantle)<=set(lanes["back"]),f"{what}.mantle_order")
    loss = value.get("loss_percent")
    _need(loss is None or (type(loss) in (int,float) and loss==loss and abs(loss)<=100),f"{what}.loss")
    return dict(lanes,wind=bool(value.get("wind")),crystal_back=value.get("crystal_back"),
                crystal_front=value.get("crystal_front"),loss_percent=loss,
                gear={str(k):v for k,v in gear.items() if v},mantle_order=mantle)


def option(value,owned,ticked,what):
    """{party, loss_percent, reason}: a party for a purpose, or the code of why there is none."""
    _need(isinstance(value,dict),what)
    loss,reason = value.get("loss_percent"),value.get("reason")
    _need(type(loss) not in (int,float) or loss==loss and abs(loss)<=100,f"{what}.loss")
    out = dict(party=party(value.get("party"),owned,ticked,what),
               loss_percent=loss if type(loss) in (int,float) else None,reason=None if reason is None else str(reason))
    if out["party"] and out["loss_percent"] is None:
        out["loss_percent"] = out["party"]["loss_percent"]
    return out


def choices(value,best,owned,ticked,kind):
    """{options, reason}: parties with one healer, tank or dealer more: one for each kind that leaves (dealer: for each of the two in the
    front). For a healer two groups of them: the best healer first, then the one who costs the least damage. Exactly one member leaves and one comes."""
    what = kind if kind=="dealer" else f"survival.{kind}"
    _need(isinstance(value,dict) and isinstance(value.get("options"),list) and len(value["options"])<=dict(healer=6,tank=3,dealer=2)[kind],what)
    out,differ,healers = [],set(),dict(heal=set(),damage=set())
    for row in value["options"]:
        new = option(row,owned,ticked,what)
        _need(new["party"] and best,what)
        old,now = ({lane:set(p[lane]) for lane in LANE_MAX} for p in (best,new["party"]))
        gone,come = ({lane:a[lane]-b[lane] for lane in LANE_MAX} for a,b in ((old,now),(now,old)))
        moves = {k:(len(gone[k]),len(come[k])) for k in LANE_MAX}
        _need(moves==dict(healer=dict(front=(0,0),back=(1,1),assist=(0,0)),tank=dict(front=(0,1),back=(1,0),assist=(0,0)),
                          dealer=dict(front=(1,0),back=(0,1),assist=(0,0)))[kind]
              and not set().union(*come.values()) & set().union(*old.values()),what)
        leaves = row.get("leaves")
        _need(leaves is None if kind=="dealer" else leaves in LEAVES,what)
        by = row.get("by")
        _need(by in BY if kind=="healer" else by is None,what)
        if by:
            healers[by] |= come["back"]
        differ.add((by,min(gone["front"]) if kind=="dealer" else leaves))
        out.append(dict(party=new["party"],loss_percent=new["loss_percent"],leaves=leaves,by=by))
    order = [o["by"] for o in out if o["by"]]
    _need(len(differ)==len(out) and order==sorted(order,key=BY.index) and order[:1]!=["damage"]     # another front member, another kind
          and len(healers["damage"])<=1 and not healers["heal"] & healers["damage"],what)
    return dict(options=out,reason=None if value.get("reason") is None else str(value["reason"]))


def public(card,req):
    """Validated view of a calculator card. `audit` never leaves the server."""
    _need(isinstance(card,dict) and card.get("schema")==SCHEMA,"schema")
    status = card.get("status")
    _need(status in STATUSES,"status")
    _need(card.get("card")==card_name(req["mode"],req["crystal"],req["length"]),"card")
    owned,ticked = set(req["owned"]),req["tracked_gear"]
    best = party(card.get("best"),owned,ticked,"best")
    _need(status!="done" or best is not None,"best")
    assault = card.get("assault")
    if assault is not None:
        assault = dict(option(assault,owned,ticked,"assault"),needed=bool(assault.get("needed")))
    survival = card.get("survival")         # missing in the results of older calculators
    if survival is not None:
        _need(isinstance(survival,dict),"survival")
        survival = {k:choices(survival[k],best,owned,ticked,k) for k in SURVIVAL if survival.get(k) is not None}
    down = card.get("def_down")             # the same: older calculators do not know it
    if down is not None:
        down = option(down,owned,ticked,"def_down")
        _need(not down["party"] or (req["mode"],req["crystal"])==("manual","붕괴"),"def_down")
    mobs = {k:None if card.get(k) is None else option(card[k],owned,ticked,k) for k in MOB}      # the same again
    for k,row in mobs.items():
        if row and row["party"]:            # one back member for one of these, and none of the three leaves; the order may differ
            _need(best is not None,k)
            old,new = set(best["back"]),set(row["party"]["back"])
            _need(len(old-new)==len(new-old)==1 and new-old<=MOB[k] and not new-old & {*best["front"],*best["assist"]}
                  and not old-new & set().union(*MOB.values()),k)
    dealer = card.get("dealer")             # the same
    if dealer is not None:
        dealer = choices(dealer,best,owned,ticked,"dealer")
    warnings = card.get("warnings") or []
    _need(isinstance(warnings,list) and all(isinstance(w,dict) and w.get("code") for w in warnings),"warnings")
    relaxed = card.get("relaxed") or []
    _need(isinstance(relaxed,list),"relaxed")
    shortage = card.get("shortage")
    _need(shortage is None or isinstance(shortage,dict),"shortage")
    return dict(state=status,best=best if status!="impossible" else None,
                tied=party(card.get("tied"),owned,ticked,"tied"),
                position=party(card.get("position"),owned,ticked,"position"),
                assault=assault,survival=survival,def_down=down,**mobs,dealer=dealer,relaxed=[str(c) for c in relaxed],
                warnings=[dict(code=str(w["code"]),id=w.get("id")) for w in warnings if w["code"] not in UNSAID],
                shortage=shortage,reason=card.get("reason"))


def mean(card):
    """Boss damage of the first place, for the comparison of two cards in the server only. None: not said."""
    audit = card.get("audit") if isinstance(card,dict) else None
    value = audit.get("mean") if isinstance(audit,dict) else None
    return value if type(value) in (int,float) and math.isfinite(value) and value>0 else None


def other_crystal(card):
    """-> (the same card with the other crystal, that crystal)"""
    mode,crystal,length = card.split("-")
    other = CRYSTALS[1-CRYSTALS.index(crystal)]
    return card_name(mode,other,length),other


def fraction(progress):
    """0..1 or None. Counts stay inside; the screen only draws a bar."""
    if not isinstance(progress,dict):
        return None
    done,total = progress.get("done"),progress.get("total")
    if type(done) not in (int,float) or type(total) not in (int,float) or total<=0:
        return None
    return round(max(0,min(1,done/total)),3)


def seconds_left(progress):
    """Whole seconds until this card ends, or None while unknown."""
    value = progress.get("seconds_left") if isinstance(progress,dict) else None
    return value if type(value) is int and 0<=value<=86400 else None
