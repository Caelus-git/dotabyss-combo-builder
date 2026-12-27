"""P2 battle clock and FC-local timeline. One queue crossing per launch/receive."""
import combat
from decimal import Decimal as D
from heapq import heappop,heappush
from dataclasses import replace
from asset_times import GEM_DURATION
from ledger import CHAIN_WAIT,LAST_WAIT,CRYSTAL_TIMES
from inputs import number
from crystal import RANK,crystal_damage
from profiles import eligibility,require,chain_eligibility,rows
from effect_ir import PASSION,IMPACT,STACKS
from clip_dispatch import Cast,Op
from functools import lru_cache
from listeners import Listeners
from db_contract import normal_delays
from fc_place import KINDS,Place,ranges
from skill_plan import late_costs



# Stage effect 99001 (miasma) halves a gain from this level on. SYSTEM_RULES M3:
# level 1 EnemyDrop, 2 also ElapsedTime, 3 every source. Abilities and skill clips,
# the front-chain "refund" of 1300060 included, all spawn an orb with ManaCharge (4):
# AbilityChargeMana.txt:350 and SkillEffectManaCharge.txt:228. Costs never pass here.
MIASMA_LEVEL = {'enemy_drop':1,'assault_break':1,'natural':2}

# 열풍 append group, t = 1.5: BuffSkillClip -6910581975590524789 (target 2 Friend, unitTarget 1
# Character, containSelf 1, includeAssist 0), buffType 90, 15000 ms. The clip's parameter reference
# has no data in the export, so 500 is the master text (m_mana_gems 103, 連撃率UP【50%/15秒】), same as OFF.
WIND_COMBO = Op('열풍',('열풍','append'),'부여',D('1.5'),(),(),(90,500,D(15),0))


@lru_cache(None)
def crystal_hits():
    """ManaGemDamageSkill.perMille of every damage clip, db_crystal_hits.csv. None = not read from the asset yet."""
    table = {}
    for r in rows('db_crystal_hits'):
        hits = table.setdefault(r['crystal'],[])
        require(int(r['hit'])==len(hits),'crystal hit order',r)
        hits.append(int(r['permille']) if r['permille'] else None)
    require({g:len(v) for g,v in table.items()}=={g:v[2] for g,v in RANK.items()},'crystal hit count')
    return {g:tuple(v) for g,v in table.items()}


