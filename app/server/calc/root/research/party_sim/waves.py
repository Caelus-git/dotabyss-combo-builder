"""Scheduled enemies. The slot is positional, each spawn has a distinct lifetime."""
import json
from decimal import Decimal as D
from functools import lru_cache

from sources import HERE


@lru_cache(None)
def drops():
    path = HERE.parents[1]/'snapshot_dc_20261213/dotabyss_datacenter/source/derived/master_all.json'
    m = json.loads(path.read_text(encoding='utf-8-sig'))
    return {r[0]:(r[2],r[5]) for r in m['m_enemy_disaster_groups']}


@lru_cache(None)
def cycle(seconds,period=12,crowded=7,group=30504):
    """Eight timed deaths per cycle. Replacement in slots 0/1, a gap in slot 2."""
    duration,span = D(str(period)),D(str(crowded))
    if not 0<span<=duration:
        raise ValueError('웨이브 간격')
    rows = []
    start = D(0)
    while start<seconds:
        prev = [start]*3
        for index,(slot,n) in enumerate(((0,1),(1,2),(0,3),(1,4),(2,5),(0,6),(1,7),(0,8)),1):
            t = start+(span if slot==2 else duration*n/8)
            rows.append((prev[slot],t,slot,group*100+index,None))
            prev[slot] = t
        start += duration
    return tuple(rows)


def schedule(clock):
    if hasattr(clock, "schedule_enemies"):
        clock.schedule_enemies()
        return
    s = clock.s
    wave = s.wave
    if wave is None and s.enemy=='multi3' and s.kills is None:
        wave = cycle(clock.end)
    clock.dynamic = bool(wave)
    clock.live = () if wave else ((0,) if s.enemy=='boss1' else (0,1,2))
    clock.generations = {}
    if s.enemy=='boss_adds':
        clock.dynamic = True
        clock.live = ()
        clock.at(0,.5,clock.spawn,0,0,None,'boss')
        serial = 0
        changes = set(s.replacements)
        if len(changes)!=len(s.replacements):
            raise ValueError('중복 소환 교체')
        for slot,name in enumerate(s.enemy_names[1:],1):
            spans = []
            for a,b,n in s.summons:
                if n>=slot:
                    if spans and spans[-1][1]==a and (a,slot) in changes:
                        changes.remove((a,slot))
                        spans.append([a,b])
                    elif spans and spans[-1][1]==a:
                        spans[-1][1] = b
                    else:
                        spans.append([a,b])
            for a,b in spans:
                serial += 1
                clock.at(D(str(a)),.5,clock.spawn,slot,serial,None,name)
                clock.at(D(str(b)),.25,clock.defeat,slot,serial,None,name,0,None)
        if changes:
            raise ValueError('소환 교체 시각 또는 슬롯')
        return
    if not wave:
        return
    if s.enemy!='multi3' or s.kills is not None:
        raise ValueError('웨이브와 별도 처치/보스 설정 충돌')
    last = {}
    for serial,(spawn,death,slot,row,killer) in enumerate(sorted(wave,key=lambda r:r[0])):
        a,b = D(str(spawn)),D(str(death))
        if not (slot in (0,1,2) and last.get(slot,D(0))<=a<b and row in drops()
                and (killer is None or killer in clock.field)):
            raise ValueError('등장·처치 시각, 슬롯 중복, 마스터 행 또는 처치자')
        last[slot] = b
        enemy,energy = drops()[row]
        clock.at(a,.5,clock.spawn,slot,serial,row,enemy)
        clock.at(b,.25,clock.defeat,slot,serial,row,enemy,energy,killer)

