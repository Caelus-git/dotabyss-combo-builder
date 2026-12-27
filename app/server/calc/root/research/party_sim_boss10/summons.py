"""Summoned instances and their own timers. See db_summons.csv for asset provenance."""
from dataclasses import dataclass
from decimal import Decimal as D
from functools import lru_cache
import json
from math import hypot

import combat
from profiles import rows,require,freeze
from subscriptions import payloads
from clip_dispatch import boxes,execute_count
from spatial import intersects


MUZZLE = .9               # metres from the cannon to its muzzle (CharacterPartsPositionContainer)


@dataclass(frozen=True)
class Summon:
    prefab: int
    life: D
    ratio: int
    offset: tuple
    hits: tuple
    projectile: tuple
    aim: tuple = (0.,0.)     # targetOffset of the clip that threw the seed
    mirror: bool = False     # a second body of the caster, foes.py


@lru_cache(None)
def sources():
    return freeze({r['owner']:r for r in rows('db_summons')})


@lru_cache(None)
def projectiles():
    result = {}
    for row in rows('db_cannon'):
        d = json.loads(row['data'],parse_float=D)
        # The next pause begins when the Attack motion of the unit has ended (motion), not its effects (timeline).
        result[int(row['prefab'])] = (d['interval']+D(d['fire']),d['interval']+D(str(d['motion'])),
                                       d['speed'],d['delay'],d['damage'])
    return freeze(result)


def summon_spec(p,r):
    from skill_plan import tables
    src = sources()[r['owner']]
    d = json.loads(src['parameters'])
    require(src['asset']==r['clip_id'] and d['num']==1 and d['probability']==100
            and d['timeLimit']>0 and r['param_type']=='1','summon shape')
    off, = d['offsetPosition']
    ratio = int(D(str(json.loads(r['levels'])['level'+str(p.skill)]['paramRatio']))*10)
    for s in p.slots:
        for n in s.links:
            if n.effect==d.get('parameterAdditionAbilityEffectId') and n.kind=='SummonParameterAdditionRate':
                ratio += json.loads(payloads()[n.key]['effect'][0])['_additionRatePermille']
    hits = ()
    if src['wait']:
        # The servant's AttackIntervalAction precedes each autonomous action.
        clips = tables()[3][r['action_id']]
        hit, = [x for x in clips if x['event_kind']=='피해' and
                any(t['owner']==r['owner'] for t in json.loads(x['parent_candidates'] or '[]'))]
        wait = D(src['wait'])
        rate = json.loads(hit['levels'])['level1']['damage']
        # ExecuteSkillAction waits for the end of the Attack motion of the plant (motion), then AttackIntervalAction starts again.
        # The ChangeStateClip of the action belongs to the seed, not to the plant.
        hits = hit['owner'],wait+D(hit['local_start']),wait+D(src['motion']),rate
        require(hits[2]>hits[1]>0 and rate>0,'servant attack')
    prefab = d['prefab']['m_PathID']
    return Summon(prefab,D(str(d['timeLimit'])),ratio,(off['x'],off['z']),hits,projectiles().get(prefab,()),tuple(json.loads(src['aim'] or '[0, 0]')),r['clip_class']=='SummonMirrorSkillClip')


