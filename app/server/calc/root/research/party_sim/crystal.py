"""Stage 3: ordered replay of the original clock, without character damage."""
from dataclasses import dataclass, field, replace
from decimal import Decimal as D
from math import floor, sqrt
from random import Random
from draws import Draws

from inputs import check, number
from sources import data

# J m_mana_gems [10,11], review §2.1. One entry per hit, not a total coefficient.
RANK = {'파괴':(675,340,1), '열풍':(450,900,1), '붕괴':(562,1125,6), '허공':(675,1350,6)}
SHANNON, AYAME = 1100012, 1200012


@dataclass(frozen=True)
class Debuff:
    source: int | str
    kind: str
    value: D
    start: D
    end: D
    order: int
    chain: int
    end_order: int | None = None


@dataclass(frozen=True)
class State:
    raw_defense: int
    multiplier: float
    active: tuple
    void: D
    layers: int

    @property
    def defense(self):
        # Historical public field = divisor input. The underlying stat can be 0.
        return max(1,self.raw_defense)


@dataclass
class Enemy:
    name: str
    base: D = D(27)
    up: D = D(0)
    resist: tuple = ()
    weak: tuple = ()
    void_policy: str = 'higher'
    debuffs: list = field(default_factory=list)

    def __post_init__(self):
        self.base,self.up = number(self.base),number(self.up)
        check(self.base>0 and self.up>=0,'적 방어력')

    resist_until: D = D(0)
    rejection: float = 0
    resistance_draws: Draws | None = None
    identity: tuple = ()
    seed: int = 0
    # Not a field: repr, equality and replace() keep the recorded OFF format.
    revision = 0

    def cleanse(self,t,order,until):
        self.revision += 1
        self.resist_until = number(until)
        for idx,b in enumerate(self.debuffs):
            if b.end>t:
                self.debuffs[idx] = replace(b,end=t,end_order=order)

    def add(self,source,kind,value,start,end,order=0,chain=0,*,confirmed=False,event=()):
        if not confirmed and self.rejection:
            draw = (self.resistance_draws.random(source,kind,*self.identity,*event) if self.resistance_draws else
                    Random(f'debuff/{self.seed}/{self.name}/{source}/{kind}/{start}/{chain}').random())
            if draw<self.rejection:
                return False
        if not confirmed and number(start)<self.resist_until:
            return
        check(kind in ('def_down','void') and number(value)>=0 and start<=end,'약화 구간')
        # D5. Truncate the old interval, preserving same-tick hit history.
        if kind=='void' and self.void_policy=='higher':
            for idx,b in enumerate(self.debuffs):
                if b.kind==kind and b.start<=start<b.end:
                    if b.value>number(value) or b.value==number(value) and b.end>=end:
                        return False
                    self.debuffs[idx]=replace(b,end=number(start),end_order=order)
        self.debuffs.append(Debuff(source,kind,number(value),number(start),number(end),order,chain))
        return True

    def at(self,t,order=None):
        """None queries after all events at t. A sequence number resolves simultaneous hits."""
        t = number(t)
        active = tuple(a for a in self.debuffs if a.start<=t and (t<a.end or (t==a.end and order is not None and
                       a.end_order is not None and order<a.end_order)) and
                       (order is None or a.start<t or a.order<=order))
        down = sum((a.value for a in active if a.kind=='def_down'),D(0))
        defense = max(0,floor(self.base*(1+self.up-down)))
        base = max(1,floor(self.base*(1+self.up)))
        voids = [a for a in active if a.kind=='void']
        if self.void_policy=='latest' and voids:
            voids = [max(voids,key=lambda a:(a.start,a.order))]
        return State(defense,sqrt(base/max(1,defense)),active,max((a.value for a in voids),default=D(0)),
                     sum(a.source=='붕괴' for a in active))

    def averages(self,end):
        end = number(end)
        cuts = sorted({D(0),end}|{t for a in self.debuffs for t in (a.start,a.end) if 0<t<end})
        mult = layers = uptime = overlap = void = 0.
        for a,b in zip(cuts,cuts[1:]):
            state = self.at(a)
            dt = float(b-a)
            mult += dt*state.multiplier
            layers += dt*state.layers
            uptime += dt*(state.layers>0)
            overlap += dt*(state.layers>=2)
            void += dt*float(state.void)
        return dict(def_multiplier=mult/float(end),layer_seconds=layers,active_seconds=uptime,
                    overlap_seconds=overlap,void_multiplier=1+void/float(end))


@dataclass(frozen=True)
class CrystalHit:
    t: D
    enemy: str
    chain: int
    gem: str
    kind: str
    index: int
    attack: int
    defense: int
    roll: float
    damage: int
    timeline_offset: D = D(0)


@dataclass
class Battle:
    enemies: list
    hits: list = field(default_factory=list)
    summons: list = field(default_factory=list)

    def summary(self,end):
        result = {'damage':0,'rank_damage':0,'wind_extra':0}
        for gem in RANK:
            result[gem] = 0
        for e in self.enemies:
            result.update({e.name+'.'+k:v for k,v in e.averages(end).items()})
            result[e.name+'.damage'] = 0
        for h in self.hits:
            for key in ('damage',h.kind,h.gem,h.enemy+'.damage'):
                result[key] += h.damage
        return result


def crystal_damage(attack,defense,coefficient=1,roll=1):
    # No character buffs/crit/resist/weakness/general vulnerability in this path.
    return floor(max(1,attack)/sqrt(max(1,defense))*coefficient*roll)


