"""P2. Compile canonical action contexts only. No character descriptions or effect.csv."""
from collections import defaultdict
from dataclasses import dataclass,replace
from decimal import Decimal as D,ROUND_CEILING
from functools import lru_cache
import json,re
from profiles import rows,freeze,require,Unsupported
from effect_ir import IMPACT
from clip_dispatch import Op,target,read_value,nested


@dataclass(frozen=True)
class SkillPlan:
    context: str
    prep: D
    body: D
    search: tuple
    roots: tuple
    costs: tuple
    issues: tuple
    cases: tuple
    requires_empty: bool = False


@lru_cache(None)
def enhanced():
    # Raw managed-reference table recovered by s6/raw.py.
    return freeze({(r['owner'],r['clip'],r['rid']):int(r['value'])
                   for r in rows('db_enhance') if r['type']=='SkillEnhanceConditionTargetHasAbnormal'})


@lru_cache(None)
def no_landing():
    # s6/proof6.py verified the projectile FSM has no child timeline refs.
    return frozenset((r['owner'],r['clip']) for r in rows('db_no_landing'))


def split_rate(percent,count):
    require(count>0,'empty split')
    if count==1:
        return percent
    return float((D(str(percent))/count).quantize(D('.01'),rounding=ROUND_CEILING))


@lru_cache(None)
def tables():
    actions = {(int(r['character_id']),int(r['kind'])):r for r in rows('action') if r['kind'] in ('20','30')}
    cast = {r['action_id']:json.loads(r['search']) for r in rows('db_cast')}
    split = {r['owner']:r for r in rows('db_split')}
    proven = {r['owner']:r for r in rows('db_director')}
    clips,targets = defaultdict(list),{}
    for r in rows('clip'):
        if r['action_id'] in cast and r['context_mask']=='candidate':
            if r['owner'] in proven:
                proof = proven.pop(r['owner'])
                a = actions[int(r['character_id']),20 if r['action_id'].endswith('/ctx0') else 30]
                require((proof['parent'],proof['bundle'],proof['timeline'],proof['asset'],proof['track'],proof['offset'])
                        ==(a['director'],r['bundle'],r['timeline_pid'],r['clip_id'],json.loads(r['track_path'])[-1],
                           r['root_start']) and r['layer']=='root' and proof['child'],'runtime child')
                r = dict(r,binding='runtime_child')
            clips[r['action_id']].append(r)
    require(not proven,'unmatched director')
    for r in rows('target'):
        if r['action_id'] in cast and r['block_active']=='1' and r['context_mask']=='candidate':
            require(r['owner'] not in targets,'ambiguous target')
            targets[r['owner']] = r
    motion,flow = {},defaultdict(D)
    for r in rows('motion'):
        i = int(r['character_id'])
        if r['variant']=='context' and r['action_id'] in cast:
            motion[i,int(r['kind'])] = D(r['own_tracks'])
        elif r['variant'] in ('prep24','prep25'):
            if r['duration']:
                motion[i,r['variant']] = D(r['duration'])
        elif r['variant']=='flow' and r['node']!='Sequence':
            a = json.loads(r['params'],parse_float=D)
            seconds = a.get('Single_duration',a.get('Single_seconds'))
            if seconds is None:
                seconds = sum(D(str(v['duration'])) for v in json.loads(r['node_timelines']).values())
            flow[i] += D(seconds)
    for i,v in flow.items():
        motion[i,20] = v
    require({a['action_id'] for a in actions.values()}==cast.keys(),'missing action projection')
    return freeze((actions,cast,split,clips,targets,motion))


