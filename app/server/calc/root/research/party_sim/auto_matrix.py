"""Boss auto calibration and two-charger S4 reference comparisons."""
import gzip
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from collections import Counter
import confirmed_matrix as cm
from confirmed_matrix import BASE, S, P, ALT, PASSION, WINDS, CONDITIONS, PAIRED
from combat import fight
from monte_carlo import stats
from inputs import equipment
from crystal import Enemy
from sources import data, HERE

BOSS = ('boss1','idle','13.5')
MOB = ('multi3','idle','13.5')
CHARGERS = (1300041,1300052)
FILE = HERE/'S4_AUTO_STATS.json.gz'
SCAN = HERE/'S4_AUTO_SCAN.json.gz'
LONG = HERE/'S4_AUTO_LONG.json.gz'
REF = [BASE[0],*P,*WINDS,'passion']
VARIANTS = {f'm{motion}':dict(cast_seconds=motion) for motion in (.7,1.5,2.5,3.5)}
VARIANTS.update(lv7=dict(periodic_level=7),lv1=dict(periodic_level=1),cd1=dict(cooldown=1),
                flat=dict(natural='9'), lv1long=dict(periodic_level=1,cast_seconds=2.5),
                lv1max=dict(periodic_level=1,cast_seconds=3.5),
                lowflat=dict(periodic_level=1,cast_seconds=2.5,natural='9'),
                lv7long=dict(periodic_level=7,cast_seconds=2.5),
                no_charge=dict(periodic_level=0))


def scans():
    for v in VARIANTS:
        for l in PASSION:
            yield (v,l,*BOSS)
    for l in (BASE[0],P[0],WINDS[0],'passion'):
        for v in ('late_tick','position','disable'):
            yield (v,l,*BOSS)


def two(p):
    if set(CHARGERS)<=set(p.assist):
        return p
    # Dedicated comparison only. Reserve a non-charger support, no assist FC.
    support = next(i for i in p.assist if i not in CHARGERS)
    return replace(p,assist=(support,*CHARGERS),assist_fc=(),healer=False)


def build(key):
    v,l,e,m,n = key
    p,s,o = cm.build(('main',l,e,m,n))
    if v in VARIANTS:
        return p,replace(s,**VARIANTS[v]),o
    if v=='late_tick':
        return p,replace(s,new_stage_on_tick=False),o
    if v in ('position','disable'):
        windows = tuple((p.back_fc[0],a,a+2) for a in range(12,90,12))
        return p,replace(s,**{'positioning' if v=='position' else 'absences':windows}),o
    return reference(key,p,s,o)


def wait_metrics(t):
    # A single continuous wait can change blockers. A spending event ends the opportunity.
    events = [e for e in t.events if e.kind=='press' or (e.kind=='fc_wait' and e.actor=='back')]
    spans = []
    for j,e in enumerate(events):
        if e.kind!='fc_wait':
            continue
        until = min(e.details['until'],t.scenario.seconds)
        if j+1<len(events):
            until = min(until,events[j+1].t)
        if until<=e.t:
            continue
        if spans and spans[-1][1]==e.t and events[j-1].kind=='fc_wait':
            spans[-1][1] = until
        else:
            spans.append([e.t,until])
    return [float(b-a) for a,b in spans],sum(
        any(b==e.t for _,b in spans) for e in events if e.kind=='press' and e.actor=='back')


def compute(key):
    if key[0].endswith('/long'):
        p,s,o = table_case(key[1],profile=key[0].split('/')[0])
        s = replace(s,seconds=180)
    else:
        p,s,o = build(key)
    return measure(key,p,s,o)


def measure(key,p,s,o,runner=fight):
    cols = Counter()
    gaps,delays,damage = [],[],[]
    example = {}
    for seed in range(200):
        r = runner(p,s,seed=seed,opt=o)
        t = r.timeline
        back = [e.t for e in t.of('press','back')]
        wait,held = wait_metrics(t)
        gaps.extend(float(b-a) for a,b in zip(back,back[1:]))
        delays.extend(wait)
        cols.update(skill_count=len(t.of('self_skill')),debits=sum(float(e.details['amount']) for e in t.of('debit')),
                    first=float(back[0]) if back else 0,with_back=int(bool(back)),
                    end_balance=float(t.mana))
        if seed==0:
            example = dict(back=list(map(float,back)),wait=wait,
                           balances=[float(e.details['balance']) for e in t.of('press','back')])
        cols.update(back=len(back),delayed=held,wait_seconds=sum(wait),assist=len(t.of('press','assist')),
                    front=len(t.of('press','front')),overlap=cm.overlap(r)[0],waste=float(t.wasted),
                    repeated=int(len(back)>=2))
        for e in t.of('mana'):
            if e.t<s.seconds:
                cols[e.details['reason']] += float(e.details['amount'])
        damage.append(r.totals['total'])
    return dict(key=key,assist=p.assist,owners=equipment(p,s),owned=p.owned_uniques,
                mean={k:x/200 for k,x in cols.items()},gaps=gaps,delays=delays,
                example=example,damage=stats(damage),seeds=[0,199])


