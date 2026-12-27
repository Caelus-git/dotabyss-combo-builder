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
from spatial import LANE,SET

BURN,HUNGER,BLIZZARD = 15,30,30          # per mille of max HP: per second, per second and stack, per action
ACTIONS = ('normal','self_skill','fc_attack')
from spatial import FAR,FLYERS,INTO_SPEED,START

HEALS = {'2003':('.55','1.55'),'2013':('1.233','1.683')}      # seconds to the heal, length of the motion
LOOK = D('.1')                             # shortest time to the next look of a healer. The game looks in every frame while it walks or is itself the lowest
HEALERS,HEAL_REACH = ('2003','2013'),7.  # minions that heal: 魔導士 and the adventurer with a book, 2 x 3.5 m
ADD_THREAT,BOSS_THREAT = 10,5             # HateStatus.NormalAttackHate of the attacker: weapon_type_asset of the minions, of the bosses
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

    def interval(self,phase):
        return table()['boss'][self.pattern]['interval'][phase-1]

    def normals(self,phase,span):
        """The normal timer only runs in Wait/Move and restarts when the motion ends."""
        every = D(str(self.interval(phase)))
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
    def boss_reaches(self,i):
        """aims/boss_aerial.csv: all skills of 연옥 have _isAerialHit 0 and no clip has a value of its own. A normal attack keeps the value of
        the last skill (nothing clears it). The damage of the other five reaches fliers: 빙하, 기아, 천사 by the skill, 혜성 and 복음 by the
        clip (their skills are 0). The Summon of 기아 is 0, but a skill with 1 always follows before the next normal attack."""
        return i not in FLYERS or self.pattern!='연옥' or 'aerial' not in self.s.aim_rules

    def group(self,h,event):
        ids = [i for i in self.field if self.present(i) and self.boss_reaches(i)]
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
            tie = self.field.index if 'order' in self.s.hit_rules else near
            centres = sorted(ids,key=lambda i:(-self.channels.hp[i],tie(i)))[:n]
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
        side = LANE if 'lane' in self.s.hit_rules else 1
        return abs(self.stand[i]-self.stand[c])<=half+.5 and abs(a-b)*side<=half+.5

    # ---- enemy ATK
    def enemy_up(self,n):
        """Per mille on ATK of enemy slot n, 0 is the body."""
        up = self.own_buffs(self.enemy_key(n)) if self.buffed and n in self.enemies else 0
        return max(-1000,up-self.enemies[n].total(11,self.now)) if 'weaken' in self.s.foe_rules and n in self.enemies else up

    def enemy_dealt(self,n):
        """Per mille on the damage that enemy slot n deals."""
        return -self.enemies[n].total(42,self.now) if 'weaken' in self.s.foe_rules and n in self.enemies else 0

    def boss_force(self):
        """ATK, crit chance and crit damage of the body now, per mille."""
        attack = self.atk[min(1,self.phase-1)]*(1000+self.enemy_up(0))//1000
        info = table()['boss'][self.pattern]
        crit = info['crit']+(70*self.satiety_now() if self.buffed and self.pattern=='기아' else 0)+int(1000*self.reduction)*(self.buffed)
        return attack,crit,info['crit_damage']+int(2000*self.reduction)*(self.buffed)

    def add_row(self,n):
        return table()['adds'].get(str(self.adds[n]))

    def add_force(self,n):
        return self.atk[2]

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
        attack,crit,cdmg = self.boss_force()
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
        if self.safe(i):
            return 'state' not in self.s.cast_safe        # True: what the hit carries still lands
        if not rate:
            return True
        # UnitDamageCalculator.DamageModifier asks for 53 - 54 with skill type 10 and 11 only, for 55 - 56 with 20 and 30 only.
        # Skills of a boss are of type 80. No character gives any of the four to our side.
        mod = 1000+b[51]-b[52]+(0 if skill else b[53]-b[54])
        if self.s.foe_rules:
            mod += self.enemy_dealt(0 if boss else next((n for n in self.adds if self.enemy_key(n)==event[1]),None))
        if boss:
            mod += b[57]-b[58]+100*self.gospel_level[i]-500*(self.peace and self.buffed)
        roll = .95+.1*self.streams.priority(source[-1],'incoming',event,i,'damage') if self.s.damage_roll else 1
        once = 'crit' in self.s.hit_rules
        if self.streams.priority(source[-1],'incoming',event[:3] if once else event,0 if once else i,'crit')*1000<crit:
            roll *= cdmg/1000
        defence = c.stats(i)['defence']*(.5 if self.gospel_down.get(i,0)>self.now else 1)
        damage = splits(attack,defence,rate,max(0,mod)/1000,roll)
        if 'member_hate' in self.s.aim_rules and not skill:
            # Skills of a boss are of type DisasterBossSkill and add nothing.
            self.hold_grudge(i,self.enemy_key(0) if boss else event[1],BOSS_THREAT if boss else ADD_THREAT)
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
        if damage<=0 or not self.present(i) or self.safe(i,'skill' if shield else 'dot'):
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

    def hunger_key(self,i,token):                      # the boss tab counts instead of reading the clock
        return 'enemy','hunger',token,self.now

    def hunger_tick(self,i,token):
        if self.burns[i,'hunger']!=token or not self.hunger[i] or not self.present(i):
            return
        self.hurt(i,floor(self.channels.stats(i)['hp']*HUNGER/1000)*self.hunger[i],(self.pattern,'飢餓'),self.hunger_key(i,token),False)
        self.at(self.now+1,0,self.hunger_tick,i,token)

    def heal_clip(self,i,j,value,op,event=(),ability=False):
        if self.peace and self.buffed and not self.measure:             # 天啓 PeaceMind: healing given -100%
            return
        if value>0 and self.hunger[j]:
            self.hunger[j] -= 1
        super().heal_clip(i,j,value,op,event,ability)

    def ignite(self,i,chance,seconds,event):
        if self.safe(i,'state'):
            return
        from status_effects import Landing
        if i not in self.inbound:
            self.inbound[i] = Landing(('player',i),self.member_ep,self.streams)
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
            # A member of a force chain is invincible when the action starts, also one whose motion ends before the chain does.
            if kind!='fc_attack' or 'dot' not in self.s.cast_safe:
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
                row = self.add_row(n)
                if 'near_once' in self.s.aim_rules:
                    self.near_look(n,self.enemy_key(n))
                if {'newborn','last_two'}&set(self.s.aim_rules) and self.adds[n]!=self.soul:
                    # Spirits of the nightmare stay as they were: the recording shows them hit and killed, the code cannot say why.
                    self.fresh[n] = self.enemy_key(n)
                    self._candidate_stamp = None
                    if not (row and row['hits']) and not self.mends(n):
                        wait = row['interval'] if row else 2.1
                        self.at(self.now+D(str(wait)),2,self.first_heal,n,self.enemy_key(n))
                if self.mends(n):
                    self.at(self.now,2,self.add_mend,n,self.enemy_key(n),self.now+D(str(row['interval'])))
                if row and row['hits']:
                    # The timer of ActionNormal starts when the unit is made, as for the members.
                    self.at(self.now+D(str(round(max(self.first_walk(n),row['interval']),3))),2,self.add_attack,n,self.enemy_key(n))

    def wait_outside(self,n,again,*args):
        """True: it is still outside the battle area and asks again when it is inside (far_adds)."""
        into = self.outside(n)
        if into:
            if n in self.strolls and self.strolls[n][0]==self.enemy_key(n) and self.outside(n,self.point(n)[0]):
                x,z = self.point(n)                   # the edge has moved past the place where it stands
                self.strolls[n] = self.enemy_key(n),x,z,float(self.now),self.edge(),INTO_SPEED
            self.at(self.now+D(str(round(into+.0011,3))),2,again,n,*args)
        return bool(into)

    def first_deed(self,n):
        """A minion begins its first own action: from now on it can be chosen."""
        if self.fresh.pop(n,None) is not None:
            self._candidate_stamp = None

    # ---- Scenario.aim_rules 'add_heal'
    def mends(self,n):
        row = self.add_row(n)
        return 'add_heal' in self.s.aim_rules and bool(row) and str(row['asset'])[:4] in HEALS

    def heal_range(self,n):
        """(nearest, farthest) metres to the edge of the one it begins to heal, 10 % inside both ends of twice its range."""
        _,_,_,low,high = self.bodies[n][3]
        free = (1-START)/2*FAR*(high-low)
        return FAR*low+free,FAR*high-free

    def most_hurt(self,n=None):
        """SkillTargetType 10003 on its own side, itself and the boss included: the lowest share of HP, None when nobody is hurt.
        n: healer n wants to begin; only those that came within 10 m of the boss count (near_once), and a boss that is away counts as in
        first_heal. Without n: who receives, at the moment of the heal, no distance."""
        ids = [j for j in (0,*self.adds) if self.enemy_hp[j]<self.enemy_max[j] and
               (not j and n is not None or j in self.live and not self.enemies[j].flags&1)]
        if n is not None and 'near_once' in self.s.aim_rules:
            ids = [j for j in ids if not j or j==n or self.enemy_key(j) in self.entered]
        if not ids:
            return None
        return min(ids,key=lambda j:self.enemy_hp[j]/self.enemy_max[j])

    def heal_look(self,n):
        """What healer n sees (REVIEW_WHEN_HIT_KO.md 16, read twice): (the lowest one, can it begin, metres to walk, + to the right).
        IsAttackRange 9637-10030 takes the lowest one first and only then asks for the range, there is no second choice. IsInsideAttackArea
        6413: the body must overlap the box 0.7 to 6.3 m in front of the healer, so itself and what stands beside or behind it do not count.
        HealerMovePositionAction: the near edge of the body shall be 0.7 to 6.3 m away, back only to the edge of the battle area."""
        j = self.most_hurt(n)
        if j is None or j==n:
            return j,False,0.
        low,high = self.heal_range(n)
        x = self.point(n)[0]
        gap = x-self.point(j)[0]-self.bodies[j][2]/2
        begins = low-self.bodies[j][2]-1e-6<=gap<=high+1e-6
        if self.s.adds_move=='hold':
            return j,begins,0.
        if gap>high+1e-6:
            return j,begins,high-gap
        return j,begins,min(low-gap,max(0.,self.edge()-x)) if gap<low-1e-6 else 0.

    def can_mend(self,n,ready=0):
        return ready<=self.now and self.heal_look(n)[1]

    def add_mend(self,n,key,ready):
        """A healing minion looks around, and begins its normal attack if the pause is over (ready) and the lowest one of its side is in front of
        it in range. Whenever it stands it looks again only when its move timer is over (CheckAICoolTimeReady(Move): 1 s x 0.8 to 1.2 x 1.1).
        While it walks (3 m/s, both ways) it looks in every frame, here every 0.5 s and on arrival. When it is itself the lowest it stands,
        does not start the timer anew, and begins as soon as that changes, here every 0.1 s."""
        if n not in self.adds or self.enemy_key(n)!=key:
            return
        if self.wait_outside(n,self.add_mend,key,ready):
            return
        going = n in self.strolls and self.strolls[n][0]==key and self.strolls[n][1]!=self.strolls[n][4]
        until = self.heal_rest.get(n,(None,D(0)))
        if until[0]==key and until[1]>self.now and not going:
            self.at(until[1],2,self.add_mend,n,key,ready)
            return
        j,begins,need = self.heal_look(n)
        x,z = self.point(n)
        if begins and ready<=self.now:
            self.strolls[n] = key,x,z,float(self.now),x,1.
            self.first_deed(n)
            land,length = HEALS[str(self.add_row(n)['asset'])[:4]]
            serial = self.ordinal('add_act',key)
            self.at(self.now+D(land),2,self.mend_land,n,key,serial)
            self.at(self.now+D(length),2,self.add_mend,n,key,self.now+D(length)+D(str(self.frozen_wait(n,self.next_wait(n,key,serial),length))))
            return
        if abs(need)>1e-6:
            speed = self.space_db['enemies'].get(str(self.adds[n]),(None,3000))[1]/1000
            self.strolls[n] = key,x,z,float(self.now),min(x+need+.001,max(x,self.edge())) if need>0 else x+need-.001,speed
            wait = min(D('.5'),max(LOOK,D(str(round(abs(need)/speed+.001,3)))))
            self.at(self.now+(min(wait,ready-self.now) if begins else wait),2,self.add_mend,n,key,ready)
            return
        self.strolls[n] = key,x,z,float(self.now),x,1.
        if j==n:
            self.at(self.now+LOOK,2,self.add_mend,n,key,ready)
            return
        rest = self.now+D(str(round(1.1*(.8+.4*self.streams.priority('add','heal_rest',(key,self.ordinal('heal_rest',key)),0)),3)))
        self.heal_rest[n] = key,rest
        self.at(rest,2,self.add_mend,n,key,ready)

    def mend_land(self,n,key,serial):
        if n not in self.adds or self.enemy_key(n)!=key:
            return
        j = self.most_hurt()
        if j is None or self.enemies[j].total(64,self.now):
            return
        row,event = self.add_row(n),('add',key,serial,'heal')
        e = self.enemies[n]
        # The main cards know one ATK for all minions, made for those that strike. HP there is that of level 245, so is this ATK.
        force = self.add_force(n) if self.s.boss_tab else row['attack']
        up = self.enemy_up(n)-(0 if 'weaken' in self.s.foe_rules else e.total(11,self.now))+e.total(110,self.now)-e.total(111,self.now)
        crit = row['crit_damage']/1000 if self.streams.priority('add','heal_crit',event,0)*1000<row['crit'] else 1
        give = max(0,1000+e.total(112,self.now)-e.total(113,self.now))/1000
        # No factor of the element: these units have none (MEnemiesExtensions.GetElementType).
        value = floor(max(1,force*max(0,1000+up)//1000)*.4*crit*give*(.95+.1*self.streams.priority('add','heal',event,0)))
        self.heal_by(j,value)
        self.note('add_heal',target=j,value=value)

    def heal_by(self,n,points):
        self.enemy_hp[n] = min(self.enemy_max[n],self.enemy_hp[n]+points)

    def first_heal(self,n,key,walked=0.):
        """A minion without an attack heals: as soon as somebody on its side within HEAL_REACH is hurt. It walks to the one who is
        farther away (CheckMoveTargetComponent.SearchNormalRecoverTarget). A boss that sleeps or has withdrawn counts: otherwise the
        last healer could never be chosen nor hit and the boss would never come back, which no recording shows (assumption)."""
        if n not in self.adds or self.enemy_key(n)!=key:
            return
        if self.wait_outside(n,self.first_heal,key):
            return
        x = self.point(n)[0]
        gaps = [abs(self.point(j)[0]-x)-self.bodies[j][2]/2 for j in (*self.adds,0) if j!=n and self.enemy_hp[j]<self.enemy_max[j]]
        if str(self.add_row(n) and self.add_row(n)['asset'])[:4] not in HEALERS or gaps and min(gaps)<=HEAL_REACH+walked:
            self.first_deed(n)
        else:
            speed = self.space_db['enemies'].get(str(self.adds[n]),(None,3000))[1]/1000
            self.at(self.now+D('.5'),2,self.first_heal,n,key,walked+speed*.5 if gaps else 0.)

    def first_walk(self,n):
        """Seconds from its place to the front row."""
        x,z = self.point(n)
        gx = self.pose()[0]-5.5
        if self.outside(n):
            into,x = self.outside(n),x if self.holds(n) else min(x,self.edge())
            speed = self.space_db['enemies'].get(str(self.adds[n]),(None,3000))[1]/1000
            return into+max(0,(x-self.shot_goal(n,x,gx+self.bodies[n][2]/2)) if self.far_shot(n) else hypot(max(0,x-gx),z)-1.5)/speed
        if self.far_shot(n):
            return max(0,x-self.shot_goal(n,x,gx+self.bodies[n][2]/2))/(self.space_db['enemies'].get(str(self.adds[n]),(None,3000))[1]/1000)
        speed = self.space_db['enemies'].get(str(self.adds[n]),(None,3000))[1]/1000
        return max(0,hypot(max(0,x-gx),z)-1.5)/speed

    def reaches(self,n):
        """With adds_move='hold' an add never leaves its spawn point, so it strikes only what its own attack box
        (spatial.json) covers from there. With 'advance' it has walked up to the front row."""
        if self.s.adds_move!='hold':
            return True
        x,z = self.point(n)
        _,_,width,attack = self.bodies[n]
        typ,reach,depth,_,high = attack or (1,1.5,1.8,0,1.5)
        gap = x-width/2-(self.pose()[0]-5.5)
        if self.far_shot(n):
            low,high,_ = self.far_shot(n)
            return low<=gap<=high
        if typ==1:
            return gap<=(reach or high) and abs(z)<=depth/2+.5
        return gap<=high

    def struck_now(self,n):
        """The member that the running attack of n is aimed at, tab_walk only."""
        return None

    def add_target(self,n,ids):
        z = self.point(n)[1]
        return min(ids,key=lambda i:(i not in self.p.front,5*self.stand[i]+7.5*abs(self.lanes.get(i,0)-z),i))

    def combo_seat(self,n):
        return n

    def add_attack(self,n,key):
        if n not in self.adds or self.enemy_key(n)!=key:
            return
        rest = self.resting(n)
        if rest:
            self.at(self.now+D(str(round(rest+.001,3))),2,self.add_attack,n,key)
            return
        row = self.add_row(n)
        if not self.reaches(n):
            self.at(self.now+D(str(row['interval'])),2,self.add_attack,n,key)
            return
        self.first_deed(n)
        self.start_flight(n)
        serial = self.ordinal('add_act',key)
        for k,(t,rate) in enumerate(row['hits']):
            self.at(self.now+D(str(t)),2,self.add_land,n,key,serial,k)
        self.at(self.now+D(str(row['length']))+D(str(self.frozen_wait(n,self.next_wait(n,key,serial),row['length']))),2,self.add_attack,n,key)

    def next_wait(self,n,key,serial):
        """Seconds between the end of a normal attack or heal and the next one."""
        row = self.add_row(n)
        # UnitAttackContinuous: the chance drops by 100 per mille per success, a failure starts over.
        if self.streams.chance('add','combo',key,serial,'combo',self.combo_seat(n),max(0,row['combo']-100*self.repeats[key])):
            self.repeats[key] += 1
            return REPEAT_WAIT
        self.repeats[key] = 0
        return row['interval']

    def can_strike(self,n,i):
        return i not in FLYERS or not self.misses_fliers(n)

    def add_land(self,n,key,serial,k):
        if n not in self.adds or self.enemy_key(n)!=key:
            return
        row = self.add_row(n)
        ids = [i for i in self.field if self.present(i) and self.can_strike(n,i)]
        if not ids:
            return
        event = ('add',key,serial,k)
        i = self.add_target(n,ids) if row['who'] not in ('far','random') or 'fly_hate' in self.s.aim_rules and self.flying(n) and self.struck_now(n) in ids else (
            max(ids,key=lambda i:(self.stand[i],i)) if row['who']=='far' else
            min(ids,key=lambda i:self.streams.priority('add','enemy_target',event,i)))
        attack = self.add_force(n)*(1000+self.enemy_up(n))//1000
        self.enemy_hit(i,attack,row['hits'][k][1],False,(self.pattern,'잡몹 평타'),event,row['crit'],row['crit_damage'])