def decode(p,r,t):
    k = r['event_kind']
    if r['clip_class']=='HitSplitDamageSkillClip':
        row = tables()[2][r['owner']]
        key = [r[x] for x in ('bundle','character_id','source_path','timeline_pid')]
        require(json.loads(row['path'])==key+[json.loads(r['track_path'])[-1],r['clip_id']]
                and row['occurrence']==r['occurrence'],'split join')
        d = nested(p,json.loads(row['params'])['parameter']['parameters'])
        require(not any((d['damageUpType'],d['damageEnhance']['enhances'],d['abnormalConditionFlag'],
                         d['abnormalUpDamage'])),'split enhancement')
        return '피해(분산)',(d['damage'],(),0)
    if k=='상태이상':
        v = read_value(p,r)
        require(v[0] in (1,2,3,4,5,6,101) and v[2]>0,'status type or duration',v[0],v[2])
        return k,v
    if k not in ('부여','해제','충전(마나)','피해','배리어','상태이상해제','부활'):
        return k,read_value(p,r)
    if k in ('부여','해제'):
        cancel = json.loads(r['extra'])['clipFuncType']
        require(cancel==int(k=='해제') and t['block']==('buffCancel' if cancel else 'buff'),'block')
    require(r['param_type'] in ('0','1'),'level axis')
    label = 'level'+str(p.skill if r['param_type']=='1' else 1)
    a = json.loads(r['levels'])[label]
    if k=='피해':
        require(a['damageType']==a['damageUpType']==0 and a['damage']>0,'damage type')
        bonus = tuple((enhanced()[(r['owner'],r['clip_id'],str(b['condition']['rid']))],b['damage'])
                      for b in a['damageEnhance']['enhances'])
        return k,(a['damage'],bonus,0)
    if k=='충전(마나)':
        return k,(D(str(a['chargeValue']))/100,)
    if k=='배리어':
        end = a['buffEndSituation']
        require(end['situation']==7,'barrier')
        return k,(a['damagePermille'],a['barrierPermille'],D(end['value'])/1000)
    if k in ('상태이상해제','부활'):
        return k,(json.dumps(a,sort_keys=True),)
    ref, = [b for b in json.loads(r['buff_refs']) if b['block']==t['block'] and b['level']==label]
    if k=='해제':
        d = json.loads(ref['cancel'])
        require(d==a and d['cancelType']==0 and d['cancelBySpecified']['buffType'],'cancel')
        return k,(d['cancelBySpecified']['buffType'],)
    b,end = a['buffParameter'],a['buffEndSituation']
    c = b['buffType']
    require(c==int(ref['buffType']) and str(b['parameterReference']['rid'])==ref['parameterReference.rid']
            and not int(b['BuffTargetFilter']['m_PathID']),'buff join')
    d = json.loads(ref['ref_data'])
    require(ref['ref_status']=='ok' or c==170 and d is None,'buff reference')
    s = end['situation']
    require(s in (0,7,23,20000),'end situation')
    duration = D(end['value'])/1000 if s==7 else D(0)
    if c==701:
        a = d['interval']
        return 'DoT',(c,a['damageMultiplierPermille'],duration,D(a['milliSec'])/1000)
    if c==202:
        require(d['valueType']==0 and d['limit']==0,'weakness rate')
    if c==602:
        d = {'value':d['provocation']['hate']}
        require(d['value']==1000 and json.loads(ref['ref_data'])['provocation']['distance']==10,'provocation')
    if c==1:
        return k,(c,d['rate'],duration,d['statusSourceType'])
    if c==170:
        v = 1
    elif c==608:
        v = d['_targetBuffType']
    else:
        v = next((d[x] for x in ('value','rate','_probability','grantStackCount','stack') if x in d),None)
        require(v is not None,'buff value')
    return ('일회부여' if s==23 else k),(c,v,duration,(d or {}).get('limit',0))


@lru_cache(None)
def branch_terms():
    """Branch conditions that clip.csv does not have: the track conditions of projectiles in the shared bundle."""
    return freeze({(r['timeline'],r['branch']):r['condition'] for r in rows('db_branch')})


def conditions(r):
    branch = r['active_branch'] or branch_terms().get((r['timeline_pid'],r['branch'].split('/')[-1]),'')
    if branch:
        out = []
        for term in branch.split(' | '):
            m = re.fullmatch(r'(met|not_met):(BuffSpend|HasBuffStack|HasBuff)\(buff (\d+)(?: x(\d+))?\)@',term)
            require(m,'condition',term)
            out.append((m[2],int(m[3]),int(m[4] or 1),m[1]=='met'))
        return tuple(out)
    group = r['branch'].split('/')[-1]
    if group in ('FCFront','FCBack','FCAssist'):
        return (('lane',group[2:].lower(),0,True),)
    require(group in ('(공통)','ActionSkill','ChainSkill'),'unresolved group',group)
    return ()


