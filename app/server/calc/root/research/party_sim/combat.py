"""Stage 4. Damage and receiver effects on the Stage 2 queue. No score conversion."""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal as D
from math import floor, sqrt
from draws import Draws

from inputs import (AQUA, FLARE, BERISA, BOOK, CHIHIRO, DRESS, GEAR, GEMMA, PICO, Scenario,
                    check, number, DAMAGE_WEAPONS)
from party_sim import (ALBA, ARIEL, ASHLEY, CHRISTY, Clock, IMPACT, PASSION,
                       SHANNON, STEMIA, VESPERA)
from procs import DIANA, MIL, Trials, WENDY
from crystal import AYAME, Battle, CrystalHit, Enemy, RANK, crystal_damage
from sources import model
from monte_carlo import stats
from asset_times import chain_start
import chardb
from character_effects import CharacterEffects,clip_rate
from db_roster import CHI,KAT,FORT,MAG,FAR,SPECIAL,effects

GRADIA, WISTERIA, ELEKTRA, LUCITA, HALEY, AISHA = 1300006,1300007,1300008,1300014,1300052,1200019
SCARLET, BETTY, CHERYL = 1300042,1100009,1100011
PATHS = ('normal','self','fc','extra','crystal')
# m_weapons, rank 5 upper group base, then optional enhancement (review §2.3).
WEAPON = dict(zip(range(1010,1090,10),(569,683,614,774,819,910,683,683)))
PASSIVE = {CHERYL:.156,SHANNON:.118,1200005:.118,AYAME:.142,GRADIA:.05,WISTERIA:.05,
           DIANA:.05,LUCITA:.05,ARIEL:.30,WENDY:.05,CHRISTY:.237,HALEY:.237,
           BERISA:.05,VESPERA:.05}
MAXIMUM = {14,41,42,51,52,53,54,55,56,140,141}


@dataclass(frozen=True)
class Options:
    area_back: bool = False
    idle_heal: bool = True
    heal_threshold: float = .5
    chip_charge: bool = True
    hit_roll: bool = False
    book_owner: int | None = None
    hp: tuple = ()              # (member, initial HP fraction)
    enemy_hp: tuple = ()        # near to far, initial HP, no damage cap
    chip: float = .02           # missing HP per assumed incoming hit
    heal: float = .1            # ordinary heal in fractions of target max
    weapons: tuple = ()         # (member, flat ATK replacing rank 5)
    buffs: tuple = ()           # (t, receiver, type, source, value, duration)
    content: float = 1
    pursuit: float = 1
    cannon_interval: float = 3.32
    cannon_power: float = 1
    area_count: int = 3
    stack_collapse: bool = True
    stemia_proc: float = .5
    ordinary: float = 1
    heal_event_on_full: bool = True  # s32: GiveRecovery / ReceiveRecovery only

    def __post_init__(self):
        check(0<=self.heal_threshold<=1,'회복 문턱')
        check(all(type(x) is bool for x in (self.area_back,self.idle_heal,
              self.chip_charge,self.hit_roll,self.stack_collapse)),'회복/차지/피해 설정')
        check(0<=self.stemia_proc<=1 and 1<=self.area_count<=3 and type(self.area_count)==int,'범위')
        for v in (self.chip,self.heal,self.content,self.pursuit,self.cannon_power,self.ordinary):
            check(number(v)>=0,'피해/회복 계수')
        check(number(self.cannon_interval)>0,'소환 간격')


@dataclass
class Buff:
    target: int | str
    kind: int | str
    source: object
    value: float
    start: D
    end: D
    category: str = 'general'


class Effects:
    """Keep a trace, plus only the latest instance per receiver, type and source."""
    def __init__(self,void_policy='higher'):
        self.void_policy=void_policy
        self.history = []
        self.live = defaultdict(dict)

    def put(self,t,j,k,src,v,end,category='general'):
        check(category in ('general','cumulative','passive','status'),'버프 분류')
        group = self.live[j,k]
        if k==51 and self.void_policy=='higher' and category=='general':
            for old in group.values():
                if old.category=='general' and old.start<=t<old.end:
                    if old.value>v or old.value==v and old.end>=end:
                        return old
                    old.end=t
        if category=='cumulative':
            src=(src,len(self.history))
        if src in group and group[src].end>t:
            group[src].end = t
        b = Buff(j,k,src,v,t,end,category)
        group[src] = b
        self.history.append(b)
        return b

    def get(self,t,j,k):
        group = self.live.get((j,k))
        if not group:
            return 0
        values = (b.value for b in group.values() if b.start<=t<b.end)
        if k in MAXIMUM and any(b.category!='general' for b in group.values()):
            general=total=other=0
            for b in group.values():
                if b.start<=t<b.end:
                    if b.category=='cumulative':
                        total+=b.value
                    elif b.category=='general':
                        general=max(general,b.value)
                    else:
                        other=max(other,b.value)
            return max(general+total,other)
        return max(values,default=0) if k in MAXIMUM else sum(values)

    def bucket(self,t,i,enemy,path,void=0,conditional=0):
        def a(k):
            return self.get(t,i,k)
        def e(k):
            return self.get(t,enemy,k)
        v = 1+a(41)-a(42)+max(e(51),void)-e(52)
        if path=='normal':
            v += e(53)-e(54)
        if path in ('fc','self'):
            v += a(140)-a(141)+e(55)-e(56)
        return max(0,v+conditional)


def damage(atk,defense,coefficient,crit=1,weak=False,bucket=1,content=1,resist=0,*,weak_bonus=0):
    return floor(max(1,atk)/sqrt(max(1,defense))*coefficient*crit*
                 ((1.1+weak_bonus) if weak else 1)*max(0,bucket)*max(0,content)*min(1,max(0,1-resist)))


class CombatTrials(Trials):
    track_healing = True

    def trigger(self,i,k,*source):
        super().trigger(i,k,*source)
        if i==AQUA and k=='combo':
            self.pending.add(i)

    def chance(self,i,key,raw=False):
        if (i,key) in self.over or key not in ('crit','combo'):
            return super().chance(i,key)
        c = self.c
        if key=='combo':
            if raw:
                return super().chance(i,key,raw=True)+c.fx.get(c.now,i,'combo')
            return min(1,super().chance(i,key)+c.fx.get(c.now,i,'combo'))
        rate = self.rates[i,key]+c.fx.get(c.now,i,30)-c.fx.get(c.now,i,31)
        if self.until[i,'crit']>c.now:
            rate += .148 if i==DIANA else .20
        return model.critical(rate,1)[0]

    def incoming_hit(self,i):
        self.c.lose(i,self.c.opt.chip)
        if not self.c.present(i):
            return
        if self.c.opt.chip_charge:
            self.c.gain(i,number(self.c.opt.chip)*self.c.limits[i]*
                        number(self.c.s.damage_ratio),'damage')
        super().incoming_hit(i)

    def heal(self,i,targets):
        self.c.healing(i,targets,self.c.opt.heal,origin='ability',coefficient=0 if i=='assist' else 1)


@dataclass
class Result:
    timeline: object
    battle: Battle
    buffs: list
    totals: dict
    protection: dict


