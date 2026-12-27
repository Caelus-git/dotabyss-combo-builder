"""One source per (group, awakening, link, level). S1 interprets stat channels only."""
from collections import defaultdict, Counter
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
import json
from math import floor
from profiles import rows, require, Unsupported, freeze, LANES
from buff_policy import HIGHER
from party_stats import UP,parameters

PASSION, IMPACT = 10000001,10000002
STACKS = (PASSION,IMPACT,1000001,1000002,1000003,1000004,1000005)
COND = {'ConditionParameterHasBuff':('_buffType','_stack'),
        'ConditionParameterHpBelowOrEqual':('_hpThresholdPermille',),
        'ConditionParameterHpAboveOrEqual':('_hpThresholdPermille',),
        'ConditionParameterTargetHpAboveOrEqual':('_hpThresholdPermille',),
        'PartyMemberConditionPartyPosition':('_partyPositionFlag',),
        'PartyMemberConditionElementType':('_elementTypeFlag',)}


@dataclass(frozen=True)
class Node:
    key: tuple
    effect: int
    kind: str
    trigger: tuple
    status: str
    reason: str
    target: tuple = ()
    conditions: tuple = ()
    outputs: tuple = ()
    scale: tuple = ()
    period: int = 0
    probability: tuple = ()
    duration: int = 0
    join: tuple = ()


def probabilities(s,tier,lv):
    raw = json.loads(s['probability_raw'])
    axis = int(s['probability_axis'])
    p = {0:raw['_probabilityPerMille'],1:raw['_levelBasedProbability']['_level'+str(lv)],
         2:raw['_awakeningBasedProbability']['_awakening'+str(tier)]}[axis]
    require(p==int(s['selected_probability']) and 0<=p<=1000,'probability axis')
    return p


def target(r):
    t = json.loads(r['target_payload'])
    if t=={'_targetSelf':{}}:
        return ('self',)
    a = t['_targetFriend']
    require(r['sub_class'].endswith('_FriendAll') and not a['_buffs'] and
            not any(a[k] for k in ('_searchType','_excludeUnit','_includeDefensiveUnit','_includeTrolley'))
            and all(a[k]==-1 for k in ('_jobGroupFlag','_jobSpeciesFlag','_weaponTypeFlag','_charaSizeFlag')),
            'unsupported target')
    return ('friends',a['_excludeSelf'],a['_partyPositionFlag'],a['_elementTypeFlag'],
            a['_unionTypeFlag'],a['_ignoreDeadUnit'])


def references(p):
    if isinstance(p,dict):
        if 'buffType' in p:
            yield p
        for v in p.values():
            yield from references(v)
    elif isinstance(p,list):
        for v in p:
            yield from references(v)


@lru_cache(None)
def plan():
    return freeze({(r['sub_class'],r['trigger'],r['buffType']):r['stage'] for r in rows('db_effect_map')
            if r['source']=='ability_effect' and r['status']=='planned'})


def scalar(ref,code):
    a = ref['data']
    if code==603 and not a:
        return 1
    if code==1000001 and not a:
        return 1
    # The buff type names the effect, the reference only holds its number. They differ for two abilities in the game
    # data (10160 crit rate, 10063 resistances), and the official text names the buff type both times.
    require(not a.get('valueType') and not a.get('limit'),'nonlinear reference')
    for k in ('value','grantStackCount','_probability','stack','conversionRatePermille'):
        if k in a:
            return int(a[k])
    raise Unsupported(ref['ref_class'])


