"""One runtime subscription per selected ability link. No description lookups."""
import json
from collections import defaultdict, Counter
from decimal import Decimal as D
from functools import lru_cache

from profiles import rows, require, freeze, digest
from effect_ir import target, scalar, STACKS, PASSION
from buff_policy import DEBUFFS,UNIQUE
from clip_dispatch import Cast, Op
from observed_rewards import reward

STATIC = {'Passive','BuiltIn','GameStart','StartBattle'}
# Only topics requiring owner == emitter can bypass the party-wide scan.
OWNER_TOPICS = frozenset(('GiveDamage','NormalAttackCount','ReceiveBuff','ReceiveBuffFromOtherAlly',
    'SpendBuff','Critical','GiveRecovery','ReceiveRecovery','ReceiveDamage','BelowHp','DestroyEnemy',
    'AttackContinuous','OreMining','Duration','Revived','ServantSummonExist','ReceiveBuffExceptAbility'))
RECEIVE = ('ReceiveBuff','ReceiveBuffAlly','ReceiveBuffOtherAlly',
           'ReceiveBuffFromOtherAlly','ReceiveBuffExceptAbility')


def handles(n):
    return (n.status=='pending_stage' and n.kind!='ActionPattern' and
            len(n.trigger)==1 and n.trigger[0] not in STATIC)


@lru_cache(None)
def payloads():
    out = defaultdict(dict)
    for r in rows('ability_effect'):
        key = tuple(int(r[c]) for c in ('group_id','awakening','link_id','level'))
        a = out[key]
        if r['kind']=='Situation':
            a['gate'] = (r['trigger_payload'],r['managed_refs'],r['cooldown'])
        elif r['kind']=='Effect':
            a['effect'] = (r['level_payload'],r['buff_refs'])
        elif r['kind']=='Target':
            a['target'] = r['target_payload'],r['sub_class']
    return freeze(out)


def destination(raw,name):
    if name.endswith('_Self'):
        return ('self',),0
    if name.endswith('_SucceedRecover'):
        return ('recipient',),0
    if name.endswith('_FriendForceChainAssignedOnly'):
        return ('assigned',),0
    d = json.loads(raw)
    a, = d.values()
    search = a['_searchType']
    require(search in (0,1,2,11),'search',search)
    count = {0:0,1:a['_randomNum'],2:a['_nearestNum'],11:a['_currentHpLeastNum']}[search]
    if name.endswith('_OpponentAll'):
        require(not a['_excludeUnit'] and
                all(v==-1 for k,v in a.items() if k.endswith('Flag')),'enemy filters')
        return ('enemy',tuple(a['_buffs'])),count
    a['_searchType'] = 0
    return target(dict(target_payload=json.dumps(d),sub_class=name)),count


@lru_cache(None)
def subscription(n):
    a = payloads()[n.key]
    raw,refs,cd = a['gate']
    g, = json.loads(raw).values()
    require(not cd and len(n.probability)==1,'gate',n.key)
    ref = {x['rid']:x for x in json.loads(refs) if x['status']=='ok'}
    limit = g['_executeCountLimit']['_executeCountLimit']['rid']
    g['limit'] = None
    if limit!='-2':
        x = ref[limit]
        require(x['ref_class'] in ('ExecuteCountLimitQuestParameter','ExecuteCountLimitBattleParameter')
                and not x['data']['_valueType'],'limit')
        g['limit'] = x['data']['_countLimit']['_count']
    costs = []
    for item in g['_situationCost']['_situationCosts']:
        if item['rid']=='-2':
            continue
        x = ref[item['rid']]
        require(x['ref_class']=='SituationCostParameterBuffStack','cost')
        costs.append((x['data']['_buffType'],x['data']['_stack']))
    g['costs'] = costs
    g['every'] = max(1,g.get('_count',1))
    if g.get('_hasCount'):
        levels = g['_levels']
        axis = levels['_levelType']
        require(axis in (0,1),'counter axis')
        table = levels['_abilityAwakeLevelParameters' if axis else '_abilityLevelParameters']
        g['every'] = table['_level'+str(n.key[1 if axis else 3])]['_count']
        require(g['every']>0,'count')
    dst,g['random'] = destination(*a['target'])
    g['search'] = next(iter(json.loads(a['target'][0]).values())).get('_searchType',0)
    data,buffs = a['effect']
    p = json.loads(data)
    outputs = []
    if n.kind=='SkillCharge':
        outputs.append(('charge',p['_chargeValue'],0,0))
    elif n.kind in ('RecoverHp','Revive'):
        outputs.append((n.kind,freeze(p),0,0))
    else:
        require(n.kind=='ParameterBuff','listener type',n.kind)
        for b in json.loads(buffs):
            k = int(b['buffType'])
            d = json.loads(b['ref_data']) or {}
            end = json.loads(b['endSituation'])
            require(end['situation'] in (0,7,17),'end',end)
            duration = D(end['value'])/1000 if end['situation']==7 else D(0)
            cap = d.get('limit',0)
            if d.get('linkToGrantAmount'):
                require(d['linkSourceBuffType']==g['_buffType'],'link')
                g['linked'] = k
            if k==1:
                v,cap = d['rate'],d['statusSourceType']
            elif k==170:
                v = 1
            elif d.get('valueType')==2:
                require(cap>0,'cap')
                v = d['value']
            else:
                v = scalar(dict(data=d,ref_class=b['ref_class']),k)
            outputs.append((k,v,duration,cap))
    require(outputs,'empty listener',n.key)
    return freeze(g),dst,tuple(outputs)


