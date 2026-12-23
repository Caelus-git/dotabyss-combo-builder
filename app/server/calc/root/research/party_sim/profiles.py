"""Immutable account and battle input. No legacy template or display catalogue."""
import csv
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from chardb import ROOT

HERE = Path(__file__).resolve().parent
REV = 's6/20261220'
POOLS = {'R·SR':4, '통상':1, '한정':0, '룩스노바':0}
LIMITED = (1300067,1300068)


class Unsupported(ValueError):
    pass


def require(ok, *why):
    if not ok:
        raise Unsupported(('unsupported', *why))


def rows(name):
    path = HERE/(name+'.csv') if name.startswith('db_') else ROOT/(name+'.csv')
    with path.open(encoding='utf-8-sig', newline='') as f:
        yield from csv.DictReader(f)


def digest(*parts):
    return hashlib.sha256(repr(parts).encode()).hexdigest()


@lru_cache(None)
def version():
    from sources import model
    files = [ROOT/'manifest.json',*ROOT.glob('*.csv'),*HERE.glob('db_*.csv'),
             *HERE.glob('*.py'),HERE/'sp46.json',HERE/'spatial.json',model.PROJECT/'app/tools/config/rules.json']
    return digest(REV, tuple((f.name,hashlib.sha256(f.read_bytes()).hexdigest())
                             for f in sorted(files)))


@dataclass(frozen=True)
class Slot:
    slot: int
    ability: int
    group: int
    tier: int
    requested: int
    level: int
    state: str
    reason: str
    detail: int
    links: tuple


@dataclass(frozen=True)
class Profile:
    id: int
    stage: int
    skill: int
    atk: int
    defence: int
    hp: int
    crit: int
    crit_damage: int
    dodge: int
    element: int
    row: int
    weapon: int
    union: int
    crest: int
    slots: tuple
    digest: str
    chain: tuple


@dataclass(frozen=True)
class Account:
    mode: str
    entries: tuple
    digest: str


@lru_cache(None)
def tables():
    def index(name, *cols):
        out = {}
        for r in rows(name):
            k = tuple(int(r[c]) for c in cols)
            require(k not in out,name,k,'duplicate')
            out[k] = MappingProxyType(r)
        return MappingProxyType(out)
    chars = index('character','character_id')
    growth = index('growth','character_id','level','stage')
    levels = index('ability_level','group_id','awakening','level')
    abilities = defaultdict(list)
    for r in rows('ability'):
        abilities[int(r['character_id'])].append(MappingProxyType(r))
    return chars,growth,levels,MappingProxyType({i:tuple(sorted(a,key=lambda x:int(x['slot'])))
                                                for i,a in abilities.items()})


# User decisions (12/20 and 12/22): the whole mana ability is trained to 10, every other ability to 7.
# (character, ability group) -> the mana effect in it: every 15 s, every 20 s, at the start, at the start.
MANA_LV10 = {(1300041,10157):20284,(1300052,10180):20356,(1300023,10064):20035,(1300067,10241):20470}


def default_stage(i):
    g = tables()[1].get((i,100,0))
    require(g,'growth',i)
    pool = g['pool']
    if i in LIMITED:
        require(pool in ('','한정') and g['basis_stage'] in ('','0'),i,'pool conflict')
        return 0
    require(pool in POOLS and str(POOLS[pool])==g['basis_stage'],i,'unknown pool')
    return POOLS[pool]


@lru_cache(None,typed=True)
def profile(i,stage,affection=None,strict=False,level=100):
    from effect_ir import links
    chars,growth,levels,abilities = tables()
    require(type(i) is int and type(stage) is int and 0<=stage<=9 and type(level) is int and level==100
            and type(strict) is bool,i,stage,level)
    require(affection is None or type(affection) is int and affection>=0,i,'affection')
    c,g = chars.get((i,)),growth.get((i,level,stage))
    require(c and g and i in abilities,i,stage,'master')
    tiers = json.loads(g['ability_tiers'])
    require(set(tiers)=={a['ability_id'] for a in abilities[i]},i,'tier ids')
    slots = []
    for a in abilities[i]:
        slot,aid,group = (int(a[k]) for k in ('slot','ability_id','group_id'))
        tier = tiers[str(aid)]
        require(type(tier) is int and tier in (0,1,2) and slot==len(slots)+1,i,slot,tier)
        mana = MANA_LV10.get((i,group))
        requested = 10 if mana else 7
        lv,reason = requested,('마나 어빌리티 Lv10' if mana else '훈련 Lv7')
        if int(c['rarity']) in (1,2) and slot==2:
            designed = [j for j in range(1,11) if levels.get((group,tier,j),{}).get('designed')=='1']
            require(designed==[1,2,3,4,5],i,slot,'Lv5 exception invalid')
            lv,reason = 5,'R/SR ② 설계 상한'
        state = 'open'
        for _,owner,start,typ,need in json.loads(a['releases_raw']):
            require(owner==aid and typ==2,i,aid,'release')
            if start>lv:
                continue
            if affection is None:
                require(not strict,i,aid,'호감도 미입력')
                reason += ' / 해금 가정'
            elif affection<need:
                if start==1:
                    state,lv,reason = 'locked',0,'호감도 잠김'
                else:
                    lv,reason = start-1,'호감도 상한'
        d = levels.get((group,tier,lv))
        require(not lv or d and d['designed']=='1' and int(d['ability_id'])==aid,i,slot,tier,lv,'미설계')
        nodes = links(group,tier,lv) if lv else ()
        require(nodes or not lv,i,slot,'link 없음')
        if mana and lv:
            require(any(n.effect==mana for n in nodes),i,group,'mana ability mismatch')
        slots.append(Slot(slot,aid,group,tier,requested,lv,state,reason,int(d['detail_id']) if lv else 0,nodes))
    stats = tuple(int(g[k]) for k in ('skill_level','atk','defence','max_hp')) + tuple(
        int(c[k]) for k in ('crit_permille','crit_damage_permille','dodge_permille','element',
                           'row','weapon_type','union_type','crest_type'))
    chain = chain_actions()[i]
    return Profile(i,stage,*stats,tuple(slots),digest(version(),i,level,stage,stats,slots,affection,strict,chain),chain)


