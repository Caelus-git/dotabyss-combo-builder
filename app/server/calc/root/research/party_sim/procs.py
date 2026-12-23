"""Seeded trials for trigger opportunities on the Stage 2 clock."""
from collections import Counter, defaultdict
from draws import Draws
import re

from inputs import AQUA, BERISA, CHIHIRO, FLARE, PICO, check, number
from sources import model
import chardb

DIANA, VESPERA, MIL, WENDY, STEMIA = 1300010, 1300057, 1300024, 1300020, 1300058
# Source rows in crest_effects_all.csv. Matching by row avoids re-parsing trigger text.
TRIGGERS = {
    'crit': (36,57,70,115,126,236), 'next': (162,258), 'combo': (317,),
    'evade': (147,210,304), 'heal': (163,250), 'damage': (48,59,65,186,206,259,287,340),
    'deal': (283,), 'kill': (93,144,263,341), 'death': (68,122,131),
    'ally_passion': (360,), 'red': (351,),
}


def probability(a):
    levels = re.findall(r'Lv(\d+) ([\d.]+)%',a['trigger'])
    if levels:
        return float(dict(levels)[str(min(a['level'],int(levels[-1][0])))])/100
    match = re.search(r'발동 확률 ([\d.]+)%',a['trigger'])
    return float(match[1])/100 if match else 1


