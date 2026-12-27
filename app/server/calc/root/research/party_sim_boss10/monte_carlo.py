"""Seed ensemble. No mean is ever fed back into a combat state."""
from collections import Counter, defaultdict
from statistics import fmean
from inputs import Scenario, check
from party_sim import simulate
from crystal import replay


def stats(values):
    ordered = sorted(map(float,values))
    def q(p):
        i,r = divmod((len(ordered)-1)*p,100)
        return ordered[i]+(ordered[i+1]-ordered[i])*r/100 if r else ordered[i]
    return dict(mean=fmean(ordered),p10=q(10),p50=q(50),p90=q(90))


def summarize(timeline,battle):
    result = battle.summary(timeline.scenario.seconds)
    result.update(mana=timeline.mana,spent=timeline.spent,wasted=timeline.wasted)
    counts = Counter()
    for e in timeline.events:
        counts[e.kind,e.actor] += 1
        if e.kind=='crest':
            a = e.details
            counts['received',a['target']] += a['held']-a['before']
        if e.kind in ('press','crystal'):
            prefix = f'{e.actor}.{e.kind}.{counts[e.kind,e.actor]}'
            result[prefix+'.time'] = e.t
            result[prefix+'.count'] = e.details['count']
    for lane in ('back','front','assist'):
        for k in ('press','crystal'):
            result[lane+'.'+k] = counts[k,lane]
    for i,m in timeline.members.items():
        prefix = str(i)+'.'
        for key in ('normal','skills','spent','wasted','gauge','held'):
            result[prefix+key] = getattr(m,key)
        for k in ('crit','evade','combo','heal_received','kill','proc','received'):
            result[prefix+k] = counts[k,i]
        result[prefix+'fc'] = len(m.fc)
        result[prefix+'consumption'] = len(m.consumption)
        result[prefix+'used'] = sum(e.details['used'] for e in m.consumption)
        for field,events,keys in [('fc',m.fc,('count','held','rank_bonus','passion_total')),
                                  ('consumption',m.consumption,('held','base','need','qualified','nullified','used','left'))]:
            for n,e in enumerate(events,1):
                sub = f'{prefix}{field}.{n}.'
                result[sub+'time'] = e.t
                for k in keys:
                    result[sub+k] = e.details[k]
    return result


def evaluate(party, scenario=Scenario(), *, runs=200, seed=0, seeds=None):
    check(type(runs) is int and runs>0 and type(seed) is int,'시행 수/시드')
    chosen = tuple(range(seed,seed+runs)) if seeds is None else tuple(seeds)
    check(chosen and all(type(i) is int for i in chosen) and len(set(chosen))==len(chosen),'시드 목록')
    columns = defaultdict(list)
    totals = []
    for i in chosen:
        t = simulate(party,scenario,seed=i)
        b = replay(t)
        row = summarize(t,b)
        totals.append(row['damage'])
        for key,value in row.items():
            columns[key].append(value)
    return dict(seeds=chosen,totals=totals,
                summary={key:dict(n=len(v),conditional=len(v)<len(chosen),**stats(v)) for key,v in sorted(columns.items())})

