"""Player-confirmed S4. Keep previous ensembles intact."""
import gzip
import json
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace

from clock_matrix import LABELS, WINDS, EXTRA, added
from combat import fight, Options, STEMIA
from inputs import Scenario, equipment, number
from matrix4 import BASE, ALT, P, CONDITIONS, parties
from review_matrix import equal_pool, PAIRED, S
from monte_carlo import stats
from sources import HERE

FILE = HERE/'S4_CONFIRMED_STATS.json.gz'
PASSION = [BASE[0],*BASE[4:],*EXTRA]


def experiments():
    for c in CONDITIONS:
        for label in LABELS:
            yield ('main',label,*c)
        yield ('wide',P[1],*c)
        for label in PAIRED:
            yield ('equal',label,*c)
        yield ('equal_wide',P[1],*c)
    for label in PASSION:
        for variant in ('lv1','off'):
            yield (variant,label,'boss1','idle','13.5')
        yield ('no_drop',label,'multi3','idle','13.5')
    for k in P:
        for enemy in ('boss1','multi3'):
            for v in ('light','heavy'):
                yield (v,k,enemy,'idle','13.5')
                if k==P[1]:
                    yield (v+'_wide',k,enemy,'idle','13.5')


def build(key):
    v,label,enemy,mode,rate = key
    p = (added() if label in EXTRA else parties())[label]
    if v.startswith('equal'):
        p = replace(p,owned_uniques=equal_pool())
    s = Scenario(enemy=enemy,mode=mode,natural=rate,damage_roll=False,cast_seconds=.7,  # archived S7
                 periodic_level={'lv1':1,'off':0}.get(v,10),enemy_drops=False,
                 heal_requests=(15,45,75) if p.healer and mode!='idle' else ())
    o = Options(area_back=v.endswith('wide'),chip={'light':.01,'heavy':.04}.get(v.split('_')[0],.02))
    return p,s,o


def overlap(result):
    """Union of intervals with at least two live layers on the SAME enemy."""
    end = number(result.timeline.scenario.seconds)
    changes = Counter()
    slots = 0
    for e in result.battle.enemies:
        edges = Counter()
        for b in e.debuffs:
            if b.source=='붕괴':
                edges[b.start] += 1
                edges[b.end] -= 1
        count = 0
        for t in sorted(edges):
            new = count+edges[t]
            if count<2<=new:
                changes[t] += 1
                start = t
            if new<2<=count:
                changes[t] -= 1
                slots += t-start
            count = new
        assert count==0
    span = last = active = 0
    for t in sorted(changes):
        if active:
            span += t-last
        active += changes[t]
        last = t
    spawns = result.timeline.of('spawn')
    alive = len(result.battle.enemies)*end
    if spawns:
        alive = sum(end-e.t for e in spawns)-sum(end-e.t for e in result.timeline.of('death'))
    return float(span/end),float(slots/alive) if alive else 0.


def compute(key):
    p,s,opt = build(key)
    cols = defaultdict(list)
    trace = {}
    for n in range(200):
        r = fight(p,s,seed=n,opt=opt)
        t = r.timeline
        back = t.of('press','back')
        income = Counter()
        for e in t.of('mana'):
            if e.t<s.seconds:
                income[e.details['reason']] += e.details['amount']
        if not n:
            trace = dict(back=[float(e.t) for e in back],
                         balance=[float(e.details['balance']) for e in back])
        time,weighted = overlap(r)
        d = dict(overlap=time,weighted=weighted,back=len(back),front=len(t.of('press','front')),
                 assist=len(t.of('press','assist')),repeated=int(len(back)>=2),
                 waits=len(t.of('heal_wait')),waste=t.wasted,
                 stemia_area_back=sum(e.details['target'] in p.back and e.details['area']
                                      for e in t.of('heal',STEMIA)),
                 area_full=sum(e.details['area'] and e.details['before']==1 for e in t.of('heal')))
        for k in ('periodic','natural','enemy_drop','opening','skill','refund'):
            d['mana.'+k] = income[k]
        d.update(r.totals)
        for k,v in d.items():
            cols[k].append(v)
    return dict(key=list(key),owners=equipment(p,s),owned=p.owned_uniques,trace=trace,
                seeds=list(range(200)),summary={k:stats(v) for k,v in cols.items()})


def read():
    return json.loads(gzip.decompress(FILE.read_bytes()))


def generate():
    rows = []
    with ProcessPoolExecutor(max_workers=12) as pool:
        for row in pool.map(compute,experiments()):
            rows.append(row)
            if len(rows)%20==0:
                print(len(rows),row['key'],flush=True)
    raw = json.dumps(rows,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    FILE.write_bytes(gzip.compress(raw.encode(),compresslevel=6,mtime=0))
    print(len(rows),flush=True)


if __name__=='__main__':
    generate()