class Skills(Place,Listeners):
    def init_skills(self,profiles):
        self.skills = {}
        self.time_gain = number(self.s.time_gain)
        self.time_charges = {}
        self.auto_pause = D(0)
        self.local = None
        self.animation_time = D(0)
        self.cooldown,self.second,self.front_due = D(0),False,0
        self.rules = eligibility(self.s.profile_ref or self.p.db_account).rules['fc']['crystals']
        self.due,self.action_until,self.tail = {},{},{}
        self.initial_blue = self.s.initial_blue
        self.once = set()
        self.issues.extend((gem,'crystal hit','미확인','perMille not read from the asset') for gem in self.p.gems().values()
                           if gem in RANK and None in crystal_hits()[gem])
        self.diagnostics = []
        self.looks_again = {}                               # member -> when its ready skill looks for an enemy again
        self.register(profiles)
        for p in profiles:
            for kind in (20,30):
                plan = self.plans[p.id].skill(p,kind)
                if plan:
                    self.skills[p.id,kind] = plan
                    self.issues.extend((p.id,*issue) for issue in plan.issues)
                    self.counters['compiled.skill'] += sum(1+len(op.children) for op in plan.roots)
        if self.initial_blue:
            owners = [i for (i,k),a in self.skills.items() if k==30 and
                      any(o.kind=='해제' and o.value==(170,) for o in a.roots)]
            require(len(owners)==1,'initial_blue owner')
            i, = owners
            self.put_timed((i,170,i,'initial_blue'),(1,D(0)))

    def queue_clip(self,delay,fn,*args):
        require(delay>=0,'negative offset')
        if self.local is None:
            self.at(self.now+delay,4,fn,*args)
        else:
            n = self.counters['animation.scheduled']
            self.counters['animation.scheduled'] += 1
            self.audit('queue',fn.__qualname__,n,'animation',self.animation_time+delay)
            heappush(self.local,(self.animation_time+delay,n,fn,args))

    def eligible(self,i,kind):
        if (i,kind) not in self.skills or not self.present(i):
            return False
        rules = self.channels.rules
        if kind==20:
            if self.skills[i,kind].requires_empty and i in self.servants:
                return False
            return not rules[i,'ActionSkillRestriction']
        return all(self.channels.stacks[i,dict(data)['_buffType']]>=dict(data)['_requiredStackCount']
                   for _,data in rules[i,'ChainSkillRestriction'])

    def launch(self,i,kind,lane='',roster=(),dodge=()):
        if not self.eligible(i,kind):
            self.counters['skill.blocked'] += 1
            return False
        plan = self.skills[i,kind]
        self.latest_action[i] = kind
        c = self.channels
        action = 'self_skill' if kind==20 else 'fc_attack'
        attempt = self.ordinal('skill',i,kind,lane)
        event = (i,kind,lane,attempt)
        crit = self.s.procs and self.streams.crit(i,(action,lane),attempt,attempt,c.stats(i)['crit']+self.gear[i][1])
        self.notify_db('NormalAttackCount',i,event,value=4 if kind==20 else 8)
        self.notify_db('OtherAllyActivateActionSkill',i,event,value=kind)
        if crit:
            self.notify_db('Critical',i,event)
            self.cursor[i].notify(2)                      # the same event of UnitEventDispatcher as for normal attacks
        held = {k:c.stacks[i,k] for k in STACKS}
        held[170] = c.values[i][170]
        gates = {}
        late = {c for op in plan.roots for c in late_costs(op)} if 'late_branch' in self.s.aim_rules else ()
        for k,n in plan.costs:
            if (k,n) in late:
                continue
            gates[k,n] = self.consume(i,k,n,roster,event+(k,n))
        x = Cast(i,attempt,False,crit,epoch=self.epochs[i],mode=kind,lane=lane,
                 snapshot=held,spent=gates,dodge=dodge,roster=tuple(roster) if late else ())
        if plan.search:
            ids = self.search_of(x,plan,event)
            if kind==30 and not ids and self.pattern and {'aerial','search_all'}&set(self.s.aim_rules):
                # ChainSkillSequence.PreExecuteSkill: nobody by the condition, so TryGetNearestTarget with the flag of the chain itself.
                j = self.newest(i)
                ids = () if j is None else (j,)
        else:
            ids = self.reachable(self.candidates(),i,kind) if self.pattern else self.live
            if self.pattern:
                ids = self.ranked(ids,'HighestHate',i,None,None)
            ids = ids[:1]
        moved = {}
        if self.pattern and kind in KINDS[self.s.db_fc_place]:
            x.place,target = self.cast_place(i,kind,ids)
            moved = dict(place=x.place,moved_to=target)
            if target is not None:
                ids = (target,)
        x.targets = self.stamp(ids)
        if kind==20 and not plan.search and ranges().get(f'{i}/20',(0,)*6)[5]<2:
            x.started = self.startable(i,20,ids)          # the same question as before a normal attack
        if self.pattern and self.local is not None:
            self.chain_until[i] = self.animation_time+plan.prep+plan.body
        elif self.pattern:
            self.doing[i] = kind,self.now+plan.prep+plan.body
        self.emit_db(action,i,context=plan.context,held=held,costs=gates,attempt=attempt,lane=lane,
                     targets=x.targets,animation_offset=self.animation_time,**moved)
        self.audit('skill',plan.context,event,i,gates)
        if kind==20:
            self.cursor[i].reset_combo()
            self.m[i].skills += 1
            self.action_until[i] = self.now+plan.prep+plan.body
            self.cast_guard(i,'skill',self.action_until[i])
            # Reserve the boundary until finish_skill samples the actual wait.
            self.busy[i] = self.action_until[i]+self.plans[i].wait
        else:
            self.m[i].fc.append(self.out.events[-1])
        for op in plan.roots:
            self.queue_clip(plan.prep+op.offset,self.dispatch_clip,x,op)
        self.queue_clip(plan.prep+plan.body,self.finish_skill,x)
        return True

    def decide_late(self,x,op):
        """late_branch. SkillEffectFire.Execute makes the projectile at once, before its delay, and Projectile.Binding runs
        ExecuteMuteTrackCondition on its timelines: the stacks count, and are paid, at this moment."""
        gates = {c[0] for o in op.children for c in o.condition}-{'lane'}
        if not gates:
            return x
        i = x.actor
        held = {k:self.channels.stacks[i,k] for k in STACKS}
        held[170] = self.channels.values[i][170]
        spent = dict(x.spent)
        for k,n in late_costs(op):
            spent[k,n] = self.consume(i,k,n,x.roster,(i,x.mode,x.lane,x.attempt,k,n))
        return replace(x,snapshot=held,spent=spent)

    def branch(self,x,op):
        for gate,k,n,want in op.condition:
            if gate=='lane':
                ok = x.lane==k
            elif gate=='BuffSpend':
                ok = x.spent[k,n]
            else:
                ok = x.snapshot.get(k,0)>=n
            if ok!=want:
                return False
        return True

    def finish_skill(self,x):
        self.finish_critical(x)
        if self.epochs[x.actor]==x.epoch and self.present(x.actor):
            i = x.actor
            self.cursor[i].finish(x.mode)
            self.follow_from[i] = self.now
            # FinishAction resets the common wait, independently of normal readiness.
            a = self.plans[i]
            wait,_ = normal_delays(a.wait,a.wait,self.channels.values[i],False)
            if x.mode==20:
                old = self.busy[i]
                self.busy[i] = max(self.now+wait,self.tail.get(i,0))
                if self.busy[i]<old and getattr(self,'auto',False):
                    self.check_ready(i)
            else:
                self.busy[i] = max(self.busy[i],self.now+wait)

    def mana_delta(self,i,v,source):
        # The only entry for income: one call per orb or natural tick.
        if self.s.miasma>=MIASMA_LEVEL.get(source,3):
            v = D(v)/2
        gain = min(v,10-self.out.mana)
        self.out.mana += gain
        self.out.wasted += v-gain
        self.audit('mana',source,self.now,i,gain)
        self.emit_db('mana',i,value=gain,source=source)

    def mana_orb(self,i,v,source):
        # ManaEnergyOrbsController.SpawnOrbs: no orb at all while the gauge is full. Otherwise the orb waits and
        # flies on the battle clock, which a frozen FC stops, and its value is added on arrival.
        if not self.orb_delay:
            self.mana_delta(i,v,source)
        elif self.out.mana<10:
            self.at(self.now+self.orb_delay,1,self.mana_delta,i,v,source)
        else:
            self.out.wasted += D(v)/2 if self.s.miasma>=3 else D(v)
            self.emit_db('orb_blocked',i,value=v,source=source)

    def begin_skills(self):
        if self.s.timing!='asset':
            self.issues.append(('clock','20/30','unsupported','asset timing required for automatic skills'))
            return
        self.auto = True
        self.charge_step = number(self.s.charge_tick)
        for i in self.p.ids:
            if i in self.gauge:
                self.set_tick(i,number(self.s.charge_tick))
                self.check_ready(i)
        first = self.s.first_tick if self.s.first_tick is not None else self.s.tick
        self.at(number(first),1,self.mana_tick)
        for t,v in self.s.db_break_mana:
            self.at(number(t),1,self.mana_delta,'clock',number(v),'assault_break')
        self.tick_auto = self.s.mode=='idle' and self.s.resolved_auto=='tick'
        self.poll = number(self.s.auto_period)*(self.s.speed if self.tick_auto else 1)
        phase = D(0)
        if self.tick_auto:
            if self.s.auto_phase is not None:
                phase = number(self.s.auto_phase)*self.s.speed
            else:
                phase = self.poll*self.streams.rng.randrange(1000000,'clock','auto','phase')/1000000
                self.counters['draw.phase'] += 1
        self.at(phase,2,self.choose_chain)

    def mana_tick(self):
        step = number(self.s.tick)
        t = self.now if self.s.new_stage_on_tick else max(0,self.now-step)
        rate = D('.1') if self.s.natural=='9' or t<30 else D('.15') if t<60 else D('.2')
        self.mana_delta('clock',step*rate,'natural')
        self.at(self.now+step,1,self.mana_tick)

    def set_tick(self,i,t):
        self.due[i] = t
        self.at(t,1,self.personal,i,t)

    def personal(self,i,t):
        if self.due[i]==t:
            if self.present(i):
                self.charge(i,self.time_gain,'time',t)
            self.set_tick(i,t+self.charge_step)

    def check_ready(self,i):
        if self.m[i].gauge>=self.gauge[i] and self.local is None and self.eligible(i,20):
            self.at(max(self.now,self.busy[i]),2.5,self.ready_skill,i)

    def search_of(self,x,plan,event=()):
        return self.choose_targets(x,Op(plan.context,(plan.context,),'cast',D(0),(),plan.search,()),event)

    def nobody(self,i):
        """The skill of i finds nobody that it can choose, so it does not start (CheckExecuteTargetSkill)."""
        plan = self.skills[i,20]
        if self.wants_enemy(i) and not ('search_all' in self.s.aim_rules and plan.search):
            return 'newborn' in self.s.aim_rules and not self.reachable(self.candidates(),i,20,True)
        return (bool(plan.search) and ('search_all' if plan.search[1]==1 else 'aerial') in self.s.aim_rules and plan.search[1] in (1,2)
                and not self.search_of(Cast(i,0,False,False,mode=20),plan))

    def wants_enemy(self,i):
        search = self.skills[i,20].search
        checks = [op.target[1] for op in self.skills[i,20].roots if op.kind in ('검사','발사')]
        return search[1]==1 if search else bool(checks) and set(checks)=={1}

    def look_later(self,i,wait):
        """One look at a time, however often the gauge asks (check_ready)."""
        if self.looks_again.get(i,0)<=self.now:
            self.looks_again[i] = self.now+wait
            self.at(self.looks_again[i],2.5,self.ready_skill,i)

    def ready_skill(self,i):
        if self.m[i].gauge<self.gauge[i] or not self.eligible(i,20) or not self.live:
            return
        if self.now<self.busy[i]:
            self.check_ready(i)
            return
        if i in self.healers:
            t = self.follow_gate(i)
            if t is None:
                self.followers.add(i)
                return
            if t>self.now:
                self.at(t,2.5,self.ready_skill,i)
                return
            self.followers.discard(i)
        if self.pattern and self.nobody(i):
            # Nobody that can be chosen: the skill stays ready. Looked at again as often as the target of a walk.
            self.look_later(i,D('.5'))
            return
        if self.pattern and 'hate_first' in self.s.aim_rules and i in self.p.front+self.p.back and self.wants_enemy(i) and not self.skills[i,20].search:
            if self.looks_again.get(i,0)>self.now:
                return
            ids = self.most_hated(i,20)
            seconds = self.leader_away(i,20,ids[0]) if ids else 0
            if seconds:
                self.look_later(i,D(str(round(seconds,3))))
                return
        self.m[i].gauge = D(0)
        self.launch(i,20)
        self.wake_followers()

    def choose_chain(self):
        self.auto_pause = D(0)
        self.poll_chain()
        delay = self.poll
        if self.tick_auto:
            # The throttle keeps running on the video clock during the frozen FC.
            while delay<=self.auto_pause:
                delay += self.poll
            delay -= self.auto_pause
        self.at(self.now+delay,2,self.choose_chain)

    def poll_chain(self):
        known = self.known() if self.pattern else self.live         # CharacterGroup.GetManaGemTargetEnemyCount
        if (not known or self.now<self.cooldown or
                self.now==self.limit and not self.s.press_at_end):
            return
        idle = self.s.mode=='idle'
        threshold = self.rules[self.p.back_crystal]['auto']['manaMin']
        front = (len(known)>=3 and self.s.wind_auto) if idle else self.front_due and not self.second
        back = self.second or self.s.mode=='tap' or self.out.mana>=threshold
        order = ('back','front') if idle and not self.s.front_first else ('front','back')
        for lane in order:
            if (front if lane=='front' else back) and self.press_db(lane):
                break

    def discount(self):
        return max((self.channels.temporary[i,20000001] for i in self.p.ids if self.present(i)),default=0)

    def press_db(self,lane):
        gem = self.p.gems()[lane]
        if not gem:
            return False
        rule = self.rules[gem]
        cost = max(0,rule['cost']-(self.discount() if lane=='front' else 0))
        group = getattr(self.p,lane+'_fc')
        if not group or self.out.mana<cost:
            return False
        linked = tuple(i for i in self.p.ids if chain_eligibility(self.channels.profiles[i],lane))
        order = tuple(dict.fromkeys(group+linked))
        blocked = {j for j,a,b in self.s.unable if number(a)<=self.now<number(b)}
        moving = {j for j in order if self.present(j) and self.action_until.get(j,0)>self.now}
        if self.s.mode=='idle':
            moving.update(j for j,a,b in self.s.positioning if j in order and number(a)<=self.now<number(b))
        if moving and (self.s.block_rule=='wait_all' or self.s.block_rule=='mode' and self.s.mode=='idle'):
            return False
        ids = tuple(i for i in order if i in linked and i not in blocked|moving
                    and self.tail.get(i,0)<=self.now and self.eligible(i,30))[:rule['limit']]
        if not ids:
            return False
        require(gem in GEM_DURATION,'unsupported gem',gem)
        if lane=='front':
            for i in self.p.ids:
                if self.channels.temporary[i,20000001]:
                    self.cancel_code(i,20000001)
            self.front_due = max(0,self.front_due-1)
        elif lane=='back' and self.s.mode!='idle':
            self.front_due += self.s.front_per_back
            if self.s.mode=='pair':
                self.second = not self.second
        self.out.mana -= cost
        self.out.spent += cost
        self.m[ids[0]].spent += cost
        self.cooldown = self.now+number(self.s.cooldown)
        key = (lane,self.ordinal('press',lane))
        bonus = rule.get('bonus',{})
        code = PASSION if bonus.get('crest')=='정열' else IMPACT
        qualified = tuple(i for i in ids if self.channels.stacks[i,code]>=self.crest_need(i,code,bonus.get('min',5),ids))
        count = len(qualified)
        wind_atk = sum(self.attack_stat(i) for i in qualified) if gem=='열풍' else 0
        rank = self.s.db_rank+sum(dict(d)['_levelUpValue'] for i in ids
                               for _,d in self.channels.rules[i,'ManaCrystalLevelUp'])
        self.notify_db('ActivateForceChainAssignedOnlyOnStart',lane,key,roster=ids)
        self.emit_db('press',lane,cost=cost,rank=rank,roster=ids,chain=key,count=count)
        self.audit('mana',gem,key,lane,-cost)
        self.local = [] if self.s.time_stop else None
        elapsed = D(0)
        ends = {}
        for pos,i in enumerate(ids,1):
            plan = self.skills[i,30]
            span = plan.prep+plan.body
            ends[i] = elapsed+span
            self.queue_clip(elapsed,self.launch,i,30,lane,ids)
            elapsed += min(span,LAST_WAIT if pos==len(ids) else CHAIN_WAIT)
        begin = elapsed+number(self.s.finish_cutin)
        finish = begin+GEM_DURATION[gem]
        if self.local is not None:
            self.auto_pause = finish
        for i,end in ends.items():
            if self.local is not None and self.s.fc_charge and i in self.due:
                plan = self.skills[i,30]
                start = end-(plan.prep+plan.body)
                inside = max(D(0),min(end,finish)-start)
                left = self.due[i]-self.now
                while left<=inside:
                    self.queue_clip(start+left,self.frozen_charge,i,(key,left))
                    left += number(self.s.charge_tick)
                self.set_tick(i,self.now+left-inside)
                due = self.normal_due.get(i)
                if due is not None and inside:
                    self.schedule_field(i,max(self.now,due-inside))
            tail = max(D(0),end-finish) if self.local is not None else end
            self.tail[i] = self.now+tail
            if self.pattern and self.local is not None:
                self.doing[i] = (30,self.tail[i]) if tail else (None,None)
            self.cast_guard(i,'skill',self.tail[i])
            self.busy[i] = max(self.busy[i],self.tail[i])
            self.emit_db('chain_flow',i,flow_end=end,finish=finish,remaining=tail)
        if gem in RANK:
            offsets = tuple(map(D,CRYSTAL_TIMES)) if RANK[gem][2]==6 else (D('1.4167'),)
            for n,offset in enumerate(offsets):
                self.queue_clip(begin+offset,self.crystal_strike,gem,rank,key,n)
        if gem=='열풍' and qualified:
            # GroupTrack.ExecuteMuteTracks: "ManaGemAppendEffect" stays muted without a qualified member.
            self.queue_clip(begin+D('1.5'),self.wind_append,key,qualified,wind_atk)
            self.queue_clip(begin+WIND_COMBO.offset,self.wind_combo,key)
        if bonus:
            self.queue_clip(begin+D('3.333'),self.crystal_buff,gem,bonus,key,count)
        if self.local is not None:
            while self.local and self.local[0][0]<=finish:
                self.animation_time,_,fn,args = heappop(self.local)
                fn(*args)
            while self.local:
                t,_,fn,args = heappop(self.local)
                self.at(self.now+t-finish,4,fn,*args)
            self.local = None
            self.animation_time = D(0)
            self.chain_done(key)
        else:
            self.cooldown = max(self.cooldown,self.now+finish)
            self.queue_clip(finish,self.chain_done,key)
        return True

    def frozen_charge(self,i,event):
        if self.present(i):
            self.charge(i,self.time_gain,'fc_time',event)

    def chain_done(self,key):
        self.emit_db('fc_end',key[0],chain=key)
        self.notify_db('ActivateForceChain',key[0],key)
        if getattr(self,'auto',False):
            for i in self.p.ids:
                if i in self.gauge:
                    self.check_ready(i)

    def wind_append(self,key,qualified,atk):
        # 103 / 01ManaGemEffect, ManaGemAppendDamageSkillClip 7502951618361469067.
        for j in self.hittable(self.live) if self.pattern else self.live:
            e = self.enemies[j]
            if e.flags&1:
                continue
            roll = .95+.1*self.streams.priority('열풍',key,'append',e.key,'rank') if self.s.damage_roll else 1
            value = crystal_damage(atk,self.foe_state(e).defense,1.25,roll)
            self.audit('hit','열풍',(key,'append'),e.key,value)
            self.emit_db('crystal_strike','열풍',value=value,target=e.key,qualified=qualified,append=True)
            self.credit_clip(j,value)

    def wind_combo(self,key):
        for i in self.p.front+self.p.back:
            if self.present(i):
                self.apply_buff(Cast('열풍',0,False,False),WIND_COMBO,(key,'append'),i)

    def crystal_strike(self,gem,rank,key,n):
        base,step,_ = RANK[gem]
        permille = crystal_hits()[gem][n]
        # An unread clip keeps the full coefficient of the earlier model and is listed in issues.
        coefficient = 1 if permille is None else permille/1000
        for j in self.hittable(self.live) if self.pattern else self.live:
            e = self.enemies[j]
            if e.flags&1:
                continue
            roll = .95+.1*self.streams.priority(gem,key,n,e.key,'rank') if self.s.damage_roll else 1
            amount = crystal_damage(base+step*rank,self.foe_state(e).defense,coefficient,roll)
            self.audit('hit',gem,(key,n),e.key,amount)
            self.emit_db('crystal_strike',gem,value=amount,target=e.key,rank=rank)
            self.credit_clip(j,amount)

    def crystal_buff(self,gem,bonus,key,count):
        rate = int((number(bonus['basePercent'])+number(bonus['perMemberPoints'])*count)*10)
        code = 51 if gem=='허공' else 21
        targets = tuple(j for j in (self.hittable(self.live) if self.pattern else self.live) if self.enemies[j].debuff(
            code,rate,number(bonus['seconds']),self.now,gem,gem,key)=='applied')
        self.emit_db('crystal_buff',gem,applied_targets=targets,code=code,value=rate)

    def dot(self,x,op,event,j,identity,token,end,value):
        if j not in self.live or self.enemy_key(j)!=identity or self.now>end:
            return
        enemy = self.enemies[j]
        if not any(v is token for v in enemy.debuffs.get(701,())):
            return
        _,rate,_,period = op.value
        if not enemy.flags&1:
            self.audit('hit',op.key,event,identity,value)
            self.emit_db('hit',x.actor,owner=op.owner,target=identity,rate=rate/1000,value=value)
            self.credit_clip(j,value,x.actor,event)
        if self.now+period<=end:
            self.at(self.now+period,4,self.dot,x,op,event,j,identity,token,end,value)

    def receive_extra(self,x,op,event,j):
        k,i = op.kind,x.actor
        if k in ('부활','상태이상해제'):
            import json
            data = json.loads(op.value[0])
            if k=='부활':
                self.revive(j,data['recover']['fixedValue'],0,event,False)
            else:
                kind = data['bySpecified']['conditionType']
                if j in getattr(self,'inbound',{}):
                    until = self.inbound[j].until
                    if kind:
                        until.pop(kind,None)
                    else:
                        until.clear()
                if kind:
                    self.ailments[j].discard(kind)
                else:
                    self.ailments[j].clear()
        elif k=='해제':
            self.cancel_code(j,op.value[0])
        elif k=='충전(마나)':
            self.mana_orb(i,self.gear_mana(i,op.value[0]),op.owner)
        elif k=='일회부여':
            self.apply_buff(x,op,event,j)

        elif k=='DoT':
            c,v,span,period = op.value
            e = self.enemies[j]
            result = e.debuff(c,v,span,self.now,i,op.key,event)
            self.emit_db('debuff',i,target=e.key,owner=op.owner,result=result)
            if result=='applied':
                token = e.debuffs[c][-1]
                b = self.channels.values[i]
                st = self.foe_state(e)
                bucket = 1+(self.outgoing(i,b,e)-b[42]-e.total(52,self.now))/1000+float(st.void)
                value = combat.damage(self.attack_stat(i),st.raw_defense,v/1000,bucket=max(0,bucket))
                self.at(self.now+period,4,self.dot,x,op,event,j,e.key,token,self.now+span,value)
        elif k=='배리어':
            damage,barrier,duration = op.value
            hp = self.channels.stats(j)['hp']
            self.channels.hp[j] = max(1,self.channels.hp[j]-damage)
            self.channels.refresh()
            grant = replace(op,value=(1,hp*barrier//1000,duration,0))
            self.store_buff(x,grant,j)
        else:
            self.emit_db('unsupported',i,owner=op.owner,operation=k)
