"""Rules of the main cards added after s6d4, one switch of Scenario each. All off = party_sim_ref_s6d4, event for event.

main_group  the minions that stand on the field when the fight starts (REVIEW_START_GROUP_KO.md, 복음 is an assumption).
            They count for the cap of 12. They walk in also under adds_move 'hold', which speaks of the place where an add appears.
late_death  late_death.py: 'minions' = nobody dies while a force chain runs, 'full' = also the first line of the boss: it changes
            after the chain and the next one is full. The score counts the full damage on the body in every mode.
kill_mana   a minion that is killed gives drop_energy / 1000 mana (REVIEW_MANA_KILL_KO.md section 5).
main_heart  연옥, BurnHeart: planned 業火 = 2 + burning members, our mana stops one per whole mana and is gone (as in boss_tab.py).
add_seat    the slot of an add leaves the random key of its repeated attack (only with db_incoming).
tab_walk    tab_walk.py: minions walk up to the member they aim at. Nothing is left to bound: only with adds_move 'advance'.
gear2       always-on options of the weapons (gear_runtime.py), not a rule of this file.
"""
from decimal import Decimal as D
from functools import lru_cache
from pathlib import Path
import hashlib
import json

from inputs import AIMS,FOE_RULES
from spatial import body

HEART = (0,30.8)                                      # BurnHeart in line 1, seconds after its begin (scripts of incoming.json)
SWITCHES = ('main_group','late_death','kill_mana','main_heart','add_seat','tab_walk')


@lru_cache(None)
def table():
    return {k:v['v'] if 'v' in v else {b:x['v'] for b,x in v.items()}
            for k,v in json.loads(Path(__file__).with_name('main_rules.json').read_bytes()).items()}


@lru_cache(None)
def fingerprint():
    return hashlib.sha256(Path(__file__).with_name('main_rules.json').read_bytes()).hexdigest()


def main_card(gem,mode,length,adds_move='advance',**kw):
    """Scenario of a main card with every rule that is decided. kw: Scenario fields to change, armour=True for the recommended armour.
    The line of the boss changes after the chain, what went beyond is taken off the next line ('carry'). jam is a rule of the boss tab, the main patterns have none."""
    from dataclasses import replace
    from boss_scenario import card
    return replace(card(gem,mode,length,adds_move),**{**dict(db_effects=True,equipment_crit=None,main_group=True,late_death='carry',kill_mana=True,
                   main_heart=True,add_seat=True,gear2=True,cast_safe=('skill','dot','state'),
                   hit_rules=('crit','order','lane'),bond=5,heal_atk=True,crest_stats=True,burn_hurt='data',foe_rules=FOE_RULES,aim_rules=AIMS),**kw})


def switches(s):
    return tuple((k,getattr(s,k)) for k in SWITCHES if getattr(s,k))


class MainRules:
    """In the MRO behind TabWalk and LateDeath, before Incoming, BossBuffs and Simulation. Not in the boss tab."""
    def begin(self,phase):
        roster = table()['start_group'][self.pattern]
        if phase==1 and self.s.main_group and roster:
            self.phase = phase
            self.create((self.pattern,0,'intro',0,0),roster)
        super().begin(phase)

    def place(self,key,j,n,enemy):
        if key[2]!='intro':
            return super().place(key,j,n,enemy)
        v = table()['start_place']
        x,z = v['x']+v['step']*j,float(v['z'][j%len(v['z'])])
        self.point_cache.pop(n,None)
        self.locations[n] = x,z,float(self.now)
        self.bodies[n] = body(enemy,self.space_db)
        return n,None,x,z

    def holds(self,n):
        return super().holds(n) and self.enemy_key(n)[2]!='intro'

    def remove_add(self,n,reason,*args):
        energy = table()['drop_energy'][str(self.adds[n])] if self.s.kill_mana and reason=='kill' else 0
        super().remove_add(n,reason,*args)
        if energy:
            self.mana_orb('clock',D(energy)/1000,'enemy_drop')

    def combo_seat(self,n):
        return 0 if self.s.add_seat else super().combo_seat(n)

    # ---- 연옥
    def phase_연옥(self):
        super().phase_연옥()
        if self.s.main_heart and self.phase==1:
            v = table()['heart']
            for start in HEART:
                self.later(start+v['count'],self.count_burning,v)

    def burn(self):
        if not self.s.main_heart:
            super().burn()

    def count_burning(self,v):
        burning = sum(1 for i in self.field if self.present(i) and 1 in self.ailments.get(i,())) if self.s.db_incoming is not None else 0
        self.later(D(str(v['absorb']))-D(str(v['count'])),self.drink,v,v['base']+burning)

    def drink(self,v,planned):
        taken = min(D(planned),self.out.mana)
        self.out.mana -= taken
        self.audit('mana','burnheart',self.now,'clock',-taken)
        self.emit_db('mana','clock',value=-taken,source='burnheart')
        self.later(v['delay'],self.kindle,planned-int(taken))

    def kindle(self,n):
        self.set_fire(self.hellfire+n)
        self.note('burn',stacks=self.hellfire,added=n)
