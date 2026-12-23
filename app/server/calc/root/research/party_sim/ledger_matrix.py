"""S17. Free runs and no-assault builder inputs. No observed presses injected."""
from collections import Counter
from functools import partial
from dataclasses import replace
from statistics import fmean
import sys

from inputs import s16,Scenario
from comet import CHIHIRO,recorded,records,IDS
from row_matrix import BACK,after
from wait_matrix import setup,party_keys,CLOCKS,N,run_path,generate,HERE
from monte_carlo import stats
from party_sim import ACTION_SECONDS,BERISA

VIDEO=HERE/'S4_LEDGER_VIDEO.json.gz'
AUX=HERE/'S4_LEDGER_AUX.json.gz'
PARTY=HERE/'S4_LEDGER_PARTY.json.gz'
CASES=('ledger','empirical','s16','meteor','interval')
BUILDER_MIASMA=2
BUILDER_SPEED=2
BUILDER_AUTO_PERIOD=1.00  # A1, real-time throttle
VIDEO_AUTO_PERIOD=1.02    # video_read/ticks, effective interval at 1x
LEVELS=(BUILDER_MIASMA,0)


# USER_ANSWERS_1218_KO: released slots, not ability awakening tiers.
# All three recordings share the same account. Never replace the builder basis.
VIDEO_ACCOUNT = (130002402,130002403,130006302,130005601,130005602,130005603)


def video(v,k='asset',*,account=VIDEO_ACCOUNT,full=True):
    p,s=recorded(v)
    slots=tuple(a for a in account if a//100 in p.ids)
    s=replace(s,auto_period=VIDEO_AUTO_PERIOD,recorded_slots=slots,video_max_abilities=full)
    if k=='asset':
        return p,replace(s,timing='asset',chain_seconds=None)
    if k=='s16':
        return p,s16(s)
    if k=='fist':
        return p,replace(s,intervals=((CHIHIRO,1.7),),normal_motion=((CHIHIRO,.7),))
    if k=='interval':
        return p,replace(s,charger_first=(),opening_time=0,start_mana=0)
    if k=='meteor' and BERISA in p.ids:
        return p,replace(s,motion=((BERISA,6.05),))
    return p,replace(s,auto_model='empirical' if k=='empirical' else 'tick')


def builder(key, *, speed=BUILDER_SPEED,timing='asset',auto_period=BUILDER_AUTO_PERIOD):
    """Accept (clock, party, mode) or the explicit (level, clock, party, mode)."""
    level,v,l,m=(BUILDER_MIASMA,*key) if len(key)==3 else key
    mode='idle' if type(m)==int else m
    p,s,opt=setup((v,l,mode))
    # Only observed fight length and add waves vary between clocks.
    s=Scenario(seconds=s.seconds,summons=s.summons,replacements=s.replacements,
               speed=speed,miasma=level,auto_period=auto_period,assault_start=None,mode=mode,heal_requests=s.heal_requests,timing=timing)
    if type(m)==int:
        assert p.back==BACK[l] and m in p.back
        s=replace(s,motion=((m,2.8),))
    assert s.assault_start is None and s.resolved_auto=='tick'
    return p,s,opt


def video_keys():
    return [(v,k) for v in IDS for k in CASES if k!='meteor' or v!='v2']+[('v3','fist')]


def keys():
    for level in LEVELS:
        for key in party_keys():
            yield level,*key
        for v in CLOCKS:
            for l,g in BACK.items():
                for i in g:
                    if ACTION_SECONDS[i]!=2.8:
                        yield level,v,l,i


def curve(t):
    it=iter(z for z in t.events if z.kind in ('press','mana'))
    e=next(it,None)
    val=0
    out=[]
    for sec in range(t.scenario.seconds+1):
        while e and e.t<=sec:
            val=float(e.details['balance'])
            e=next(it,None)
        out.append(val)
    return out


def observed(v):
    return [float(r['mana_number'])+float(r['bar_fraction_estimate']) for r in records(v)[1]]


def probes():
    for level in LEVELS:
        for v in CLOCKS:
            yield level,v,'P 샤논','meteor'
            yield level,v,'P 스테미아','body'


def probe(key, *, speed=BUILDER_SPEED,timing='asset'):
    level,v,l,kind=key
    p,s,opt=builder((level,v,l,'idle'),speed=speed,timing=timing)
    if kind=='meteor':
        s=replace(s,motion=((BERISA,6.05),))
    else:
        s=replace(s,motion=((1300058,2.5),))
    rows=[run_path((v,l,'idle'),n,p,s,opt=opt) for n in range(N)]
    return dict(key=key,damage=stats([r['damage'] for r in rows]),fc_counts=[len(r['back']) for r in rows])


def compute(key, *, speed=BUILDER_SPEED,timing='asset'):
    if len(key)==4:
        p,s,opt=builder(key,speed=speed,timing=timing)
        _,v,l,m=key
        rows=[run_path((v,l,s.mode),seed,p,s,opt=opt) for seed in range(N)]
        return dict(key=key,damage=stats([r['damage'] for r in rows]),fc_counts=[len(r['back']) for r in rows])
    v,k=key
    p,s=video(v,k)
    a=Counter()
    mana=[]
    def observe(t):
        after(t,a)
        for press in t.of('press','back'):
            for i in press.details['roster']:
                a['within_all']+=sum(press.t<z.t<=press.t+1 for z in t.of('self_skill',i))
        mana.append(curve(t))
        assert len(t.of('assault_start'))==len(t.of('assault_break'))==1
    rows=[run_path((v,'charge_'+k,'idle'),seed,p,s,observe=observe) for seed in range(N)]
    mean=list(map(fmean,zip(*mana)))
    obs=observed(v)
    assert len(mean)==len(obs)
    a['popup']=sum(len(ts) for r in rows for ts in r['popups'].values())
    return dict(key=key,after=a,curve=mean,mae=fmean(abs(x-y) for x,y in zip(mean,obs)),
                individual_mae=fmean(abs(x-y) for seq in mana for x,y in zip(seq,obs)),
                back=[r['back'] for r in rows],front=[r['front'] for r in rows],
                overlap=stats([r['overlap'] for r in rows]),
                counts={i:fmean(len(r['popups'][i]) for r in rows) for i in p.ids})


if __name__=='__main__':
    if sys.argv[1:]==['videos']:
        generate(VIDEO,video_keys(),compute)
    elif sys.argv[1:]==['probes']:
        generate(AUX,probes(),partial(probe,speed=1,timing='measured'))  # s17/s18 archive
    elif sys.argv[1:]==['parties']:
        generate(PARTY,keys(),partial(compute,speed=1,timing='measured'))  # s17/s18 archive
    else:
        sys.exit('videos | parties | probes')
