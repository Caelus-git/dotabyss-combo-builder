"""Boss tab: the whole fight against one of five bosses. Scenario.boss_tab, default None = the main cards, no line of this file runs.

Line 1, line 2, the assault with its own HP, then line 3 with what the break left. Won = assault broken and line 3 emptied
while somebody of the field lives, within the time limit. A failed assault ends the fight, since it cannot be won any more.
Every value comes from boss_tab.json ({v, status, src}). Rules and evidence: ../party_sim/boss_tab/DESIGN_KO.md.
Element: factor of the hitter's element, matchup(). Facilities: statue, tune, ice trap. A frozen boss waits, moves and
charges at half speed, see the boss clock. States of the bosses: see act() and below. Unknown ones: 'missing' in the file.
"""
from dataclasses import replace
from decimal import Decimal as D
from functools import lru_cache
import hashlib
from heapq import heapify
import json
from pathlib import Path

from crystal import Enemy
from inputs import AIMS,FOE_RULES,number
from profiles import freeze,require
from sp46 import Assumptions,Patterns
from clip_dispatch import Dispatch
from skill_runtime import Skills
from spatial import body,travel

FILE,LEVELS = (Path(__file__).with_name(k) for k in ('boss_tab.json','boss_levels.json'))
ASSAULT,LAST = 3,4                     # self.phase after line 2
GROWS = 'hp','attack','defense','crit','crit_damage','combo'      # what the ratio of a summon skill multiplies
SAVE,FULL = 150,10                     # manual play: the hand saves from this per mille of line 2 on, but presses at this mana


@lru_cache(None)
def table():
    return freeze(json.loads(FILE.read_bytes()))


@lru_cache(None)
def fingerprint():
    return hashlib.sha256(FILE.read_bytes()).hexdigest()


def bosses():
    return tuple(k for k,v in table().items() if 'instance' in v)


@lru_cache(None)
def level_table():
    return freeze(json.loads(LEVELS.read_bytes()))


@lru_cache(None)
def level_print():
    return hashlib.sha256(LEVELS.read_bytes()).hexdigest()


def levels(pattern):
    """The levels of one boss, the first is that of boss_tab.json. Below it: main story VERY HARD (빙하 66, 기아 71, 천사 76, 연옥 96; 혜성 106 is the first)."""
    x = level_table()[pattern]
    return x['level'],*map(int,x['levels'])


@lru_cache(None)
def level_boss(pattern,level):
    require(level in levels(pattern),'level of the boss',pattern,level)
    b,x = table()[pattern],level_table()[pattern]['levels'].get(str(level))
    return b if x is None else freeze({**b,**{k:x[k] for k in ('instance','commands','adds','soul') if k in x},'values':{**b['values'],**x['values']}})


def boss_data(pattern,level=None):
    """One boss of boss_tab.json with the values of the level. None = as in the file."""
    return table()[pattern] if level is None else level_boss(pattern,level)


@lru_cache(None)
def values(pattern,level=None):
    """name -> value of one boss, the common ones included."""
    return freeze({k:x['v'] for k,x in (*table()['common'].items(),*boss_data(pattern,level)['values'].items())})


@lru_cache(None)
def element_factor(pattern,enemy,element,level=None):
    """(weak, resistance) of the body (enemy None) or an add against element 1 none, 2 fire, 3 water, 4 earth, 5 light, 6 dark."""
    b = boss_data(pattern,level)
    if enemy is None:
        weak,res = (b['values'][k]['v'] for k in ('element_weak','element_resist'))
    else:
        weak,res = (b['adds'][str(enemy)][k] for k in ('element_weak','element_resist'))
    return element>1 and bool(weak[element-2]),res[element-2 if element>1 else 5]/1000


def weak_mask(weak):
    return sum(1<<k+2 for k,x in enumerate(weak) if x)


def resist(pattern,level=None):
    return values(pattern,level)['ailment_resist']


def tab_inputs(s,pattern):
    """The scenario and assumptions that the fight really uses. Length, miasma, DEF and the boss's states are not free."""
    require(pattern in bosses(),'boss_tab pattern',pattern)
    require(s.db_incoming is None,'boss_tab owns the enemy ATK')
    v = values(pattern,s.boss_level)
    off = s.boss_tab if type(s.boss_tab) is tuple else ()
    require(pattern not in v['melody_only'] or 'diagnosis' in off or not {'tune','facilities'}&set(off),
            'boss_tab without the melody: its ailments are not modelled',pattern)
    return (replace(s,seconds=v['time_limit'],db_end_window=0,miasma=v['miasma'],defense=v['defense'][0],db_boss_buffs=True),
            Assumptions(line=v['line_hp'],hellfire=v.get('start_hellfire',0),resonance=v.get('start_resonance',0)))


def tab_geometry(g,pattern,level=None):
    """Same positions and moves, with the instance, the rosters and the adds of this level."""
    b = boss_data(pattern,level)
    enemies = dict(g.db['enemies'])
    asset,speed,_ = enemies[str(g.data[pattern]['instance'])]
    enemies[str(b['instance'])] = (asset,speed,b['values']['attack']['v'][0])
    for i,x in b['adds'].items():
        enemies[i] = (x['body'],x['speed'],x['attack'])
    data = {**g.data,pattern:{**g.data[pattern],'instance':b['instance'],'commands':b['commands']}}
    return replace(g,digest=hashlib.sha256((g.digest+fingerprint()+(f'{level}{level_print()}' if level is not None else '')).encode()).hexdigest(),
                   db=freeze({**g.db,'enemies':enemies}),data=freeze(data))


