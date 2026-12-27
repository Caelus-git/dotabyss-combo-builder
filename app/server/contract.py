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
BOSSES = ("빙하","기아","천사","연옥","혜성")        # the tab of the bosses: BOSS_RESULT.md chapter 4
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


# Why a party stands beside the first place of a boss, in the order of the screen: what helps against this boss, then as above.
CURES = dict(빙하="boss_def_down",기아="boss_healer",천사="boss_charm",연옥="boss_miltiu")
WHY = (*CURES.values(),"def_down","mob","healer","tank","dealer")
ROWS = dict(healer=3,tank=3,dealer=2,mob=2)          # parties for one reason; the others have one
MUCH = 20                       # percent points of won fights from which it is much harder
ENDS = (100,135)                # the levels at both ends of the usual mean: at_ends of a card
LIMIT = 360                     # seconds of a fight against a boss
FALLS = .3                      # a member who falls in so many fights is named


class BadResult(ValueError):
    pass


def card_name(mode,crystal,length):
    return f"{mode}-{crystal}-{length}"


def card_names(void_unlocked):
    gems = CRYSTALS if void_unlocked else CRYSTALS[:1]
    return [card_name(m,c,n) for m in MODES for c in gems for n in LENGTHS]


def boss_names(void_unlocked):
    gems = CRYSTALS if void_unlocked else CRYSTALS[:1]
    return [f"boss-{b}-{m}-{c}" for b in BOSSES for m in MODES for c in gems]


ALL_CARDS,BOSS_CARDS = card_names(True),boss_names(True)


# The level of each boss in the main story VERY HARD: marked in the choice, and chosen as long as nobody chose. A new chapter: change it here.
VERY_HARD = {"빙하":66,"기아":71,"천사":76,"연옥":96,"혜성":106}
AFFECTION = {15:5,30:10}        # how far the characters were raised: the points that the calculator hears


def usual(boss,lists):
    """The level without a choice."""
    here = lists["boss_level"][boss]
    return VERY_HARD[boss] if VERY_HARD[boss] in here else here[0]


def level_lists(value):
    """{level: [...], boss_level: {boss: [...]}}: what can be chosen in the tab of the bosses. Only the calculator knows it.
    The usual level of a boss is usual(), the one of the characters is none, a mean of several."""
    def fits(rows):
        return isinstance(rows,list) and rows and all(type(n) is int and 0<n<1000 for n in rows) and len(set(rows))==len(rows)
    _need(isinstance(value,dict) and fits(value.get("level")) and isinstance(value.get("boss_level"),dict)
          and set(value["boss_level"])==set(BOSSES) and all(map(fits,value["boss_level"].values())),"levels")
    return dict(level=value["level"],boss_level={b:value["boss_level"][b] for b in BOSSES})


def levels(view,boss,lists):
    """The two chosen levels as the calculator hears them. The one of the boss is always said. A level that the calculator does not
    know (any more) counts as not chosen."""
    here,own = (view.get("boss_levels") or {}).get(boss),view.get("level")
    return dict(boss_level=here if here in lists["boss_level"][boss] else usual(boss,lists),level=own if own in lists["level"] else None)


def takes_bond(value):
    """What a calculator says of itself: the points of AFFECTION that it can calculate with. None: it does not know them, and is not asked."""
    _need(value is None or isinstance(value,list) and set(AFFECTION.values())<=set(value),"bond")
    return value is not None


def request(profile,card,lists=None,bond=False):
    """Only what changes the calculation: values of characters that are not owned stay in the profile.
    void_unlocked is always True: card_names() has 허공 cards only when it is unlocked, and a 붕괴 card must not depend on it.
    lists, bond: what this calculator lets the user choose. One that does not know it is asked as ever, so its saved cards stay."""
    _need(card in ALL_CARDS or card in BOSS_CARDS,"card")
    if card in BOSS_CARDS:
        _,name,mode,crystal = card.split("-")
        rest = dict(boss=name,**(levels(profile.get("view") or {},name,lists) if lists else {}))
    else:
        mode,crystal,length = card.split("-")
        rest = dict(length=int(length))
    if bond:
        rest["bond"] = AFFECTION[profile.get("affection",min(AFFECTION))]
    owned = {str(i) for i in profile["owned"]}
    return dict(schema=SCHEMA,owned=sorted(profile["owned"]),breakthrough_mode=profile["breakthrough_mode"],
                breakthroughs={str(k):v for k,v in sorted(profile["breakthroughs"].items(),key=lambda x:int(x[0]))
                               if v and str(k) in owned}
                if profile["breakthrough_mode"]=="custom" else {},
                tracked_gear=sorted(profile["tracked_gear"]),void_unlocked=True,mode=mode,crystal=crystal,**rest)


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


