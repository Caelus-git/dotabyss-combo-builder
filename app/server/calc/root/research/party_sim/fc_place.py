"""Scenario.db_fc_place: where a caster stands when a force chain (30) or an action skill (20) starts.

Off (None): clip_dispatch puts every caster just before the nearest enemy (0.8 x range, back row range doubled).
On: ChainSkillSequence.PreExecuteSkill. The member casts from its own place (standing.json). Only when the target of
the search is out of range it is moved before the newest enemy, and that enemy becomes the target. The place holds until
the last hit. An action skill never moves its caster.
'fc' = force chain, 'skill' = action skill, 'both' (default).

fc_range.json, from char_db/db/action.csv: "id/mode": [range type, area_xy low, high, area_max, area_depth, select type].
range type 0 all, 1 melee (0..area_max), 2 range (low..high, doubled for the back row by ApplyExpandDisasterAttackRange).
A box whose clip says collisionTarget = SkillTarget lies on the target of the skill instead of the caster
(SkillEffectHitTarget.GetHittableCharaList reads skillTargetPosition). 1300061 is the only one among
the boxes that this simulator places from the caster. 1100002, 1100004, 1100005, 1200019, 1300018, 1300027, 1300051 and
1300062 have such boxes too, but none of theirs is placed from the caster here.
Not modelled: the retreat line, the left edge of the area and the edge flag, a boss that is pushed away, sideways movement of members (lane = place in the formation).
"""
from functools import lru_cache
import json
from math import hypot
from pathlib import Path

from spatial import FLYERS

KINDS = {None:(),'fc':(30,),'skill':(20,),'both':(20,30)}
CENTRED = frozenset({1300061})      # HitCheckClip.collisionTarget 1, box 3 x 3 m
START_RATIO = .8          # IngameRuleAsset._attackStartRangeRatio
# hate_first (REVIEW_MEMBER_TARGET_KO.md 7.3, 8). The leader = the most hated of the enemies that can be chosen. It is looked at again
# every WALK_STEP seconds. hate_walk: speed 3 m/s, WALK_PAUSE x 0.8 to 1.2 s between two walks, never back to the old place, but back to
# LINE m in front of the foremost enemy when a member is more than LINE m past it. WALK_LEFT: how far back from its place, assumed.
WALK_SPEED,WALK_STEP,WALK_PAUSE,LINE,WALK_LEFT = 3.,.5,1.,2.,3.
RIGHT_EDGE = 5.           # IngameRuleAsset._battleAreaRightEdge._offsetFromBossX, from the pivot of the boss


@lru_cache(None)
def ranges():
    return json.loads(Path(__file__).with_name('fc_range.json').read_bytes())


@lru_cache(None)
def normal_ranges():
    return json.loads(Path(__file__).with_name('normal_range.json').read_bytes())


@lru_cache(None)
def stands():
    return json.loads(Path(__file__).with_name('standing.json').read_bytes())


