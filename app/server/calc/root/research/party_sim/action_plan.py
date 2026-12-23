"""DB-only B08/B09 plan. Immutable branches, one cursor per actor per battle."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal as D
from functools import lru_cache
import json
from profiles import rows,require,freeze


@dataclass(frozen=True)
class Branch:
    steps: str
    limit: int = 0
    code: int = 0
    cost: int = 0
    fallback: str = 'N'
    condition: tuple = ()


@dataclass(frozen=True)
class Plan:
    actor: int
    context: str
    special: str
    duration: D
    special_duration: D
    interval: D | None
    special_interval: D | None
    wait: D
    combo: tuple
    source: tuple
    effect: int
    mode: str
    default: Branch
    choices: tuple

    def skill(self,profile,kind):
        from skill_plan import skill_plan
        require(profile.id==self.actor and kind in (20,30),'action context')
        return skill_plan(profile,kind)


@lru_cache(None)
def tables():
    actions,motions,patterns = defaultdict(dict),{},defaultdict(list)
    for r in rows('action'):
        if r['kind'] in ('anim0','anim4','anim18','special','20','30'):
            actions[int(r['character_id'])][r['kind']] = r['action_id']
    for r in rows('motion'):
        if r['kind']=='special':
            motions[r['action_id']] = D(r['own_tracks'])
        elif r['kind'] in ('anim0','anim4','anim18') and r['duration']:
            motions[r['action_id']] = D(r['duration'])
    for r in rows('pattern'):
        if r['mode_enabled']=='1':
            for i in json.loads(r['character_ids']):
                patterns[int(i),int(r['effect_id']),int(r['level'])].append(r)
    timing = {int(r['character_id']):r for r in rows('ordinary') if r['state'] in ('1 Waiting','no_tree')}
    combo = {int(r['character_id']):r for r in rows('combo')}
    return freeze((actions,motions,patterns,timing,combo))


def branch(r,mode):
    c = ()
    if r['branch']!='default':
        a = json.loads(r['raw'])
        if mode=='AlwaysChange':
            kind = a['_alwaysChangeType']
            buff = a['_assignSpecificStatusData']
            c = (kind,buff['_buffType'],buff['_needStack'],a['_belowThresholdHp']['_thresholdPermille'])
            require(kind in range(4),'always',kind)
        else:
            c = (a['_onceChangeType'],D(str(a['_timeInterval']['_intervalSec'])))
            require(c[0] in range(6),'once',c)
    if not r['sequence'] and not r['pattern_asset']:
        return Branch('N',condition=c)  # explicit null pattern, AP reads N
    steps = ''.join(json.loads(r['steps']))
    require(steps==r['sequence'] and steps and set(steps)<=set('NS'),'sequence')
    cost = int(r['cost']) if r['has_cost']=='1' else 0
    return Branch(steps,int(r['change_limit']),int(r['cost_buff']),cost,r['fallback'],c)


@lru_cache(None)
def compile_plan(p):
    actions,motions,patterns,timing,combo = tables()
    a,r,b = actions[p.id],timing[p.id],combo[p.id]
    assist = p.row==3
    require(b['eligible']==('Normal:18/4' if assist else 'Normal:0/4/48'),p.id,'combo path')
    main, = [a[k] for k in ('anim0','anim4','anim18') if a.get(k) in motions]
    special = a.get('special','')
    # Effect and both situations of 20036 share a single link.
    active = [(s,n) for s in p.slots for n in s.links if n.kind=='ActionPattern']
    require(len(active)<=1,p.id,'pattern collision')
    key,effect,mode,default,choices = (),0,'',Branch('N'),()
    if active:
        slot,n = active[0]
        require(n.probability and all(v==1000 for v in n.probability),'pattern probability')
        key,effect = n.key,n.effect
        group = patterns.get((p.id,effect,slot.level))
        require(group,p.id,'missing pattern')
        mode = group[0]['mode']
        base, = [v for v in group if v['branch']=='default']
        default = branch(base,mode)
        choices = tuple(branch(v,mode) for v in sorted(group,key=lambda x:x['branch']) if v!=base)
        require(choices and all(v['mode']==mode for v in group),'pattern mode')
    def seconds(k):
        return D(r[k]) if r[k] else None
    interval = seconds('unit_interval' if assist else 'weapon_interval')
    require(assist or interval,p.id,'field interval')
    return Plan(p.id,main,special,motions[main],motions[special] if special else D(0),
                interval,seconds('special_interval'),D(r['wait']),
                tuple(int(b[k]) for k in ('base','cap','decay_raw')),key,effect,mode,default,choices)


class Cursor:
    def __init__(self,plan,channels):
        self.plan,self.c = plan,channels
        self.i = plan.actor
        self.summoned = False
        self.reset()

    def reset(self):
        self.count,self.loops,self.pending = 1,0,None
        self.active = self.plan.default
        self.reset_combo()
        self.choose()

    def reset_combo(self):
        self.remaining,self.decay = self.plan.combo[1],0

    def choose(self):
        if self.plan.mode!='AlwaysChange':
            return
        for branch in self.plan.choices:
            k,code,amount,threshold = branch.condition
            held = self.c.stacks[self.i,code] or self.c.values[self.i][code]
            if (k==0 or k==1 and held and held>=amount or k==2 and self.c.hp[self.i]<=threshold
                    or k==3 and self.summoned):
                if branch!=self.active:
                    self.active,self.count = branch,1
                break

    def notify(self,kind):
        if self.plan.mode=='OnceChange':
            for b in self.plan.choices:
                if b.condition[0]==kind:
                    self.pending = b

    def peek(self):
        return self.active.steps[self.count-1] if self.count<=len(self.active.steps) else 'N'

    def take(self,spend):
        b = self.active
        if self.peek()=='N':
            return 'N'
        if b.cost and not spend(self.i,b.code,b.cost):
            return b.fallback if b.fallback=='N' else None
        return 'S'

    def combo(self,streams,attempt,enabled):
        base,_,decay = self.plan.combo
        b = self.c.values[self.i]
        p = min(1000,max(0,base+b[90]-b[91]-self.decay))
        if enabled and self.remaining and streams.chance(self.i,'combo',('combo',self.i),attempt,'combo',self.i,p):
            self.remaining -= 1
            self.decay += decay
            self.notify(4)
            return True
        self.reset_combo()
        return False

    def finish(self,code):
        if not self.plan.source:
            return
        advance = code in (10,11)
        self.count += int(advance)
        if self.count<self.active.limit:
            return
        if self.count>len(self.active.steps):
            self.count = 1
            self.loops += 1
            self.notify(0)
        if self.plan.mode=='AlwaysChange':
            self.choose()
        elif self.pending is not None:
            self.active,self.pending,self.count = self.pending,None,1
        elif advance and self.active!=self.plan.default:
            self.active,self.count = self.plan.default,1
