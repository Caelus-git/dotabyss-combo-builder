"""Summoned instances and their own timers. See db_summons.csv for asset provenance."""
from dataclasses import dataclass
from decimal import Decimal as D
from functools import lru_cache
import json
from math import hypot

import combat
from profiles import rows,require,freeze
from subscriptions import payloads
from clip_dispatch import boxes
from spatial import intersects


@dataclass(frozen=True)
class Summon:
    prefab: int
    life: D
    ratio: int
    offset: tuple
    hits: tuple
    projectile: tuple


@lru_cache(None)
def sources():
    return freeze({r['owner']:r for r in rows('db_summons')})


@lru_cache(None)
def projectiles():
    result = {}
    for row in rows('db_cannon'):
        d = json.loads(row['data'],parse_float=D)
        result[int(row['prefab'])] = (d['interval']+D(d['fire']),d['interval']+d['timeline'],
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
        transition, = [x for x in clips if x['event_kind']=='상태변경' and x['timeline_pid']==r['timeline_pid']]
        wait = D(src['wait'])
        rate = json.loads(hit['levels'])['level1']['damage']
        hits = hit['owner'],wait+D(hit['local_start']),wait+D(transition['local_start'])-D(r['local_start']),rate
        require(hits[2]>hits[1]>0 and rate>0,'servant attack')
    prefab = d['prefab']['m_PathID']
    return Summon(prefab,D(str(d['timeLimit'])),ratio,(off['x'],off['z']),hits,projectiles().get(prefab,()))


class Summons:
    def summon_clip(self,x,op,event):
        i,s = x.actor,op.value
        if not self.present(i) or self.epochs[i]!=x.epoch:
            return
        self.end_servant(i)
        serial = (i,op.owner,self.ordinal('spawn',i,op.owner))
        end = self.now+s.life
        self.servants[i] = (serial,end)
        self.cursor[i].summoned = True
        self.cursor[i].choose()
        point = x.point or self.positions[i]
        pos = tuple(a+b for a,b in zip(point,s.offset))
        self.emit_db('servant',i,identity=serial,until=end,ratio=s.ratio,position=pos,parent=x.parent)
        self.notify_db('ServantSummonExist',i,serial)
        self.at(end,0,self.end_servant,i,serial)
        if s.hits:
            self.at(self.now+s.hits[1],4,self.servant_attack,i,serial,s,0)
        elif s.projectile:
            self.at(self.now+s.projectile[0],4,self.servant_fire,i,serial,s,pos,0)

    def servant_fire(self,i,serial,s,pos,shot):
        if i not in self.servants or self.servants[i][0]!=serial or not self.present(i):
            return
        _,step,speed,delay,rate = s.projectile
        ids = self.candidates() if self.pattern else self.live
        if self.pattern:
            pos = (self.face(0)[0]-4+s.offset[0],pos[1])
        scan = boxes()['1300014/ctx0/3102']
        ids = tuple(j for j in ids if intersects(scan,pos,self.point(j),self.bodies[j] if self.pattern else (1,1)))
        if ids:
            def distance(j):
                x,z = self.point(j)
                return hypot(x-pos[0],z-pos[1])
            j = min(ids,key=distance)
            arrival = self.now+delay+D(str(distance(j)))/speed
            self.emit_db('servant_fire',i,identity=serial,index=shot,target=self.enemy_key(j),
                         estimated_arrival=arrival)
            # The 5s Throw timeline checks a moving box, not an arrival-only hit.
            # Assumption: one receipt per crossed body, update clock 60 Hz.
            start = self.now+delay
            self.at(start,4,self.cannon_tick,i,serial,s,shot,pos,self.point(j),start,arrival,0,set())
        if self.now+step<self.servants[i][1]:
            self.at(self.now+step,4,self.servant_fire,i,serial,s,pos,shot+1)

    def cannon_tick(self,i,serial,s,shot,pos,dest,start,arrival,tick,seen):
        owner = '1300014/ctx0/3104'
        box = boxes()[owner]
        fraction = float((self.now-start)/(arrival-start)) if arrival>start else 1.
        x,z = pos
        point = x+(dest[0]-x)*fraction,z+(dest[1]-z)*fraction
        for j in self.candidates() if self.pattern else self.live:
            e = self.enemies[j]
            if e.key in seen or e.flags&1:
                continue
            if not intersects(box,point,self.point(j),self.bodies[j] if self.pattern else (1,1)):
                continue
            seen.add(e.key)
            event = (serial,shot)
            attack = self.channels.party[i]['atk']*s.ratio//1000
            st = self.foe_state(e)
            roll = .95+.1*self.streams.priority(i,owner,event,e.key,'damage') if self.s.damage_roll else 1
            value = combat.damage(attack,st.raw_defense,float(s.projectile[4])/100,content=roll,
                                  weak=bool(self.s.weak and self.s.weak[j]),
                                  bucket=1+float(st.void)-(0 if j else self.reduction))
            self.audit('hit',owner,event,e.key,value)
            self.emit_db('servant_hit',i,owner=owner,identity=serial,target=e.key,value=value,index=shot)
            self.credit_clip(j,value,i,event)
        if self.now<min(start+5,arrival):
            next_time = min(start+D(tick+1)/60,arrival)
            self.at(next_time,4,self.cannon_tick,i,serial,s,shot,pos,dest,start,arrival,tick+1,seen)
        else:
            self.emit_db('projectile_end',i,identity=serial,index=shot,count=len(seen))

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
        if serial and getattr(self,'auto',False) and i in self.gauge:
            self.check_ready(i)

    def servant_attack(self,i,serial,s,shot):
        if i not in self.servants or self.servants[i][0]!=serial or not self.present(i):
            return
        owner,_,step,rate = s.hits
        p = self.channels.profiles[i]
        atk = self.channels.party[i]['atk']*s.ratio//1000
        event = (serial,shot)
        crit = self.s.procs and self.streams.crit(i,serial,shot,shot,
                                                 (p.crit+self.gear[i][1])*s.ratio//1000)
        mult = (p.crit_damage*s.ratio//1000)/1000 if crit else 1
        for j in self.candidates() if self.pattern else self.live:
            enemy = self.enemies[j]
            if enemy.flags&1:
                continue
            st = self.foe_state(enemy)
            roll = .95+.1*self.streams.priority(i,owner,event,enemy.key,'damage') if self.s.damage_roll else 1
            value = combat.damage(atk,st.raw_defense,rate/100,mult,content=roll,
                                  weak=bool(self.s.weak and self.s.weak[j]),
                                  bucket=1+float(st.void)-(0 if j else self.reduction))
            self.audit('hit',owner,event,enemy.key,value)
            self.emit_db('servant_hit',i,owner=owner,identity=serial,target=enemy.key,value=value)
            self.credit_clip(j,value,i,event)
        if self.now+step<self.servants[i][1]:
            self.at(self.now+step,4,self.servant_attack,i,serial,s,shot+1)
