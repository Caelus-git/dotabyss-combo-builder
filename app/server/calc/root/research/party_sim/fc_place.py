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
from pathlib import Path

KINDS = {None:(),'fc':(30,),'skill':(20,),'both':(20,30)}
CENTRED = frozenset({1300061})      # HitCheckClip.collisionTarget 1, box 3 x 3 m
START_RATIO = .8          # IngameRuleAsset._attackStartRangeRatio
RIGHT_EDGE = 5.           # IngameRuleAsset._battleAreaRightEdge._offsetFromBossX, from the pivot of the boss


@lru_cache(None)
def ranges():
    return json.loads(Path(__file__).with_name('fc_range.json').read_bytes())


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
        return self.face(0)[0]-stands()[row][weapon][self.s.db_standing],self.lanes.get(i,0)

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

    def newest(self):
        """ChainSkillSequence.TryGetNearestTarget: the last valid entry of the enemy list, not the nearest one."""
        ids = [j for j in self.adds if j in self.live and not self.enemies[j].flags&1]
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
        j = self.newest()
        if j is None:
            return own,None
        gap = START_RATIO*(rule[3] if rule[0]==1 else rule[2])
        x = self.face(j)[0]
        x = x-gap if x>own[0] else x+gap
        return (min(x,self.pose()[0]+RIGHT_EDGE),own[1]),j
