"""s42 character-specific clip dispatch. Timers use battle time, FC clips use Solo time."""
from decimal import Decimal as D
import json
from math import floor
from functools import lru_cache

from asset_times import chain_start
from db_roster import CHI,KAT,FORT,MAG,FAR,NEW,clip,effects,rate,skill_rates,special_clips


@lru_cache(None)
def clip_rate(owner,level):
    refs = json.loads(special_clips()[owner]['buff_refs'])
    ref = next(v for v in refs if v.get('level')=='level'+str(level) and v.get('ref_data'))
    return json.loads(ref['ref_data'])['value']/1000


class CharacterEffects:
    def eligible(self,group,elements=('光','闇','無')):
        return [j for j in self.active(group) if self.w[j].x['element'] in elements]

    def awaken_body(self,i):
        if i in self.awakened or not self.present(i):
            return
        self.awakened.add(i)
        slots = self.w[i].x['abilityLevels']
        tier = slots[0]['tier']
        v = rate((20307,tier),10) if tier else 0
        if v:
            for kind in (10,20):
                self.give([i],kind,i,v)
            self.stats[i] = dict(self.stats[i],hp=floor(self.stats[i]['hp']*(1+v)))
        if i==FORT and slots[1]['tier']:
            self.give([i],32,i,rate((20309,slots[1]['tier']),32))

    def setup_characters(self):
        self.awakened = set()
        bodies = NEW + (FORT,MAG) if self.s.review42 else NEW
        if self.s.join_awakenings:
            for i,_,end in self.s.absences+self.s.fallen:
                if i in bodies and i in self.m and not self.present(i):
                    self.at(end,1,self.awaken_body,i)
        for i in bodies:
            if i not in self.m or not self.present(i):
                continue
            self.awaken_body(i)
            slots = self.w[i].x['abilityLevels']
            # Magnolia's 20319 is already included in Clock.passive.
            if i not in NEW:
                continue
            tier = slots[2]['tier']
            count = effects()[(20321,tier),10000002]['grantStackCount'] if tier else 0
            if count:
                with self.drawing(i,'opening',0):
                    self.grant(i,i,'충격',count,'awakening')
        if CHI in self.m and self.present(CHI):
            allies = self.eligible(self.p.ids)
            self.give([CHI],10,20475,rate(20475,10))
            self.give(allies,20,20473,rate(20473,20))
            for j in allies:
                self.percent(j,self.ability_value(CHI,20472,90),20472)
        if FAR in self.m:
            self.every_trigger(30,self.scheduled_effect,(FAR,'timer',20436),self.faris_tick)

    def impact_spent(self,i):
        self.give(self.eligible(self.p.ids,('無',)),10,20467,rate(20467,10),10)

    def katel_received(self,actor,source):
        group = self.eligible(self.field)
        if group:
            j = self.combat_rng.choice(group,KAT,20468,actor,source,*self.event_key())
            self.give([j],32,20468,rate(20468,32),effects()[20468]['_endSituation']['value']/1000)

    def fortuna_received(self,src,kind):
        # Equipment expiration bookkeeping can append len(fx.history) to the source.
        source = src[0] if isinstance(src,tuple) else src
        if self.combat_rng.random(FORT,20378,source,kind,*self.event_key())>=.30:
            return
        cap = effects()[20378,30]['limit']/1000
        self.stack[20378] = min(cap,self.stack[20378]+rate(20378,30))
        self.give([FORT],30,20378,self.stack[20378])
        self.grant(FORT,FORT,'충격',1,20378)

    def faris_tick(self):
        if not self.present(FAR):
            return
        candidates = [n for n in self.live if self.fx.get(self.now,self.names[n],11)]
        if candidates:
            n = self.combat_rng.choice(candidates,FAR,20436,*self.event_key(),identity=self.enemy_key)
            self.attack_down(n,20436,rate(20436,11),15)

    def attack_down(self,n,src,value,duration):
        e = self.battle.enemies[n]
        if self.now<e.resist_until:
            return
        if e.rejection and self.combat_rng.random(FAR,src,'atk_down',self.enemy_key(n),*self.event_key())<e.rejection:
            return
        self.give([e.name],11,src,value,duration)

    def enhanced_plan(self,i,a):
        if i==KAT:
            return (),()
        if i==FORT:
            params = json.loads(special_clips()['1300055/ctx1/2028']['extra'])['parameters']
            v = params['_abilitySkillLevels']['_level7']
            return ((v['basePermille']+v['stepPermille']*self.fullness)/1000,),(self.live[0],)
        if i==FAR:
            a['clips'] = tuple(map(D,('2.0667','2.1834','2.3')))
            return tuple(clip('1300061/ctx2/'+owner,7,'damage')/100 for owner in ('5998','5998','6005')),self.area(self.live[0])
        if i==MAG:
            a['clips'] = tuple(map(D,('2.7167','2.8667','2.9833','3.1','3.2333','3.3667')))
            return tuple(clip('1300019/ctx2/'+str(n),1,'damage')/100 for n in (4697,4692,4693,4694,4695,4696)),(self.live[0],)

    def schedule_character(self,i,ev,targets):
        a = ev.details
        fc = ev.kind=='fc_attack'
        parent = (i,ev.kind,a.get('draw_index'))
        start = chain_start(i) if fc else D(0)
        if self.stopped:
            start += a['animation_offset']-self.anim_now
        def at(t,key):
            self.at(self.now+start+D(t),3,self.character_clip,parent,key,a,targets)
        if ev.kind in ('normal','extra_hit'):
            if a.get('enhanced') and i in (FORT,FAR,KAT):
                at({FORT:'.5167',FAR:'2.2333',KAT:'.45'}[i],'enhanced')
        elif i==CHI:
            with self.drawing(*parent):
                group = self.eligible(self.p.front)
                for j in self.combat_rng.sample(group,min(2,len(group)),CHI,20474,*self.event_key()):
                    self.grant(CHI,j,'충격',1,20474)
            at('1.85','impact')
            at('2.0167','chi')
        elif i==KAT:
            at('2','katel')
        elif i==MAG:
            at('5.1333','summon')
        elif i==FAR:
            at('4.55','attack_down')
            if fc:
                at('4.9167','cleanse')

    def character_clip(self,parent,key,a,targets):
        i,kind,index = parent
        if not self.present(i):
            return
        fc = kind=='fc_attack'
        strong = fc and a.get('qualified')
        level = self.w[i].x['basis']['skillLevel']
        def param(k):
            return skill_rates()[i*1000+int(fc),level,k]
        def current(n):
            return n in self.live and (not self.dynamic or self.generations.get(n)==a['generations'][n])
        with self.drawing(*parent,key):
            if key=='enhanced':
                if i==FORT:
                    self.add_fullness(1,'normal')
                elif i==FAR:
                    self.grant(i,i,'정열',1,321)
                    for n in self.live:
                        if self.fx.get(self.now,self.names[n],11):
                            self.weaken(i,n,clip_rate('1300061/ctx2/6009',1),10,0)
                else:
                    group = [j for j in self.eligible(self.p.ids,('無',)) if j!=KAT and self.limits[j]]
                    ids = [KAT]
                    if group:
                        ids.append(min(group,key=lambda j:(self.m[j].gauge/self.limits[j],j)))
                    for j in ids:
                        self.percent(j,clip('1300068/ctx2/4803',7,'chargeValue')/10,20466,skill=True)
                        self.grant(i,j,'충격',1,20466)
            elif key=='impact':
                self.grant(i,i,'충격',1,'skill')
            elif key=='chi':
                self.give(self.eligible(self.p.back),10,CHI,param('ATTACKUP1.RATE_PERCENT')/1000,15)
                if strong:
                    self.give(self.eligible(self.field),120,CHI,param('IMPACTSUCCESS.SKILLCHARGEQUANTITYUP.RATE_PERCENT')/1000,15)
            elif key=='katel':
                self.grant(i,i,'충격',1,'skill')
                ids = self.eligible(self.p.ids)
                if not strong:
                    group = [j for j in self.eligible(self.field) if j!=KAT]
                    ids = [KAT]+([self.top(group)] if group else [])
                prefix = ('IMPACTSUCCESS.' if strong else 'IMPACTFAILURE.') if fc else ''
                for k,field in ((202,'WEAKNESSELEMENTADVANTAGEDAMAGEUP'),(30,'CRITICALUP')):
                    self.give(ids,k,KAT,param(prefix+field+'.FIXED_PERCENT')/1000,15)
            elif key=='summon':
                if fc:
                    self.grant(i,i,'정열',3,157)
                ratio = param('PRJCTL.LAND.SUMMON_SERVANT.PARAM_RATIO')/100
                self.summon_plant(parent,ratio+effects()[20022]['_additionRatePermille']/1000)
            elif key=='attack_down':
                prefix = ('ZEALSUCCESS1.' if a['held']>=5 else 'ZEALSUCCESS2.') if fc else ''
                for n in targets:
                    if current(n):
                        self.attack_down(n,i,param(prefix+'ATTACKDOWN.RATE_PERCENT')/1000,
                                         param(prefix+'ATTACKDOWN.DURATION'))
            elif key=='cleanse':
                for j in self.active(self.p.ids):
                    for b in self.fx.live.get((j,'burn'),{}).values():
                        b.end = min(b.end,self.now)

    def summon_plant(self,parent,ratio):
        self.plant_until = self.now+40
        self.plant = parent
        # CharacterModel.CloneInternal multiplies ICharacterBaseParameter, before buffs.
        attack = floor(self.base[MAG]*ratio)
        self.emit('plant',MAG,parent=parent,ratio=ratio,attack=attack,until=self.plant_until)
        self.at(self.plant_until,4,self.cast_ready,MAG)
        # Servant4024011FSM: interval 2, action hit +1.1667, change state +1.1833.
        self.at(self.now+D('3.1667'),3,self.plant_hit,parent,attack,ratio,0)

    def plant_hit(self,parent,attack,ratio,shot):
        if parent!=self.plant or self.now>=self.plant_until:
            return
        with self.drawing(MAG,'plant',(parent,shot)):
            if self.live:
                st = self.stats[MAG]
                crit = 1
                if self.s.procs and self.crit_rng[MAG].random('plant',index=(parent,shot))<floor(st['crit']*1000*ratio)/1000:
                    crit = floor(st['critDamage']*1000*ratio)/1000
                path = 'fc' if parent[1]=='fc_attack' else 'self'
                values = (clip('1300019/ctx0/4668',1,'damage')/100,)
                self.deal(MAG,path,self.area(self.live[0]),values,crit,'plant',action=('plant',parent,shot),
                          servant_attack=attack)
        self.at(self.now+D('3.1833'),3,self.plant_hit,parent,attack,ratio,shot+1)
