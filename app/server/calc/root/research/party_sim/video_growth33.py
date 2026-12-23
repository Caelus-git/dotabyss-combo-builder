"""DC release IDs for the recorded account. Never mutate the shared party_eval windows."""
from copy import copy
from functools import lru_cache
from inputs import BERISA

MIL=1300024
ROWS={MIL:(1006530,1006630,1006730),BERISA:(1019730,1019830,1019930)}

@lru_cache(None)
def maximum(i):
    from growth27 import snapshot
    from sources import data
    w=copy(data().template(i))
    selected=[]
    for a,old,id_ in zip(snapshot()[0][i]['abilities'],w.x['abilityLevels'],ROWS[i],strict=True):
        tiers=a['details_by_awakening_tier']
        row=max(tiers[str(max(map(int,tiers)))],key=lambda r:r['level'])
        assert (row['id'],row['awakening_tier'],row['level'],a['id'])==(id_,2,10,old['id'])
        selected.append(dict(old,tier=2,level=10,requestedLevel=10,detailId=id_,
                             text=row['description'],extra=row['awakening_description']))
    basis=dict(w.x['basis'],abilityTiers={str(a['id']):2 for a in selected})
    w.x=dict(w.x,basis=basis,abilityLevels=selected)
    w.abilities=' / '.join(a[k] for a in selected for k in ('text','extra')).replace(
        '{','').replace('}','').replace('％','%')
    return w

