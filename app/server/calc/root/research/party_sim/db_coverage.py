"""Read-only coverage ledger, separate from the executable catalogue."""
from collections import Counter,defaultdict
from functools import lru_cache
import json,re
from profiles import rows,require
from effect_ir import registry,references
from db_clips import clips,normal_data
from observed_rewards import SOURCE,coverage,observed_status

REWARDS = {130001601:('자기 정열 +1',),130003001:('자기 충격 +1',),
           130005702:('지팡이 아군 120 10초','후열 30 10초','자기 충격 +1')}


def missing(p,humena_dodge=True,rules=(True,)*4):
    from listeners import handles
    for s in p.slots:
        if s.state!='open':
            yield (p.id,s.ability,'locked',s.reason)
        for n in s.links:
            if n.effect==20397 and s.ability==130005702:
                continue  # empty asset, observation rows below
            if n.kind=='SummonParameterAdditionRate':
                if not referenced_addition(n.effect):
                    yield (p.id,n.key,'unsupported','no summon parameterAdditionAbilityEffectId')
                continue
            if n.kind=='ActionPattern' or handles(n) or n.kind in (
                    'ManaCrystalLevelUp','CrestRequirementReduction','ActionSkillRestriction','ChainSkillRestriction'):
                continue
            if n.status=='pending_stage':
                yield (p.id,n.key,'unsupported','unbound static effect / empty payload')
            elif n.status!='supported':
                yield (p.id,n.key,n.status,n.reason)
            elif n.outputs and isinstance(n.outputs[0][0],str) and n.outputs[0][0] not in ('mana','charge'):
                yield (p.id,n.key,'unsupported','규칙 등록만')
        for j,reward in enumerate(REWARDS.get(s.ability,())):
            key = (s.ability,'dodge',j)
            status = coverage(humena_dodge) if key==SOURCE else observed_status(key,rules,s.state)
            yield (p.id,key,*status)



@lru_cache(None)
def referenced_addition(effect):
    return any(json.loads(r['parameters']).get('parameterAdditionAbilityEffectId')==effect
               for r in rows('db_summons'))


def clip_codes(r):
    if r['event_kind']=='부여':
        return {str(x['buffType']) for x in json.loads(r['buff_refs'] or '[]')
                if x['block']=='buff'} or {''}
    if r['event_kind']=='해제':
        p = json.loads(r['levels'])['level1']
        require(p['cancelType']==0,r['owner'],'cancel')
        return {str(p['cancelBySpecified']['buffType'])}
    return {''}


def classify():
    expected = {(r['source'],r['sub_class'],r['trigger'],r['buffType']):r for r in rows('db_effect_map')}
    actual,refs = Counter(),Counter()
    grouped = defaultdict(list)
    for r in rows('ability_effect'):
        if r['effect_type']=='900':
            actual['ability_effect','','',''] += 1
            refs['ability_effect','','',''] += 1
            continue
        key = tuple(int(r[x]) for x in ('group_id','awakening','link_id','level'))
        if r['kind']=='Effect':
            codes = tuple(str(x['buffType']) for x in references(json.loads(r['level_payload'] or '{}')))
            grouped[key].append((r['sub_class'].removeprefix('AbilitySubAsset_'),codes or ('',)))
        if r['kind']=='Situation':
            grouped[key].append(r['trigger_class'])
    for group in grouped.values():
        for sub,codes in (x for x in group if type(x) is tuple):
            for t in (x for x in group if type(x) is str):
                for b in set(codes):
                    k = 'ability_effect',sub,t,b
                    actual[k] += 1
                    refs[k] += codes.count(b)
    for r in rows('clip'):
        for b in clip_codes(r):
            actual['clip',r['clip_class'],r['event_kind'],b] += 1
    require(actual.keys()==expected.keys(),'unclassified',actual.keys()^expected.keys())
    for k,r in expected.items():
        require(k[0]=='clip' or int(r['ref_count'])==refs[k],k,'RID count')
        yield (*k,int(r['count']),actual[k],refs.get(k,''),r['stage'],r['status'],r['reason_or_guard'])