@lru_cache(None)
def skill_plan(p,kind,diagnostic=None):
    actions,cast,_,clips,targets,motion = tables()
    i = p.id
    a = actions.get((i,kind))
    if not a:
        require(kind==20 and (i,30) in actions,'missing chain')
        return None
    ctx = a['action_id']
    s = cast[ctx]
    search = ()
    if s:
        count = nested(p,s['levels'])['targetCount']
        search = (0,s['target'],count,s['partyPosition'],s['containSelf'],s.get('includeAssistAsTarget',0),
                  s['elementTypeFlag'],s['weaponTypeFlag'],100,s['targetOption'],
                  ORDERS[s['skillTarget']],tuple(s['targetOptionData.buffs']))
    roots,kids,issues,costs,cases = [],defaultdict(list),[],set(),[]
    if a['execute_conditions'] not in ('','[]'):
        require([d['class'] for d in json.loads(a['execute_conditions'])]==['SkillExecuteConditionServantSummonNotExist'],'summon gate')
    for r in clips[ctx]:
        o,k = r['owner'],r['event_kind']
        if 'TypeDirectorPairs' in r['source_path'] or ('_animationController:Timeline' in r['source_path']
                and 'parameter.prefab:Unit' in r['source_path']):
            issues.append((o,'excluded','servant subtree'))
            continue
        if k in ('넉백','상태변경','구속'):
            issues.append((o,'unsupported',k+' / servant or movement'))
            continue
        try:
            require(r['muted']=='0' and r['window_status']=='in','window')
            require(r['binding'] in ('root','exposed','runtime_child') or r['binding'].startswith(('secondary(','field:')),
                    'unbound director')
            t = targets[o]
            try:
                cond = conditions(r)
            except Unsupported:
                # Explicitly selected diagnostic path only. Never infer a threshold from a track name.
                if diagnostic is None or r['branch']!=diagnostic:
                    raise
                cond = ()
            if k=='소환':
                from summons import summon_spec
                v = summon_spec(p,r)
                if not v.hits:
                    if v.projectile:
                        issues.append((o,'미확인','포탄 60 Hz, 몸체별 첫 접촉 1회 가정'))
                    elif r['clip_class']=='SummonMirrorSkillClip':
                        issues.append((o,'미확인','석상: 맞거나 쓰러지지 않음, 연격 없음 가정'))
                    else:
                        issues.append((o,'unsupported','servant attack unresolved'))
            else:
                k,v = decode(p,r,t)
            if k=='부활':
                require(json.loads(v[0])['recover']['healType']==2,'revive amount')
            if k=='상태이상해제':
                require(json.loads(v[0])['cancelType']==0,'cleanse strategy')
            costs.update((c,n) for what,c,n,_ in cond if what=='BuffSpend')
            child = r['layer']=='secondary'
            key = tuple(r[z] for z in ('action_id','track_path','clip_id','occurrence'))
            op = Op(o,key,k,D(r['local_start' if child else 'root_start']),cond,target(t),v)
            if child:
                parents = json.loads(r['parent_candidates'])
                require(parents,'no parent')
                for parent in dict.fromkeys(b['owner'] for b in parents):
                    kids[parent].append(op)
            else:
                roots.append(op)
        except (TypeError,KeyError,ValueError) as e:
            issues.append((o,'unsupported',str(e)))
    seen = set()
    def build(nodes):
        for op in sorted(nodes,key=lambda item:(item.offset,item.kind!='검사')):
            seen.add(op.owner)
            if op.kind=='발사':
                children = tuple(build(kids.get(op.owner,())))
                if not children:
                    if (op.owner,op.key[2]) in no_landing():
                        issues.append((op.owner,'excluded','fire only / FSM has no linked landing timeline'))
                    else:
                        issues.append((op.owner,'unsupported','no bound landing'))
                op = replace(op,children=children)
            yield op
    ops = tuple(build(roots))
    for o in {op.owner for group in kids.values() for op in group}-seen:
        issues.append((o,'unsupported','no active parent'))
    prep = motion.get((i,'prep24' if kind==20 else 'prep25'))
    if prep is None:
        issues.append((ctx,'미확인','prep absent / body clock only'))
        prep = D(0)
    return SkillPlan(ctx,prep,motion[i,kind],search,
                     ops,tuple(sorted(costs)),tuple(issues),tuple(cases),a['execute_conditions'] not in ('','[]'))


def late_costs(op):
    """The costs that are paid when this projectile is made: BuffSpend conditions of the clips inside it."""
    return tuple(sorted({c[1:3] for o in op.children for c in o.condition if c[0]=='BuffSpend'}))


def spends(p):
    """Impact the force chain of this member takes."""
    plan = skill_plan(p,30)
    return sum(n for k,n in plan.costs if k==IMPACT) if plan else 0


ORDERS = {10001:'HighestHate',10002:'HighestHpRatio',10003:'LowestHpRatio',10005:'HighestHp',
          10011:'HighestAttack',20001:'MostFarTarget',20002:'MostNearTarget'}
