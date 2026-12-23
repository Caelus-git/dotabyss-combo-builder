"""S1 landing, separated from damage, periodic ticks and control effects."""
from collections import Counter, defaultdict
from decimal import Decimal as D
from functools import lru_cache
from crystal import Enemy
from inputs import number
from profiles import rows, require, freeze
from draws import Draws
from buff_policy import HIGHER

KINDS = ('burnt','freeze','stone','paralysis','charm','loss')
# AbnormalLossResistProbabilityDownStrategy :11,21,31 uses the same
# AbnormalBuffStrategy as 1054. The final digit alone does not classify a buff.
# AbnormalConditionType order differs from BuffType: stone 104x, paralysis 103x.
STATUS_BASE = (0,1010,1020,1040,1030,1050,1060)
STRATEGY = freeze({11:'allow',21:'allow',42:'allow',51:'higher',1054:'allow',1064:'allow',
                   701:'allow',501:'latest'})


@lru_cache(None)
def resistance(pattern,add=False):
    from sp46 import DATA
    out = {}
    for r in rows('db_resistance'):
        if (r['용도']=='SP46' and r['패턴']==pattern and r['대상']==('소환물' if add else '본체')
                and r['효과_ID'] in KINDS):
            require(int(r['보스_적ID'])==int(DATA[pattern]['instance']) and r['보스_Lv']=='245'
                    and r['효과_ID'] not in out,'boss EP',pattern,r['보스_적ID'])
            out[r['효과_ID']] = int(r['기본_상태이상내성_퍼밀'])
    require(len(out)==6,'missing EP',pattern)
    return tuple(out[k] for k in KINDS)


class Streams:
    def __init__(self,seed,counters,audit=None):
        self.rng = Draws(seed,True)
        self.count = counters
        self.audit = audit
        self.indices = Counter()
        self.crits = {}
        self.targets = {}

    def ordinal(self,*k):
        n = self.indices[k]
        self.indices[k] += 1
        return n

    def chance(self,actor,effect,source,event,purpose,target,threshold,index=0):
        key = ('dbfx.v1',actor,effect,source,event,purpose,target)
        self.count['draw.'+purpose] += 1
        label = self.targets.get(target)
        if label is None:
            label = self.targets[target] = 'target.'+str(target)
        self.count[label] += 1
        x = self.rng.random(*key,index=index)
        if self.audit:
            self.audit('draw',source,event,target,(key,index,x))
        return int(x*(100 if purpose=='target' else 1000))<threshold

    def priority(self,actor,source,event,target,purpose='select'):
        key = ('dbfx.v1',actor,source,event,purpose,target)
        self.count['draw.'+purpose] += 1
        label = self.targets.get(target)
        if label is None:
            label = self.targets[target] = 'target.'+str(target)
        self.count[label] += 1
        value = self.rng.random(*key,index=0)
        if self.audit:
            self.audit('draw',source,event,target,(key,0,value))
        return value

    def crit(self,actor,path,attempt,execution,p):
        if actor not in self.crits:
            self.crits[actor] = Draws(f'crit/{self.rng.seed}/{actor}',True)
        x = self.crits[actor].random(path,index=attempt)
        self.count['draw.crit'] += 1
        self.count['crit.shifted' if attempt!=execution else 'crit.compatible'] += 1
        passed = p>0 and int(x*1000)<=p
        self.count['crit.operator_delta'] += passed!=(x<p/1000)
        if self.audit:
            self.audit('draw',(actor,path),(attempt,execution),actor,('crit',x))
        return passed


