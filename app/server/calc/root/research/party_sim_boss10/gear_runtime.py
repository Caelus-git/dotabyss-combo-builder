"""S5. Immutable enchantment links. Assignment metadata has no effect parameters."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal as D
from functools import lru_cache
from itertools import product
import json
from types import MappingProxyType

from profiles import rows,require,freeze
from effect_ir import target
from party_stats import UP


CONFIRMED_INPUT = 'stat applied / confirmed incoming event bypasses damage or resistance roll'


@dataclass(frozen=True)
class Link:
    key: tuple
    enchantment: tuple
    effect: int
    unique: bool
    kind: str
    topic: str
    probability: tuple
    gate: object
    dst: tuple
    outputs: tuple
    scale: tuple = ()
    conditions: tuple = ()
    issue: str = ''
    duration: int = 0


def compile_link(r):
    topic,kind = r['topic'],r['kind']
    g = json.loads(r['gate'])
    payload = json.loads(r['payload'])
    dst = {'SucceedRecover':('recipient',),'SucceedAttack':('self',)}.get(r['target'])
    if dst is None:
        dst = target(dict(target_payload=r['dst'],sub_class='gear_'+r['target']))
    p = g.pop('_probabilityPerMille')
    g.update(every=1,costs=(),limit=None,search=0,random=0)
    issue = ''
    scale = ()
    conditions = ()
    if kind=='AppendSkill':
        clips = json.loads(r['clips'])
        hits = [h for h in clips if h[0]=='hit']
        hit, = hits
        box, = [h for h in clips if h[0]=='check' and h[1]==hit[1]]
        require(box[2] in (10004,10005,20002) and not payload['_playType'],'append search')
        outputs = (('append',(D(str(hit[1])),hit[2]/100,box[2],box[3],
                              box[4]['width'],box[4]['height']),0,0),)
    elif kind=='RecoverHp':
        outputs = (('RecoverHp',freeze(payload),0,0),)
    else:
        (k,offset,raw,flt), = json.loads(r['buffs'])
        require(not flt and offset>0,'unresolved gear filter')
        if len(raw)==1:
            v,cap = raw[0],0
        else:
            v,cap = raw[1],raw[2] if raw[0]==2 else 0
        end = payload.get('_endSituation',{'situation':0,'value':0})
        require(end['situation'] in (0,7),'unsupported end')
        outputs = ((k,v,D(end['value'])/1000,cap),)
        if '_linkedBuffType' in payload:
            scale = ('stack',payload['_linkedBuffType'])
        if payload.get('_conditions'):
            rule, = payload['_conditions']
            if rule.get('condition')=='ConditionParameterHpBelowOrEqual':
                conditions = ((rule['condition'],rule['threshold']),)
            else:
                issue = 'unresolved managed condition'
        if k==190:
            # ManaChargeQuantityUpReferenceBase.GetValuePermilleByType
            require(raw[0]==0,'mana charge type')
            outputs = ((k,10*v,0,0),)
        if k in (52,1013,1023,1033):
            issue = CONFIRMED_INPUT
    eid = int(r['effect'])
    return Link(('gear',int(r['detail']),int(r['ability']),eid),(int(r['enchant']),int(r['ability'])),
                eid,r['unique']=='1',
                kind,topic,(p,),freeze(g),dst,outputs,scale,conditions,issue)


@lru_cache(None)
def fixed_options():
    """Scenario.gear2: weapon -> its options that are always on, at their mean. They count with the built-in abilities."""
    out = defaultdict(list)
    for r in rows('db_gear2'):
        if r['name']:
            out[r['name']].append(Link(('gear2',r['name'],int(r['slot']),int(r['group'])),(int(r['group']),0),0,False,
                                       'ParameterBuff','BuiltIn',(1000,),None,('self',),((int(r['code']),int(r['value']),0,0),)))
    return freeze(out)


# Scenario.gear2, a member whose recommended weapons are all not owned: he carries an ordinary weapon of his type with this option (ATK +9.2 %,
# every type has one with it). Its triggered option is left out.
ORDINARY = Link(('gear2','ordinary',1,11101),(11101,0),0,False,'ParameterBuff','BuiltIn',(1000,),None,('self',),((10,92,0,0),))


def canonical(name):
    return '漆黒のドレス' if name=='칠흑의 드레스' else name


@lru_cache(None)
def items():
    links = defaultdict(list)
    kinds = {}
    for r in rows('db_gear'):
        name = r['name']
        kinds[name] = (r['category'],int(r['job'] or 0))
        links[name].append(compile_link(r))
    # Every other weapon can be carried and shown, it has no effect besides its base values.
    for r in rows('db_weapon'):
        kinds.setdefault(r['name'],('weapon',int(r['job'])))
    return MappingProxyType({k:(*v,tuple(links[k])) for k,v in kinds.items()})


@lru_cache(None)
def assignments():
    return freeze({int(r['id']):r for r in rows('db_assignment')})


# Items whose ownership the user ticks. Every other recommended item is assumed to be owned.
# TRACKED: one copy each, the holder is compared by fights. OWNABLE: a tick means as many copies as the recommendation
# hands out, without it nobody holds one and the next weapon of the own plan moves up.
TRACKED = ('エーテルノヴァブラスター','怨魔の大剣','深蝕のナックル','深蝕の弓','漆黒のドレス','漆黒の弓')
OWNABLE = ('覇光の剣','深蝕のライフル','漆黒のライフル','深蝕の魔導書','深蝕のツルハシ')
TICKED = frozenset(TRACKED+OWNABLE)
BOW,DRESS = '漆黒の弓','漆黒のドレス'


@lru_cache(None)
def plans():
    """Recommended weapons, best first: {member: ((from breakthrough, names), ...)}, highest breakthrough first."""
    out = defaultdict(lambda:defaultdict(list))
    for r in rows('db_weapon_plan'):
        out[int(r['id'])][int(r['stage'])].append((int(r['rank']),r['name']))
    return freeze({i:tuple((k,tuple(n for _,n in sorted(v))) for k,v in sorted(d.items(),reverse=True)) for i,d in out.items()})


def recommended(profile):
    return next((names for stage,names in plans().get(profile.id,()) if stage<=profile.stage),())


@lru_cache(None)
def holder_order():
    return freeze({(r['name'],int(r['id'])):int(r['rank']) for r in rows('db_weapon_order')})


def tracked_items(names):
    """Account input: sorted tuple of the ticked items of both kinds."""
    require(type(names) is tuple and TICKED.issuperset(names) and len(set(names))==len(names),'tracked gear',names)
    return tuple(sorted(names))


def default_pool(profiles,tracked=OWNABLE):
    """The recommended items that are owned, and the ticked single copies, which need no recommendation."""
    pool = {n for p in profiles for n in recommended(p)}
    return tuple(sorted(pool.difference(TICKED.difference(tracked)).union(set(tracked).intersection(TRACKED))))


def eligible(p,name):
    kind,job,_ = items()[name]
    if kind=='weapon':
        return p.weapon==job
    if kind=='armor':
        return p.id in assignments() and int(assignments()[p.id]['armor'])==job
    return True


def holder_groups(p,profiles):
    """Per slot type the possible placements of the ticked items, items of one type compete for the same members.
    A placement is a tuple of (item, member). () = nobody of this type holds one."""
    a = assignments()
    owned = [n for n in TRACKED if n in p.owned_uniques]
    out = []
    for slot in sorted({items()[n][:2] for n in owned}):
        rows = [()]
        # Bow and dress last: impact for the allies, so they go to the first free member. For the dress any other gives the
        # same fight. For the bow the order is a rule of the user (E17), another holder can differ by some 0.1 %.
        for n in sorted((n for n in owned if items()[n][:2]==slot),key=lambda n:(n in (BOW,DRESS),n)):
            fit = [i for i in (p.assist if slot[0]=='armor' else p.ids) if eligible(profiles[i],n)]
            if n in (BOW,DRESS):
                fit.sort(key=lambda i:(int(a[i]['dress' if n==DRESS else 'bow']) if i in a else 1000,p.ids.index(i)))
                mask = items()[n][2][-1].dst[3]
                if not any(profiles[i].crest==3 and mask&(1<<profiles[i].element) for i in p.ids):
                    fit = []
            new = []
            for row in rows:
                free = [i for i in fit if i not in {j for _,j in row}]
                new += [row,*((*row,(n,i)) for i in free[:1 if n in (BOW,DRESS) else None])]
            rows = new
        out.append(tuple(rows))
    return tuple(out)


def holder_options(p,s,profiles,pattern):
    """Complete holder lists for one party, the automatic assignment first. Compare them by fights with Party.holders and
    the unchanged Scenario.equipment='auto', which keeps the weapon attack of every member."""
    require(p.holders is None and s.equipment=='auto','holder options need the automatic assignment')
    out = [assign(p,s,profiles,pattern)]
    for placed in product(*holder_groups(p,profiles)):
        out.append(assign(p,s,profiles,pattern,sum(placed,())))
    return tuple(dict.fromkeys(out))


def assign(p,s,profiles,pattern,placed=None):
    """assign_weapons and, with Scenario.armour, the recommended armour (wear.py)."""
    pairs = assign_weapons(p,s,profiles,pattern,placed)
    if s.armour and s.equipment!='fixed':
        from wear import dressed
        pairs = dressed(p,profiles,pairs)
    return pairs


def assign_weapons(p,s,profiles,pattern,placed=None):
    """(item, member) pairs. Party.holders decides who wears an item, Scenario.equipment which weapon attack and crit the
    members have: 'fixed' (all 0) is a diagnostic. placed = ticked items already given out, the rest is recommended."""
    from skill_plan import spends
    db,a = items(),assignments()
    owned = {canonical(n) for n in p.owned_uniques}
    require(owned<=db.keys(),'unknown equipment',owned-db.keys())
    if p.holders is not None:
        slots = set()
        out = []
        for name,i in p.holders:
            n = canonical(name)
            require(n in owned and i in profiles and eligible(profiles[i],n),'gear holder',n,i)
            slot = i,db[n][0]
            require(slot not in slots,'duplicate slot',slot)
            slots.add(slot)
            out.append((n,i))
        return tuple(out)
    if s.equipment=='fixed':
        return ()
    # Frozen selection inputs. Never evaluate a character template during a fight.
    fc = p.front_fc+p.back_fc+p.assist_fc
    shock = {i for i in fc if profiles[i].crest==3}
    guide = 'rankP' if p.back_crystal=='붕괴' else 'rankS'
    if placed is not None:
        owned = owned.difference(TRACKED)
    out,plan = [],{i:[n for n in recommended(profiles[i]) if n in owned and n not in (BOW,DRESS)] for i in p.ids}
    # Without a part in the force chain nothing spends impact there: a party weapon that does nothing else comes after the
    # others (E8).
    for i in p.ids:
        if i not in fc:
            plan[i].sort(key=lambda n:any(x.unique for x in db[n][2]) and all(x.topic=='SpendBuff' for x in db[n][2]))
    for n,i in placed or ():
        out.append((n,i))
        if db[n][0]=='weapon':
            plan[i] = []
    # Impact for the allies (E16, E17): any member who can wear it, supporters first, dealers late in the guide next.
    if BOW in owned and shock.intersection(p.back):
        opts = [i for i in p.ids if i in a and eligible(profiles[i],BOW)]
        if opts:
            def late(i):
                rank = int(a[i][guide])
                return int(a[i]['bow']),int(a[i]['dealer']),-rank if int(a[i]['dealer']) else rank,i
            i = min(opts,key=late)
            out.append((BOW,i))
            plan[i] = []
    if DRESS in owned and shock:
        opts = [i for i in p.assist if i in a and eligible(profiles[i],DRESS) and (int(a[i]['dress'])<1000 or i not in fc)]
        if opts:
            out.append((DRESS,min(opts,key=lambda i:(int(a[i]['dress']),int(a[i]['dealer']),int(a[i][guide]),i))))
    # Everybody carries the first weapon of the own list. An item with an effect that counts once per party, or with one
    # copy, goes to one member and the others take their next weapon. Without a next one they carry it too: the effect
    # still counts once (bind_equipment), but a single copy is not doubled.
    def fires(i,n):
        """The holder can meet the condition of the party effect in this party (E14)."""
        topic = next(x.topic for x in db[n][2] if x.unique)
        return i in fc and spends(profiles[i])>0 if topic=='SpendBuff' else \
               profiles[i].crest==2 if topic=='ReceiveBuff' else True
    def priority(i,n):
        rank = (int(a[i]['dealer']),int(a[i][guide])) if i in a else (1,1000)
        return not fires(i,n),holder_order().get((n,i),1000),*rank,i             # the place in the input decides nothing
    changed = True
    while changed:
        changed = False
        for n in sorted({l[0] for l in plan.values() if l}):
            single = n in TRACKED
            if not single and not any(x.unique for x in db[n][2]):
                continue
            first,*rest = sorted((i for i in p.ids if plan[i] and plan[i][0]==n),
                                 key=lambda i:priority(i,n) if not single else i)
            for i in rest:
                if len(plan[i])>1 or single:
                    del plan[i][0]
                    changed = True
    # A party effect fed by spent impact is not left out when somebody in the chain can carry it as a later choice (E14, F4).
    # Nobody gives up a party effect that only he carries.
    carried = [l[0] for l in plan.values() if l]
    alone = {n for n in carried if carried.count(n)==1 and any(x.unique for x in db[n][2])}
    later = {i:[n for n in recommended(profiles[i]) if n in owned] for i in p.ids if plan[i] and plan[i][0] not in alone}
    for n in sorted({n for l in later.values() for n in l}):
        if n in TRACKED or n in carried or not any(x.unique and x.topic=='SpendBuff' for x in db[n][2]):
            continue
        fit = [i for i,l in later.items() if n in l and fires(i,n)]
        if fit:
            i = min(fit,key=lambda i:priority(i,n))
            plan[i] = [n]
            del later[i]
    out += [(l[0],i) for i,l in plan.items() if l]
    return tuple(sorted(out,key=lambda pair:(pair[0]!='深蝕のライフル',pair[0],p.ids.index(pair[1]))))


class Equipment:
    def bind_equipment(self,pairs):
        # UniqueEnchantmentChecker keys the enchantment and ability numbers.
        # Roster order is the proxy for PlayerData iteration, even if the caller
        # supplied the explicit holder list in another order.
        first = {}
        for name,i in sorted(pairs,key=lambda pair:self.p.ids.index(pair[1])):
            for n in items()[name][2]:
                if n.unique:
                    first.setdefault(n.enchantment,i)
        self.out.gear_assignment = pairs
        self.out.gear_coverage = []
        self.out.gear_policy = ('explicit' if self.p.holders is not None else self.s.equipment,
                                self.p.owned_uniques,pairs)
        self.gear_start = []
        self.has_chase = False
        source = 'explicit' if self.p.holders is not None else 'assumption: OFF assignment / J-guide-first'
        more = fixed_options() if self.s.gear2 else {}
        for name,i in pairs:
            for n in (*items()[name][2],*more.get(name,())):
                status,why = 'active',source
                if n.kind=='AppendSkill' and not n.gate['_criticalOnly'] and not self.s.damage_weapons:
                    status,why = 'inactive','damage_weapons=False'
                elif n.issue and n.issue!=CONFIRMED_INPUT:
                    status,why = '미확인',n.issue
                elif n.unique and first[n.enchantment]!=i:
                    status,why = 'inactive','party unique already registered'
                elif n.topic in ('Passive','BuiltIn'):
                    for k,v,_,_ in n.outputs:
                        item = i,i,n,k,v
                        if n.topic=='BuiltIn' and k in UP:
                            self.channels.fix(item)
                        else:
                            self.channels.effects.append(item)
                elif n.topic=='StartBattle':
                    self.gear_start.append((i,n))
                else:
                    self.has_chase |= n.kind=='AppendSkill'
                    self.listeners[n.topic].append((i,n,n.gate,n.dst,n.outputs))
                    self.counters['gear.subscriptions'] += 1
                if status=='active' and n.issue==CONFIRMED_INPUT:
                    # The grant itself is known. Confirmed losses and abnormal
                    # receipts are post-mitigation, never roll or reduce them again.
                    status,why = '미확인',n.issue
                record = (i,name,n.key,status,why)
                self.out.gear_coverage.append(record)
                if status=='미확인':
                    self.issues.append((i,n.key,status,why))
        self.out.gear_coverage = tuple(self.out.gear_coverage)
        if self.s.gear2 and self.s.equipment=='auto':
            armed = {i for name,i in pairs if items()[name][0]=='weapon'}
            for i in self.p.ids:
                if i not in armed:
                    self.channels.fix((i,i,ORDINARY,10,92))
        armor = ((i,v) for row,v in zip((self.p.front,self.p.back,self.p.assist),self.s.db_armor) for i in row)
        self.channels.create_party(((i,g[0]) for i,g in self.gear.items()),self.p.assist,self.s.db_assist_bonus,
                                   armor,self.s.db_building)
        self.channels.refresh()

    def gear_mana(self,i,amount):
        # Natural clock, kill and crystal gains do not pass these two readers.
        bonus = self.channels.values[i][190]
        return D(amount)*(1000+max(0,bonus))/1000 if bonus else amount

    def start_equipment(self):
        for i,n in self.gear_start:
            if self.present(i):
                for j in self.p.ids:
                    if self.present(j) and self.channels.matches(i,j,n.dst):
                        for output in n.outputs:
                            self.apply_subscription(i,n,j,output,('start',i,n.key))

    def chase(self,i,epoch,key,event,params):
        import combat
        if self.epochs[i]!=epoch or not self.present(i):
            return
        _,rate,order,count,width,depth = params
        # An extra hit looks for its own target: a hit check, not a choice.
        ids = self.struck_by(self.in_reach_of_hits(),i) if self.pattern else self.live
        if not ids:
            return
        if order==10004:
            targets = sorted(ids,key=lambda j:self.streams.priority(i,key,event,self.enemy_key(j)))[:count]
        elif order==10005:
            targets = sorted(ids,key=lambda j:-self.enemy_hp[j])[:count]
        elif self.pattern:
            near = self.ranked(ids,'Distance',i,None,None)
            if width:
                x,z = self.point(near[0])
                targets = [j for j in ids if abs(self.point(j)[0]-x)<=(width+self.bodies[j][0])/2
                           and abs(self.point(j)[1]-z)<=(depth+self.bodies[j][1])/2]
            else:
                targets = near[:count]
        else:
            targets = ids[:self.opt.area_count if width else count]
        for j in targets:
            e = self.enemies[j]
            if e.flags&1:
                continue
            b = self.channels.values[i]
            st = self.foe_state(e)
            bonus = self.outgoing(i,b,e)-b[42]-b[43]-e.total(52,self.now)
            if e.until:
                bonus += sum(b[3018+2*k] for k in range(1,7) if e.active(k,self.now))
            if e.debuffed(self.now):
                bonus += b[3101]
            bucket = max(0,1+bonus/1000+float(st.void)-(0 if j else self.reduction))
            roll = .95+.1*self.streams.priority(i,key,event,e.key,'roll') if self.s.damage_roll else 1
            weak,resist = self.matchup(i,j)
            value = combat.damage(self.attack_stat(i),st.raw_defense,rate,bucket=bucket,content=roll,
                                  weak=weak,weak_bonus=(b[202]-b[203])/1000,resist=resist)
            self.audit('hit',key,event,e.key,value)
            self.emit_db('gear_hit',i,source=key,target=e.key,value=value,rate=rate)
            self.credit_clip(j,value,i,(key,event,e.key))
