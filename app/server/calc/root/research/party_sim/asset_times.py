"""December primary assets, DC 2 A–C. Durations in BattleSpeed seconds."""
import csv
import json
from decimal import Decimal as D
from sources import HERE
import chardb

ROOT=HERE.parent/'system_verified/dc_asset_extract'
FORTUNA=1300055


def rows(name):
    with (ROOT/(name+'.csv')).open(encoding='utf-8-sig') as stream:
        yield from csv.DictReader(stream)


def action_start(i):
    # s34: char_db motion.action_start (에셋 확인). Fallback = DC 2 constants (メレム 미확인).
    v=chardb.action_start(i)
    return v if v is not None else D('.7667') if i==FORTUNA else D('.7998')


def chain_start(i):
    # s34: char_db motion.chain_start. マーガレット 1.3333 (DC 2 rounded 1.333).
    v=chardb.chain_start(i)
    return v if v is not None else D('.7667') if i==FORTUNA else D('1.333')


def load():
    action,chain,tree,primary={},{},{},{}
    for r in rows('skill_timelines'):
        if r['is_primary_asset']!='yes' or r['skill']=='Special':
            continue
        i=int(r['character_id'])
        primary[i]=r['asset_id']
        target={'Action(20)':action,'Chain(30)':chain}[r['skill']]
        assert i not in target and r['timeline']=='Skill01'
        target[i]=D(r['duration_excluding_other_skill_group'])
    for r in rows('flow_trees'):
        i=int(r['character_id'])
        if primary[i]!=r['asset_id'] or r['node']=='Sequence':
            continue
        assert r['animationType']=='20' and r['depth']=='1'
        params=json.loads(r['params'],parse_float=D)
        clips=json.loads(r['timelines'],parse_float=D)
        # Explicit move/loop durations replace, never duplicate, animation clips.
        seconds=params.get('Single_duration',params.get('Single_seconds'))
        if seconds is None:
            seconds=sum((c['duration'] for c in clips.values()),D(0))
        tree[i]=tree.get(i,D(0))+seconds
    assert len(chain)==93 and set(chain)-set(action)=={FORTUNA} and len(tree)==8
    return action,chain,tree


SKILL01,CHAIN_DC2,TREES=load()
ACTION_DC2={**SKILL01,**TREES}


def _db(table,read):
    # s34: char_db action/chain own tracks (+ flow nodes). DC 2 value only when the DB is blank.
    out={}
    for i in set(table)|set(chardb.chars()):
        v=read(i)
        if v is None and i in table:
            chardb.note((i,read.__name__,'fallback'),'DC 2 skill_timelines 값 사용','조회 시 발견')
            v=table[i]
        if v is not None:
            out[i]=v
    return out


ACTION=_db(ACTION_DC2,chardb.action_body)
CHAIN=_db(CHAIN_DC2,chardb.chain_body)
GEMS={r['code']:D(r['timeline_duration']) for r in rows('crystal_timelines')
      if r['timeline_duration']}
GEM_DURATION={name:GEMS[code] for name,code in
              [('붕괴','08'),('허공','10'),('열풍','01'),('회복','02')]}