def name_of(req):
    return f"boss-{req['boss']}-{req['mode']}-{req['crystal']}" if "boss" in req else card_name(req["mode"],req["crystal"],req["length"])


def empty(req,reason=None):
    """The view of a card without a result."""
    fields = ("best","tied",*(("raised","hard","nobody") if "boss" in req else ("position","assault","survival","def_down",*MOB,"dealer")))
    return dict({k:None for k in fields},**(dict(swaps=[],falls=[],notes=[],times=[],risk=None) if "boss" in req else {}),
                relaxed=[],warnings=[],shortage=None,reason=reason,assumed=assumed({},req))


def hint(view):
    """Names only, of the first place of a finished card: a start for the search of a boss card."""
    return {k:view["best"][k] for k in (*LANE_MAX,"wind")}


def difference(value,vague):
    """What a swap costs. vague: the size of the win share says nothing here, so only harder or much harder leaves the server."""
    if value is None:
        return None
    _need(isinstance(value,dict) and value.get("kind") in ("time","win","progress") and type(value.get("same")) is bool,"difference")
    if value["same"]:
        return dict(kind="same")
    n = value.get("value")
    _need(type(n) in (int,float) and math.isfinite(n) and abs(n)<=(360 if value["kind"]=="time" else 100),"difference.value")
    n = round(n)
    if n==0:
        return dict(kind="same")
    if value["kind"]=="progress" or value["kind"]=="win" and vague:         # progress: nobody wins, so how far it gets. In words only
        return dict(kind="easier" if n>0 else "much_harder" if n<=-MUCH else "harder")
    return dict(kind=value["kind"],value=n)


def swaps(value,best,req,vague):
    """[{why, party, leaves, difference, reason}]: one member (a tank or a dealer: with a change of the lanes) for a reason or for several."""
    _need(isinstance(value,list) and len(value)<=20,"swaps")
    owned,ticked,out,count,seen = set(req["owned"]),req["tracked_gear"],[],{},set()
    for row in value:
        _need(isinstance(row,dict),"swaps")
        why = [row["why"]] if isinstance(row.get("why"),str) else row.get("why")
        _need(isinstance(why,list) and why and all(isinstance(w,str) for w in why) and len(set(why))==len(why),"swaps.why")
        why = list(dict.fromkeys("mob" if w=="mob_all" else w for w in why))        # one line on the screen, as in the main tab
        _need(set(why)<=set(WHY) and all(w not in CURES.values() or w==CURES.get(req["boss"]) for w in why),"swaps.why")
        what = "swaps."+why[0]
        new = party(row.get("party"),owned,ticked,what)
        leaves = row["leaves"] if row.get("leaves") in LEAVES else None if new else row.get("leaves")
        if new:
            _need(best is not None,what)
            old,now = ({i for lane in LANE_MAX for i in p[lane]} for p in (best,new))
            _need(len(old-now)==len(now-old)==1,what+".change")
            key = json.dumps([new[lane] for lane in LANE_MAX])
            if key in seen and why==["mob"] and "mob" in next(r["why"] for r in out if r["party"] and json.dumps([r["party"][lane] for lane in LANE_MAX])==key):
                continue                # one dealer for both kinds of small enemies
            _need(key not in seen,what+".twice")
            seen.add(key)
        else:
            _need(isinstance(row.get("reason"),str) and leaves is None,what+".reason")
            if why==["mob"] and any("mob" in r["why"] for r in out):
                continue                # nobody for the other kind
        for w in why:
            count[w] = count.get(w,0)+1
            _need(count[w]<=ROWS.get(w,1),what+".rows")
        out.append(dict(why=sorted(why,key=WHY.index),party=new,leaves=leaves,difference=difference(row.get("difference"),vague) if new else None,
                        reason=None if new else row["reason"]))
    if any("mob" in r["why"] and r["party"] for r in out):
        out = [r for r in out if r["why"]!=["mob"] or r["party"]]
    return sorted(out,key=lambda r:WHY.index(r["why"][0]))


def times(rows,req):
    """[{level, seconds, often}] of the first place: at both ends of the mean, or at the chosen level. often: it wins at least half of its fights.
    The calculator counts a lost fight as LIMIT seconds; here is the mean of the won ones, None where it often loses."""
    rows = rows or []
    _need(isinstance(rows,list) and len(rows) in (0,1 if req.get("level") else 2) and all(isinstance(r,dict) for r in rows),"at_ends")
    out = []
    for level,row in zip([req["level"]] if req.get("level") else ENDS,rows):
        share,n = row.get("share"),row.get("seconds")
        _need(type(share) in (int,float) and 0<=share<=1 and (n is None or type(n) in (int,float) and math.isfinite(n) and 0<=n<=LIMIT),"at_ends")
        won = (n-(1-share)*LIMIT)/share if n is not None and share>=.5 else 0
        out.append(dict(level=level,seconds=max(1,round(won)) if won>0 else None,often=share>=.5))
    return out


