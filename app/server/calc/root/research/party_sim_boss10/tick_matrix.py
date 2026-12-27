"""S13. 1x video-grid AUTO, in-game time power comparisons."""
from dataclasses import replace
from statistics import fmean
from wait_matrix import (N, IDS, CLOCKS, P,S, ALT, MODES, setup as base_case, party_keys,
                         summarize, generate, run_path, recorded, HERE)
from inputs import EMPIRICAL_WAIT
from party_sim import ACTION_SECONDS
from comet import MIL,SHAN,ALBA,BERISA,EL,EM,DI
from monte_carlo import stats

FILE = HERE/'S4_TICK_STATS.json.gz'
PROFILES = {'event':dict(auto_model='event'), 'empirical':dict(auto_model='event',auto_wait=EMPIRICAL_WAIT),
            'code':{},'all_back':dict(motion_scope='back')}
GROUPS = {P[0]:(MIL,SHAN,ALBA,BERISA), S[0]:(MIL,EL,EM,DI)}


def keys():
    for v in IDS:
        for k in PROFILES:
            yield v,k,'idle'
    for v in CLOCKS:
        for l,fc in GROUPS.items():
            for i in fc:
                if ACTION_SECONDS[i]!=2.8:
                    yield v,l,i
    yield from party_keys()


def setup(key):
    v,l,m = key
    if l in PROFILES:
        p,s = recorded(v)
        return p,replace(s,**PROFILES[l]),None
    if type(m)==int:
        p,s,o = base_case((v,l,'idle'))
        assert p.back_fc==GROUPS[l] and m in p.back_fc
        return p,replace(s,motion=((m,2.8),)),o
    return base_case(key)


def compute(key):
    v,l,m=key
    p,s,o=setup(key)
    from inputs import s13
    s=replace(s13(s),**PROFILES.get(l,{}))
    mode='idle' if type(m)==int else m
    runs=[run_path((v,l,mode),i,p,s,opt=o) for i in range(N)]
    row=summarize(key,s,runs,l in PROFILES)
    row['fc_counts']=[len(r['back']) for r in runs]
    if l in PROFILES:
        waits=[b[1] for r in runs for b in r['back']]
        row.update(short=fmean(t<1 for t in waits),long=fmean(t>=10 for t in waits),
                   raw_waits=waits, ticks=fmean(r['ticks'] for r in runs),
                   motions={i:fmean(r['motions'][i] for r in runs) for i in p.back_fc},
                   wind=[[len(x),fmean(x)] for x in (
                       [r['front'][j] for r in runs if len(r['front'])>j]
                       for j in range(max(len(r['front']) for r in runs)))])
    return row


if __name__=='__main__':
    generate(FILE,keys(),compute)

