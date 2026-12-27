"""SP46 P1/P2. Times are game seconds, including estimated motion lengths.
Only the paths that can affect adds or boss availability run here.
"""
import json
from dataclasses import dataclass
from pathlib import Path
from math import floor
from inputs import check,number

DATA = json.loads(Path(__file__).with_name('sp46.json').read_bytes())
PATTERNS = tuple(DATA)
FAITH = (5,8,9,10,11,12)
METEOR = (4,5,6,8,10,12)
SHOWER = (5,6,7,8,10,12)
SOUL = 220460402


@dataclass(frozen=True)
class Assumptions:
    line: int = 745503
    add: int = 24846
    reappear: float = 11.667
    absorption: float = 4
    hellfire: float = 0
    burn_gain: int = 2         # BurnHeart minimum, no player burn or drain model
    resonance: int = 0
    barrier_survives: bool = False
    attack_period: float = 0   # diagnostic only
    one_strong: bool = False
    cap_special: bool = False
    extend: bool = True
    reactions: bool = True
    summons: bool = True

    def __post_init__(self):
        check(min(self.line,self.add)>0 and min(self.hellfire,self.resonance,self.burn_gain,
              self.attack_period,self.reappear,self.absorption)>=0,'SP46 시험값')


def requested(kind,r,alive):
    if kind=='direct':
        return max(0,min(r,12-alive))
    if kind=='skill':
        return max(1,min(r,12-alive))
    check(kind in ('withdrawal','nightmare'),'소환 경로')
    return r


def enemy_count(living,boss=True,dead=0,include_dead=False):
    return int(boss)+living+(dead if include_dead else 0)