def replay(timeline):
    s = timeline.scenario
    if getattr(s,'db_effects',False):
        from profiles import Unsupported
        raise Unsupported('ON timeline requires db_engine.replay with confirmed receipts')
    end = number(s.seconds)
    enemies = [Enemy(label,s.defense,s.def_up,s.resist,s.weak,s.void_policy)
               for label in s.enemy_names]
    for e,rate in zip(enemies,s.debuff_resist):
        e.seed,e.rejection=timeline.seed,rate
        if s.paired_draws:
            e.resistance_draws = Draws(f"debuff/{timeline.seed}/{e.name}",True)
    battle = Battle(enemies)
    # Combat records the actual targets of every character DEF-down attempt.
    # Stage 2-only timelines expose just hit/condition events.
    detailed=timeline.detailed_debuffs
    launches = {}
    packets = []
    live = () if any(ev.kind=='spawn' for ev in timeline.events) else tuple(range(len(enemies)))
    changes = []
    appearances = [0]*len(enemies)
    def shorten(e,t,order,src=None):
        for idx,b in enumerate(e.debuffs):
            if b.end>t and (src is None or b.source==src):
                e.debuffs[idx] = replace(b,end=t,end_order=order)

    for order,ev in enumerate(timeline.events):
        a,t = ev.details,ev.t
        if ev.kind=='assault_start':
            enemies[0].cleanse(t,order,a['resist_until'])
        elif ev.kind in ('death','spawn'):
            live = a['alive']
            if ev.kind=='spawn' and s.event_draws and s.paired_draws:
                n = ev.actor
                appearances[n] += 1
                enemies[n].identity = ((n,appearances[n]) if appearances[n]>1 else n,)
            changes.append((t,order,live,tuple(appearances)))
            if ev.kind=='death':
                shorten(enemies[ev.actor],t,order)
        elif ev.kind=='fc_attack':
            launches[a['chain'],ev.actor] = a
        elif ev.kind=='def_down_attempt':
            if a['applied']:
                enemies[a['target']].add(ev.actor,'def_down',a['value'],t,a['until'],order,a['chain'],confirmed=True)
        elif ev.kind=='buff' and a['buff'].kind==51 and s.void_policy=='higher' and ev.actor in s.enemy_names:
            # Use the original expiration, not the mutable buff's later refresh/cleanse.
            b=a['buff']
            enemies[s.enemy_names.index(ev.actor)].add(b.source,'void',b.value,t,a['until'],order,confirmed=True)
        elif not detailed and ev.kind=='hit' and a['action']=='fc_attack' and a['part']==1:
            action = launches[a['chain'],ev.actor]
            if not live:
                continue
            # Quick replay groups hits. Use the detailed effect's zero-based
            # part for the draw only, leaving the quick clock unchanged.
            event = ()
            if s.indexed_rounds and 'draw_index' in action:
                part = 3 if ev.actor==AYAME and s.ayame_clip else 0
                event = (ev.actor,'fc_attack',action['draw_index'],part)
            if ev.actor==SHANNON and action['checks'].get(5):
                enemies[live[-1]].add(SHANNON,'def_down',.15,t,min(end,t+D('17.6')),order,a['chain'],event=event)
            elif ev.actor==AYAME and action['qualified']:
                enemies[live[0]].add(AYAME,'def_down',.217,t,min(end,t+15),order,a['chain'],event=event)
        elif ev.kind=='effect' and a['name'] in ('허공','붕괴'):
            gem = a['name']
            b = data().rules['fc']['crystals'][gem]['bonus']
            rate = (number(b['basePercent'])+number(b['perMemberPoints'])*a['count'])/100
            for n in a.get('applied_targets',live):
                e = enemies[n]
                if gem=='붕괴' and s.bungkoe_layers=='single':
                    shorten(e,t,order,gem)
                e.add(gem,'void' if gem=='허공' else 'def_down',rate,t,a['until'],order,a['chain'],confirmed='applied_targets' in a,event=a.get('draw_crystal',()))
        elif ev.kind=='crystal_strike' or (ev.kind=='crystal_hit' and not a.get('split_strikes')):
            gem = a['gem']
            base,step,hits = RANK[gem]
            attack = base+step*(s.rank+a['rank_bonus'])
            for index in ([a['rank_index']] if 'rank_index' in a else range(hits)):
                time = t if s.time_stop else t+number(s.crystal_gap)*index
                if time<end or time==end and s.include_end:
                    packets.append((time,order,index+1,a,'rank_damage',attack,1))
            if gem=='열풍' and a['counted']:
                total = sum(floor(data().template(i).x['stats']['attack']*(1+number(s.attack_buff)))
                            for i in a['counted'])
                packets.append((t,order,1,a,'wind_extra',total,1.25))
    rng = Draws(f'crystal/{timeline.seed}',s.paired_draws)
    for t,order,index,a,kind,attack,coeff in sorted(packets,key=lambda v:v[:3]):
        if changes:
            live,appearances = next(((ids,g) for time,idx,ids,g in reversed(changes) if (time,idx)<=(t,order)),((),()))
        for n in live:
            enemy = enemies[n]
            defense = enemy.at(t,order).defense
            target = (n,appearances[n]) if appearances[n]>1 else n
            roll = rng.uniform(.95,1.05,a['gem'],target,index,coeff,*a.get('draw_crystal',())) if s.damage_roll else 1.
            amount = crystal_damage(attack,defense,coeff,roll)
            battle.hits.append(CrystalHit(t,enemy.name,a['chain'],a['gem'],kind,index,
                                          attack,defense,roll,amount,
                                          a.get('hit_offsets',(D(0),)*6)[index-1]))
    return battle
