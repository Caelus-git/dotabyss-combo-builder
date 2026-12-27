"""S6 diagnostic battles. Shared SP46 AI/geometry, isolated actor scheduler."""
from collections import Counter,defaultdict
from dataclasses import dataclass,replace
from decimal import Decimal as D
from functools import lru_cache
from heapq import heappop,heappush
from time import perf_counter

from inputs import Party,number
from db_contract import StateEvents,end_window,enemy_attack,validate,pre_battle
from profiles import account,bind,digest,require,Unsupported,resolve,participants
from effect_ir import Channels,STACKS
from db_clips import clips,normal_data
from status_effects import Landing,Streams,resistance
from party_sim import Timeline,Member,Clock
import combat
from sp46 import Assumptions,Patterns,PATTERNS
from spatial import Spatial
from burn import Burn
from foes import Foes,with_void
from crystal import Enemy,Battle
from draws import Draws


BLESS = (50,100,160,230,310,400)   # per mille of max HP by faith, HitRecoverSkillClip of Appeal001A and Appeal001B


@dataclass(frozen=True)
class Receipt:
    """External replay of an already selected branch and delivered target, in battle time."""
    time: D
    owner: str
    target: tuple
    parent: tuple
    hit: bool
    damage: int
    avoid: int | None = None


@lru_cache(None)
def default_account():
    return account()


def prepare(team,ref=None,tracked_gear=None):
    """tracked_gear: the items out of gear_runtime.TRACKED and OWNABLE that the user ticked, None = OWNABLE. Everything
    else recommended is owned."""
    ref = default_account() if ref is None else ref
    roster = resolve(ref)
    require(set(team.ids)<=roster.keys(),'unowned')
    front = participants(ref,team.ids,'front') if team.wind else ()
    from gear_runtime import OWNABLE,TRACKED,canonical,default_pool,tracked_items
    tracked = tracked_items(OWNABLE if tracked_gear is None else tracked_gear)
    explicit = getattr(team,'holders',None)
    pool = getattr(team,'owned_uniques',None)
    if pool is None:
        pool = default_pool([roster[i] for i in team.ids],tracked) if explicit is None else tuple(dict.fromkeys(n for n,_ in explicit))
    given = [n for n in map(canonical,pool if explicit is None else (n for n,_ in explicit)) if n in TRACKED]
    require(len(set(given))==len(given),'one copy of a tracked item',given)
    p = Party(team.front,team.back,team.assist,front,team.back[:4],(),
              '열풍' if front else None,team.crystal,pool,False,explicit,db_account=ref)
    bind(p,ref)
    return p,ref