def compile_link(key,group):
    _,tier,link,lv = key
    e = next((r for r in group if r['kind']=='Effect'),None)
    situations = [r for r in group if r['kind']=='Situation']
    ts = tuple(r['trigger_class'].split('_')[-1] for r in situations)
    if not e:
        return Node(key,int(group[0]['effect_id']),'master',ts,'excluded','900/20288 비전투')
    sub = e['sub_class'].removeprefix('AbilitySubAsset_')
    kind = sub.split('_')[-1]
    args = key,int(e['effect_id']),kind,ts
    try:
        ps = tuple(probabilities(s,tier,lv) for s in situations)
        p = json.loads(e['level_payload'] or '{}')
        codes = {str(x['buffType']) for x in references(p)} or {''}
        stages = {plan().get((sub,s['trigger_class'],b)) for b in codes for s in situations}
        if args[1]==20397:
            raise Unsupported('unbound_reward')
        require(stages and None not in stages,'미분류 또는 범위 밖',sub,ts,codes)
        if kind=='ForceChainStanceExtension':
            flags = tuple(p['_canJoin'+lane.title()] for lane in LANES)
            require(ts==('Passive',) and ps==(1000,) and set(flags)<={0,1},'join extension')
            return Node(*args,'supported','static FC eligibility',probability=ps,join=flags)
        if stages!={'S1'}:
            outputs = (('charge',p['_chargeValue']),) if kind=='SkillCharge' and '_chargeValue' in p else ()
            if codes=={'1054'} and ts==('Duration',):
                # Fixed-event input only. Subscription stays pending until S4.
                buff, = p['_buffs']
                ref, = [x for x in json.loads(e['managed_refs']) if x['status']=='ok' and
                        x['rid']==buff['parameterReference']['rid']]
                end = p['_endSituation']
                require(end['situation']==7 and int(e['selected_index'])==lv,'1054 timer/level')
                return Node(*args,'pending_stage','S4',outputs=((1054,scalar(ref,1054)),),
                            probability=ps,duration=end['value'])
            return Node(*args,'pending_stage',','.join(sorted(stages)),outputs=outputs,probability=ps)
        require((ps==(1000,) or ts==('BuiltIn',)) and len(group)==3 and e['effect_type']=='1',link,'execution gate')
        s = situations[0]
        gate, = json.loads(s['trigger_payload']).values()
        rid = gate['_executeCountLimit']['_executeCountLimit']['rid']
        require(not gate['_situationCost']['_situationCosts'] and not s['cooldown'],'cost/cooldown')
        if rid!='-2':
            ref, = [x for x in json.loads(s['managed_refs']) if x['rid']==rid and x['status']=='ok']
            require(ref['ref_class'] in ('ExecuteCountLimitQuestParameter','ExecuteCountLimitBattleParameter')
                    and ts[0] in ('GameStart','StartBattle')
                    and ref['data']['_valueType']==0 and ref['data']['_countLimit']['_count']==1,'quest limit')
        require(int(e['selected_index'])=={0:lv,1:tier}[int(e['level_type'])],'level axis')
        dst = target(next(r for r in group if r['kind']=='Target'))
        refs = {x['rid']:x for x in json.loads(e['managed_refs'] or '[]') if x['status']=='ok'}
        conditions = []
        for cond in p.get('_conditions',()):
            x = refs[cond['rid']]
            name = x['ref_class']
            conditions.append((name,*(x['data'][f] for f in COND[name])))
        period = duration = 0
        outputs,scale = [],()
        if kind=='ChargeMana':
            outputs.append(('mana',Decimal(str(p['_energy']))))
            if ts==('Duration',):
                period = gate['_milliSec']
                require(period>0,'duration')
        elif kind=='SkillCharge':
            outputs.append(('charge',p['_chargeValue']))
        elif kind=='PerStackParameter':
            scale = ('stack',p['_specifyBuffType'])
            outputs.append((32,p['_effectValuePermille']))
        elif kind in ('ActionSkillRestriction','ChainSkillRestriction','ManaCrystalLevelUp',
                       'CrestRequirementReduction'):
            outputs.append((kind,tuple(sorted(p.items()))))
        else:
            if kind=='HpLinkedBuff':
                ends = []
                for side in (p['_min'],p['_max']):
                    b = side['_effect']
                    require(not int(b['BuffTargetFilter']['m_PathID']),'target filter')
                    ends.append((side['_perMille'],scalar(refs[b['parameterReference']['rid']],b['buffType']),b['buffType']))
                require(ends[0][0]<ends[1][0] and ends[0][1]<=ends[1][1] and ends[0][2]==ends[1][2],'HP link')
                scale = ('hp',ends[0][0],ends[1][0],ends[0][1],ends[1][1])
                outputs.append((ends[0][2],1))
            if kind=='StackLinkedPassiveBuff':
                scale = ('stack',p['_linkedBuffType'])
            if kind=='PartyMemberCountLinkedBuff':
                scale = ('party',p['_includeSelf'],p['_hasMaxCount'],p['_maxCount'])
            if '_endSituation' in p:
                end = p['_endSituation']
                if end['situation']==7 and ts==('StartBattle',):
                    duration = end['value']
                    require(duration>0,'duration')
                else:
                    # Built-in values are read into the party parameters without looking at the end rule.
                    require(end['situation']==0 and (ts==('BuiltIn',) or not end['value']),'expiry')
            for b in p.get('_buffs',p.get('_perUnitBuffs',())):
                pid = int(b['BuffTargetFilter']['m_PathID'])
                code = b['buffType']
                value = scalar(refs[b['parameterReference']['rid']],code)
                if pid:
                    # BuffTargetFilter.*Flag (export, _elementWeakTypeFlag / _jobSpeciesFlag).
                    flags = {358094673720461937:(1,2),2355011650353757988:(0,8),
                             -7163556640500130977:(0,32),4117671297558972233:(0,16),
                             -4883959084994990069:(0,4),6556693642816249778:(2,2),
                             8001017603609120943:(3,2)}
                    require(code==41 and pid in flags and not duration and ts in (('Passive',),('BuiltIn',)),
                            'target filter',pid)
                    code = (41,*flags[pid])
                outputs.append((code,value))
        require(outputs,'빈 출력/각성 참조')
        return Node(*args,'supported','battle payload',dst,tuple(conditions),tuple(outputs),scale,period,ps,duration)
    except (KeyError,ValueError,TypeError,StopIteration) as error:
        return Node(*args,'unsupported',str(error) or 'missing link')


