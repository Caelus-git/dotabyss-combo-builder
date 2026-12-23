"""Battle-only readers. Receipt accepts a preselected hit, never runs an action or FC."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal as D
from functools import lru_cache
from types import MappingProxyType
import json
from profiles import require,rows,Unsupported,freeze
from status_effects import STRATEGY


@dataclass(frozen=True)
class Clip:
    owner: str
    key: tuple
    kind: str
    axis: int
    ability: int
    levels: str
    refs: str
    offset: D
    gate: tuple
    bound: bool

    def read(self,p):
        require(self.owner.split('/')[0]==str(p.id),'clip owner')
        if self.axis==0:
            level = 1
        elif self.axis==1:
            level = p.skill
        elif self.axis in (2,3):
            from clip_dispatch import slot_for
            slot = slot_for(p,self.ability)
            level = slot.level if self.axis==2 else slot.tier
            require(level>0,self.owner,'inactive axis')
        else:
            raise Unsupported(('axis',self.owner))
        payload = json.loads(self.levels).get('level'+str(level))
        require(payload,self.owner,'payload')
        return level,payload

    def buff(self,p):
        lv,raw = self.read(p)
        buff,end = raw['buffParameter'],raw['buffEndSituation']
        code = buff['buffType']
        require(end['situation']==7 and not int(buff['BuffTargetFilter']['m_PathID']),'expiry/filter')
        ref, = [r for r in json.loads(self.refs) if r['block']=='buff' and r['level']==f'level{lv}'
                and int(r['buffType'])==code and r['parameterReference.rid']==str(buff['parameterReference']['rid'])]
        a = json.loads(ref['ref_data'])
        require(a and a.get('valueType')==0 and not a.get('limit'),'미확인',self.owner)
        return code,a['value'],D(end['value'])/1000

    def receive(self,p,enemy,now,event,b,*,hit,damage,avoid=None):
        require(self.bound and self.gate,self.owner,'unresolved binding/receipt')
        q,required,count_type,received = self.gate
        require(count_type==received==0,'receipt mode',self.owner)
        if not hit or (required and not damage) or enemy.closed(self.kind!='상태이상'):
            return 'no_effect'
        if avoid is not None:
            accuracy = 1000+b.get(180,0)-b.get(181,0)-avoid
            if not enemy.streams.chance(p.id,self.key,self.owner,event,'accuracy',enemy.key,accuracy+1):
                return 'evaded'
        if q<100 and not enemy.streams.chance(p.id,self.key,self.owner,event,'target',enemy.key,q):
            return 'gate_failed'
        if self.kind=='상태이상':
            _,a = self.read(p)
            require(a['parameterLotteryType']==0,'status lottery')
            return enemy.status(a['abnormalConditionType'],a['applyProbabilityPermille'],
                                D(str(a['duration'])),now,b,p.id,self.key,event)
        require(self.kind=='부여',self.owner,'not hostile effect')
        code,value,seconds = self.buff(p)
        require(code in STRATEGY,self.owner,'unverified debuff')
        return enemy.debuff(code,value,seconds,now,p.id,self.key,event)


@lru_cache(None)
def clips():
    gates = defaultdict(list)
    for r in rows('target'):
        if r['phase']=='receive' and r['block_active']=='1' and r['block'] in ('parameter','buff'):
            gates[r['owner']].append(tuple(int(r[k]) for k in
                ('probability','require_damage','execute_count_type','received_damage')))
    out = {}
    for r in rows('clip'):
        owner = r['owner']
        if r['event_kind'] not in ('상태이상','부여','충전(게이지)','피해','회복','피해(흡수)'):
            continue
        key = tuple(r[k] for k in ('action_id','track_path','clip_id','occurrence'))
        bound = (r['muted']=='0' and r['window_status']=='in'
                 and r['binding'].startswith(('exposed','secondary','root')))
        # A context director can enable its own initially muted Action/Chain group.
        lane = r['branch'].split('/')[0]
        if r['ancestor_muted']!='0':
            bound = bound and (owner.split('/')[1],lane) in (('ctx0','ActionSkill'),('ctx1','ChainSkill'))
        require(owner not in out,owner,'duplicate')
        out[owner] = Clip(owner,key,r['event_kind'],int(r['param_type'] or -1),
                          int(r['ability_id'] or 0),r['levels'],r['buff_refs'],D(r['root_start']),
                          gates[owner][0] if len(gates[owner])==1 else (),bound)
    return freeze(out)


@lru_cache(None)
def normal_data():
    gauge = {int(r['character_id']):int(r['limit']) for r in rows('gauge') if r['source_id']=='base' and r['limit']}
    return MappingProxyType(gauge)


def conflicts():
    for row in rows('db_conflicts'):
        require(len(row)==7 and all(row.values()),'provenance')
        yield tuple(row.values())


def diagnostic(source,candidates,evaluate):
    """Isolated fixed-input sensitivity. No conversion to a rankable Fight."""
    require(len(candidates)==2 and candidates[0]!=candidates[1],source,'two candidates')
    return dict(source=source,status='미확인',rankable=False,
                cases=tuple((v,evaluate(v)) for v in candidates))