from dataclasses import dataclass


@dataclass(frozen=True)
class EnemyStrike:
    """Post accuracy, before defense. Rates and status chance are per mille."""
    time: D
    target: int
    source: str
    attack: int
    rate: int = 1000
    skill: bool = False
    bonus: int = 0
    status: int = 0
    chance: int = 0
    duration: D = D(0)
    avoided: bool = False


class Subscriptions:
    def schedule_strikes(self,rows):
        batch = tuple(rows)
        require(not self.done and not hasattr(self,'strikes'),'duplicate raw inputs')
        for r in batch:
            require(type(r) is EnemyStrike and type(r.target) is int and r.target in self.m
                    and type(r.source) is str and r.source and type(r.skill) is type(r.avoided) is bool
                    and all(type(v) is int for v in (r.attack,r.rate,r.bonus,r.status,r.chance))
                    and min(r.attack,r.rate,r.chance)>=0 and r.status in range(7)
                    and all(type(v) in (D,int) and D(v).is_finite() and v>=0 for v in (r.time,r.duration))
                    and (r.duration>0 if r.status else r.duration==r.chance==0),'raw strike',r)
        from gear_runtime import CONFIRMED_INPUT
        active = set()
        coverage = []
        for i,name,key,status,why in self.out.gear_coverage:
            if why==CONFIRMED_INPUT and any(r.target==i and (r.attack if key[-1]==10014 else r.status)
                                            for r in batch):
                active.add((i,key))
                status,why = 'active','EnemyStrike only / confirmed losses and chip bypass calculation'
            coverage.append((i,name,key,status,why))
        self.out.gear_coverage = tuple(coverage)
        self.issues[:] = [x for x in self.issues if x[-1]!=CONFIRMED_INPUT or x[:2] not in active]
        self.strikes = batch
        self.inbound = {}
        self.raw_slots = {(r.time,r.target) for r in batch}
        self.key = self.out.profile_digest = digest(self.key,batch)
        for r in batch:
            seq = self.ordinal('raw',r.source,r.target)
            self.at(D(r.time),0,self.strike,r,('raw',r.source,r.target,seq))

    def strike(self,r,event):
        import combat
        from status_effects import Landing
        i = r.target
        if not self.present(i) or self.invincible.get(i,0)>self.now:
            return
        if r.avoided:
            self.dodge_success(i,event)
            return
        b = self.channels.values[i]
        k = 55 if r.skill else 53
        mod = max(0,1000+r.bonus+b[51]-b[52]+b[k]-b[k+1])
        roll = .95+.1*self.streams.priority(r.source,'incoming',event,i,'damage') if self.s.damage_roll else 1
        damage = combat.damage(r.attack,self.channels.stats(i)['defence'],r.rate/1000,
                               bucket=mod/1000,content=roll) if r.attack else 0
        self.emit_db('enemy_hit',i,value=damage,modifier=mod,event=event)
        if damage:
            self.incoming(i,damage,event)
        if r.status and self.present(i):
            if i not in self.inbound:
                self.inbound[i] = Landing(('player',i),self.member_ep,self.streams)
            state = self.inbound[i]
            state.mods = self.channels.values[i]  # incoming can replace the entire channel
            result = state.status(r.status,r.chance,D(r.duration),self.now,{},r.source,'enemy',event)
            self.emit_db('enemy_status',i,status=r.status,result=result,event=event)
            if result=='applied':
                self.abnormal(i,r.status,event)
                self.at(self.now+r.duration,0,self.end_status,i,r.status,self.now+r.duration)

    def end_status(self,i,k,end):
        if i in self.inbound and self.inbound[i].until.get(k)==end:
            self.ailments[i].discard(k)

    def schedule_inputs(self,records):
        """Confirmed damage, dodge or abnormal receipts. Never infer attacks from text."""
        require(not self.done and not hasattr(self,'battle_inputs'),'duplicate battle inputs')
        batch = tuple(tuple(row) for row in records)
        for t,kind,i,v in batch:
            require(type(i) is int and i in self.m and type(v) is int and v>0
                    and type(t) in (int,float,D) and D(str(t)).is_finite() and t>=0
                    and kind in ('damage','dodge','abnormal'),'battle input',kind,i)
        self.battle_inputs = batch
        self.key = self.out.profile_digest = digest(self.key,batch)
        for t,kind,i,v in batch:
            seq = self.ordinal('input',i,kind)
            fn = self.abnormal if kind=='abnormal' else self.incoming
            self.at(D(str(t)),0,fn,i,v,('input',i,kind,seq),kind=='dodge')

    def abnormal(self,i,value,event,avoided=False):
        if not avoided and self.present(i):
            self.ailments[i].add(value)
            self.notify_db('AllyReceiveAbnormal',i,event,value=value)

    def register(self,profiles):
        self.listeners = defaultdict(list)
        self.used,self.progress = Counter(),Counter()
        self.active_links = set()
        self.servants,self.invincible = {},{}
        self.planted = {}                    # summoner -> place of the servant, None when it is not known
        self.sites = {}                      # flight: summoner -> place of its cannon
        self.statues = {}                    # servants: 1300021 -> where the statue was put
        self.heal_waiters = set()
        self.ailments = defaultdict(set)
        for p in profiles:
            for slot in p.slots:
                for n in slot.links:
                    if not handles(n):
                        continue
                    try:
                        spec = subscription(n)
                    except (KeyError,ValueError,TypeError) as e:
                        self.issues.append((p.id,n.key,'unsupported',str(e)))
                        continue
                    self.listeners[n.trigger[0]].append((p.id,n,*spec))
                    self.counters['subscriptions'] += 1

    def index_listeners(self):
        # Finalize after both profile and equipment subscriptions. Never swap
        # listener lists during delivery: nested grants may have a different owner.
        self._listeners_by_owner = by_owner = {}
        for topic,items in self.listeners.items():
            if topic in OWNER_TOPICS:
                for item in items:
                    by_owner.setdefault((topic,item[0]),[]).append(item)

    def start_listeners(self):
        if self.s.procs and self.s.front_hits and (not self.member_hits or self.measure):
            self.at(1/D(str(self.s.front_hits)),1,self.front_trial,1)
        if not self.pattern:
            if self.s.kills is not None:
                for num,(t,i) in enumerate(self.s.kills):
                    self.at(D(str(t)),1,self.kill_notice,i,('explicit',num))
            elif self.s.procs and self.s.enemy=='multi3' and not self.dynamic:
                self.at(D(1),1,self.kill_trial,1)
        if not self.timer_origin:
            self.start_timers()
        for i,hp in self.channels.hp.items():
            if self.present(i) and hp<1000:
                self.notify_db('BelowHp',i,('initial',i),value=hp)

    def start_timers(self):
        for i,n,g,_,_ in self.listeners.get('Duration',()):
            self.schedule_duration(i,n.key,g['_milliSec'],1)

    def kill_notice(self,i,event):
        if i is not None:
            self.notify_db('DestroyEnemy',i,event)
        self.notify_db('DeadEnemy',i,event)

    def kill_trial(self,index):
        ids = [j for j in self.p.front+self.p.back if self.present(j)
               and not self.plans[j].context.endswith('/anim4')]
        if ids and self.streams.priority('wave','kill',index,'chance')<self.s.kill_chance:
            killer = min(ids,key=lambda j:self.streams.priority('wave','killer',index,j))
            self.kill_notice(killer,('wave',index))
        self.at(self.now+1,1,self.kill_trial,index+1)

    def front_trial(self,index):
        # CombatTrials.incoming_hit: chip is the scenario's explicit HP-loss model.
        for i in self.p.front:
            if self.pattern and 0 not in self.live:
                break
            if not self.present(i) or self.invincible.get(i,0)>self.now:
                continue
            if any(j==i and D(str(t))==self.now and kind!='abnormal'
                   for t,kind,j,_ in getattr(self,'battle_inputs',())):
                continue
            if (self.now,i) in getattr(self,'raw_slots',()):
                continue
            event = ('front',i,index)
            dodge = self.channels.stats(i)['dodge']-self.channels.values[i][71]
            if self.streams.chance(i,'avoid','front',event,'avoid',i,max(0,dodge-1)):
                self.dodge_success(i,event)
            else:
                chip = D(str(self.opt.chip))
                if chip:
                    self.incoming(i,chip*self.channels.stats(i)['hp'],event)
                else:
                    self.notify_db('ReceiveDamage',i,event,value=1)
        self.at(D(index+1)/D(str(self.s.front_hits)),1,self.front_trial,index+1)

    def schedule_duration(self,i,key,ms,index):
        frame = index*ms*60//1000+1 if ms else index
        self.at(self.timer_origin+D(frame)/60,1,self.duration_due,i,key,ms,index)

    def duration_due(self,i,key,ms,index):
        self.notify_db('Duration',i,(key,index),link=key)
        self.schedule_duration(i,key,ms,index+1)

    def notify_db(self,topic,i,event,recipient=None,value=0,*,origin=None,code=None,
                  effect=None,amount=0,roster=(),link=None,critical=False):
        self.counters['notify.'+topic] += 1
        candidates = (self._listeners_by_owner.get((topic,i),()) if topic in OWNER_TOPICS
                      else self.listeners.get(topic,()))
        if not candidates:
            return
        self.counters['candidate.'+topic] += len(candidates)
        for owner,n,g,dst,outputs in candidates:
            key = owner,n.key
            revive = n.kind=='Revive'
            if key in self.active_links or (link and link!=n.key):
                continue
            if revive:
                if self.channels.hp[owner] or self.present(owner):
                    continue
            elif not self.present(owner):
                continue
            if g['limit'] is not None and self.used[key]>=g['limit']:
                continue
            if topic=='OtherAllyActivateActionSkill':
                if owner==i or not g['_includeActionSkill' if value==20 else '_includeChainSkill']:
                    continue
            elif topic=='ReceiveBuffFromOtherAlly':
                if owner!=i or origin not in self.m or origin==owner or code in STACKS[:2] or code in DEBUFFS or code in UNIQUE:
                    continue
            elif topic in ('ReceiveBuffAlly','ReceiveBuffOtherAlly'):
                if owner==i and not g.get('_includeSelf'):
                    continue
            elif topic=='ActivateForceChainAssignedOnlyOnStart':
                if owner not in roster or sum(self.channels.stacks[j,g['_buffType']] for j in roster)<g['_stackCount']:
                    continue
            elif topic=='AllyReceiveAbnormal':
                if g['_abnormalType'] not in (0,value):
                    continue
            elif topic not in ('DeadEnemy','ActivateForceChain','AllySpendBuff') and i!=owner:
                continue
            if g.get('_excludeSelf') and i==owner or value<g.get('_threshold',0):
                continue
            if topic in RECEIVE:
                if g.get('_buffType',code)!=code or effect in g.get('_excludeAbilityEffectIds',()):
                    continue
                if self.channels.stacks[i,code]<g.get('_stackCount',0):
                    continue
            elif topic in ('AllySpendBuff','SpendBuff') and g.get('_specifyBuffType') and value!=g['_buffType']:
                continue
            if topic=='GiveDamage' and not value and n.kind!='AppendSkill':
                continue
            if topic=='GiveDamage' and g.get('_criticalOnly') and not critical:
                continue
            # AbilityAppendSkill.IsEnable samples the wearer's most recent
            # ExecuteAction, including intervening actions during projectile flight.
            if n.kind=='AppendSkill' and self.latest_action.get(owner) not in (10,11):
                continue
            if topic=='BelowHp' and value>g['_hpThreshold']:
                continue
            if topic=='NormalAttackCount' and not g['_skillTypeFlag']&value:
                continue
            if g['costs'] and any(self.channels.stacks[owner,k]<cost for k,cost in g['costs']):
                continue
            self.progress[key] += 1
            if self.progress[key]%g['every']:
                continue
            p, = n.probability
            cause = i if recipient is None else recipient
            token = (topic,i,event,cause)
            if p<1000 and (not self.s.procs or not self.streams.chance(owner,n.effect,n.key,event,topic,cause,p)):
                continue
            if dst==('recipient',):
                targets = (recipient,)
            elif dst==('assigned',):
                targets = tuple(roster)
            elif dst[0]=='enemy':
                targets = tuple(j for j in self.live if all(self.enemies[j].total(k,self.now) for k in dst[1]))
            elif dst==('self',):
                targets = (owner,)
            else:
                targets = tuple(j for j in self.p.ids if self.present(j) and self.channels.matches(owner,j,dst))
            if g['search']==11:
                targets = tuple(sorted(targets,key=lambda j:self.channels.hp[j]*self.channels.stats(j)['hp'])[:g['random']])
            elif g['search']==2:
                targets = tuple(sorted(targets,key=lambda j:self.face(j)[0])[:g['random']]) if self.pattern else targets[:g['random']]
            elif g['random']:
                targets = tuple(sorted(targets,key=lambda j:self.streams.priority(
                    owner,n.key,token,self.logical(j)))[:g['random']])
            if not targets:
                continue
            self.active_links.add(key)
            try:
                self.used[key] += 1
                for k,cost in g['costs']:
                    self.stack(owner,k,-cost,n.key,token)
                self.emit_db('subscription',owner,effect=n.effect,targets=targets,cause=cause,event=event)
                for j in targets:
                    for k,v,duration,cap in outputs:
                        if g.get('linked')==k:
                            v *= amount
                        self.apply_subscription(owner,n,j,(k,v,duration,cap),token)
            finally:
                self.active_links.remove(key)

    def apply_subscription(self,i,n,j,output,event):
        k,v,_,_ = output
        op = Op(str(n.key),n.key,'부여',D(0),(),(),output)
        if k=='append':
            self.queue_clip(v[0],self.chase,i,self.epochs[i],n.key,event,v)
        elif k=='charge':
            if j in self.gauge:
                self.charge(j,self.gauge[j]*v//1000,n.key,event)
        elif k=='Revive':
            self.revive(j,v['_fixedValue'],v['_invincibleTime'],event)
        elif k=='RecoverHp':
            from dataclasses import replace
            heal = (v['_healType'],v['_statusSourceType'],v['_ratePerMille']/10,v['_maxHeal'],v['_fixedValue'])
            self.recover_clip(Cast(i,0,False,False),replace(op,value=heal),event,j,ability=True)
        else:
            self.apply_buff(Cast(i,0,False,False),op,event,j,effect=n.effect)

    def received(self,i,code,origin,event,effect,amount):
        for topic in RECEIVE:
            if topic in self.listeners:
                self.notify_db(topic,i,event,code=code,origin=origin,effect=effect,amount=amount)

    def dodge_success(self,i,event):
        self.emit_db('dodge',i,event=event)
        reward(self,i,event)

    def incoming(self,i,value,event,avoided=False):
        if not self.present(i) or value<=0 or self.invincible.get(i,0)>self.now:
            return
        if avoided:
            self.dodge_success(i,event)
            return
        c = self.channels
        fraction = D(value)/c.stats(i)['hp']
        c.set_hp(i,max(0,c.hp[i]-fraction*1000),1000)
        self.emit_db('hp_loss',i,event=event,after=c.hp[i])
        if not c.hp[i]:
            self.m[i].gauge = D(0)
            self.epochs[i] += 1
            self.leave(i)
            self.emit_db('death',i,event=event)
            self.wake_followers()
            return
        if i in self.gauge and (event is None or not isinstance(event,tuple) or
                                event[:1]!=('front',) or self.opt.chip_charge):
            self.charge(i,fraction*self.gauge[i]*D(str(self.s.damage_ratio)),'damage',event)
        if i in self.p.front+self.p.back:
            for j in sorted(self.heal_waiters):
                self.schedule_field(j,self.now)
            self.heal_waiters.clear()
            self.wake_followers()
        self.notify_db('ReceiveDamage',i,event,value=value)
        self.notify_db('BelowHp',i,event,value=c.hp[i])

    def leave(self,i):
        self.latest_action.pop(i,None)
        if not self.outlives(i):
            self.end_servant(i)
        self.ailments.pop(i,None)
        if hasattr(self,'inbound'):
            self.inbound.pop(i,None)
        for key in tuple(self.timed):
            if i==key[0]:
                self.clear_clip(key,self.timed[key][1])
        self.busy[i] = self.now
        self.action_until[i] = self.tail[i] = self.now
        self.immune.pop(i,None)
        self.m[i].held = 0
        for code in STACKS:
            self.channels.stacks.pop((i,code),None)
        self.channels.refresh()
        self.cursor[i].reset()

    def revive(self,i,hp,seconds,event,ability=True):
        c = self.channels
        if c.hp[i]:
            return
        c.set_hp(i,min(hp,c.stats(i)['hp']),c.stats(i)['hp'])
        self.sync_presence(i)
        self.invincible[i] = self.now+D(str(seconds))
        self.cursor[i].choose()
        self.emit_db('revive',i,event=event)
        if ability:
            self.notify_db('Revived',i,event)
