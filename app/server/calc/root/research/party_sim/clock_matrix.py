"""Confirmed clock revision. Original S4 archive stays immutable."""
import gzip
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from functools import lru_cache
from collections import defaultdict

from combat import Options, fight
from inputs import Party, Scenario, CHIHIRO, FLARE, AQUA, BERISA, equipment
from sources import old, data, HERE
from monte_carlo import stats
import matrix4 as original

FILE = HERE/'S4_CLOCK_STATS.json.gz'
EXTRA = ['정열 열풍','mixedGuide','passion']
LABELS = original.BASE + original.ALT + EXTRA
WINDS = EXTRA[:2]


@lru_cache(None)
def added():
    # P.mana_report 482-495. The JSON's 'passion' has no front FC.
    raw = {r['key']:r for r in old.read(HERE.parent/'party_eval/sample_parties.json')}
    core = (1300024,1100012,1300063,BERISA)
    front = (1300042,CHIHIRO)
    raw[EXTRA[0]] = dict(front=front,frontFC=front,back=core+(AQUA,),backFC=core,
                         assist=(FLARE,1300041,1300052),assistFC=(),crystal='붕괴')
    result = {}
    for label in EXTRA:
        r = raw[label]
        owned = set(old.ALL) if label==EXTRA[0] else {old.NAMES[n] for n in r['owners']}
        for lane in ('front','back','assist'):
            owned.update({data().template(i).weapon['name'] for i in r[lane]}-old.ALL)
        result[label] = Party(r['front'],r['back'],r['assist'],r['frontFC'],r['backFC'],
                              r['assistFC'],'열풍' if r['frontFC'] else None,r['crystal'],
                              sorted(owned),bool(r['assistFC']))
    return result


def build(key):
    label,enemy,mode,natural,h = key
    if label in EXTRA:
        return added()[label],Scenario(enemy=enemy,mode=mode,natural=natural,damage_roll=False),Options()
    p,s,opt = original.build(key)
    return p,replace(s,time_stop=True),opt


def keys():
    yield from original.keys()
    for label in EXTRA:
        for c in original.CONDITIONS:
            yield (label,*c,'front_first')


def experiments():
    for key in keys():
        yield ('main',*key)
    for label in original.BASE+WINDS:
        for c in original.CONDITIONS:
            for variant in ('def100','def300','single'):
                if variant!='single' or label not in ('guideS','S 알바','S 에멜다'):
                    yield (variant,label,*c,'front_first')
    for label in WINDS:
        for rate in ('9','13.5'):
            for variant in SETTINGS:
                yield (variant,label,'multi3','idle',rate,'front_first')


SETTINGS = {
    'short':dict(cast_seconds=0),
    'medium':dict(cast_seconds=1.5),
    'long':dict(cast_seconds=2.5),
    'instant':dict(cooldown=0),
    'cool1':dict(cooldown=1),
    'separate':dict(shared_cooldown=False),
    'back_first':dict(front_first=False),
    'start10':dict(start_mana=10),
    'max_refund':dict(extra_requires_ten=False,initial_crests=((CHIHIRO,20),)),
    'strict10':dict(extra_requires_ten=True),
    'long_back':dict(cast_seconds=2.5,front_first=False),
}


def observe(r):
    t = r.timeline
    presses = t.of('press')
    lanes = [e.actor for e in presses if e.actor!='assist']
    front,back = lanes.count('front'),lanes.count('back')
    alt = sum(a!=b for a,b in zip(lanes,lanes[1:]))
    peaks = [e.details['balance'] for e in t.of('mana') if e.t<t.scenario.seconds]
    during = [e.details['peak'] for e in t.of('fc_wait','front')]
    refund = sum(e.details['amount'] for e in t.of('mana',CHIHIRO))
    intervals = []
    for e in r.battle.enemies:
        cuts = sorted({0,t.scenario.seconds}|{v for b in e.debuffs for v in (b.start,b.end)})
        intervals.append(sum(float(b-a) for a,b in zip(cuts,cuts[1:]) if e.at(a).defense==1))
    at_floor = sum(sum(e.details['hits']) for e in t.of('damage') if e.details['defense']==1)
    at_floor += sum(h.damage for h in r.battle.hits if h.defense==1)
    return dict(front=front,back=back,switches=alt,repeated=int(back>=2),
                alternating=int(back>=2 and alt==len(lanes)-1),peak=max(peaks,default=0),
                reached=int(max(peaks,default=0)>=8),blocked_peak=max(during,default=0),
                blocked8=int(max(during,default=0)>=8),refund=refund,
                floor_time=sum(intervals)/len(intervals),floor_damage=at_floor)


def compute(item):
    variant,*key = item
    p,s,o = build(key)
    if variant=='single':
        o = replace(o,stack_collapse=False)
    elif variant.startswith('def'):
        s = replace(s,defense=int(variant[3:]))
    elif variant in SETTINGS:
        s = replace(s,**SETTINGS[variant])
    columns = defaultdict(list)
    example = None
    for seed in range(200):
        r = fight(p,s,seed=seed,opt=o)
        values = observe(r)
        values.update(r.totals if variant=='main' else {'total':r.totals['total']})
        for k,v in values.items():
            columns[k].append(v)
        if seed==0 and key[0] in WINDS and key[1:3]==['multi3','idle']:
            example = [[float(e.t),e.actor,float(e.details['balance']+e.details['cost'])]
                       for e in r.timeline.of('press')]
    return dict(key=key,variant=variant,owners=equipment(p,s),seeds=list(range(200)),
                example=example,summary={k:stats(v) for k,v in columns.items()})


def read():
    return json.loads(gzip.decompress(FILE.read_bytes()))


def generate(workers=12):
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for row in pool.map(compute,experiments()):
            rows.append(row)
            if len(rows)%24==0:
                print(len(rows),row['variant'],row['key'],round(row['summary']['total']['mean']),flush=True)
    raw = json.dumps(rows,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    FILE.write_bytes(gzip.compress(raw.encode(),compresslevel=6,mtime=0))
    print('total',len(rows))


if __name__=='__main__':
    generate()

