"""Scenario.tab_walk, boss tab only: where minions stop, whom they strike and where members stand during a skill.

1. A minion walks up to the member with the highest threat and stops at 0.8 x its range before the front edge of that member.
   HateComponent.CalculateHate, CheckMoveTargetComponent.SearchNormalAttackTarget: what the member's hits on this minion left
   (10 normal, 20 special, 30 skill, 0 force chain, less 1 per second) - 5 |dx| - 7.5 |dz|. The base threat in the sum belongs
   to the minion that chooses, so it never changes the order. Chosen anew every 0.5 s (IngameRuleAsset._changeTargetTime).
2. Its normal attack goes to the member with the highest threat inside its range, chosen when the attack begins
   (CheckMostHateCharacterInAttackRange). Out of range: tried again every 0.5 s. Harpies: fly_hate, else the farthest one.
3. A member whose action skill runs or warps to its target stands there until the skill ends (flow_trees.csv).
4. The box of a normal attack lies at the own place. No enemy in it: the member has walked up to the nearest one, as before.
Off: a minion stops 5.5 m before the pivot of the boss and strikes the front row.
Not modelled: threat from gear and summons, minions that stand still while they strike, members that walk to a minion,
the moves of 1300023, 1300067 (run) and 1300060 (back, up and dash): they stay at their place.
"""
from decimal import Decimal as D
from math import floor,hypot
from foes import TAUNT_REACH

from spatial import FLYERS,INTO_SPEED

GAIN = {0:10,'special':20,20:30,30:0}
EVERY = D('.5')
EDGE = .5                                # half a member: UnitLocator.GetAttackPosition
FALL = 1.                                # threat lost per second, TargetHate.ReduceHate
# member -> (seconds before it moves, near X, sideways, speed or 0 = warp, seconds at the target).
# A run ends when what is left to the point (target - near X, sideways) is at most half of near X and half of near Z
# (MoveTargetAction.CalcHitRange, HalfRange .5). It is measured to the pivot of the target (BodyCollisionComponent._hitRange 0).
MOVES = {1300042:(.9583,1.5,.25,10.,4.667),1200001:(0.,1.2,-1.,12.,3.25),
         1200018:(1.1,.5,0.,0.,1.9),1300001:(.3333,.5,0.,0.,3.9167),1300061:(.0167,4.5,0.,0.,6.15)}