class Patterns:
    space_data = DATA
    soul = SOUL                              # the add of the nightmare, it stays where it appears
    resonance_times = (27.16,22.66,27.5)     # Starvoice P1, P2, Wishonastar after Meteorshower
    pulsation_times = (41.59,35.09)
    # The caller owns the combat clock. A phase token invalidates outstanding
    # actions AND their delayed summon clips, never existing adds or their AI.
    def later(self,delay,fn,*args):
        self.at(self.now+number(delay),.5,self.dispatch,self.phase,fn,args)

    def dispatch(self,phase,fn,args):
        if self.phase==phase:
            fn(*args)

    def begin(self,phase):
        self.phase = phase
        self.note('phase')
        if self.cfg.summons:
            getattr(self,'phase_'+self.pattern)()

    def summon(self,cmd,kind='direct',r=None,delay=0):
        roster = self.space_data[self.pattern]['commands'][str(cmd)]
        if r is None:
            r = len(roster)
        n = requested(kind,r,len(self.adds))
        if self.cfg.cap_special and kind in ('withdrawal','nightmare'):
            n = min(n,max(0,12-len(self.adds)))
        index = self.ordinal('summon',self.phase,kind,cmd)
        key = (self.pattern,self.phase,kind,cmd,index)
        self.note('request',key=key,requested=r,passed=n)
        if delay:
            self.later(delay,self.create,key,roster[:n])
        else:
            self.create(key,roster[:n])

    def phase_빙하(self):
        if self.phase==1:
            self.later(53.23,self.summon,1)
        else:
            self.summon(2)
            self.later(32.08,self.summon,3)

    def phase_기아(self):
        if self.phase==1:
            self.later(17.83,self.predation)
            self.later(34.9,self.summon,1)
        else:
            self.summon(2)
            self.later(8,self.hide,'withdrawal')

    def phase_연옥(self):
        if self.phase==1:
            self.later(6.4,self.burn)
            self.later(37.2,self.burn)  # 18 + 2 BurnHeart + Inferno
            self.later(62.2,self.summon,1,'skill',6,5.75)
        else:
            self.later(7,self.hide,'nightmare')

    def burn(self):
        self.set_fire(self.hellfire+self.cfg.burn_gain)
        self.note('burn',stacks=self.hellfire)

    def hide(self,kind):
        self.hold = kind
        if self.cfg.reactions:
            self.live = tuple(self.adds)
            del self.generations[0]
            self.note('withdraw' if kind=='withdrawal' else 'immune')
        if kind=='withdrawal':
            self.summon(2,kind,None,5.1333)
            self.later(7.81,self.wait_for_clear,15)
        else:
            self.summon(4,kind,floor(self.hellfire)+2,2.3)
            self.set_fire(0)
            self.later(3.5667,self.wait_for_clear,20)

    def eligible_adds(self):
        return [n for n in self.adds if self.hold=='withdrawal' or self.adds[n]==self.soul]

    def wait_for_clear(self,timeout):
        self.waiting = True
        self.note('wait',eligible=len(self.eligible_adds()),timeout=timeout)
        # At the exact deadline, settle hits first. The old timeout becomes inert.
        self.at(self.now+timeout,99,self.check_clear,True)
        self.check_clear()

    def check_clear(self,expired=False):
        if not self.waiting:
            return
        left = self.eligible_adds()
        if left and not expired:
            return
        self.waiting = False
        hunger = self.hold=='withdrawal'
        self.note('reappear' if hunger else 'absorb',reason='timeout' if left else 'clear',left=len(left))
        if not hunger and self.cfg.reactions:
            self.set_fire(len(left))
            if left:
                self.give(['boss'],52,'absorb',.025*len(left))
            for n in left:
                self.remove_add(n,'absorption')
        self.later(self.cfg.reappear if hunger else self.cfg.absorption,self.resume_boss)

    def resume_boss(self):
        if self.cfg.reactions:
            self.generations[0] = 1
            self.live += (0,)
            self.note('return' if self.hold=='withdrawal' else 'vulnerable')
            self.observe_hit = True
        if self.hold=='withdrawal':
            self.later(5.5,self.predation)
            self.later(9.07,self.summon,3)
        self.hold = None

    def predation(self):
        if self.cfg.reactions:
            self.satiety += 3+len(self.adds)
            self.note('predation',consumed=len(self.adds),stacks=self.satiety)
            for n in list(self.adds):
                self.remove_add(n,'predation')

    def phase_천사(self):
        if self.phase==1:
            self.angel_skill()
            self.later(15,self.appeal,'A')
            self.later(27,self.faith_check)
            self.later(38.33,self.summon,4)
            self.later(60.73,self.summon,2)
            self.later(65.73,self.appeal,'A')
            self.later(75.73,self.summon,4)
            self.later(85.93,self.angel_loop)
        else:
            self.summon(3)
            self.later(5,self.appeal,'A')
            self.later(20,self.angel_skill)
            self.later(42.67,self.summon,4)
            self.later(42.67,self.appeal,'B')
            self.later(56.67,self.faith_check)
            self.later(73,self.angel_loop)

    def angel_skill(self):
        self.summon(1,'skill',FAITH[self.faith],7.13)

    def angel_loop(self):
        if self.phase==1:
            self.faith_check()
            self.later(11.33,self.summon,3)
            self.later(25.53,self.angel_loop)
        else:
            self.summon(4)
            if self.cfg.extend:
                self.later(18.4,self.angel_loop)

    def faith_check(self):
        # FaithCheckAsync waits twice. Both callbacks belong to the current phase.
        if self.s.review43:
            self.later(5.6,self.scan_faith)
        else:
            self.scan_faith()

    def scan_faith(self):
        targets = tuple(self.enemy_key(n) for n in self.adds if not self.charmed(n))
        if self.s.review43:
            self.note('faith_scan',count=len(targets),targets=targets)
            self.later(4,self.apply_faith,len(targets))
        else:
            self.apply_faith(len(targets))

    def apply_faith(self,count):
        if self.cfg.reactions:
            self.faith = min(5,count)
        self.note('faith',count=count,level=self.faith)

    def phase_혜성(self):
        if self.phase==1:
            self.meteor(False)
            self.later(self.resonance_times[0],self.resonate,10)
            self.later(self.pulsation_times[0],self.pulsation)
            self.later(44.59,self.meteor,True)
            self.schedule_comet(66.76)
        else:
            self.later(self.resonance_times[1],self.resonate,10)
            self.later(self.pulsation_times[1],self.pulsation)
            self.later(37.09,self.comet_loop)

    def resonate(self,delta):
        self.resonance = min(50,max(0,self.resonance+delta))
        self.note('resonance',stacks=self.resonance)

    def pulsation(self):
        self.resonate(50 if self.cfg.barrier_survives else -(self.resonance+1)//2)

    def meteor(self,shower):
        level = min(5,self.resonance//10)
        self.summon(1,'skill',(SHOWER if shower else METEOR)[level],2.62 if shower else 3.0033)

    def schedule_comet(self,delay):
        # Zero absorptionDelaySeconds at Stardust / WishOnAStar start.
        # Subtract the parent animation and the remainder of the path to Meteor.
        if self.s.review43:
            rest = 6 if self.phase==1 else 4
            self.later(number(delay)-number(6.6667)-rest,self.absorb_minions)
        self.later(delay,self.comet_loop)

    def absorb_minions(self):
        # SP46 only registers ordinary, living enemy minions in adds.
        targets = tuple(n for n in self.adds if n in self.generations and self.enemy_hp[n]>0)
        self.note('comet_absorb',action='Stardust' if self.phase==1 else 'WishOnAStar',
                  count=len(targets))
        for n in targets:
            self.remove_add(n,'comet_exit')

    def comet_loop(self):
        self.meteor(self.phase==2)
        if self.phase==1:
            self.schedule_comet(22.17)
        elif self.cfg.extend:
            self.later(self.resonance_times[2],self.resonate,10)
            self.schedule_comet(31.5)

    def phase_복음(self):
        if self.phase==1:
            branch = self.combat_rng.choice(('PeaceMind','Critical'),'boss','revelation',0)
            self.note('revelation',branch=branch)
            self.later(53.76,self.gospel)
        else:
            self.summon(2,'direct',12)

    def gospel(self):
        self.summon(1,'skill',12,4.6667)
        self.later(57.78,self.gospel)
