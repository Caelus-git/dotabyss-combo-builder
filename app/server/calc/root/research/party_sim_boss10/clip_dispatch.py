"""Shared battle clip compiler and cast/fire/hit/receive execution, initially for 10/11."""
from collections import defaultdict
from dataclasses import dataclass,replace,field
from buff_policy import ADDITIVE,HIGHER
from decimal import Decimal as D
from functools import lru_cache
from math import ceil,hypot,floor
import json,re

from profiles import rows,require,Unsupported,freeze
from action_plan import compile_plan,tables,Cursor
from effect_ir import STACKS,IMPACT,PASSION,registry
from party_sim import Event
from spatial import intersects
from db_contract import normal_delays
import combat
from inputs import number
from follow import Follow


@dataclass(frozen=True)
class Op:
    owner: str
    key: tuple
    kind: str
    offset: D
    condition: tuple
    target: tuple
    value: tuple
    children: tuple = ()


@dataclass
class Completion:
    pending: int = 0
    finished: bool = False
    consumed: tuple = ()


@dataclass
class Cast:
    actor: int
    attempt: int
    special: bool
    critical: bool
    targets: tuple = ()
    hits: tuple = ()
    parent: tuple = ()
    point: tuple = ()
    epoch: int = 0
    mode: int = 0
    lane: str = ''
    snapshot: object = None
    spent: object = None
    dodge: tuple = ()
    roster: tuple = ()         # members of the chain, late_branch
    place: tuple = ()          # (x,z) of the caster, fc_place.py. () = estimated from the nearest enemy
    started: tuple | None = None   # cut_first: the enemies that the action could begin on (fc_place.startable), None = not asked
    stand: tuple = ()          # servants: where the statue of 1300021 stands
    only: tuple | None = None      # flight: the enemies that the box of the projectile meets in this frame (sweep)
    completion: Completion = field(default_factory=Completion)


def slot_for(p,effect):
    slots = [s for s in p.slots if any(n.effect==effect for n in s.links)]
    require(len(slots)==1,p.id,effect,'unresolved level')
    return slots[0]


def nested(p,parameters):
    axis = parameters['_paramType']
    if axis==0:
        return parameters['_default']
    if axis==1:
        return parameters['_characterSkillLevels'][f'_level{p.skill}']
    if axis==2:
        a = parameters['_abilitySkillLevels']
        return a[f'_level{slot_for(p,a["_abilityId"]).level}']
    raise Unsupported(('nested axis',axis))


def read_value(p,r):
    k = r['event_kind']
    if k=='발사':
        if r['link_status']=='null_prefab':
            raise Unsupported('null_prefab')
        require(r['flight_mode'] in ('Speed','Time'),'flight')
        d = json.loads(r['extra'])
        missing = tuple(d['missingTargetOffset'][a] for a in 'xy') if d.get('isMissingTarget') else ()
        projectile = json.loads(r['projectile_raw'])
        count = projectile['_shootNumber']
        require(type(count) is int and count>0,'invalid shoot count')
        return (r['flight_mode'],D(r['delay']),D(r['speed'] if r['flight_mode']=='Speed' else r['landing_time']),
                missing,count,projectile['_offsetX'])
    if k in ('문장분배','피해(스택연동)'):
        d = nested(p,json.loads(r['extra'])['parameters'])
        if k=='문장분배':
            row = sources()[2][r['owner']]
            require(row['crest']=='충격' and row['consume_type']=='1','distribution')
            return d['baseCount'],d['coefficientPermille'],int(row['reference_buff'])
        require(d['holderType']==0,'stack owner')
        return d['basePermille'],d['stepPermille'],d['buffType']
    if k in ('검사','채굴신호'):
        return ()
    axis = int(r['param_type'])
    if axis==0:
        level = 1
    elif axis==1:
        level = p.skill
    elif axis in (2,3):
        s = slot_for(p,int(r['ability_id']))
        level = s.level if axis==2 else s.tier
        require(level>0,'inactive awake')
    else:
        raise Unsupported(('axis',axis))
    label = f'level{level}'
    a = json.loads(r['levels'])[label]
    if k in ('피해','피해(흡수)'):
        require(not any(a[x] for x in ('damageUpType','damageType','hpRatio')) and a['damage']>0,
                'damage schema')
        enhance = ()
        if a['damageEnhance']['enhances']:
            item, = a['damageEnhance']['enhances']
            ref, = [x for x in json.loads(r['extra'])['references']['RefIds'] if x['rid']==item['condition']['rid']]
            # A pattern's threshold is not evidence for an unrelated missing RID.
            require(ref['type']['class']=='SkillEnhanceConditionHasBuffStack','enhance condition')
            enhance = ('unresolved',item['damage'])
        # Damage type 0 selects the attack multiplier, not the fixed damage field.
        return a['damage'],enhance,a.get('healDamageRatio',0)
    if k=='부여':
        require(json.loads(r['extra'])['clipFuncType']==0,'cancel block')
        b,end = a['buffParameter'],a['buffEndSituation']
        code = b['buffType']
        if not code:
            return ()
        ref, = [x for x in json.loads(r['buff_refs']) if x['block']=='buff' and x['level']==label
                and int(x['buffType'])==code and x['parameterReference.rid']==str(b['parameterReference']['rid'])]
        require(ref['ref_status']=='ok' and not int(b['BuffTargetFilter']['m_PathID']),'buff reference')
        d = json.loads(ref['ref_data'])
        if code in STACKS:
            return code,(1 if code==1000001 else d.get('grantStackCount',d.get('stack'))),D(0),0
        require(end['situation'] in (0,7) and d.get('valueType',0) in (0,2),'buff lifetime')
        if code==1:
            return code,d['rate'],D(end['value'])/1000,d['statusSourceType']
        value = d['value']
        return code,value,D(end['value'])/1000,d.get('limit',0)
    if k=='충전(게이지)':
        return (a['chargeValue'],)
    if k=='상태이상':
        require(a['parameterLotteryType']==0,'status lottery')
        return a['abnormalConditionType'],a['applyProbabilityPermille'],D(str(a['duration']))
    if k=='회복':
        return a['healType'],a['statusSourceType'],a['heal'],a['maxHeal'],a['fixedValue']
    raise Unsupported(('operation',k))


