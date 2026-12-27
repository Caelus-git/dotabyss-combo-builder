"""S14b. Compare charge mechanisms before making the party comparisons."""
import sys
from dataclasses import replace
from statistics import fmean
from tick_matrix import setup, keys, PROFILES
from wait_matrix import N,IDS,generate,run_path,recorded,summarize,HERE
from inputs import s13

VIDEO=HERE/'S4_CHARGE_VIDEO.json.gz'
PARTY=HERE/'S4_CHARGE_PARTY.json.gz'
CASES={'legacy':{},'off':dict(fc_charge=False),'tick':{},
       'empirical':dict(auto_model='empirical'),
       'growth':dict(mil_growth=1),'targets':dict(mil_growth=1,mil_per_target=True),
       'nearest':dict(ability_rounding='nearest')}


def video_keys():
    for v in IDS:
        for l in CASES:
            yield v,'charge_'+l,'idle'


def party_keys():
    for v,l,m in keys():
        if l not in PROFILES:
            yield v,l,m
            if m=='idle' or type(m)==int:
                yield v,'tick/'+l,m


def compute(key):
    v,l,m=key
    full=l.startswith('charge_')
    if full:
        p,s=recorded(v)
        case=l[7:]
        s=s13(s) if case=='legacy' else replace(s,auto_model='tick',auto_wait=())
        s=replace(s,**CASES[case])
        opt=None
    else:
        p,s,opt=setup((v,l.removeprefix('tick/'),m))
        if l.startswith('tick/'):
            s=replace(s,auto_model='tick',auto_wait=())
    s=replace(s,motion_scope='linked',auto_model='empirical' if s.auto_model=='profile' else s.auto_model)
    mode='idle' if type(m)==int else m
    runs=[run_path((v,l,mode),i,p,s,opt=opt) for i in range(N)]
    return aggregate(key,s,p,runs,full)


def aggregate(key,s,p,runs,full):
    row=summarize(key,s,runs,full)
    row['auto']=s.resolved_auto
    row['fc_counts']=[len(r['back']) for r in runs]
    if full:
        row['raw_waits']=[b[1] for r in runs for b in r['back']]
        row['wind']=[r['front'] for r in runs]
        row['popup']={}
        for i in p.ids:
            times=[r['popups'][i] for r in runs]
            starts=[a[0] for a in times if a]
            row['popup'][i]=[fmean(map(len,times)),fmean(starts) if starts else None,len(starts)]
    return row


if __name__=='__main__':
    if sys.argv[1:]==['videos']:
        generate(VIDEO,video_keys(),compute)
    elif sys.argv[1:]==['parties']:
        generate(PARTY,party_keys(),compute)
    else:
        sys.exit('videos | parties')

