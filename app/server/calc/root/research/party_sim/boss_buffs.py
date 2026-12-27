"""The boss's own ATK and DEF buffs, SP46 P1/P2. ON only, Scenario.db_boss_buffs (default False).

Off is the rule of the main cards: behaviour of the bosses only, neutral element, DEF 27. The damage taken by the body
of 연옥 per absorbed add (db_engine.give) and every state laid on members (incoming.py) follow it too. Healing, summons, faith
levels and the status resistance of hellfire are behaviour and do not depend on this switch.
Every buff adds to the same bracket as DEF downs. Values and times: incoming/INCOMING_KO.md sections 1 and 3.
"""
from decimal import Decimal as D
from functools import lru_cache
from pathlib import Path
import json

FAITH = ((200,10),(250,13),(300,16),(350,20),(400,25),(500,30))   # per mille, seconds, by faith (Appeal001A clip)
OWN = ('ice','integration')               # clips that only change the boss itself
COUNTED = ('resonance','pulsation')       # sp46 runs the one resonance counter


@lru_cache(None)
def table():
    return json.loads(Path(__file__).with_name('incoming.json').read_bytes())


class BossScript:
    """Clock of the boss's action list. later() drops everything when the phase changes."""
    member_hits = False

    def __init__(self,*args):
        super().__init__(*args)
        self.ice = self.sat = 0
        self.sat_since = D(0)
        self.layers,self.blessed = [],{}

    def begin(self,phase):
        super().begin(phase)
        self.start_script(phase)
        self.run_script(phase,'first',0)

    def start_script(self,phase):
        pass

    def resume_boss(self):
        super().resume_boss()
        self.after_hide()

    def after_hide(self):
        first = table()['scripts'][f'{self.pattern}/{self.phase}']['first']
        self.run_script(self.phase,'first',first.index(['hide'])+1)

    def run_script(self,phase,part,n):
        rows = table()['scripts'][f'{self.pattern}/{phase}'][part]
        if n==len(rows):
            part,n = 'loop',0
            rows = table()['scripts'][f'{self.pattern}/{phase}'][part]
        kind,*rest = rows[n]
        if kind=='hide':                              # sp46 calls resume_boss
            return
        span = D(str(rest[-1]))
        if kind=='skill':
            self.act(rest[0],self.now)
        elif kind=='wait':
            self.normals(phase,span)
        self.later(span,self.run_script,phase,part,n+1)

    def normals(self,phase,span):
        pass

    def act(self,name,start):
        serial = self.ordinal('enemy_act',self.pattern,name)
        for n,h in enumerate(table()['actions'][self.pattern+'/'+name]['hits']):
            if h['who'] not in COUNTED and (self.member_hits or h['who'] in OWN or 'satiety' in h):
                self.later(start+D(str(h['t']))-self.now,self.land,name,serial,n)

    def land(self,name,serial,n):
        # The assault phase itself is not modelled: the attacks of phase 2 go on after its entry.
        h = table()['actions'][self.pattern+'/'+name]['hits'][n]
        who = h['who']
        if who=='ice':
            self.ice += h['n']
        elif who=='integration':
            self.layers.append(self.now+30)
        else:
            self.boss_hit(h,name,('enemy',name,serial,n))
            if h.get('satiety'):
                self.feed(h['satiety'])

    def boss_hit(self,h,name,event):
        pass

    def satiety_now(self):
        return max(0,self.sat-int((self.now-self.sat_since)//5))

    def feed(self,n):
        old = self.satiety_now()
        self.sat_since = self.now if not old else self.sat_since+5*(self.sat-old)
        self.sat = old+n

    def predation(self):
        if self.cfg.reactions:
            self.feed(3+len(self.adds))
        super().predation()

    def bless(self,kind,level):
        if kind=='A':
            up,seconds = FAITH[level]
            for n in self.blessed_ids(kind,level):
                self.blessed[self.enemy_key(n)] = self.now+seconds,up
        super().bless(kind,level)

    def credit_clip(self,n,value,actor=None,event=None):
        if not n and self.ice:
            self.ice = max(0,self.ice-int(value//500))
        super().credit_clip(n,value,actor,event)

    def united(self,key):
        return sum(self.now<end for end in self.layers)

    def own_buffs(self,key):
        """Per mille on ATK and DEF of the enemy with this key."""
        up = 300*self.united(key)
        end,v = self.blessed.get(key,(0,0))
        up += v if self.now<end else 0
        if key==(self.pattern,'body'):
            up += {'빙하':20*self.ice,'기아':70*self.satiety_now(),'연옥':50*self.enemies[0].fire,'혜성':10*self.resonance}.get(self.pattern,0)
        return int(up)


class BossBuffs(BossScript):
    def foe_state(self,e):
        e.enemy.up = D(self.own_buffs(e.key))/1000
        return super().foe_state(e)


@lru_cache(None)
def variant(*bases):
    return type('+'.join(c.__name__ for c in bases),bases,{})