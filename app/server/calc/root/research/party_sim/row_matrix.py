"""S16. Compare automatic veto lists independently from actual attacks."""
from collections import Counter
from dataclasses import replace
from itertools import pairwise
import sys
from wait_matrix import N,IDS,generate,run_path,recorded,HERE,party_keys as base_keys,setup,CLOCKS
from tick_matrix import GROUPS
from charge_matrix import aggregate
from party_sim import ACTION_SECONDS
from inputs import s16

VIDEO=HERE/'S4_ROW_VIDEO.json.gz'
PARTY=HERE/'S4_ROW_PARTY.json.gz'
CASES={'linked':dict(motion_scope='linked'),'tick':{},'empirical':dict(auto_model='empirical'),
       'frozen':dict(fc_charge=False),'old_wait':dict(auto_model='empirical',motion_scope='linked')}
BACK={label:group+extra for (label,group),extra in zip(GROUPS.items(),
        [(1300037,1300014),(1300007,1200019)],strict=True)}


def video_keys():
    for v in IDS:
        for l in CASES:
            yield v,'charge_'+l,'idle'


def party_keys():
    for v,label,mode in base_keys():
        yield v,label,mode
        if mode=='idle':
            yield v,'tick/'+label,mode
    for v in CLOCKS:
        for label,ids in BACK.items():
            for i in ids:
                if ACTION_SECONDS[i]!=2.8:
                    for prefix in ('','tick/'):
                        yield v,prefix+label,i


def after(t,totals):
    presses=t.of('press','back')
    crossed={}
    for e in t.of('charge'):
        d=e.details
        if d['before']<d['limit']<=d['gauge']:
            crossed[e.actor,e.t]=str(d['source'])
    for a,b in pairwise(presses):
        totals['segments']+=1
        immediate=0
        for i in a.details['roster']:
            z=next((z for z in t.of('self_skill',i) if a.t<z.t<b.t),None)
            if z is None:
                continue
            totals['any']+=1
            delay=float(z.t-a.t)
            if delay<=1:
                totals['within']+=1
            if delay==.9:
                immediate+=1
                totals['source/'+crossed.get((i,a.t),'other')]+=1
        totals['double']+=int(immediate>=2)


def compute(key):
    v,l,m=key
    full=l.startswith('charge_')
    mode='idle' if type(m)==int else m
    totals=Counter()
    if full:
        p,s=recorded(v)
        s=replace(s16(s),**dict({'auto_model':'tick','motion_scope':'row'},**CASES[l[7:]]))
        opt=None
    else:
        label=l.removeprefix('tick/')
        p,s,opt=setup((v,label,mode))
        s=replace(s16(s),auto_model='tick' if l.startswith('tick/') else 'empirical')
        if type(m)==int:
            assert p.back==BACK[label] and m in p.back
            s=replace(s,motion=((m,2.8),))
    runs=[run_path((v,l,mode),i,p,s,opt=opt,observe=(lambda t: after(t,totals)) if full else None)
          for i in range(N)]
    row=aggregate(key,s,p,runs,full)
    row['scope']=s.motion_scope
    if full:
        row['after']=dict(totals)
    return row


if __name__=='__main__':
    if sys.argv[1:]==['videos']:
        generate(VIDEO,video_keys(),compute)
    elif sys.argv[1:]==['parties']:
        generate(PARTY,party_keys(),compute)
    else:
        sys.exit('videos | parties')

