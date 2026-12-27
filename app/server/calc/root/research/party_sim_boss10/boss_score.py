"""Boss tab: which party is best. Pure functions on finished fights, standard library only, no simulator needed.

A fight is a mapping with won (seconds or None), broken (seconds or None), progress (0..1 on the way to the break of the
assault, 1..2 in the last line) and fallen (rows that begin with the member), as in Result.tab. All parties of one
comparison fight the same seeds in the same order, at the same strength of our side.
"""
from collections import Counter
from math import fsum,sqrt

LIMIT = 360                       # seconds of a fight, the time of a fight that is not won
SURE = .9                         # win share from which only the time counts
NOISE = 1.96                      # standard errors of a paired difference that count as the same
LADDER = (1.,1.25,1.5)            # strength of our ATK, DEF and HP
LOWER = {1.:.8,1.25:1.,1.5:1.25}  # the step below, for parties that are the same
WANTED = .5                       # win share of the best party that a step of the ladder needs


def won(fight,nobody=False):
    """nobody: a win counts only when nobody fell."""
    return fight['won'] is not None and not (nobody and fight['fallen'])


def seconds(fight,nobody=False):
    return fight['won'] if won(fight,nobody) else LIMIT


def value(fight,nobody=False):
    """One number for the search: 0..1 assault not broken, 1..2 broken, 5..6 won, faster is more."""
    if won(fight,nobody):
        return 5+1-fight['won']/LIMIT
    low,high = (0,1) if fight['broken'] is None else (1,2)
    return min(high,max(low,fight['progress']))


def mean(rows):
    rows = tuple(rows)
    return fsum(rows)/len(rows)


def summary(fights,nobody=False):
    fights = tuple(fights)
    fallen = Counter(i for f in fights for i in {row[0] for row in f['fallen']})
    return dict(fights=len(fights),wins=sum(won(f,nobody) for f in fights),clean=sum(won(f,True) for f in fights),
                broken=sum(f['broken'] is not None for f in fights),seconds=mean(seconds(f,nobody) for f in fights),
                progress=mean(f['progress'] for f in fights),value=mean(value(f,nobody) for f in fights),
                fallen=dict(sorted(fallen.items(),key=lambda x:(-x[1],x[0]))))


def difference(a,b,of,nobody=False):
    """(mean of a - b on the same seeds, half width of its noise). of: seconds or won."""
    if len(a)!=len(b) or not a:
        raise ValueError('paired fights',len(a),len(b))
    d = [of(x,nobody)-of(y,nobody) for x,y in zip(a,b)]
    m = mean(d)
    if len(d)==1:
        return m,float('inf')
    return m,NOISE*sqrt(fsum((x-m)**2 for x in d)/(len(d)-1)/len(d))


def same(a,b,of,nobody=False):
    m,noise = difference(a,b,of,nobody)
    return abs(m)<=noise


def order(parties,lower=None,sure=SURE,nobody=False):
    """Names, best first. parties: name -> its fights. lower: name -> its fights one step lower on the ladder, or None.
    Sure parties by mean time, then the others by win share, progress, time. Among those that are the same as the first of
    the remaining ones the one with the larger win share on the lower step goes first, then the one with the larger value()."""
    parties = {k:tuple(v) for k,v in parties.items()}
    facts = {k:summary(v,nobody) for k,v in parties.items()}
    below = {k:mean(won(f,nobody) for f in v) for k,v in (lower or {}).items() if v}
    share = lambda k:facts[k]['wins']/facts[k]['fights']
    certain = [k for k in parties if share(k)>=sure]
    out = []
    for group,key,of in ((certain,lambda k:(-facts[k]['seconds'],),seconds),
                         ([k for k in parties if k not in certain],lambda k:(share(k),facts[k]['progress'],-facts[k]['seconds']),won)):
        left = sorted(group,key=key,reverse=True)
        while left:
            first = left[0]
            equal = [k for k in left if k==first or same(parties[first],parties[k],of,nobody)]
            best = max(equal,key=lambda k:(below.get(k,0),0 if of is seconds else facts[k]['value']))   # then the earlier one
            out.append(best)
            left.remove(best)
    return out


def gap(best,other,sure=SURE,nobody=False):
    """What to say about a swap against the first place: {'kind','value','sure'}. kind 'time': seconds longer (+) when both
    are sure to win, else 'win': difference of the win share. sure False: inside the noise."""
    both = all(mean(won(f,nobody) for f in x)>=sure for x in (best,other))
    m,noise = difference(other,best,seconds if both else won,nobody)
    return dict(kind='time' if both else 'win',value=m,noise=noise,sure=abs(m)>noise)


def rung(best):
    """best: step of the ladder -> win share of its best party, as far as it was measured. The first step with half of the
    fights won. measured False: that step has to be fought next. raised: above our real strength. hard: not even the top."""
    for step in LADDER:
        if step not in best:
            return dict(rung=step,raised=step>LADDER[0],hard=False,measured=False)
        if best[step]>=WANTED:
            return dict(rung=step,raised=step>LADDER[0],hard=False,measured=True)
    return dict(rung=LADDER[-1],raised=True,hard=True,measured=True)
