"""Stage 2. All game time, resources and condition checks use exact decimals/integers."""
import heapq
from asset_times import ACTION,action_start,chain_start,GEM_DURATION
from random import Random
from contextlib import contextmanager
from draws import Draws
import waves
import ordinary
from db_roster import CHI, KAT, FORT, MAG, FAR, NEW, template, effects
import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal as D
from itertools import count

from inputs import (EMPIRICAL_WAIT, AQUA, BERISA, BOW, CHIHIRO, DRESS, FLARE, GEAR, GEMMA, PICO,
                    Party, Scenario, check, equipment, gates, number)
from sources import data, model
from procs import Trials, DIANA

PASSION, IMPACT = '정열', '충격'
ARIEL, CHRISTY, VESPERA, STEMIA = 1300018, 1300037, 1300057, 1300058
MELISSA, ALBA, ASHLEY, SHANNON = 1300041, 1300063, 1300013, 1100012
LUCITA = 1300014
CAP = 10
CREST_CAP = model.CREST['stackCap']
ZERO = D(0)
MIL_ID = 1300024
TRIGGER_AFTER = D('0.001')  # s34: 'strictly after' marker, not a measured frame
import chardb

# video_read/ticks/RESULT_KO.md §3, non-transition popup-to-return medians.
ACTION_SECONDS = {
    1300024:6.2, ALBA:5, SHANNON:4.8, BERISA:6.05, 1300008:5.9, 1200005:3,
    DIANA:2.8, 1200019:3.85, 1300007:2.8, AQUA:4.2, 1300042:5.5, CHIHIRO:4,
    CHRISTY:5.2, 1300014:3.65,  # m_character_action_skills 1300037000, 1300014000
    FLARE:4.65, 1300020:5.3, 1300052:4.1, MELISSA:2.9, 1300006:2.7,
}


@dataclass(frozen=True)
class Event:
    t: D
    kind: str
    actor: int | str
    details: dict


@dataclass
class Member:
    normal: int = 0
    skills: int = 0
    fc: list = field(default_factory=list)
    consumption: list = field(default_factory=list)
    spent: D = ZERO
    wasted: D = ZERO
    gauge: D = ZERO
    held: int = 0


@dataclass
class Timeline:
    party: Party
    scenario: Scenario
    owners: dict
    members: dict
    seed: int = 0
    events: list = field(default_factory=list)
    mana: D = ZERO
    spent: D = ZERO
    wasted: D = ZERO

    detailed_debuffs: bool = False  # producer declares even a zero-attempt combat log

    def of(self, kind, actor=None):
        return [e for e in self.events if e.kind==kind and (actor is None or e.actor==actor)]


def value(pattern, text):
    m = re.search(pattern, text)
    return D(m[1]) if m else ZERO


def decide(held, base, reduced, protected):
    """A threshold is tested before any self grant. Protection saves the stack."""
    check(type(held) is int and 0 <= held <= CREST_CAP, "문장은 정수")
    need = base - int(reduced and base > 0)
    ok = need > 0 and held >= need
    return dict(held=held, base=base, need=need, qualified=ok, nullified=ok and protected,
                used=need if ok and not protected else 0)


# Master m_ability_details 1015701..10, 1018001..10, identical at each awakening tier.
CHARGE_AMOUNTS = {
    1300041: (.5,.6,.7,.8,1.1,1.2,1.3,1.6,1.7,2),
    1300052: (.75,.81,.87,.93,1.06,1.12,1.18,1.31,1.37,1.5),
}
PERIODIC_EFFECT = {1300041:20284, 1300052:20356}  # s34: char_db gauge.mana, Duration elapsed > duration
# s34: char_db effect IDs read at the template tier/level (fallback = previous constant).
EFFECT = dict(shannon=20190, berisa_fc=20392, ariel=20019, christy_other=20333, christy_back=20334,
              berisa_kill=20387, elektra_kill=20106, pico_kill=20003)


from ledger import Ledger, INTERVAL, CRYSTAL_TIMES


