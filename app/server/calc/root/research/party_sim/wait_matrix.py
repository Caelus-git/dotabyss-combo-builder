"""Empirical back AUTO waits. Run 'videos' first, then 'parties'."""
import sys
from statistics import fmean
from dataclasses import replace
from auto_matrix import generate, table_case, read, ALT
from comet_matrix import P,S,IDS,MODES,GR,EMILY,recorded,run_path
from inputs import Scenario, EMPIRICAL_WAIT
from monte_carlo import stats
from sources import HERE

VIDEO = HERE/'S4_WAIT_VIDEO.json.gz'
FLAT = HERE/'S4_WAIT_FLAT.json.gz'
PARTY = HERE/'S4_WAIT_PARTY.json.gz'
WAITS = {'measured':{},'none':dict(auto_wait=()),'half':dict(wait_scale=.5),
         'long':dict(wait_scale=1.5),'fixed':dict(auto_wait=(9,))}
CLOCKS = (*IDS,'90s')
LABELS = P+S+ALT+[P[0]+' Emily',S[0]+' Emily',P[1]+' wide']
N = 200


def video_keys():
    for v in IDS:
        for profile in ('video','flat'):
            for k in WAITS:
                yield v,k,profile


def party_keys():
    for v in CLOCKS:
        for mode in MODES:
            for label in LABELS:
                yield v,label,mode


def setup(key):
    v,l,m = key
    if l in WAITS:
        p,s = recorded(v)
        return p,replace(s,auto_model='event',natural=m,**WAITS[l]),None
    label = l.removesuffix(' Emily').removesuffix(' wide')
    p,s,opt = table_case(label,mode='idle',kit='equal',recording='v1' if v=='90s' else v)
    if v=='90s':
        # Generic S10 waves and first grants, v1 assault phase.
        s = Scenario(assault_start=s.assault_start,break_time=s.break_time,damage_roll=False)
    if l.endswith(' Emily'):
        assert GR in p.assist
        p = replace(p,assist=tuple(EMILY if i==GR else i for i in p.assist))
    if label in ALT:  # preserve the original Pico/Gemma support FC variant
        p,_,_ = table_case(label,mode='tap',kit='equal',recording='v1')
    s = replace(s,mode=m,heal_requests=(15,45,75) if p.healer and m!='idle' else ())
    return p,s,replace(opt,area_back=l.endswith(' wide'))


def compute(key,flat=False):
    v,l,m = key
    p,s,opt = setup(key)
    s = replace(s,auto_model='event',auto_wait=() if l=='none' else (s.auto_wait or EMPIRICAL_WAIT))
    if flat:
        s = replace(s,natural='flat')
    mode = 'idle' if l in WAITS else m
    runs = [run_path((v,l,mode),seed,p,s,opt=opt) for seed in range(N)]
    return summarize(key,s,runs,l in WAITS)


def summarize(key,s,runs,full):
    result = dict(key=key,owners=runs[0]['owners'],seeds=[0,N-1],natural=s.natural,
                  damage=stats(r['damage'] for r in runs),seconds=s.seconds,
                  overlap=stats(r['overlap'] for r in runs),
                  front=stats(len(r['front']) for r in runs),
                  back=stats(len(r['back']) for r in runs))
    if not full:
        return result
    presses = [b for r in runs for b in r['back']]
    gaps = [b[0]-a[0] for r in runs for a,b in zip(r['back'],r['back'][1:])]
    result.update(gaps=dict(stats(gaps),min=min(gaps),max=max(gaps)),wait=stats(b[1] for b in presses),
                  cash=stats(b[4] for b in presses),at_cap=fmean(b[4]==10 for b in presses),
                  double=fmean(r['overlap']>0 for r in runs),
                  early=fmean(sum(t<8 for t in r['front'])==2 for r in runs),
                  late=fmean(any(t>=73 for t in r['front']) for r in runs),
                  same=fmean(b[3] for b in presses),sequence=[],example=runs[0])
    for j in range(max(len(r['back']) for r in runs)):
        at = [r['back'][j] for r in runs if len(r['back'])>j]
        result['sequence'].append([len(at),*map(fmean,zip(*at))])
    return result


def flat_idle(key):
    return compute(key,flat=True)


if __name__=='__main__':
    if sys.argv[1:] == ['videos']:
        generate(VIDEO,video_keys(),compute)
    elif sys.argv[1:] == ['parties']:
        generate(PARTY,party_keys(),compute)
    elif sys.argv[1:] == ['flat']:
        generate(FLAT,(key for key in party_keys() if key[2]=='idle'),flat_idle)
    else:
        sys.exit('videos | parties | flat')