def construct(cls,p,s,seed=0,*args,**kw):
    from boss_scenario import BossFight,PatternCombat
    t = perf_counter()
    profiles,key = bind(p,s.profile_ref)
    if cls in (BossFight,PatternCombat):
        pattern = args[0] if args else kw.pop('pattern')
        require(pattern in PATTERNS,'pattern')
        cfg = args[1] if len(args)>1 else kw.pop('cfg',Assumptions())
        opt = args[2] if len(args)>2 else kw.pop('opt',combat.Options())
        require(len(args)<=3 and s.spatial and not cfg.attack_period,'pattern arguments')
    else:
        require(cls in (Clock,combat.Fight) and len(args)<=1,'legacy subclass',cls)
        pattern,cfg = None,Assumptions(summons=False)
        opt = args[0] if args else kw.pop('opt',combat.Options())
    require(not kw and not s.debuff_resist and s.level==100,'unconverted scenario')
    require(s.rank==1,'rank is an OFF input, use db_rank',s.rank)
    if s.boss_tab:
        from boss_tab import tab_inputs
        require(bool(pattern) and cfg==Assumptions(),'boss_tab needs a boss and no other assumptions')
        s,cfg = tab_inputs(s,pattern)
    # Every body and add of the six patterns has unit type 1101 or 0 (m_enemies), none is ore (s6/audit_ore.csv).
    require(not (pattern and s.db_ore),'no MineEnemy in the SP46 patterns')
    records,gear = validate(p,s,opt,pattern)
    from db_geometry import snapshot
    geometry = snapshot() if pattern else None
    if s.boss_tab:
        from boss_tab import tab_geometry
        geometry = tab_geometry(geometry,pattern,s.boss_level)
    pairs = assign(p,s,{a.id:a for a in profiles},pattern)
    simulation,script = Simulation,None
    if s.db_boss_buffs:
        from boss_buffs import BossBuffs,table,variant
        require(bool(pattern),'db_boss_buffs needs an SP46 pattern')
        simulation,script = variant(BossBuffs,Simulation),table()
    attack = enemy_attack(s,pattern)
    if attack:
        from boss_buffs import table,variant
        from incoming import Incoming,stands
        simulation,script = variant(Incoming,*((BossBuffs,) if s.db_boss_buffs else ()),Simulation),(table(),stands())
    # The key of a fight without the switch stays what it was.
    place = ()
    if pattern and s.db_fc_place:
        from fc_place import ranges,stands as places
        place = (s.db_fc_place,ranges(),places())
    if 'hate_first' in s.aim_rules:
        from fc_place import normal_ranges
        place = (*place,normal_ranges())
    if s.gear2:
        place = (*place,'gear2')
    if s.cast_safe:
        place = (*place,'cast_safe',tuple(sorted(s.cast_safe)))
    if s.hit_rules:
        place = (*place,'hit_rules',tuple(sorted(s.hit_rules)))
    if s.heal_atk:
        place = (*place,'heal_atk')
    if s.crest_stats:
        place = (*place,'crest_stats')
    if s.foe_rules:
        place = (*place,'foe_rules',tuple(sorted(s.foe_rules)))
    if s.burn_hurt:
        place = (*place,'burn_hurt',s.burn_hurt)
    if s.aim_rules:
        place = (*place,'aim_rules',tuple(sorted(s.aim_rules)))
    if 'aerial' in s.aim_rules:
        from spatial import aerial_print
        place = (*place,aerial_print())
    if s.bond:
        from bond import fingerprint as bond_print
        place = (*place,'bond',s.bond,bond_print())
    if s.armour:
        from wear import fingerprint as armour_print
        place = (*place,'armour',armour_print())
    from main_rules import MainRules,switches,fingerprint as main_print
    if pattern and not s.boss_tab and switches(s):
        from boss_buffs import BossBuffs,variant
        from incoming import Incoming
        from late_death import LateDeath
        from tab_walk import TabWalk
        simulation = variant(*((TabWalk,) if s.tab_walk else ()),*((LateDeath,) if s.late_death else ()),MainRules,
                             *((Incoming,) if attack else ()),*((BossBuffs,) if s.db_boss_buffs else ()),Simulation)
        place = (*place,'main_rules',switches(s),main_print())
    if s.boss_tab:
        from boss_tab import BossTab,fingerprint,level_print
        from tab_walk import TabWalk
        from late_death import LateDeath
        from jam import Jam
        simulation = variant(*((TabWalk,) if s.tab_walk else ()),*((LateDeath,) if s.late_death else ()),*((Jam,) if s.jam else ()),BossTab,Incoming,BossBuffs,Simulation)
        place = (*place,'boss_tab',s.boss_tab,fingerprint(),*(('tab_strength',s.tab_strength) if s.tab_strength!=1000 else ()),
                 *(('tab_hand',s.tab_hand) if s.tab_hand else ()),*(('tab_walk',) if s.tab_walk else ()),*(('late_death',s.late_death) if s.late_death else ()),
                 *(('kill_mana',) if s.kill_mana else ()),*(('jam',) if s.jam else ()),*(('boss_level',s.boss_level,level_print()) if s.boss_level is not None else ()))
    return simulation(p,s,seed,pattern,cfg,opt,profiles,records,gear,geometry,pairs,
                      digest(key,s,s.db_entry_cleanse,s.db_update_hz,s.synthetic_ep,s.db_humena_dodge,s.dodge_rules,s.db_enemy_traits,s.db_assist_bonus,s.db_break_mana,
                             s.db_building,s.db_armor,s.db_rank,s.db_ore,pre_battle(s,pattern),s.db_orb_delay,s.db_boss_buffs,attack,s.db_standing,s.db_heal_follow,end_window(s,pattern),script,tuple(crystal_hits().items()),seed,pattern,cfg,opt,records,pairs,
                             geometry.digest if geometry else None,*place),perf_counter()-t)