class Fight(CharacterEffects,Clock):
    trial_type = CombatTrials
    ANIMATED = Clock.ANIMATED + ('weapon_land','heal_land','heal_launch','character_clip')

    def __init__(self,p,s=Scenario(),seed=0,opt=Options()):
        check(type(opt.heal_event_on_full) is bool,"회복 이벤트 조건")
        self.opt = opt
        self.fx = Effects(s.void_policy)
        self.roll_rng = Draws('hit/'+str(seed),s.paired_draws)
        self.weapon_rng = Draws('append/'+str(seed),s.paired_draws)
        self.heal_counts = defaultdict(Counter)
        self.heal_coeff = Counter()
        self.heal_points = Counter()
        self.combat_rng = Draws('combat/'+str(seed),s.paired_draws)
        self.crit_rng = {i:Draws(f'crit/{seed}/{i}',s.paired_draws) for i in p.ids}
        self.crystal_rng = Draws(f'crystal/{seed}',s.paired_draws)
        self.tally = Counter()
        self.once = set()
        self.wait_normal = set()
        self.wait_skill = set()
        self.stack = Counter()
        self.cannon_end = D(0)
        self.stemia_cast = None
        self.names = s.enemy_names
        self.battle = Battle([Enemy(n,s.defense,s.def_up,s.resist,s.weak,s.void_policy)
                              for n in self.names])
        for e,rate in zip(self.battle.enemies,s.debuff_resist):
            e.seed,e.rejection=seed,rate
            if s.paired_draws:
                e.resistance_draws = Draws(f"debuff/{seed}/{e.name}",True)
        for values in (s.weak,s.resist,opt.enemy_hp):
            check(not values or len(values)==len(self.names),'적별 값 필요')
        check(all(type(v) is bool or v in (0,1) for v in s.weak),'적별 약점 일치 여부')
        self.enemy_max = opt.enemy_hp or (10**9,)*len(self.names)
        check(all(number(v)>0 for v in self.enemy_max),'적 체력')
        self.enemy_hp = list(self.enemy_max)
        self.hp = dict.fromkeys(p.ids,D(1))
        self.hp.update((i,number(v)) for i,v in opt.hp)
        self.scripted_life={i for i,_,_ in s.fallen}
        for pairs in (opt.hp,opt.weapons):
            check(len(dict(pairs))==len(pairs) and all(i in p.ids and number(v)>=0 for i,v in pairs),'개별 값')
        check(all(v<=1 for v in self.hp.values()),'체력 비율')
        # s34: action/chain effects at char_db root clip times (asset timeline only).
        self.clip_mode = s.clip_hits=='db' and s.timing=='asset' and not s.legacy_s16
        self.stemia_landing = self.clip_mode and s.stemia_landing
        self.clip_cache = {}
        self.clip_known = {}
        super().__init__(p,s,seed)

    def knockout(self,i):
        # A supplied observation replaces inferred deaths for that character only.
        if i in self.scripted_life or i in self.dead:
            return
        self.dead.add(i)
        self.reset_life(i,'death')
        self.emit('leave',i,reason='hp_zero')

    def special_effect(self,i,epoch):
        super().special_effect(i,epoch)
        if self.epoch[i]!=epoch or not self.present(i):
            return
        if i==CHI:
            self.grant(i,i,IMPACT,1,20471)
            self.at(self.now+D('1.9834'),3,self.chi_special,epoch,self.draw_event)
        elif i==GRADIA:
            self.gradia_pulse()
        elif i==HALEY:
            self.bolt(self.draw_event[2] if self.draw_event[:2]==(i,'assist_special') else None)
        elif i==1300023 and self.injured():
            self.healing(i,[min(self.injured(),key=self.hp.get)],.312,heal_type=1,coefficient=.312)

    def chi_special(self,epoch,parent):
        if self.epoch[CHI]==epoch and self.present(CHI):
            with self.drawing(*parent):
                self.give(self.eligible(self.p.back),140,20471,clip_rate('1300067/ctx2/4405',7),10)

    def gradia_pulse(self):
        if self.present(GRADIA):
            self.give(self.p.back+(GRADIA,),10,'gradia30',.093,10)

    def setup(self):
        self.out.detailed_debuffs=True
        for i in self.m:
            if not self.hp[i]:
                self.knockout(i)
        for i,a,b in self.s.absences+self.s.fallen:
            self.at(b,2,self.resume_heals)
        o = self.opt
        self.stats = {i:w.x['stats'] for i,w in self.w.items()}
        self.gear = {j:n for n,j in self.out.owners.items() if n!=DRESS}
        if self.s.damage_weapons:
            self.gear.update((j,n) for n,j in self.p.holders or () if n in DAMAGE_WEAPONS)
        if BOOK in self.out.owners:
            for i in self.m:
                if ((self.p.holders is None and self.w[i].weapon['name']==BOOK and i not in self.gear)
                        or (BOOK,i) in (self.p.holders or ())):
                    self.gear[i] = BOOK
        self.book_owner = o.book_owner if o.book_owner is not None else self.out.owners.get(BOOK)
        check(self.book_owner is None or self.gear.get(self.book_owner)==BOOK,'마도서 실행자')
        self.base = {}
        for i,st in self.stats.items():
            self.base[i] = st['attack']+dict(o.weapons).get(i,WEAPON[st['weaponType']])
            personal = GEAR.get(self.gear.get(i),{}).get('self',{})
            self.trials.rates[i,'crit'] = st['crit']+self.s.equipment_crit+personal.get('crit',0)
            if i not in (DIANA,CHIHIRO):
                self.trials.rates[i,'crit'] += self.w[i].buffs['회심률']
            for src,v in [('passive',.095 if i==BERISA and self.s.video_max_abilities else PASSIVE.get(i)),('weapon',personal.get('attack')),
                          ('scenario',self.s.attack_buff)]:
                if v:
                    self.give([i],10,src,v)
            if i in (WENDY,DIANA):
                self.give([i],32,i,.125 if i==WENDY else .312)
        if FLARE in self.m and self.present(FLARE):
            count = sum(self.kind(j)==IMPACT for j in self.m)
            self.give([j for j in self.field if self.kind(j)==IMPACT],10,'flare_passive',.008*count)
        if PICO in self.m and self.present(PICO):
            self.give(self.allies,10,PICO,.062)
        if GRADIA in self.m and self.present(GRADIA):
            self.give(self.p.back,10,GRADIA,.062)
            if GRADIA not in self.special_assists:
                self.every(30,self.gradia_pulse)
        if HALEY in self.field or (self.s.assist_skills and HALEY in self.m):
            if HALEY not in self.special_assists:
                self.every(20,self.bolt)
        for t,j,k,src,v,d in o.buffs:
            check((j in self.m or j in self.names) and number(t)>=0 and number(d)>0,'버프')
            self.at(t,1,self.scheduled_effect,(src,'buff_input',j,k),self.give,[j],k,src,v,d)
        for i,n in self.gear.items():
            if n=='覇光の剣':
                self.every_trigger(30,self.gear_buff,i,n)
        super().setup()
        if self.s.all_characters:
            self.setup_characters()
        for j,_ in self.s.initial_crests:
            self.threshold(j)

    def give(self,ids,k,src,v,d=None):
        end = self.end if d is None else min(self.end,self.now+number(d))
        for j in ids:
            if j in self.m and not self.present(j):
                continue
            if j=='boss' and k in (51,55) and self.now<self.battle.enemies[0].resist_until:
                continue
            if k==51 and j in self.names and self.s.void_policy=='higher':
                e=self.battle.enemies[self.names.index(j)]
                if not e.add(src,'void',v,self.now,end,len(self.out.events),event=self.event_key()):
                    continue
                for prev in self.fx.live.get((j,51),{}).values():
                    prev.end=min(prev.end,self.now)
            b = self.fx.put(self.now,j,k,src,v,end)
            self.emit('buff',j,buff=b,until=end)
            if (j==FORT and self.s.all_characters and self.s.procs and k in (10,20,30,32,41,120,140,202)
                    and src not in (FORT,20378,'passive','scenario','weapon')
                    and (src in self.m or src in (20467,20468,20471,20473) or
                         self.draw_event and self.draw_event[0] in self.m and self.draw_event[0]!=FORT)):
                self.fortuna_received(src,k)

    def atk(self,i):
        def a(k):
            return self.fx.get(self.now,i,k)
        rate = a(10)-a(11)+a(14)
        if i==MIL and self.s.video_max_abilities and self.m[i].held>=5:
            rate += .285
        if self.s.all_characters and i==MAG:
            if self.now<self.plant_until:
                rate += effects()[20020,10]['value']/1000
            if self.m[i].held>=5:
                rate += effects()[20021,10]['value']/1000
        if i==ALBA and self.m[i].held>=5:
            rate += .375
        if i==AISHA and self.hp[i]>=.5:
            rate += .118
        return max(1,floor((self.base[i]+a(12)-a(13))*(1+rate)*(1+a('secondary'))+1e-9))

    def top(self,ids):
        if self.stemia_cast in ids:
            return self.stemia_cast
        return max(ids,key=self.atk)

    def threshold(self,j):
        n = self.m[j].held
        if j in self.once:
            return
        if j==STEMIA and n>=10:
            self.give([i for i in self.allies if self.kind(i)==PASSION],10,'passion10',.125)
        elif j==GEMMA and n>=5:
            self.give(self.allies,10,'gemma5',.093)
        elif j==LUCITA and n>=5:
            self.give(self.p.back,32,j,.187)
        else:
            return
        self.once.add(j)

    def grant(self,i,j,k,n,source):
        if self.kind(j)!=k or not self.present(j):
            return
        before = self.m[j].held
        super().grant(i,j,k,n,source)
        self.threshold(j)
        if j==KAT and k==IMPACT and n:
            self.katel_received(i,source)
        if AQUA in self.m and k==PASSION and self.present(AQUA):
            self.stack['likes'] += self.m[j].held-before
            if self.stack['likes']>=10:
                added,self.stack['likes'] = divmod(self.stack['likes'],10)
                self.stack[AQUA] = min(.7,self.stack[AQUA]+added*.022)
                self.give([AQUA],10,'likes',self.stack[AQUA])
        name = self.gear.get(j)
        if name==BOOK and self.out.owners.get(BOOK)!=j and k==PASSION:
            self.eff_buff(i,j,5,15,'book')
        if name:
            g = GEAR[name]
            if g['trigger']=='grant' and g['crest']==k and self.m[j].held>=g['need']:
                self.gear_buff(j,name)

    def gear_buff(self,i,name):
        g = GEAR[name]
        if not self.present(i) or g['kind'] not in ('공격력','회심률','연격률'):
            return
        group = {'백':self.p.back,'프론트':self.p.front}.get(g['target']) or self.gear_allies(name)
        k = {'공격력':10,'회심률':30,'연격률':'combo'}[g['kind']]
        v = g['value']
        if g.get('cap') and self.reviewed_gear(name,'stack_scope')=='recipient':
            # §17 E164: 星詠みの杖 +5%p per recipient, cap 30%p on that recipient only.
            step = self.reviewed_gear(name,'step_permille')/10
            cap = self.reviewed_gear(name,'cap_permille')/10
            for j in group:
                if j in self.m and not self.present(j):
                    continue
                self.stack[name,j] = min(cap,self.stack[name,j]+step)
                self.give([j],k,name,self.stack[name,j]/100,g['duration'])
            return
        if g.get('cap'):
            self.stack[name] = v = min(g['cap'],self.stack[name]+v)
        per = g.get('stackOnReceipt') or self.reviewed_gear(name,'expiration')=='per_grant'
        src = (name,len(self.fx.history)) if per else name
        self.give(group,k,src,v/100,g['duration'])

    def eff_buff(self,i,j,percent,duration,name):
        super().eff_buff(i,j,percent,duration,name)
        # Stage 2 owns gauge arithmetic. Expose the receiver timeline without applying it twice.
        src = (name,len(self.fx.history)) if self.per_grant(name) else name
        self.fx.put(self.now,j,'efficiency',src,float(percent)/100,min(self.end,self.now+number(duration)))

    def needs_heal(self):
        return super().needs_heal() or (self.s.mode=='idle' and self.opt.idle_heal and
               self.p.healer and any(self.hp[i]<=number(self.opt.heal_threshold) for i in self.active(self.field)))

    def defeat(self,slot,*args):
        e = self.battle.enemies[slot]
        for j,b in enumerate(e.debuffs):
            if b.end>self.now:
                e.debuffs[j] = replace(b,end=self.now,end_order=len(self.out.events))
        for (target,_),effects in self.fx.live.items():
            if target==e.name:
                for b in effects.values():
                    b.end = min(b.end,self.now)
        self.enemy_hp[slot] = self.enemy_max[slot]
        super().defeat(slot,*args)

    def injured(self):
        return [j for j in self.active(self.field) if self.hp[j]<1]

    def resume_heals(self):
        # Only one pending action per healer. Re-check HP when it gets its turn.
        for pending,priority,fn in ((self.wait_normal,3,self.normal),(self.wait_skill,4,self.cast_ready)):
            for j in sorted(pending):
                self.at(self.now,priority,fn,j)
            pending.clear()

    def lose(self,i,x):
        before = self.hp[i]
        self.hp[i] = max(D(0),before-number(x))
        self.emit('hp_loss',i,before=float(before),after=float(self.hp[i]))
        if not self.hp[i]:
            self.knockout(i)
        if self.hp[i]<1 and (self.wait_normal or self.wait_skill):
            self.resume_heals()

    def damage(self,i,fraction):
        if self.present(i):
            self.lose(i,fraction)
        super().damage(i,fraction)

    def normal(self,i,extra=False):
        if self.w[i].book and self.present(i) and self.action_gate(i)<=self.now and not self.injured():
            if (not extra or not self.old_ordinary) and i not in self.wait_normal:
                self.wait_normal.add(i)
                self.emit('heal_wait',i,action='normal')
            return
        super().normal(i,extra)

    def stemia_candidates(self):
        # s34 §15 B01–03 (코드 검수 완료): Distance(3) 20 = highest ATK front/back ally 1, no HP
        # deficit; only the Healer normal branch needs an injured ally.
        if self.s.stemia_rule=='highest':
            return self.active(self.field)
        return self.injured()

    def cast_ready(self,i):
        if i==MAG and self.now<self.plant_until:
            return
        if (i==STEMIA and self.present(i) and self.m[i].gauge>=self.limits[i]
                and not self.stemia_candidates()):
            if i not in self.wait_skill:
                self.wait_skill.add(i)
                self.emit('heal_wait',i,action='self_skill')
            return
        super().cast_ready(i)

    def stemia_target(self):
        return self.stemia_cast

    HEAL_EXCLUDED = ('periodic','ability','append_skill')  # B07 Give / E122 exclude_heal

    def healing(self,i,ids,amount,*,area=False,origin='skill',heal_type=0,source=1,
                coefficient=1,cap=0,fixed=0,owner=None):
        """origin: 'skill' (action/chain/normal clips) or an excluded source (s36 E122)."""
        give = not (self.s.heal_source_filter and origin in self.HEAL_EXCLUDED)
        receipts = 0
        draws = []
        recipients = [j for j in self.active(ids) if area or owner is not None or self.hp[j]<1]
        if recipients:
            self.heal_coeff[i] += float(coefficient)
        for j in recipients:
            before = self.hp[j]
            # The recovery crystal has no character stats or DB clip coefficient.
            points = self.potential(i,j,heal_type,source,coefficient,cap,fixed) if i in self.stats else 0
            self.heal_points[i] += points
            fraction = number(amount) if amount is not None else D(points)/self.stats[j]['hp']
            delta = min(fraction,1-before)
            event = self.opt.heal_event_on_full or delta>0
            receipts += int(event)
            if event:
                draws.append((j,before>=1))
            self.hp[j] = before+delta
            heal = self.emit('heal',i,target=j,effective=float(delta),area=area,before=float(before),after=float(self.hp[j]))
            if self.s.db_heals:
                heal.details.update(coefficient=float(coefficient),heal_type=heal_type,stat_source=source,
                                    potential=points,owner=owner)
            if event:
                self.heal_counts[i][j] += 1
                self.emit('heal_received',j,source=i)
                if self.s.procs:
                    self.trials.trigger(j,'heal',i,origin,owner)
            if i==self.book_owner and give:
                # §17 E121: per-grant expiry under the reviewed rules
                self.give([j],10,(BOOK,len(self.fx.history)) if self.per_grant(BOOK) else BOOK,.10,15)
            if i==STEMIA and (self.opt.stemia_proc==1 or self.s.procs and self.combat_rng.random(i,'stemia',j,*self.event_key(owner))<self.opt.stemia_proc):
                self.give([j],10,'stemia_heal',.25,10)

        if i==MIL and self.growth and receipts and self.s.procs and give:
            if not self.s.mil_per_target:
                if self.growth_rng.random(*self.event_key(i,'recovery',owner))<.30:
                    self.percent(i,self.growth,'mil_heal')
                return
            for j,full in draws:
                r = self.growth_rng.random(i,'recovery',j,*self.event_key(owner))
                ok = r<.30 and not (full and self.s.mil_full_hp_excluded)
                if 'trace' in self.s.mil_diag:
                    self.emit('mil_draw',i,target=j,full=full,own=j==i,success=r<.30,granted=ok)
                if ok:
                    self.percent(i,self.growth,'mil_heal')

    def potential(self,i,j,typ,source,coef,cap,fixed):
        # B05 reference points before overheal. No crit, element or random variation.
        if typ==0:
            def buff(k):
                return self.fx.get(self.now,i,k)
            power = max(1,floor((self.base[i]+buff(12)-buff(13))*(1+buff(110)-buff(111))))
            return floor(power*float(coef)*.4)
        if typ==1:
            a,b = self.stats[i]['hp'],self.stats[j]['hp']
            value = floor((a,b,max(a,b))[source]*number(coef))
            return min(cap,value) if cap else value
        check(typ==2,'회복 기준')
        return floor(fixed)

    def protection(self):
        minutes = float(self.s.seconds)/60
        def score(sources):
            counts = {j:sum(self.heal_counts[i][j] for i in sources) for j in self.p.ids}
            points = sum(self.heal_points[i] for i in sources)
            return dict(received=counts,R=sum(counts[j] for j in self.field)/len(self.field)/minutes,
                        H=sum(self.heal_coeff[i] for i in sources),potential=points,H_per_minute=points/minutes)
        sources = tuple(dict.fromkeys((*self.p.ids,*self.heal_counts)))
        return dict(**score(sources),by_source={i:score([i]) for i in sources})

    def ordinary_heal(self,i,enhanced):
        if enhanced and i==MIL:
            coef = D('.8' if self.s.video_max_abilities else '.675')
            return self.healing(i,self.field,number(self.opt.heal)*coef,area=True,coefficient=coef)
        injured = self.injured()
        if not injured:
            return
        j = min(injured,key=self.hp.get)
        if enhanced and i==STEMIA:
            row = self.p.front if j in self.p.front else self.p.back
            targets = self.field if self.opt.area_back else row
            return self.healing(i,targets,number(self.opt.heal)*D('1.333'),area=True,coefficient=1.333)
        coef = D('1.333') if enhanced and i==ARIEL else 1
        self.healing(i,[j],number(self.opt.heal)*coef,coefficient=coef)

    def emit(self,kind,actor,**info):
        ev = super().emit(kind,actor,**info)
        if kind=='spawn' and self.separate:
            self.battle.enemies[actor].identity = (self.enemy_key(actor),)
        if kind=='assault_start':
            self.battle.enemies[0].cleanse(self.now,len(self.out.events)-1,info['resist_until'])
            # B2: remove boss debuffs including attack down, preserving statuses.
            cleared = (11,51,55) if self.s.review42 else (51,55)
            for k in cleared:
                for b in self.fx.live.get(('boss',k),{}).values():
                    b.end = min(b.end,self.now)
        elif (kind=='fc_attack' and not self.timing16_enabled(actor)
              and (actor==DIANA or actor==LUCITA and info['held']>=5)):
            self.chain_clock_buff(actor)
        elif kind=='effect' and info['name']=='열풍':
            for i in self.allies:
                self.fx.put(self.now,i,('clock','combo'),'열풍',.5,info['until'])
        elif kind=='gear':
            self.gear_buff(actor,info['name'])
        elif kind=='evade' and actor==VESPERA:
            self.give(self.p.back,30,actor,.053,10)
            for j in self.active(self.allies):
                if self.stats[j]['weaponType']==1060:
                    self.eff_buff(actor,j,'6.2',10,'vespera')
        elif kind=='effect' and info['name'] in ('붕괴','허공'):
            gem = info['name']
            b = self.rules['fc']['crystals'][gem]['bonus']
            v = (number(b['basePercent'])+number(b['perMemberPoints'])*info['count'])/100
            applied=[]
            ev.details['applied_targets']=applied
            for n in self.live:
                e = self.battle.enemies[n]
                if gem=='붕괴' and (not self.opt.stack_collapse or self.s.bungkoe_layers=='single'):
                    e.debuffs[:] = [replace(b,end=self.now,end_order=len(self.out.events)-1) if b.source==gem and b.end>self.now
                                    else b for b in e.debuffs]
                added=e.add(gem,'void' if gem=='허공' else 'def_down',v,self.now,info['until'],
                      len(self.out.events)-1,info['chain'],event=info.get('draw_crystal',()))
                if added:
                    applied.append(n)
                if added and gem=='허공' and self.s.void_policy=='higher':
                    for prev in self.fx.live.get((e.name,51),{}).values():
                        prev.end=min(prev.end,self.now)
        elif kind=='crystal_strike' or (kind=='crystal_hit' and not info.get('split_strikes')):
            self.rank(info)
        return ev

    def credit(self,i,path,n,amount):
        self.tally[i,path,self.names[n]] += amount
        self.enemy_hp[n] -= amount

    def rank(self,a):
        base,step,hits = RANK[a['gem']]
        atk = base+step*(self.s.rank+a['rank_bonus'])
        for index in ([a['rank_index']] if 'rank_index' in a else range(hits)):
            if index and self.s.crystal_gap and not self.stopped:
                self.at(self.now+number(self.s.crystal_gap)*index,2,self.rank_hit,a,index+1,atk,1)
            else:
                self.rank_hit(a,index+1,atk,1)
        if a['gem']=='열풍' and a['counted']:
            self.rank_hit(a,1,sum(self.atk(i) for i in a['counted']),1.25)

    def rank_hit(self,a,index,atk,coeff):
        for n in self.live:
            e = self.battle.enemies[n]
            defense = e.at(self.now).defense
            roll = self.crystal_rng.uniform(.95,1.05,a['gem'],self.enemy_key(n),index,coeff,*a.get('draw_crystal',())) if self.s.damage_roll else 1
            amount = crystal_damage(atk,defense,coeff,roll)
            self.credit(a['roster'][0],'crystal',n,amount)
            self.battle.hits.append(CrystalHit(self.now,e.name,a['chain'],a['gem'],
                'rank_damage' if coeff==1 else 'wind_extra',index,atk,defense,roll,amount,
                  a.get('hit_offsets',(D(0),)*6)[index-1]))

    def area(self,n):
        return tuple(sorted(self.live,key=lambda j:abs(j-n))[:self.opt.area_count])

    def highest_hp(self):
        return max(self.live,key=self.enemy_hp.__getitem__)

    def plan(self,i,ev):
        a = ev.details
        if not self.live:
            return (),()
        if ev.kind in ('normal','extra_hit'):
            if self.w[i].book:
                return (),()
            if a.get('enhanced'):
                if self.s.all_characters and i in (KAT,FORT,MAG,FAR):
                    return self.enhanced_plan(i,a)
                if i==VESPERA:
                    return (),()
                if i==ALBA:
                    return (.444,)*3,tuple(self.combat_rng.choice(self.live,i,'alba',*self.event_key(a.get('draw_index'),j),identity=self.enemy_key) for j in range(3))
                if i==BERISA:
                    return ((2.5 if self.s.video_max_abilities else 2.291)/3,)*3,(self.live[0],)
                if i==CHRISTY:
                    return (1.116,),self.area(0)
                if i==SCARLET:
                    return (1.033,),self.area(0)
                if i==AQUA:
                    return (2.791 if a.get('held',0)>=15 else 1.333,),(self.live[0],)
                if i==WENDY:
                    return (1.333,),(self.live[0],)
            if i==LUCITA and (a.get('enhanced') if self.dc3 else a.get('index',1)%3==0):
                return (.7,.7),(self.live[0],)
            return (1.116 if i in (DIANA,ASHLEY,CHIHIRO) else self.opt.ordinary,),(
                self.live[-1] if i==WISTERIA else self.live[0],)
        if i==MAG and self.s.all_characters:
            return (),()
        x = self.w[i].x
        attack = x['attack']
        if not attack:
            if self.s.db_coefficients and ev.kind in ('self_skill','fc_attack'):
                return self.db_plan(i,ev)
            return (),()
        values = attack['values']
        fc = ev.kind=='fc_attack'
        if fc:
            for change in x['fcChanges']:
                gate = change['condition']
                if gate and not (a['qualified'] if gate[2] else
                                 self.kind(i)==gate[0] and a['held']>=gate[1]):
                    continue
                if not change.get('state'):
                    values = change['values']
        n = self.live[0]
        if i==ALBA and fc and a['held']>=10:
            n = min(self.live,key=self.enemy_hp.__getitem__)
            targets = self.area(n)
        else:
            text = self.w[i].action
            if '最も遠い' in text:
                n = self.live[-1]
            elif 'HP割合が高い' in text:
                n = max(self.live,key=lambda j:self.enemy_hp[j]/self.enemy_max[j])
            elif 'HPが最も高い' in text:
                n = self.highest_hp()
            targets = self.area(n)[:attack['targets']] if attack['targets']>1 else (n,)
            if '敵全体' in text and '範囲' not in text:
                targets = self.live[:attack['targets']]
        limit = model.OFF['skillTargetLimits'].get(str(i),{}).get('targets',len(targets))
        targets = targets[:limit]
        a['center'] = self.names[n]
        divisor = 100*(len(targets) if attack['split'] else 1)
        return tuple(v/divisor for v in values),targets

    def schedule_heals(self,i,ev):
        # Ariel's primary skills inherit the launch roster. Her enhanced normal
        # and the other dedicated recoveries stay on their established paths.
        if i==ARIEL and (not self.s.heal_handover or ev.kind not in ('self_skill','fc_attack')):
            return
        if i in (MIL,STEMIA,1300023) or not chardb.chars()[i]['heal_targets']:
            return
        a = ev.details
        fc = ev.kind=='fc_attack'
        special = ev.kind in ('normal','extra_hit')
        if special and (not a.get('enhanced') or i==WENDY):
            return
        if i==FLARE and a.get('gem')!='회복':
            return
        kind = 'special' if special else '30' if fc else '20'
        x = self.w[i].x
        level = x['basis']['skillLevel']
        if special:
            # Recovery-changing patterns in this DB belong to the first ability.
            level = 10 if self.s.video_max_abilities else x['abilityLevels'][0]['level']
        def decision(cond):
            return crest_condition(cond,self.kind(i),a.get('held',self.m[i].held),
                                   a.get('qualified') if fc else None)
        for row in chardb.heal_plan(i,kind,level,decision):
            delay = row[0]+(chain_start(i) if fc else D(0))
            if self.stopped:
                # Clock.at adds anim_now for animated callbacks; FC cast starts
                # at this member's slot offset, not the last flushed hit.
                delay += a['animation_offset']-self.anim_now
            parent = (i,ev.kind,a.get('draw_index'))
            if self.s.heal_handover and 'launch' in row[2]:
                at = D(str(row[2]['launch']['root_start']))
                self.at(self.now+delay-row[0]+at,3,self.heal_launch,i,row,parent)
            else:
                self.at(self.now+delay,3,self.heal_land,i,row,None,parent)
            if special:
                a['db_recovery'] = True

    def heal_launch(self,i,row,parent=()):
        t,owner,target,*_ = row
        search = target['launch']
        ids = self.heal_targets(i,search)
        snapshot = tuple(ids[:search['effective_count'] or None])
        self.emit('heal_launch',i,owner=owner,check=search['owner'],targets=snapshot)
        # Each queued callback owns the snapshot of this cast and branch.
        self.at(self.now+t-D(str(search['root_start'])),3,self.heal_land,i,row,snapshot,parent)

    def heal_targets(self,i,target):
        ids = self.active(self.p.ids if target['assist_ok'] else self.field)
        if not target['self_ok']:
            ids = [j for j in ids if j!=i]
        if i==FLARE:
            ids = [j for j in ids if self.w[j].x['element'] in ('光','闇','無')]
        rule = target.get('center') or target['target_rule']
        if rule=='self':
            ids = self.active([i])
        elif rule=='lowest-HP-ratio':
            ids.sort(key=self.hp.get)
        elif rule=='lowest-HP':
            ids.sort(key=lambda j:self.hp[j]*self.stats[j]['hp'])
        elif rule=='highest-ATK':
            ids.sort(key=self.atk,reverse=True)
        else:
            check(rule=='any','회복 대상 규칙')
        return ids

    def heal_land(self,i,row,snapshot=None,parent=()):
        _,owner,target,typ,src,coef,cap,fixed = row
        if snapshot is not None and not snapshot:
            return
        if target.get('center'):
            # Recheck the landing area around the original centre's row. Never
            # move it to another lane just because HP ranks changed in flight.
            ids = self.active(self.field) if snapshot is not None else self.heal_targets(i,target)
            if ids and not self.opt.area_back:
                center = snapshot[0] if snapshot is not None else ids[0]
                lane = self.p.front if center in self.p.front else self.p.back
                ids = [j for j in ids if j in lane]
        else:
            ids = self.active(snapshot) if snapshot is not None else self.heal_targets(i,target)
        count = target['effective_count']
        # Clip recovery has no Healer normal-start deficit check. Full HP may
        # still generate a receipt, including on a single inherited target.
        amount = number(self.opt.heal)*coef if i==ARIEL else None
        with self.drawing(*parent):
            self.healing(i,ids[:count or None],amount,area=count!=1,heal_type=typ,source=src,
                         coefficient=coef,cap=cap,fixed=fixed,owner=owner)

    def hits_for(self,i,ev):
        self.schedule_hits(i,ev)
        if ev.details.get('flare_buff_clip'):
            self.at_skill_clip(ev,'.9167',self.timed_skill_buff,i,ev)

    def schedule_hits(self,i,ev):
        a = ev.details
        if self.s.paired_draws and not self.separate:
            # Assign before scheduling. A missed or interleaved hit cannot shift
            # the next cast's damage or equipment rolls.
            key = i,ev.kind
            a['draw_index'] = self.action_index[key]
            self.action_index[key] += 1
        if self.s.db_heals:
            self.schedule_heals(i,ev)
        if i==STEMIA and ev.kind in ('self_skill','fc_attack') and self.stemia_landing:
            # s35 B03: no target at popup; search at the fire clip, re-search at landing.
            values,targets = self.plan(i,ev)
            a['targets'],a['coefficients'] = (),values
            fire,delay = self.stemia_fire_at(ev.kind)
            self.at(self.now+fire+delay,3,self.stemia_fire,i,ev,values)
            return
        if i==STEMIA and ev.kind in ('self_skill','fc_attack'):
            candidates = self.stemia_candidates()
            if candidates:
                self.stemia_cast = a['target'] = self.top(candidates)
            else:
                self.emit('heal_skip',i,action=ev.kind)
        if i==ALBA and ev.kind=='fc_attack' and a['passion_total']>=25:
            self.give(a['roster'],10,'alba25',.156,15)
        if i==CHIHIRO and ev.kind in ('self_skill','fc_attack'):
            self.stack[i] = min(10,self.stack[i]+1)
            self.give([i],41,'chihiro',.02*self.stack[i])
            if ev.kind=='fc_attack':
                self.give([i],10,'chain',.312,15)
                self.give(self.allies,10,'chihiro',.075,15)
        values,targets = self.plan(i,ev)
        if self.dynamic:
            a['generations'] = self.generations.copy()
        a['targets'] = tuple(self.names[n] for n in targets)
        a['coefficients'] = values
        if self.s.all_characters and i in SPECIAL:
            self.schedule_character(i,ev,targets)
        if values and not self.s.legacy_s16:
            path = {'normal':'normal','fc_attack':'fc'}.get(ev.kind,'self')
            if self.separate and ev.kind=='extra_hit':
                path = ev.kind
            with self.drawing(i,ev.kind,a.get('draw_index')):
                a['crit'],a['critical'] = self.roll(i,path)
            if a['critical'] and self.crit_check_gear(i):
                # s36 E107: 暁光の杖 fires on the crit judgement, even if the first hit misses or lands late
                self.gear_buff(i,self.gear[i])
        clips=a.get('clips')
        if clips and (i,ev.kind) not in self.hits:
            if len(clips)==len(values):
                for n,t in enumerate(clips):
                    self.at(self.now+t,3,self.hit,i,ev,n,targets,values[n:n+1])
            else:
                self.at(self.now+clips[0],3,self.hit,i,ev,0,targets,values)
            return
        # Resolve instant ordinary healing before another healer selects a target.
        if (self.w[i].book and ev.kind in ('normal','extra_hit') and not self.s.hit_delay
                and (i,ev.kind) not in self.hits):
            return self.hit(i,ev,0,targets,values)
        if (self.clip_mode and ev.kind in ('self_skill','fc_attack') and (i,ev.kind) not in self.hits
                and not self.s.hit_delay):
            offsets = a.get('db_offsets') or self.clip_offsets(i,ev.kind)
            known = a.get('db_offsets') or self.clip_known.get((i,ev.kind),offsets)
            if offsets:
                a['clip_offsets'] = offsets
                if i==FLARE and self.timing16_enabled(i) and self.s.projectile_hits=='launch':
                    a['flare_buff_clip'] = True
                if values and len(offsets)==len(values):
                    if i in (SCARLET,HALEY) and self.timing16_enabled(i):
                        # HitBuff inherits the last HitCheck, after Spatial resolves its targets.
                        prep = chain_start(i) if ev.kind=='fc_attack' else D(0)
                        buff_time = D('3.2167') if i==SCARLET else D('3.3833')
                        if offsets[-1]==prep+buff_time:
                            a['last_hit_buff_epoch'] = self.epoch[i]
                    for n,t in enumerate(offsets):
                        self.at(self.now+t,3,self.hit,i,ev,n,targets,values[n:n+1])
                elif values and known and len(known)==len(values):
                    # s36 (re-review §1): body/projectile coefficients go to their own clips; the
                    # summon/mirror candidates (실행 미확인) carry no coefficient here.
                    chardb.note((i,ev.kind,'unmapped'),'소환 후보 타격은 계수와 연결하지 않음 · 본체 클립만 사용')
                    a['clip_offsets'] = known
                    for n,t in enumerate(known):
                        self.at(self.now+t,3,self.hit,i,ev,n,targets,values[n:n+1])
                else:
                    if values and self.s.hit_mapping=='s36':
                        chardb.note((i,ev.kind,'count'),f'계수 {len(values)}개 · 클립 {len(offsets)}개 불일치 · 첫 클립에 일괄')
                    self.at(self.now+offsets[0],3,self.hit,i,ev,0,targets,values)
                return
        offsets = self.hits.get((i,ev.kind))
        if offsets:
            check(len(offsets)==len(values) and list(offsets)==sorted(offsets),'타격별 지연 개수와 순서')
            for n,t in enumerate(offsets):
                self.at(self.now+t,3,self.hit,i,ev,n,targets,values[n:n+1])
        else:
            self.at(self.now+number(self.s.hit_delay),3,self.hit,i,ev,0,targets,values)

    def clip_offsets(self,i,kind):
        """s34: seconds from the action/chain event to its first effect, from char_db clips.

        Root damage times (에셋 확인) if any; else root heal/buff times. Projectile damage needs
        the flight distance (미확인): projectile_hits='now' keeps the previous 0 s, 'launch' uses
        fire time + child offset without flight. A chain adds its ForceChainSkillStart (25)."""
        key = (i,kind)
        if key not in self.clip_cache and self.s.projectile_hits!='popup_all' and self.s.hit_mapping=='s36':
            # s36 (re-review §1): Speed-type keeps the known fire + delay + child offset (flight 0,
            # a lower bound) by default; hits keep multiplicity, exclusive sibling branches count
            # once; summon candidates stay at the popup and are listed separately.
            k = '20' if kind=='self_skill' else '30'
            rows = chardb.schedule(i,k,rule=self.s.branch_rule)
            times,known = [],[]
            for t,cls in rows:
                if cls in ('root','time'):
                    times.append(t); known.append(t)
                elif cls=='speed':
                    launch = self.s.projectile_hits=='launch'
                    chardb.note((i,k,'speed'),'Speed형 비행 시간 미확인 · '+
                                ('발사+지연+하위 오프셋까지 반영, 비행만 0초(하한)' if launch else '팝업 즉시(비교용)'))
                    times.append(t if launch else D(0)); known.append(t if launch else D(0))
                else:
                    chardb.note((i,k,cls),'소환체 실행 시각 미확인 · 팝업 즉시, 계수 연결 제외' if cls=='summon'
                                else '부모 연결 미확인 · 팝업 즉시, 계수 연결 제외')
                    times.append(D(0))
            if not rows:
                times,secondary = chardb.effect_times(i,k)
                times = list(times)
                if secondary and not times:
                    chardb.note((i,k,'effect'),'발사체 효과 · 0초 유지')
                known = list(times)
            times,known = sorted(times),sorted(known)
            if kind=='fc_attack':
                prep = chain_start(i)
                times = [t+prep for t in times] or ([prep] if rows else [])
                known = [t+prep for t in known]
            elif times and not any(times):
                times = []  # self skill with every hit at the popup: same as no clip offsets
            self.clip_known[key] = tuple(known)
            self.clip_cache[key] = tuple(times)
        if key not in self.clip_cache and self.s.projectile_hits!='popup_all':
            # s35 (review §1.1): per event. Root and Time-type keep DB times; Speed-type flight
            # distance is 미확인 ('now' 0 s / 'launch' fire + delay + child offset); summon 0 s.
            k = '20' if kind=='self_skill' else '30'
            rows = sorted(set(chardb.schedule(i,k,exclusive=False)))
            times = []
            for t,cls in rows:
                if cls in ('root','time'):
                    times.append(t)
                elif cls=='speed':
                    chardb.note((i,k,'speed'),'Speed형 비행 거리 미확인 · 비행 부분 '+
                                ('제외(발사+지연)' if self.s.projectile_hits=='launch' else '0초(팝업)'))
                    times.append(t if self.s.projectile_hits=='launch' else D(0))
                else:
                    chardb.note((i,k,cls),'소환체 실행 시각 미확인 · 0초(팝업)' if cls=='summon'
                                else '부모 연결 미확인 · 0초(팝업)')
                    times.append(D(0))
            if not rows:
                times,secondary = chardb.effect_times(i,k)
                if secondary and not times:
                    chardb.note((i,k,'effect'),'발사체 효과 · 0초 유지')
            times = tuple(sorted(times))
            if times and not any(times):
                times = ()  # every hit at the popup: same as no clip offsets
            if times and kind=='fc_attack':
                times = tuple(t+chain_start(i) for t in times)
            self.clip_cache[key] = times
        if key not in self.clip_cache:
            k = '20' if kind=='self_skill' else '30'
            times,projectile = chardb.hits(i,k)
            if projectile:
                times = chardb.launch_hits(i,k) if self.s.projectile_hits=='launch' else ()
                if not times:
                    chardb.note((i,k,'projectile'),'발사체 비행 거리 미확인 · 0초 유지')
            elif not times:
                times,secondary = chardb.effect_times(i,k)
                if secondary and not times:
                    chardb.note((i,k,'effect'),'발사체 효과 · 0초 유지')
            if times and kind=='fc_attack':
                times = tuple(t+chain_start(i) for t in times)
            self.clip_cache[key] = times
        return self.clip_cache[key]

    def skill(self,i,fc,held,qualified,*,event=None):
        super().skill(i,fc,held,qualified,event=event)
        self.stemia_cast = None

    def chain_clock_buff(self,i):
        k,v,d = (30,.148,15) if i==DIANA else ('combo',.20,14.8)
        self.fx.put(self.now,i,('clock',k),i,v,min(self.end,self.now+number(d)))

    def chain_rate(self,i):
        super().chain_rate(i)
        if self.timing16_enabled(i):
            self.chain_clock_buff(i)

    def roll(self,i,path):
        # Action and periodic scopes start with (actor, kind, local ordinal).
        index = self.draw_event[2] if len(self.draw_event)>=3 and self.draw_event[0]==i else None
        p = self.trials.chance(i,'crit')
        if not self.s.procs or self.crit_rng[i].random(path,index=index)>=p:
            return 1,False
        bonus = self.fx.get(self.now,i,32)-self.fx.get(self.now,i,33)
        if i==FORT and self.s.all_characters:
            bonus += self.fullness*effects()[20377]['_effectValuePermille']/1000
        once = self.fx.get(self.now,i,'once')
        if once:
            for buff in self.fx.live[i,'once'].values():
                if buff.end>self.now:
                    buff.end = self.now
        self.emit('crit',i,rate=p,action=path,spent=once)
        return self.stats[i]['critDamage']+bonus+once,True

    def deal(self,i,path,targets,values,crit,origin,scale=1,*,action=None,servant_attack=None):
        atk = self.atk(i) if servant_attack is None else servant_attack
        # Both standard and growth27 cannon shots reach here, including
        # shots with no target. The enemy is a key dimension, not the clock.
        shot = self.ordinal(i,'cannon') if origin=='cannon' and self.s.indexed_rounds else None
        for n in targets:
            e = self.battle.enemies[n]
            st = e.at(self.now)
            conditional = 0
            burning = self.fx.get(self.now,e.name,'burn')
            if burning and i==BERISA and self.m[i].held>=10:
                conditional += .10 if self.s.video_max_abilities else .062
            if burning and i==WISTERIA:
                conditional += .093
            if i==HALEY and (st.active or burning or self.fx.get(self.now,e.name,51) or self.fx.get(self.now,e.name,'dot')):
                conditional += .093
            if servant_attack is None:
                k = self.fx.bucket(self.now,i,e.name,path,float(st.void),conditional)
            else:
                k = self.fx.bucket(self.now,'plant',e.name,'normal',float(st.void))
            weak = bool(self.s.weak and self.s.weak[n])
            # UnitDamageCalculator.WeaknessElementAdvantageModifier: 1100 + status (permille).
            advantage = self.fx.get(self.now,i,202) if weak and KAT in self.m and servant_attack is None else 0
            resist = self.s.resist[n] if self.s.resist else 0
            roll_key = action
            if path=='extra':
                roll_key = (origin,self.draw_event) if self.separate else origin
            hits = tuple(damage(atk,st.defense,v*scale,crit,weak,k,self.opt.content*
                                (self.roll_rng.uniform(.95,1.05,i,path,self.enemy_key(n),roll_key,index=shot) if self.opt.hit_roll or (self.s.damage_roll and not self.s.legacy_s16) else 1),resist,weak_bonus=advantage)
                         for v in values)
            self.credit(i,path,n,sum(hits))
            self.emit('damage',i,path=path,enemy=e.name,hits=hits,attack=atk,defense=st.defense,
                      crit=crit,bucket=k,origin=origin,coefficients=values,scale=scale)
            if servant_attack is None and self.s.procs and path in ('normal','self','fc') and self.gear.get(i) in DAMAGE_WEAPONS:
                for part,hit in enumerate(hits):
                    if hit>=0:
                        self.weapon_draw(i,n,self.gear[i],path,action,part)

    def weapon_draw(self,i,n,name,path,action,part=0):
        # GiveDamage._probabilityPerMille, not MEnchantmentAbilities.base_power.
        key = (i,'weapon',path,action,self.enemy_key(n))
        if self.separate and part:
            key += (part,)
        # Resolve the parent even for repeated notifications before checking success.
        parent = key + (self.ordinal(*key),) if self.separate else ()
        draw = self.weapon_rng.randrange(1000,*key)
        self.emit('weapon_draw',i,gear=name,enemy=self.names[n],draw=draw,success=draw<300)
        if draw<300:
            delay,ratio,target,count = chardb.append_hit(name)
            self.at(self.now+delay,3,self.weapon_land,i,name,float(ratio),target,count,parent)

    def weapon_land(self,i,name,ratio,target,count,parent=()):
        if not self.live:
            return
        if target==20002:
            ids = self.area(self.live[0])[:count]
        elif target==10004:
            ids = self.weapon_rng.sample(self.live,min(count,len(self.live)),i,'weapon_target',*parent,identity=self.enemy_key)
        else:
            check(target==10005,'알 수 없는 추격 대상')
            ids = [self.highest_hp()]
        with self.drawing(*parent):
            self.deal(i,'extra',ids,(ratio*float(self.opt.pursuit),),1,name)

    def on_crit(self,i):
        if self.s.all_characters and i==FORT:
            self.stack[20376] += 1
            if self.stack[20376]%3==0:
                self.add_fullness(1,'crit')
        self.trials.trigger(i,'crit')
        if (i,'next') in self.trials.bind:
            self.trials.pending.add(i)
        if i==ELEKTRA:
            self.stack[i] = min(8,self.stack[i]+1)
            self.give([i],10,'elektra',.05*self.stack[i])
        gear = self.gear.get(i)
        if gear and GEAR[gear]['trigger']=='crit':
            if GEAR[gear]['kind']=='추격 공격':
                if self.reviewed_gear(gear,'timeline')=='per_notification':
                    return  # §17 E40·E113: one append-skill per critical damage notification, see hit()
                ids = self.combat_rng.sample(self.live,min(2,len(self.live)),i,'pursuit',*self.event_key(gear),identity=self.enemy_key) if gear=='深蝕の杖' else self.area(0)
                self.deal(i,'extra',ids,(self.opt.pursuit,),1,gear)
            elif not self.crit_check_gear(i):
                self.gear_buff(i,gear)

    def crit_check_gear(self,i):
        gear = self.gear.get(i)
        return (self.s.crit_check_gear and gear is not None and GEAR[gear]['trigger']=='crit'
                and self.reviewed_gear(gear,'event')=='critical_check_success')

    def pursuit_on_notification(self,i):
        """§17: 深蝕の剣 explosion 33% centred on the nearest enemy; 深蝕の杖 2 random (ratio 미확인)."""
        gear = self.gear.get(i)
        if not (gear and GEAR[gear]['trigger']=='crit' and GEAR[gear]['kind']=='추격 공격'
                and self.reviewed_gear(gear,'timeline')=='per_notification') or not self.live:
            return
        hit = chardb.gear_hit(gear) if self.s.gear_hit_delay else None
        # s41 also sampled an unused target before the delayed landing.
        if hit is None or not self.separate:
            ids = self.pursuit_targets(i,gear)
        if hit is not None:
            # s35 (review §1.2): the append-skill damage clip (深蝕の剣 +0.383333 s 33%,
            # 深蝕の杖 +0.439054 s 100%); targets are chosen when it lands.
            offset,ratio = hit
            self.at(self.now+offset,3,self.gear_explode,i,gear,float(ratio),self.draw_event)
            return
        ratio = self.reviewed_gear(gear,'damage_ratio')
        if ratio is None:
            chardb.note(('equipment',gear,'damage_ratio'),'추격 계수 미확인 · 기존 pursuit 유지')
            ratio = 1
        self.deal(i,'extra',ids,(float(ratio)*float(self.opt.pursuit),),1,gear)

    def pursuit_targets(self,i,gear):
        if self.reviewed_gear(gear,'center')=='nearest_enemy':
            return self.area(self.live[0])
        return self.combat_rng.sample(self.live,min(2,len(self.live)),i,'pursuit',
                                      *self.event_key(gear),identity=self.enemy_key)

    def gear_explode(self,i,gear,ratio,parent=()):
        with self.drawing(*parent):
            if not self.live:
                return
            ids = self.pursuit_targets(i,gear)
            self.deal(i,'extra',ids,(ratio*float(self.opt.pursuit),),1,gear)


    def db_plan(self,i,ev):
        """s38 (s37 re-review §1): template without an attack row → char_db clip coefficients.

        Branch conditions on crest spend/stack are decided from the crests held at the event; other
        conditions default to met. For 1000002, roster and attack already checked and spent fullness.
        s39: coefficients are % in the DB → divided by 100 once (re-review s38 §1①). Targets follow
        the DB hit-check table (chardb.hit_rule): 0 = every enemy in range, k = at most k. Undecided
        rows fall back to the skill text; an FC without its own target phrase inherits the action's
        range (re-review s38 §1②)."""
        a = ev.details
        evaluate = lambda cond: crest_condition(cond,self.kind(i),a.get('held',self.m[i].held),
                                                a.get('qualified') if ev.kind=='fc_attack' else None)
        k = '20' if ev.kind=='self_skill' else '30'
        level = (self.w[i].x.get('basis') or {}).get('skillLevel') or 1
        rows = chardb.damage_plan(i,k,level,evaluate)
        if not rows:
            return (),()  # support units: no coefficient anywhere (s38 guard lists the rest)
        chardb.note((i,k,'db_coefficients'),'템플릿 공격 행 없음 · DB 클립 계수(에셋 확인) 사용','실제 대체')
        n = self.live[0]
        if self.s.db_targets:
            rule = 1 if i in (CHI,KAT) else chardb.hit_rule(i,k)
            if rule is None:
                desc = self.w[i].x['descriptions']
                text = (desc.get('force_chain') or [''])[0] if k=='30' else ''
                if '敵' not in text:  # FC text changes only the multiplier: the action's range applies
                    text = (desc.get('action') or [''])[0]
                chardb.note((i,k,'hit_rule'),'DB 대상 규칙 미결 · 스킬 문구로 대상 결정','실제 대체')
                targets = self.area(n) if '範囲' in text else (n,)
            else:
                targets = self.area(n) if rule==0 else self.area(n)[:rule]
        else:
            text = (self.w[i].x['descriptions'].get('action' if k=='20' else 'force_chain') or [''])[0]
            targets = self.area(n) if '範囲' in text else (n,)
        if i==CHI:
            targets = (self.highest_hp(),)
        if i in (CHI,KAT):
            a['center'] = self.names[targets[0]]
        limit = model.OFF['skillTargetLimits'].get(str(i),{}).get('targets',len(targets))
        targets = targets[:limit]
        launch = self.s.projectile_hits=='launch'
        times = [t if cls in ('root','time') or (cls=='speed' and launch) else D(0) for t,cls,_ in rows]
        if ev.kind=='fc_attack':
            times = [t+chain_start(i) for t in times]
        a['db_offsets'] = tuple(times)
        scale = 100 if self.s.db_percent else 1
        return tuple(float(v)/scale for _,_,v in rows),targets

    def stemia_fire_at(self,kind):
        k = '20' if kind=='self_skill' else '30'
        fires = chardb.fire_times(STEMIA,k)
        if not fires:
            chardb.note((STEMIA,k,'fire'),'발사 시각 없음 · 0초')
            return D(0),D(0)
        fire,mode,delay,_ = fires[0]
        if kind=='fc_attack':
            fire += chain_start(STEMIA)
        if mode=='Speed':
            chardb.note((STEMIA,k,'flight'),'Speed 10 비행 거리 미확인 · 착지=발사+stemia_flight')
        return fire,delay

    def stemia_fire(self,i,ev,values):
        """B03: the fire clip searches the highest-ATK live front/back ally."""
        a = ev.details
        candidates = self.stemia_candidates() if self.present(i) else []
        if not candidates:
            self.emit('heal_skip',i,action=ev.kind,stage='fire')
            return
        a['fire_target'] = max(candidates,key=self.atk)
        self.emit('stemia_fire',i,action=ev.kind,target=a['fire_target'])
        self.at(self.now+number(self.s.stemia_flight),3,self.stemia_land,i,ev,values)

    def stemia_land(self,i,ev,values):
        """B03: landing re-searches; recovery, charge and buffs go to the HitTargets."""
        a = ev.details
        candidates = self.stemia_candidates()
        if not candidates:
            self.emit('heal_skip',i,action=ev.kind,stage='landing')
            return
        j = a['target'] = max(candidates,key=self.atk)
        self.emit('stemia_land',i,action=ev.kind,target=j,changed=j!=a['fire_target'])
        fc = ev.kind=='fc_attack'
        self.percent(j,5,i,skill=True)
        if fc:
            self.eff_buff(i,j,10,20,'stemia')
        self.stemia_cast = j
        self.hit(i,ev,0,(),values)
        self.stemia_cast = None

    def hit(self,i,ev,n,targets,values):
        with self.drawing(i,ev.kind,ev.details.get('draw_index'),n):
            return self.resolve_hit(i,ev,n,targets,values)

    def resolve_hit(self,i,ev,n,targets,values):
        a = ev.details
        normal = ev.kind in ('normal','extra_hit')
        fc = ev.kind=='fc_attack'
        path = 'normal' if normal else 'fc' if fc else 'self'
        self.emit('hit',i,action=ev.kind,start=ev.t,chain=a.get('chain'),part=n+1,
                  parts=len(a['coefficients']),held=self.m[i].held)
        if self.dynamic and targets:
            alive = tuple(j for j in targets if self.generations.get(j)==a['generations'][j])
            if not alive:
                return
            if i!=ALBA or not normal or not a.get('enhanced'):
                targets = alive
        if values:
            action = a.get('draw_index')
            if self.separate and ev.kind=='extra_hit':
                action = ('extra_hit',action)
            if not n and self.s.legacy_s16:
                a['crit'],a['critical'] = self.roll(i,path)
            if i==ALBA and normal and a.get('enhanced'):
                for j,v in enumerate(values,n):
                    if self.dynamic and targets[j] not in alive:
                        continue
                    self.deal(i,path,[targets[j]],(v,),a['crit'],ev.t,action=(action,j))
            else:
                self.deal(i,path,targets,values,a['crit'],ev.t,action=(action,n))
            if not n and self.s.procs:
                if a['critical']:
                    self.on_crit(i)
                self.trials.trigger(i,'deal')
            if self.s.procs and a.get('critical'):
                # §17 E40·E113 (s34): every critical damage notification, not only the first hit.
                # Per hit event; per-target notification counting stays 미확인.
                n_notes = {'hit':1,'target':max(1,len(targets)),'coef':max(1,len(values))}[self.s.pursuit_count]
                for note in range(n_notes):
                    source = self.enemy_key(targets[note]) if self.s.pursuit_count=='target' and targets else note
                    with self.drawing(*self.draw_event,'pursuit',source):
                        self.pursuit_on_notification(i)
        if ('last_hit_buff_epoch' in a and n==len(a['coefficients'])-1
                and self.epoch[i]==a['last_hit_buff_epoch'] and self.present(i)):
            survivors = tuple(j for j in targets if j in self.live and
                              (not self.dynamic or self.generations.get(j)==a['generations'][j]))
            # Keep the resistance draw paired to the old first-hit application.
            with self.drawing(i,ev.kind,a.get('draw_index'),0):
                self.first_skill_buff(i,fc,a,survivors)
        if fc and i==AYAME and self.ayame_delayed(a) and n==3 and a['qualified'] and targets:
            # ctx1/2493: same start as the fourth damage clip. Damage first.
            self.weaken(i,targets[0],.217,15,a['chain'])
        if n:
            return
        if normal:
            if i==1300004 and self.s.heal_handover and a.get('enhanced'):
                return  # ctx2/3014–3017 replaces the heal
            if self.w[i].book and not a.get('db_recovery'):
                self.ordinary_heal(i,a.get('enhanced'))
            if i==VESPERA and a.get('enhanced'):
                self.give([j for j in self.allies if self.stats[j]['weaponType']==1060],10,i,.125,10)
                self.give(self.p.back,32,i,.093,10)
            if i==WENDY and a.get('after_crit'):
                self.healing(i,[i],.187,origin='ability',heal_type=1,coefficient=.187)
            if targets and i==WISTERIA and a.get('held',self.m[i].held)>=5 and self.s.procs and self.combat_rng.random(i,'burn',self.enemy_key(targets[0]),*self.event_key())<.5:
                self.give([self.names[targets[0]]],'burn',i,1,25.8)
            return
        self.after_skill(i,fc,a,targets)

    def ayame_delayed(self,a):
        return self.s.ayame_clip and len(a.get('clip_offsets',()))==4 and len(a['coefficients'])==4

    def timed_skill_buff(self,i,ev):
        a = ev.details
        with self.drawing(i,ev.kind,a.get('draw_index'),0):
            self.first_skill_buff(i,ev.kind=='fc_attack',a,())

    def first_skill_buff(self,i,fc,a,targets):
        ok = fc and a['qualified']
        if i==FLARE:
            self.give([j for j in self.field if self.kind(j)==IMPACT],10,i,.15 if ok else .1,20)
        if i in (SCARLET,BETTY):
            for n in targets:
                self.weaken(i,n,.075 if i==SCARLET else .086,15,a.get('chain',0))
        if i in (SHANNON,AYAME,GRADIA,HALEY) and fc:
            v,d,active = {SHANNON:(.15,17.6,a['held']>=5),AYAME:(.217,15,ok and not self.ayame_delayed(a)),
                          GRADIA:(.148,15,a['held']>=10),HALEY:(.178,15,ok)}[i]
            if active and targets:
                self.weaken(i,targets[0],v,d,a['chain'])
        if i==HALEY and targets:
            self.give([self.names[targets[0]]],'dot',i,.50,15)

    def after_skill(self,i,fc,a,targets):
        ok = fc and a['qualified']
        if 'last_hit_buff_epoch' not in a and not a.get('flare_buff_clip'):
            self.first_skill_buff(i,fc,a,targets)
        if i==1300023 and self.active(self.field):
            # 1300023000. Resolve the area around the lowest HP ally by row.
            j = min(self.active(self.field),key=self.hp.get)
            self.healing(i,self.p.front if j in self.p.front else self.p.back,.476,area=True,
                         heal_type=1,source=0,coefficient=.476)
        if i==ALBA:
            self.give([i],'once',i,.5)
        elif i==MIL or (i==ARIEL and not (self.s.db_heals and self.s.heal_handover)):
            coef = D('1.2') if i==MIL else D('1.19')
            self.healing(i,self.field,number(self.opt.heal)*coef,area=True,coefficient=coef)
        elif i==STEMIA and 'target' in a:
            j = a['target']
            # B01/B03: HitTargets recovery on a full-HP target is allowed (increase 0)
            self.healing(i,[j],number(self.opt.heal)*D('.5'),area=self.s.stemia_rule=='highest',coefficient=.5)
            self.give([j],10,i,.1,20)
            if fc and a['held']>=5:
                self.give([j],140,i,.2,20)
        elif i==WENDY and fc and not self.s.db_heals:
            self.healing(i,[i],.595,heal_type=1,coefficient=.595)
        elif i==VESPERA:
            if not self.s.db_heals:
                self.healing(i,[i],.178,heal_type=1,coefficient=.178)
            if ok:
                self.give(self.p.back+(i,),10,'vespera10',.178,15)
        elif i==GEMMA:
            self.give(self.allies,10,i,.086,15)
        elif i==PICO:
            self.give(self.p.back,140,i,.20,30)
        elif i==ASHLEY:
            ids = [j for j in self.allies if self.kind(j)==IMPACT]
            self.give(ids,10,i,.20,10 if fc else 5)
            if ok:
                self.give(ids,140,i,.50,5)
        elif i==BERISA and self.s.procs:
            for n in targets:
                if self.combat_rng.random(i,'burn',fc,self.enemy_key(n),*self.event_key())<.56:
                    self.give([self.names[n]],'burn',i,1,21.9 if fc and a['held']>=5 else 15)
        elif i==LUCITA:
            if self.now>=self.cannon_end:
                self.at(self.now+number(self.opt.cannon_interval),3,self.cannon)
            self.cannon_end = self.now+40

    def weaken(self,i,n,v,d,chain):
        e = self.battle.enemies[n]
        # D3: only add this new instance on success. D5 replacement belongs to Enemy.add.
        end=min(self.end,self.now+number(d))
        applied=e.add(i,'def_down',v,self.now,end,len(self.out.events),chain,event=self.event_key())
        self.emit('def_down_attempt',i,target=n,value=v,until=end,chain=chain,applied=bool(applied))

    def cannon(self):
        if self.now<self.cannon_end:
            self.deal(LUCITA,'extra',self.live[:1],(self.opt.cannon_power,),1,'cannon',.476+.125)
            self.at(self.now+number(self.opt.cannon_interval),3,self.cannon)

    def bolt(self,index=None):
        if index is None:
            index = self.ordinal(HALEY,'period')
        with self.drawing(HALEY,'period',index):
            self.period_hit()

    def period_hit(self):
        if self.live and self.present(HALEY):
            n = self.highest_hp()
            crit,success = self.roll(HALEY,'extra')
            self.deal(HALEY,'extra',[n],(1.333,),crit,'period')
            if success:
                self.on_crit(HALEY)
            if self.s.procs:
                self.trials.trigger(HALEY,'deal')
            self.give([self.names[n]],51,HALEY,.062,10)

    def finish(self):
        timeline = super().run()
        sums = Counter()
        for i in self.m:
            for path in PATHS:
                for enemy in self.names:
                    v = self.tally[i,path,enemy]
                    for k in ('total',path,enemy,f'{i}',f'{i}.{path}',f'{i}.{enemy}',
                              f'{i}.{enemy}.{path}',f'{enemy}.{path}'):
                        sums[k] += v
        sums['effective'] = sums['total']
        for path in PATHS:
            sums['share.'+path] = 100*sums[path]/max(1,sums['total'])
        return Result(timeline,self.battle,self.fx.history,dict(sums),self.protection())