def script(pattern,phase):
    from boss_buffs import table as actions
    return actions()['scripts'][f'{pattern}/{phase}']


def sec(x):
    return D(str(x))


class BossTab:
    """First in the MRO, before Incoming, BossBuffs and Simulation."""
    def __init__(self,*args):
        self.fallen,self.won,self.broken,self.failed = [],None,None,None
        super().__init__(*args)
        if self.s.tab_strength!=1000:
            for i in self.p.ids:                      # the finished numbers of the party, rounded down
                for k in ('atk','defence','hp'):
                    self.channels.party[i][k] = self.channels.party[i][k]*self.s.tab_strength//1000
            self.channels._stats_cache.clear()
        self.tab,self.val = boss_data(self.pattern,self.s.boss_level),values(self.pattern,self.s.boss_level)
        self.faith = self.val.get('start_faith',0)
        self.soul = self.tab['soul']['v'] if 'soul' in self.tab else None
        self.moves_done,self.asleep,self.sleep_over = [],False,False
        self.break_queued = False
        off = self.s.boss_tab if type(self.s.boss_tab) is tuple else ()
        self.off = {*off,*(('statue','tune','trap') if 'facilities' in off else ())}
        self.placed = [k for k in self.val['facilities'] if k not in self.off]
        if 'tune' in self.placed:
            self.member_ep = (self.val['tune_resist'],)*6
        self.slow,self.pace = [],(False,D(0))
        body = self.enemies[0]
        land = body.status

        def status(k,*args,**kw):
            result = land(k,*args,**kw)
            if k==2 and result=='applied':
                self.retime()
            return result
        body.status = status
        self.enemy_traits[body.key] = (weak_mask(self.val['element_weak']),)
        self.dealt = self.absorbed = 0
        if self.s.tab_hand=='auto':
            self.by_hand = replace(self.s,mode='tap',tab_hand='')
        self.barrier,self.barriers = 0,[]             # what is left of 脈動, (start, seconds to the break or None)
        self.ticks = False                        # a tick of 701 is on its way to credit_clip
        self.starred,self.star_up = {},(D(0),0)       # member -> end of 星憧/星恐, (end, ATK per mille of Stardust)
        self.stopped = {}                             # member -> end of the running stop
        self.guards = []                              # (code, per mille, end) of damage cuts of the body, the highest counts
        self.ratios,self.grown = {},{}                # key of a summon skill -> its per mille, add -> its row times that

    # ---- the hand. Manual play decides once a second (poll), from what the screen shows: mana, HP line, assault, barrier
    def poll_chain(self):
        """tab_hand 'save'. From the start of the assault to the end, and while the barrier of 혜성 stands: one crystal at a time, as
        soon as it can be paid, no pairs. When little is left of line 2: only at full mana. Else as in the main cards.
        tab_hand 'auto'. AUTO presses, but in the same two times only the hand does, back crystals one at a time."""
        if self.s.tab_hand=='auto':
            if self.barrier or self.phase>=ASSAULT:
                if self.known() and self.cooldown<=self.now<self.limit:
                    self.press_by_hand()
                return
        elif self.s.tab_hand:
            if self.barrier or self.phase>=ASSAULT:
                if self.known() and self.cooldown<=self.now<self.limit and not (self.front_due and self.press_db('front')):
                    self.press_db('back')
                return
            if self.phase==2 and self.enemy_hp[0]*1000<=self.val['line_hp']*SAVE and self.out.mana<FULL:
                return
        super().poll_chain()

    def press_by_hand(self):
        """A back crystal pressed by the player while AUTO is on. AUTO waits for members in motion, the player does not.
        Nothing of it stays behind for AUTO: no second crystal of a pair, no front crystal that is due."""
        card,due,second = self.s,self.front_due,self.second
        self.s = self.by_hand
        self.press_db('back')
        self.s,self.front_due,self.second = card,due,second

    # ---- numbers of the stage: line 1, line 2, assault, line 3
    def staged(self,name):
        v = self.val
        return v['assault_'+name] if self.phase==ASSAULT else v[name][min(2,max(1,self.phase)-1)]

    def interval(self,phase):
        every = self.staged('interval')
        if self.pattern=='기아' and 'satiety' not in self.off:
            every = every*max(0,1000-self.val['satiety_interval']*self.satiety_now())/1000
        return every

    def matchup(self,i,j):
        if 'element' in self.off:
            return False,0
        return element_factor(self.pattern,self.adds[j] if j else None,self.channels.profiles[i].element,self.s.boss_level)

    def boss_force(self):
        """ATK, crit chance, crit damage. No random crit: the extra chance of satiety and absorption is paid as its mean."""
        v = self.val
        n = self.absorbed
        extra = (v['satiety_crit']*self.satiety_now() if self.pattern=='기아' else 0)+v['absorb_crit']*n
        damage = v['crit_damage']+v['absorb_crit_damage']*n
        attack = int(self.staged('attack')*v['attack_scale'])*(1000+self.enemy_up(0))//1000
        return int(attack*(1+min(1000,extra)/1000*(damage/1000-1))),v['boss_crit'],damage

    def add_row(self,n):
        return self.grown.get(n) or self.tab['adds'].get(str(self.adds[n]))

    def add_force(self,n):
        return int(self.add_row(n)['attack']*self.val['attack_scale'])

    def give(self,who,code,source,v):
        # sp46.check_clear counts in steps of .025. The cut is a HigherValue buff: a smaller second one changes nothing.
        self.absorbed = max(self.absorbed,round(v/.025))
        super().give(who,code,source,self.absorbed*self.val['absorb_taken']/1000)

    def body_defense(self):
        e = self.enemies[0]
        e.enemy.base,e._state = number(self.staged('defense')),None

    def pool(self,maximum,left):
        self.enemy_max[0],self.enemy_hp[0] = maximum,left
        self.body_defense()

    # ---- the group of the stage and the ratio of the summon skills
    def start_group(self):
        """It stands on the field when the fight starts and walks in. It counts for the cap of 12 and has no ratio."""
        roster = self.val['start_group']
        if roster and 'group' not in self.off:
            self.create((self.pattern,0,'intro',0,0),roster)

    def remove_add(self,n,reason,*args):
        """Killed: one orb of drop_energy / 1000, always below 1, no chance and no rounding. Withdrawn or absorbed: nothing (unknown)."""
        energy = self.add_row(n)['drop_energy'] if self.s.kill_mana and reason=='kill' else 0
        super().remove_add(n,reason,*args)
        if energy:
            self.mana_orb('clock',D(energy)/1000,'enemy_drop')

    def place(self,key,j,n,enemy):
        if key[2]!='intro':
            return super().place(key,j,n,enemy)
        v = self.val['start_place']
        x,z = v['x']+v['step']*j,float(v['z'][j%len(v['z'])])
        self.point_cache.pop(n,None)
        self.locations[n] = x,z,float(self.now)
        self.bodies[n] = body(enemy,self.space_db)
        return n,None,x,z

    def summon(self,cmd,kind='direct',r=None,delay=0):
        """The level of the boss is read when the skill starts, not when the minions appear."""
        v = self.val.get('summon_ratio')
        if v and kind=='skill' and cmd==v['cmd'] and 'growth' not in self.off:
            level = self.resonance//10 if v['by']=='resonance' else self.faith
            index = self.streams.indices.get(('summon',self.phase,kind,cmd),0)
            self.ratios[self.pattern,self.phase,kind,cmd,index] = v['ratio'][min(level,len(v['ratio'])-1)]
        super().summon(cmd,kind,r,delay)

    def create(self,key,roster):
        for n in [n for n in self.grown if n not in self.adds]:
            del self.grown[n]
        old,k = set(self.adds),self.ratios.pop(key,1000)
        super().create(key,roster)
        for n in self.adds:
            if n not in old:
                x = self.add_row(n)
                if k!=1000:
                    x = self.grown[n] = {**x,**{q:x[q]*k//1000 for q in GROWS}}
                e = self.enemies[n]
                e.enemy,e.ep,e._state = Enemy(str(n),number(x['defense'])),x['ailment_resist'],None
                self.enemy_max[n] = self.enemy_hp[n] = x['hp']
                self.enemy_traits[e.key] = (weak_mask(x['element_weak']),)

    # ---- facilities
    def begin_actions(self):
        super().begin_actions()
        if 'statue' in self.placed:
            self.at(sec(self.val['statue']['every']),4,self.statue,0)
        if 'trap' in self.placed:
            self.at(sec(self.val['trap']['ready']),4,self.trap,0)

    def statue(self,n):
        """풍요의 여신상: every living member of the field, no crit, no element. Each heal takes one stack of 飢餓."""
        v,c = self.val['statue'],self.channels
        for j in self.field:
            if not self.present(j):
                continue
            u = self.streams.priority('facility','statue',n,j,'heal')
            b = c.values[j]
            value = int(v['power']*v['ratio']*(1-v['spread']+2*v['spread']*u)*max(0,1000+b[112]-b[113])/1000)
            if value<=0:
                continue
            self.hunger[j] = max(0,self.hunger[j]-1)
            old = c.hp[j]
            c.hp[j] = min(D(1000),old+D(value)*1000/c.stats(j)['hp'])
            if c.hp[j]!=old:
                c.refresh()
            self.emit_db('heal','facility',owner='statue',target=j,value=value,effective=c.hp[j]-old)
            self.notify_db('ReceiveRecovery',j,('statue',n,j),j,value)
        self.at(self.now+sec(v['every']),4,self.statue,n+1)

    def trap(self,n):
        """동결진: the body steps on it whenever it can be hit, then the trap is gone for its repair time."""
        v,e = self.val['trap'],self.enemies[0]
        if 0 in self.live and not e.flags&4:
            result = e.status(2,v['chance'],sec(v['seconds']),self.now,{},'facility','trap',n)
            self.note('trap',result=result)
            self.at(self.now+sec(v['repair']),4,self.trap,n+1)
        else:
            self.at(self.now+1,4,self.trap,n)

    # ---- boss clock. A frozen boss waits, moves and charges slower, its motions keep their length.
    # self.slow: battle-time spans [a,b) at the slow rate. Without a freeze it stays empty and boss time is battle time.
    def boss_at(self,t):
        lost = 1-sec(self.val['frozen_speed'])/1000
        return t-sum((lost*(min(t,b)-a) for a,b in self.slow if a<t),D(0))

    def boss_now(self):
        return self.boss_at(self.now) if self.slow else self.now

    def battle_at(self,b):
        rate = sec(self.val['frozen_speed'])/1000
        for start,end in self.slow:
            if b<=start:
                break
            if b-start<=rate*(end-start):
                return start+(b-start)/rate
            b += (1-rate)*(end-start)
        return b

    def retime(self):
        """The freeze or the step changed: move every pending event of the boss. Beyond this step the rate is not known yet."""
        mine = [(k,self.boss_at(x[0])) for k,x in enumerate(self.q) if getattr(x[3],'__func__',None) is Patterns.dispatch]
        slowable,end = self.pace
        now = self.boss_now()
        self.slow = [(a,min(b,self.now)) for a,b in self.slow if a<self.now]
        until = self.enemies[0].until.get(2,0)
        if slowable and until>self.now and end>now:
            self.slow.append((self.now,min(until,self.now+(end-now)*1000/self.val['frozen_speed'])))
        for k,b in mine:
            self.q[k] = (max(self.now,self.battle_at(b)),*self.q[k][1:])
        heapify(self.q)
        self._pose_stamp = self._candidate_stamp = None
        self.point_cache.pop(0,None)

    def set_pace(self,slowable,span):
        self.pace = slowable,self.boss_now()+sec(span)
        if self.slow or self.enemies[0].until.get(2,0)>self.now:
            self.retime()

    def later(self,delay,fn,*args):
        if not self.slow:
            return super().later(delay,fn,*args)
        self.at(self.battle_at(self.boss_now()+number(delay)),.5,self.dispatch,self.phase,fn,args)

    def begin(self,phase):
        self.barrier = 0
        if phase==1:
            self.start_group()
        super().begin(phase)
        self.move_start = float(self.boss_now())

    def resume_boss(self):
        super().resume_boss()
        self.move_start = float(self.boss_now())

    def start_script(self,phase):
        super().start_script(phase)
        self.normal_end = self.boss_now()             # kept in boss time

    def normals(self,phase,span):
        shift = self.boss_now()-self.now              # the loop counts from self.now
        self.normal_end -= shift
        super().normals(phase,span)
        self.normal_end += shift

    def run_script(self,phase,part,n):
        rows = script(self.pattern,phase)
        kind,*x = rows['loop'][0] if n==len(rows[part]) else rows[part][n]
        self.set_pace(kind in ('wait','pause'),x[-1] if x else 0)
        super().run_script(phase,part,n)

    # ---- states of the bosses, step 4. Each has its name in Scenario.boss_tab
    def has(self,name):
        return name in self.val and name not in self.off

    def act(self,name,start):
        from boss_buffs import table as actions
        if self.pattern+'/'+name in actions()['actions']:
            super().act(name,start)
        wait = start-self.now
        for part,action,todo in (('barrier','Pulsation',self.raise_barrier),('heart','BurnHeart',self.count_burning),
                                 ('dread','Skill001B',self.dread),('sinner','Skill003A',self.sinner),('fanatic','Skill003B',self.fanatic),
                                 ('appeal','Appeal',self.boast),('stardust','Stardust',self.stardust),('cure','FlameCure',self.cure)):
            if name==action and self.has(part):
                v = self.val[part]
                self.later(wait+sec(v.get('at',v.get('count',0))),todo,v)
        if self.has('grace'):
            v = self.val['grace']
            if name=='Skill003C':
                self.later(wait+sec(v['at']),self.grace)
            elif name=='Appeal001' and self.phase<ASSAULT:
                self.later(wait+sec(.01),self.no_flock,v)   # after the summon of the same instant

    def land(self,name,serial,n):
        if self.pattern=='빙하' and name=='Skill001A' and n==0:
            self.ice += self.val['breath_ice']
        elif self.pattern=='혜성' and name=='Integration':     # only the enemies that live now get it
            self.layers.append((self.now+30,frozenset(self.enemy_key(n) for n in self.live)))
        else:
            super().land(name,serial,n)

    def united(self,key):
        return sum(self.now<end and key in keys for end,keys in self.layers)

    def hunger_key(self,i,token):
        return 'enemy','hunger',self.ordinal('hunger',i)

    def combo_seat(self,n):
        return 0                                      # the key of the add tells it already

    def servant_cut(self,e):
        return e.total(52,self.now)/1000

    def starve(self,i,n):
        if self.present(i):                           # the hit may have taken the member down
            super().starve(i,n)

    def ignite(self,i,chance,seconds,event):
        if self.present(i):
            super().ignite(i,chance,seconds,event)

    def put_timed(self,key,entry):
        # A projectile of a fallen member still lands. Its buff on the member would be there after a revival.
        if key[0] not in self.field or self.channels.hp[key[0]]:
            super().put_timed(key,entry)
        else:
            self.once.discard(key)                    # store_buff has already noted it as a buff for one critical

    def shift(self,delta):
        """The running motion ends earlier or later: every later event of the boss moves with its end."""
        delta = sec(delta)
        for k,x in enumerate(self.q):
            if getattr(x[3],'__func__',None) is Patterns.dispatch and x[0]>self.now:
                self.q[k] = (max(self.now,x[0]+delta),*x[1:])
        heapify(self.q)
        if self.phase<ASSAULT:
            self.move_start += float(delta)
            self._pose_stamp = self._candidate_stamp = None
            self.point_cache.pop(0,None)

    # 혜성
    def outgoing(self,i,b,e):
        """星憧: back row against the boss. 星恐: front row against the others. Same bracket as a damage-dealt debuff."""
        value = super().outgoing(i,b,e)
        if self.starred and self.starred.get(i,0)>self.now and (i in self.p.back)==(e is self.enemies[0]):
            value -= self.val['stars']['cut']
        return value

    def raise_barrier(self,v):
        self.barrier = self.enemy_max[0]*v['hp']//1000 if self.phase!=ASSAULT else 0
        self.barrier_from = self.now
        self.barriers.append((float(self.now),None))
        self.later(sec(v['seconds']),self.lower_barrier,v)

    def break_barrier(self):
        v = self.val['barrier']
        took = self.now-self.barrier_from
        self.barriers[-1] = float(self.barrier_from),float(took)
        self.note('barrier_broken',seconds=float(took))
        super().pulsation()
        self.shift(took+sec(v['down'])-sec(v['length']))

    def lower_barrier(self,v):
        if self.barrier:
            self.barrier = 0
            self.later(sec(v['length'])-sec(v['seconds'])-sec(.001),self.pulse_through,v)

    def pulse_through(self,v):
        """Not broken: resonance up and half of everybody's max HP is gone for good. HP above the new maximum is cut off."""
        self.note('barrier_held')
        self.resonate(v['resonance'])
        c = self.channels
        for i in self.field:
            if self.present(i):
                hp = c.hp[i]*c.stats(i)['hp']
                self.lower_stat(i,81,v['max_hp'],None,'Pulsation')
                c.hp[i] = min(D(1000),D(hp)/c.stats(i)['hp'])
                c.refresh()

    def pulsation(self):
        if not self.has('barrier'):
            super().pulsation()

    def absorb_minions(self):
        self.eaten = sum(self.enemy_hp[n]>0 for n in self.adds)
        super().absorb_minions()

    def stardust(self,v):
        self.star_up = self.now+sec(v['seconds']),v['up']*getattr(self,'eaten',0)

    def enemy_dealt(self,n):
        up = super().enemy_dealt(n)
        return up+self.star_up[1] if n==0 and 'star' in self.s.foe_rules and self.now<self.star_up[0] else up

    def enemy_up(self,n):
        up = super().enemy_up(n)
        if 'star' in self.s.foe_rules:
            return up
        return up+self.star_up[1] if n==0 and self.now<self.star_up[0] else up

    # members
    def lower_stat(self,i,code,v,seconds,name):
        if self.safe(i,'state'):
            return
        end = self.now+(sec(seconds) if seconds is not None else D(10**6))
        key = i,code,self.pattern,('grant',name,self.ordinal('lower_stat',i,code))
        self.put_timed(key,(v,end))
        if seconds is not None:
            self.at(end,0,self.clear_clip,key,end)

    def enemy_hit(self,i,attack,rate,skill,source,event,*args,**kw):
        hit = super().enemy_hit(i,attack,rate,skill,source,event,*args,**kw)
        if hit and self.pattern=='혜성' and self.present(i):
            if source[-1]=='Meteorshower' and self.has('shower'):
                v = self.val['shower']
                self.lower_stat(i,21,v['cut'],v['seconds'],'Meteorshower')
            elif source[-1]=='Starvoice' and self.has('stars'):
                self.starred[i] = self.now+sec(self.val['stars']['seconds'])
        return hit

    def hurt(self,i,damage,source,event,shield=True):
        if source==('기아','Skill001B') and damage>0 and self.present(i):
            v = self.val['beta']
            extra = int(damage*100/self.channels.stats(i)['hp'])//v['per']
            if extra:
                self.later(sec(v['delay']),self.feed,extra)
        super().hurt(i,damage,source,event,shield)

    def drawn(self,name,extra):
        """Members that a skill of 천사 reaches: faith + extra at random, without those who dodge it."""
        serial = self.ordinal('drawn',name)
        event = 'enemy',name,('state',serial)
        ids = sorted((i for i in self.field if self.present(i)),key=lambda i:self.streams.priority(self.pattern,'enemy_target',event,i))
        return [i for i in ids[:self.faith+extra] if not self.avoids(i,(self.pattern,name),event)],event

    def inflict(self,i,k,chance,seconds,event):
        from status_effects import Landing
        if self.safe(i,'state'):
            return
        if i not in self.inbound:
            self.inbound[i] = Landing(('player',i),self.member_ep,self.streams)
        state = self.inbound[i]
        state.mods = self.channels.values[i]
        if state.status(k,chance,sec(seconds),self.now,{},self.pattern,'enemy',event)=='applied':
            self.abnormal(i,k,event)
            end = state.until[k]
            self.stop(i,end)
            self.at(end,0,self.end_status,i,k,end)

    def stop(self,i,end):
        """Cannot act: the running motion is cut and its charge is lost (a skill empties the gauge at its start), no force chain,
        no dodge (incoming.CANNOT_ACT). The gauge goes on filling."""
        self.epochs[i] += 1
        self.action_until[i] = self.now
        self.immune.pop(i,None)
        self.busy[i] = self.tail[i] = self.stopped[i] = end
        self.note('stopped',member=i,end=float(end))
        if i in self.gauge:
            self.check_ready(i)

    def receive_extra(self,x,op,event,j):
        held = 4 in self.ailments.get(j,())
        super().receive_extra(x,op,event,j)
        if held and 4 not in self.ailments.get(j,()):
            self.release(j)

    def release(self,i):
        """Paralysis taken away: the member acts from now on. What waited for the end of the stop moves here, nothing is added."""
        end = self.stopped.pop(i,self.now)
        if end<=self.now or self.busy[i]!=end:
            return
        self.busy[i] = self.tail[i] = self.now
        for k,x in enumerate(self.q):
            if x[0]==end and getattr(x[3],'__func__',None) in (Dispatch.start_normal,Skills.ready_skill) and x[4][0]==i:
                self.q[k] = (self.now,*x[1:])
        heapify(self.q)
        self.note('released',member=i)
        self.wake_followers()

    # 천사
    def dread(self,v):
        ids,event = self.drawn('Skill001B',v['targets'])
        for i in ids:
            if i in self.gauge and not self.safe(i,'state'):
                self.m[i].gauge = max(D(0),self.m[i].gauge-D(self.gauge[i])*v['charge']/1000)
            self.inflict(i,4,v['chance'][self.faith],v['seconds'][self.faith],event)

    def sinner(self,v):
        for i in self.drawn('Skill003A',v['targets'])[0]:
            for code in (11,21):
                self.lower_stat(i,code,v['cut'][self.faith],v['seconds'][self.faith],'Skill003A')

    def fanatic(self,v):
        ids,event = self.drawn('Skill003B',v['targets'])
        for i in ids:
            if self.safe(i):
                continue
            value = self.channels.stats(i)['hp']*v['drain'][self.faith]//1000
            self.hurt(i,value,(self.pattern,'Skill003B'),event,False)
            gain = min(value,self.enemy_max[0]-self.enemy_hp[0])
            self.enemy_hp[0] += gain
            self.dealt -= gain

    def grace(self):
        from boss_buffs import FAITH
        up,seconds = FAITH[self.faith]
        self.blessed[self.enemy_key(0)] = self.now+seconds,up

    def no_flock(self,v):
        if not self.adds:
            self.later(sec(v['at'])-sec(.01),self.grace)
            self.shift(sec(v['length'])-sec(v['replaces']))

    # 기아, 연옥
    def boast(self,v):
        self.guard(v['code'],v['v'],v['seconds'])

    def burn(self):
        if not self.has('heart') or 'mana' in self.off:
            super().burn()

    def burning(self):
        return [i for i in self.field if self.present(i) and 1 in self.ailments.get(i,())]

    def count_burning(self,v):
        if 'mana' not in self.off:
            self.later(sec(v['absorb'])-sec(v['count']),self.drink,v,v['base']+len(self.burning()))

    def drink(self,v,planned):
        """BurnHeart: our mana stops one 業火 per whole mana and is gone (ManaEnergyAbsorptionService.TryAbsorb, ToUnits)."""
        taken = min(D(planned),self.out.mana)
        self.out.mana -= taken
        self.audit('mana','burnheart',self.now,'clock',-taken)
        self.emit_db('mana','clock',value=-taken,source='burnheart')
        self.later(sec(v['delay']),self.kindle,planned-int(taken))

    def kindle(self,n):
        self.set_fire(self.hellfire+n)
        self.note('burn',stacks=self.hellfire,added=n)

    def cure(self,v):
        from effect_ir import IMPACT,PASSION
        burning = self.burning()
        self.heal_enemy(0,v['heal']+v['burning']*len(burning))
        for i in burning:
            for code in (PASSION,IMPACT):
                held = self.channels.stacks[i,code]
                if held:
                    self.stack(i,code,-min(v['crest'],held),'FlameCure',('enemy','FlameCure',self.now))

    # ---- lines
    def dot(self,*args):
        self.ticks = bool(self.s.burn_hurt)
        try:
            super().dot(*args)
        finally:
            self.ticks = False

    def credit_clip(self,n,value,actor=None,event=None):
        # BarrierCalculator belongs to skill damage. DamageOverTime (burn, and 701 = DeBuffDotDamage) goes past it.
        past,self.ticks = self.ticks or type(event) is tuple and event[:1]==('burn_hurt',),False
        if not n:
            if self.barrier and not past:
                used = min(value,self.barrier)
                self.barrier -= used
                value -= used
                if not self.barrier:
                    self.break_barrier()
                if value<=0:
                    return
            self.dealt += min(value,max(0,self.enemy_hp[0]))
        super().credit_clip(n,value,actor,event)

    def heal_by(self,n,points):
        old = self.enemy_hp[n]
        super().heal_by(n,points)
        if not n:
            self.dealt -= self.enemy_hp[0]-old

    def heal_enemy(self,n,rate):
        old = self.enemy_hp[n]
        super().heal_enemy(n,rate)
        if not n:
            self.dealt -= self.enemy_hp[0]-old        # progress counts what is really gone

    def body_lines(self):
        if self.phase<ASSAULT:
            old = self.phase
            if old==1 and self.enemy_hp[0]<0:
                self.enemy_hp[0] = 0                  # every line has its own HP: what is left of the hit is gone
            super().body_lines()
            if self.phase!=old:
                self.body_defense()
        elif self.enemy_hp[0]<=0:
            self.enemy_hp[0] = 1
            if not self.break_queued:
                self.break_queued = True
                self.at(self.now,101,self.break_assault if self.phase==ASSAULT else self.win)

    def stage(self,phase):
        """What the four begin() of the lines do, for a stage that this file runs."""
        self.boss_origin = self.point(0)
        self.moves_done = []
        self.phase,self.hold,self.waiting = phase,None,False
        self.barrier = 0
        self.point_cache.pop(0,None)
        self._pose_stamp = self._candidate_stamp = None
        self.note('phase')
        self.start_script(phase)

    def enter_line_three(self):
        if self.entry_time is not None:
            return
        super().enter_line_three()          # the transition itself takes no battle time
        v = self.val
        self.stage(ASSAULT)
        self.pool(v['assault_hp'],v['assault_hp'])
        code,cut,seconds = v['entry_cut']
        if cut:
            self.guard(code,cut,seconds)
        if v.get('entry_hellfire'):
            self.set_fire(self.hellfire+v['entry_hellfire'])
        if v.get('entry_resonance'):
            self.resonate(v['entry_resonance'])
        if v.get('entry_burn'):
            for i in [i for i in self.field if self.present(i) and self.boss_reaches(i)]:
                self.ignite(i,*v['entry_burn'],('enemy','ModeChange',0,0))
        self.step('assault','first',0)

    def guard(self,code,cut,seconds):
        end = self.now+sec(seconds)
        self.guards.append((code,cut,end))
        self.enemies[0].mods[code] = max(self.enemies[0].mods[code],cut)
        self.at(end,.4,self.end_cut,code)

    def end_cut(self,code):
        self.guards = [x for x in self.guards if x[2]>self.now]
        self.enemies[0].mods[code] = max((v for c,v,_ in self.guards if c==code),default=0)

    def break_assault(self):
        v = self.val
        self.broken,self.break_queued = self.now,False
        self.phase_flags(0)
        self.stage(LAST)
        self.pool(v['line_hp'],v['line_hp']*(1000-v['break_damage'])//1000)
        self.note('assault_break')
        for n in tuple(self.adds):
            victim = self.enemy_key(n)
            self.remove_add(n,'kill')
            self.notify_db('DeadEnemy',None,('death',victim,'assault_break'))
        count,energy = v['break_orbs']
        for _ in range(count):
            self.at(self.now+sec(v['break_orb_delay']),1,self.mana_delta,'clock',D(energy),'assault_break')
        self.step('broken','first',0)

    def fail(self):
        self.failed = self.now
        self.note('assault_failed')
        self.q.clear()

    def win(self):
        self.won = self.now
        self.note('won')
        self.q.clear()

    # ---- action lists of the assault and of line 3
    def step(self,name,part,n):
        rows = self.tab['scripts'][name][part]
        if n==len(rows):
            part,n = 'loop',0
            rows = self.tab['scripts'][name][part]
        kind,*x = rows[n]
        self.place_in = name,part,n+1
        span = 0
        if kind=='pick':
            k = int(self.streams.priority(self.pattern,'enemy_pick',(name,self.ordinal('enemy_pick',name)),0)*len(x[0]))
            kind,*x = x[0][min(k,len(x[0])-1)]
        self.set_pace(kind in ('wait','move','charge'),x[0] if kind in ('wait','move','charge') else 0)
        if kind=='skill':
            self.act(x[0],self.now)
            span = x[1]
        elif kind=='unless_adds':
            if not self.adds:                         # one motion instead of the next x[2] steps
                self.act(x[0],self.now)
                span,n = x[1],n+x[2]
                self.place_in = name,part,n+1
        elif kind=='pose':
            span = x[1]
        elif kind=='wait':
            span = x[0]
            self.normals(self.phase,sec(span))
        elif kind=='move':
            span = x[0]
            self.moves_done.append((float(self.boss_now()),*x))
            self._pose_stamp = self._candidate_stamp = None
            self.point_cache.pop(0,None)
            self.normals(self.phase,sec(span))
        elif kind=='down':
            span = x[0]
        elif kind=='charge':
            self.phase_flags(28)
            span = x[0]
        elif kind=='assault_skill':
            self.at(self.now,101,self.fail_if_whole)
            return
        elif kind=='summon':
            cmd,how,r,delay = x
            if r=='faith':
                from sp46 import FAITH
                r = FAITH[self.faith]
            self.summon(cmd,how,r,delay)
        elif kind=='pause_normal':
            self.normal_end = self.boss_now()+(sec(x[0]) if x[0] is not None else D(10**6))
        elif kind=='resume_normal':
            self.normal_end = self.boss_now()
        elif kind=='nightmare':
            self.clear_limit = x[0]
            self.hide('nightmare')
            return                                    # after_hide goes on
        elif kind=='hibernate':
            self.sleep(x[0])
            return                                    # wake goes on
        elif kind=='faith':
            self.faith_check()
        elif kind=='appeal':
            self.appeal(x[0])
        elif kind=='predation':
            self.later(x[0],self.predation)
        elif kind=='burn':
            self.later(x[0],self.burn)
        elif kind=='resonate':
            self.later(x[1],self.resonate,x[0])
        elif kind=='pulse':
            self.later(x[0],self.pulsation)
        elif kind=='meteor':
            self.meteor(x[0])
        elif kind=='absorb':
            self.later(x[0],self.absorb_minions)
        else:
            require(False,'step of boss_tab.json',kind)
        if span:
            self.later(sec(span),self.step,name,part,n+1)
        else:
            self.step(name,part,n+1)

    def fail_if_whole(self):
        # Priority 101 like the break: a hit in the same instant still counts.
        if self.phase==ASSAULT and not self.break_queued:
            self.fail()

    def go_on(self):
        paused = self.normal_end                      # pause_normal has its own clock
        self.start_script(self.phase)
        self.normal_end = max(self.normal_end,paused)
        self.step(*self.place_in)

    def after_hide(self):
        if self.phase<ASSAULT:
            super().after_hide()
        else:
            self.go_on()

    def wait_for_clear(self,timeout):
        super().wait_for_clear(timeout if self.phase<ASSAULT else self.clear_limit)

    def sleep(self,seconds):
        """Hibernation of 빙하 (flags Withdrawing): no damage, no target, until every add is gone."""
        self.asleep,self.sleep_over = True,False
        self.live = tuple(self.adds)
        del self.generations[0]
        self._candidate_stamp = None
        self.phase_flags(29)
        self.later(self.val['hibernation']['every'],self.doze)
        self.later(seconds,self.may_wake)

    def doze(self):
        if self.asleep:
            v = self.val['hibernation']
            self.heal_enemy(0,v['heal'])
            self.ice += v['ice']
            self.later(v['every'],self.doze)

    def may_wake(self):
        self.sleep_over = True
        self.check_clear()

    def check_clear(self,expired=False):
        if not self.asleep:
            super().check_clear(expired)
        elif self.sleep_over and not self.adds:
            self.asleep = False
            self.generations[0] = 1
            self.live += (0,)
            self._candidate_stamp = None
            self.phase_flags(0)
            self.go_on()

    def pose(self):
        if self.phase<ASSAULT:
            if not self.slow:
                return super().pose()
            dist,moving = travel(self.pattern,self.boss_motion,float(self.boss_now())-self.move_start,self.space_moves)
            return self.boss_origin[0]-dist,self.boss_origin[1],moving
        t = float(self.boss_now())
        moved = [(speed*min(d,max(0,t-a)),a<=t<a+d) for a,d,speed in self.moves_done]
        return self.boss_origin[0]-sum(x for x,_ in moved),self.boss_origin[1],any(m for _,m in moved)

    # ---- result
    def leave(self,i):
        super().leave(i)
        self.starred.pop(i,None)
        self.stopped.pop(i,None)
        if i in self.field:
            self.fallen.append((i,float(self.now),self.phase))

    def finish(self):
        r = super().finish()
        v = self.val
        need = 2*v['line_hp']+v['assault_hp']
        last = v['line_hp']*(1000-v['break_damage'])//1000
        f = lambda t: None if t is None else float(t)
        r.tab = dict(boss=self.pattern,won=f(self.won),entry=f(self.entry_time),broken=f(self.broken),failed=f(self.failed),
                     barriers=tuple(self.barriers),lost=f(self.lost),stage=self.phase,fallen=tuple(self.fallen),
                     down=tuple(i for i in self.field if not self.channels.hp[i]),
                     # 0..1 on the way to the break, 1..2 in line 3
                     progress=round(min(1,self.dealt/need) if self.broken is None else 2 if self.won is not None else 1+min(1,(self.dealt-need)/last),4))
        return r


def boss_card(gem,mode,off=(),strength=1000,hand=None,boss=None,walk=True,late='full',mana=True,jam=True,gear2=True,boss_level=None,safe=('skill','dot','state'),armour=True,hits=('crit','order','lane'),bond=5,heal=True,aims=AIMS,crest=True,burn='data',foes=FOE_RULES):
    """Scenario of a boss-tab card. Length and miasma are set by the boss. off: parts left out.
    strength: per mille of our ATK, DEF and HP.
    hand, manual only: 'save' and 'auto' = BossTab.poll_chain, 'main' = press as in the main cards. None = the rule of the boss:
    'auto' for 혜성, else 'save'. The card does not know the boss, so it has to be given. The Scenario of 'auto' has mode 'idle'.
    walk: Scenario.tab_walk, where minions stop and whom they strike.
    late: Scenario.late_death, 'full' as in the game, 'carry' = nothing is lost at the first line.
    mana: Scenario.kill_mana, minions give mana when they die.
    jam: Scenario.jam, charm, loss, petrification and paralysis act on bosses and minions.
    gear2: Scenario.gear2, the options of the weapons that are always on.
    boss_level: Scenario.boss_level, one of levels(boss). None = the first of them.
    safe: Scenario.cast_safe, members are invincible in their own skill. armour: Scenario.armour, wear.py.
    hits: Scenario.hit_rules, how the boss chooses and hits members. bond: Scenario.bond, affection points.
    heal: Scenario.heal_atk, attack buffs raise heals. aims: Scenario.aim_rules, boxes and places of our hits.
    crest: Scenario.crest_stats, ATK and crit of the held crests. burn: Scenario.burn_hurt, burning enemies lose HP.
    foes: parts of FOE_RULES, see foes.py."""
    from boss_scenario import card
    require(hand in (None,'save','auto','main'),'hand',hand)
    require(boss is None or boss in bosses(),'boss',boss)
    require(boss_level is None or boss is None or boss_level in levels(boss),'level of the boss',boss,boss_level)
    hand = '' if mode=='idle' else hand or ('auto' if boss=='혜성' else 'save')
    return replace(card(gem,'idle' if hand=='auto' else mode,180),db_effects=True,boss_tab=tuple(off) or True,tab_strength=strength,
                   tab_hand='' if hand=='main' else hand,equipment_crit=None,tab_walk=walk,late_death=late,kill_mana=mana,jam=jam,gear2=gear2,boss_level=boss_level,cast_safe=safe,armour=armour,hit_rules=hits,bond=bond,heal_atk=heal,aim_rules=aims,crest_stats=crest,burn_hurt=burn,foe_rules=foes)
