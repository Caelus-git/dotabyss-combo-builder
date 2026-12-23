"""Isolated user-observed rule. No asset link or description-derived execution."""
HUMENA = 1300016
SOURCE = (130001601, 'dodge', 0)
OBSERVATION = ('user in-game observation 2026-12-20 / 자기 정열 +1 / '
               '미확인: 회피당 1000‰ 가정, 횟수 제한·훈련 의존 미확인')


def coverage(enabled):
    return ('미확인', OBSERVATION) if enabled else ('inactive', 'db_humena_dodge=False / '+OBSERVATION)


def reward(fight, i, event):
    if i == HUMENA and fight.s.db_humena_dodge:
        from effect_ir import PASSION
        fight.stack(i, PASSION, 1, SOURCE, event, origin=i)
    elif i in (1300030,1300057):
        observed(fight,i,event)


# DECISIONS_KO §5. 20398 raw value[1] and 20399 from dodge/verified.csv.
CRIT = (0,30,33,35,40,46,50,53,60,63,70)
STAFF = (0,10,17,25,32,47,55,62,77,85,100)
RULES = {(130003001,'dodge',0):(0,'Nina 자기 충격 +1'),
         (130005702,'dodge',2):(1,'20399 자기 충격 +1'),
         (130005702,'dodge',1):(2,'20398 후열 회심 개별 10초'),
         (130005702,'dodge',0):(3,'가정: 설명값 지팡이 120, 비중첩 10초 갱신')}


def observed_status(key,rules,state):
    n,why = RULES[key]
    status = '미확인' if rules[n] and state=='open' else 'inactive'
    return status, 'user in-game observation 2026-12-20 / '+why+' / 1000‰ 가정, 횟수 제한 미확인'


def observed(f,i,event):
    from effect_ir import IMPACT
    from clip_dispatch import Op,Cast
    from decimal import Decimal as D
    slot = f.channels.profiles[i].slots[int(i==1300057)]
    if slot.state!='open':
        return
    rules = f.s.dodge_rules
    if rules[int(i==1300057)]:
        f.stack(i,IMPACT,1,(slot.ability,'dodge',2 if i==1300057 else 0),event,origin=i)
    if i==1300030:
        return
    for enabled,code,rate in ((rules[2],30,CRIT),(rules[3],120,STAFF)):
        if not enabled:
            continue
        key = (slot.ability,'dodge',int(code==30))
        op = Op(str(key),key,'부여',D(0),(),(),(code,rate[slot.level],D(10),0))
        for j in f.p.ids:
            if f.present(j) and (j in f.p.back if code==30 else f.channels.profiles[j].weapon==1060):
                f.apply_buff(Cast(i,0,False,False),op,event,j)