@lru_cache(None)
def sources():
    contexts = {v for a in tables()[0].values() for k,v in a.items() if k in ('anim0','anim4','anim18','special')}
    clips,targets = defaultdict(list),{}
    normal = {r['owner']:(r['action_id'],r['clip_id']) for r in rows('normal_effect')}
    for r in rows('clip'):
        if r['action_id'] in contexts:
            if '/anim' in r['action_id']:
                require(normal.get(r['owner'])==(r['action_id'],r['clip_id']),'normal link',r['owner'])
            clips[r['action_id']].append(r)
    for r in rows('target'):
        if r['action_id'] in contexts and r['block_active']=='1':
            require(r['owner'] not in targets,'duplicate active block')
            targets[r['owner']] = r
    dist = {r['source_id']:r for r in rows('crest') if r['path']=='distribution'}
    return freeze((clips,targets,dist))


def target(a):
    require(a['phase'] in ('hit','fire','receive') and a['probability_unit']=='%','target phase')
    if a['count_by_level']:
        require(set(json.loads(a['count_by_level']))=={int(a['effective_count'])},'variable search count')
        a = dict(a,count=a['effective_count'])
    require(a['require_damage']=='0' and a['received_damage']=='0' and
            a['execute_count_type'] in ('0','2'),'receive constraint')
    return tuple(int(a[k]) for k in ('clip_target','side','count','party_position','self_ok','assist_ok',
                                     'element_mask','weapon_mask','probability','option')) + (
            a['order_name'],tuple(json.loads(a['option_data'] or '{}').get('buffs',())))


@lru_cache(None)
def awake_groups():
    groups = defaultdict(set)
    for (group,_,_),links in registry().items():
        for link in links:
            groups[link.effect].add(group)
    return freeze(groups)


@lru_cache(None)
def sequence(p,context):
    raw,targets,_ = sources()
    require(context in (compile_plan(p).context,compile_plan(p).special) and context in raw,'context',context)
    children,roots,issues = defaultdict(list),[],[]
    awake = {n.effect:s.tier for s in p.slots for n in s.links}
    for r in raw[context]:
        o,k = r['owner'],r['event_kind']
        if r['muted']=='1' or r['window_status']!='in' or k in ('넉백','상태변경'):
            continue
        if r['branch']=='Awake' and not awake.get(int(r['ability_id'])):
            slots = [s for s in p.slots if s.group in awake_groups()[int(r['ability_id'])]]
            if len(slots)==1 and (not slots[0].tier or not slots[0].level):
                issues.append((o,'inactive','Awake 0 or locked'))
            else:
                issues.append((o,'unsupported','missing Awake link'))
            continue
        try:
            require(r['context_mask']=='candidate','inactive context')
            require(r['binding'] in ('root','exposed','runtime_child','unbound_child_fallback')
                    or r['binding'].startswith('secondary('),'binding')
            cond = ()
            if r['active_branch']:
                m = re.fullmatch(r'(met|not_met):HasBuffStack\(buff (\d+) x(\d+)\)@',r['active_branch'])
                require(m,'unknown branch')
                cond = (int(m[2]),int(m[3]),m[1]=='met')
            elif r['branch']=='Critical':
                cond = ('crit',)
            else:
                require(r['ancestor_muted']=='0' and r['branch'] in ('(공통)','ActionSkill','Awake'),'ancestor')
            value = read_value(p,r)
            if k=='피해' and value[1]:
                issues.append((o,'unsupported','enhancement condition RID empty, base only'))
            if k=='부여' and not value:
                continue
            t = target(targets[o]) if k!='채굴신호' else ()
            key = tuple(r[f] for f in ('action_id','track_path','clip_id','occurrence'))
            secondary = r['layer']=='secondary'
            op = Op(o,key,k,D(r['local_start' if secondary else 'root_start']),cond,t,value)
            if secondary:
                parents = json.loads(r['parent_candidates'])
                require(parents,'parent')
                for parent in parents:
                    children[parent['owner']].append(op)
            else:
                roots.append(op)
        except (KeyError,ValueError,TypeError) as e:
            issues.append((o,'unsupported',str(e)))
    def order(op):
        return op.offset,0 if op.kind=='검사' else 1
    ops = []
    for op in sorted(roots,key=order):
        if op.kind=='발사':
            kids = tuple(sorted(children.pop(op.owner,()),key=order))
            if not kids:
                issues.append((op.owner,'unsupported','fire without child'))
                continue
            op = Op(op.owner,op.key,op.kind,op.offset,op.condition,op.target,op.value,kids)
        ops.append(op)
    for owner in children:
        issues.append((owner,'unsupported','orphan children'))
    return tuple(ops),tuple(issues)


@lru_cache(None)
def boxes():
    return freeze({r['owner']:(None,None,None,None,int(r['mode']),float(r['x']),
                               float(r['width']),float(r['depth']),int(r['anchor']))
                   for r in rows('db_boxes')})


@lru_cache(None)
def flying_clips():
    """(still, moving) by the state machine of the projectile (track_path of the clips below a fire clip).
    still: fire clips whose projectile has no throw state; only that one reads the speed (ProjectileActionThrow): the timeline starts at once
    at the target. moving: the clips that lie on a throw timeline, so their box flies with the projectile."""
    still,moving = set(),set()
    for r in rows('clip'):
        if 'throwPrefab' in r['track_path']:
            if any(f'_fsm:{name}' in r['track_path'] for name in ('ProjectileFollowTargetTimelineFSM','ProjectileEndPosFSM')):
                still.update(p['owner'] for p in json.loads(r['parent_candidates'] or '[]'))
            elif '_throwTimeline:' in r['track_path']:
                moving.add(r['owner'])
    return frozenset(still),frozenset(moving)


