"""SP46 ground projection. See S43C_KO for the movement/clock approximations."""
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
import hashlib
import json
from math import floor,hypot

import combat
import chardb
import ordinary
from sp46 import DATA,SOUL

DB=json.loads(Path(__file__).with_name('spatial.json').read_bytes())
SKILLS={(int(k.split('/')[0]),int(k.split('/')[1])):v for k,v in DB['skills'].items()}
SET=((0,0),(.5,1),(1,-1),(1.5,0),(2,1),(2.5,-1),(3,0),(3.5,1),(4,-1),(5,0),(5,1),(5,-1))
LANE=.5     # metres per lane of our formation with 'lane' in Scenario.hit_rules (REVIEW_RAID_KO.md 7.1, 7.4). SET itself also places enemies: 1 m.
SUMMON=((-2,-1),(-1.25,0),(-.5,-2),(1.75,-1),(2,0),(2.5,-2),(2.75,-1),(4,0),(4.5,-2),(5.25,-1),(6,-2),(7,0))
BOSS=(6.5,1.5)
# s43d: SpawnEnemyAction 304 calls SpawnEnemy(isSetupPosition=true). SpawnEnemyAsync_d__121
# 110/116 -> CalcBattleSetupPositionOffset(direction=Left, j, isEnemy). After EnemySetPositions
# (500) the common tail adds [18676AC50h]=3.0 to X (395); the -1 at 399 is Right only.
SETUP_X=3.0

def offset(pattern,kind,j,setup=True):
    if kind!='direct':
        return SUMMON[j]
    x,z=SET[j]
    return x+(10 if pattern in ('기아','천사') else 0)+(SETUP_X if setup else 0),z

# (speed, first segments, loop onset, period, repeated segments).
# Segment lengths and speeds from MoveAction. Starts approximate on the s43 clock.
MOVES={
    '빙하':((.4,((15,15),(45.23,8)),78,25,((0,6),)),
            (.5,((40,6),(54,4)),66,24,((0,6),))),
    '기아':((.4,((5.5,5),(23,4),(34.9,5),(47,8)),62,22,((0,4),)),
            (.5,((14.57,8),),37,22,((0,5),))),
    '천사':((.5,((10,5),(25,2),(38.33,6),(53,3),(60.73,5)),85.93,25.53,((11.33,5),)),
            (.5,((15,5),(37.67,5),(52.67,4)),73,18.4,((0,5),))),
    '연옥':((.4,((9.4,7),(25.8,5),(52.2,10),(72,7)),102,28,((0,5),)),
            (.5,((14,5),(29,10),(62,5)),88,30,((0,5),))),
    '혜성':((.4,((9.5,3),),44.59,22.17,((6.5033,3),(19.17,3))),
            (.5,(),37.09,31.5,((6.5,3),(17.8333,3)))),
    '복음':((.3,((11,4),),20,57.78,((8,5),(25.76,8),(50,8))),
            (.3,((15,6),),46,54,((8,8),(46,8))))}

# s43d: damage paths that still use the distance-order fallback, for builder labels.
# Every action/chain path without a fire/hit rule (22 characters, 43 paths) deals no damage
# in the simulator or the assets: see s43d_paths.py and s43d_evidence/ruleless.csv.
NEAR3 = '거리순 3명 근사'
APPROXIMATED = {
    ('character',1300061,'enhanced'): (NEAR3,'강화 평타 3발: 위협도 1위 기준 거리순 area_count명, 판정 상자 미연결'),
    ('gear','深蝕の剣','pursuit'): (NEAR3,'치명 추격 폭발: 최근접 기준 거리순 area_count명, 장비 HitCheck 상자 미연결'),
    ('gear','怨魔の大剣','append'): (NEAR3,'추가 타격 20002×3: 최근접 기준 거리순 3명, 장비 HitCheck 상자 미연결'),
}
NORMAL_SINGLE = '평타 위협도 1명 근사'


def normal_single_approximation(i):
    rule = SKILLS.get((i,0))
    if rule is None or rule.get('hit') or rule.get('fire'):
        return False
    motion = ordinary.MOTION.get((i,False))
    weapon = int(chardb.chars()[i]['weapon_type'])
    return (weapon != 1070 and motion is not None and motion.animation == 0
            and ordinary.interval(i,weapon) is not None)


