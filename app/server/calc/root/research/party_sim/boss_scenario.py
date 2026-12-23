"""MAIN scoring only. No dependency on the detection engine."""
from dataclasses import replace
from decimal import Decimal as D

import combat
from spatial import Spatial
from inputs import Scenario,check,number
from sp46 import Assumptions,Patterns,PATTERNS,enemy_count


def card(gem,mode,length,adds_move='advance'):
    check(gem in ('허공','붕괴') and mode in ('manual','idle') and length in combat.LENGTHS,'카드')
    operation = 'idle' if mode=='idle' else 'tap' if gem=='허공' else 'pair'
    return Scenario(seconds=length,mode=operation,speed=2,auto_period=1,miasma=2,timing='asset',adds_move=adds_move)


def main_inputs(s,slots):
    # summons reserves target slots only. waves.schedule dispatches to schedule_enemies.
    check(not s.legacy_s16,'MAIN은 현행 시계만 지원')
    return replace(s,enemy='boss_adds',summons=((0,s.seconds,slots),),wave=None,replacements=(),
                   defense=27,def_up=0,weak=(),resist=(),debuff_resist=(),miasma=2,
                   start_mana=0,assault_start=None,kills=None,kill_chance=0,enemy_drops=False,
                   paired_draws=True,event_draws=True,source_rounds=True)


class PatternEnemy(combat.Enemy):
    """Time-dependent buffs must not rewrite DEF for already logged hits."""
    def __post_init__(self):
        super().__post_init__()
        self.boosts = []

    def boost(self,now,order,value):
        self.boosts.append((now,order,value))

    def at(self,t,order=None):
        t = number(t)
        if not self.boosts:
            return super().at(t,order)
        for start,seq,up in reversed(self.boosts):
            if start<t or start==t and (order is None or seq<=order):
                return combat.Enemy.at(replace(self,up=up),t,order)
        return super().at(t,order)


class MainTrials(combat.CombatTrials):
    def incoming(self):
        if 0 in self.c.live:
            super().incoming()
        else:
            # The boss skipped this tick. Keep later evade rolls paired.
            for i in self.c.p.front:
                self.c.ordinal('incoming',i)


