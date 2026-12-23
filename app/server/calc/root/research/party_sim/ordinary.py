"""DC3 primary units. Pattern selection is independent of the action timer."""
import csv
import re
from decimal import Decimal as D
from typing import NamedTuple
from sources import HERE
import chardb

ROOT=HERE.parent/'system_verified/dc_asset_extract'


def rows(name):
    with (ROOT/name).open(encoding='utf-8-sig') as file:
        yield from csv.DictReader(file)


class Motion(NamedTuple):
    animation: int
    duration: D
    clips: tuple


WEAPON={}
CHARACTER={}
ASSIST={}
MOTION={}
for r in rows('normal_timelines.csv'):
    if r['is_primary_asset']!='yes':
        continue
    i=int(r['character_id'])
    weapon=int(r['weapon'].split()[0])
    if v:=r['weapon_default_interval(fsm var)']:
        WEAPON[weapon]=D(v)
    if v:=r['normal_interval']:
        CHARACTER[i]=D(v)
    a=int(r['animationType'].split()[0])
    if a not in (0,4,48) or not r['duration']:
        continue
    events=r['events(time:clip)'] or r['unbound_control_child_events']
    clips=tuple(D(v) for v in re.findall(r'([\d.]+):(?:Fire|HitDamage|Recover)SkillClip',events))
    if not clips:
        clips=tuple(D(v) for v in re.findall(r'([\d.]+):(?:HitCheck|BuffSkill)Clip',events))
    if weapon==1080:
        clips=tuple(sorted(clips))
    key=(i,a==48)
    assert key not in MOTION
    MOTION[key]=Motion(a,D(r['duration']),clips)
    if weapon==1080 and a==48 and r['special_interval(assist)']:
        ASSIST[i]=D(r['special_interval(assist)'])

PATTERN={}
for r in rows('ability_action_patterns.csv'):
    ids=set(map(int,re.findall(r'\b(1\d{6})',r['characters'])))
    change=r['alwaysChangeData']
    if r['changeConditionType']=='AlwaysChange' and change.startswith('type0'):
        seq=re.search(r'\[([NS]+)\]',change)
        if seq and 'cost(' not in change:
            for i in ids:
                PATTERN[i]=seq[1]
    # Only supported conditional branches, validated against the actual asset.
    for i,token in {1300020:'type2',1300042:'type2',1300066:'type4',1300056:'1000003 x1',
                    1300007:'10000001 stack>=5',1300037:'170 stack>=0'}.items():
        if i in ids:
            assert token in (r['onceChangeData'] if r['changeConditionType']=='OnceChange' else change)
            PATTERN[i]=token
ASSIST={i:t for i,t in ASSIST.items() if PATTERN.get(i)=='S' and t>0}

# s34: char_db normal_motion / special_timeline replace the DC 3 CSV durations and clip times
# (에셋 확인). Same-time duplicate clips collapse to one (only clips[0] or a count match is used).
# オーレリナ 48 is not in normal_motion; its special context is 0.95 s against the 5.0 s
# animation row, a different definition, so the DC 3 row is kept and logged.
MOTION_DC3=dict(MOTION)
for (i,special),old in MOTION_DC3.items():
    new=chardb.normal_motions(i).get(special)
    if new is None:
        chardb.note((i,'normal_motion',special),'DB 없음 · DC 3 유지','조회 시 발견')
    elif special and new.duration!=old.duration:
        chardb.note((i,'normal_motion',special),f'정의 차이 DB {new.duration} / DC 3 {old.duration} · DC 3 유지','정의 차이')
    else:
        MOTION[i,special]=Motion(new.animation,new.duration,new.clips)


def interval(i,weapon):
    """s34: builder weapon_interval (Waiting 1030·1070 1.5 s, 에셋 확인), else the weapon tree."""
    v=chardb.weapon_interval(i)
    if v is None and WEAPON.get(weapon) is None:
        # s35 (review §4): 1080 has no field normal schedule; the blank is not a missing value
        chardb.note((i,'weapon_interval'),f'무기 {weapon} 필드 통상 없음 · 빈칸 그대로','해당 없음')
    return v if v is not None else WEAPON.get(weapon)


def special(c,i,legacy):
    p=PATTERN.get(i)
    if not p:
        return legacy
    if p in ('type2','type4'):
        return i in c.trials.pending
    if p=='1000003 x1':
        return c.trance>0
    if p=='10000001 stack>=5':
        return c.m[i].held>=5
    if p=='170 stack>=0':
        return c.now<c.stella
    step=c.pattern_index[i]
    c.pattern_index[i]+=1
    return p[step%len(p)]=='S'