def generate(path,keys,worker=compute):
    rows = []
    with ProcessPoolExecutor(max_workers=12) as pool:
        for row in pool.map(worker,keys):
            rows.append(row)
            if len(rows)%8==0:
                print(len(rows),row['key'],flush=True)
    path.write_bytes(gzip.compress(json.dumps(rows,ensure_ascii=False,allow_nan=False,
                                               separators=(',',':')).encode(),mtime=0))
    print(len(rows),flush=True)


def read(path):
    return json.loads(gzip.decompress(path.read_bytes()))


# S8 profiles are retained exclusively for archive reproduction and diagnostics.
ARCHIVE = {'observed':(1,'9'),'project':(10,'13.5')}
DEFAULT = 'confirmed'
CURRENT = {DEFAULT:(10,'video')}
PROFILES = {**CURRENT,**ARCHIVE}
MOTION = 2.5


def reference(key,p,s,o):
    variant,l,e,m,n = key
    profile,kit = variant.split('/')
    level,natural = PROFILES[profile]
    assert n==natural or (profile==DEFAULT and n=='9')  # archived S9
    if l not in ALT:
        p = two(p)
    if kit.startswith('equal'):
        p = replace(p,owned_uniques=cm.equal_pool())
    s = replace(s,periodic_level=level,cast_seconds=MOTION,
                auto_wait=s.auto_wait if profile==DEFAULT else (),
                heal_requests=(15,45,75) if p.healer and m!='idle' else ())
    if e!='multi3' and m=='idle' and profile==DEFAULT:
        p = replace(p,healer=False,assist_fc=())
    return p,s,replace(o,area_back=kit.endswith('wide'))


def table_case(label,enemy=None,mode='idle',profile=DEFAULT,kit='original',*,recording=None):
    if label==BASE[-1]:
        raise ValueError('충전 제외 원본은 scan 전용입니다')
    p,s,o = build((profile+'/'+kit,label,enemy or 'boss_adds',mode,PROFILES[profile][1]))
    if recording:
        from comet import scenario
        if profile!=DEFAULT or enemy not in (None,'boss_adds'):
            raise ValueError('영상은 소환 보스 전용')
        s = replace(scenario(recording or 'v1'),mode=mode,heal_requests=s.heal_requests)
    elif profile==DEFAULT:
        from inputs import Scenario
        s=Scenario(enemy=enemy or 'boss_adds',mode=mode,heal_requests=s.heal_requests)
    return p,s,o


def one_application(n):
    rules = data().rules['fc']['crystals']
    def rate(gem):
        b = rules[gem]['bonus']
        return (b['basePercent']+n*b['perMemberPoints'])/100
    e = Enemy('boss')
    e.add('붕괴','def_down',rate('붕괴'),0,20)
    state = e.at(1)
    return state.defense,state.multiplier,1+rate('허공')


def comparisons(profiles=CURRENT, enemies=None):
    for profile,(_,natural) in profiles.items():
        for e in enemies or (('boss_adds','multi3') if profile==DEFAULT else ('boss1','multi3')):
            for m in ('idle','tap','pair'):
                for kit,ls in [('original',S+P+ALT),('wide',[P[1]]),
                               ('equal',PAIRED),('equal_wide',[P[1]])]:
                    for l in ls:
                        yield (profile+'/'+kit,l,e,m,natural)
                if m=='idle':
                    for l in [BASE[0],BASE[1],*WINDS,'passion']:
                        yield (profile+'/original',l,e,m,natural)


def long_cases():
    for l in REF:
        yield ('observed/long',l,'boss1','idle','9')


if __name__=='__main__':
    import sys
    if '--scan' in sys.argv:
        generate(SCAN,scans())
    elif '--long' in sys.argv:
        generate(LONG,long_cases())
    else:
        generate(FILE,comparisons(ARCHIVE))