class Trials:
    track_healing = False

    def __init__(self,clock,seed):
        self.c = c = clock
        self.rng = Draws(seed,c.s.paired_draws)
        self.pico_rng = Draws(f'pico-charge/{seed}',c.s.paired_draws)
        self.observed = {(i,row) for _,i,row in c.s.proc_events}
        self.rates = {}
        # N3. September WeaponTypeAsset _attackContinuousCntMax, s30.
        self.combo_caps = {i:5 if w.x['stats']['weaponType']==1030 else 3
                           for i,w in c.w.items()}
        # s34: char_db combo_cap (에셋 확인) and combo_decay (코드 검수 완료, B09).
        self.combo_decay = {}
        self.combo_base = {}
        for i in c.w:
            base,cap,decay = chardb.combo(i) if c.s.db_values else (None,None,None)
            if cap is not None:
                self.combo_caps[i] = cap
            self.combo_decay[i] = float(decay) if decay is not None else .1
            # s35 (review §1.3): DB base rate (‰/1000, 에셋 확인) when allowed; blank keeps the template.
            if base is not None and c.s.combo_rule=='b09':
                self.combo_base[i] = float(base)
            elif c.s.combo_rule=='b09' and c.s.db_values:
                chardb.note((i,'combo_base_permille'),'연격 기본값 없음 · 템플릿 값')
        self.combo_caps.update(c.s.combo_caps)
        self.bind = defaultdict(list)
        self.counts = Counter()
        self.until = Counter()
        self.pending = set()
        self.over = {}
        for i,w in c.w.items():
            stats = w.x['stats']
            # Dynamic effects below replace the averaged terms in the legacy window.
            crit = 0 if i in (DIANA, CHIHIRO) else w.buffs['회심률']
            combo = {MIL:0,1300014:.208,AQUA:0}.get(i,w.buffs['연격률'])
            dodge = .05+.166+.041*len(c.p.back) if i==VESPERA else w.dodge
            gear = w.personal.get('crit',0) if c.out.owners.get(w.weapon['name'])==i else 0
            self.rates[i,'crit'] = stats['crit']+c.s.equipment_crit+crit+gear
            self.rates[i,'combo'] = self.combo_base.get(i,stats['combo'])+combo
            self.rates[i,'evade'] = dodge
            for k,rows in TRIGGERS.items():
                for row in rows:
                    if row in c.rows[i] or (row==351 and i==FLARE):
                        self.rates[i,row] = .854 if row==351 else probability(c.rows[i][row])
                        self.bind[i,k].append(row)
        for i,k,v in c.s.overrides:
            check((i,k) in self.rates and (i,k) not in self.over and 0<=number(v)<=1,'발동 확률')
            self.over[i,k] = float(v)

    def setup(self):
        c = self.c
        if not c.s.procs:
            return
        if c.s.front_hits:
            c.every(1/number(c.s.front_hits),self.incoming)
        if c.dynamic:
            return
        if c.s.kills is None:
            if c.s.enemy=='multi3':
                c.every(1,self.possible_kill)
        else:
            for t,i in c.s.kills:
                check(number(t)>=0 and i in c.m,'처치 시각과 담당')
                c.at(t,1,self.kill,i)

    def chance(self,i,key,raw=False):
        """raw=True (combo only): the uncapped total, for B09 sum-then-decay."""
        if (i,key) in self.over:
            return self.over[i,key]
        c = self.c
        p = self.rates[i,key]
        if key=='crit':
            if self.until[i,'crit']>c.now:
                p += .148 if i==DIANA else .20
            return model.critical(p,1)[0]
        if key=='combo':
            if i==MIL and c.m[i].held>=5:
                p += .35 if c.s.video_max_abilities else .308
            if i==AQUA:
                p += .008*c.m[i].held
            if self.until[i,'combo']>c.now:
                p += .20
            if self.until['wind']>c.now:
                p += .50
            if raw:
                return p
        return min(1,max(0,p))

    def trigger(self,i,k,*source):
        c = self.c
        for row in self.bind.get((i,k),()):
            if (i,row) in self.observed or (row==250 and self.counts[row]>=20):
                continue
            p = self.chance(i,row)
            key = (i,k,row) + c.event_key(*source)
            # Count attempts, not successes, when the proc grants another effect.
            index = c.ordinal('proc',*key) if c.separate else None
            if self.rng.random(*key)<p:
                self.counts[row] += 1
                c.emit('proc',i,row=row,rate=p,reason=k)
                with c.drawing('proc',*key,index):
                    c.proc(i,row)

    def incoming(self):
        c = self.c
        for i in c.p.front:
            index = c.ordinal('incoming',i) if c.s.indexed_rounds else None
            if c.present(i) and not any(j==i and number(t)==c.now for t,j,_ in c.s.damage):
                p = self.chance(i,'evade')
                with c.drawing('incoming',i,index if index is not None else c.ordinal('incoming',i)):
                    self.incoming_trial(i,p,index)

    def incoming_trial(self,i,p,index=None):
        c = self.c
        if self.rng.random(i,'evade',index=index)<p:
            c.emit('evade',i,rate=p)
            self.trigger(i,'evade')
        else:
            self.incoming_hit(i)

    def incoming_hit(self,i):
        self.trigger(i,'damage')

    def possible_kill(self):
        eligible = [i for i in self.c.active(self.c.field) if not self.c.w[i].book]
        attempt = self.c.ordinal('possible_kill')
        if eligible and self.rng.random('kill',*self.c.event_key(attempt))<self.c.s.kill_chance:
            self.kill(self.rng.choice(eligible,'killer',*self.c.event_key(attempt)),proxy=True,enemy=('proxy',attempt))
            if self.c.s.kill_attribution:
                self.enemy_death(('proxy',attempt))

    def kill(self,i,proxy=False,enemy=None):
        """proxy=True: the killer was not known and was drawn from the field (s36 E77/E139 flag)."""
        c = self.c
        if enemy is None and c.s.indexed_rounds:
            enemy = ('script',i,c.ordinal('kill',i))
        if not c.present(i):
            return
        if enemy is None:
            enemy = ('script',i,c.ordinal('kill',i))
        with c.drawing('death',enemy):
            self.kill_effects(i,proxy)

    def kill_effects(self,i,proxy):
        c = self.c
        # A crystal death has no personal kill, but still triggers party death effects.
        if i is not None:
            c.emit('kill',i,proxy=proxy)
            self.trigger(i,'kill')
        for j in c.active(c.p.ids):
            self.trigger(j,'death')
        if i in (BERISA,1300008):
            old=('4' if c.s.video_max_abilities else '2.5') if i==BERISA else '7.9'
            # s34: char_db 20387 / 20106 at the template tier and level
            c.percent(i,c.ability_value(i,20387 if i==BERISA else 20106,old),i)
        if PICO in c.m and (not c.modern or self.pico_rng.random(*c.event_key(PICO,'death'))<.25):
            c.percent(PICO,c.ability_value(PICO,20003,'7.9'),PICO)
        for gear,owner in c.out.owners.items():
            if gear=='鳳翼の神弓' and i is not None and owner==i and self.rng.random(i,gear,*c.event_key())<.02:
                if c.s.kill_attribution and proxy:
                    c.emit('kill_unattributed',i,gear=gear)  # E77: the wearer's own kill only
                    continue
                for j in c.p.back:
                    c.grant(i,j,'정열',1,gear)
            if gear=='碧光のツルハシ' and not c.s.kill_attribution and c.present(owner) and self.rng.random(owner,'pickaxe',*c.event_key())<.01:
                for j in c.p.front:
                    c.grant(owner,j,'충격',1,gear)

    def enemy_death(self,enemy=None):
        """s36 E139: 碧光のツルハシ on any enemy death, whoever (or nobody) killed it."""
        c = self.c
        owner = c.out.owners.get('碧光のツルハシ')
        if owner is None or not c.present(owner):
            return
        if c.s.review43:
            with c.drawing('death',enemy,owner,'pickaxe'):
                self.pickaxe(owner,('death',enemy))
        else:
            self.pickaxe(owner,c.event_key(enemy))

    def pickaxe(self,owner,event):
        c = self.c
        if self.rng.random(owner,'pickaxe',*event)<.01:
            for j in c.p.front:
                c.grant(owner,j,'충격',1,'碧光のツルハシ')

    def heal(self,i,targets):
        for j in self.c.active(targets):
            self.c.emit('heal_received',j,source=i)
            self.trigger(j,'heal',i)

    def hit(self,i,ev):
        c = self.c
        normal = ev.kind=='normal'
        forced = ev.kind=='fc_attack'
        w = c.w[i]
        if normal and w.book:
            group = c.active(c.field)
            if group:
                self.heal(i,group if i==MIL and ev.details['enhanced'] else [self.rng.choice(group,i,'heal_target',*c.event_key())])
            return
        if not normal:
            if i in (MIL,1300018):
                self.heal(i,c.field)
            elif i==STEMIA and c.active(c.field):
                self.heal(i,[c.top(c.active(c.field))])
            elif i==VESPERA or (i==WENDY and forced):
                self.heal(i,[i])
            if 'ダメージ' not in w.action:
                return
        if normal and i==WENDY and ev.details.get('after_crit'):
            self.heal(i,[i])
        p = self.chance(i,'crit')
        if self.rng.random(i,'crit',ev.kind,*c.event_key())<p:
            c.emit('crit',i,rate=p,action=ev.kind)
            self.trigger(i,'crit')
            if (i,'next') in self.bind:
                self.pending.add(i)
        self.trigger(i,'deal')

    def followup(self,i,n):
        # N3. One trial at normal end. No recursive attack.
        c=self.c
        if n>=self.combo_caps[i]:
            return False
        if self.c.s.combo_rule=='b09':
            # B09: p = max(0, total combo rate - accumulated decay); success when draw < p
            rate=min(1,max(0,self.chance(i,'combo',raw=True)-self.combo_decay.get(i,.1)*n))
        else:
            rate=max(0,self.chance(i,'combo')-self.combo_decay.get(i,.1)*n)
        if not self.succeeds(rate,i,n):
            return False
        c.emit('combo',i,extra=n+1,rate=rate)
        self.trigger(i,'combo',n,c.action_index[i,'normal'])
        if i==CHIHIRO:
            self.until[i,'crit']=c.now+number(12.9)
        return True

    def succeeds(self,rate,i=None,n=0):
        """B09 Range(0,1000) < p‰ (s36 combo_permille); else the s35 float comparison."""
        r = self.rng.random(i,'combo',n,*self.c.event_key(self.c.action_index[i,'normal']))
        if self.c.s.combo_permille and self.c.s.combo_rule=='b09':
            return int(r*1000) < round(rate*1000)
        return r < rate

    def extra(self,i):
        c = self.c
        cap = self.combo_caps[i]
        b09 = c.s.combo_rule=='b09'
        p = self.chance(i,'combo',raw=b09)
        for n in range(cap):
            rate = max(0,p-n*model.TIME['comboDecay'])
            if b09:
                rate = min(1,rate)
            if not self.succeeds(rate,i,n):
                break
            c.emit('combo',i,extra=n+1,rate=rate)
            self.trigger(i,'combo',n,c.action_index[i,'normal'])
            if i==CHIHIRO:
                self.until[i,'crit'] = c.now+number(12.9)
            if c.s.extra_actions:
                c.normal(i,extra=True)
            else:
                c.hits_for(i,c.emit('extra_hit',i,extra=n+1))