def body_resistance(s,pattern):
    if s.boss_tab:
        from boss_tab import resist
        return resist(pattern,s.boss_level)
    return resistance(pattern) if pattern else s.synthetic_ep


def replay(team,scenario,seed,ref,pattern=None,expected=None,opt=combat.Options(),receipts=()):
    from boss_scenario import BossFight
    p,_ = prepare(team,ref)
    s = replace(scenario,db_effects=True,profile_ref=ref)
    f = BossFight(p,s,seed,pattern,opt=opt) if pattern else combat.Fight(p,s,seed,opt)
    f.schedule_receipts(receipts)
    require(expected is None or expected==f.key,'stale replay')
    return f.finish()


from clip_dispatch import Dispatch


from skill_runtime import Skills,crystal_hits


from gear_runtime import Equipment,assign


class Simulation(Equipment,Skills,Dispatch,StateEvents,Burn,Foes,Spatial,Patterns):
    rankable = member_hits = False
    # Clip seconds: Starvoice 4.483 s and Wishonastar 3.983 s into the action, Pulsation 8.583 s
    # (the players break the barrier at an unknown moment of its 9 s). Surviving pays at the end of the action.
    resonance_times = (24.316,19.816,24.816)
    pulsation_times = (38.75,32.25)

    def __init__(self,p,s,seed,pattern,cfg,opt,profiles,records,gear,geometry,pairs,key,elapsed):
        if geometry is not None:
            self.space_db,self.space_moves = geometry.db,geometry.moves
            self.space_data,self.space_skills = geometry.data,geometry.skills
        t = perf_counter()
        self.key,self.p,self.s,self.pattern,self.cfg,self.opt = key,p,s,pattern,cfg,opt
        self.counters = Counter(bind_us=round(elapsed*1e6),legacy_writes=0)
        self.trace,self.audit_log = [],None
        self.receipts = {}
        self.receipt_keys = set()
        self.streams = Streams(seed,self.counters)
        self.streams.update_rate = (s.db_update_hz,s.speed)
        self.entry_time = None
        self.entry_queued = False
        self.lost = None  # battle time of a defeat (incoming.py)
        self.combat_rng = Draws('combat/'+str(seed),True)
        self.channels = Channels(profiles,self.streams)
        self.channels.crest_stats = s.crest_stats
        self.channels.hp_link = 'hp_link' in s.foe_rules
        self.petrified = {}                           # foes.py: add -> (key, number, action, args) that waits
        self.scorched = {}                            # burn.py: enemy key -> number of its last burn
        if s.bond:
            from bond import gains
            self.channels.bond = gains(self.channels.profiles,s.bond)
        self.counters['subscriptions'] = len(self.channels.effects)+len(self.channels.start)
        self.now,self.q,self.done = D(0),[],False
        self.timer_origin = -pre_battle(s,pattern)
        self.orb_delay = number(s.db_orb_delay)/number(s.speed)
        self.out = Timeline(p,s,{}, {i:Member() for i in p.ids},seed,mana=number(s.start_mana))
        self.out.profile_digest = key
        self.out.profiles = tuple((a.id,a.stage,a.skill,tuple((b.slot,b.tier,b.level,b.state)
                                    for b in a.slots),a.digest) for a in profiles)
        self.out.rankable = False
        self.m = self.out.members
        # The fight itself never knows its length: only the score and the last AUTO press look at these.
        self.fade,self.limit = end_window(s,pattern)
        self.totals = Counter(boss=0,total=0,boss_at_length=0,total_at_length=0)
        self.after_fade = Counter()
        self.adds,self.generations,self.live = {},{0:0},(0,)
        self.enemy_max,self.enemy_hp = {0:cfg.line},{0:cfg.line}
        self.phase = self.faith = self.satiety = self.hellfire = 0
        self.resonance,self.waiting,self.hold = cfg.resonance or 10*(pattern=='혜성'),False,None   # 50009 Lv2 starts at 10
        if cfg.barrier_survives:
            self.pulsation_times = Patterns.pulsation_times
        self.observe_hit = False
        self.reduction = 0
        self.enemies = {0:Landing((pattern,'body'),body_resistance(s,pattern),
                         self.streams,Enemy('boss',number(s.defense)))}
        self.gauge = normal_data()
        self.dynamic = False
        self.field = p.front+p.back
        self.heal_counts = defaultdict(Counter)
        self.heal_points,self.heal_coeff = Counter(),Counter()
        self.heal_seen = set()
        if not pattern and s.enemy in ('multi3','boss_adds'):
            import waves
            self.end = number(s.seconds)
            self.field = p.front+p.back
            waves.schedule(self)
            if self.dynamic:
                self.enemies.clear()
                self.enemy_hp.clear()
                self.enemy_max.clear()
                if s.enemy=='boss_adds':
                    # Execute only the reserved boss spawn before StartBattle.
                    slot = next(ev for ev in self.q if ev[3]==self.spawn and ev[4][0]==0)
                    self.q.remove(slot)
                    from heapq import heapify
                    heapify(self.q)
                    self.spawn(*slot[4])
        if not pattern and s.enemy=='multi3' and not self.dynamic:
            self.live = (0,1,2)
            for j in (1,2):
                self.enemies[j] = Landing(('synthetic',j),s.synthetic_ep,self.streams,
                                          Enemy(str(j),number(s.defense)))
                self.enemy_hp[j] = self.enemy_max[j] = cfg.line
        from db_coverage import missing
        self.issues = [issue for a in profiles for issue in missing(a,s.db_humena_dodge,s.dodge_rules)]
        self.gear = gear
        self.out.equipment_inputs = records
        self.issues.extend((i,'gear',status,reason) for i,_,_,status,reason in records)
        self.init_state()
        self.init_actions(profiles)
        self.init_skills(profiles)
        self.bind_equipment(pairs)
        self.enemy_traits = {row[0]:row[1:] for row in s.db_enemy_traits}
        self.filtered = {}
        for a,i,n,k,v in self.channels.effects:
            if type(k) is tuple and k[0]==41:
                self.filtered.setdefault(i,set()).add(k)
                if self.dynamic or self.pattern or any(len(self.enemy_traits.get(e.key,()))<=k[1]
                                                      for e in self.enemies.values()):
                    self.issues.append((a,n.key,'미확인','enemy traits required per generation / missing = no bonus'))

        self.index_listeners()
        self.counters['prepare_us'] = round((perf_counter()-t)*1e6)

    def matchup(self,i,j):
        """(weak, resistance 0..1) of enemy slot j against a hit of member i. The main cards have no element."""
        return bool(self.s.weak and self.s.weak[j]),0

    def outgoing(self,i,b,e):
        value = b[41]
        if i in self.filtered:
            traits = self.enemy_traits.get(e.key)
            if traits:
                for k in self.filtered[i]:
                    if len(traits)>k[1] and traits[k[1]]&k[2]:
                        value = max(value,b[k])
        return value

    def audit(self,op,source,event,target,result):
        if self.audit_log is not None:
            require(op in ('skill','assist_special','draw','queue','hit','mana','stack','charge','receive','normal','fire')
                    and source and event is not None,'legacy or untagged write')
            self.audit_log.append(('dbfx','Simulation',op,source,event,target,result))

    def watch(self):
        self.audit_log = []
        self.streams.audit = self.audit
        return self.audit_log

    _pose_stamp = _candidate_stamp = None
    member_ep = (0,)*6                       # ailment resistance that every member has

    def pose(self):
        stamp = (self.now,self.boss_origin,self.boss_motion,self.move_start)
        if stamp!=self._pose_stamp:
            self._pose_cache = Spatial.pose(self)
            self._pose_stamp = stamp
        return self._pose_cache

    def candidates(self):
        if not self.adds:
            return self.live
        stamp = (self.now,self.live,self.pose())
        if stamp!=self._candidate_stamp:
            self._candidate_cache = Spatial.candidates(self)
            self._candidate_stamp = stamp
        return self._candidate_cache

    def point(self,n):
        if not self.pattern:
            # Synthetic lanes: three one-metre bodies spaced 1.5 m apart.
            return (3+1.5*n,0.)
        entry = self.point_cache.get(n)
        if entry and entry[0]==self.now:
            return entry[1]
        point = self.advance_point(n) if n else self.pose()[:2]
        self.point_cache[n] = self.now,point
        return point

    def ordinal(self,*key):
        return self.streams.ordinal(*key)

    def at(self,t,priority,fn,*args):
        if getattr(fn,'__self__',None) is not self or fn.__module__ not in ('db_contract','db_engine','skill_runtime','clip_dispatch','summons','subscriptions','sp46','spatial','gear_runtime','boss_buffs','incoming','fc_place','boss_tab','tab_walk','late_death','jam','main_rules','burn','foes'):
            self.counters['legacy_writes'] += 1
            raise Unsupported(('legacy reservation',fn))
        n = self.counters['scheduled']
        self.counters['scheduled'] = n+1
        if self.audit_log is not None:
            self.audit('queue',fn.__qualname__,n,None,t)
        heappush(self.q,(t if type(t) is D and t.is_finite() else number(t),priority,n,fn,args))

    def spawn(self,slot,serial,row,enemy):
        # Other slots can interleave differently in a paired wave. Keep serial for
        # schedule validation only and allocate random identities within each slot.
        key = ('wave',slot,self.ordinal('wave',slot),row)
        self.generations[slot] = serial
        self.enemies[slot] = Landing(key,self.s.synthetic_ep,self.streams,
                                     Enemy(enemy if row is None else str(slot),number(self.s.defense)))
        self.enemy_hp[slot] = self.enemy_max[slot] = self.cfg.line
        self.live = tuple(sorted((*self.live,slot)))
        self.emit_db('spawn',slot,serial=serial,row=row,enemy=enemy,alive=self.live)

    def defeat(self,slot,serial,row,enemy,energy,killer):
        require(self.generations[slot]==serial,'stale wave death')
        key = self.enemy_key(slot)
        self.live = tuple(j for j in self.live if j!=slot)
        del self.generations[slot],self.enemies[slot],self.enemy_hp[slot],self.enemy_max[slot]
        # A scheduled wave death does not identify a DestroyEnemy beneficiary.
        self.emit_db('death',slot,serial=serial,row=row,enemy=enemy,energy=energy,
                     killer=killer,proxy=False,alive=self.live)
        self.kill_notice(killer,('death',key))
        if self.s.enemy_drops and energy:
            self.at(self.now+number(self.s.drop_delay),1,self.mana_delta,'clock',D(energy)/1000,'enemy_drop')

    def enemy_key(self,n):
        return self.enemies[n].key

    def foe_state(self,e):
        """DEF side of an enemy for a hit now. boss_buffs.BossBuffs adds what the boss gives itself."""
        state = e.damage_state(self.now)
        return with_void(state,1) if 'stone' in self.s.foe_rules and e.active(3,self.now) else state

    def charmed(self,n):
        return self.enemies[n].active(5,self.now)

    def pulsation(self):
        # TryDecreaseResonance: stack x (100-50) / 100, floored. sp46 takes one more from an even count.
        self.resonate(50 if self.cfg.barrier_survives else self.resonance//2-self.resonance)

    def note(self,event,**args):
        self.trace.append((self.now,event,args))

    def set_fire(self,stacks):
        self.hellfire = min(10,stacks)
        if self.cfg.reactions:
            self.audit('fire','SP46',self.now,0,self.hellfire)
            self.enemies[0].fire = self.hellfire

    def create(self,key,roster):
        for j,enemy in enumerate(roster):
            n = 1
            while n in self.adds:
                n += 1
            self.adds[n] = enemy
            self.generations[n] = self.ordinal('epoch',n)
            self.enemies[n] = Landing((*key,j),resistance(self.pattern,True),self.streams,
                                      Enemy(str(n),number(self.s.defense)))
            self.place(key,j,n,enemy)
            hp = self.cfg.add
            if self.cfg.one_strong:
                hp += hp//2*(len(roster)-1) if not j else -(hp//2)
            self.enemy_max[n] = self.enemy_hp[n] = hp
        self.live = tuple(self.adds)+((0,) if 0 in self.generations else ())
        self.note('spawn',key=key,count=len(roster))

    def remove_add(self,n,reason,*args):
        self._candidate_stamp = None
        del self.adds[n],self.generations[n],self.enemies[n]
        self.live = tuple(j for j in self.live if j!=n)
        if reason=='kill':
            self.check_clear()

    def give(self,who,code,source,v):
        require((who,code,source)==(['boss'],52,'absorb'),'unexpected legacy grant')
        self.reduction = v if self.s.db_boss_buffs else 0      # a stat change of the boss: not in the main cards

    def appeal(self,kind):
        if self.cfg.reactions and self.live:
            self.later(5,self.bless,kind,self.faith)

    def bless(self,kind,level):
        for n in self.blessed_ids(kind,level):
            self.heal_enemy(n,BLESS[level])

    def blessed_ids(self,kind,level):
        """Appeal001A: 1 + faith with the lowest HP ratio, Appeal001B: all. containSelf 0 on both checks leaves the boss out."""
        ids = sorted((n for n in self.live if n),key=lambda n:self.enemy_hp[n]/self.enemy_max[n])
        return ids[:1+level] if kind=='A' else ids

    def heal_enemy(self,n,rate):
        hp = self.enemy_max[n]
        self.enemy_hp[n] = min(hp,self.enemy_hp[n]+hp*rate//1000)

    def schedule_receipts(self,receipts):
        require(not self.done and not self.receipt_keys,'one replay input per fight')
        batch = tuple(receipts)
        if not batch:
            return
        self.key = self.out.profile_digest = digest(self.key,batch)
        for row in batch:
            require(isinstance(row,Receipt) and row.owner in clips() and row.time>=0
                    and row.parent and row.target and type(row.hit) is bool,'receipt',row)
            k = (row.owner,row.parent,row.target)
            require(k not in self.receipt_keys,'duplicate receipt',k)
            self.receipt_keys.add(k)
            self.at(row.time,4,self.deliver,row)

    def deliver(self,row):
        n = next((j for j in self.live if self.enemy_key(j)==row.target),None)
        k = (row.owner,row.parent,row.target)
        if n is None or int(row.owner.split('/')[0]) not in self.channels.present:
            self.counters['cancelled'] += 1
            self.receipts[k] = 'absent'
            return
        self.receipts[k] = self.receive(row.owner,n,row.parent,hit=row.hit,damage=row.damage,avoid=row.avoid)

    def receive(self,owner,n,event,*,hit,damage,avoid=None):
        c = clips()[owner]
        i = int(owner.split('/')[0])
        require(n in self.live and i in self.channels.present,'inactive receipt')
        result = c.receive(self.channels.profiles[i],self.enemies[n],self.now,event,
                           self.channels.values[i],hit=hit,damage=damage,avoid=avoid)
        self.audit('receive',c.key,event,self.enemy_key(n),result)
        return result

    def start_effect(self,item):
        a,i,node,k,v = item
        if i not in self.channels.present or a not in self.channels.present:
            return
        if k=='mana':
            self.mana_orb(a,self.gear_mana(i,v),node.key)
            return
        if k=='charge':
            if i not in self.gauge:
                self.issues.append((i,node.key,'excluded','no_action_20 / no gauge'))
                return
            base = self.gauge[i]*v//1000
            value = D(base)*(1000+self.channels.stats(i)['efficiency'])/1000
            self.m[i].gauge += value*(1000+self.channels.bond[i][2])/1000 if self.channels.bond else value
        else:
            require(k in STACKS,k)
            self.stack(i,k,v,node.key,('start',node.key),a,node.effect)
            self.m[i].held = sum(self.channels.stacks[i,j] for j in STACKS[:2])
        self.audit('stack' if k in STACKS else k,node.key,self.now,i,v)

    def periodic(self,item,index=1):
        # First eligible 60 Hz step strictly after the cumulative threshold.
        frames = index*item[2].period*60//1000+1
        self.at(self.timer_origin+D(frames)/60,1,self.pay_periodic,item,index)

    def pay_periodic(self,item,index):
        self.start_effect(item)
        self.periodic(item,index+1)

    def expire(self,item):
        self.channels.effects.remove(item)
        self.channels.refresh()

    def score(self,name,value):
        """Mean of the running total over the window: damage at t counts in every end at or after t."""
        if self.now<=self.fade:
            self.totals[name] += value
        else:
            self.after_fade[name] += value*(self.limit-self.now)
        if self.now<=self.s.seconds:
            self.totals[name+'_at_length'] += value

    def credit_clip(self,n,value,actor=None,event=None):
        if n and not self.pattern:
            self.score('total',value)
            return
        self.score('total',min(value,self.enemy_hp[n]) if n else value)
        self.enemy_hp[n] -= value
        if value>0:
            self.crumble(n,event)
        if n:
            if self.enemy_hp[n]<=0:
                victim = self.enemy_key(n)
                self.remove_add(n,'kill')
                cause = ('death',victim,event)
                if actor:
                    self.notify_db('DestroyEnemy',actor,cause)
                self.notify_db('DeadEnemy',actor,cause)
        else:
            self.score('boss',value)
            self.body_lines()

    def body_lines(self):
        """What an emptied HP line of the boss starts."""
        if self.phase==1 and self.enemy_hp[0]<=0:
            self.enemy_hp[0] += self.cfg.line
            self.phase = 2
            self.at(self.now,.5,self.begin,2)
        if self.phase==2 and self.enemy_hp[0]<=0 and not self.entry_queued:
            self.entry_queued = True
            self.at(self.now,101,self.enter_line_three)
        if self.enemy_hp[0]<=0:
            # The assault body has its own pool, whose size is not modelled. Refill it
            # so that HP-ordered targeting does not read the clamped remainder.
            self.enemy_hp[0] = 1 if self.entry_time is None else self.cfg.line

    def before_battle(self):
        """Scene entry to 6:00. Only timers, their effects and running buffs move. Passive, quest-start and
        battle-start effects, natural mana, time charge, attacks, AUTO and the boss all begin at 0."""
        c = self.channels
        passive = list(c.effects)
        c.effects[:] = [x for x in passive if (getattr(x[2],'topic',None) or x[2].trigger[0])=='BuiltIn']
        c.refresh()
        self.now = self.timer_origin
        for item in c.start:
            if item[2].period:
                self.periodic(item)
        self.start_timers()
        while self.q and self.q[0][0]<0:
            self.now,_,_,fn,args = heappop(self.q)
            self.counters['executed'] += 1
            fn(*args)
        self.now = D(0)
        c.effects[:] = passive
        c.refresh()
        for tally in (self.heal_counts,self.heal_points,self.heal_coeff):
            tally.clear()  # nobody can lose HP before 0, so this healing protects nothing

    def run(self):
        if self.done:
            return self.out
        self.done = True
        if self.timer_origin:
            self.before_battle()
        if self.pattern:
            self.init_space()
            if self.pattern=='연옥':
                self.set_fire(self.cfg.hellfire)
            self.at(0,.5,self.begin,1)
        for item in self.channels.effects:
            if item[2].duration:
                self.at(D(item[2].duration)/1000,0,self.expire,item)
        for item in self.channels.start:
            if item[2].period:
                if not self.timer_origin:
                    self.periodic(item)
            else:
                self.start_effect(item)
        self.start_listeners()
        self.start_equipment()
        self.begin_actions()
        self.begin_skills()
        limit = self.limit
        while self.q and self.q[0][0]<=limit:
            self.now,_,_,fn,args = heappop(self.q)
            self.counters['executed'] += 1
            fn(*args)
        for side in (self.enemies,getattr(self,'inbound',{})):
            for state in side.values():
                state.advance(limit)
        self.counters['pending'] = len(self.q)
        self.counters['history_max'] = len(self.out.events)+len(self.trace)
        for name,value in self.after_fade.items():
            self.totals[name] += round(value/(limit-self.fade))
        self.totals['effective'] = self.totals['boss']
        return self.out

    def protection(self):
        minutes = float(self.limit)/60
        def score(ids):
            counts = {j:sum(self.heal_counts[i][j] for i in ids) for j in self.p.ids}
            points = sum(self.heal_points[i] for i in ids)
            return dict(received=counts,R=sum(counts[j] for j in self.field)/len(self.field)/minutes,
                        H=sum(self.heal_coeff[i] for i in ids),potential=points,H_per_minute=points/minutes)
        sources = sorted(set(self.p.ids).union(self.heal_counts,self.heal_points,self.heal_coeff))
        return dict(**score(sources),by_source={i:score((i,)) for i in sources})

    def finish(self):
        result = combat.Result(self.run(),Battle([e.enemy for e in self.enemies.values()]),[],
                               dict(self.totals),self.protection())
        result.rankable = False
        result.lost = self.lost
        result.gear_coverage = self.out.gear_coverage
        result.gear_policy = self.out.gear_policy
        result.cache_key = self.key
        result.counters = dict(self.counters)
        result.issues = tuple(self.issues)
        result.diagnostics = tuple(self.diagnostics)
        result.receipts = dict(self.receipts)
        return result