class Clock(Ledger):
    def __new__(cls,p=None,s=None,*args,**kwargs):
        if getattr(s,'db_effects',False):
            # Separate object prevents Python from entering ANY legacy initializer.
            from db_engine import construct
            return construct(cls,p,s,*args,**kwargs)
        return super().__new__(cls)

    trial_type = Trials
    clip_mode = False  # s34: char_db clip times are applied by combat.Fight only
    ANIMATED = ('stemia_fire','stemia_land','gear_explode')  # s35: routed to the FC-local clock
    anim_now = ZERO

    def __init__(self,p,s,seed=0):
        self.p, self.s, self.db = p,s,data()
        self.separate = s.paired_draws and s.event_draws
        self.draw_event = ()
        self.action_index = Counter()
        self.appearances = Counter()
        self.old_ordinary=s.legacy_s16 if s.legacy_ordinary is None else s.legacy_ordinary
        self.old_solo=s.legacy_s16 if s.legacy_solo is None else s.legacy_solo
        self.old_finish=s.legacy_s16 if s.legacy_finish is None else s.legacy_finish
        self.rules = self.db.rules
        self.out = Timeline(p,s,equipment(p,s),{i:Member() for i in p.ids})
        self.m = self.out.members
        self.w = {i:self.db.template(i) for i in p.ids}
        check(s.all_characters or not set(NEW).intersection(p.ids),'s41c에 없는 캐릭터')
        for i,level,stage in s.db_growth:
            if s.review42 and i not in self.w:
                continue  # The same validated growth table serves both sides of a swap.
            check(i in self.w,'DB 성장 대상')
            self.w[i] = template(i,level,stage)
        self.fullness = 0
        self.plant_until = ZERO
        self.katel_pending = False
        if s.video_max_abilities:
            from video_growth33 import ROWS, maximum
            for i in ROWS:
                if i in self.w:
                    self.w[i]=maximum(i)
        if s.recorded_slots:
            enabled={a['id'] for w in self.w.values() for a in w.x['abilityLevels'] if a['level']>0}
            check(set(s.recorded_slots)<=enabled,'영상 계정 해금 슬롯과 입력 불일치')
        self.field = p.front+p.back
        self.allies = p.ids if s.allies_include_assist else self.field
        self.end = number(s.seconds)
        self.now = ZERO
        self.q, self.seq = [], count()
        self.busy = Counter()
        self.dead = set()
        self.stopped = False
        self.waits = {}
        self.back_due = None
        self.wait_set = s.auto_wait or (EMPIRICAL_WAIT if s.resolved_auto=='empirical' else ())
        self.wait_rng = Random(f"auto-wait/{seed}")
        self.kill_rng = Draws(f"kill/{seed}",s.paired_draws)
        check(set(dict(s.motion))<=set(p.ids),'모션 대상')
        check(set(dict(s.weapon_motion))<=set(range(1010,1090,10)),'무기 모션')
        table = dict.fromkeys(range(1010,1090,10),s.cast_seconds)
        table.update(s.weapon_motion)
        measured = s.resolved_auto!='event' and (s.legacy_s16 or s.timing in ('measured','asset'))
        self.modern = s.charge_rules=='code'
        self.time_due = {}
        self.normal_due = {}
        self.growth_rng = Draws(f"mil-growth/{seed}",s.paired_draws)
        self.legacy_growth = s.mil_growth is not None
        self.growth = (ZERO,D('5.8'),D(7))[s.mil_growth] if self.legacy_growth else ZERO
        overrides = dict(s.motion)
        self.prep = {i:number(s.preparation) if measured and i in ACTION_SECONDS else ZERO for i in self.w}
        self.motion = {}
        for i,w in self.w.items():
            fallback = table[w.x['stats']['weaponType']]
            if s.timing=='asset':
                body=ACTION.get(i,ZERO)
                self.prep[i]=action_start(i) if s.include_action_start and i in ACTION else ZERO
            elif not s.legacy_s16 and i==BERISA:
                body=fallback
            else:
                body = ACTION_SECONDS.get(i,fallback) if measured else fallback
            self.motion[i] = number(overrides.get(i,body))+self.prep[i]
        # Measured assist popups can block a linked gem. Do not infer assist damage.
        self.motion_only = {i for i in p.assist if measured and not s.assist_skills and
                            i in ACTION_SECONDS and i in p.front_fc+p.back_fc+p.assist_fc}
        self.ticking = s.resolved_auto=='tick' and s.mode=='idle'
        self.video_offset = ZERO
        self.period = number(s.auto_period)*s.speed
        self.next_tick = (number(s.auto_phase)*s.speed if s.auto_phase is not None else
                          self.period*Random(f"tick/{seed}").randrange(1000000)/1000000)
        self.ready = Counter()
        self.buff = {}
        self.protected = set()
        self.blue, self.discount, self.red = s.initial_blue,0,0
        self.trance = self.heals = self.front_due = self.serial = 0
        self.second = False
        self.chain_end = ZERO
        self.rotation = Counter()
        self.stella = ZERO
        self.hits = {}
        self.rows = {}
        self.passive = {}
        self.intervals = {}
        self.validate()
        self.dc3=s.timing=='asset' and s.ordinary_profile!='s27' and not self.old_ordinary
        self.pattern_index=Counter()
        self.special_assists=set(p.assist).intersection(ordinary.ASSIST) if self.dc3 else set()
        self.init_timers()
        for i,w in self.w.items():
            self.rows[i] = {a['row']:a for k in ('self','ally') for a in w.x['crestSupply'][k]
                            if a['active'] and not a['uncertain']}
            passive = value(r'自身のスキルチャージ効率が【([\d.]+)%】上昇', w.abilities)
            if s.all_characters and i==FAR:
                passive = ZERO  # 20435 is conditional on ten passion
            if i in NEW:
                tier = w.x['abilityLevels'][1]['tier']
                passive = D(effects()[(20319,tier),120]['value'])/10 if tier else ZERO
            # s34: 10066 (heal proc) and 10067 (efficiency) are separate; only the old fixed
            # mil_growth table still mixes them (DIFF_VS_SIM 14행).
            mixed = self.growth if self.legacy_growth and i==1300024 and not s.video_max_abilities else 0
            self.passive[i] = (passive+mixed)/100
            interval = model.TIME['normalSeconds'][str(w.x['stats']['weaponType'])]
            if not self.old_ordinary:
                weapon=w.x['stats']['weaponType']
                interval=(ordinary.interval(i,weapon) if self.dc3 else INTERVAL.get(weapon))
                if self.dc3 and s.ordinary_profile=='character' and interval:
                    interval=ordinary.CHARACTER.get(i,interval)
                if i in self.field and interval:
                    self.intervals[i]=number(interval)
                    if self.dc3 and i not in dict(s.normal_motion) and (i,False) in ordinary.MOTION:
                        self.swing[i]=ordinary.MOTION[i,False].duration
                    elif measured and i not in dict(s.normal_motion):
                        self.swing[i]={1040:D('.63'),1050:D('.82')}.get(w.x['stats']['weaponType'],ZERO)
            elif i in self.field and interval:
                self.intervals[i] = number(interval)*(1+number(w.delay))
        if not self.legacy_growth and 1300024 in self.w:
            # s34 §15·18: 10066 → 20229 at the unlocked awakening tier (58/70‰), none at tier 0.
            self.growth = self.ability_value(1300024,20229,ZERO,locked=ZERO)
        if s.video_max_abilities:
            # Efficiency already read from 1006730 above; only set the 1006630 heal proc here.
            if self.legacy_growth:
                self.growth=D(7)
            if BERISA in self.w:
                self.trance=3
        self.intervals.update({i:number(x) for i,x in s.intervals})
        if not self.old_ordinary:
            for i in self.field:
                if i not in self.intervals:
                    self.emit('missing_interval',i,weapon=self.w[i].x['stats']['weaponType'])
        self.out.seed = seed
        self.trials = self.trial_type(self,seed)
        waves.schedule(self)
        self.setup()
        self.trials.setup()

    def validate(self):
        s = self.s
        for group in (s.intervals,s.efficiency,s.initial_crests):
            check(len(dict(group))==len(group), "중복 멤버 설정")
            for i,x in group:
                check(i in self.m and number(x)>=0, "멤버 설정")
        for i,x in s.intervals:
            check(i in self.field and x>0, "평타 주기")
        for i,n in s.initial_crests:
            check(type(n) is int and n<=CREST_CAP, "초기 문장")
        for i,a,b in s.absences+s.fallen:
            check(i in self.m and 0<=number(a)<number(b), "이탈 구간")
        for t,i,x in s.damage:
            check(i in self.m and number(t)>=0 and number(x)>=0, "피격")
        for i,k,offsets in s.hit_offsets:
            check(i in self.m and k in ('normal','self_skill','fc_attack') and
                  (i,k) not in self.hits and isinstance(offsets,(tuple,list)) and offsets and
                  all(number(d)>=0 for d in offsets), "명중 시각")
            self.hits[i,k] = tuple(map(number,offsets))
        check(all(i in self.m for i in s.highest), "공격력 우선순위")
        check(not s.initial_blue or AQUA in self.m, "블루스타 소유자")

    def event_key(self,*parts):
        # Empty suffix preserves every s41 key (and the older sequential streams).
        return self.draw_event + parts if self.separate else ()

    @contextmanager
    def drawing(self,*event):
        # A synchronous effect can itself cause grants and further procs.
        # Queued callbacks explicitly carry their own immutable parent key.
        previous = self.draw_event
        self.draw_event = event if self.separate else ()
        try:
            yield
        finally:
            self.draw_event = previous

    def ordinal(self,*key):
        n = self.action_index[key]
        self.action_index[key] += 1
        return n

    def scheduled_effect(self,key,fn,*args):
        # Allocate before availability, eligibility and target checks. Repeated
        # timer ticks and explicit inputs count independently for each source.
        if not self.s.indexed_rounds:
            return fn(*args)
        with self.drawing(*key,self.ordinal(*key)):
            return fn(*args)

    def enemy_key(self,n):
        # Slot-local appearances, independent of all other spawns and deaths.
        count = self.appearances[n]
        return (n,count) if self.separate and count>1 else n

    def emit(self,kind,actor,**info):
        if self.separate and kind in ('normal','extra_hit','self_skill','fc_attack'):
            info['draw_index'] = self.ordinal(actor,kind)
        ev = Event(self.now,kind,actor,info)
        self.out.events.append(ev)
        return ev

    def at(self,t,priority,fn,*args):
        t = number(t)
        if self.stopped and fn==self.hit:
            i,ev = args[:2]
            offset = ev.details['animation_offset']+t-self.now
            if (self.s.berisa_late and i==BERISA and ev.details['slot']==4
                    and (i,ev.kind) not in self.hits):
                offset = max(offset,number(self.s.chain_seconds or 1))
            heapq.heappush(self.animation,(offset,next(self.seq),fn,args))
            return
        if self.stopped and getattr(fn,'__self__',None) is self and fn.__name__ in self.ANIMATED:
            # s35: FC-local clock for projectile search/landing and equipment append-skills.
            ev = args[1] if fn.__name__=='stemia_fire' else None
            base = ev.details['animation_offset'] if ev is not None else self.anim_now
            heapq.heappush(self.animation,(base+t-self.now,next(self.seq),fn,args))
            return
        if t < self.end or (t==self.end and (self.s.include_end or priority==0)):
            heapq.heappush(self.q,(t,priority,next(self.seq),fn,args))

    def timing16_enabled(self,i):
        return self.s.timing=='asset' and i in self.s.timing16

    def run_skill_clip(self,i,epoch,fn,args):
        if self.epoch[i]==epoch and self.present(i):
            fn(*args)

    def at_skill_clip(self,ev,seconds,fn,*args,caster_bound=True):
        if self.s.timing!='asset':
            # Non-asset FC offsets are normalized. Keep cast-time processing.
            fn(*args)
            return
        if caster_bound:
            fn,args = self.run_skill_clip,(ev.actor,self.epoch[ev.actor],fn,args)
        offset = D(seconds)
        if ev.kind=='fc_attack':
            offset += chain_start(ev.actor)
        if self.stopped and ev.kind=='fc_attack':
            time = ev.details['animation_offset']+offset
            heapq.heappush(self.animation,(time,next(self.seq),fn,args))
        else:
            self.at(ev.t+offset,3,fn,*args)

    def every(self,period,fn,*args,first=None):
        dt = number(period)
        t = dt if first is None else number(first)
        while t <= self.end:
            self.at(t,1,fn,*args)
            t += dt

    def every_trigger(self,period,fn,*args,first=None):
        """s34 time trigger (ability Duration, equipment timer): §15 B08 / §17.

        Fires on the first update with elapsed > duration and carries the excess, i.e. just after
        each multiple of the period. 0 ms never fires on an empty accumulator. TRIGGER_AFTER only
        represents 'strictly after'; the real frame length stays 미확인 (§15 절대 프레임 지연)."""
        if not self.s.strict_time_triggers or (first is not None and number(first)>0):
            # explicit observed first payment (video charger_first) keeps the recorded grid
            return self.every(period,fn,*args,first=first)
        dt = number(period)
        t = dt  # first=0 (periodic_at_zero): 0 ms on an empty accumulator does not fire
        # s35 (review §6): the judgement is k*period < end; whether the marker k*period+1 ms is still
        # inside the fight (include_end) is left to at().
        while t < self.end:
            self.at(t+TRIGGER_AFTER,1,fn,*args)
            t += dt

    def ability_value(self,i,effect_id,fallback,*,field='direct',level=None,locked=None):
        """s34: char_db gauge value at the template's awakening tier and level.

        direct ‰ is returned as % (÷10) for percent(); mana in points. locked is returned when the
        effect exists only at other tiers (e.g. ミルティーユ 20229 before awakening)."""
        if not self.s.db_values:
            return fallback
        rows = chardb._gauge().get((i,effect_id))
        if not rows:
            chardb.note((i,effect_id),'gauge.csv 능력 행 없음 · 기존 상수')
            return fallback
        aid = int(next(iter(rows.values()))['ability_id'])
        slot = next((a for a in self.w[i].x['abilityLevels'] if a['id']==aid),None)
        if slot is None:
            chardb.note((i,effect_id,'slot'),f'슬롯 {aid} 템플릿 없음 · 기존 상수')
            return locked if locked is not None else fallback
        if not slot.get('level'):
            # s36 (re-review §2.2): an explicitly unreleased slot grants nothing
            chardb.note((i,effect_id,'slot'),f'슬롯 {aid} 미해금 · 0','해당 없음')
            return locked if locked is not None else ZERO
        tier = slot.get('tier') or 0
        lv = level or slot['level']
        if not chardb.unlocked(i,effect_id,tier):
            # s35 (review §6): an awakening-gated effect at a locked tier grants nothing.
            chardb.note((i,effect_id,'tier',tier),f'각성 {tier}에서 미해금 · 0','해당 없음')
            return locked if locked is not None else ZERO
        v = chardb.ability(i,effect_id,tier,lv,field)
        if v is None:
            return fallback
        return v/10 if field=='direct' else v

    def present(self,i):
        return i not in self.dead and not any(j==i and number(a)<=self.now<number(b) for j,a,b in self.s.absences+self.s.fallen)

    def active(self,ids):
        return [i for i in ids if self.present(i)]

    def kind(self,i):
        return self.w[i].x['crest']

    def top(self,ids):
        priority = self.s.highest
        return min(ids,key=lambda i:(priority.index(i) if i in priority else len(priority),
                                     -self.w[i].x['stats']['attack']))

    def pick(self,ids,n,source,actor=None):
        # One deterministic realization, with alternate starting target parameterized.
        if not ids:
            return []
        if self.s.procs:
            return self.trials.rng.sample(ids,min(n,len(ids)),actor or source,'pick',source,*self.event_key())
        start = (self.rotation[source]+self.s.target_offset)%len(ids)
        self.rotation[source] += n
        return (ids[start:]+ids[:start])[:n]

    def effect(self,name,source,seconds,**info):
        stop = min(self.end,self.now+number(seconds))
        token = len(self.out.events)
        self.emit('effect',source,name=name,until=stop,duration=seconds,token=token,**info)
        self.at(stop,0,self.emit_expiry,source,name,token)

    def emit_expiry(self,source,name,token):
        self.emit('expire',source,name=name,token=token)

    def mana(self,i,x,reason):
        if i in self.m and not self.present(i):
            return
        x = number(x)
        if not self.s.legacy_s16 and reason!='start':
            level=1 if reason in ('enemy_drop','assault_break') else 2 if reason=='natural' else 3
            if self.s.miasma>=level:
                x/=2
            if reason!='natural':
                if self.out.mana>=CAP and reason!='assault_break':
                    return
                self.emit('orb',i,source='EnemyDrop' if level==1 else 'ManaCharge',reason=reason,amount=x)
        lost = max(ZERO,self.out.mana+x-CAP)
        self.out.mana += x-lost
        self.out.wasted += lost
        if i in self.m:
            self.m[i].wasted += lost
        self.emit('mana',i,amount=x,wasted=lost,balance=self.out.mana,reason=reason)

    def assault_enter(self):
        self.combo.clear()
        if self.ticking:
            self.pause_video('assault',self.s.transition_pause)
        self.emit('assault_start','boss',resist_until=self.s.break_time if self.s.resist_assault else self.now)

    def assault_break(self):
        amount = number(self.s.break_mana)
        self.emit('assault_break','boss',orbs=5,amount=amount)
        if amount and not self.s.legacy_s16:
            if self.out.mana<CAP:
                for _ in range(5):
                    self.at(self.now+number(self.s.break_delay),1,self.mana,'clock',amount/5,'assault_break')
        elif amount:
            self.at(self.now+number(self.s.break_delay),1,self.mana,'clock',amount,'assault_break')

    def natural(self):
        s = self.s
        t = self.now if s.new_stage_on_tick else max(ZERO,self.now-number(s.tick))
        rate = '0.1' if s.natural=='9' or t<30 else ('0.15' if t<60 else '0.2')
        self.mana('clock',D(rate)*number(s.tick),'natural')

    def setup(self):
        s = self.s
        self.mana('clock',s.start_mana,'start')
        self.back_group = self.p.back_fc
        for t,ids in s.back_changes:
            check(set(ids)<=set(self.p.back),'후열 교체 명단')
            self.at(t,1,self.change_back,ids)
        if s.assault_start is not None:
            self.at(s.assault_start,.75,self.assault_enter)
        if s.enemy in ('boss1','boss_adds') and (s.legacy_s16 or s.assault_start is not None):
            self.at(number(s.break_time),1,self.assault_break)
        if s.natural in ('video','flat'):
            for t in (30,60,self.end):
                self.at(t,1,self.wake)
        else:
            self.every(s.tick,self.natural,first=s.first_tick)
        self.every(s.charge_tick,self.charge_all)
        for i,n in s.initial_crests:
            if i in self.dead:
                continue
            self.m[i].held = n
            self.emit('initial_crest',i,held=n)
        for i,w in self.w.items():
            if i in self.dead:
                continue
            if s.opening:
                amount = value(r'バトル開始時、マナを【([\d.]+)】',w.abilities)
                if i==CHI:
                    amount = self.ability_value(i,20470,D('4.1'),field='mana')
                if amount:
                    if s.opening_time:
                        self.at(s.opening_time,1,self.mana,i,amount,'opening')
                    else:
                        self.mana(i,amount,'opening')
            for a in w.x['mana']:
                if not s.periodic_level:
                    continue
                amount = (CHARGE_AMOUNTS[i][s.periodic_level-1]
                          if i in CHARGE_AMOUNTS else a['amount'])
                if i in PERIODIC_EFFECT:
                    # s34: gauge.mana 20284/20356 at periodic_level (M7 user-confirmed Lv10 default)
                    amount = self.ability_value(i,PERIODIC_EFFECT[i],D(str(amount)),field='mana',
                                                level=s.periodic_level)
                self.every_trigger(a['period'],self.mana,i,amount,'periodic',
                                   first=dict(s.charger_first).get(i,0 if s.periodic_at_zero else None))
            if i in self.intervals:
                self.schedule_normal(i,self.intervals[i] if self.old_ordinary else self.intervals[i]*self.delay_factor(i))
            for row,a in self.rows[i].items():
                if a['trigger'].startswith('전투 시작'):
                    self.supply(i,row)
                elif a['periodSec'] and row not in (345,346) and not (row==121 and i in self.special_assists):
                    self.every_trigger(a['periodSec'],self.scheduled_effect,(i,'timer',row),self.supply,i,row)
            if i==AQUA:
                self.every(30,self.give_blue)
            if i in self.special_assists:
                self.at(ordinary.ASSIST[i],4.5,self.assist_special,i)
            elif i==FLARE:
                self.every(20,self.flare)
        for name,i in self.out.owners.items():
            if i in self.dead:
                continue
            if name in (BOW,DRESS):
                rule = self.rules['equipment']['bow' if name==BOW else 'dress']
                if s.review42:
                    self.every_trigger(rule['seconds'],self.scheduled_effect,
                                       (i,'gear_supply',name),self.gear_supply,i,name,rule)
                else:
                    self.every_trigger(rule['seconds'],self.gear_supply,i,name,rule)
            elif name=='漆黒の剣':
                for j in self.gear_allies(name):
                    self.grant(i,j,PASSION,GEAR[name]['value'],name)
            elif name=='漆黒の魔導書':
                self.grant(i,i,IMPACT,GEAR[name]['self']['opening'],name)
        for t,i,x in s.damage:
            self.at(t,1,self.scheduled_effect,(i,'damage_input'),self.damage,i,number(x))
        for i,a,b in s.absences+s.fallen:
            self.at(a,1,self.emit,'leave',i)
            self.at(b,1,self.emit,'return',i)
            self.at(b,4,self.cast_ready,i)
        for i,a,b in s.positioning:
            check(i in self.m and 0<=number(a)<number(b),'자리 잡기')
            self.at(a,1,self.emit,'position_start',i)
            self.at(b,1,self.emit,'position_end',i)
        for t in s.heal_requests:
            self.at(t,1,self.request_heal)
        for t,i,row in s.proc_events:
            check(number(t)>=0 and i in self.m and
                  ((row in self.rows[i] and type(self.rows[i][row]['amount']) is int)
                   or (i==FLARE and row==351)), "발동 행")
            self.at(t,1,self.scheduled_effect,(i,'proc_input',row),self.proc,i,row)
        self.at(0,5,self.wake)

    def proc(self,i,row):
        if not self.present(i):
            return
        if i==FLARE and row==351:
            self.red = min(5,self.red+1)
            self.emit('red_star',i,held=self.red)
        else:
            self.supply(i,row)

    def spawn(self,slot,serial,row,enemy):
        self.live = tuple(sorted((*self.live,slot)))
        self.generations[slot] = serial
        self.appearances[slot] += 1
        self.emit('spawn',slot,serial=serial,row=row,enemy=enemy,alive=self.live)

    def defeat(self,slot,serial,row,enemy,energy,killer,source=None):
        self.live = tuple(n for n in self.live if n!=slot)
        del self.generations[slot]
        proxy = killer is None and source is None
        if proxy:
            group = [j for j in self.active(self.field) if not self.w[j].book]
            killer = self.kill_rng.choice(group,'proxy',*self.event_key(self.enemy_key(slot))) if group else None
        self.emit('death',slot,serial=serial,row=row,enemy=enemy,energy=energy,killer=killer,alive=self.live,
                  proxy=proxy,**({'source':source} if source else {}))
        if self.s.procs and source=='crystal':
            with self.drawing('death',self.enemy_key(slot)):
                self.trials.kill_effects(None,False)
        elif self.s.procs and killer is not None:
            self.trials.kill(killer,proxy=proxy,enemy=self.enemy_key(slot))
        if self.s.procs and self.s.kill_attribution:
            self.trials.enemy_death(self.enemy_key(slot))
        if self.s.enemy_drops and energy:
            self.at(self.now+number(self.s.drop_delay),1,self.mana,'clock',D(energy)/1000,'enemy_drop')

    def request_heal(self):
        self.heals += 1

    GEAR_DB = {DRESS:'漆黒のドレス'}
    GEAR_PART = dict(expiration='per_grant',timeline='per_notification',center='per_notification',
                     damage_ratio='per_notification',assist_candidate='assist',stack_scope='star',
                     step_permille='star',cap_permille='star')

    def reviewed_gear(self,name,key,default=None):
        """s34 §17: equipment.rules (코드 검수 완료) only under gear_rules='reviewed'."""
        if self.s.gear_rules!='reviewed' or self.GEAR_PART.get(key) in self.s.gear_off:
            return default
        return chardb.gear_rule(self.GEAR_DB.get(name,name),key,default)

    def gear_allies(self,name):
        # §17 E33·E46·E67·E92·E130·E146·E155: all-ally equipment targets include assists.
        return self.p.ids if self.reviewed_gear(name,'assist_candidate') else self.allies

    def gear_supply(self,i,name,rule):
        if self.present(i):
            for j in self.p.back if name==BOW else self.gear_allies(name):
                self.grant(i,j,IMPACT,rule['impact'],name)

    def grant(self,i,j,k,n,source):
        if not self.present(j) or self.kind(j)!=k:
            return
        check(type(n) is int and n>=0, "정수 문장 지급")
        m = self.m[j]
        before = m.held
        m.held = min(CREST_CAP,before+n)
        self.emit('crest',i,target=j,crest=k,amount=n,before=before,held=m.held,source=source)
        if self.s.procs and k==PASSION and j!=AQUA and AQUA in self.m and self.present(AQUA):
            self.trials.trigger(AQUA,'ally_passion',i,j,source)
        if k==PASSION and self.out.owners.get('深蝕の魔導書')==j:
            b = GEAR['深蝕の魔導書']['self']['chargeOnGrant']
            self.eff_buff(i,j,b['value'],b['duration'],'book')

    def supply(self,i,row):
        if not self.present(i):
            return
        if row not in self.rows[i]:
            return
        a = self.rows[i][row]
        target = a['target']
        if target.startswith('자신') and '제외' not in target:
            ids = [i]
        elif '회복 대상' in target or 'HP 최저' in target:
            self.emit('needs_target',i,row=row)
            return
        else:
            group = self.p.back if '백' in target else self.p.front if '프론트' in target else self.allies
            ids = [j for j in self.active(group) if self.kind(j)==a['crest']]
            if '와 자신' in target and i not in ids:
                ids.append(i)
            if '무작위' in target:
                ids = self.pick(ids,1,row,i)
            if '공격력 최고' in target and ids:
                ids = [self.top(ids)]
        for j in ids:
            self.grant(i,j,a['crest'],a['amount'],row)

    def assist_special(self,i):
        if not self.present(i):
            self.at(self.now+ordinary.ASSIST[i],4.5,self.assist_special,i)
            return
        if self.action_gate(i)>self.now:
            self.at(self.action_gate(i),4.5,self.assist_special,i)
            return
        motion=ordinary.MOTION[i,True]
        end=self.now+motion.duration
        self.normal_end[i]=end
        # Retries above have not started an action. Once started, cancellation
        # or an empty target list must not recycle this action's number.
        source = dict(draw_index=self.ordinal(i,'assist_special')) if self.s.indexed_rounds else {}
        self.emit('assist_special',i,end=end,animation=48,**source)
        self.gain(i,1,'special')
        self.at(self.now+motion.clips[0],3,self.assist_effect,i,self.epoch[i],source.get('draw_index'))
        self.at(end,0,self.finish_special,i,self.epoch[i])
        self.at(end+ordinary.ASSIST[i],4.5,self.assist_special,i)

    def finish_special(self,i,epoch):
        if self.epoch[i]==epoch:
            self.end_action(i,'assist_special')

    def assist_effect(self,i,epoch,index):
        if index is None:
            return self.special_effect(i,epoch)
        with self.drawing(i,'assist_special',index):
            self.special_effect(i,epoch)

    def special_effect(self,i,epoch):
        if self.epoch[i]==epoch and self.present(i):
            if i==FLARE:
                self.flare()
            elif i==PICO:
                self.supply(i,121)

    def flare(self):
        if not self.present(FLARE):
            return
        targets = [i for i in self.active(self.allies) if self.kind(i)==IMPACT]
        for i in targets:
            self.percent(i,'4.1',FLARE)
        self.emit('flare',FLARE,red=self.red)
        for n in range(5+self.red*self.s.red_extra):
            if not targets:
                break
            if not n or self.s.reselect_min:
                j = min(targets,key=lambda x:self.m[x].held)
            self.grant(FLARE,j,IMPACT,1,345 if n<5 else 346)
        self.red = 0

    def give_blue(self):
        if self.present(AQUA):
            self.emit('blue_star',AQUA,already=self.blue)
            self.blue = True


    EFF_GEAR = {'book':'深蝕の魔導書','龍雷弓':'龍雷弓'}

    def per_grant(self,name):
        # §17: 7 repeated-buff items stack per grant with individual expiry.
        if name not in self.EFF_GEAR and name not in GEAR:
            return False  # character skill buffs (stemia, melissa, vespera ...) are not equipment
        return self.reviewed_gear(self.EFF_GEAR.get(name,name),'expiration')=='per_grant'

    def eff_buff(self,i,j,percent,duration,name):
        key = (j,name,len(self.out.events)) if self.per_grant(name) else (j,name)
        self.buff[key] = (self.now+number(duration),D(percent)/100)
        self.effect(name,i,duration,target=j,efficiency=D(percent)/100)

    def gain(self,i,amount,source,scale=True):
        if i in self.p.assist and not self.s.assist_skills and i not in self.motion_only:
            return
        if not self.s.charge_during_motion and self.now<self.busy[i] and not self.stopped:
            return
        if source=='fc_time' and i==MIL_ID and 'no_fc_time' in self.s.mil_diag:
            return  # s35 diagnostic: ミルティーユ without FC time charge
        if self.stopped and (source in ('time','normal') or self.s.legacy_s16 and source=='damage'):
            self.emit('charge_frozen',i,amount=amount,source=source)
            return
        w,m = self.w[i],self.m[i]
        limit = self.limits[i]
        if not limit or w.action=='なし' or not self.present(i) or (not self.modern and m.gauge>=limit):
            return
        eff = 1+self.passive[i] if i!=BERISA or m.held>=5 else D(1)
        if self.s.all_characters and i==FAR and m.held>=10:
            eff += D(effects()[20435,120]['value'])/1000
        passive=eff-1
        eff = number(dict(self.s.efficiency).get(i,eff if self.s.legacy_s16 else 1))
        buff = sum((v for (j,*_),(end,v) in self.buff.items() if i==j and self.now<end),ZERO)
        if not self.s.legacy_s16:
            buff+=passive
            if hasattr(self,'fx'):
                buff+=number(self.fx.get(self.now,i,120))-number(self.fx.get(self.now,i,121))
        if self.modern:
            stacks = min(CREST_CAP,m.held) if self.kind(i) in (PASSION,IMPACT) else 0
            eff *= max(ZERO,1+buff+D(stacks)/100)
        else:
            eff += buff
        before = m.gauge
        total = before+number(amount)*(eff if scale else 1)
        m.gauge = total if self.modern else min(D(limit),total)
        self.emit('charge',i,source=source,before=before,gauge=m.gauge,limit=limit,
                  count=amount,multiplier=eff if scale else 1)
        if before<limit<=m.gauge and not (self.stopped and self.modern):
            self.at(max(self.now,self.busy[i]),4,self.cast_ready,i)

    def percent(self,i,pct,source,*,skill=False):
        raw = self.limits[i]*D(str(pct))/100
        if self.modern:
            raw = int(raw+(D('.5') if not skill and self.s.ability_rounding=='nearest' else ZERO))
        self.gain(i,raw,source,self.s.direct_charge_scaled)

    def charge_all(self):
        for i in self.m:
            if i not in self.time_due:
                self.gain(i,self.s.time_gain,'time')

    def personal_tick(self,i,due):
        if self.time_due.get(i)==due:
            self.gain(i,self.s.time_gain,'time')
            self.time_due[i] = due+number(self.s.charge_tick)
            self.at(self.time_due[i],1,self.personal_tick,i,self.time_due[i])

    def schedule_normal(self,i,t):
        if self.old_ordinary and (not self.s.fc_charge or not self.s.time_stop):
            self.at(t,3,self.normal,i)
            return
        self.normal_due[i] = t
        self.at(t,3 if self.old_ordinary else 4.5,self.normal_timer,i,t)

    def normal_timer(self,i,due):
        if self.normal_due.get(i)==due:
            del self.normal_due[i]
            self.normal(i,extra=bool(self.combo[i]))

    def solo_timers(self,lane,roster,dt):
        # Map video timer completions to chain order. Only a ready normal can
        # survive the pause, not a backlog of normal actions or extra hits.
        span = number(getattr(self.s,lane+'_pause'))
        if not span:
            return
        step = number(self.s.charge_tick)
        for i in roster:
            left = self.time_due[i]-self.now if i in self.time_due else step-self.now%step
            while left<=span:
                heapq.heappush(self.animation,(left*dt/span,next(self.seq),self.gain,
                                               (i,self.s.time_gain,'fc_time')))
                left += step
            due = self.now+(left-span)
            self.time_due[i] = due
            self.at(due,1,self.personal_tick,i,due)
            if i in self.normal_due:
                self.schedule_normal(i,max(self.now,self.normal_due[i]-span))

    def resume_skills(self,roster):
        for i in (*roster,*(j for j in self.m if j not in roster)):
            if self.m[i].gauge and self.m[i].gauge>=self.limits[i]:
                self.cast_ready(i)

    def damage(self,i,fraction):
        if self.present(i):
            self.emit('damage_taken',i,fraction=fraction)
            if self.s.procs:
                self.trials.trigger(i,'damage','script')
            self.gain(i,fraction*self.limits[i]*number(self.s.damage_ratio),'damage')

    def hits_for(self,i,ev):
        offsets = self.hits.get((i,ev.kind),ev.details.get('clips') or (number(self.s.hit_delay),))
        for n,t in enumerate(offsets,1):
            self.at(self.now+t,3,self.hit,i,ev,n,len(offsets))

    def hit(self,i,ev,n,total):
        self.emit('hit',i,action=ev.kind,start=ev.t,chain=ev.details.get('chain'),
                  part=n,parts=total,held=self.m[i].held)

        if self.s.procs and n==1:
            with self.drawing(i,ev.kind,ev.details.get('draw_index'),n):
                self.trials.hit(i,ev)

    def normal(self,i,extra=False):
        if i in self.dead:
            return
        if self.now<self.action_gate(i):
            self.schedule_normal(i,self.action_gate(i))
            return
        if self.old_ordinary and not extra:
            self.schedule_normal(i,self.now+self.intervals[i])
        if not self.present(i):
            if not self.old_ordinary:
                self.schedule_normal(i,min(number(b) for j,a,b in self.s.absences+self.s.fallen
                                       if i==j and number(a)<=self.now<number(b)))
            return
        m = self.m[i]
        m.normal += 1
        enhanced = ((i==BERISA and self.trance>0) or (i==CHRISTY and self.now<self.stella)
                    or (m.normal%3==0 and (i in (ALBA,ARIEL,1300024,VESPERA) or
                        any(a['trigger'].startswith(('통상 회복 2회','평타 2회')) for a in self.rows[i].values())))
                    or (m.normal%4==0 and i==STEMIA))
        # 20375 also selects NNS when the clock uses ledger intervals.
        fortuna = self.s.review42 and self.s.all_characters and i==FORT
        if self.dc3 or fortuna:
            enhanced=ordinary.special(self,i,enhanced)
        if self.s.all_characters:
            if i==MAG:
                enhanced = self.now < self.plant_until
            elif i==KAT:
                enhanced,self.katel_pending = self.katel_pending,False
        motion=ordinary.MOTION.get((i,enhanced)) if self.dc3 or (fortuna and enhanced) else None
        duration=self.swing[i]
        clips=()
        if motion and i not in dict(self.s.normal_motion):
            duration=motion.duration
            if not self.s.hit_delay:
                clips=motion.clips
        if not self.old_ordinary:
            self.normal_end[i]=self.now+duration
            self.at(self.normal_end[i],0,self.finish_normal,i,self.epoch[i])
        after = i in self.trials.pending
        if after:
            self.trials.pending.remove(i)
            self.trials.trigger(i,'next',m.normal)
        ev = self.emit('normal',i,index=m.normal,held=m.held,book=self.w[i].book,
                       enhanced=enhanced or after,after_crit=after,extra=extra,
                       animation=motion.animation if motion else None,clips=clips,duration=duration)
        self.hits_for(i,ev)
        with self.drawing(i,ev.kind,ev.details.get("draw_index")):
            self.gain(i,1,'normal')
            if i==ASHLEY or (i==BERISA and enhanced):
                self.percent(i,'2' if i==BERISA and self.s.video_max_abilities else '1.3',i)
            if i==BERISA and enhanced:
                self.trance -= 1
            for row,a in self.rows[i].items():
                if self.s.all_characters and i==FAR and row==321:
                    continue
                trig = a['trigger']
                if ((row in (246,300) and enhanced) or
                    (trig.startswith('평타 3회마다') and m.normal%3==0) or
                    (trig.startswith(('통상 회복 2회','평타 2회')) and (enhanced if self.dc3 else m.normal%3==0)) or
                    (trig.startswith('통상 회복 3회') and (enhanced if self.dc3 else m.normal%4==0))):
                    self.supply(i,row)

            if self.old_ordinary and self.s.procs and not extra:
                self.trials.extra(i)

    def cast_ready(self,i):
        m = self.m[i]
        if not self.present(i) or not m.gauge or m.gauge < self.limits[i]:
            return
        if self.stopped and self.modern:
            return
        if self.now < self.action_gate(i):
            self.at(self.action_gate(i),4,self.cast_ready,i)
            return
        if i not in self.motion_only:
            m.skills += 1
        if self.modern:
            self.emit('gauge_reset',i,before=m.gauge,overflow=m.gauge-self.limits[i])
        m.gauge = ZERO
        self.combo[i]=0
        if self.dc3 and self.s.pattern_advance=='reset_skill':
            self.pattern_index[i]=0
        self.busy[i] = self.now+self.motion[i]
        end = min(self.busy[i],self.end)
        self.emit('motion_start',i,end=end,seconds=self.motion[i],preparation=self.prep[i])
        if self.old_ordinary:
            self.at(end,0,self.emit,'motion_end',i)
        else:
            self.at(self.busy[i],0,self.finish_skill,i,self.epoch[i])
        self.at(self.busy[i],5,self.wake)
        if i in self.motion_only:
            return
        if self.prep[i]:
            self.at(self.now+self.prep[i],4,self.popup_live,i,self.epoch[i])
        else:
            self.action_popup(i)

    def action_popup(self,i):
        if not self.present(i):
            return
        m = self.m[i]
        ev = self.emit('self_skill',i,index=m.skills,held=m.held)
        self.hits_for(i,ev)
        with self.drawing(i,ev.kind,ev.details.get("draw_index")):
            self.cast_skill(i,False,m.held,False,ev)
            for j in (ARIEL,CHRISTY):
                if j in self.m and j!=i and self.present(j):
                    effect = EFFECT['ariel' if j==ARIEL else 'christy_other']
                    self.percent(j,self.ability_value(j,effect,D('7.9')),i)
                    if j==ARIEL:
                        self.supply(j,154)

    def stemia_target(self):
        group = self.active(self.field)
        return self.top(group) if group else None

    def cast_skill(self,i,fc,held,qualified,ev):
        if self.timing16_enabled(i) and i in (BERISA,CHRISTY,MELISSA):
            self.skill(i,fc,held,qualified,event=ev)
        else:
            self.skill(i,fc,held,qualified)

    def add_trance(self,i):
        self.trance = min(3,self.trance+int(self.w[i].trance))

    def enter_stella(self,i):
        self.stella = self.now+20
        self.effect('stella',i,20)

    def skill(self,i,fc,held,qualified,*,event=None):
        # CC P1: forced skills also fire regular skill grants.
        for row,a in self.rows[i].items():
            if self.s.all_characters and i==MAG and row==157:
                continue
            trig = a['trigger']
            if trig in ('스킬 발동 시','자신의 스킬 발동 시'):
                self.supply(i,row)
            elif fc and trig.startswith(('FC 참가 시','체인 스킬 발동 시')):
                if '5 이상' in trig and held<5 or '소비' in trig and not qualified:
                    continue
                if '빙정접' in trig:
                    self.emit('needs_state',i,row=row)
                    continue
                self.supply(i,row)
        if i==BERISA:
            if event is None:
                self.add_trance(i)
            else:
                self.at_skill_clip(event,'2.5',self.add_trance,i)
        elif i==VESPERA:
            self.mana(i,D('.25'),'skill')
            for j in self.active(self.p.back):
                self.percent(j,'4.7',i,skill=True)
        elif i==SHANNON:
            # 20190 Lv7 is an F5 conflict (asset 42‰ / master 4.1%, runtime 미확인) → 4.1 fallback
            self.percent(i,self.ability_value(i,EFFECT['shannon'],D('4.1')),i)
        elif i==STEMIA and (j:=self.stemia_target()) is not None:
            self.percent(j,5,i,skill=True)
            if fc:
                self.eff_buff(i,j,10,20,'stemia')
        elif i==CHRISTY:
            if event is None:
                self.enter_stella(i)
            else:
                self.at_skill_clip(event,'4.5333',self.enter_stella,i)
            for j in self.pick(self.active(self.p.back),1,i):
                self.percent(j,self.ability_value(i,EFFECT['christy_back'],D('7.9')),i)
            if fc:
                self.percent(i,'8.9',i)
        elif i==MELISSA:
            for j in self.pick(self.active(self.p.back),3 if fc else 2,i):
                self.percent(j,4,i,skill=True)
                if fc and held>=5:
                    if event is None:
                        self.eff_buff(i,j,'12.5',15,'melissa')
                    else:
                        # FireSkillClip + child 0.3 s. Unknown distance = zero flight.
                        self.at_skill_clip(event,'2.2667',self.melissa_efficiency,i,j,caster_bound=False)

    def melissa_efficiency(self,i,j):
        if self.present(j):
            self.eff_buff(i,j,'12.5',15,'melissa')

    def chain_rate(self,i):
        key,duration = ('crit',15) if i==DIANA else ('combo',D('14.8'))
        self.trials.until[i,key] = self.now+duration

    def grant_protection(self,i):
        ids = [j for j in self.active(self.allies) if self.kind(j)==IMPACT]
        if ids:
            target = self.top(ids)
            self.protected.add(target)
            self.emit('protect',i,target=target)

    def cost(self,lane):
        gem = self.p.gems()[lane]
        price = self.rules['fc']['crystals'][gem]['cost']
        return max(0,price-(self.discount if lane=='front' else 0))

    def change_back(self,ids):
        self.back_group = ids
        self.emit('roster_change','back',roster=ids)

    def linked_row(self,lane,group):
        # PickupCharacters scans the linked row, keeping the explicit chain order first.
        extra=getattr(self.p,lane)
        if lane!='assist' and FLARE in self.p.assist:
            extra+=(FLARE,)
        return tuple(dict.fromkeys(group+extra))

    def auto_check_group(self,lane,group):
        # CreateMatchCharacterList is independent of the chain's attack limit.
        scope = self.s.motion_scope
        if self.s.mode!='idle' or scope=='linked':
            return group
        if scope=='row' and (lane!='assist' or not self.s.legacy_s16):
            return self.linked_row(lane,group)
        extra = self.field if scope=='field' else (self.p.back if lane=='back' else ())
        return tuple(dict.fromkeys(group+extra))

    def roster(self,lane):
        group = self.back_group if lane=='back' else getattr(self.p,lane+'_fc')
        unavailable = {}
        idle = self.s.mode=='idle'
        if not self.s.legacy_s16:
            candidates=self.auto_check_group(lane,group) if idle else self.linked_row(lane,group)
            unavailable.update({(i,'unable'):number(b) for i,a,b in self.s.unable if number(a)<=self.now<number(b) and i in candidates})
            group=candidates
        if self.s.all_characters and FORT in group and self.fullness<5:
            group = tuple(i for i in group if i!=FORT)
        unavailable.update({(i,'fallen'):self.end for i in group if i in self.dead})
        if self.flow_lengths and self.s.chain_tail_blocks:
            # F6: exclude an unfinished chain individually, never veto the entire row as type 20.
            unavailable.update({(i,'chain_flow'):self.flow_until[i] for i in group if self.flow_until[i]>self.now})
        for state,windows in (('absence',self.s.absences),('fallen',self.s.fallen)):
            for j,a,b in windows:
                if j in group and number(a)<=self.now<number(b):
                    unavailable[j,state] = max(unavailable.get((j,state),ZERO),number(b))
        for j in self.auto_check_group(lane,group):
            if idle and not self.present(j) and (self.s.legacy_s16 or any(i==j and number(a)<=self.now<number(b) for i,a,b in self.s.absences)):
                continue
            if self.busy[j]>self.now and (self.s.legacy_s16 or self.s.dead_skill_blocks or self.present(j)):
                unavailable[j,'motion'] = self.busy[j]
            if idle:
                for i,a,b in self.s.positioning:
                    if i==j and number(a)<=self.now<number(b):
                        unavailable[j,'position'] = max(unavailable.get((j,'position'),ZERO),number(b))
        blocked = tuple(dict.fromkeys(i for i,_ in unavailable))
        wait = self.s.block_rule=='wait_all' or (self.s.block_rule=='mode' and idle)
        if self.ticking or (idle and self.s.motion_scope=='row' and self.s.resolved_auto=='empirical'):
            # Require a chainable attacker. Any living linked veto applies to the whole gem.
            wait = any(cause in ('motion','position') for _,cause in unavailable)
        if blocked and (wait or all(i in blocked for i in group)):
            until = max(unavailable.values())
            prior = self.waits.get(lane)
            if prior and prior.details['causes']==unavailable and self.now<prior.details['until']:
                prior.details['peak'] = max(prior.details['peak'],self.out.mana)
            else:
                self.waits[lane] = self.emit('fc_wait',lane,blocked=blocked,until=until,causes=unavailable,
                                            balance=self.out.mana,peak=self.out.mana)
            return []
        self.waits.pop(lane,None)
        result=[i for i in group if i not in blocked]
        if not self.s.legacy_s16:
            gem=self.p.gems()[lane]
            return result[:self.rules['fc']['crystals'][gem]['limit']] if gem else []
        return result

    def needs_heal(self):
        return self.heals>0

    def choose(self):
        if not self.live or self.now<self.chain_end or (self.now==self.end and not self.s.press_at_end):
            return
        cash = self.out.mana
        idle = self.s.mode=='idle'
        target_count = len(self.live)
        if idle and self.s.resolved_auto!='event' and self.s.untargetable:
            target_count -= len({i for i,a,b in self.s.untargetable if i in self.live and number(a)<=self.now<number(b)})
            if not target_count:
                return
        threshold = self.rules['fc']['crystals'][self.p.back_crystal]['auto']['manaMin']
        wanted = {'back':self.second or self.s.mode=='tap' or cash>=threshold,
                  'front':not self.second and ((idle and target_count>=3 and
                        (self.s.wind_auto or self.p.front_crystal!='열풍')) or (not idle and self.front_due)),
                  'assist':not self.second and self.needs_heal()}
        order = ('assist','front','back')
        if idle:
            order = ('front','back','assist') if self.s.front_first else ('back','front','assist')
        gems = self.p.gems()
        for lane in order:
            if idle and self.s.resolved_auto!='event' and any(k in ('all',lane) and number(a)<=self.now<number(b)
                                    for k,a,b,_ in self.s.disabled):
                continue
            if (gems[lane] and wanted[lane] and self.ready[lane]<=self.now
                    and cash>=self.cost(lane) and self.roster(lane)):
                if idle and lane=='back' and self.wait_set:
                    # One deadline per funded opportunity. Recheck all blockers
                    # at expiry, retaining elapsed time through transient motion.
                    if self.back_due is None:
                        sample = self.wait_rng.choice(self.wait_set)
                        delay = number(sample)*number(self.s.wait_scale)
                        self.back_due = self.now+delay
                        self.emit('auto_wait',lane,sample=sample,delay=delay,
                                  due=self.back_due,balance=cash)
                        self.at(self.back_due,5,self.wake)
                    if self.now<self.back_due:
                        continue
                return lane

    def consumption(self,i,roster):
        base = max((n for k,n,spend in gates(i) if spend and k==IMPACT),default=0)
        result = decide(self.m[i].held,base,FLARE in roster and i!=FLARE,i in self.protected)
        if i==ARIEL and self.dead.isdisjoint(self.field) and not any(j in self.field and number(a)<=self.now<number(b)
                              for j,a,b in self.s.fallen):
            result.update(qualified=False,used=0,nullified=False,reason='no fallen ally')
        return result

    def flush_hits(self,before=None,*,inclusive=False):
        while self.animation and (before is None or self.animation[0][0]<before
                                  or inclusive and self.animation[0][0]==before):
            self.anim_now,_,fn,args = heapq.heappop(self.animation)
            fn(*args)

    def press(self,lane):
        s = self.s
        roster = self.roster(lane)
        if not roster:
            return
        gem = self.p.gems()[lane]
        rule = self.rules['fc']['crystals'][gem]
        bonus = rule.get('bonus',{})
        k = bonus.get('crest',IMPACT if gem=='열풍' else None)
        saved = {i:self.m[i].held for i in roster}
        counted = [i for i in roster if self.kind(i)==k and saved[i]>=bonus.get('min',5)-dict(s.crest_discount).get(i,0)]
        cost = self.cost(lane)
        self.out.mana -= cost
        if self.back_due is not None and (lane=='back' or
                self.out.mana<self.rules['fc']['crystals'][self.p.back_crystal]['auto']['manaMin']):
            if lane!='back':
                self.emit('auto_wait_cancel','back',by=lane,due=self.back_due,balance=self.out.mana)
            self.back_due = None
        self.out.spent += cost
        self.m[roster[0]].spent += cost
        if lane=='assist':
            self.heals = max(0,self.heals-1)
        elif lane=='front':
            self.discount = 0
            self.front_due = max(0,self.front_due-1)
        elif s.mode!='idle':
            self.front_due += s.front_per_back
            if s.mode=='pair':
                self.second = not self.second
        self.serial += 1
        dt = number(s.chain_seconds or 1)  # normalized ordering if no duration supplied
        self.chain_end = self.now if s.time_stop else self.now+dt
        info = dict(chain=self.serial,gem=gem,roster=tuple(roster),counted=tuple(counted),
                    count=len(counted),rank_bonus=3 if BERISA in roster else 0)
        self.emit('press',lane,**info,excluded=tuple(i for i in (self.back_group if lane=='back' else getattr(self.p,lane+'_fc')) if i not in roster),held=saved,cost=cost,balance=self.out.mana,end=self.chain_end)
        for k in self.p.gems() if s.shared_cooldown else [lane]:
            self.ready[k] = self.now+number(s.cooldown)
        self.at(self.ready[lane],5,self.wake)
        self.stopped = s.time_stop
        self.anim_now = ZERO
        self.animation = []
        if not s.time_stop and s.lock!='none':
            for i in self.m if s.lock=='all' else roster:
                self.busy[i] = max(self.busy[i],self.chain_end)
        if s.gear_rules=='legacy' or 'consume' in s.gear_off:
            # s33: press-time snapshot, fires only when the preview deducts (used > 0).
            preview = {i:self.consumption(i,roster) for i in roster}
            for name,i in self.out.owners.items():
                if name!=DRESS and i in preview and preview[i]['used'] and GEAR[name]['trigger']=='consume':
                    self.consume_gear(i,name,used_preview=preview[i]['used'])
        if s.berisa_fc_timing=='press' or s.legacy_s16 or not s.time_stop:
            self.berisa_fc(roster)
        self.fc_roster = roster
        if self.old_solo and s.time_stop and s.fc_charge:
            self.solo_timers(lane,roster,dt)
        starts={}
        if self.flow_lengths and s.timing!='asset':
            self.chain_tails(roster,gem)
        if s.timing=='asset':
            starts,self.fc_duration=self.chain_tails(roster,gem)
            self.emit('fc_duration',lane,seconds=self.fc_duration,chain=self.serial)
        first = number(s.first_attack)
        for n,i in enumerate(roster):
            offset = starts[i] if starts else first+(dt-first)*n/len(roster)
            if s.time_stop:
                self.flush_hits(offset)
                self.attack(i,dict(info,animation_offset=offset),n+1,cost)
                if self.old_solo:
                    if not self.old_ordinary:
                        self.end_action(i,'fc_attack')
                elif starts:
                    # Beyond FC cleanup the ordinary game clock takes over.
                    span=min(self.flow_lengths[i],self.fc_duration-offset)
                    self.solo_turn(i,span,offset)
                else:
                    span=dict(s.solo_seconds).get(i)
                    if span is None and s.chain_seconds is None:
                        self.emit('missing_solo_duration',i,chain=self.serial)
                        span=ZERO
                    self.solo_turn(i,number(span) if span is not None else (dt-first)/len(roster))
            else:
                self.at(self.now+offset,2,self.attack,i,info,n+1,cost)
        if s.time_stop:
            # D7: order delayed hits against individual crystal strikes, then move
            # any remaining flight time to the resumed combat clock.
            timed = (not self.old_finish and gem in GEM_DURATION and
                     (s.hit_delay or self.hits or self.clip_mode or
                      s.timing=='asset' and bool(s.timing16)))
            if timed:
                duration=GEM_DURATION[gem]
                finish=self.fc_duration if starts else dt+number(s.finish_cutin)+duration
                begin=finish-duration
                self.flush_hits(begin)
                self.crystal(lane,info,begin)
                self.flush_hits(finish,inclusive=True)
                self.stopped=False
                while self.animation:
                    offset,_,fn,args=heapq.heappop(self.animation)
                    self.at(self.now+(offset-finish),3,fn,*args)
            else:
                self.flush_hits(dt if self.old_finish else None)
                self.crystal(lane,info)
                self.flush_hits()
                self.stopped = False
            if s.berisa_fc_timing=='end' and not s.legacy_s16:
                # §18: 10199/20392 once at the successful FC end (crystal timeline done).
                self.berisa_fc(roster)
            self.emit('resume',lane,chain=self.serial,balance=self.out.mana)
            if self.modern:
                self.resume_skills(roster)
            self.at(self.now,5,self.wake)
        else:
            self.at(self.chain_end,2,self.crystal,lane,info)

    def consume_gear(self,i,name,**info):
        g = GEAR[name]
        self.emit('gear',i,name=name,chain=self.serial,**info)
        if name=='龍牙のナックル':
            for j in self.p.front:
                self.grant(i,j,IMPACT,g['value'],name)
        elif name=='龍雷弓':
            for j in self.active(self.p.front):
                self.eff_buff(i,j,g['value'],g['duration'],name)
        elif g.get('duration'):
            self.effect(name,i,g['duration'],chain=self.serial)

    def berisa_fc(self,roster):
        s = self.s
        if BERISA in self.m and self.present(BERISA) and (s.berisa_charge_on_any or BERISA in roster):
            # 10199/20392: all allies. Only the Rank bonus requires joining.
            # §18: assists receive, once per successful FC end, Lv7 41‰ / Lv10 50‰.
            targets = self.p.ids if s.berisa_charge_assist and not s.legacy_s16 else self.allies
            old = D('5') if s.video_max_abilities else D('4.1')
            pct = self.ability_value(BERISA,EFFECT['berisa_fc'],old)
            self.emit('berisa_fc',BERISA,percent=pct,timing=s.berisa_fc_timing,targets=tuple(self.active(targets)))
            for j in self.active(targets):
                self.percent(j,pct,BERISA)

    def add_fullness(self,n,source):
        self.fullness = min(10,max(0,self.fullness+n))
        self.emit('fullness',FORT,source=source,amount=n,held=self.fullness)

    def impact_spent(self,i):
        pass  # Damage effects are supplied by Fight.

    def attack(self,i,info,slot,cost):
        if not self.present(i):
            self.emit('fc_skip',i,chain=info['chain'])
            return
        m = self.m[i]
        roster = info['roster']
        if self.s.all_characters and i==FORT:
            if self.fullness<5:
                return
            self.add_fullness(-5,'fc')
        c = self.consumption(i,roster)
        checks = {n:m.held>=n for k,n,spend in gates(i) if not spend and k==self.kind(i)}
        ev = self.emit('fc_attack',i,**info,slot=slot,checks=checks,gauge=m.gauge,
                       passion_total=sum(self.m[j].held for j in roster if self.kind(j)==PASSION),**c)
        m.fc.append(ev)
        self.hits_for(i,ev)
        with self.drawing(i,ev.kind,ev.details.get("draw_index")):
            if c['base']:
                m.held -= c['used']
                if c['nullified']:
                    self.protected.remove(i)
                m.consumption.append(self.emit('consume',i,chain=info['chain'],left=m.held,**c))
                if self.s.all_characters and c['used'] and KAT in self.m and self.present(KAT):
                    self.katel_pending = True
                    self.impact_spent(i)
                if c['used'] and FLARE in self.m and i!=FLARE:
                    self.supply(FLARE,352)
                    if self.s.procs and self.present(FLARE):
                        self.trials.trigger(FLARE,'red')
                if self.s.gear_rules=='reviewed' and 'consume' not in self.s.gear_off and c['qualified']:
                    # §17 E52·E60·E91·E129·E163·E177: the wearer's actual successful spend,
                    # also when 608 protection waives the deduction.
                    for name,o in self.out.owners.items():
                        if o==i and name!=DRESS and GEAR[name]['trigger']=='consume':
                            self.consume_gear(i,name,used=c['used'],protected=c['nullified'])
            if i==DIANA or i==LUCITA and c['held']>=5:
                if self.timing16_enabled(i):
                    self.at_skill_clip(ev,'1.2333' if i==DIANA else '4.2333',self.chain_rate,i)
                else:
                    self.chain_rate(i)
            self.cast_skill(i,True,c['held'],c['qualified'],ev)
            if i==GEMMA:
                self.mana(i,value(r'マナを【([\d.]+)】',self.w[i].chain),'refund')
            if i==CHIHIRO:
                wind = self.rules['wind']
                extra = c['qualified'] and (not self.s.extra_requires_ten or c['used']>=wind['extraAtImpactCost'])
                refund = wind['refund']+wind['extraRefund']*extra
                self.mana(i,refund if self.s.free_front_refund else min(cost,refund),'refund')
            if i==AQUA and self.blue and c['held']>=self.rules['wind']['discount']['minPassion']:
                self.blue = False
                self.discount = self.rules['wind']['discount']['nextFront']
                self.emit('blue_used',i,discount=self.discount)
            if i==PICO and c['qualified']:
                if self.timing16_enabled(i):
                    self.at_skill_clip(ev,'3.4167',self.grant_protection,i)
                else:
                    self.grant_protection(i)

    def crystal(self,lane,info,begin=None):
        gem = info['gem']
        if not self.s.legacy_s16 and gem in ('붕괴','허공'):
            info=dict(info,hit_offsets=tuple(map(D,CRYSTAL_TIMES)),debuff_offset=D('3.333'))
        if self.separate:
            info = dict(info,draw_crystal=(lane,self.ordinal('crystal',lane,gem)))
        self.emit('crystal',lane,**info)
        rule = self.rules['fc']['crystals'][gem]
        if lane=='assist' and (self.s.procs or self.trials.track_healing):
            with self.drawing('assist',info.get('draw_crystal')):
                self.trials.heal('assist',self.field)
        if lane!='assist' and not self.s.debuff_first:
            if self.stopped and 'hit_offsets' in info:
                # One decision record per crystal, six ordered strikes even without delays.
                self.emit('crystal_hit',lane,split_strikes=True,**info)
                for index,offset in enumerate(info['hit_offsets']):
                    if begin is not None:
                        self.flush_hits(begin+offset,inclusive=True)
                    self.emit('crystal_strike',lane,rank_index=index,**info)
                if begin is not None:
                    self.flush_hits(begin+info['debuff_offset'],inclusive=True)
            else:
                if begin is not None and gem=='열풍':
                    self.flush_hits(begin+D('1.4167'),inclusive=True)
                self.emit('crystal_hit',lane,**info)
        if 'bonus' in rule:
            self.effect(gem,lane,rule['bonus']['seconds'],**info)
        elif gem=='열풍' and info['count']:
            self.effect(gem,lane,15,**info)
            self.trials.until['wind'] = self.now+15
        if lane!='assist' and self.s.debuff_first:
            self.emit('crystal_hit',lane,**info)

    def wake(self):
        pass

    def pause_video(self,reason,duration):
        # Skip [start,end) on the existing video grid. Never advance combat time.
        start = self.now+self.video_offset
        self.video_offset += number(duration)
        end = self.now+self.video_offset
        skipped = 0
        while self.next_tick<end:
            self.next_tick += self.period
            skipped += 1
        self.emit('video_pause',reason,start=start,end=end,skipped=skipped)

    def run(self):
        continuous = self.s.natural in ('video','flat')
        while self.q or self.ticking:
            if self.ticking and (not self.q or self.next_tick-self.video_offset<self.q[0][0]):
                self.at(self.next_tick-self.video_offset,5,self.wake)
                if not self.q:  # at() rejected the tick beyond the selected fight boundary
                    break
            if continuous and self.now<self.q[0][0]:
                rate = D('.1' if self.s.natural=='flat' or self.now>=60 else '.075' if self.now>=30 else '.05')
                dt = self.q[0][0]-self.now
                # Re-evaluate exactly at a cost/threshold crossing between events.
                prices = [number(self.cost(k)) for k,v in self.p.gems().items() if v]
                delta = min((x-self.out.mana for x in prices+[D(8),CAP] if x>self.out.mana),default=CAP)
                amount = rate*dt
                if amount>delta and self.now<self.now+delta/rate<self.q[0][0]:
                    self.at(self.now+delta/rate,1,self.wake)
                    amount = delta
                self.now = self.q[0][0]
                self.mana('clock',amount,'natural')
            self.now = self.q[0][0]
            before = self.s.fc_before_cast and not self.ticking
            while self.q and self.q[0][0]==self.now:
                if before and self.q[0][1]==4:
                    before = False
                    lane = self.choose()
                    if lane:
                        self.press(lane)
                _,_,_,fn,args = heapq.heappop(self.q)
                fn(*args)
            if self.now==self.end and not self.s.include_end:
                break  # cleanup events at end are not a decision point
            if self.ticking:
                if self.next_tick!=self.now+self.video_offset:
                    continue
                self.emit('auto_tick','clock',video=self.next_tick,balance=self.out.mana)
                self.next_tick += self.period
            lane = self.choose()
            if lane:
                self.press(lane)
                if self.ticking and self.s.time_stop:
                    duration=self.fc_duration if self.s.timing=='asset' else getattr(self.s,lane+'_pause')
                    self.pause_video(lane,duration)
        return self.out


def simulate(party: Party, scenario: Scenario = Scenario(), *, seed=0) -> Timeline:
    if scenario.db_effects:
        return Clock(party,scenario,seed).run()
    if scenario.all_characters and any(i in party.ids for i in (CHI,KAT,MAG,FAR,FORT)):
        # These resource events depend on actual crit, buff and servant callbacks.
        from combat import Fight
        return Fight(party,scenario,seed).run()
    return Clock(party,scenario,seed).run()

