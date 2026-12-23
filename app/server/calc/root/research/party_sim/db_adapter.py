"""Profile-bound diagnostic adapter for detect.engine. Never feeds partial scores into search."""
import json
from dataclasses import asdict,dataclass,is_dataclass,replace

import boss_scenario as bs
import combat
from inputs import DefaultCrit
from db_engine import prepare
from copy import deepcopy
from profiles import Account,participants,require,resolve,digest,version
from db_geometry import snapshot
from gear_runtime import OWNABLE,TICKED,canonical,holder_options,tracked_items


def basis_key(value):
    fields = asdict(value) if is_dataclass(value) else vars(value)
    return json.dumps(fields,sort_keys=True,separators=(',',':'),allow_nan=False)


def crit_override(s):
    return None if isinstance(s.equipment_crit,DefaultCrit) else s.equipment_crit


@dataclass(frozen=True)
class EngineAdapter:
    engine: object
    ref: Account
    weak: tuple | None = None
    db_enemy_traits: tuple | None = None
    db_humena_dodge: bool | None = None
    db_nina_dodge: bool | None = None
    db_vespera_shock: bool | None = None
    db_vespera_crit: bool | None = None
    db_vespera_staff: bool | None = None
    db_entry_cleanse: bool | None = None
    db_fc_place: str | None = None
    db_update_hz: int | None = None
    # db_fc_place has no off value here, only Scenario(db_fc_place=None) switches it off.
    # None = not given, the Scenario default stays (db_incoming: db_contract.INCOMING). Off: db_armor=(), db_building=0, db_incoming=(), db_end_window=0, flags False.
    db_pre_battle_shift: float | None = None
    db_armor: tuple | None = None
    db_building: int | None = None
    db_boss_buffs: bool | None = None
    db_incoming: tuple | None = None
    db_standing: str | None = None
    db_heal_follow: bool | None = None
    db_end_window: float | None = None
    strikes: tuple = ()
    tracked_gear: tuple = OWNABLE        # owned items out of gear_runtime.TRACKED and OWNABLE. Default: none of the single copies

    def overrides(self):
        return {k:v for k,v in vars(self).items() if k not in ('engine','ref','strikes','tracked_gear') and v is not None}

    def configure(self,s,**kwargs):
        return replace(s,db_effects=True,profile_ref=self.ref,equipment_crit=crit_override(s),
                       **self.overrides(),**kwargs)

    def scheduled(self,f):
        if self.strikes:
            f.schedule_strikes(self.strikes)
        return f

    def build(self,team,basis,k,end,seed):
        return self.scheduled(bs.BossFight(self.party(team),self.boss_card(basis,end),seed,
                             bs.PATTERNS[k],bs.Assumptions(),combat.Options(area_count=basis.area)))

    def roster(self):
        return tuple((p.id,p.row,p.stage,p.skill,p.digest) for p in resolve(self.ref).values())

    def namespace(self):
        # An external result cache must never alias an OFF, diagnostic or old engine run.
        return digest('s6b.unranked',self.overrides(),self.strikes,tracked_items(self.tracked_gear),version(),getattr(self.engine,'VERSION',None),
                      self.ref.digest,self.roster(),snapshot().digest)

    def record(self,team,basis,k,end,seed,cache,previous=None):
        fight = self.build(team,basis,k,end,seed)
        key = digest(self.namespace(),basis_key(basis),k,end,seed,fight.key)
        row = previous if previous is not None else cache.get(key)
        if row is not None:
            require(isinstance(row,dict) and row.get('key')==key and
                    row.get('fight')==fight.key and row.get('rankable') is False and
                    row.get('checksum')==self.checksum(key,row),
                    'incompatible diagnostic resume')
        else:
            result = fight.finish()
            issues = [repr(issue) for issue in result.issues]
            amount = result.totals['boss']
            equipment = json.dumps((result.gear_policy,result.timeline.equipment_inputs,result.gear_coverage),
                                   ensure_ascii=False,separators=(',',':'))
            row = dict(key=key,fight=result.cache_key,rankable=False,boss=amount,issues=issues,
                       total=result.totals['total'],protection=json.loads(json.dumps(result.protection)),
                       diagnostics=list(map(repr,result.diagnostics)),equipment=equipment,
                       lost=None if result.lost is None else float(result.lost))
            row['checksum'] = self.checksum(key,row)
        cache[key] = deepcopy(row)
        return deepcopy(row)

    @staticmethod
    def checksum(key,row):
        return digest(key,json.dumps({k:v for k,v in row.items() if k!='checksum'},sort_keys=True))

    def party(self,team):
        p,_ = prepare(team,self.ref,self.tracked_gear)
        require({canonical(n) for n,_ in p.holders or ()}.intersection(TICKED)<=set(self.tracked_gear),'tracked gear not ticked')
        if team.wind:
            require(p.front_fc==participants(self.ref,p.ids,'front'),'front eligibility drift')
        return p

    def holder_options(self,team,basis,end=0):
        """Holder lists worth comparing by fights, the automatic one first. Set one as team.holders."""
        p,s = self.party(team),self.boss_card(basis,end)
        profiles = resolve(self.ref)
        return holder_options(p,s,{i:profiles[i] for i in p.ids},bs.PATTERNS[0])

    def scenario(self,basis):
        s,opt = self.engine.scenario(basis)
        return self.configure(s),opt

    def sample(self,job):
        team,basis,start,end = job
        p = self.party(team)
        s,opt = self.scenario(basis)
        return tuple(self.scheduled(combat.Fight(p,s,seed,opt)).finish() for seed in range(start,end))

    def boss_card(self,basis,end):
        require(basis.defense in (20,27,33),'SP46 DEF must be 20, 27 or 33')
        s = self.engine.boss_card(basis,end)
        return self.configure(s,defense=basis.defense)

    def boss_fight(self,team,basis,k,end,seed):
        return self.build(team,basis,k,end,seed).finish()

    def replay(self,team,basis,k,end,seed,expected):
        fight = self.build(team,basis,k,end,seed)
        require(expected is None or expected==fight.key,'stale replay')
        return fight.finish()