CREST_BUFF = {'10000001':PASSION,'10000002':IMPACT}
CREST_STEM = {'Zeal':PASSION,'Impact':IMPACT}


def crest_condition(cond,kind,held,qualified):
    """s38/s39: decide a branch condition that depends on the unit's crest, else None (not modelled).

    BuffSpend/HasBuffStack(buff 10000001|10000002 xN): the crest kind must match; a spend in an FC
    follows the FC crest decision (qualified, reductions included), otherwise held >= N.
    Sibling pseudo conditions (…/ImpactSucceed vs …/ImpactFailed, no condition text): the FC
    decision when known."""
    import re
    if isinstance(cond,tuple):
        stem = cond[-1] if cond and cond[0]=='alt' else ''
        crest = next((v for s,v in CREST_STEM.items() if str(stem).endswith(s)),None)
        if crest is None or qualified is None:
            return None
        return kind==crest and bool(qualified)
    m = re.match(r'(BuffSpend|HasBuffStack)\(buff (\d+) x(\d+)\)',str(cond))
    if not m or m[2] not in CREST_BUFF:
        return None
    if kind!=CREST_BUFF[m[2]]:
        return False
    if m[1]=='BuffSpend' and qualified is not None:
        return bool(qualified)
    return held>=int(m[3])


