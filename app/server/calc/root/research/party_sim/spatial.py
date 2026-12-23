"""SP46 ground projection. See S43C_KO for the movement/clock approximations."""
from pathlib import Path
import json
from math import hypot

import combat
import chardb
import ordinary
from sp46 import DATA,SOUL

DB=json.loads(Path(__file__).with_name('spatial.json').read_bytes())
SKILLS={(int(k.split('/')[0]),int(k.split('/')[1])):v for k,v in DB['skills'].items()}
SET=((0,0),(.5,1),(1,-1),(1.5,0),(2,1),(2.5,-1),(3,0),(3.5,1),(4,-1),(5,0),(5,1),(5,-1))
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

def intersects(hit,origin,point,size):
    mode,dx,width,depth=hit[4:8]
    return mode==2 or (abs(point[0]-origin[0]-dx)<=(width+size[0])/2+1e-8 and
                       (mode==1 or abs(point[1]-origin[1])<=(depth+size[1])/2+1e-8))

class Spatial:
    # OFF keeps its existing shared inputs. ON binds a frozen copy before init_space.
    space_db = DB
    space_moves = MOVES

    def init_space(self):
        self.point_cache={}
        self.locations={}
        self.boss_origin=BOSS
        self.boss_motion=0
        self.move_start=0.
        self.bodies={0:body(self.space_data[self.pattern]['instance'],self.space_db)}
        self.lanes={i:SET[j][1] for j,i in enumerate(self.p.front+self.p.back)}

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

    def advance_point(self,n):
        x,z,t=self.locations[n]
        if self.s.adds_move=='hold':
            # s43d lower bound on movement: every add keeps its spawn point.
            return x,z
        bx,bz,_=self.pose()
        enemy=self.adds[n]
        if enemy==SOUL:
            return x,z
        _,_,width,attack=self.bodies[n]
        speed=self.space_db['enemies'].get(str(enemy),(None,3000))[1]/1000
        # Approximate the party's moving front at 1.5 m from the boss face.
        # Ranged units keep their distance. Melee seeks the leading ally.
        typ,reach,depth,low,high=attack or (1,1.5,1.8,0,1.5)
        stop=(reach or high)*.8 if typ==1 else max(low,high*.8)
        goal=bx-5.5+width/2+stop
        length=max(0,x-goal)
        dz=max(0,abs(z)-depth/2)
        ratio=min(1,max(0,float(self.now)-t)*speed/(hypot(length,dz) or 1))
        return x-length*ratio,z-(dz if z>0 else -dz)*ratio

    def face(self,n):
        x,z=self.point(n)
        return x-self.bodies[n][2]/2,z

    def candidates(self):
        if not self.adds:
            return self.live
        x,z=self.face(0)
        return tuple(n for n in self.live if not n or hypot(self.point(n)[0]-x,self.point(n)[1]-z)<=10)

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
        def key(n):
            x,y=self.point(n)
            distance=self.face(n)[0]
            hate=5*x+7.5*abs(y-z)-(500 if not n and moving else 0)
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