class Summons:
    def summon_clip(self,x,op,event):
        i,s = x.actor,op.value
        if s.mirror and 'statue' not in self.s.foe_rules:
            return
        if not self.present(i) or self.epochs[i]!=x.epoch:
            return
        self.end_servant(i)
        serial = (i,op.owner,self.ordinal('spawn',i,op.owner))
        end = self.now+s.life
        self.servants[i] = (serial,end)
        self.statues.pop(i,None)
        if s.mirror:
            self.statues[i] = self.pattern and (x.place or self.own_place(i)) or ()
        self.planted[i] = x.point and tuple(a+b+c for a,b,c in zip(x.point,s.offset,s.aim))
        self.cursor[i].summoned = True
        self.cursor[i].choose()
        point = x.point or self.positions[i]
        pos = tuple(a+b for a,b in zip(point,s.offset))
        # The cannon stands where the caster stood, 2 m further on, and stays there. An assist has no place: before the boss, as without the rule.
        site = 'flight' in self.s.aim_rules and self.pattern and s.projectile and (x.place or self.own_place(i))
        self.sites[i] = (site[0]+s.offset[0],site[1]+s.offset[1]) if site else ()
        self.emit_db('servant',i,identity=serial,until=end,ratio=s.ratio,position=pos,parent=x.parent)
        self.notify_db('ServantSummonExist',i,serial)
        self.at(end,0,self.end_servant,i,serial)
        if s.hits:
            self.at(self.now+s.hits[1],4,self.servant_attack,i,serial,s,0)
        elif s.mirror:
            self.at(self.now+self.plans[i].interval,4,self.statue_start,i,serial,s,0)
        elif s.projectile:
            self.at(self.now+s.projectile[0],4,self.servant_fire,i,serial,s,pos,0)

    def outlives(self,i):
        """SummonLifeController.DeathType: the statue goes with its caster (0, from the clip), cannon and plant stay for their time
        (1, a constant in SkillEffectSummonServant)."""
        return 'servants' in self.s.aim_rules and i in self.servants and i not in self.statues

    def servant_fire(self,i,serial,s,pos,shot):
        if i not in self.servants or self.servants[i][0]!=serial or not (self.present(i) or self.outlives(i)):
            return
        _,step,speed,delay,rate = s.projectile
        # Not a choice of the ready check (only that has the 10 m and the flag of new minions): 3102 is a hit check.
        ids = self.in_reach_of_hits() if self.pattern else self.live
        if self.pattern:
            pos = self.sites.get(i) or (self.face(0)[0]-4+s.offset[0],pos[1])
        scan = boxes()['1300014/ctx0/3102']
        ids = tuple(j for j in ids if intersects(scan,pos,self.point(j),self.bodies[j] if self.pattern else (1,1)))
        touch = 'flight' in self.s.aim_rules and self.pattern
        if touch:
            ids = tuple(j for j in ids if not self.in_the_air(j))
        if ids:
            def distance(j):
                x,z = self.point(j)
                return hypot(x-pos[0],z-pos[1])
            j = self.ranked(ids,'MostNearTarget',i,None,None)[0] if touch else min(ids,key=distance)
            if touch:
                pos = pos[0]+MUZZLE,pos[1]
            arrival = self.now+delay+D(str(distance(j)))/speed
            self.emit_db('servant_fire',i,identity=serial,index=shot,target=self.enemy_key(j),
                         estimated_arrival=arrival)
            # The 5s Throw timeline checks a moving box, not an arrival-only hit.
            # Assumption: one receipt per crossed body, update clock 60 Hz.
            start = self.now+delay
            self.at(start,4,self.cannon_tick,i,serial,s,shot,pos,self.point(j),start,arrival,0,set())
        if self.now+step<self.servants[i][1]:
            self.at(self.now+step,4,self.servant_fire,i,serial,s,pos,shot+1)          # with a pattern the place is looked up again

    def cannon_tick(self,i,serial,s,shot,pos,dest,start,arrival,tick,seen):
        owner = '1300014/ctx0/3104'
        box = boxes()[owner]
        fraction = float((self.now-start)/(arrival-start)) if arrival>start else 1.
        # executeCountType 0: the first frame in which the box touches somebody strikes all who are in it, and the ball is gone
        # (HitChangeStateClip -> Release).
        once = 'flight' in self.s.aim_rules and not execute_count('1300014/ctx0/3105')
        x,z = pos
        point = x+(dest[0]-x)*fraction,z+(dest[1]-z)*fraction
        for j in self.in_reach_of_hits() if self.pattern else self.live:
            e = self.enemies[j]
            if e.key in seen or e.flags&1 or once and self.pattern and self.in_the_air(j):
                continue
            if not intersects(box,point,self.point(j),self.bodies[j] if self.pattern else (1,1)):
                continue
            seen.add(e.key)
            event = (serial,shot)
            attack = self.channels.party[i]['atk']*s.ratio//1000
            st = self.foe_state(e)
            roll = .95+.1*self.streams.priority(i,owner,event,e.key,'damage') if self.s.damage_roll else 1
            weak,resist = self.matchup(i,j)
            value = combat.damage(attack,st.raw_defense,float(s.projectile[4])/100,content=roll,
                                  weak=weak,resist=resist,
                                  bucket=1+float(st.void)-(0 if j else self.reduction)-self.servant_cut(e))
            self.audit('hit',owner,event,e.key,value)
            self.emit_db('servant_hit',i,owner=owner,identity=serial,target=e.key,value=value,index=shot)
            self.credit_clip(j,value,i,event)
        if self.now<min(start+5,arrival) and not (once and seen):
            next_time = min(start+D(tick+1)/60,arrival)
            self.at(next_time,4,self.cannon_tick,i,serial,s,shot,pos,dest,start,arrival,tick+1,seen)
        else:
            self.emit_db('projectile_end',i,identity=serial,index=shot,count=len(seen))

    def servant_cut(self,e):
        return 0                                       # boss_tab.py: damage taken (52) of the enemy

    def end_servant(self,i,serial=None):
        if i not in self.servants or serial and self.servants[i][0]!=serial:
            return
        identity,_ = self.servants.pop(i)
        self.cursor[i].summoned = False
        self.cursor[i].choose()
        for owner,n,_,_,_ in self.listeners.get('ServantSummonExist',()):
            if i==owner:
                for key in tuple(self.timed):
                    source = key[3]
                    if isinstance(source,tuple) and source[0] in ('cap','grant'):
                        source = source[1]
                    if key[0]==i and key[2]==i and source==str(n.key):
                        self.clear_clip(key,self.timed[key][1])
        self.emit_db('servant_end',i,identity=identity)
        if serial and getattr(self,'auto',False) and i in self.gauge and self.present(i):
            self.check_ready(i)

    def plant_targets(self,i):
        """plant_box: the hit check of the servant of 1300019 has a box of 3 x 3.03 m at its own place: where the target
        stood when the seed was thrown, 1.5 m towards the party. It does not move. Before: everybody."""
        ids = self.in_reach_of_hits()
        place = self.planted.get(i)
        if 'plant_box' not in self.s.aim_rules or place is None:
            return ids
        return tuple(j for j in ids if intersects(boxes()['1300019/ctx0/4666'],place,self.point(j),self.bodies[j]))

    def servant_attack(self,i,serial,s,shot):
        if i not in self.servants or self.servants[i][0]!=serial or not (self.present(i) or self.outlives(i)):
            return
        owner,_,step,rate = s.hits
        p = self.channels.profiles[i]
        atk = self.channels.party[i]['atk']*s.ratio//1000
        event = (serial,shot)
        # None of the callers of CriticalRate.CalculateCritical is an action of a servant: it never rolls, like the cannon.
        crit = self.s.procs and 'servants' not in self.s.aim_rules and self.streams.crit(i,serial,shot,shot,
                                                 (p.crit+self.gear[i][1])*s.ratio//1000)
        mult = (p.crit_damage*s.ratio//1000)/1000 if crit else 1
        for j in self.plant_targets(i) if self.pattern else self.live:
            enemy = self.enemies[j]
            if enemy.flags&1:
                continue
            st = self.foe_state(enemy)
            roll = .95+.1*self.streams.priority(i,owner,event,enemy.key,'damage') if self.s.damage_roll else 1
            weak,resist = self.matchup(i,j)
            value = combat.damage(atk,st.raw_defense,rate/100,mult,content=roll,
                                  weak=weak,resist=resist,
                                  bucket=1+float(st.void)-(0 if j else self.reduction)-self.servant_cut(enemy))
            self.audit('hit',owner,event,enemy.key,value)
            self.emit_db('servant_hit',i,owner=owner,identity=serial,target=enemy.key,value=value)
            self.credit_clip(j,value,i,event)
        if self.now+step<self.servants[i][1]:
            self.at(self.now+step,4,self.servant_attack,i,serial,s,shot+1)
