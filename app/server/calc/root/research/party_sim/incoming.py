"""Real enemy damage against members, SP46 P1/P2. ON only.

Scenario.db_incoming = (boss ATK P1, boss ATK P2, add ATK, mode), () = off, None = db_contract.INCOMING.
db_boss_buffs off (main cards): an attack only aims, does its direct damage and heals its side. Every state it would lay on
a member and every stat change is left out: hunger, burn, blizzard, gospel (Martyrdom, death at level 5), DEF and ATK
changes, PeaceMind. A key of incoming.json that is not in PLAIN counts as a state, so the gimmick of a new boss stays
out until it is named here. On: LAID and STATES run, an unknown key is refused. An unknown target rule is always refused,
since its direct damage would vanish.
    mode bit 2: measure only. The 2% front trial stays, and self.taken records what the real attacks would take.
    mode bit 4: every row can be reached by the short boxes (upper bound of the standing distance).
    mode bit 8: a projectile strikes its target only, not its neighbours (lower bound of the landing boxes).
Replaces the assumed 2% front trial. Dodging uses the same stat, reward and event names as that trial.
Every draw is keyed by (source, event, member), so a member who is not hit shifts no other draw.
Assists are never struck: includeAssist is 0 in every boss clip (SkillExtensions.FilterByIncludeAssistAsTarget).
"""
from collections import Counter,defaultdict
from decimal import Decimal as D
from functools import lru_cache
import json
from math import floor,hypot
from pathlib import Path

from boss_buffs import BossScript,table
from chardb import chars
from db_contract import enemy_attack
from spatial import SET

BURN,HUNGER,BLIZZARD = 15,30,30          # per mille of max HP: per second, per second and stack, per action
ACTIONS = ('normal','self_skill','fc_attack')
REPEAT_WAIT = .5                         # IngameRuleAsset _actionIntervalTimer
PLAIN = {'t','rate','who','reach','n','k','res','faith','splash','ice','satiety','heal','width'}
AIMED = {'box','all','front1','nearest','random_front','random','hp_high','gospel_min','heal'}
LAID = {'hunger','hungry','gospel','burn'}
STATES = {'blizzard','martyr'}            # actions without direct damage, only with db_boss_buffs
CANNOT_ACT = {2,3,4}                     # freeze, stone, paralysis: CharacterCanAvoidanceCondition refuses the dodge


@lru_cache(None)
def stands():
    return json.loads(Path(__file__).with_name('standing.json').read_bytes())


def valid(v):
    return v==() or (type(v) is tuple and len(v)==4 and all(type(x) is int and x>=0 for x in v) and v[3] in range(0,16,2))


def splits(attack,defence,rate,bucket,content):
    import combat
    return combat.damage(attack,defence,rate/1000,bucket=bucket,content=content)