# Maintained for future incomplete units and for callers checking eligibility.
RANK_EXCLUDED = {}


def rank_exclusions(p):
    """s38: {id: reason} for party members that keep the party out of automatic ranking."""
    return {i:RANK_EXCLUDED[i] for i in p.ids if i in RANK_EXCLUDED}


def swap_verdict(base,cand,gains):
    """s39 (s38 re-review §3): the pair rule with the rank exclusion applied.

    gains: [(m, se), …] per condition (percent, paired seeds). Switch only if the worst m > 0 and
    neither party holds an unmodelled unit; otherwise '유지', or '제외' with the reasons."""
    excluded = {**rank_exclusions(base),**rank_exclusions(cand)}
    worst = min(gains) if gains else None
    if excluded:
        return dict(verdict='제외',worst=worst,excluded=excluded)
    return dict(verdict='교체' if worst and worst[0]>0 else '유지',worst=worst,excluded={})


def win_rate_verdict(base,cand,paired):
    """One iterable of (base boss damage, candidate boss damage) per condition."""
    excluded = {**rank_exclusions(base),**rank_exclusions(cand)}
    if excluded:
        return dict(verdict='제외',excluded=excluded,conditions=[],worst=None)
    scores = []
    for pairs in paired:
        wins = equal = runs = 0
        for x,y in pairs:
            runs += 1
            wins += y>x
            equal += y==x  # equal integer damage is not a candidate win
        check(runs%2==1,'조건마다 양의 홀수 시드 필요')
        scores.append(dict(wins=wins,runs=runs,equal=equal,rate=wins/runs,won=2*wins>runs))
    check(scores,'비교 조건 필요')
    return dict(verdict='교체' if all(v['won'] for v in scores) else '유지',
                excluded={},conditions=scores,worst=min(v['rate'] for v in scores))