class PatternCombat(Patterns,combat.Fight):
    trial_type = MainTrials

    def __init__(self,p,s,seed,pattern,cfg=Assumptions(),opt=combat.Options()):
        check(pattern in PATTERNS,'SP46 패턴')
        self.pattern,self.cfg = pattern,cfg
        # 12 + bypass roster (12), or at most one full-field skill per loop.
        slots = max(24,14+int(s.seconds//20))
        s = main_inputs(s,slots)
        hp = [cfg.line]+[cfg.add]*slots
        self.adds = {}             # registration order, geometry lives in Spatial
        self.identities = {0:0}    # stable through the killing hit and withdrawal
        self.trace = []
        self.hold = None
        self.waiting = self.observe_hit = False
        self.satiety = self.faith = self.phase = 0
        self.hellfire,self.resonance = cfg.hellfire,cfg.resonance
        super().__init__(p,s,seed,replace(opt,enemy_hp=hp))

    def schedule_enemies(self):
        if self.s.spatial:
            self.init_space()
        self.dynamic = True
        self.generations = {}
        self.live = ()
        self.battle.enemies[:] = [PatternEnemy(name,void_policy=self.s.void_policy) for name in self.names]
        self.spawn(0,0,None,'boss')
        if self.pattern=='연옥':
            self.set_fire(self.hellfire)
        self.at(0,.5,self.begin,1)

    def set_fire(self,stacks):
        self.hellfire = min(stacks,10)
        if self.cfg.reactions:
            self.battle.enemies[0].boost(self.now,len(self.out.events),number(self.hellfire)*D('.05'))

    def note(self,event,**detail):
        self.trace.append(dict(t=float(self.now),phase=self.phase,event=event,live=len(self.adds),**detail))

    def enemy_key(self,n):
        return self.identities[n]

    def create(self,key,roster):
        spawned = []
        positions = []
        for j,enemy in enumerate(roster):
            n = next(i for i in range(1,len(self.names)) if i not in self.adds)
            self.clean(n)
            self.identities[n] = (*key,j)
            self.adds[n] = enemy
            if self.s.spatial:
                positions.append(self.place(key,j,n,enemy))
            hp = self.cfg.add
            if self.cfg.one_strong:
                half = hp//2
                hp += half*(len(roster)-1) if not j else -half
            self.enemy_max[n] = self.enemy_hp[n] = hp
            serial = self.appearances[n]+1
            self.spawn(n,serial,j,enemy)
            self.live = tuple(self.adds)+((0,) if 0 in self.generations else ())
            spawned.append((n,serial,enemy,hp))
            if self.cfg.attack_period:
                self.at(self.now+number(self.cfg.attack_period),4,self.add_attack,n,serial,0)
        self.note('spawn',key=key,generated=len(spawned),members=spawned,
                  **(dict(positions=positions,boss=self.point(0)) if self.s.spatial else {}))

    def clean(self,n):
        e = self.battle.enemies[n]
        e.cleanse(self.now,len(self.out.events),0)
        if e.boosts:
            e.boost(self.now,len(self.out.events),D(0))
        for (name,_),group in self.fx.live.items():
            if name==e.name:
                for b in group.values():
                    b.end = min(b.end,self.now)

    def remove_add(self,n,reason,killer=None,source=None):
        enemy = self.adds.pop(n)
        serial = self.generations[n]
        if reason!='kill':
            self.clean(n)
            del self.generations[n]
            self.live = tuple(j for j in self.live if j!=n)
        else:
            self.defeat(n,serial,self.enemy_key(n)[-1],enemy,0,killer,source)
        self.enemy_hp[n] = 0
        self.note(reason,slot=n,serial=serial,enemy=enemy,killer=killer,
                  **({'source':source} if source else {}))
        if reason=='kill':
            self.check_clear()

    def credit(self,i,path,n,amount):
        if n not in self.generations or amount<=0:
            return
        if n:
            super().credit(i,path,n,min(self.enemy_hp[n],amount))
            if not self.enemy_hp[n]:
                # rank_hit uses roster[0] for accounting only.
                if path=='crystal' and self.s.review43:
                    self.remove_add(n,'kill',source='crystal')
                else:
                    self.remove_add(n,'kill',i)
            return
        super().credit(i,path,0,amount)
        if self.observe_hit:
            self.note('first_hit',actor=i,path=path,amount=amount)
            self.observe_hit = False
        if self.phase==1 and self.enemy_hp[0]<=0:
            self.enemy_hp[0] += self.cfg.line
            self.phase = 2
            self.at(self.now,.5,self.begin,2)
        # The extended line stays targetable, with no damage ceiling.
        self.enemy_hp[0] = max(1,self.enemy_hp[0])

    def deal(self,i,path,targets,*args,**kw):
        # Includes pursuit, summons and other paths outside resolve_hit.
        super().deal(i,path,tuple(n for n in targets if n in self.generations),*args,**kw)

    def area(self,n):
        # Each live unit occupies one position. Local attacks retain the range
        # assumption in Options. A dead slot never changes the order on reuse.
        center = self.live.index(n) if n in self.live else 0
        return tuple(self.live[k] for k in sorted(range(len(self.live)),key=lambda k:abs(k-center))
                     [:self.opt.area_count])

    def plan(self,i,ev):
        values,targets = super().plan(i,ev)
        if targets and ev.kind in ('self_skill','fc_attack'):
            w = self.w[i]
            if '敵全体' in w.action and '範囲' not in w.action and w.x['attack']:
                limit = combat.model.OFF['skillTargetLimits'].get(str(i),{}).get('targets',len(self.live))
                group = self.live[:limit]
                if w.x['attack']['split']:
                    values = tuple(v*len(targets)/len(group) for v in values)
                targets = group
        return values,targets

    def resolve_hit(self,i,ev,n,targets,values):
        skill = ev.kind in ('self_skill','fc_attack')
        charm = self.pattern=='천사' and skill and i in (1300035,1200005)
        key = (i,ev.kind,ev.details.get('draw_index'),n)
        if self.s.review43 and skill and i==1300035 and values:
            # The four active FireSkillClips share a time. Speed flight is 0 in
            # this clock. Freeze all four before resolving even the first hit.
            a = ev.details
            if 'riera_fire' not in a:
                if not self.live or (self.s.spatial and not self.candidates()):
                    return
                a['riera_fire'] = tuple(self.combat_rng.choice(
                    self.candidates() if self.s.spatial else self.live,'riera',*key[:-1],part,identity=self.enemy_key)
                    for part in range(len(a['coefficients'])))
                a['generations'] = self.generations.copy()
                a['targets'] = tuple(self.names[j] for j in a['riera_fire'])
            if len(values)>1:
                for part,value in enumerate(values,n):
                    self.hit(i,ev,part,targets,(value,))
                return
            targets = (a['riera_fire'][n],)
        elif charm and i==1300035 and self.live:
            target = self.combat_rng.choice(self.live,'riera',*key,identity=self.enemy_key)
            ev.details['generations'][target] = self.generations[target]
            targets = (target,)
        super().resolve_hit(i,ev,n,targets,values)
        if charm:
            fc = ev.kind=='fc_attack'
            duration = (8.9 if fc else 5.9) if i==1300035 else (13.1 if fc else 8.6)
            for j in targets:
                if j in self.adds and self.generations[j]==ev.details['generations'].get(j):
                    if self.combat_rng.random('charm',*key,self.enemy_key(j))<.5:
                        self.give([self.names[j]],'charm',i,1,duration)

    def charmed(self,n):
        return bool(self.fx.get(self.now,self.names[n],'charm'))

    def appeal(self,kind):
        count = enemy_count(len(self.adds),0 in self.live)
        self.note('appeal',kind=kind,count=count)
        if count>=1 and self.cfg.reactions:
            self.later(5,self.bless,kind,self.faith)

    def bless(self,kind,level):
        ids = sorted(self.live,key=lambda n:self.enemy_hp[n]/self.enemy_max[n])
        if kind=='A':
            ids = ids[:1+level]
        for n in ids:
            hp = self.enemy_max[n]
            self.enemy_hp[n] = min(hp,self.enemy_hp[n]+int(hp*(.05+.07*level)))
            if kind=='A':
                self.battle.enemies[n].boost(self.now,len(self.out.events),D(10+4*level)/100)
                self.at(self.now+10+4*level,.5,self.end_bless,n,self.generations[n])
        self.note('bless',kind=kind,targets=ids,level=level)

    def end_bless(self,n,serial):
        if self.generations.get(n)==serial:
            self.battle.enemies[n].boost(self.now,len(self.out.events),D(0))

    def add_attack(self,n,serial,index):
        if self.generations.get(n)!=serial:
            return
        targets = self.active(self.p.front)
        if targets and not self.charmed(n):
            i = targets[0]
            key = ('add',self.enemy_key(n),i,index)
            with self.drawing(*key):
                self.note('incoming',slot=n,serial=serial,target=i)
                if self.trials.rng.random(*key,'evade')<self.trials.chance(i,'evade'):
                    self.emit('evade',i,rate=self.trials.chance(i,'evade'))
                    self.trials.trigger(i,'evade')
                else:
                    self.trials.incoming_hit(i)
        self.at(self.now+number(self.cfg.attack_period),4,self.add_attack,n,serial,index+1)

    def finish(self):
        r = super().finish()
        r.totals['effective'] = r.totals['boss']
        return r


class BossFight(Spatial,PatternCombat):
    pass


def score(p,s,seed,cfg=Assumptions()):
    return tuple(BossFight(p,s,seed,name,cfg).finish().totals['boss'] for name in PATTERNS)


ALL = tuple(range(len(PATTERNS)))
GIA = PATTERNS.index('기아')
NO_GIA = tuple(i for i in ALL if i!=GIA)  # s43e: 기아 lies outside the 1/3-1/2 band at both ends


def verdict(pairs,order=False,keep=ALL):
    """keep = pattern indices summed per seed (s43e: NO_GIA for the check without 기아)."""
    pairs = list(pairs)
    keep = tuple(keep)
    check(len(pairs)%2==1 and all(len(a)==len(b)==6 for a,b in pairs),'6종 × 홀수 짝 시드')
    check(keep and set(keep)<=set(ALL) and len(set(keep))==len(keep),'패턴 선택')
    sums = [(sum(a[i] for i in keep),sum(b[i] for i in keep)) for a,b in pairs]
    wins = sum(b>a for a,b in sums)
    base,candidate = map(sum,zip(*sums))
    return dict(wins=wins,ties=sum(b==a for a,b in sums),runs=len(sums),
                base=base/(len(keep)*len(sums)),candidate=candidate/(len(keep)*len(sums)),
                replace=wins>len(sums)//2 and (not order or candidate*200>=base*201))


def excluded(base,candidate):
    return {**combat.rank_exclusions(base),**combat.rank_exclusions(candidate)}


def paired(base,candidate,mode,length,seeds,cfg=Assumptions(),adds_move='advance'):
    s = card(base.back_crystal,mode,length,adds_move)
    return [(score(base,s,k,cfg),score(candidate,s,k,cfg)) for k in seeds]


def compare(base,candidate,mode,length,seeds=range(201),cfg=Assumptions(),*,order=False,adds_move='advance'):
    """One card only, one paired vote per seed. No role/area quota."""
    seeds = tuple(seeds)
    check(len(set(seeds))==len(seeds) and len(seeds)%2==1,'중복 없는 홀수 시드')
    check(base.back_crystal==candidate.back_crystal,'같은 크리스탈 필요')
    out = excluded(base,candidate)
    if out:
        return dict(replace=False,excluded=out)
    return verdict(paired(base,candidate,mode,length,seeds,cfg,adds_move),order)


BOUNDS = ('advance','hold')
LABELS = ('교체','유지','위치 의존','제외')


def end_label(votes):
    decisions = {m:bool(votes[m]['replace']) for m in BOUNDS}
    if len(set(decisions.values()))!=1:
        return '위치 의존'
    return '교체' if decisions['advance'] else '유지'


def bounds_verdict(ends,order=False,gia_check=False):
    """s43e: ends = {'advance': pairs, 'hold': pairs}, each pair = (six base, six candidate).

    The six-pattern vote must agree at both ends. The same vote without 기아 is always
    reported (no_gia, gia_flip). 12/19 user: an in-game screenshot confirms the 기아 boss
    stands in front with about half the adds behind it, so >1/2 boss selection is correct.
    The 기아 check alone therefore no longer makes a card position-dependent unless
    gia_check=True (the s43d review's conservative variant, kept for comparison)."""
    check(set(ends)==set(BOUNDS),'두 끝 필요')
    six = {m:verdict(ends[m],order) for m in BOUNDS}
    five = {m:verdict(ends[m],order,NO_GIA) for m in BOUNDS}
    a,b = end_label(six),end_label(five)
    label = a if a==b or not gia_check else '위치 의존'
    return dict(six,agree=a!='위치 의존',replace=label=='교체',verdict=label,six_verdict=a,
                gia_flip=a!=b,no_gia=dict(five,verdict=b))


def compare_bounds(base,candidate,mode,length,seeds=range(201),cfg=Assumptions(),*,order=False,gia_check=False):
    """s43d: the same paired vote at both movement bounds of the adds.

    advance = adds walk as the code says (s43c model + 3 m), hold = adds stay at spawn.
    The user-observed 1/3-1/2 boss share lies between the two. Use the verdict only if
    both ends agree; otherwise report the card as position-dependent.
    s43e: a rank-excluded side gives '제외' (never '유지'). The vote without 기아 is reported;
    it changes the label only with gia_check=True (see bounds_verdict)."""
    seeds = tuple(seeds)
    check(len(set(seeds))==len(seeds) and len(seeds)%2==1,'중복 없는 홀수 시드')
    check(base.back_crystal==candidate.back_crystal,'같은 크리스탈 필요')
    out = excluded(base,candidate)
    if out:
        return dict({m:dict(replace=False,excluded=out) for m in BOUNDS},agree=True,replace=False,
                    verdict='제외',six_verdict='제외',gia_flip=False,excluded=out,no_gia=dict(verdict='제외'))
    ends = {m:paired(base,candidate,mode,length,seeds,cfg,m) for m in BOUNDS}
    return bounds_verdict(ends,order,gia_check)