def approximations(p,gear=()):
    """Labels for a party: (label, subject, note). gear = equipped item names."""
    members = set(p.front+p.back+p.assist)
    out = [(label,key[1],note) for key,(label,note) in APPROXIMATED.items()
           if (key[0]=='character' and key[1] in members) or (key[0]=='gear' and key[1] in gear)]
    out += [(NORMAL_SINGLE,i,'평타 판정 규칙 없음: 위협도 1위 1명') for i in sorted(members)
            if normal_single_approximation(i)]
    return out


@lru_cache(None)
def aerial():
    """_isAerialHit of our actions and of the normal attacks of the minion types (review_6/aerial.csv, trees)."""
    return json.loads(Path(__file__).with_name('aerial.json').read_bytes())


@lru_cache(None)
def aerial_print():
    return hashlib.sha256(Path(__file__).with_name('aerial.json').read_bytes()).hexdigest()


def travel(pattern,phase,t,moves=MOVES):
    if not phase or t<0:
        return 0,False
    speed,first,start,period,repeat=moves[pattern][phase-1]
    dist=0
    moving=False
    for a,d in first:
        dist+=min(d,max(0,t-a))
        moving |= a<=t<a+d
    if t>=start:
        loops,u=divmod(t-start,period)
        for a,d in repeat:
            dist+=loops*d+min(d,max(0,u-a))
            moving |= a<=u<a+d
    return speed*dist,moving

def body(enemy,db=DB):
    asset=db['enemies'].get(str(enemy),('2002201',))[0]
    return db['bodies'][asset]

FAR=2.          # IngameRuleAsset._expandBackAttackCollisionRatio
START=.8        # IngameRuleAsset._attackStartRangeRatio
FLYERS=frozenset({1300008,1300035,1300055,1300061,1200019})   # UnitLocator._movementType 1 in the prefab
RIGHT_EDGE=5.   # IngameRuleAsset._battleAreaRightEdge._offsetFromBossX, from the pivot of the boss
EDGE_TIME=2     # ._updateIntervalSec: DisasterBattleAreaRightEdge.OnPreUpdate looks at the boss again
INTO_SPEED=3.   # IntoBattleAreaState._speed, the same for every unit
FLY,SINK,GROUND=20.,4/3,8.      # aerial: _flightLimitSeconds, 2 m at 1.5 m/s, _restTimeSeconds
HIGH,RISE_LOW=1.3/1.5,.833+.8   # seconds from 2.5 m down to _attackableFlyingHeight 1.2 m, and from birth up to it
RISE=2.5         # harpies: motion Rise 0.833 s, then _riseHeight 2.5 m at _riseSpeed 1.5 m/s (REVIEW_WHEN_HIT_KO.md 14)
STAY=('2003','2013')    # healers: at the edge they already have their side in range (HealerMovePositionAction)


def intersects(hit,origin,point,size):
    mode,dx,width,depth=hit[4:8]
    return mode==2 or (abs(point[0]-origin[0]-dx)<=(width+size[0])/2+1e-8 and
                       (mode==1 or abs(point[1]-origin[1])<=(depth+size[1])/2+1e-8))