def pairs(items,owned):
    out = {}
    for i,v in items.items() if isinstance(items,dict) else items:
        require(type(i) is int and i in owned and i not in out and type(v) is int,i,v)
        out[i] = v
    return out


def account(owned=None,breakthroughs=None,affection=(),strict=False):
    ids = tuple(i for i, in tables()[0]) if owned is None else tuple(owned)
    require(ids and len(set(ids))==len(ids) and all(type(i) is int for i in ids),'owned')
    default = breakthroughs is None
    mode = 'default' if default else 'user'
    bt = {} if default else pairs(breakthroughs,ids)
    aff = pairs(affection,ids)
    entries = tuple((i,default_stage(i) if default else bt.get(i,0),aff.get(i),strict) for i in sorted(ids))
    return Account(mode,entries,digest(mode,tuple(profile(*k).digest for k in entries)))


@lru_cache(16)
def resolve(ref):
    require(isinstance(ref,Account),'profile_ref')
    active = {k[0]:profile(*k) for k in ref.entries}
    require(len(active)==len(ref.entries) and ref.digest==digest(ref.mode,tuple(p.digest for p in active.values())),
            'stale account')
    return MappingProxyType(active)


@lru_cache(4096)
def bind(p,ref):
    roster = resolve(ref)
    require(set(p.ids)<=roster.keys(),'unowned party')
    for lane in LANES:
        ids = getattr(p,lane)
        require(all(roster[i].row==LANES.index(lane)+1 for i in ids),'actor lane',lane)
        allowed = participants(ref,p.ids,lane)
        require(set(getattr(p,lane+'_fc'))<=set(allowed),'invalid FC participants',lane)
    ordered = tuple(roster[i] for i in p.ids)
    return ordered,digest(ref.digest,p,tuple(a.digest for a in ordered))


LANES = ('front','back','assist')


def freeze(value):
    if isinstance(value,dict):
        return MappingProxyType({k:freeze(v) for k,v in value.items()})
    if isinstance(value,(list,tuple)):
        return tuple(map(freeze,value))
    if isinstance(value,set):
        return frozenset(value)
    return value


@lru_cache(None)
def chain_actions():
    out = {}
    for r in rows('action'):
        if r['kind']!='30':
            continue
        i = int(r['character_id'])
        require(i not in out,'duplicate chain',i)
        flags = json.loads(r['join_lanes'] or '{}')
        out[i] = (tuple(flags.get('_canJoin'+lane.title(),0) for lane in LANES),
                  tuple((int(e),int(t)) for e,t in json.loads(r['restriction_links'] or '[]')))
    return freeze(out)


def chain_eligibility(p,lane):
    """Static qualification. No cost, AUTO checks or CanChain state until S3."""
    require(lane in LANES,'chain lane',lane)
    index = LANES.index(lane)
    if p.row==index+1:
        return True
    flags,links = p.chain
    return any(n.join==flags and bool(flags[index]) for s in p.slots if s.state=='open' and s.level
               for n in s.links if n.kind=='ForceChainStanceExtension' and (n.effect,s.tier) in links)


@lru_cache(4096)
def participants(ref,ids,lane):
    roster = resolve(ref)
    return tuple(i for i in ids if chain_eligibility(roster[i],lane))


@dataclass(frozen=True)
class Eligibility:
    chars: object
    rules: object


@lru_cache(16)
def eligibility(ref):
    from sources import model
    rules = json.loads((model.PROJECT/'app/tools/config/rules.json').read_text(encoding='utf-8-sig'))
    lanes = {1:'front',2:'back',3:'assist'}
    return Eligibility(freeze({i:dict(position=lanes[a.row]) for i,a in resolve(ref).items()}),freeze(rules))
