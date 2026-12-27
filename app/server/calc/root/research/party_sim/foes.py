"""Scenario.foe_rules: effects that the audit of 12/25 found missing (REVIEW_WHEN_HIT_KO.md 18). One name per part.

stone     A petrified enemy has 51 (damage taken) at 1000 per mille. MaxIfEnableBuffsWithFilter takes the highest of buffs, abilities and
          ailments, so it does not add to the 51 of 허공. Every damage on it (a burn tick too) then ends it with 750 per mille
          (StonedSkillLevelParameter), the hit itself still has the bonus.
weaken    Our ATK down (11) lowers what the body and the minions hit with, our damage-dealt down (42) lowers their damage.
frozen    A frozen minion rests twice as long after a normal attack or heal (FrozenSkillLevelParameter, action interval +1000). It ends with its
          time (BattleTriggerTimer). Asked when the action begins, for the end of its motion.
loss      1065 of the caster is added to the 1064 (loss resistance down) it lays.
star      Stardust of 혜성 is a damage-dealt up (41), it was in the sum of its ATK.
hp_link   Ability 20170 (コトノ): skill damage up in a straight line with the own HP, floored (AbilityHpLinkedBuff).
statue    The statue of 1300021 fights for 60 s (PlayerBattleAI with Normal10001 only): the normal attack of its owner, first after one interval,
          base ATK and crit of the owner x the ratio of the skill. Not modelled: it draws hits, can fall, and its combos.
taunt     602: +1000 threat for the minions within 10 m of the one who has it (ProvocationHateEffect).
"""
from dataclasses import replace
from decimal import Decimal as D

import combat

RELEASE,TAUNT_REACH = 750,10


def with_void(state,void):
    return state if state.void>=void else replace(state,void=D(void))


class Foes:
    # ---- petrified enemies
    def crumble(self,n,event):
        """Damage has landed on enemy n."""
        e = self.enemies[n]
        if 'stone' in self.s.foe_rules and e.active(3,self.now):
            key = self.enemy_key(n)
            if self.streams.chance('foe','stone',key,self.ordinal('crumble',key),'release',0,RELEASE):
                e.until[3] = self.now
                self.emit_db('stone_ends',0,target=key)
                if n in self.petrified:
                    self.at(self.now,2,self.stir,n,*self.petrified[n][:2])

    def stir(self,n,key,token):
        """A minion that waited for the end of its petrification acts again."""
        held = self.petrified.get(n)
        if held and held[:2]==(key,token):
            del self.petrified[n]
            if n in self.adds and self.enemy_key(n)==key:
                held[2](n,key,*held[3])

    # ---- frozen minions
    def frozen_wait(self,n,wait,motion):
        frozen = 'frozen' in self.s.foe_rules and self.enemies[n].active(2,self.now+D(str(motion)))
        return 2*wait if frozen else wait

    # ---- the statue
    def statue_start(self,i,serial,s,shot):
        if i not in self.servants or self.servants[i][0]!=serial or not self.present(i):
            return
        from clip_dispatch import Cast
        a = self.plans[i]
        targets = self.cast_targets(i)
        if not targets:
            self.at(self.now+a.wait,4,self.statue_start,i,serial,s,shot)
            return
        p = self.channels.profiles[i]
        # CharacterModel.CloneInternal multiplies the whole chance, the affection points are part of it.
        bond = self.channels.bond.get(i,(0,))[0] if 'servants' in self.s.aim_rules else 0
        crit = self.s.procs and self.streams.crit(i,serial,shot,shot,(p.crit+self.gear[i][1]+bond)*s.ratio//1000)
        x = Cast(i,(serial,shot),False,crit,targets=self.stamp(targets),epoch=self.epochs[i],started=self.startable(i,0,targets),
                 stand=self.statues.get(i,()) if 'servants' in self.s.aim_rules else ())
        for op in self.sequences[a.context]:
            if op.kind in ('검사','피해'):
                self.at(self.now+op.offset,4,self.statue_clip,serial,s,x,op)
        self.at(self.now+a.duration+a.interval,4,self.statue_start,i,serial,s,shot+1)

    def statue_clip(self,serial,s,x,op):
        i = x.actor
        if i not in self.servants or self.servants[i][0]!=serial or not self.present(i):
            return
        event = (serial,x.attempt,op.owner)
        x.place = x.stand
        ids = self.choose_targets(x,op,event)
        x.place = ()
        if op.kind=='검사':
            ids = ids or self.choose_targets(x,op,event)         # it has walked up to its enemy like a member, whose AI it has
            x.hits = self.stamp(ids)
            return
        p = self.channels.profiles[i]
        attack = self.channels.party[i]['atk']*s.ratio//1000
        mult = (p.crit_damage*s.ratio//1000)/1000 if x.critical else 1
        for j in ids:
            e = self.enemies[j]
            if e.flags&1:
                continue
            st = self.foe_state(e)
            roll = .95+.1*self.streams.priority(i,op.owner,event,e.key,'damage') if self.s.damage_roll else 1
            weak,resist = self.matchup(i,j)
            value = combat.damage(attack,st.raw_defense,op.value[0]/100,mult,content=roll,weak=weak,resist=resist,
                                  bucket=1+float(st.void)-(0 if j else self.reduction)-self.servant_cut(e))
            self.audit('hit',op.owner,event,e.key,value)
            self.emit_db('servant_hit',i,owner=op.owner,identity=serial,target=e.key,value=value,index=x.attempt[1])
            self.credit_clip(j,value,i,event)