class Spatial:
    # OFF keeps its existing shared inputs. ON binds a frozen copy before init_space.
    space_db = DB
    space_moves = MOVES
    soul = SOUL

    def init_space(self):
        self.point_cache={}
        self.locations={}
        self.entered=set()
        self.spots={}                         # hate_walk: member that has walked -> (metres from the face of the boss, z)
        self.walking,self.rest,self.going_back={},{},set()
        self.edge_x=None                      # far_adds: right edge of the battle area, None until it was looked at
        self.heal_rest={}                     # healer -> (key, until when its move timer runs)
        self.flights={}                       # aerial: harpy -> (key, start of its first attack)
        self.doing,self.chain_until={},{}     # member -> (kind of the action it is in, its end); member -> end of its chain motion on the chain clock
        self.strolls={}                       # healer among the minions -> (key,x,z,time,x where it goes to,speed)
        self.fresh={}                         # minion -> its key, until it begins its own first attack or heal
        self.grudge={}                        # member -> {key of an enemy that hit it: (threat,time)}
        self.boss_origin=BOSS
        self.boss_motion=0
        self.move_start=0.
        self.bodies={0:body(self.space_data[self.pattern]['instance'],self.space_db)}
        side=LANE if 'lane' in self.s.hit_rules else 1
        self.lanes={i:SET[j][1]*side for j,i in enumerate(self.p.front+self.p.back)}

    def begin(self,phase):
        if self.s.spatial:
            self.boss_origin=self.point(0)
            self.boss_motion=0 if phase==2 and self.pattern in ('기아','연옥') else phase
            self.move_start=float(self.now)
        super().begin(phase)

    def resume_boss(self):
        if self.s.spatial:
            self.move_start=float(self.now)
            self.boss_motion=2
        super().resume_boss()

    def place(self,key,j,n,enemy):
        pattern,_,kind,cmd,_=key
        x,z=self.point(0)
        dx,dz=offset(pattern,kind,j,self.s.review43c)
        self.point_cache.pop(n,None)
        self.locations[n]=(x+dx,z+dz,float(self.now))
        self.bodies[n]=body(enemy,self.space_db)
        slots=self.space_db['commands'].get(pattern,{}).get(str(cmd),())
        return (n,slots[j] if j<len(slots) else None,x+dx,z+dz)

    def pose(self):
        dist,moving=travel(self.pattern,self.boss_motion,float(self.now)-self.move_start,self.space_moves)
        return self.boss_origin[0]-dist,self.boss_origin[1],moving

    def point(self,n):
        if not n:
            return self.pose()[:2]
        entry=self.point_cache.get(n)
        if entry and entry[0]==self.now:
            return entry[1]
        pos=self.advance_point(n)
        self.point_cache[n]=(self.now,pos)
        return pos

    def holds(self,n):
        return self.s.adds_move=='hold'

    def far_shot(self,n):
        """far_adds: (nearest, farthest, margin) of a minion that shoots, None for all others.
        CharacterActionRule.ApplyExpandDisasterAttackRange doubles both ends for every unit of party position 2.
        In bodies these are exactly the ones of range type 2. NeedMoveAttackRangePosition keeps 10 % of the width free at either end."""
        attack=self.bodies[n][3]
        if 'far_adds' not in self.s.aim_rules or not attack or attack[0]!=2:
            return None
        low,high=FAR*attack[3],FAR*attack[4]
        return low,high,.5*(1-START)*(high-low)

    # far_adds: WaitingStateBase.CheckChangeState and MovingState.CheckChangeState ask CheckIntoBattleArea before anything else. A minion
    # whose point is right of the edge walks in at INTO_SPEED (IntoBattleAreaState) and does nothing else until it is inside.
    def mark_edge(self):
        self.edge_x=self.pose()[0]+RIGHT_EDGE
        self.at(self.now+EDGE_TIME,.55,self.mark_edge)

    def edge(self):
        return self.pose()[0]+RIGHT_EDGE if self.edge_x is None else self.edge_x

    def outside(self,n,x=None):
        """Seconds until minion n has risen and is inside the battle area, 0 when it is. x: where it was born, without the rise."""
        if 'far_adds' not in self.s.aim_rules or self.adds[n]==self.soul:
            return 0
        rise=self.rising(n) if x is None else 0
        left=0 if self.holds(n) else (self.point(n)[0] if x is None else x)-self.edge()
        return rise+(left/INTO_SPEED if left>1e-6 else 0)

    def rises(self,n):
        """far_adds: seconds that minion n takes to rise after its birth, before it walks, attacks or enters the area."""
        return RISE if 'far_adds' in self.s.aim_rules and self.adds[n]!=self.soul and self.flying(n) else 0

    def rising(self,n):
        """Seconds of the rise that are left."""
        return max(0,self.locations[n][2]+self.rises(n)-float(self.now)) if self.rises(n) else 0

    def stays(self,n):
        """far_adds: a healer does not come nearer to us. It walks to its own side (add_heal: strolls)."""
        return 'far_adds' in self.s.aim_rules and str(self.space_db['enemies'].get(str(self.adds[n]),('',))[0])[:4] in STAY

    def strolled(self,n):
        _,x,z,t,goal,speed=self.strolls[n]
        way=min(abs(goal-x),max(0.,float(self.now)-t)*speed)
        return x+(way if goal>x else -way),z

    def shot_goal(self,n,x,front):
        """Where on the x axis it goes: front = edge of its target. Too near: back, but not past the edge of the battle area."""
        low,high,free=self.far_shot(n)
        if x>front+high-free:
            return front+high-free
        return x if x>=front+low+free else min(front+low+free,max(x,self.edge()))

    def advance_point(self,n):
        x,z,t=self.locations[n]
        if self.holds(n):
            # s43d lower bound on movement: every add keeps its spawn point.
            return x,z
        bx,bz,_=self.pose()
        enemy=self.adds[n]
        if enemy==self.soul:
            return x,z
        if n in self.strolls and self.strolls[n][0]==self.enemy_key(n):
            return self.strolled(n)
        _,_,width,attack=self.bodies[n]
        speed=self.space_db['enemies'].get(str(enemy),(None,3000))[1]/1000
        # Approximate the party's moving front at 1.5 m from the boss face.
        # Ranged units keep their distance. Melee seeks the leading ally.
        typ,reach,depth,low,high=attack or (1,1.5,1.8,0,1.5)
        stop=(reach or high)*.8 if typ==1 else max(low,high*.8)
        goal=bx-5.5+width/2+stop
        spent=max(0,float(self.now)-t-self.rises(n))
        into=self.outside(n,x)
        if into:
            # The edge moves with the boss here, not every two seconds: this place is worked out from the birth place each time.
            if spent<into:
                return x-INTO_SPEED*spent,z
            x,spent=self.edge(),spent-into
        if self.stays(n):
            return x,z
        length=x-self.shot_goal(n,x,bx-5.5+width/2) if self.far_shot(n) else max(0,x-goal)
        dz=max(0,abs(z)-depth/2)
        ratio=min(1,spent*speed/(hypot(length,dz) or 1))
        return x-length*ratio,z-(dz if z>0 else -dz)*ratio

    def face(self,n):
        x,z=self.point(n)
        return x-self.bodies[n][2]/2,z

    def is_fresh(self,n):
        return n in self.fresh and self.fresh[n]==self.enemy_key(n)

    def known(self):
        """The living enemies without the flag of a new minion (EnemyEntity.AfterInitializeInternal, taken away by
        AdventurerState/ActionState.StateBeginInternal): what a member can choose and what AUTO counts."""
        return tuple(n for n in self.live if not n or not self.is_fresh(n)) if 'newborn' in self.s.aim_rules and self.fresh else self.live

    def hittable(self,ids):
        """What one hit check can find. FilterBySpectator and FilterByInvalidActionTarget each run from the end of the enemy list,
        take one new minion away and return: the two newest are not hit."""
        if 'last_two' not in self.s.aim_rules or not self.fresh:
            return ids
        out=[n for n in self.adds if self.is_fresh(n)][-2:]
        return tuple(n for n in ids if n not in out)

    def in_reach_of_hits(self):
        """The enemies that a hit check of a clip looks through before its box: no distance limit (near_once)."""
        rules=self.s.aim_rules
        return self.hittable(self.live if 'near_once' in rules else self.near() if 'newborn' in rules else self.candidates())

    def candidates(self):
        """What an action can choose."""
        ids=self.near()
        if 'newborn' in self.s.aim_rules and self.fresh:
            return tuple(n for n in ids if not n or not self.is_fresh(n))
        return ids

    def near(self):
        if not self.adds:
            return self.live
        if 'near_once' in self.s.aim_rules:
            return tuple(n for n in self.live if not n or self.enemy_key(n) in self.entered)
        x,z=self.face(0)
        return tuple(n for n in self.live if not n or hypot(self.point(n)[0]-x,self.point(n)[1]-z)<=10)

    def near_look(self,n,key):
        """near_once. DisasterTargetRestriction._hasEnteredDisasterBossRange: once inside the 10 m, always a target. The game asks in every
        frame, so this looks by its own clock: again after the time that the rest takes at 3 m/s, at least 0.1 s."""
        if n not in self.adds or self.enemy_key(n)!=key:
            return
        x,z=self.face(0)
        far=hypot(self.point(n)[0]-x,self.point(n)[1]-z)-10
        if far<=0:
            self.entered.add(key)
            self._candidate_stamp=None
        else:
            self.at(self.now+Decimal(str(round(max(.1,far/INTO_SPEED),3))),.56,self.near_look,n,key)

    def flying(self,n):
        """Harpies. Taken from the name of the unit type, their prefabs are not exported."""
        return n in self.adds and str(self.space_db['enemies'].get(str(self.adds[n]),('',))[0]).startswith('2008')

    # ---- aerial (REVIEW_WHEN_HIT_KO.md 15, REVIEW_MEMBER_TARGET_KO.md 13): harpies. 20 s in the air from the start of its first attack, then down
    # to 0.5 m, 8 s of rest and up again, without a new attack. UnitLocator.CanHitAerialHeight: below 1.2 m everybody reaches it.
    def start_flight(self,n):
        """Its first attack begins."""
        key=self.enemy_key(n)
        if 'aerial' in self.s.aim_rules and self.flying(n) and self.flights.get(n,(None,))[0]!=key:
            self.flights[n]=key,float(self.now)
            self.at(self.now+Decimal(FLY),2,self.land_flight,n,key,0)

    def flight(self,n):
        """Seconds since its first attack within a round of 30.667 s, None before the first one."""
        start=self.flights.get(n)
        return (float(self.now)-start[1]+1e-9)%(FLY+2*SINK+GROUND) if start and start[0]==self.enemy_key(n) else None

    def resting(self,n):
        """Seconds until it may attack again, 0 while it flies."""
        if 'aerial' not in self.s.aim_rules or not self.flying(n):
            return 0
        spent=self.flight(n)
        return 0 if spent is None or spent<FLY else FLY+2*SINK+GROUND-spent

    def in_the_air(self,n):
        """Only actions with _isAerialHit reach it. Petrified or paralysed it lies on the ground (the pause of the 20 s meanwhile is not modelled)."""
        if 'aerial' not in self.s.aim_rules or not self.flying(n):
            return False
        if self.enemies[n].active(3,self.now) or self.enemies[n].active(4,self.now):
            return False
        spent=self.flight(n)
        if spent is None:
            return not self.rises(n) or float(self.now)-self.locations[n][2]>=RISE_LOW
        return not FLY+HIGH<=spent<=FLY+2*SINK+GROUND-HIGH

    def land_flight(self,n,key,part):
        """0 it sinks, 1 it rests and comes to 3 m if our foremost member is farther than 4 m away, 2 it rises, 3 it flies again."""
        if n not in self.adds or self.enemy_key(n)!=key:
            return
        x,z=self.point(n)
        self.strolls[n]=key,x,z,float(self.now),x,1.
        speed=self.space_db['enemies'].get(str(self.adds[n]),(None,3000))[1]/1000
        front=self.foremost()
        if part==1 and front is not None and x>front+4 and self.s.adds_move!='hold':
            self.strolls[n]=key,x,z,float(self.now),front+3,.7*speed
        if part==3:
            self.fly_on(n,key,x,z,speed)
        self.at(self.now+Decimal(str(round((SINK,GROUND,SINK,FLY)[part],6))),2,self.land_flight,n,key,(part+1)%4)

    def foremost(self):
        """x of our foremost member (without tab_walk the row is a fixed distance before the boss)."""
        return self.pose()[0]-6

    def fly_on(self,n,key,x,z,speed):
        front=self.pose()[0]-5.5+self.bodies[n][2]/2
        self.strolls[n]=key,x,z,float(self.now),self.shot_goal(n,x,front) if self.far_shot(n) and self.s.adds_move!='hold' else x,speed

    def aerial_value(self,i,kind,search=False):
        """_isAerialHit of an action of member i. The table stands for the tree or the skill asset that the game reads.
        search: a skill or chain with a search of its own (SkillTargetSearchParameter) looks for its target with the flag of that search."""
        own = aerial()['search'].get(str(i),{}).get(str(kind)) if search else None
        return aerial()['actions'].get(str(i),{}).get(str(kind),1) if own is None else own

    def reachable(self,ids,i,kind,search=False):
        """What member i can choose of ids with a normal (0), enhanced (48), skill (20) or chain (30) action. FilterByAerialCharacters
        does not ask for the side: our own five flying members are left out as well."""
        if 'aerial' not in self.s.aim_rules or self.aerial_value(i,kind,search):
            return ids
        return tuple(n for n in ids if n not in FLYERS and (n in self.m or not self.in_the_air(n)))

    def doing_now(self,i):
        """The action that member i is in at this moment, None = none (CharacterCanAerialHitCondition says yes then)."""
        if getattr(self,'local',None) is not None:
            kind,end=30,self.chain_until.get(i)
            return kind if end is not None and self.animation_time<=end else None
        kind,end=self.doing.get(i,(None,None))
        return kind if end is not None and self.now<=end else None

    def struck_by(self,ids,i,owner=''):
        """The same question at every hit check and at every effect that looks for its receivers: SkillEffectHitTarget.FilterByAerialCharacters.
        It asks the action that the member is in now, so a late projectile of an action that is over reaches everybody. Clips with a value
        of their own (hitGroundType 1, always 1) reach everybody, they lie only on our side. Crystals and servants reach everybody."""
        kind=self.doing_now(i) if 'aerial' in self.s.aim_rules and owner not in aerial()['clips'] else None
        return ids if kind is None else self.reachable(ids,i,kind)

    def misses_fliers(self,n):
        """The normal attack of minion n cannot choose nor hit our flying members."""
        return 'aerial' in self.s.aim_rules and not aerial()['minions'].get(str(self.space_db['enemies'].get(str(self.adds[n]),('',))[0]),1)

    def grudge_of(self,i,key):
        v,t=self.grudge.get(i,{}).get(key,(0.,0.))
        return max(0.,v-(float(self.now)-t))

    def hold_grudge(self,i,key,gain):
        """HateComponent.AddAttackedHate: every hit adds the threat of its kind, less 1 per second (UpdateReduceAttackedHates)."""
        self.grudge.setdefault(i,{})[key]=self.grudge_of(i,key)+gain,float(self.now)

    def ranked(self,ids,order,i,ev,part):
        z=self.lanes.get(i,0)
        if len(ids)<2:
            return ids
        if order=='Random':
            def priority(j):
                return self.combat_rng.random(i,'spatial',ev.kind,ev.details.get('draw_index'),
                                              part,self.enemy_key(j),index=0)
            return tuple(sorted(ids,key=priority))
        moving=self.pose()[2]
        rules=self.s.aim_rules if order=='HighestHate' else ()
        place=(getattr(self,'standing_at',self.own_place)(i) or (None,None)) if 'member_hate' in rules or 'sniper' in rules or 'flyer' in rules else (None,None)
        sniper='sniper' in rules and self.channels.values[i][603]>0
        flies='flyer' in rules and i in FLYERS
        def key(n):
            x,y=self.point(n)
            distance=self.face(n)[0]
            hate=5*x+7.5*abs(y-z)-(500 if not n and moving else 0)
            if place[0] is not None:
                # HateComponent.CalculateHate of the member: what hit it stays in its mind. Both parts are whole numbers.
                dx,dz=abs(x-place[0]),abs(y-place[1])
                hate=-int(7.5*dx+5*dz) if sniper else int(5*dx+7.5*dz)*(-1 if flies else 1)
                if flies and self.flying(n):
                    hate-=int(15*dx+10*dz)                       # AerialTargetDistanceHateEffect
                hate-=floor(self.grudge_of(i,self.enemy_key(n)))+(500 if not n and moving else 0)
            if order in ('HighestHp','LowestHp'):
                return (-1 if order=='HighestHp' else 1)*self.enemy_hp[n],hate
            if order in ('HighestHpRatio','LowestHpRatio'):
                return (-1 if order=='HighestHpRatio' else 1)*self.enemy_hp[n]/self.enemy_max[n],hate
            if order=='HighestAttack':
                enemy=self.adds[n] if n else self.space_data[self.pattern]['instance']
                return -self.space_db['enemies'].get(str(enemy),(0,0,0))[2],hate
            if order=='Distance':
                return hypot(x-(self.face(0)[0]-1.5),y-z)
            if order in ('MostNearTarget','MostFarTarget'):
                return -x if order=='MostFarTarget' else x
            return hate,distance
        return tuple(sorted(ids,key=key))

    def servant_targets(self,origin):
        ids=self.candidates()
        if origin=='cannon':
            # 3102 scans the forward 20 m, 3103 filters to the nearest,
            # then 3104 applies a separate impact box.
            source=(self.face(0)[0]-4,0)
            scan=(None,)*4+(1,10,20,2)
            ids=tuple(j for j in ids if intersects(scan,source,self.point(j),self.bodies[j]))
            box=(None,)*4+(0,0,2,2)
        else:
            box=(None,)*4+(0,0,3,3.03)
        if not ids:
            return ()
        centre=min(ids,key=lambda j:self.point(j)[0])
        point=self.point(centre)
        return tuple(j for j in self.candidates() if intersects(box,point,self.point(j),self.bodies[j]))

    def deal(self,i,path,targets,values,crit,origin,*args,**kwargs):
        if self.s.spatial and origin in ('cannon','plant'):
            targets=self.servant_targets(origin)
        return super().deal(i,path,targets,values,crit,origin,*args,**kwargs)

    def weapon_land(self,i,name,ratio,target,count,parent):
        if not self.s.spatial:
            return super().weapon_land(i,name,ratio,target,count,parent)
        ids=self.candidates()
        if not ids:
            return
        if target==20002:
            group=self.area(min(ids,key=lambda j:self.point(j)[0]))[:count]
        elif target==10004:
            group=self.weapon_rng.sample(ids,min(count,len(ids)),i,'weapon_target',*parent,identity=self.enemy_key)
        else:
            assert target==10005
            group=[max(ids,key=self.enemy_hp.__getitem__)]
        with self.drawing(*parent):
            self.deal(i,'extra',group,(ratio,),1,name)

    def pursuit_targets(self,i,gear):
        if self.s.spatial and self.reviewed_gear(gear,'center')=='nearest_enemy':
            ids=self.candidates()
            return self.area(min(ids,key=lambda j:self.point(j)[0])) if ids else ()
        return super().pursuit_targets(i,gear)

    def area(self,n):
        if not self.s.spatial:
            return super().area(n)
        x,z=self.point(n) if n in self.live else self.point(0)
        def distance(j):
            a,b=self.point(j)
            return hypot(a-x,b-z)
        return tuple(sorted(self.candidates(),key=distance)[:self.opt.area_count])

    def plan(self,i,ev):
        if not self.s.spatial:
            return super().plan(i,ev)
        a=ev.details
        ids=self.candidates()
        if not ids:
            return (),()
        mode={'self_skill':20,'fc_attack':30}.get(ev.kind,48 if a.get('enhanced') else 0)
        rule=SKILLS.get((i,mode),{})
        hit,fire=rule.get('hit'),rule.get('fire')
        cast=rule.get('cast',('HighestHate',1))
        search=fire or hit
        if search and search[2]=='ClipSetting':
            order,count=search[:2]
        else:
            order,count=cast
        # Keep s43b's four simultaneous rolls in resolve_hit, and custom enhanced attacks.
        special=(i==1300035 and mode in (20,30)) or (mode==48 and i in (combat.ALBA,combat.KAT,combat.FAR,combat.FORT,combat.MAG))
        ranked=self.ranked(ids,'HighestHate' if special else order,i,ev,'launch')
        old=self.live
        try:
            self.live=ranked
            values,targets=super().plan(i,ev)
        finally:
            self.live=old
        if not values or special or not targets:
            return values,targets
        if not hit and not fire:
            return values,targets
        centre=ranked[0]
        a['center']=self.names[centre]
        chosen=ranked[:count or None]
        if hit and hit[2]=='ClipSetting':
            a['spatial_hit']=(mode,centre,self.generations[centre],self.point(centre),len(targets))
            if not fire:
                # Recheck the box at impact. Use the intended centre for launch callbacks.
                chosen=ranked[:1]
        return values,chosen

    def resolve_hit(self,i,ev,n,targets,values):
        if self.s.spatial and 'spatial_hit' in ev.details:
            a=ev.details
            mode,centre,serial,origin,old_count=a['spatial_hit']
            rule=SKILLS[i,mode]
            hit=rule['hit']
            ids=self.candidates()
            if not ids:
                return
            if hit[8]:
                if self.generations.get(centre)==serial:
                    origin=self.point(centre)
            else:
                # Already in attack stance on this event clock. Approximate caster X.
                face=min(self.face(j)[0] for j in ids)
                typ,reach=rule.get('reach',(None,None))
                scale=2 if i in self.p.back else 1
                gap=.8*min((reach or 1)*scale,max(.5,hit[5]+hit[6]*.5))
                origin=(face-gap,self.lanes.get(i,0))
            group=tuple(j for j in ids if intersects(hit,origin,self.point(j),self.bodies[j]))
            if not group:
                return
            targets=self.ranked(group,hit[0],i,ev,('hit',n))[:hit[1] or None]
            a['generations'].update((j,self.generations[j]) for j in targets)
            if mode in (20,30) and (self.w[i].x['attack'] or {}).get('split'):
                values=tuple(v*old_count/len(targets) for v in values)
        return super().resolve_hit(i,ev,n,targets,values)