def ledger():
    from listeners import handles,subscription
    from skill_plan import skill_plan
    for group in registry().values():
        for n in group:
            status,why = n.status,n.reason
            if status=='pending_stage':
                status,why = 'unsupported','unbound static effect / empty payload'
            if n.kind=='SummonParameterAdditionRate' and referenced_addition(n.effect):
                status,why = 'supported','S4 summon referenced only'
            if n.kind=='ActionPattern':
                status,why = 'supported','S2 cursor'
            if handles(n):
                try:
                    subscription(n)
                    status,why = 'supported','single listener'
                except (KeyError,ValueError,TypeError) as error:
                    status,why = 'unsupported',str(error)
            yield ('ability',n.key,n.effect,status,why)
    from profiles import account,resolve
    from clip_dispatch import sequence,compile_plan
    executable,contexts,excluded = set(),set(),{}
    skill_owners = set()
    def add(ops):
        for op in ops:
            skill_owners.add(op.owner)
            add(op.children)
    for p in resolve(account()).values():
        for kind in (20,30):
            skill = skill_plan(p,kind)
            if skill:
                contexts.add(skill.context)
                add(skill.roots)
                for owner,state,reason in skill.issues:
                    excluded[owner] = state,reason
        a = compile_plan(p)
        for context in (a.context,a.special):
            if context:
                contexts.add(context)
                ops,issues = sequence(p,context)
                for owner,state,reason in issues:
                    excluded[owner] = state,reason
                for op in ops:
                    executable.update(x.owner for x in (op,*op.children))
    for r in rows('clip'):
        owner = r['owner']
        ctx = owner.split('/')[1]
        c = clips().get(owner)
        if owner in excluded:
            status,why = excluded[owner]
        elif owner in skill_owners:
            status,why = 'supported','S3 canonical context'
        elif r['context_mask']!='candidate':
            status,why = 'excluded','context mask'
        elif owner in executable:
            status,why = 'supported','S2 기본 프로필 선택 후보'
        elif r['action_id'] in contexts:
            status,why = 'excluded',('muted' if r['muted']=='1' else
                                     '비전투 이동/상태 연출' if r['event_kind'] in ('넉백','상태변경') else
                                     'empty buff / no active operation')
        elif ctx.startswith('ctx'):
            status,why = 'excluded','unselected context'
        elif ctx.startswith('anim') and ctx!='anim0':
            status,why = 'excluded','별칭 또는 미선택 애니메이션'
        else:
            status,why = 'excluded','not selected'
        yield ('clip',owner,r['clip_class'],status,why)
    for aid,rewards in REWARDS.items():
        for j,text in enumerate(rewards):
            key = (aid,'dodge',j)
            status = coverage(True) if key==SOURCE else observed_status(key,(True,)*4,'open')
            yield ('expectation',key,text,*status)


def expectations():
    """Text fragments identify review candidates only. Never infer a numeric node from text."""
    nodes = registry()
    by_action = defaultdict(list)
    for r in rows('clip'):
        by_action[r['action_id']].append(r['owner'])
    for name,fields in (('ability_level',('description','awakening_description')),
                        ('action',('description',)),('crest',('fragment','raw'))):
        for ix,r in enumerate(rows(name),1):
            if name=='ability_level':
                if r['designed']!='1':
                    continue
                key = tuple(int(r[c]) for c in ('group_id','awakening','level'))
                targets = tuple(n.key for n in nodes.get(key,()))
            elif name=='action':
                targets = tuple(by_action[r['action_id']])
            else:
                targets = tuple(r[k] for k in ('link_id','effect_id','source_id') if r[k])
            for field in fields:
                for j,part in enumerate(re.split('[、。\\n]',r[field])):
                    if not part.strip():
                        continue
                    yield (f'{name}/{ix}/{field}/{j}',r['character_id'],part,targets,
                           'unmapped' if not targets else 'multiple' if len(targets)>1 else 'candidate')