class Incoming(BossScript):
    member_hits = True

    def __init__(self,*args):
        super().__init__(*args)
        self.init_incoming()

    def init_incoming(self):
        self.atk = enemy_attack(self.s,self.pattern)
        self.buffed = self.s.db_boss_buffs
        self.measure,self.reach_all,self.single = (bool(self.atk[3]&k) for k in (2,4,8))
        self.taken = defaultdict(Counter)            # (member, source) -> hits, fraction, biggest
        self.hunger,self.gospel_level = Counter(),Counter()
        self.gospel_down,self.chains,self.rolled = {},{},{}
        self.blizzard = self.peace = False
        self.idle,self.normal_end = D(0),D(0)
        self.burns = Counter()
        self.repeats = Counter()                     # add -> repeats in a row
        if not hasattr(self,'inbound'):
            self.inbound = {}
        self.stand = {i:self.standing(i) for i in self.field}

    def standing(self,i):
        """Metres from the boss face, standing.json by row and weapon."""
        row = 'front' if i in self.p.front else 'back'
        return stands()[row][str(chars()[i]['weapon_type'])][self.s.db_standing]

    def start_script(self,phase):
        self.idle,self.normal_end = D(0),self.now

    def normals(self,phase,span):
        """The normal timer only runs in Wait/Move and restarts when the motion ends."""
        every = D(str(table()['boss'][self.pattern]['interval'][phase-1]))
        cur,end = self.now,self.now+span
        while True:
            if self.normal_end>cur:
                cur,self.idle = self.normal_end,D(0)
            if cur>=end:
                return
            due = cur+every-self.idle
            if due>end:
                self.idle += end-cur
                return
            self.act('Attack001',due)
            self.normal_end = due+D(str(table()['actions'][self.pattern+'/Attack001']['length']))
            self.idle,cur = D(0),due

    # ---- who is hit
    def group(self,h,event):
        ids = [i for i in self.field if self.present(i)]
        who = h['who']
        def draw(i):
            return self.streams.priority(self.pattern,'enemy_target',event[:3],i)
        if who=='all':
            return ids
        if who=='box':
            return [i for i in ids if self.reach_all or i in self.p.front or self.stand[i]-.5<=h['reach']]
        near = lambda i:(i not in self.p.front,self.stand[i],self.lanes.get(i,0),i)
        if who=='front1':
            return sorted(ids,key=near)[:1]
        if who=='nearest':
            if h['k']==0:
                four = sorted(ids,key=near)[:4]
                self.punished = [four[k%len(four)] for k in range(4)] if four else []
            i = self.punished[h['k']] if self.punished else None
            return [i] if i in ids else []
        n = h.get('n',1)
        if 'res' in h:
            n += min(5,self.resonance//10)
        if 'faith' in h:
            n += self.faith
        if who=='random_front':
            return sorted((i for i in ids if i in self.p.front),key=lambda i:self.streams.priority(self.pattern,'enemy_target',event,i))[:n]
        if who=='random':
            key = event if self.pattern=='복음' else event[:3]
            picked = sorted(ids,key=lambda i:self.streams.priority(self.pattern,'enemy_target',key,i))[:n]
        elif who=='hp_high':                          # one projectile each, its landing box has no target limit
            centres = sorted(ids,key=lambda i:(-self.channels.hp[i],near(i)))[:n]
            return [(i,k) for k,c in enumerate(centres) for i in ids if self.close(i,c,h['splash'])]
        elif who=='gospel_min':
            picked = sorted(ids,key=lambda i:(self.gospel_level[i],draw(i)))[:1]
            if event[3]==0:
                self.marked = picked
            picked = [i for i in getattr(self,'marked',picked) if i in ids]
        else:
            raise ValueError(who)
        if 'splash' in h and picked:
            c = picked[0]
            picked = [i for i in ids if self.close(i,c,h['splash'])]
        return picked

    def close(self,i,c,half):
        """Landing box of half width `half` around c, member half width 0.5. Depth from standing.json, as for the 8 m
        boxes. Nothing moves a member sideways, so the lane is the one of the starting formation (spatial.SET)."""
        if self.single:
            return i==c
        a,b = (SET[self.field.index(j)][1] for j in (i,c))
        return abs(self.stand[i]-self.stand[c])<=half+.5 and abs(a-b)<=half+.5

    # ---- enemy ATK
    def enemy_up(self,n):
        """Per mille on ATK of enemy slot n, 0 is the body."""
        return self.own_buffs(self.enemy_key(n)) if self.buffed and n in self.enemies else 0

    def boss_hit(self,h,name,event):
        if h['who'] not in AIMED|STATES:
            raise ValueError('unknown target rule of a boss attack',self.pattern,name,h['who'])
        if not self.buffed:
            if h['who'] in STATES:
                return
            h = {k:v for k,v in h.items() if k in PLAIN}
        elif set(h)-PLAIN-LAID:
            raise ValueError('unknown state of a boss attack',self.pattern,name,sorted(set(h)-PLAIN-LAID))
        if h['who']=='blizzard':
            self.blizzard = True
            return
        if h['who']=='martyr':
            self.martyr(event)
            return
        if h['who']=='heal':
            if not self.measure:
                self.heal_side(h)
            return
        base = self.atk[min(1,self.phase-1)]
        attack = base*(1000+self.enemy_up(0))//1000
        info = table()['boss'][self.pattern]
        crit = info['crit']+(70*self.satiety_now() if self.buffed and self.pattern=='기아' else 0)+int(1000*self.reduction)*(self.buffed)
        cdmg = info['crit_damage']+int(2000*self.reduction)*(self.buffed)
        for i in self.group(h,event):
            hit = event
            if type(i) is tuple:
                i,k = i
                hit = (*event,k)
            rate = h['rate']+h.get('ice',0)*self.ice+h.get('hungry',0)*self.hunger[i]+h.get('faith',0)*self.faith
            if not self.enemy_hit(i,attack,rate,name!='Attack001',(self.pattern,name),hit,crit,cdmg,True):
                continue
            if self.pattern=='혜성' and name=='Attack001' and not self.measure:
                self.resonate(1)                      # NormalAttackResonanceStackEffect: every damaging hit, no dodge
            if h.get('hunger'):
                self.starve(i,h['hunger'])
            if h.get('gospel'):
                self.gospel_level[i] = min(5,self.gospel_level[i]+h['gospel'])
            if 'burn' in h:
                self.ignite(i,*h['burn'],event)

    def heal_side(self,h):
        """Attack001 of 천사 heals the adds in its box. containSelf 0: not the boss."""
        x = self.pose()[0]
        for n in tuple(self.adds):
            if abs(self.point(n)[0]-x)<=(h['width']+self.bodies[n][2])/2+1e-8:
                self.heal_enemy(n,h['heal'])

    def note(self,event,**args):
        if event=='revelation':
            self.peace = args['branch']=='PeaceMind'
        super().note(event,**args)

    # ---- one hit on one member
    def enemy_hit(self,i,attack,rate,skill,source,event,crit=50,cdmg=1560,boss=False):
        """True when it connects."""
        if not self.present(i):
            return False
        c = self.channels
        b = c.values[i]
        if self.avoids(i,source,event):
            return False
        if self.invincible.get(i,0)>self.now:         # after the dodge: an invincible member still dodges
            return False
        if not rate:
            return True
        k = 55 if skill else 53
        mod = 1000+b[51]-b[52]+b[k]-b[k+1]
        if boss:
            mod += b[57]-b[58]+100*self.gospel_level[i]-500*(self.peace and self.buffed)
        roll = .95+.1*self.streams.priority(source[-1],'incoming',event,i,'damage') if self.s.damage_roll else 1
        if self.streams.priority(source[-1],'incoming',event,i,'crit')*1000<crit:
            roll *= cdmg/1000
        defence = c.stats(i)['defence']*(.5 if self.gospel_down.get(i,0)>self.now else 1)
        damage = splits(attack,defence,rate,max(0,mod)/1000,roll)
        self.hurt(i,damage,source,event)
        return True

    def avoids(self,i,source,event):
        """SkillEffectExecutor.CheckAvoidance: one roll and one reward per use of a skill and target, kept for every hit."""
        key = (*event[:3],i)
        if key not in self.rolled:
            dodge = 0 if CANNOT_ACT&self.ailments.get(i,set()) else self.channels.stats(i)['dodge']-self.channels.values[i][71]
            self.rolled[key] = self.streams.chance(i,'avoid',source[-1],event[:3],'avoid',i,max(0,dodge-1))
            if self.rolled[key]:
                self.taken[i,source]['dodged'] += 1
                if not self.measure:
                    self.dodge_success(i,event)
        return self.rolled[key]

    def hurt(self,i,damage,source,event,shield=True):
        if damage<=0 or not self.present(i):
            return
        t = self.taken[i,source]
        part = damage/float(self.channels.stats(i)['hp'])
        t['hits'] += 1
        t['fraction'] += part
        t['biggest'] = max(t['biggest'],part)
        if self.measure:
            return
        if shield:
            damage = self.absorb(i,damage)
        if not damage:
            return
        left = float(self.channels.hp[i])/1000
        self.emit_db('enemy_hit',i,value=damage,source=source,event=event,part=part,before=left)
        self.incoming(i,damage,event)

    def leave(self,i):
        """Death clears every buff (BuffController.ResetAllBuffs). No member of the field left alive is a defeat."""
        super().leave(i)
        self.hunger[i] = self.gospel_level[i] = 0
        self.gospel_down.pop(i,None)
        self.at(self.now,101,self.check_defeat)

    def check_defeat(self):
        """EliminateAdventuresObserver counts front and back, not the assists. The fight ends at once."""
        if not self.measure and not any(self.channels.hp[i] for i in self.field):
            self.lost = self.now
            self.note('defeat')
            self.q.clear()

    def absorb(self,i,damage):
        """Barrier (buff type 1). The value of the timed grant is spent, earliest end first."""
        for key,(v,end) in sorted(((k,v) for k,v in self.timed.items() if k[0]==i and k[1]==1 and v[1]>self.now),key=lambda x:x[1][1]):
            used = min(v,damage)
            damage -= used
            self.taken[i,'barrier']['absorbed'] += int(used)
            self.put_timed(key,(v-used,end))
            if not damage:
                break
        return damage

    # ---- losses in proportion to max HP
    def starve(self,i,n):
        if not self.hunger[i]:
            self.burns[i,'hunger'] += 1
            self.at(self.now+1,0,self.hunger_tick,i,self.burns[i,'hunger'])
        self.hunger[i] = min(99,self.hunger[i]+n)

    def hunger_tick(self,i,token):
        if self.burns[i,'hunger']!=token or not self.hunger[i] or not self.present(i):
            return
        self.hurt(i,floor(self.channels.stats(i)['hp']*HUNGER/1000)*self.hunger[i],(self.pattern,'飢餓'),('enemy','hunger',token,self.now),False)
        self.at(self.now+1,0,self.hunger_tick,i,token)

    def heal_clip(self,i,j,value,op,event=(),ability=False):
        if self.peace and self.buffed and not self.measure:             # 天啓 PeaceMind: healing given -100%
            return
        if value>0 and self.hunger[j]:
            self.hunger[j] -= 1
        super().heal_clip(i,j,value,op,event,ability)

    def ignite(self,i,chance,seconds,event):
        from status_effects import Landing
        if i not in self.inbound:
            self.inbound[i] = Landing(('player',i),(0,)*6,self.streams)
        state = self.inbound[i]
        state.mods = self.channels.values[i]
        if state.status(1,chance,D(seconds),self.now,{},self.pattern,'enemy',event)!='applied':
            return
        self.burns[i,'burn'] += 1
        if not self.measure:
            self.abnormal(i,1,event)
        self.at(self.now+1,0,self.burn_tick,i,self.burns[i,'burn'],seconds)

    def burn_tick(self,i,token,left):
        if self.burns[i,'burn']!=token or not self.present(i) or not (self.measure or 1 in self.ailments[i]):
            return
        self.hurt(i,floor(self.channels.stats(i)['hp']*BURN/1000),(self.pattern,'炎上'),('enemy','burn',token,left),False)
        if left>1:
            self.at(self.now+1,0,self.burn_tick,i,token,left-1)
        else:
            self.ailments[i].discard(1)

    def martyr(self,event):
        """GospelMartyrdomAction: level 1-4 draws that many of four debuffs, level 5 dies through invincibility."""
        for i in list(self.field):
            n = self.gospel_level[i]
            if not n or not self.present(i):
                continue
            if n>=5:
                self.taken[i,(self.pattern,'殉教令 즉사')]['hits'] += 1
                if not self.measure:
                    self.invincible.pop(i,None)
                    self.emit_db('enemy_hit',i,value=99999999,source=(self.pattern,'殉教令 즉사'),event=event,part=99.,before=float(self.channels.hp[i])/1000)
                    self.incoming(i,99999999,event)
            else:
                order = sorted(range(4),key=lambda k:self.streams.priority(self.pattern,'martyr',(*event,k),i))[:n]
                if 1 in order:                         # DEF -50% 30 s. ATK, max HP and chain limits are not modelled
                    self.gospel_down[i] = self.now+30

    def emit_db(self,kind,i,**data):
        super().emit_db(kind,i,**data)
        if kind=='press':
            self.chains[data['chain']] = data['roster']
        elif kind=='fc_end':
            for j in self.chains.pop(data['chain'],()):
                self.gospel_level[j] = max(0,self.gospel_level[j]-1)
        elif self.blizzard and kind in ACTIONS and i in self.field:
            n = self.ordinal('blizzard',i)
            self.at(self.now,3,self.freeze_cost,i,n)

    def freeze_cost(self,i,n):
        if self.present(i):
            self.hurt(i,floor(self.channels.stats(i)['hp']*BLIZZARD/1000),(self.pattern,'ブリザード'),('enemy','blizzard',n),False)

    # ---- adds: walk, then motion + interval of the asset, or motion + 0.5 s after a successful repeat roll
    def create(self,key,roster):
        old = set(self.adds)
        super().create(key,roster)
        for n in self.adds:
            if n not in old:
                row = table()['adds'].get(str(self.adds[n]))
                if row and row['hits']:
                    x,z = self.point(n)
                    gx = self.pose()[0]-5.5
                    speed = self.space_db['enemies'].get(str(self.adds[n]),(None,3000))[1]/1000
                    walk = max(0,hypot(max(0,x-gx),z)-1.5)/speed
                    # The timer of ActionNormal starts when the unit is made, as for the members.
                    self.at(self.now+D(str(round(max(walk,row['interval']),3))),2,self.add_attack,n,self.enemy_key(n))

    def reaches(self,n):
        """With adds_move='hold' an add never leaves its spawn point, so it strikes only what its own attack box
        (spatial.json) covers from there. With 'advance' it has walked up to the front row."""
        if self.s.adds_move!='hold':
            return True
        x,z = self.point(n)
        _,_,width,attack = self.bodies[n]
        typ,reach,depth,_,high = attack or (1,1.5,1.8,0,1.5)
        gap = x-width/2-(self.pose()[0]-5.5)
        if typ==1:
            return gap<=(reach or high) and abs(z)<=depth/2+.5
        return gap<=high

    def add_attack(self,n,key):
        if n not in self.adds or self.enemy_key(n)!=key:
            return
        row = table()['adds'][str(self.adds[n])]
        if not self.reaches(n):
            self.at(self.now+D(str(row['interval'])),2,self.add_attack,n,key)
            return
        serial = self.ordinal('add_act',key)
        for k,(t,rate) in enumerate(row['hits']):
            self.at(self.now+D(str(t)),2,self.add_land,n,key,serial,k)
        # UnitAttackContinuous: the chance drops by 100 per mille per success, a failure starts over.
        wait = row['interval']
        if self.streams.chance('add','combo',key,serial,'combo',n,max(0,row['combo']-100*self.repeats[key])):
            self.repeats[key] += 1
            wait = REPEAT_WAIT
        else:
            self.repeats[key] = 0
        self.at(self.now+D(str(row['length']))+D(str(wait)),2,self.add_attack,n,key)

    def add_land(self,n,key,serial,k):
        if n not in self.adds or self.enemy_key(n)!=key:
            return
        row = table()['adds'][str(self.adds[n])]
        ids = [i for i in self.field if self.present(i)]
        if not ids:
            return
        event = ('add',key,serial,k)
        if row['who']=='far':
            i = max(ids,key=lambda i:(self.stand[i],i))
        elif row['who']=='random':
            i = min(ids,key=lambda i:self.streams.priority('add','enemy_target',event,i))
        else:
            z = self.point(n)[1]
            i = min(ids,key=lambda i:(i not in self.p.front,5*self.stand[i]+7.5*abs(self.lanes.get(i,0)-z),i))
        attack = self.atk[2]*(1000+self.enemy_up(n))//1000
        self.enemy_hit(i,attack,row['hits'][k][1],False,(self.pattern,'잡몹 평타'),event,row['crit'],row['crit_damage'])