def s40_detection_conditions(mode):
    """Step 0. Keep the video summon schedules and the synthetic 90 s schedule."""
    from ledger_matrix import builder
    from wait_matrix import P
    check(mode in ('idle','manual'),'방치(idle) 또는 수동(manual) 필요')
    return [builder((2,v,P[0],u),speed=2,auto_period=1)[1:]
            for u in (('idle',) if mode=='idle' else ('tap','pair')) for v in ('v1','90s','v2')]


def s40_paired_verdict(base,cand,mode='idle',*,runs=201,seed=0):
    """Simulate both parties with the same odd number of seeds in each condition."""
    if rank_exclusions(base) or rank_exclusions(cand):
        return win_rate_verdict(base,cand,())
    check(type(runs) is int and runs>0 and runs%2==1,'양의 홀수 시드 필요')
    def pairs(s,o):
        for n in range(seed,seed+runs):
            yield (Fight(base,s,n,opt=o).finish().totals['boss'],
                   Fight(cand,s,n,opt=o).finish().totals['boss'])
    return win_rate_verdict(base,cand,(pairs(s,o) for s,o in s40_detection_conditions(mode)))


LENGTHS = (60,120,180)


def detection_conditions(mode,crystal,seconds=None):
    """One independent scenario per length. ORDER uses the synthetic summon schedule."""
    from ledger_matrix import builder
    from wait_matrix import P
    check(mode in ('idle','manual') and crystal in ('붕괴','허공'),'운용 또는 백 크리스탈')
    check(seconds is None or seconds in LENGTHS,'전투 시간은 60·120·180초')
    op = 'idle' if mode=='idle' else {'붕괴':'pair','허공':'tap'}[crystal]
    _,s,o = builder((2,'90s',P[0],op),speed=2,auto_period=1)
    return {t:(replace(s,seconds=t),o) for t in LENGTHS if seconds is None or seconds==t}