class Landing:
    def __init__(self,key,ep,streams,enemy=None):
        require(len(ep)==6 and all(type(v) is int and v>=0 for v in ep),'resistance vector')
        self.key,self.ep,self.streams = key,ep,streams
        self.enemy = enemy if enemy is not None else Enemy(str(key),void_policy='higher')
        self.mods,self.acc = Counter(),Counter()
        self.flags = self.fire = 0
        self.until = {}
        self.debuffs = defaultdict(list)
        self.hell = []
        self.events = []
        hz,speed = getattr(streams,'update_rate',(60,1))
        self.hz,self.speed = hz,D(str(speed))
        self.frame_dt = self.speed/hz
        self.decays = round(self.frame_dt*10)>0
        self.frame = 0
        self._state = None

    def closed(self,buff):
        return self.flags&29==29 if buff else bool(self.flags&4)

    def damage_state(self,t):
        # Cache only within this generation and the same set of live debuffs.
        # The history is append-only except for cleanse and replacement on add.
        if type(t) is not D:
            t = number(t)
        e = self.enemy
        stamp = (e.base,e.up,len(e.debuffs),e.revision)
        if self._state is not None and stamp==self._stamp and self._from<=t<self._until:
            return self._state
        state = e.at(t)
        self._from,self._stamp,self._state = t,stamp,state
        self._until = min((d.start if d.start>t else d.end for d in e.debuffs if d.end>t),
                          default=D('Infinity'))
        return state

    def advance(self,t):
        # CharacterAbnormalCondition rounds per OnUpdate, not after summation.
        # t is battle time. Frozen FC frames advance no battle updates.
        if self.decays:
            # One exact floor division. A rounded frame_dt loses a frame at 1/6 s.
            frame = int(D(str(t))*self.hz//self.speed)
            if frame>self.frame:
                self.update(self.frame_dt,frame-self.frame)
                self.frame = frame

    def update(self,dt,ticks=1):
        require(dt>=0 and type(ticks) is int and ticks>=0,'eligible updates')
        decay = round(D(str(dt))*10)*ticks
        for k in self.acc:
            self.acc[k] = max(0,self.acc[k]-decay)

    def active(self,k,t):
        return self.until.get(k,0)>t

    def debuffed(self,t):
        return bool(self.debuffs) and any(t<end for live in self.debuffs.values() for _,end in live)

    def total(self,k,t):
        active = self.debuffs.get(k)
        if not active:
            return self.mods[k]
        values = (v for v,end in active if t<end)
        return self.mods[k]+(max(values,default=0) if k in HIGHER else sum(values))

    def probability(self,k,base,b,t):
        self.advance(t)
        j = 1 if k==101 else k
        require(j in range(1,7),'status',k)
        code = STATUS_BASE[j]
        a = max(0,base+b.get(1001,0)-b.get(1002,0)+b.get(code+1,0)-b.get(code+2,0))
        r = max(0,self.ep[j-1]+self.acc[j]+self.total(1003,t)-self.total(1004,t)
                +self.total(code+3,t)-self.total(code+4,t))
        return min(1000,max(0,a-r))

    def status(self,k,base,duration,t,b,actor,source,event,*,hit=True,skill=True):
        require(duration>0,'duration')
        if not hit or (skill and self.flags&4) or (k!=101 and self.until.get(k,0)>t+duration):
            return 'no_effect'
        p = self.probability(k,base,b,t)
        ok = self.streams.chance(actor,k,source,event,'status',self.key,p)
        if ok:
            if k==101:
                self.hell.append(t+duration)
            else:
                self.until[k] = t+duration
                self.acc[k] += 200
        self.events.append((source,event,self.key,k,p,ok))
        return 'applied' if ok else 'resisted'

    def rejection(self,t):
        return min(1000,max(0,self.total(200,t)-self.total(201,t)+50*min(10,self.fire)))

    def debuff(self,k,v,duration,t,actor,source,event,*,hit=True):
        require(k in STRATEGY and duration>0,'debuff',k)
        # SkillEffectBuff.IsEnable: HasFlag(29) needs every bit, so charge (28) lets debuffs in.
        if not hit or t<self.enemy.resist_until or self.flags&29==29:
            return 'no_effect'
        p = self.rejection(t)
        if p>0 and self.streams.chance(actor,k,source,event,'debuff',self.key,p):
            self.events.append((source,event,self.key,k,p,False))
            return 'resisted'
        end = t+duration
        if k in (21,51) and not self.enemy.add(actor,'def_down' if k==21 else 'void',
                                                D(v)/1000,t,end,len(self.events),confirmed=True):
            return 'no_effect'
        if STRATEGY[k] in ('latest','higher'):
            self.debuffs[k].clear()
        self.debuffs[k].append((v,end))
        self.events.append((source,event,self.key,k,p,True))
        return 'applied'

    def cleanse(self,t):
        self._state = None
        self.enemy.cleanse(t,len(self.events),0)
        self.debuffs.clear()