class Place:
    def own_place(self,i):
        """(x,z) of a front or back member, None for an assist (its own code path, no box of this kind)."""
        row = 'front' if i in self.p.front else 'back' if i in self.p.back else None
        weapon = str(self.channels.profiles[i].weapon)
        if row is None or weapon not in stands()[row]:
            return None
        spot = self.spots.get(i)
        if spot:
            return self.face(0)[0]+spot[0],spot[1]
        return self.face(0)[0]-stands()[row][weapon][self.s.db_standing],self.lanes.get(i,0)

    def most_hated(self,i,kind):
        """hate_first: the first target of a normal (0), enhanced (48) or skill action (20), () when there is none.
        Without _isAerialHit a flying enemy is no candidate."""
        ids = self.candidates()
        ground = normal_ranges()['ground_only']
        if (f'{i}/{kind}' if kind else str(self.channels.profiles[i].weapon)) in ground:
            ids = tuple(n for n in ids if not self.flying(n))
        return self.ranked(ids,'HighestHate',i,None,None)[:1]

    def window(self,i,kind):
        """(near, far) metres to the face of an enemy at which the action (0 normal, 48 enhanced, 20 skill) begins, and half its depth.
        0.8 of the reach for the close type, guns too, which is not doubled for the back row; else 10 % inside both ends."""
        weapon = str(self.channels.profiles[i].weapon)
        rule = ranges().get(f'{i}/20') if kind==20 else normal_ranges()['special'].get(str(i)) if kind==48 else normal_ranges()['normal'].get(weapon)
        if not rule or not rule[0]:
            return None
        more = 1+self.channels.values[i][4001]/1000
        if rule[0]==1:
            return 0.,START_RATIO*rule[3]*more,rule[4]/2
        scale = 2 if i in self.p.back else 1
        low,high = rule[1]*scale,rule[2]*more*scale
        free = (1-START_RATIO)/2*(high-low)
        return low+free,high-free,rule[4]/2

    def within(self,ids,own,window):
        near,far,half = window
        return tuple(j for j in ids if near-1e-6<=self.face(j)[0]-own[0]<=far+1e-6 and (not j or abs(self.point(j)[1]-own[1])<=half+.5+1e-6))

    def startable(self,i,kind,targets):
        """cut_first: the stamped enemies on which a normal (0), enhanced (48) or skill action (20) that asks the hate list can begin now.
        None: no such action, its place is not known, or nobody is within reach (we let it begin, the game would let the member walk)."""
        if 'cut_first' not in self.s.aim_rules or not self.pattern or not targets or targets[0] in self.m:
            return None
        own,window = self.own_place(i),self.window(i,kind)
        if own is None:
            return None
        ids = self.reachable(self.candidates(),i,kind)
        return self.stamp(self.within(ids,own,window) if window else ids) or None

    def leader_away(self,i,kind,n):
        """hate_first: 0 = the action begins now, else the seconds after which member i asks again."""
        own,window = self.own_place(i),self.window(i,kind)
        if own is None or n in self.m or window is None:
            return 0
        near,far,half = window
        x,z = self.face(n)[0],self.point(n)[1]
        gap = x-own[0]
        if 'hate_walk' not in self.s.aim_rules:
            # Stand: seen for 1300008, 18 s without an attack while the leader was too far away. The others are taken as having made
            # the short step to their enemy, as before.
            return WALK_STEP if gap>far+1e-6 and (i in FLYERS or self.channels.values[i][603]>0) else 0
        now = float(self.now)
        line = min(self.point(j)[0] for j in self.live)
        if i in self.going_back:
            goal = line-LINE,own[1]
        elif near-1e-6<=gap<=far+1e-6 and (not n or abs(z-own[1])<=half+.5+1e-6):
            if self.walking.pop(i,None):
                self.rest[i] = now+WALK_PAUSE*(.8+.4*self.streams.priority(i,'walk',self.ordinal('walk',i),0))
            if own[0]>line+LINE+1e-6:
                self.going_back.add(i)                   # CheckBattleLineConditional: after this action
            return 0
        else:
            if now<self.rest.get(i,0):
                return max(.05,min(WALK_STEP,self.rest[i]-now))
            home = self.face(0)[0]-stands()['front' if i in self.p.front else 'back'][str(self.channels.profiles[i].weapon)][self.s.db_standing]
            goal = (max(home-WALK_LEFT,min(own[0]+(gap-far if gap>far else gap-near if gap<near else 0),self.pose()[0]+RIGHT_EDGE)),
                    own[1] if abs(z-own[1])<=half+.5 else z+(half if own[1]>z else -half))
        length = hypot(goal[0]-own[0],goal[1]-own[1])
        if length<.01:
            self.going_back.discard(i)
            return 0                                     # at the edge of the area: it takes what is there
        step = min(length,WALK_SPEED*WALK_STEP)
        self.spots[i] = own[0]+(goal[0]-own[0])*step/length-self.face(0)[0],own[1]+(goal[1]-own[1])*step/length
        self.walking[i] = True
        if step==length:
            self.going_back.discard(i)
        return max(.05,step/WALK_SPEED)

    def in_range(self,i,rule,own,j):
        """CharacterActionRule.IsInsideAttackArea with limitAttackRange false. The boss always passes the depth."""
        kind,low,high,far,depth,_ = rule
        if not kind:
            return True
        near,end = (0,far) if kind==1 else (low,high)
        scale = (2 if kind==2 and i in self.p.back else 1)
        d = self.face(j)[0]-own[0]
        end *= scale*(1+self.channels.values[i][4001]/1000)
        return near*scale-1e-8<=d<=end+1e-8 and (not j or abs(self.point(j)[1]-own[1])<=depth/2+1e-8)

    def box_origin(self,x):
        """Where the box of a placed cast lies: at the caster, or at the target as long as it is there."""
        if x.actor in CENTRED:
            for j in self.retain(x.targets)[:1]:
                return self.point(j)
        return x.place

    def newest(self,i=None):
        """ChainSkillSequence.TryGetNearestTarget: the last valid entry of the enemy list that the chain of i reaches, not the nearest one."""
        ids = [j for j in (self.adds if i is None else self.reachable(tuple(self.adds),i,30)) if j in self.live and not self.enemies[j].flags&1 and not ('newborn' in self.s.aim_rules and self.is_fresh(j))]
        return ids[-1] if ids else 0 if 0 in self.live else None

    def cast_place(self,i,mode,ids):
        """((x,z), new target or None). ids: the targets of the cast, the most hated one first."""
        own,rule = self.own_place(i),ranges().get(f'{i}/{mode}')
        if own is None or rule is None:
            return (),None
        if i in CENTRED:
            return (self.point(ids[0]) if ids and ids[0] not in self.m else own),None
        if mode==20 or not ids or any(j in self.m for j in ids) or any(self.in_range(i,rule,own,j) for j in ids):
            return own,None
        j = self.newest(i)
        if j is None:
            return own,None
        gap = START_RATIO*(rule[3] if rule[0]==1 else rule[2])
        x = self.face(j)[0]
        x = x-gap if x>own[0] else x+gap
        return (min(x,self.pose()[0]+RIGHT_EDGE),own[1]),j
