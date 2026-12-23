"""Revised S4 experiments. Archived S4 and clock statistics are read-only inputs."""
import gzip
import json
from concurrent.futures import ProcessPoolExecutor
from collections import defaultdict
from dataclasses import replace
from functools import lru_cache

import clock_matrix as cm
from matrix4 import P, BASE, CONDITIONS, parties
from combat import fight
from inputs import CHIHIRO, equipment
from monte_carlo import stats
from sources import HERE
from waves import cycle

FILE = HERE/'S4_REVIEW_STATS.json.gz'
WINDS = cm.WINDS + BASE[:2]
S = BASE[2:4]
POLICY = 'front_first'
WAVES = ('constant','no_drop','no_gap','slow','fast','position')
PAIRED = P+S+BASE[:2]


def experiments():
    for key in cm.keys():
        yield ('main',*key)
    for c in CONDITIONS:
        for label in P+[BASE[0],BASE[-1]]+cm.WINDS:
            yield ('single',label,*c,POLICY)
        for label in PAIRED:
            yield ('equal',label,*c,POLICY)
            if label in P or label==BASE[0]:
                yield ('equal_single',label,*c,POLICY)
        for label in P+S:
            yield ('hit_only',label,*c,POLICY)
    for label in WINDS:
        for v in WAVES+('hit_only',):
            yield (v,label,'multi3','idle','13.5',POLICY)
    for label in P+S:
        for enemy in ('boss1','multi3'):
            for variant in ('early','latest','rank3','roll'):
                yield (variant,label,enemy,'idle','13.5',POLICY)


    yield from controls()


def controls():
    for label in WINDS:
        yield ('full',label,'multi3','idle','13.5',POLICY)
        if label in cm.WINDS:
            yield ('omit',label,'multi3','idle','13.5',POLICY)


@lru_cache(None)
def equal_pool():
    return tuple(sorted(set().union(*(parties()[k].owned_uniques for k in PAIRED))))


def scenario(item):
    variant,*key = item
    p,s,opt = cm.build(key)
    if variant=='omit':
        p = replace(p,front_fc=tuple(i for i in p.front_fc if i!=CHIHIRO))
    if variant.startswith('equal'):
        p = replace(p,owned_uniques=equal_pool())
    params = {
        'hit_only':dict(extra_actions=False), 'early':dict(berisa_late=False),
        'latest':dict(void_policy='latest'), 'rank3':dict(rank=3),
        'no_gap':dict(wave=cycle(90,12,12)), 'no_drop':dict(enemy_drops=False),
        'constant':dict(wave=(),kills=()),
        'slow':dict(wave=cycle(90,24,14)), 'fast':dict(wave=cycle(90,8,5)),
        'position':dict(positioning=tuple((i,t,t+1) for i in p.front for t in range(12,90,12)))
    }.get(variant,{})
    if variant=='full':
        params['wave'] = tuple((a,(a+6 if row==3050407 else b),slot,row,killer)
                               for a,b,slot,row,killer in cycle(90,12,12))
    if variant.endswith('single'):
        params['bungkoe_layers'] = 'single'
    if variant=='roll':
        opt = replace(opt,hit_roll=True)
    return p,replace(s,**params),opt


def compute(item):
    p,s,opt = scenario(item)
    columns = defaultdict(list)
    variant,*key = item
    for seed in range(200):
        r = fight(p,s,seed=seed,opt=opt)
        t = r.timeline
        back = t.of('press','back')
        d = dict(front=len(t.of('press','front')),back=len(back),assist=len(t.of('press','assist')),
                 repeated=int(len(back)>=2),any_back=int(bool(back)),waste=t.wasted,
                 bonus=sum(e.details['count'] for e in back),
                 drop=sum(e.details['amount'] for e in t.of('mana') if e.details['reason']=='enemy_drop'))
        d.update(r.totals if variant=='main' else dict(total=r.totals['total']))
        if variant in ('main','equal','single','equal_single'):
            d['floor_damage'] = sum(sum(e.details['hits']) for e in t.of('damage') if e.details['defense']==1)
            d['floor_damage'] += sum(h.damage for h in r.battle.hits if h.defense==1)
        for k,v in d.items():
            columns[k].append(v)
    return dict(key=key,variant=variant,seeds=list(range(200)),owners=equipment(p,s),
                owned=p.owned_uniques,summary={k:stats(v) for k,v in columns.items()})


def read():
    return json.loads(gzip.decompress(FILE.read_bytes()))


def generate(workers=12):
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for row in pool.map(compute,experiments()):
            rows.append(row)
            if len(rows)%40==0:
                print(len(rows),row['variant'],row['key'],flush=True)
    save(rows)


def save(rows):
    assert [(r['variant'],*r['key']) for r in rows]==list(experiments())
    raw = json.dumps(rows,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    FILE.write_bytes(gzip.compress(raw.encode(),compresslevel=6,mtime=0))
    print(len(rows),flush=True)


if __name__=='__main__':
    generate()

