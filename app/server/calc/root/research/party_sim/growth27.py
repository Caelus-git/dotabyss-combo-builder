"""Opt-in 4돌 reference for the five s26 P/S teams. Never mutates an app template."""
from copy import copy
from math import floor
from decimal import Decimal as D
from functools import lru_cache
import json

from sources import model as E, data
from combat import (Fight, Options, GRADIA, WISTERIA, ELEKTRA, DIANA, LUCITA, WENDY, MIL,
                    CHRISTY, HALEY, BERISA, STEMIA, ALBA, number)
from party_sim import MELISSA

SSR = {GRADIA,WISTERIA,ELEKTRA,DIANA,LUCITA,WENDY,MIL,CHRISTY,MELISSA,HALEY,
       BERISA,STEMIA,ALBA}
OTHER = {1100012,1200005,1200012,1200019}


@lru_cache(maxsize=1)
def snapshot():
    def read(file):
        return json.loads(file.read_text(encoding='utf-8-sig'))
    chars=read(E.DC_ROOT/'generated/characters.json')['characters']
    prep=E.PROJECT/'app/data_prep/out'
    return ({c['id']:c for c in chars},
            {c['id']:c['crest'] for c in read(prep/'characters.json')['characters']},
            read(prep/'crest_effects.json'))


@lru_cache(maxsize=None)
def grown(i, awaken):
    # Reuse the verified targeting and weapon assignment. Select actual Lv5 hit vectors.
    original=data().template(i)
    if i in OTHER:
        assert original.x['basis']['stage']==4
        return original
    if i not in SSR:
        raise ValueError(f's27 P/S 비교 대상 밖 {i}')
    masters,crests,rows=snapshot()
    c=masters[i]
    g=next(r for r in c['progression'] if r['stage']==4)
    assert g['action_skill_level']==5 and set(g['ability_awakening_tiers'].values())=={2}
    w=copy(original)
    w.x=x=dict(original.x)
    w.buffs={k:original.buffs[k] for k in ('회심률','연격률')}
    for k in ('action','force_chain'):
        spec=c['skills'][k]
        body=spec['master']['description_template']
        fx=spec['levels']['5']['effects']
        text=E.display_text(body,fx).replace('％','%')
        if k=='action':
            w.action=text
            if x['attack']:
                attack=E.damage(body,fx)[1]
                assert len(attack['values'])==len(x['attack']['values'])
                x['attack']=dict(x['attack'],values=attack['values'],level=5)
        else:
            w.chain=text
            fc=E.fc_damage_changes(body,fx)
            assert [r['condition'] for r in fc]==[r['condition'] for r in x['fcChanges']]
            x['fcChanges']=fc
    # Only the two MIL supplies (181/182) are needed. Row 183 is an ATK
    # condition whose Lv1 tier-1 fragment differs at tier 2. Check it separately.
    if i==MIL:
        assert all(r['수량']==[2]*10 for r in rows if r['row'] in (181,182))
    elif awaken:
        x['crestSupply']=E.read_crest(c,crests[i],[r for r in rows if r['id']==i],4,5)
    if not awaken:
        x['basis']=dict(x['basis'],skillLevel=5,label='스킬만 Lv5')
        return w
    x['basis']=dict(x['basis'],stage=4,label='4돌',skillLevel=5,
                    abilityTiers=g['ability_awakening_tiers'])
    levels=[E.ability_row(a,2) for a in c['abilities']]
    assert all(r['level']==7 for r in levels)
    x['abilityLevels']=[dict(old,tier=2,text=r['description'],extra=r['awakening_description'])
                        for old,r in zip(x['abilityLevels'],levels,strict=True)]
    w.abilities=' / '.join(r[field] for r in levels for field in
                           ('description','awakening_description'))
    w.abilities=w.abilities.replace('{','').replace('}','').replace('％','%')
    if i in (WISTERIA,DIANA,ALBA):
        w.buffs['연격률']=.191
    if i==LUCITA:
        w.buffs['회심률']=.191
    return w


