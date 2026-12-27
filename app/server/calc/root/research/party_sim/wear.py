"""Scenario.armour: everybody wears the armour that the card recommends (fast21.armour, EQUIPMENT_CRITERIA_KO.md E12 and E15).

Armour counts as owned, there is no tick. Assists get nothing here: their dress is one of the ticked items (gear_runtime.TRACKED).
Only the effects count, neither the main value nor random options. What works once per party goes to one member:
  漆黒のアーマー     one front member who spends impact in the chain of the front crystal, the others wear the next armour of the sheet;
  エレメンタルマント  one back member, a healer before a second healer before others, else the last of the guide order;
  漆黒のマント       the next supporter with impact in the first four places.
Every other back member wears the フォレストマント. The series without a name below
(キルトメタルアーマー 1003, フォレスト 1001) have no effect in the simulator."""
from functools import lru_cache

import hashlib

from profiles import HERE,rows

DARK_FRONT,QUILT,FOREST,ELEMENTAL,DARK = 1005,1003,3004,2004,3005
NAME = {1004:'ギルデッドスチールアーマー',DARK_FRONT:'漆黒のアーマー',FOREST:'フォレストマント',ELEMENTAL:'エレメンタルマント',DARK:'漆黒のマント'}


@lru_cache(None)
def sheet():
    """{member: (first series, second series, healer rank)}."""
    n = lambda x:int(x) if x else None
    return {int(r['id']):(n(r['first']),n(r['second']),int(r['healer'])) for r in rows('db_armour')}


@lru_cache(None)
def fingerprint():
    return hashlib.sha256((HERE/'db_armour.csv').read_bytes()).hexdigest()


def series(p,profiles):
    """{member of the field: armour series}."""
    from gear_runtime import assignments
    from skill_plan import spends
    none = None,None,2
    out,back = {},list(p.back)
    dark = 0
    for i in p.front:
        first,second,_ = sheet().get(i,none)
        if first==DARK_FRONT:
            if p.front_crystal and not dark and profiles[i].crest==3 and spends(profiles[i])>0:
                dark = i
            else:
                first = second or QUILT
        out[i] = first
    want = {i:sheet().get(i,none)[0] or FOREST for i in back}
    helpers = [i for i in back if want[i]==ELEMENTAL]
    out.update(want)
    if helpers:
        keeper = min(helpers,key=lambda i:(sheet().get(i,none)[2],back.index(i)))
        other = [i for i in helpers if i!=keeper and i in back[:4] and profiles[i].crest==3]
        out.update((i,FOREST) for i in helpers if i!=keeper)
        if other:
            out[other[0]] = DARK
    elif back:
        guide,a = 'rankP' if p.back_crystal=='붕괴' else 'rankS',assignments()
        out[max(back,key=lambda i:(int(a[i][guide]) if i in a else 1000,back.index(i)))] = ELEMENTAL
    return out


def dressed(p,profiles,pairs):
    """The pairs of gear_runtime.assign with the armour of everybody who wears none in them."""
    from gear_runtime import eligible,items
    taken = {i for n,i in pairs if items()[n][0]=='armor'}
    names = ((NAME.get(k),i) for i,k in series(p,profiles).items() if i not in taken)
    return (*pairs,*((n,i) for n,i in names if n and eligible(profiles[i],n)))
