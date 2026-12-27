"""S17. Dec asset inputs and character-local timers (game seconds)."""
import csv
import heapq
from asset_times import CHAIN, GEM_DURATION, chain_start
from collections import Counter
from decimal import Decimal as D
from sources import HERE
from inputs import number, check

import chardb
with (HERE.parent/'system_verified/dc_asset_extract/charge_points_prefab.csv').open(encoding='utf-8-sig') as f:
    PREFAB={int(r['character_id']):int(x) if (x:=r['prefab_chargePoint']).isdigit() else 0
            for r in csv.DictReader(f)}
# s34: char_db builder gauge_limit (에셋 확인). フェルトゥーナ no_action_20 → 0, as the prefab.
LIMITS={i:(v if (v:=chardb.gauge_limit(i)) is not None else PREFAB[i]) for i in PREFAB}
assert len(LIMITS)==93 and LIMITS[1300055]==0
# Normal10001..6 / 20001. No verified fist interval.
INTERVAL={1010:1.7,1020:1.9,1040:1.7,1050:2.5,1060:2.1,1070:1.9}
CRYSTAL_TIMES=('1.7167','2.0','2.2833','2.6','2.9','3.3')


# SYSTEM_RULES §9-1 F1/F3/F6, ASSET_VALUES_DC_2 A/C (BattleSpeed seconds).
CHAIN_WAIT, LAST_WAIT = D('1.5'), D('3')



class Ledger:
    def chain_tails(self,roster,gem):
        # F1/F3. Turn caps do not terminate the individual Solo flows.
        starts={}
        elapsed=D(0)
        ends={}
        for pos,i in enumerate(roster,1):
            starts[i]=elapsed
            span=self.flow_lengths[i]
            ends[i]=elapsed+span
            elapsed+=min(span,LAST_WAIT if pos==len(roster) else CHAIN_WAIT)
        finish=elapsed+number(self.s.finish_cutin)+GEM_DURATION[gem]
        for i,end in ends.items():
            tail=max(D(0),end-finish)
            self.emit('chain_flow',i,finish=finish,flow_start=starts[i],flow_end=end,remaining=tail)
            if tail:
                self.flow_until[i]=self.now+tail
                self.at(self.flow_until[i],0,self.finish_chain,i,self.epoch[i])
        return starts,finish


    def init_timers(self):
        s=self.s
        self.limits={i:w.x['skillCharge'] if s.legacy_s16 else LIMITS[i] for i,w in self.w.items()}
        self.flow_until=Counter()
        self.flow_lengths={i:number(t) for i,t in s.chain_flow_seconds}
        if s.timing=='asset':
            self.flow_lengths={i:CHAIN[i]+chain_start(i) for i in self.m} | self.flow_lengths
        if self.flow_lengths:
            check(set(self.flow_lengths)<=set(self.m),'체인 흐름 대상')
            for lane,gem in self.p.gems().items():
                if gem:
                    group=self.auto_check_group(lane,getattr(self.p,lane+'_fc'))
                    check(gem in GEM_DURATION and set(group)<=self.flow_lengths.keys(),'체인 흐름 길이 누락')
        self.wait_until=Counter()
        self.normal_end=Counter()
        self.combo=Counter()
        self.epoch=Counter()
        self.swing={i:number(dict(s.normal_motion).get(i,0)) for i in self.field}
        for pairs in (s.solo_seconds,s.normal_motion,s.combo_caps):
            check(set(dict(pairs))<=set(self.m),'타이머 대상')
        for i,a,b in s.unable:
            check(i in self.m and 0<=number(a)<number(b),'행동 불가')
        if not s.legacy_s16:
            for i,a,b in s.fallen:
                self.at(a,-1,self.reset_life,i,'death')
                self.at(b,-1,self.reset_life,i,'revive')
            for t,i in s.loss:
                check(i in self.m and number(t)>=0,'상실')
                self.at(t,0,self.reset_life,i,'loss')
            for t,i in s.specials:
                # s34 §15 B01: normal front and back rows share the Adventurer FSM; a Special
                # start (+1) is not a back-row (Supporter) path. Assists keep assist_special.
                check(i in self.field and number(t)>=0,'전·후열 특수')
                self.at(t,2,self.gain,i,1,'special')

    def reset_life(self,i,why):
        self.emit('gauge_reset',i,before=self.m[i].gauge,reason=why,overflow=0)
        self.m[i].gauge=D(0)
        if why!='loss':
            self.flow_until[i]=0
            self.combo[i]=0
            self.epoch[i]+=1
            self.normal_end[i]=0
            if why=='revive' or not self.s.dead_skill_blocks:
                self.busy[i]=0
            if why=='revive':
                self.end_action(i,'revive')

    def delay_factor(self,i):
        rate=number(self.w[i].delay)
        if hasattr(self,'fx'):
            for k,sign in ((131,1),(130,-1),(2001,1)):
                rate+=sign*number(self.fx.get(self.now,i,k))
        return max(D(0),1+rate)

    def end_action(self,i,kind):
        self.wait_until[i]=self.now+D('.5')*self.delay_factor(i)
        self.emit('action_wait',i,action=kind,until=self.wait_until[i])

    def action_gate(self,i):
        if self.old_ordinary:
            return self.busy[i]
        return max(self.busy[i],self.wait_until[i],self.normal_end[i],self.flow_until[i])

    def finish_chain(self,i,epoch):
        if self.epoch[i]==epoch and self.flow_until[i]==self.now:
            self.end_action(i,'fc_attack')

    def finish_normal(self,i,epoch):
        if self.epoch[i]!=epoch:
            return
        self.end_action(i,'normal')
        won=False
        if self.present(i) and self.s.procs:
            won=self.trials.followup(i,self.combo[i])
        self.combo[i]=self.combo[i]+1 if won else 0
        due=self.now if won else self.now+self.intervals[i]*self.delay_factor(i)
        # Once ready, a normal still has to pass the independent action gate.
        check(max(due,self.wait_until[i])>self.now or self.swing[i]>0,'통상 무한 반복: 동작 길이 필요')
        self.schedule_normal(i,due)

    def finish_skill(self,i,epoch):
        if epoch==self.epoch[i]:
            self.end_action(i,'self_skill')
            self.emit('motion_end',i)

    def popup_live(self,i,epoch):
        if epoch==self.epoch[i]:
            self.action_popup(i)

    def solo_turn(self,i,span,offset=None):
        # F2: queue each overlapping time tick in FC order, never bank the entire span up front.
        self.emit('solo',i,seconds=span,offset=offset)
        if self.s.fc_charge and span:
            step=number(self.s.charge_tick)
            left=self.time_due[i]-self.now if i in self.time_due else step-self.now%step
            while left<=span:
                if offset is None:
                    self.gain(i,self.s.time_gain,'fc_time')
                else:
                    heapq.heappush(self.animation,(offset+left,next(self.seq),self.gain,(i,self.s.time_gain,'fc_time')))
                left+=step
            due=self.now+(left-span)
            self.time_due[i]=due
            self.at(due,1,self.personal_tick,i,due)
            if i in self.normal_due:
                self.schedule_normal(i,max(self.now,self.normal_due[i]-span))
        if not self.old_ordinary and self.flow_until[i]<=self.now:
            self.end_action(i,'fc_attack')

