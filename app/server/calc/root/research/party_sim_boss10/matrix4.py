"""200 full integer paths per condition. The result contains the full cross-tabulation."""
import gzip
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from functools import lru_cache
from itertools import product

from combat import Options, STEMIA, evaluate4
from inputs import Scenario, PICO, GEMMA, samples, equipment
from sources import HERE, old, frozen

FILE = HERE/'S4_STATS.json.gz'
BASE = [r['input']['key'] for r in frozen()]
ALT = ['S+ 에멜다','S+ 알바']
P = BASE[4:7]
COMPARE = BASE[2:7]+ALT
CONDITIONS = list(product(('boss1','multi3'),('idle','tap','pair'),('9','13.5')))
POLICIES = ('front_first','lowest_hp_ratio','spread')


@lru_cache(None)
def parties():
    d = samples()
    for key in ALT:
        p = d[key.replace('+','')]
        d[key] = replace(p,assist=(PICO,GEMMA,1300041),assist_fc=(PICO,GEMMA),
                         healer=True,owned_uniques=tuple(sorted(set(p.owned_uniques)|old.ALL)))
    return d


def keys():
    for h,labels in [('front_first',BASE+ALT),('lowest_hp_ratio',COMPARE),('spread',COMPARE),
                     ('zero',P),('wide_zero',[P[1]]),('second_book',[P[1]]),('fixed',[P[0]])]:
        for key in labels:
            for cond in CONDITIONS:
                yield (key,*cond,h)


def build(key):
    label,enemy,mode,natural,h = key
    p = parties()[label]
    s = Scenario(time_stop=False,enemy=enemy,mode=mode,natural=natural,damage_roll=False,
                 heal_requests=(15,45,75) if p.healer and mode!='idle' else ())
    if h not in ('front_first','second_book','fixed'):
        raise ValueError('과거 회복 정책은 저장 통계에서만 조회합니다. 새 실험은 confirmed_matrix.py를 사용하세요.')
    opt = Options(book_owner=STEMIA if h=='second_book' else None)
    if h=='fixed':
        p = replace(p,holders=tuple(equipment(parties()[P[1]],s).items()))
        s = replace(s,equipment='fixed')
    return p,s,opt


def compute(key):
    p,s,opt = build(key)
    return dict(key=key,owners=equipment(p,s),**evaluate4(p,s,opt=opt))


def read():
    return json.loads(gzip.decompress(FILE.read_bytes()))


def generate(workers=12):
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for row in pool.map(compute,keys()):
            rows.append(row)
            if len(rows)%12==0:
                print(len(rows),row['key'],round(row['summary']['total']['mean']),flush=True)
    raw = json.dumps(rows,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    FILE.write_bytes(gzip.compress(raw.encode(),compresslevel=6,mtime=0))


if __name__=='__main__':
    generate()