@lru_cache(None)
def execute_count(owner):
    """executeCountType: 0 = one frame per play, 1 = every frame, 2 = every frame, but each body once. SkillEffectHitTarget 1061 to 1574."""
    kinds = {r['execute_count_type'] for r in rows('target') if r['owner']==owner}
    require(len(kinds)==1 and kinds<={'0','2'},owner,'execute count')
    return int(kinds.pop())


def distribute(ids,counts,amount):
    out = dict.fromkeys(ids,0)
    for _ in range(max(0,min(amount,2**31-1))):
        ready = [i for i in ids if counts[i]+out[i]<20]
        if not ready:
            break
        out[min(ready,key=lambda i:counts[i]+out[i])] += 1
    return out


class Dispatch(Follow):
    def init_actions(self,profiles):
        self.plans = {p.id:compile_plan(p) for p in profiles}
        self.cursor = {i:Cursor(a,self.channels) for i,a in self.plans.items()}
        self.counters['patterns'] = sum(bool(a.source) for a in self.plans.values())
        self.sequences,self.timed,self.epochs = {},{},defaultdict(int)
        self.latest_action = {}
        self._timed_by_jc = defaultdict(dict)
        self.busy = defaultdict(int)
        self.immune = {}                              # member -> end of the invincible motion
        self.normal_due = {}
        self.init_follow()
        self.positions = {i:(j*.5,j%3-1) for j,i in enumerate(self.p.ids)}
        for p in profiles:
            plan = self.plans[p.id]
            for context in (plan.context,plan.special):
                if context:
                    ops,issues = sequence(p,context)
                    self.sequences[context] = ops
                    self.counters['compiled'] += sum(1+len(op.children) for op in ops)
                    self.issues.extend((p.id,*issue) for issue in issues if issue[1]!='inactive')
            if not plan.interval:
                self.issues.append((p.id,plan.context,'unsupported','individual interval missing'))

    def present(self,i):
        if i not in self.channels.present:
            return False
        return not self.windows or not any(j==i and a<=self.now<b for j,a,b in self.windows)

    def emit_db(self,kind,i,**data):
        self.out.events.append(Event(self.now,kind,i,data))
        self.counters['event.'+kind] += 1


    def stack(self,i,k,v,source,event,origin=None,effect=None):
        before = self.channels.stacks[i,k]
        if self.channels.change(i,k,v):
            delta = self.channels.stacks[i,k]-before
            if k in STACKS[:2]:
                self.m[i].held = self.channels.stacks[i,k]
                self.counters['crest.granted' if v>0 else 'crest.spent'] += abs(delta)
            self.audit('stack',source,event,i,delta)
            if delta or k==PASSION and v>0:
                self.emit_db('stack',i,code=k,value=delta,requested=v,source=source)

            if v>0 and (delta or k==PASSION):
                self.received(i,k,origin if origin is not None else i,(source,event,i,k),effect,v)

    def begin_actions(self):
        # ActionNormal and SpecialSkill create their interval timer with the unit, so it runs from scene entry.
        left = lambda v: max(D(0),v+self.timer_origin)
        if self.pattern and 'far_adds' in self.s.aim_rules:
            self.at(self.now,.55,self.mark_edge)
        for i,a in self.plans.items():
            self.cursor[i].choose()
            if a.interval:
                self.schedule_field(i,left(a.interval))
            if i in self.p.assist and a.special_interval and a.special and self.s.assist_skills:
                self.at(left(a.special_interval),2,self.start_normal,i,True)

    def presence_changed(self,i,present):
        if present:
            self.cursor[i].choose()
        else:
            self.epochs[i] += 1
            self.busy[i] = self.now
            self.leave(i)
            self.wake_followers()

    def cast_targets(self,i):
        if self.plans[i].context.endswith('/anim4'):
            allies = (j for j in self.p.front+self.p.back if self.present(j) and self.channels.hp[j]<1000)
            return tuple(sorted(allies,key=self.channels.hp.get)[:1])
        if i in self.p.assist:
            return ()
        if self.pattern:
            return self.ranked(self.reachable(self.candidates(),i,48 if self.cursor[i].peek()=='S' else 0),'HighestHate',i,None,None)[:1]
        return self.live[:1]

    def schedule_field(self,i,t):
        self.normal_due[i] = t
        self.at(t,3,self.field_due,i,t)

    def field_due(self,i,t):
        if self.normal_due.get(i)==t:
            del self.normal_due[i]
            self.start_normal(i,False)

    def start_normal(self,i,assist):
        a,c = self.plans[i],self.cursor[i]
        if self.now<self.busy[i]:
            self.at(self.busy[i],2 if assist else 3,self.start_normal,i,assist)
            return
        if not assist and a.context.endswith('/anim18') and not self.s.db_ore:
            # SupporterStateBase.IsActionNormalAvailable: no mining without an attackable MineEnemy.
            return
        attempt = self.ordinal('attempt',i,assist)
        path = 'assist_special' if assist else 'normal'
        targets = self.cast_targets(i)
        if targets and self.pattern and 'hate_first' in self.s.aim_rules and targets[0] not in self.m and self.present(i):
            kind = 48 if c.peek()=='S' else 0
            targets = self.most_hated(i,kind)
            seconds = targets and self.leader_away(i,kind,targets[0])
            if seconds:
                self.at(self.now+D(str(round(seconds,3))),3,self.start_normal,i,assist)
                return
        if not assist:
            self.heal_waiters.discard(i)
            if targets and i in self.healers and self.present(i):
                t = self.follow_gate(i)
                if t>self.now:
                    self.schedule_field(i,t)
                    return
        if not self.present(i) or not targets and i not in self.p.assist:
            self.counters['cancelled'] += 1
            if not assist and self.present(i) and a.context.endswith('/anim4'):
                self.heal_waiters.add(i)
                self.schedule_field(i,self.now+a.wait)
            else:
                self.at(self.now+a.wait,3,self.start_normal,i,assist)
            return
        choice = c.take(self.spend) if i not in self.p.assist or assist else 'N'
        is_s = choice=='S'
        context = a.special if is_s else a.context
        if not choice or not context or assist and not is_s:
            self.counters['cancelled'] += 1
            self.at(self.now+(a.special_interval if assist else a.interval),3,self.start_normal,i,assist)
            return
        self.latest_action[i] = 11 if is_s else 10
        execution = self.ordinal('emit',i,path)
        if not assist:
            self.m[i].normal += 1
        self.audit('normal' if not assist else 'assist_special',context,attempt,i,execution)
        self.emit_db(path,i,attempt=attempt,draw_index=execution,context=context,enhanced=is_s)
        if i in self.gauge:
            self.charge(i,1,context,attempt)
        stats = self.channels.stats(i)
        critical = (not assist and i not in self.p.assist and self.s.procs and
                    self.streams.crit(i,'normal',attempt,execution,stats['crit']+self.gear[i][1]))
        token = (i,path,attempt)
        self.notify_db('NormalAttackCount',i,token,value=2 if is_s else 1)
        if critical:
            self.notify_db('Critical',i,token)
            c.notify(2)
        cast = Cast(i,attempt,is_s,critical,targets=self.stamp(targets),epoch=self.epochs[i],started=self.startable(i,48 if is_s else 0,targets))
        for op in self.sequences[context]:
            self.at(self.now+op.offset,4,self.dispatch_clip,cast,op)
        end = self.now+(a.special_duration if is_s else a.duration)
        if self.pattern and not assist:
            self.doing[i] = 48 if is_s else 0,end        # the actions of an assist never become the current one
        self.cast_guard(i,'special' if is_s else 'normal',end)
        self.busy[i] = end+a.wait
        self.at(end,5,self.finish_normal,cast,assist)

    # ---- Scenario.cast_safe
    def cast_guard(self,i,part,until):
        if part in self.s.cast_safe:
            self.immune[i] = max(self.immune.get(i,0),until)

    def safe(self,i,part='skill'):
        return part in self.s.cast_safe and self.immune.get(i,0)>self.now

    def finish_normal(self,cast,assist):
        self.finish_critical(cast)
        i = cast.actor
        if self.epochs[i]!=cast.epoch:
            self.counters['cancelled'] += 1
            self.at(self.now,3,self.start_normal,i,assist)
            return
        a,c = self.plans[i],self.cursor[i]
        extra = not assist and c.combo(self.streams,cast.attempt,self.s.procs)
        if extra:
            self.notify_db('AttackContinuous',i,('combo',i,cast.attempt))
        c.finish(11 if cast.special else 10)
        self.follow_from[i] = self.now
        b = self.channels.values[i]
        raw = a.special_interval if assist else a.interval
        wait,delay = normal_delays(raw,a.wait,b,extra)
        # A queued ready check may still be waiting for the unscaled motion lock.
        old = self.busy[i]
        self.busy[i] = max(self.now+wait,self.tail.get(i,0),self.action_until.get(i,0))
        if self.busy[i]<old and getattr(self,'auto',False) and i in self.gauge:
            self.check_ready(i)
        if assist:
            self.at(self.now+delay,2,self.start_normal,i,True)
        else:
            self.schedule_field(i,self.now+delay)

    def charge(self,j,base,source,event):
        if j not in self.gauge:
            return
        efficiency = self.channels.stats(j)['efficiency']
        if base is self.time_gain:
            value = self.time_charges.get(efficiency)
            if value is None:
                value = self.time_charges[efficiency] = base*max(0,1000+efficiency)/1000
        else:
            value = D(base)*max(0,1000+efficiency)/1000
        if self.channels.bond:
            value = value*(1000+self.channels.bond[j][2])/1000
        self.m[j].gauge += value
        self.audit('charge',source,event,j,value)
        self.emit_db('charge',j,source=source,base=base,value=value)
        if getattr(self,'auto',False):
            self.check_ready(j)

    def logical(self,j):
        return j if j in self.m else self.enemy_key(j)

    def retain(self,targets):
        return tuple(j for j,identity in targets if
                     (j in self.m and self.present(j) and identity==(j,self.epochs[j])) or
                     (j in self.live and self.enemy_key(j)==identity))

    def stamp(self,ids):
        return tuple((j,(j,self.epochs[j]) if j in self.m else self.enemy_key(j)) for j in ids)

    def choose_targets(self,x,op,event):
        mode,side,count,row,self_ok,assist,element,weapon,q,option,order,filter_codes = op.target
        if mode in (1,3):
            # HitTargets/SkillTargets retain their upstream search. A residual
            # Self or element on the receiver is not a new search.
            return self.retain(x.hits if mode==1 else x.targets)
        if mode==4:
            return ()
        if mode==2:
            ids = self.retain(x.hits)
            if self.pattern and side!=3:                  # a new search among the ones that were hit
                ids = self.struck_by(ids,x.actor,op.owner)
        elif side==3:
            return (x.actor,)
        elif side==1:
            # DisasterTargetRestriction is asked only where an action looks for its target, not by a hit check.
            if self.pattern and op.kind=='cast':
                # A search of its own looks through the list of the whole battle: no 10 m, new minions as at a hit.
                ids = self.reachable(self.hittable(self.live) if 'search_all' in self.s.aim_rules else self.candidates(),x.actor,x.mode,True)
            else:
                ids = self.struck_by(self.in_reach_of_hits(),x.actor) if self.pattern else self.live
                if x.only is not None:
                    return tuple(j for j in self.retain(x.only) if j in ids)
        else:
            ids = self.p.ids
            if self.pattern:                              # a new search among our own: the fliers only with _isAerialHit
                ids = self.reachable(ids,x.actor,x.mode,True) if op.kind=='cast' else self.struck_by(ids,x.actor,op.owner)
        if not ids:
            return ()
        # SkillEffectHitTarget.GetHittableCharaList: search, order and count first, and only who is left is tested with the box.
        cut = 'cut_first' in self.s.aim_rules and self.pattern and op.kind=='검사'
        ours = ids[0] in self.m
        if ours:
            c = self.channels
            def allow(j):
                p = c.profiles[j]
                available = not c.hp[j] if op.kind=='부활' else self.present(j)
                return (available and (j!=x.actor or self_ok) and (assist or j not in self.p.assist)
                        and row in (0,p.row,4 if p.row!=3 else 3) and element&(1<<p.element)
                        and weapon&(1<<(p.weapon//10-100)))
            ids = tuple(j for j in ids if allow(j))
            if op.kind=='검사' and side==2 and self.pattern and 'ally_box' in self.s.aim_rules and not cut:
                ids = self.allies_inside(x,boxes().get(op.owner),ids)
            if order=='HighestAttack':
                ids = sorted(ids,key=lambda j:-self.attack_stat(j))
            elif order in ('LowestHpRatio','LowestHp'):
                ids = sorted(ids,key=lambda j:c.hp[j]*(1 if order=='LowestHpRatio' else c.stats(j)['hp']))
            elif order=='LowestSkillChargeRatio':
                ids = sorted((j for j in ids if j in self.gauge),key=lambda j:self.m[j].gauge/self.gauge[j])
        else:
            if option==2:
                ids = tuple(j for j in ids if not any(self.enemies[j].total(k,self.now) for k in filter_codes))
            if not self.pattern and self.s.enemy!='boss1' and op.kind=='검사' and ids:
                hit = boxes().get(op.owner)
                if hit and hit[4]!=2:
                    point = self.point(ids[0])
                    origin = x.point or (point if hit[8] else (point[0]-max(.5,hit[5]),0.))
                    ids = tuple(j for j in ids if intersects(hit,origin,self.point(j),(1,1)))
            if cut and self.asks_hate(x,op):
                # A swing begins only when the most hated one is within reach (ReadyActionCheckBase.CheckHetaCharacter). We let it begin
                # anyway, so who was out of reach then does not take the place of the ones that were not. A shot keeps what it flies at.
                able = self.retain(x.started)+(self.retain(x.targets)[:1] if x.point else ())
                ids = tuple(j for j in ids if j in able) or ids
            if self.pattern and op.kind=='검사' and not cut:
                ids = self.enemies_inside(x,op,ids)
            if self.pattern and order!='Random':   # MostFar, MostNear: the x of the field, also in a projectile (MostBackSideComparer)
                ids = self.ranked(ids,order,x.actor,None,None)
        if order=='Random':
            ids = sorted(ids,key=lambda j:self.streams.priority(x.actor,op.key,event,self.logical(j)))
        ids = tuple(ids[:count or None])
        if cut and ids:
            if not ours:
                ids = self.enemies_inside(x,op,ids,True)
            elif side==2 and 'ally_box' in self.s.aim_rules:
                ids = self.allies_inside(x,boxes().get(op.owner),ids)
        if op.kind=='cast' and side==1 and self.pattern and 'search_all' in self.s.aim_rules:
            ids = self.may_start(x.actor,x.mode,ids,order)
        return ids

    def may_start(self,i,kind,ids,order):
        """ReadyActionCheckBase.CheckTargetSkillParameter after its search: CanSkillTarget drops new minions, IsInsideAttackArea who is out of
        reach (0.8 of the range for a skill, all of it for a chain: cast_place). The most hated one is not measured: the member walks to it anyway."""
        ids = tuple(j for j in ids if not j or not self.is_fresh(j)) if 'newborn' in self.s.aim_rules else ids
        own,window = self.own_place(i),self.window(i,kind) if kind==20 and order!='HighestHate' else None
        if own is None or window is None:
            return ids
        return self.within(ids,own,window)

    def asks_hate(self,x,op):
        """A hit check that takes the most hated of all, in an action that began on the most hated one."""
        mode,side,count = op.target[:3]
        return x.started is not None and mode==0 and side==1 and count and op.target[10]=='HighestHate'

    def aimed_at(self,x,op,ids,cut):
        """The target of the action; if the action could not have begun on it, the one that the hit check has left."""
        aim = self.retain(x.targets)[:1]
        return ids[:1] if cut and aim and self.asks_hate(x,op) and aim[0] not in self.retain(x.started) else aim

    def enemies_inside(self,x,op,ids,cut=False):
        """Those of ids whose body meets the box of the clip. cut: ids are the ones that the search has left."""
        rule = self.space_skills.get((x.actor,x.mode or (48 if x.special else 0)),{})
        first = hit = rule.get('hit')
        centre = x.point
        if 'clip_box' in self.s.aim_rules and op.owner in boxes():
            hit = boxes()[op.owner]
            if first is None or len(first)<9:
                first = hit
            aim = self.aimed_at(x,op,ids,cut) if hit[8] and not centre else ()
            if aim and aim[0] not in self.m:
                centre = self.point(aim[0])       # HitCheck.collisionTarget 1: at the target of the skill
        if hit and len(hit)>=9 and ids:
            if centre:
                origin = centre
            elif x.place:
                origin = self.box_origin(x)
            else:
                # Its place is not known: it stands so that it reaches the enemy that the action is aimed at.
                lead = ([j for j in self.aimed_at(x,op,ids,cut) if j not in self.m] or ids[:1]) if cut else ids
                face = min(self.face(j)[0] for j in lead)
                reach = rule.get('reach',(0,1))[1] or 1
                gap = .8*min(reach*(2 if x.actor in self.p.back else 1),max(.5,first[5]+first[6]*.5))
                origin = face-gap,self.lanes.get(x.actor,0)
            ids = tuple(j for j in ids if intersects(hit,origin,self.point(j),self.bodies[j]))
        return ids

    def allies_inside(self,x,hit,ids):
        """Those of ids whose body (1 x 1 m, as in incoming.py) meets the box. Centre: the ally or enemy it lands on or aims at,
        else the caster. A caster without a place (an assist) reaches everybody as before: its place is not known."""
        if not hit or hit[4]==2:
            return ids
        place = getattr(self,'standing_at',self.own_place)
        if hit[8] or x.point:
            j = x.targets[0][0] if x.targets else None
            origin = place(j) if j in self.m else x.point or None
        else:
            origin = x.place and self.box_origin(x) or place(x.actor)
        if not origin:
            return ids
        return tuple(j for j in ids if (spot:=place(j)) is None or intersects(hit,origin,spot,(1,1)))

    def dispatch_clip(self,x,op):
        i = x.actor
        if not x.parent and (not self.present(i) or self.epochs[i]!=x.epoch):
            self.counters['cancelled'] += 1
            return
        if x.mode:
            if not self.branch(x,op):
                return
        elif op.condition:
            if op.condition==('crit',):
                if not x.critical:
                    return
            else:
                code,n,positive = op.condition
                if (self.channels.stacks[i,code]>=n)!=positive:
                    return
        event = (x.attempt,x.parent,op.owner)
        if x.mode:
            event = (x.mode,x.lane,*event)
        k = op.kind
        self.counters['clip.'+k] += 1
        if k=='채굴신호':
            self.notify_db('OreMining',i,event)
            self.emit_db('mining',i,owner=op.owner)
            return
        if k=='소환':
            self.summon_clip(x,op,event)
            return
        if k=='문장분배':
            self.distribution(x,op,event)
            return
        ids = self.choose_targets(x,op,event)
        if k=='검사':
            x.hits = self.stamp(ids)
            return
        if k=='발사':
            if not ids and op.value[3]:
                self.fire_clip(x,op,event,None)
            for j in ids:
                self.fire_clip(x,op,event,j)
            return
        if x.mode and k=='충전(마나)' and ids:
            self.audit('receive',op.key,event,i,op.value)
            self.counters['receive.'+k] += 1
            self.receive_extra(x,op,event,i)
            return
        if k=='피해(분산)' and ids:
            from skill_plan import split_rate
            rate = split_rate(op.value[0],len(ids))
            self.emit_db('split',i,owner=op.owner,count=len(ids),raw=op.value[0],percent=rate)
            op = replace(op,value=(rate,(),0))
        for j in ids:
            target = self.logical(j)
            if k.startswith('피해') and (j in x.dodge or j in self.m):
                self.counters['dodge' if j in x.dodge else 'invalid.damage'] += 1
                continue
            if k in ('회복','배리어','충전(게이지)') and j not in self.m or k in ('상태이상','DoT') and j in self.m:
                self.counters['invalid.side'] += 1
                continue
            if j not in self.m and (self.enemies[j].flags&1 if k.startswith('피해') else self.enemies[j].closed(k!='상태이상')):
                continue
            if op.target[8]<100 and not self.streams.chance(i,op.owner,op.key,event,'target',target,op.target[8]):
                continue
            self.counters['receive.'+k] += 1
            self.audit('receive',op.key,event,target,op.value)
            if k.startswith('피해'):
                self.deal_clip(x,op,event,j)
            elif k=='부여':
                self.apply_buff(x,op,event,j)
            elif k=='회복':
                self.recover_clip(x,op,event,j)
            elif k=='상태이상':
                state,base,duration = op.value
                result = self.enemies[j].status(state,base,duration,self.now,self.channels.values[i],i,op.key,event)
                self.emit_db('status',i,target=target,owner=op.owner,result=result)
                if state==1 and result=='applied':
                    self.scorch(j,i,(op.owner,event))
            elif k=='충전(게이지)' and j in self.gauge:
                self.charge(j,self.gauge[j]*op.value[0]//1000,op.owner,event)
            elif x.mode:
                self.receive_extra(x,op,event,j)

    def fire_clip(self,x,op,event,j):
        i = x.actor
        mode,delay,amount,missing,count,spacing = op.value
        if j is None:
            start = (self.face(0)[0]-(3 if i in self.p.back else 1),self.lanes.get(i,0)) if self.pattern else (0,0)
            point = start[0]+missing[0],start[1]+missing[1]
        elif j in self.m:
            point = self.positions[j]
            start = self.positions[i]
        elif self.pattern:
            point = self.point(j)
            start = self.face(j)[0]-(3 if i in self.p.back else 1),self.lanes.get(i,0)
        else:
            point,start = self.point(j),(0,0)
        stamp = () if j is None else self.stamp((j,))
        dest = ('offset',missing) if j is None else self.logical(j)
        # SkillEffectFire.Execute: one projectile per iteration and a separate hit list.
        end_x = point[0]
        if x.mode and 'late_branch' in self.s.aim_rules:
            x = self.decide_late(x,op)
        for shot in range(count):
            end_x += (shot-(count-1)/2)*spacing
            impact = (end_x,point[1])
            travel = amount if mode=='Time' else D(str(hypot(end_x-start[0],point[1]-start[1])))/amount
            swept = ()
            if 'flight' in self.s.aim_rules:
                still,moving = flying_clips()
                if op.owner in still:
                    travel = D(0)
                elif self.pattern and mode=='Speed':
                    swept,meets = self.sweep(x,[c for c in op.children if c.owner in moving],None if j is None else impact,missing,float(amount))
            token = dest if count==1 else (dest,shot)
            flight = replace(x,targets=stamp,hits=stamp,parent=(*x.parent,op.owner,token),point=impact)
            landing = self.now+delay+travel
            self.audit('fire',op.key,event,token,landing)
            self.emit_db('fire',i,owner=op.owner,target=dest,landing=landing,shot=shot)
            for k,place,ids in meets if swept else ():
                part = replace(flight,parent=(*x.parent,op.owner,(token,k)),point=place,only=self.stamp(ids))
                for child in swept:
                    x.completion.pending += 1
                    self.queue_clip(delay+D(k)/60,self.receive_projectile,part,child)
            for child in op.children:
                if child in swept:
                    continue
                x.completion.pending += 1
                self.queue_clip(delay+travel+child.offset,self.receive_projectile,flight,child)

    def sweep(self,x,clips,dest,missing,speed):
        """The clips of a throw timeline whose check takes everybody, and [(frame, place, enemies)]: whom the box meets first in which frame on
        the way from the member to dest (None: missing metres ahead). The count type of the damage says whether the first contact is the only
        one (0) or each body is struck once (2). Enemies stand still meanwhile (at most 0.3 s). Nothing for a shot at one target."""
        check = next((c for c in clips if c.kind=='검사'),None)
        damage = next((c for c in clips if c.kind.startswith('피해')),None)
        start = x.place or self.own_place(x.actor)
        if not check or not damage or check.target[:3]!=(0,1,0) or not start:
            return (),()
        dest = dest or (start[0]+missing[0],start[1]+missing[1])
        ids = self.struck_by(self.in_reach_of_hits(),x.actor,check.owner)
        length = hypot(dest[0]-start[0],dest[1]-start[1])
        seen,meets = set(),[]
        for k in range(ceil(float(check.offset)*60-1e-6),ceil(length/speed*60-1e-6)+1):
            part = min(1.,k*speed/60/length) if length else 1.
            place = start[0]+(dest[0]-start[0])*part,start[1]+(dest[1]-start[1])*part
            new = tuple(n for n in ids if n not in seen and intersects(boxes()[check.owner],place,self.point(n),self.bodies[n]))
            if new:
                meets.append((k,place,new))
                seen.update(new)
                if not execute_count(damage.owner):
                    break
        return tuple(clips),meets

    def receive_projectile(self,x,op):
        # A world-space hit check searches at the saved impact point. For
        # HitTargets/SkillTargets retain() still fences each old generation.
        if x.point and op.target and op.target[0]==0 or not x.targets or self.retain(x.targets) or (
                x.point and op.target and op.target[0]==1 and self.retain(x.hits)):
            self.dispatch_clip(x,op)
        x.completion.pending -= 1
        if x.completion.finished:
            self.finish_critical(x)

    def finish_critical(self,x):
        state = x.completion
        state.finished = True
        if not state.pending:
            for key in state.consumed:
                if key in self.once:
                    self.clear_clip(key,self.timed[key][1])

    def attack_stat(self,i):
        return self.channels.stats(i)['atk']

    def deal_clip(self,x,op,event,j):
        i = x.actor
        e = self.enemies[j]
        if e.flags&1:
            return
        if op.kind=='피해(스택연동)':
            base,step,k = op.value
            rate = (base+step*self.channels.stacks[i,k])/1000
            if x.mode:
                self.diagnostics.append((op.owner,'미확인',x.snapshot[k],self.channels.stacks[i,k],
                                         (base+step*x.snapshot[k])/1000,rate))
            drain = 0
        else:
            raw,enhance,drain = op.value
            if x.mode and enhance:
                for mask,boosted in enhance:
                    if any(mask&(1<<k) and e.active(k,self.now) for k in range(1,7)):
                        raw += boosted  # DamageSkillLevelParameter.EnhanceValue accumulates.
            rate = raw/100
        b = self.channels.values[i]
        bonus = self.outgoing(i,b,e)-b[42]
        if e.until:
            bonus += sum(b[3018+2*k] for k in range(1,7) if e.active(k,self.now))
        bonus -= b[43]+e.total(52,self.now)
        if x.mode in (20,30):
            bonus += b[140]-b[141]+e.total(55,self.now)-e.total(56,self.now)
        elif not x.mode:
            bonus += e.total(53,self.now)-e.total(54,self.now)
        if e.debuffed(self.now):
            bonus += b[3101]
        st = self.foe_state(e)
        crit = self.channels.stats(i)['crit_damage']/1000 if x.critical else 1
        roll = .95+.1*self.streams.priority(i,op.key,event,e.key,'damage') if self.s.damage_roll else 1
        weak,resist = self.matchup(i,j)
        value = combat.damage(self.attack_stat(i),st.raw_defense,rate,crit,content=roll,
                              weak=weak,weak_bonus=(b[202]-b[203])/1000 if weak else 0,resist=resist,
                              bucket=max(0,1+bonus/1000+float(st.void)-(0 if j else self.reduction)))
        self.audit('hit',op.key,event,e.key,value)
        self.emit_db('hit',i,owner=op.owner,target=e.key,rate=rate,value=value)
        if drain:
            points = value*drain//1000
            self.heal_points[i] += points
            tag = ('drain',i,op.key,event)
            if tag not in self.heal_seen:
                self.heal_seen.add(tag)
                self.heal_coeff[i] += rate*drain/1000
            self.heal_clip(i,i,points,op,event)
        self.credit_clip(j,value,i,event)
        # GiveDamageWithTarget accepts a delivered, non-negative hit. Blocked
        # targets returned before calculation. Append/DoT never enter this path.
        if value or self.has_chase:
            self.notify_db('GiveDamage',i,(event,e.key),value=value,critical=x.critical)
        if x.critical and self.once and not x.completion.consumed:
            x.completion.consumed = tuple(key for key in self.once if key[0]==i)

    def heal_clip(self,i,j,value,op,event=(),ability=False):
        c = self.channels
        old = c.hp[j]
        c.hp[j] = min(D(1000),old+D(value)*1000/c.stats(j)['hp'])
        if c.hp[j]!=old:
            c.refresh()
        if self.opt.heal_event_on_full or c.hp[j]>old:
            self.heal_counts[i][j] += 1
        self.emit_db('heal',i,owner=op.owner,target=j,value=value,effective=c.hp[j]-old)
        if not ability:
            self.notify_db('GiveRecovery',i,event,j,value)
        self.notify_db('ReceiveRecovery',j,(i,event,j),j,value)

    def recover_clip(self,x,op,event,j,ability=False):
        kind,source,rate,cap,fixed = op.value
        i = x.actor
        c = self.channels
        if kind==1:
            a,b = c.stats(i)['hp'],c.stats(j)['hp']
            value = (a,b,max(a,b))[source]*rate/100
            if cap:
                value = min(cap,value)
        elif kind==2:
            value = fixed
        else:
            b = c.values[i]
            p = c.profiles[i]
            up = b[110]-b[111]
            if self.s.heal_atk:                       # BuffTypeStrategies.MatchesQueryAdditional: 10 and 14 count as 110 too, 11 as 111
                up += b[10]+b[14]-b[11]+c.crest(i,IMPACT)
            power = max(1,(c.party[i]['atk']+b[12]-b[13])*(1000+up)//1000)
            crit = c.stats(i)['crit_damage']/1000 if x.critical else 1
            elemental = 1.1 if p.element and p.element==c.profiles[j].element else 1
            u = self.streams.priority(i,op.key,event,j,'heal')
            value = power*(rate/100)*.4000000059604645*crit*elemental*(.95+.1*u)
        # B05 reference before crit, element, variation and overheal.
        self.heal_points[i] += floor(value if kind else power*rate/100*.4)
        tag = (i,op.key,event)
        if tag not in self.heal_seen:
            self.heal_seen.add(tag)
            self.heal_coeff[i] += rate/100
        self.heal_clip(i,j,floor(value),op,event,ability)

    def apply_buff(self,x,op,event,j,effect=None):
        code,v,duration,limit = op.value
        if code==602 and 'taunt' not in self.s.foe_rules:
            return
        if j not in self.m:
            from status_effects import STRATEGY
            if code not in STRATEGY or not duration:
                self.issues.append((x.actor,op.owner,'미확인',f'enemy strategy {code}'))
                return
            if code==1064 and 'loss' in self.s.foe_rules:
                v += self.channels.values[x.actor][1065]
            result = self.enemies[j].debuff(code,v,duration,self.now,x.actor,op.key,event)
            self.emit_db('debuff',x.actor,target=self.logical(j),owner=op.owner,result=result)
        elif code in STACKS:
            if code==1000001 and self.channels.stacks[j,code]:
                return
            self.stack(j,code,v,op.owner,event,x.actor,effect)
        else:
            if code==1:
                hp = self.channels.stats(x.actor)['hp'],self.channels.stats(j)['hp']
                v = (hp[0],hp[1],max(hp))[limit]*v//1000
                op = replace(op,value=(code,v,duration,0))
            self.store_buff(x,op,j)
            self.received(j,code,x.actor,(op.owner,event,j,code),effect,1)

    def store_buff(self,x,op,j):
        code,v,duration,limit = op.value
        key = (j,code,x.actor,op.owner)
        if limit:
            key = (*key[:3],('cap',op.owner,limit))
            # BuffRate stores raw values. Another active source can raise the
            # group limit later, so retain the excess until revalue().
            v += self.timed.get(key,(0,0))[0]
        elif (code in ADDITIVE or code in HIGHER) and op.key!=(130005702,'dodge',0):
            key = (*key[:3],('grant',op.owner,self.ordinal('grant',j,code)))
        if op.kind=='일회부여':
            self.once.add(key)
        end = self.now+duration
        self.put_timed(key,(v,end))
        self.emit_db('buff',x.actor,target=j,owner=op.owner,code=code,value=v,end=end)
        if duration:
            self.at(end,0,self.clear_clip,key,end)

    def put_timed(self,key,entry):
        self.timed[key] = entry
        self._timed_by_jc[key[:2]][key] = entry
        self.revalue(*key[:2])

    def revalue(self,j,code):
        regular = accumulated = capped = limit = 0
        bucket = self._timed_by_jc.get((j,code))
        if not bucket:
            self.channels.set_temp(j,code,0)
            return
        for (_,_,_,src),(v,_) in bucket.items():
            if isinstance(src,tuple) and src[0]=='cap':
                capped += v
                limit = max(limit,src[2])
            elif code in ADDITIVE:
                accumulated += v
            else:
                regular = max(regular,v)
        # BuffController: clamp only the accumulating group's sum to GetMaxLimit.
        self.channels.set_temp(j,code,regular+accumulated+min(capped,limit))

    def clear_clip(self,key,end):
        if key in self.timed and self.timed[key][1]==end:
            self.once.discard(key)
            del self.timed[key]
            del self._timed_by_jc[key[:2]][key]
            self.revalue(*key[:2])

    def distribution(self,x,op,event):
        i = x.actor
        base,mult,code = op.value
        c = self.channels
        n = c.stacks[i,code]
        amount = base+max(0,n)*mult//1000
        ids = [j for j in self.p.front+self.p.back if self.present(j)
               and op.target[6]&(1<<c.profiles[j].element)]
        assigned = distribute(ids,{j:c.stacks[j,IMPACT] for j in ids},amount)
        for j,count in assigned.items():
            if count:
                self.stack(j,IMPACT,count,op.owner,event,i)
        if n:
            self.audit('stack',op.key,event,i,-n)
            c.stacks[i,code] = 0
            c.refresh()
        self.emit_db('distribution',i,owner=op.owner,amount=amount,targets=assigned)