class TabWalk:
    """First in the MRO, before BossTab."""
    def __init__(self,*args):
        self.struck = {}                            # add -> (key, member its running attack is aimed at)
        self.aims,self.heat,self.away = {},{},{}    # add -> (x,z,t,gx,gz), (add,key) -> {member: (threat,time)}, member -> (x,z,end)
        super().__init__(*args)

    def begin_actions(self):
        super().begin_actions()
        self.at(self.now,.6,self.aim)

    # ---- members
    def standing_at(self,i):
        """(x,z) of a front or back member now."""
        spot = self.away.get(i)
        if spot and self.now<spot[2]:
            return spot[:2]
        return self.own_place(i)

    def cast_place(self,i,mode,ids):
        place,target = super().cast_place(i,mode,ids)
        self.away.pop(i,None)
        if mode==20 and i in MOVES and ids and ids[0] not in self.m:
            self.at(self.now+D(str(MOVES[i][0])),.6,self.move_off,i,self.epochs[i],ids[0],self.enemy_key(ids[0]))
        return place,target

    def move_off(self,i,epoch,j,key):
        if self.epochs[i]!=epoch or not self.present(i) or j not in self.live or self.enemy_key(j)!=key:
            return
        _,near,side,speed,stay = MOVES[i]
        x,z = self.own_place(i)
        tx,tz = self.point(j)
        dx,dz = tx-near-x,tz+side-z
        left = min(1.,near/2/(abs(dx) or 1e-9),abs(side)/2/(abs(dz) or 1e-9)) if speed else 0.
        run = hypot(dx,dz)*(1-left)/speed if speed else 0.
        self.away[i] = x+dx*(1-left),z+dz*(1-left),self.now+D(str(round(run+stay,3)))

    def box_origin(self,x):
        if x.mode==20 and x.actor in MOVES and x.actor in self.away:
            place = self.standing_at(x.actor)
            if self.now<self.away[x.actor][2]:
                x.place = place
        return super().box_origin(x) if x.mode else x.place

    def choose_targets(self,x,op,event):
        own = None
        if op.kind=='검사' and not x.mode and not x.point and x.actor in self.field and self.pattern:
            own = x.stand or self.standing_at(x.actor)
        if own is None:
            return super().choose_targets(x,op,event)
        x.place = own
        ids = super().choose_targets(x,op,event)
        x.place = ()
        return ids or super().choose_targets(x,op,event)

    # ---- threat
    def deal_clip(self,x,op,event,j):
        if j in self.adds and x.actor in self.field:
            key = j,self.enemy_key(j)
            rows = self.heat.setdefault(key,{})
            rows[x.actor] = self.threat(key,x.actor)+GAIN['special' if x.special and not x.mode else x.mode],float(self.now)
        super().deal_clip(x,op,event,j)

    def threat(self,key,i):
        v,t = self.heat.get(key,{}).get(i,(0.,0.))
        return max(0.,v-FALL*(float(self.now)-t))

    def hate(self,n,i,x,z):
        a,b = self.standing_at(i)
        taunt = 'taunt' in self.s.foe_rules and hypot(x-a,z-b)<=TAUNT_REACH and self.channels.values[i][602]
        near = 5*abs(x-a)+7.5*abs(z-b)
        if 'fly_hate' in self.s.aim_rules and self.flying(n):
            # HateComponent.CalculateHate, _movementType 1: the distance is added, and AerialTargetDistanceHateEffect for a target that flies too.
            near = -int(near)-(int(15*abs(x-a)+10*abs(z-b)) if i in FLYERS else 0)
        return floor(self.threat((n,self.enemy_key(n)),i))-near+(taunt or 0)

    def aimed(self,n):
        """The member that add n goes for, None if nobody is left."""
        x,z = self.point(n)
        best,who = None,None
        for i in self.field:
            if self.present(i) and self.can_strike(n,i):
                hate = self.hate(n,i,x,z)
                if best is None or hate>best+1e-9:
                    best,who = hate,i
        return who

    # ---- minions
    def foremost(self):
        return max((self.standing_at(i)[0] for i in self.field if self.present(i)),default=None)

    def fly_on(self,n,key,x,z,speed):
        self.strolls.pop(n,None)
        self.aims[n] = key,x,z,float(self.now),x,z,speed
        self.aim_one(n,key)

    def aim(self):
        for n in tuple(self.adds):
            self.aim_one(n,self.enemy_key(n))
        for old in [k for k in self.heat if k[0] not in self.adds or self.enemy_key(k[0])!=k[1]]:
            del self.heat[old]
        self.at(self.now+EVERY,.6,self.aim)

    def aim_one(self,n,key):
        if n not in self.adds or self.enemy_key(n)!=key:
            return
        now = float(self.now)
        x,z = self.point(n)
        speed = self.space_db['enemies'].get(str(self.adds[n]),(None,3000))[1]/1000
        into = self.outside(n)
        rise = self.rising(n)
        if rise:
            self.aims[n] = key,x,z,now,x,z,speed
            if rise<float(EVERY):
                self.at(self.now+D(str(round(rise+.0006,3))),.6,self.aim_one,n,key)
            return
        if into:
            self.strolls.pop(n,None)                  # the edge has moved past the place where it stood
            self.aims[n] = key,x,z,now,self.edge(),z,INTO_SPEED
            if into<float(EVERY):
                self.at(self.now+D(str(round(into+.0006,3))),.6,self.aim_one,n,key)      # inside before the next look
            return
        if self.resting(n):
            return                                    # spatial.land_flight moves it
        i = None if self.adds[n]==self.soul else self.aimed(n)
        if i is None or self.stays(n):
            self.aims[n] = key,x,z,now,x,z,speed
            return
        a,b = self.standing_at(i)
        reach,depth = self.stop_at(n)
        d = x-a
        gx = a+(EDGE+reach if d>0 else -EDGE-reach) if abs(d)>EDGE+reach else x
        if d>=0 and self.far_shot(n):
            gx = self.shot_goal(n,x,a+EDGE)
        gz = b+(depth if z>b else -depth) if abs(z-b)>depth else z
        self.aims[n] = key,x,z,now,gx,gz,speed

    def stop_at(self,n):
        """(metres before the member, allowed distance sideways) where it stops."""
        kind,reach,depth,low,high = self.bodies[n][3] or (1,1.5,1.8,0,1.5)
        shot = self.far_shot(n)
        if shot:
            return shot[1]-shot[2],depth/2
        return (reach or high)*.8 if kind==1 else max(low,high*.8),depth/2

    def advance_point(self,n):
        if n in self.strolls and self.strolls[n][0]==self.enemy_key(n) and self.s.adds_move!='hold':
            return self.strolled(n)
        spot = self.aims.get(n)
        if self.s.adds_move=='hold' or not spot or spot[0]!=self.enemy_key(n):
            x,z,t = self.locations[n]                 # not aimed yet: straight ahead, for less than half a second
            if self.s.adds_move=='hold' or self.adds[n]==self.soul:
                return x,z
            gx,gz = self.face(0)[0],z
            gx = min(x,gx)
            speed = self.space_db['enemies'].get(str(self.adds[n]),(None,3000))[1]/1000
            t += self.rises(n)
        else:
            _,x,z,t,gx,gz,speed = spot
        length = hypot(x-gx,z-gz)
        k = min(1.,max(0.,float(self.now)-t)*speed/(length or 1))
        return x+(gx-x)*k,z+(gz-z)*k

    def in_reach(self,n):
        """Members inside its attack range now, the one with the highest threat first."""
        x,z = self.point(n)
        kind,reach,depth,_,high = self.bodies[n][3] or (1,1.5,1.8,0,1.5)
        near,far,_ = self.far_shot(n) or (None,(reach or high) if kind==1 else high,0)
        rows = []
        for i in self.field:
            if self.present(i) and self.can_strike(n,i):
                a,b = self.standing_at(i)
                if abs(x-a)-EDGE<=far+1e-6 and abs(z-b)<=depth/2+.5 and (near is None or abs(x-a)-EDGE>=near-1e-6):
                    rows.append((-self.hate(n,i,x,z),i))
        return [i for _,i in sorted(rows,key=lambda r:r[0])]

    def reaches(self,n):
        return bool(self.in_reach(n)) or self.aimed(n) is None

    def add_attack(self,n,key):
        """ReadyActionCheckBase.CheckMostHateCharacterInAttackRange: the target is chosen when the attack begins."""
        if n in self.adds and self.enemy_key(n)==key and self.s.adds_move!='hold':
            if self.wait_outside(n,self.add_attack,key):
                return
            if not self.reaches(n):
                self.at(self.now+EVERY,2,self.add_attack,n,key)
                return
            self.struck[n] = key,next(iter(self.in_reach(n)),None)
        super().add_attack(n,key)

    def first_walk(self,n):
        return 0                                      # add_attack looks every half second whether somebody is in reach

    def struck_now(self,n):
        key,who = self.struck.get(n,(None,None))
        return who if key==self.enemy_key(n) else None

    def add_target(self,n,ids):
        who = self.struck_now(n)
        return who if who in ids else super().add_target(n,ids)