class FourBreak(Fight):
    """Lv5 skills plus tier 2 abilities. SkillsOnly isolates the Lv5 component."""
    awaken=True
    mil_charge=True
    initial_trance=3

    def __init__(self,p,s,seed=0,opt=Options()):
        if p.assist_fc or p.front_fc or s.mil_growth:
            raise ValueError('s27 기본 P/S 전용')
        super().__init__(p,s,seed,opt)

    def init_timers(self):
        self.w={i:grown(i,self.awaken) for i in self.w}
        super().init_timers()

    def setup(self):
        if self.awaken:
            if BERISA in self.m:
                self.trance=self.initial_trance
            # 10067 is already read by Clock from the upgraded description.
            if self.mil_charge:
                self.growth=D(7)  # 10066, for the heal proc only
            else:
                self.passive[MIL]=D(0)
        super().setup()
        if self.awaken:
            # Existing tier 1 ATK is included in PASSIVE. Top up only the difference.
            for i in self.m:
                if i in (GRADIA,WISTERIA,DIANA,LUCITA,WENDY,CHRISTY,HALEY,BERISA):
                    self.give([i],10,'tier2',.045)
                elif i in (ALBA,STEMIA,MELISSA):
                    self.give([i],10,'tier2',.095)
                if i in (WENDY,ELEKTRA):
                    self.give([i],32,'tier2',.112 if i==WENDY else .237)

    def atk(self,i):
        if self.awaken and i==MIL and self.m[i].held>=5:
            # 10065, no change to max-HP based healing.
            def a(k):
                return self.fx.get(self.now,i,k)
            return max(1,floor((self.base[i]+a(12)-a(13))*
                (1+a(10)-a(11)+a(14)+.285)*(1+a('secondary'))+1e-9))
        return super().atk(i)

    def percent(self,i,pct,source,*,skill=False):
        if source==MELISSA and skill:
            pct='6.8'
        elif source==STEMIA and skill:
            pct='8.6'
        elif source==CHRISTY and pct=='8.9':
            pct='13.1'
        elif self.awaken and source==BERISA and pct=='2.5':
            pct=4
        super().percent(i,pct,source,skill=skill)

    def eff_buff(self,i,j,percent,duration,name):
        if name=='stemia':
            percent='17.6'
        super().eff_buff(i,j,percent,duration,name)

    def skill(self,i,fc,held,qualified,*,event=None):
        super().skill(i,fc,held,qualified,event=event)
        if fc and i==DIANA and not self.timing16_enabled(i):
            self.diana_growth_rate(i)

    def diana_growth_rate(self,i):
        # CombatTrials adds the original .148 over this same window.
        self.give([i],30,'diana_lv5',.069,15)

    def chain_rate(self,i):
        super().chain_rate(i)
        if i==DIANA and self.timing16_enabled(i):
            self.diana_growth_rate(i)

    def after_skill(self,i,fc,a,targets):
        if i==BERISA:
            if self.s.procs:
                for n in targets:
                    if self.combat_rng.random(i,'burn',fc,self.enemy_key(n),*self.event_key())<.74:
                        self.give([self.names[n]],'burn',i,1,26.2 if fc and a['held']>=5 else 15)
        elif i==ALBA:
            self.give([i],'once',i,.88)
        elif i==MIL:
            self.healing(i,self.field,number(self.opt.heal)*D('1.848'),area=True)
        elif i==STEMIA and 'target' in a:
            j=a['target']
            self.healing(i,[j],number(self.opt.heal)*D('.5'))
            self.give([j],10,i,.176,20)
            if fc and a['held']>=5:
                self.give([j],140,i,.352,20)
        else:
            super().after_skill(i,fc,a,targets)

    def cannon(self):
        if self.now<self.cannon_end:
            self.deal(LUCITA,'extra',self.live[:1],(self.opt.cannon_power,),1,'cannon',.704+.125)
            self.at(self.now+number(self.opt.cannon_interval),3,self.cannon)


class SkillsOnly(FourBreak):
    awaken=False


class NoBackOpening(FourBreak):
    # Ablation of 10094/10100 only. Wendy and assist openings are held fixed.
    def supply(self,i,row):
        if (i,row) not in ((ELEKTRA,108),(DIANA,117)):
            super().supply(i,row)


class NoMilCharge(FourBreak):
    mil_charge=False


class NoTrance(FourBreak):
    initial_trance=0


class NoPeriodicPassion(FourBreak):
    def supply(self,i,row):
        if row not in (99,104,138,256,311,335):
            super().supply(i,row)


def growth_engine(option):
    return {'current':Fight,'skills':SkillsOnly,'full':FourBreak,'no_open':NoBackOpening,
            'no_mil':NoMilCharge,'no_trance':NoTrance,'no_period':NoPeriodicPassion}[option]