def risk(card,req,ends):
    """Where the first place loses more than half of its fights: "all" (at the chosen level, or over the whole range of the mean), a level (only
    with characters at this lower end of the mean) or None. `weak` of the card says the first, the ends the second. Results from before `weak`: both by the ends, or by the card."""
    weak,low = card.get("weak"),len(ends)==2 and not ends[0]["often"]
    if weak is None:
        share = card["win_share"] if "win_share" in card else (card.get("audit") or {}).get("share")
        weak = not any(e["often"] for e in ends) if ends else card.get("raised") or card.get("hard") or type(share) in (int,float) and share<.5
    return "all" if weak else ends[0]["level"] if low else None


def boss_public(card,req):
    """The same for a card of the tab of the bosses."""
    _need(all(k not in card or card[k]==req.get(k) for k in ("boss","level","boss_level")),"boss")
    owned,ticked,status = set(req["owned"]),req["tracked_gear"],card["status"]
    best = party(card.get("best"),owned,ticked,"best")
    _need(status!="done" or best is not None,"best")
    raised,hard = (card.get(k) or False for k in ("raised","hard"))
    _need(type(raised) is bool and type(hard) is bool,"raised")
    _need(type(card.get("weak") or False) is bool,"weak")
    falls = card.get("falls") or []
    _need(isinstance(falls,list) and all(isinstance(f,dict) and type(f.get("share")) in (int,float) and 0<=f["share"]<=1 for f in falls),"falls")
    down = _ids([f.get("id") for f in sorted(falls,key=lambda f:-f["share"]) if f["share"]>=FALLS],8,"falls")
    notes = card.get("notes",[])
    _need(isinstance(notes,list),"notes")
    notes = [n if isinstance(n,dict) else dict(code=n) for n in notes]
    _need(all(isinstance(n.get("code"),str) for n in notes),"notes")
    notes = [dict(code=n["code"],ids=_ids(n.get("ids") or [],8,"notes")) for n in notes]
    if best:
        members = {i for lane in LANE_MAX for i in best[lane]}
        _need(set(down)<=members and all(set(n["ids"])<=members for n in notes),"falls")
    ends = times(card.get("at_ends"),req) if status=="done" else []
    return dict(best=best if status!="impossible" else None,tied=party(card.get("tied"),owned,ticked,"tied"),raised=raised,hard=hard,
                swaps=swaps([] if card.get("swaps") is None else card["swaps"],best,req,raised or req["boss"]=="혜성"),falls=down,notes=notes,
                risk=risk(card,req,ends) if status=="done" else None,times=[dict(level=r["level"],seconds=r["seconds"]) for r in ends if r["seconds"]])


def assumed(card,req):
    """{bond, worn} as far as the calculator says it: what the page may claim. Results from before it was known say nothing."""
    said = card.get("assumed")
    _need(said is None or isinstance(said,dict),"assumed")
    said = said or {}
    bond,worn = said.get("bond"),said.get("worn")
    _need("bond" not in said or type(bond) is int and 1<=bond<=10,"bond")
    _need("worn" not in said or type(worn) is bool,"worn")
    _need(bond is None or bond==req.get("bond",bond),"bond")            # a card of the other setting
    return dict(bond=bond,worn=bool(worn))


def common(card,req):
    """What both kinds of cards say in the same way."""
    warnings,relaxed,shortage = card.get("warnings") or [],card.get("relaxed") or [],card.get("shortage")
    _need(isinstance(warnings,list) and all(isinstance(w,dict) and w.get("code") for w in warnings),"warnings")
    _need(isinstance(relaxed,list),"relaxed")
    _need(shortage is None or isinstance(shortage,dict),"shortage")
    return dict(relaxed=[str(c) for c in relaxed],warnings=[dict(code=str(w["code"]),id=w.get("id")) for w in warnings if w["code"] not in UNSAID],
                shortage=shortage,reason=card.get("reason"),assumed=assumed(card,req))


def public(card,req):
    """Validated view of a calculator card. `audit` never leaves the server."""
    _need(isinstance(card,dict) and card.get("schema")==SCHEMA,"schema")
    status = card.get("status")
    _need(status in STATUSES,"status")
    _need(card.get("card")==name_of(req),"card")
    if "boss" in req:
        return dict(state=status,**boss_public(card,req),**common(card,req))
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
    return dict(state=status,best=best if status!="impossible" else None,
                tied=party(card.get("tied"),owned,ticked,"tied"),
                position=party(card.get("position"),owned,ticked,"position"),
                assault=assault,survival=survival,def_down=down,**mobs,dealer=dealer,**common(card,req))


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