def length_verdict(base,cand,pairs):
    """Single-length comparison. For order alone the base is the role order."""
    pairs = list(pairs)
    result = win_rate_verdict(base,cand,[pairs])
    if result['excluded']:
        return result
    order_only = (base.back!=cand.back and set(base.back)==set(cand.back)
                  and base.front==cand.front and base.assist==cand.assist
                  and base.gems()==cand.gems())
    delta = sum(y-x for x,y in pairs)
    result.update(mean_delta=delta/len(pairs),order_only=order_only)
    if order_only and delta<=0:
        result['verdict'] = '유지'
    return result


def paired_verdict(base,cand,mode='idle',*,seconds=None,runs=201,seed=0):
    """Return {seconds: verdict} or just that verdict when seconds is supplied."""
    check(type(runs) is int and runs>0 and runs%2==1,'양의 홀수 시드 필요')
    base_cases = detection_conditions(mode,base.back_crystal,seconds)
    cand_cases = detection_conditions(mode,cand.back_crystal,seconds)
    out = {}
    for t,(s,o) in base_cases.items():
        u,v = cand_cases[t]
        if rank_exclusions(base) or rank_exclusions(cand):
            verdict = win_rate_verdict(base,cand,())
        else:
            pairs = ((Fight(base,s,n,opt=o).finish().totals['boss'],
                      Fight(cand,u,n,opt=v).finish().totals['boss']) for n in range(seed,seed+runs))
            verdict = length_verdict(base,cand,pairs)
        out[t] = dict(verdict,seconds=t,base_mode=s.mode,candidate_mode=u.mode)
    return out if seconds is None else out[seconds]


