"""Observed 1x AUTO inputs. Times are elapsed on the six-minute game clock."""
import csv
from dataclasses import replace
from functools import lru_cache
from inputs import WAITS, Scenario, Party, BOOK, BOW, BERISA, FLARE, CHIHIRO, AQUA, samples
from sources import HERE

MIL,SHAN,ALBA,DI,EM,EL,AI,WIS = 1300024,1100012,1300063,1300010,1200005,1300008,1200019,1300007
MEL,HAL,GR,EMILY = 1300041,1300052,1300006,1300023
IDS = ('v1','v2','v3')
# Read directly from the crest counters, independent of FC snapshots.
# r0034.jpg, 003.567_control.jpg, f00172.jpg respectively.
OPEN = {'v1':((HAL,8),(1300037,8),(1300020,8)),
        'v2':((HAL,8),(DI,8),(EL,8),(1300020,8)),
        'v3':((HAL,10),(FLARE,10),(CHIHIRO,10),(1300042,10))}
# v1/v2/v3 RESULT_KO rows, in the order of the observed back payments.
READY = {'v1':(17,29,47,62),'v2':(12,27,42,57,72,87,103,119,143),'v3':(27,42,67)}
ALL = {'v1':(0,3,4,4),'v2':(2,3,4,3,3,4,4,4,4),'v3':(1,4,4)}
MATCH = dict(ALL,v2=(2,2,3,2,2,3,3,3,3))
SECOND = (MIL,EL,DI,AI)


def elapsed(row):
    minute,second = map(int,row['game_time'].split(':'))
    return 360-60*minute-second


@lru_cache(None)
def records(v):
    def read(name):
        with (HERE/'video_read'/v/(name+'.csv')).open(encoding='utf-8-sig') as f:
            return list(csv.DictReader(f))
    events,mana = read('events'),read('mana_1s')
    assert [elapsed(r) for r in mana]==list(range(len(mana)))
    by = {r['event']:elapsed(r) for r in events}
    back = [elapsed(r) for r in events if r['event']=='back_crystal' or
            r['event'].startswith('back_FC_') or r['event'] in ('back_1','back_2','back_3')]
    assert len(back)==len(WAITS[v])
    return events,mana,by,back


def scenario(v):
    events,mana,by,_ = records(v)
    first = {'v1':(2,7),'v2':(12,2),'v3':(12,2)}[v]
    # Counts in half-open game-time windows. Two replacements in v1 are concurrent.
    groups = {'v1':((3,4,2),(4,5,7),(5,7,8),(7,10,9),(10,12,11),(12,13,10),(13,15,9),(15,16,8),
                    (16,17,7),(17,18,6),(18,19,5),(19,20,3),(20,22,2),(22,23,1)),
              'v2':((3,35,13),(46,62,6),(102,111,10)),
              'v3':((3,5,12),(5,8,4),(73,74,2),(74,75,8))}[v]
    return Scenario(miasma=2,timing='measured',seconds=len(mana)-1,level=106,assault_start=by['assault_start'],
                    break_time=by['assault_break'],break_delay=1 if v=='v2' else 0,
                    opening_time=1 if v!='v3' else 0,start_mana=0 if v=='v1' else 2,
                    charger_first=tuple(zip((MEL,HAL),first)),summons=groups,damage_roll=False,replacements=((5,1),(10,2)) if v=='v1' else (),
                    press_at_end=True)


def recorded(v):
    s = replace(scenario(v),equipment='fixed',initial_crests=OPEN[v])
    book = (BOOK,MIL)
    gear = (book,('漆黒のライフル',SHAN),('深蝕の杖',BERISA))
    if v=='v1':
        p = samples()['P 샤논']
        fc = (ALBA,MIL,SHAN,BERISA)
        p = replace(p,back=fc+p.back[4:],back_fc=fc,assist=(MEL,GR,HAL))
        gear += (('漆黒のツルハシ',GR),)
    elif v=='v2':
        p = replace(samples()['S 에멜다'],assist=(MEL,GR,HAL))
        gear = (book,(BOW,DI))
        dark = records(v)[2]['cards_dark']
        s = replace(s,fallen=((EM,dark,s.seconds+1),(WIS,dark,s.seconds+1)),
                    back_changes=((dark,SECOND),))
    else:
        front,fc = (1300042,CHIHIRO),(MIL,SHAN,ALBA,BERISA)
        p = Party(front,fc+(AQUA,),(FLARE,HAL,MEL),front+(FLARE,),fc,(),
                  '열풍','붕괴',(),False)
        gear += (('覇光の剣',front[0]),('龍牙のナックル',CHIHIRO))
    return replace(p,owned_uniques=tuple(n for n,_ in gear),holders=gear),s
