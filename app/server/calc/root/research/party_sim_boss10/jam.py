"""Scenario.jam: what charm, loss, petrification and paralysis do to the bosses and the minions of the boss tab (REVIEW_JAM_KO.md).

Boss, a skill starts (ExecuteSkillAction.OnStart -> CheckAbnormalActionJamming): lost always, else charmed with jam_charm per
mille. Only the skills in jam_skills (isAbnormalCannotAction of the node). The skill does not happen at all, and what the boss
does next comes earlier by its length. Its normal attacks are asked again every frame, so they lose nothing.
Boss petrified or paralysed: its clock goes on, but a frame that would hit, buff or heal in that time does nothing.
천사 charmed: faith is 2 lower while it lasts, not below 0 (the floor is an inference).
Minion, a normal attack starts: charmed and not lost -> gone with jam_charm per mille, the interval runs again. Petrified or
paralysed -> it acts when that ends, and a motion that is already running does not hit any more.
A draw is made only while the state is there. Not here: skills of minions (the simulator has none), the walk of a petrified minion.
"""
from decimal import Decimal as D
from heapq import heapify

from boss_tab import script,sec
from sp46 import Patterns

CLOSE = D('.05')                                      # the fixed times of sp46 and the script differ by less
CLOCK = ('summon','hide','appeal','faith_check','burn','angel_loop')      # sp46 events of the bosses with jam_skills
EFFECTS = ('land','bless','dread','sinner','fanatic','grace','cure','boast','stardust')       # frames of a motion


class Jam:
    @property
    def faith(self):
        """Level of 천사 now."""
        return max(0,self._faith-2) if self._faith and self.pattern=='천사' and self.enemies[0].active(5,self.now) else self._faith

    @faith.setter
    def faith(self,n):
        self._faith = n

    def numb(self,n):
        e = self.enemies[n]
        return e.active(3,self.now) or e.active(4,self.now)

    def jammed(self,name):
        """Asked once, when a skill of the boss starts."""
        e = self.enemies[0]
        if name not in self.val['jam_skills'] or not (e.active(6,self.now) or e.active(5,self.now)):
            return False
        event = name,self.ordinal('enemy_jam',name)
        if not e.active(6,self.now) and self.streams.priority(self.pattern,'enemy_jam',event,0)*1000>=self.val['jam_charm']:
            return False
        self.note('jam',skill=name)
        return True

    # ---- lines 1 and 2: the script and the fixed times of sp46 run side by side
    def run_script(self,phase,part,n):
        rows = script(self.pattern,phase)
        if n==len(rows[part]):
            part,n = 'loop',0
        kind,*x = rows[part][n]
        if kind=='skill' and self.jammed(x[0]):
            self.skip(sec(x[1]))
            self.run_script(phase,part,n+1)
        else:
            super().run_script(phase,part,n)

    def skip(self,length):
        """Everything that sp46 has later comes earlier by the length of the skill. No sp46 event belongs to a skill of jam_skills."""
        start = self.boss_now()
        def clock():
            for x in tuple(self.q):
                if getattr(x[3],'__func__',None) is Patterns.dispatch and x[4][0]==self.phase and x[4][1].__name__ in CLOCK:
                    yield x,self.boss_at(x[0])
        for x,t in clock():
            if x[4][1].__name__=='angel_loop' and t<=start+CLOSE:         # due now: it has to set its next round first
                self.q.remove(x)
                heapify(self.q)
                self.dispatch(*x[4])
        moved = {x[2]:self.battle_at(max(start,t-length)) for x,t in clock() if t>start+CLOSE}
        self.q[:] = [(moved.get(x[2],x[0]),*x[1:]) for x in self.q]
        heapify(self.q)

    # ---- the assault and the last line
    def step(self,name,part,n):
        rows = self.tab['scripts'][name][part]
        if n==len(rows):
            part,n = 'loop',0
            rows = self.tab['scripts'][name][part]
        kind,*x = rows[n]
        if kind in ('skill','pick') and self.jammed(x[0] if kind=='skill' else x[0][0][1]):     # asked before the pick
            self.step(name,part,n+1)
        else:
            super().step(name,part,n)

    # ---- minions
    def add_attack(self,n,key):
        if not self.held(n,key,self.add_attack):
            super().add_attack(n,key)

    def add_mend(self,n,key,*args):
        if not self.held(n,key,self.add_mend,*args):
            super().add_mend(n,key,*args)

    def mend_land(self,n,key,*args):
        if n in self.adds and self.enemy_key(n)==key and self.numb(n):
            return
        super().mend_land(n,key,*args)

    def held(self,n,key,again,*args):
        """True: the action does not begin now, `again` is asked later."""
        if n in self.adds and self.enemy_key(n)==key:
            e = self.enemies[n]
            if self.numb(n):
                if 'stone' in self.s.foe_rules:
                    token = self.ordinal('petrified',key)
                    self.petrified[n] = key,token,again,args
                    self.at(max(e.until.get(3,self.now),e.until.get(4,self.now)),2,self.stir,n,key,token)
                    return True
                self.at(max(e.until.get(3,self.now),e.until.get(4,self.now)),2,again,n,key,*args)
                return True
            if (e.active(5,self.now) and not e.active(6,self.now) and not self.outside(n) and (self.can_mend(n,*args) if again.__name__=='add_mend' else self.reaches(n)) and
                    self.streams.chance('add','jam',key,self.ordinal('add_jam',key),'jam',0,self.val['jam_charm'])):
                self.at(self.now+D(str(self.add_row(n)['interval'])),2,again,n,key,*args)
                return True
        return False

    def add_land(self,n,key,*args):
        if n in self.adds and self.enemy_key(n)==key and self.numb(n):
            return
        super().add_land(n,key,*args)


def frame(name):
    def run(self,*args):
        if not self.numb(0):
            getattr(super(Jam,self),name)(*args)
    run.__name__ = name
    return run


for _name in EFFECTS:
    setattr(Jam,_name,frame(_name))