def recommend(base,candidates,conditions,*,runs=200,seed=0):
    """s39: automatic recommendation in this simulator. candidates: {name: party}; conditions:
    [(Scenario, Options), …]. Excluded parties are not simulated and never recommended."""
    from math import sqrt
    from statistics import fmean, stdev
    seeds = range(seed,seed+runs)
    def checked():
        for s,o in conditions:
            check(not s.db_effects,'S1 partial — not for ranking')
            yield s,o
    out = {}
    base_runs = None
    for name,cand in candidates.items():
        v = swap_verdict(base,cand,[])
        if v['excluded']:
            out[name] = v
            continue
        if base_runs is None:
            base_runs = [[Fight(base,s,n,opt=o).finish().totals['boss'] for n in seeds] for s,o in checked()]
        gains = []
        for (s,o),b in zip(conditions,base_runs):
            c = [Fight(cand,s,n,opt=o).finish().totals['boss'] for n in seeds]
            d = [y-x for x,y in zip(b,c)]
            gains.append((100*fmean(d)/fmean(b),100*stdev(d)/sqrt(len(d))/fmean(b) if len(d)>1 else 0.0))
        out[name] = swap_verdict(base,cand,gains)
    return out


def fight(p,s=Scenario(),*,seed=0,opt=Options()):
    return Fight(p,s,seed,opt).finish()


def evaluate4(p,s=Scenario(),*,runs=200,seed=0,seeds=None,opt=Options()):
    check(not s.db_effects,'S1 partial — not for ranking')
    check(type(runs)==int and runs>0 and type(seed)==int,'시행 수/시드')
    seeds = list(range(seed,seed+runs) if seeds is None else seeds)
    check(seeds and all(type(i)==int for i in seeds) and len(set(seeds))==len(seeds),'시드')
    columns = defaultdict(list)
    excluded = rank_exclusions(p)
    for n in seeds:
        result = fight(p,s,seed=n,opt=opt)
        for key,v in result.totals.items():
            columns[key].append(v)
    out = dict(seeds=seeds,summary={k:stats(v) for k,v in columns.items()},rankable=not excluded)
    if excluded:
        out['rank_excluded'] = excluded  # s39: consumers must not rank this party (see recommend)
    return out

