"""S11. Unforced runs and a separate blocker-only comparison on measured windows."""
from dataclasses import replace
from statistics import fmean
from decimal import Decimal as D
from comet import (IDS,READY,WAITS,records,scenario,recorded,GR,EMILY,OPEN)
from combat import Fight, Options
from auto_matrix import generate,P,S,table_case
from monte_carlo import stats
from sources import HERE

FILE = HERE/'S4_COMET_STATS.json.gz'
GATES = ('base','back','field','private','cd10','back10','motion')
VARIANTS = GATES+('flat','zero','five','cleanse')
MODES = ('idle','tap','pair')


def keys():
    for v in IDS:
        for k in VARIANTS:
            yield v,k,'idle'
        yield v,'empty','idle'
        if v=='v3':
            yield v,'return','idle'
            yield v,'visible','idle'
            yield v,'return_visible','idle'
    for v in IDS:
        for m in MODES:
            for l in P+S+[P[0]+' Emily',S[0]+' Emily']:
                yield v,l,m
                if m=='idle':
                    yield v,l+' open',m


def setup(key):
    v,k,m = key
    if k in VARIANTS+('empty','return','visible','return_visible'):
        p,s = recorded(v)
        s = replace(s,auto_model='event',auto_wait=(),natural='video')  # archived S11
        variants = dict(back=dict(motion_scope='back'),field=dict(motion_scope='field'),
            private=dict(shared_cooldown=False),cd10=dict(cooldown=10),
            motion=dict(cast_seconds=4.4),flat=dict(natural='flat'),zero=dict(break_mana=0),
            five=dict(break_mana=5),cleanse=dict(resist_assault=False),
            empty=dict(initial_crests=()),
            visible=dict(positioning=((p.front[0],73,74),(p.front[1],74,75))) if v=='v3' else {})
        if k=='return_visible':
            k='visible'
        return p,replace(s,**variants.get(k,{}))
    observed = k.endswith(' open')
    k = k.removesuffix(' open')
    p,_,_ = table_case(k.removesuffix(' Emily'),mode=m,kit='equal')
    if k.endswith(' Emily'):
        p = replace(p,assist=tuple(EMILY if i==GR else i for i in p.assist))
    common = tuple((i,n) for i,n in OPEN['v1']+OPEN['v2'] if i in p.ids)
    return p,replace(scenario(v),mode=m,auto_model='event',auto_wait=(),natural="video",initial_crests=tuple(dict(common).items()) if observed else ())


class BackCooldown(Fight):
    def press(self,lane):
        super().press(lane)
        if lane=='back':
            self.back_ready = self.now+10
            self.at(self.back_ready,5,self.wake)
        self.ready['back'] = max(self.ready['back'],getattr(self,'back_ready',0))


class ReturnProbe(Fight):
    # v3 first return ~2.95 gross vs confirmed conditional +2.
    def setup(self):
        super().setup()
        self.at(4,1,self.mana,'clock',1,'unattributed')


def press_rows(t):
    ready = None
    for z in t.events:
        d = z.details
        if z.kind=='mana' and d['balance']>=8 and ready is None:
            ready = z.t
        if z.kind=='press':
            if z.actor=='back':
                yield (float(z.t),float(z.t-ready) if ready is not None else None,
                       sum(x>=5 for x in d['held'].values()),d['count'],float(d['balance']+d['cost']))
            if d['balance']<8:
                ready = None


def window_delays(t,v,back_only=False):
    """Query the simulated busy intervals at recorded readiness. Never schedules a press."""
    s,p = t.scenario,t.party
    motion = [(float(z.t),float(z.t+z.details['seconds']),z.actor) for z in t.of('motion_start')]
    prev = 7 if v=='v3' and s.shared_cooldown else None
    last_back = None
    for ready,observed in zip(READY[v],records(v)[3]):
        x = max(ready,prev+s.cooldown) if prev is not None else ready
        if back_only and last_back is not None:
            x = max(x,last_back+10)
        for start,end,i in motion:
            if start>x:
                break
            roster = p.back_fc
            for time,group in s.back_changes:
                if time<=x:
                    roster = group
            if s.motion_scope=='row':
                from inputs import FLARE
                roster = p.back+((FLARE,) if FLARE in p.assist else ())
            if s.motion_scope=='back':
                roster = p.back
            if s.motion_scope=='field':
                roster = p.front+p.back
            if i in roster and not any(j==i and a<=x<b for j,a,b in s.fallen+s.absences):
                x = max(x,end)
        yield float(x-ready)
        prev = last_back = observed


def one(key,seed):
    v,k,m = key
    p,s = setup(key)
    engine = ReturnProbe if k in ('return','return_visible') else BackCooldown if k=='back10' else Fight
    return run_path(key,seed,p,s,engine)


def run_path(key,seed,p,s,engine=Fight,*,opt=None,observe=None):
    v,k,m = key
    holders = {i for _,i in p.holders} if p.holders is not None else None
    opt = opt or Options(weapons=tuple((i,0) for i in p.ids if holders is not None and i not in holders))
    r = engine(p,s,seed=seed,opt=opt).finish()
    t = r.timeline
    if observe is not None:
        observe(t)
    income = t.of('mana')
    assert abs(sum(z.details['amount'] for z in income)-t.spent-t.mana-t.wasted)<D('1e-12')
    assert not any(z.details['reason']=='enemy_drop' for z in income)
    back = list(press_rows(t))
    if m=='idle':
        assert all(b[1] is not None and b[-1]>=8 for b in back)
    popups = {}
    if k.startswith('charge_'):
        popups = {i:[float(e.t) for e in t.of('self_skill',i)] for i in p.ids}
    return dict(popups=popups,motions={i:len(t.of('motion_start',i)) for i in p.back_fc},
                ticks=sum(x.details['balance']>=8 for x in t.of('auto_tick')),
                damage=r.totals['boss'],back=back,front=[float(z.t) for z in t.of('press','front')],
                overlap=r.battle.enemies[0].averages(s.seconds)['overlap_seconds'],
                blocks=list(window_delays(t,v,k=='back10')) if k in GATES else [],
                waste=float(t.wasted),owners=t.owners)


def compute(key):
    runs = [one(key,n) for n in range(200)]
    result = dict(key=key,owners=runs[0]['owners'],seeds=[0,199])
    for k in ('damage','overlap','waste'):
        result[k] = stats([r[k] for r in runs])
    for k in ('front','back'):
        result[k] = stats([len(r[k]) for r in runs])
    presses = [b for r in runs for b in r['back']]
    result['counts'] = [fmean(b[j] for b in presses) for j in (2,3)]
    if key[1] in P+S or key[1].endswith((' Emily',' open')):
        return result
    gaps = [b[0]-a[0] for r in runs for a,b in zip(r['back'],r['back'][1:])]
    result['gaps'] = stats(gaps) if gaps else None
    result['wait'] = stats([b[1] for b in presses])
    result['over10'] = fmean(b[1]>=10 for b in presses)
    result['late'] = fmean(any(t>=73 for t in r['front']) for r in runs)
    result['early2'] = fmean(sum(t<8 for t in r['front'])==2 for r in runs)
    result['sequence'] = []
    for j in range(max(len(r['back']) for r in runs)):
        at = [r['back'][j] for r in runs if len(r['back'])>j]
        result['sequence'].append([len(at),*map(fmean,zip(*at))])
    result['block'] = list(map(fmean,zip(*(r['blocks'] for r in runs))))
    result['example'] = runs[0]
    return result


if __name__=='__main__':
    generate(FILE,keys(),compute)