def linked(scale,hp):
    """Value of an HP-linked buff at hp (0..1000 per mille)."""
    _,lo,hi,a,b = scale
    return floor(a+(min(max(float(hp),lo),hi)-lo)/(hi-lo)*(b-a)+1e-6)


@lru_cache(None)
def registry():
    # Retain one group of raw managed references at a time.
    pending = defaultdict(list)
    compiled = defaultdict(list)
    def flush():
        for key,group in pending.items():
            g,t,_,lv = key
            compiled[g,t,lv].append(compile_link(key,group))
        pending.clear()
    last = None
    for r in rows('ability_effect'):
        key = tuple(int(r[c]) for c in ('group_id','awakening','link_id','level'))
        if last!=key[0]:
            flush()
            last = key[0]
        pending[key].append(r)
    flush()
    return freeze(compiled)


def links(g,t,lv):
    return registry().get((g,t,lv),())


class Channels:
    def __init__(self,profiles,streams=None):
        self.profiles = {p.id:p for p in profiles}
        self.hp = {p.id:1000 for p in profiles}
        self.present = set(self.profiles)
        self.stacks = Counter()
        self.temporary = Counter()
        self.effects = []
        self.fixed = []
        self.start = []
        self.rules = defaultdict(list)
        self._base = defaultdict(dict)
        self.bond = {}                                # Scenario.bond: member -> (crit, HP, charge), bond.py
        self.hp_link = False                          # part of Scenario.foe_rules
        self.crest_stats = False                      # Scenario.crest_stats
        self.values = defaultdict(lambda: defaultdict(int))
        self._stats_cache = {}
        for a in profiles:
            for slot in a.slots:
                for node in slot.links:
                    if node.status!='supported' or node.join:
                        continue
                    # A built-in ability never passes the battle executor, so its probability is never read.
                    if node.probability!=(1000,) and node.trigger!=('BuiltIn',):
                        require(streams is not None,'BuiltIn probability requires seed')
                        if not streams.chance(a.id,node.effect,node.key,('install',0),'ability',
                                              a.id,node.probability[0]):
                            continue
                    for i in self.profiles:
                        if not self.matches(a.id,i,node.target):
                            continue
                        for k,v in node.outputs:
                            item = a.id,i,node,k,v
                            if isinstance(k,str) and k not in ('mana','charge'):
                                self.rules[i,k].append((a.id,v))
                            elif k in STACKS or k in ('mana','charge'):
                                self.start.append(item)
                            elif node.trigger==('BuiltIn',) and k in UP:
                                self.fix(item)
                            else:
                                self.effects.append(item)
        self.create_party()
        self.refresh()

    def fix(self,item):
        """Built-in ATK, DEF and HP belong to the party parameters, not to the battle buffs."""
        a,i,n,k,v = item
        require(n.scale[0]=='party' if n.scale else not n.conditions,'built-in scale',n.key)
        stat,sign = UP[k]
        self.fixed.append((a,i,stat,sign*v*(self.factor(a,i,n) if n.scale else 1),bool(n.scale)))

    def create_party(self,weapons=(),assists=(),assist_bonus=True,armor=(),building=0):
        self.party = parameters({i:dict(atk=p.atk,defence=p.defence,hp=p.hp+self.bond.get(i,(0,0,0))[1]) for i,p in self.profiles.items()},
                                self.fixed,dict(atk=dict(weapons),defence=dict(armor)),assists,assist_bonus,building)
        self._stats_cache.clear()

    def matches(self,owner,i,dst):
        if dst[0]=='self':
            return i==owner
        _,ex,row,element,union,_ = dst
        p = self.profiles[i]
        return (not ex or owner!=i) and row&(1<<p.row) and element&(1<<p.element) and union&(1<<p.union)

    def test(self,a,i,c):
        key,v,*rest = c
        if key=='ConditionParameterHasBuff':
            return self.stacks[a,v]>=rest[0]
        if key=='ConditionParameterHpBelowOrEqual':
            return self.hp[a]<=v
        if key=='ConditionParameterHpAboveOrEqual':
            return self.hp[a]>=v
        if key=='ConditionParameterTargetHpAboveOrEqual':
            return self.hp[i]>=v
        if key=='PartyMemberConditionElementType':
            return v&(1<<self.profiles[i].element)
        if key=='PartyMemberConditionPartyPosition':
            return v&(1<<self.profiles[i].row)
        raise Unsupported(key)

    def factor(self,a,i,n):
        if a not in self.present or i not in self.present:
            return 0
        if n.scale and n.scale[0]=='party':
            _,include,limited,cap = n.scale
            count = (sum(1 for j in self.present if (include or a!=j) and
                         all(self.test(a,j,c) for c in n.conditions))
                     if n.conditions else len(self.present)-int(not include))
            return min(count,cap) if limited else count
        if n.conditions and not all(self.test(a,i,c) for c in n.conditions):
            return 0
        if n.scale and n.scale[0]=='hp':
            return linked(n.scale,self.hp[a]) if self.hp_link else 0
        return self.stacks[a,n.scale[1]] if n.scale else 1

    def refresh(self):
        # Full rebuild on registration, removal and presence changes. A stack
        # or HP change only invalidates channels that read that particular input.
        self._depends = defaultdict(set)
        self._sources = defaultdict(list)
        base = self._base
        base.clear()
        self.values.clear()
        self._stats_cache.clear()
        for a,i,n,k,v in self.effects:
            self._sources[i,k].append((a,n,v))
            if n.scale and n.scale[0]=='hp':
                self._depends[a,'hp'].add((i,k))
            if n.scale and n.scale[0]=='stack':
                self._depends[a,n.scale[1]].add((i,k))
            for cond in n.conditions:
                name = cond[0]
                if name=='ConditionParameterHasBuff':
                    self._depends[a,cond[1]].add((i,k))
                elif name in ('ConditionParameterHpAboveOrEqual','ConditionParameterHpBelowOrEqual'):
                    self._depends[a,'hp'].add((i,k))
                elif name=='ConditionParameterTargetHpAboveOrEqual':
                    targets = self.profiles if n.scale and n.scale[0]=='party' else (i,)
                    for j in targets:
                        self._depends[j,'hp'].add((i,k))
            value = v*self.factor(a,i,n)
            if value:
                b = base[i]
                prior = b.get(k,0)
                b[k] = max(value,prior) if (k[0] if type(k) is tuple else k) in HIGHER else prior+value
        for i,b in base.items():
            self.values[i] = defaultdict(int,b)
        for (i,k),v in self.temporary.items():
            if v:
                b = self.values[i]
                b[k] = max(v,b[k]) if (k[0] if type(k) is tuple else k) in HIGHER else v+b[k]

    def set_temp(self,i,k,v):
        # Conditions depend on presence, HP and stacks, never on temporary stats.
        self.temporary[i,k] = v
        self._merge(i,k,v)

    def _merge(self,i,k,v):
        prior = self._base[i].get(k,0)
        self.values[i][k] = max(v,prior) if (k[0] if type(k) is tuple else k) in HIGHER else v+prior
        self._stats_cache.pop(i,None)

    def _invalidate(self,actor,channel):
        for i,k in self._depends.get((actor,channel),()):
            value = 0
            for a,n,v in self._sources[i,k]:
                amount = v*self.factor(a,i,n)
                value = max(value,amount) if (k[0] if type(k) is tuple else k) in HIGHER else value+amount
            self._base[i][k] = value
            self._merge(i,k,self.temporary[i,k])

    def set_hp(self,i,hp,maximum):
        require(0<=hp<=maximum and maximum>0,'HP')
        self.hp[i] = Decimal(hp*1000)/maximum
        if bool(hp)!=(i in self.present):
            (self.present.add if hp else self.present.discard)(i)
            self.refresh()
        else:
            self._invalidate(i,'hp')

    def change(self,i,k,amount):
        require(k in STACKS and type(amount) is int,'stack',k)
        if k in (PASSION,IMPACT) and self.stacks[i,PASSION+IMPACT-k]:
            return False
        count = self.stacks[i,k]+amount
        require(count>=0,'negative stack')
        self.stacks[i,k] = min(count,20) if k in (PASSION,IMPACT) else count
        if k in (PASSION,IMPACT):
            self._stats_cache.pop(i,None)  # direct terms: charge efficiency, ATK, crit
        self._invalidate(i,k)
        return True

    def crest(self,i,k):
        """crest_stats: what the held crests add to buff 10 (IMPACT) or 30 (PASSION), 10 per stack. BuffCrestImpactStrategy /
        BuffCrestPassionStrategy.RegisterParams and GetBuffValue: value of the type times the stacks of this moment."""
        return 10*self.stacks[i,k] if self.crest_stats else 0

    def stats(self,i):
        cached = self._stats_cache.get(i)
        if cached is not None:
            return cached
        p,b,own = self.profiles[i],self.values[i],self.party[i]
        d = own['defence']*(1000+b[20]-b[21])//1000
        result = dict(atk=own['atk']*(1000+b[10]-b[11]+b[14]+self.crest(i,IMPACT))//1000+d*b[160]//1000,defence=d,
                    hp=max(1,own['hp']*(1000+b[80]-b[81])//1000),crit=p.crit+b[30]-b[31]+self.crest(i,PASSION)+self.bond.get(i,(0,0,0))[0],
                    crit_damage=p.crit_damage+b[32]-b[33],dodge=p.dodge+b[70],
                    combo=b[90]-b[91],efficiency=b[120]-b[121]+10*min(20,self.stacks[i,PASSION]+self.stacks[i,IMPACT]))
        self._stats_cache[i] = result
        return result
