"""Crystal-first party search. See STEP1_KO.md. No writes to the simulator."""
from __future__ import annotations

import csv
import hashlib
import json
import multiprocessing
import os
import shutil
import tempfile
import threading
import uuid
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, fields, replace
from decimal import Decimal as D
from functools import lru_cache
from itertools import combinations, permutations
from math import sqrt
from pathlib import Path
from statistics import fmean, stdev
from time import monotonic, perf_counter, sleep
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
RESEARCH = next(p for p in HERE.parents if (p/'party_sim').is_dir())
DETECT = RESEARCH/'detect'
ROOT = DETECT.parents[1]
# Default: party_sim next to detect/. ABYSS_PARTY_SIM = another folder (absolute, or a name inside research/).
SIM = (RESEARCH / (os.environ.get('ABYSS_PARTY_SIM') or 'party_sim')).resolve()
DB = DETECT.parent / 'char_db/db/builder_chars.csv'
CONFIG = ROOT / 'app/tools/config'
sys.dont_write_bytecode = True
sys.path.insert(0, str(SIM))
import random
import combat
import boss_scenario as bsc
import spatial
import db_contract
import main_rules
import profiles
from db_adapter import EngineAdapter
from review_matrix import equal_pool
from inputs import AQUA, BERISA, CHIHIRO, FLARE, Party, Scenario

GEMS = ('붕괴', '허공')
GUIDES = {'붕괴': ('guideP', 'P 샤논', 'P 스테미아', 'P 아야메'),
          '허공': ('guideS', 'S 에멜다', 'S 알바')}
LENGTHS = (60, 120, 180)
TAPS = {'붕괴': 'pair', '허공': 'tap'}
BUDGET = {'idle': (21, 61, 201), 'manual': (11, 31, 101)}
SMOKE = (1, 3, 5)
BUFFERS = {'힐러', '보조 힐러', '서포터', '프론트 지원', '상태이상 해제', '토템', '버퍼'}
DEBUFFERS = {'방어력 감소', '공격력 감소', '디버퍼'}
ROLE_ORDER = ('buffer','debuffer','unknown','dealer')
DIFFICULT = {1300033, 1300055}
LAYOUTS = ((1,6), (2,5))
TANKS = ('퓨어탱', '탱커', '탱포터')
PARTNERS = (1200006, 1300042, 1300012, 1300025, 1300043, 1300053, 1300057, 1300064)
TIE_PERCENT = 0.5


# ---------------------------------------------------------------- S7: one run = one configuration
SEED_RULES = {'off':'shared-v1', 'on':'rotated12-v1'}
LINE_SCALES = (.5,1,2)
# What EngineAdapter passes on into the Scenario. strikes and db_break_mana belong to replays of real battles.
SWITCHES = tuple(f.name for f in fields(EngineAdapter) if f.name not in ('engine','ref','strikes','db_break_mana','tracked_gear'))
# Unique items that the user ticks: TRACKED one copy each, the holder is compared by fights. OWNABLE a tick means as many
# copies as the recommendation hands out, without it nobody holds one. Everybody owns the rest of the default pool.
TRACKED = dict(bow='漆黒の弓',dress='漆黒のドレス',greatsword='怨魔の大剣',knuckle='深蝕のナックル',deepbow='深蝕の弓',
               blaster='エーテルノヴァブラスター')
OWNABLE = dict(sword='覇光の剣',deeprifle='深蝕のライフル',rifle='漆黒のライフル',deeptome='深蝕の魔導書',deeppickaxe='深蝕のツルハシ')
TICKED = {**TRACKED,**OWNABLE}


def gear_argument(words):
    """Command line: nothing, none, all or a list of codes."""
    return owned_gear({'none':(),'all':tuple(TICKED)}.get(words[0],words)) if words else None


def owned_gear(items):
    """Names or codes of TICKED -> names in the order of the list. None stays None = the simulator's own default: none of
    TRACKED, all of OWNABLE."""
    if items is None:
        return None
    names = {TICKED.get(x,x) for x in items}
    if isinstance(items,str) or not names<=set(TICKED.values()):
        raise ValueError('보유 장비는 '+', '.join(TICKED)+' 중에서 고르세요.')
    return tuple(n for n in TICKED.values() if n in names)


def check_duty(n):
    if type(n) is not int or n not in (0,1,2):
        raise ValueError('마나역 의무 수는 0·1·2')


CHARGER_SETS = 'few', 'all'     # which charger combinations get a start of their own, see charger_sets
# ON cards: 'main' = main_rules.main_card, the only place where the rules after s6d4 are written.
# 's6d4' = without any of them, for the comparison with the engine before.
RULES = 'main', 's6d4'
# Every Scenario field in which main_card differs from boss_scenario.card. A field missing here stops the run: ruled_fields.
# The generic stage has no boss pattern and its enemies never attack: it takes the rules that belong to a member. The
# simulator reads the others in pattern fights only (db_engine.construct, incoming.py), there they would change nothing.
# Miasma level of every main card, the generic stage and OFF included, and the only place that says so: 0 = none,
# 1 = mana of kills and assault breaks halved, 2 = natural mana too (skill_runtime.MIASMA_LEVEL).
# main_card's own value is 2. It is part of every key: run_key, fingerprint, and the context of a ledger.
MIASMA = 0
SET_BY_ADAPTER = ('db_effects','equipment_crit','profile_ref')
MEMBER_RULES = ('gear2','bond','heal_atk','crest_stats')
PATTERN_RULES = ('main_group','late_death','kill_mana','main_heart','add_seat','cast_safe','hit_rules','burn_hurt')
# Two rules are lists of parts, inputs.FOE_RULES and inputs.AIMS: the generic stage takes the parts of a member and of what he does to
# an enemy that stands there. Checked with b8/ and b10/generic_parts.py: each of these changes such fights, none of the others does.
MEMBER_PARTS = dict(foe_rules=('stone','loss','hp_link','statue'),aim_rules=('late_branch','flight','servants'))
PATTERN_PARTS = dict(foe_rules=('weaken','frozen','star','taunt'),
                     aim_rules=('clip_box','ally_box','far_adds','near_once','member_hate','newborn','last_two','add_heal','sniper',
                                'flyer','plant_box','aerial','cut_first','search_all','fly_hate'))


@dataclass(frozen=True)
class Run:
    """Everything besides team, basis and draws that reaches a fight. One per worker pool.
    account: profiles.Account of the usable owned members (ON only).
    charger_duty decides no fight, only which teams the search may form (see Formation). It is part of every key,
    like charger_sets, which decides where the search starts."""
    effects: str = 'off'
    account: object = None
    line_scale: float = 1
    switches: tuple = ()
    charger_duty: int = 2
    charger_sets: str = 'few'
    gear: tuple | None = None       # owned ones of TICKED, see owned_gear
    rules: str = 'main'             # one of RULES, ON only

    def __post_init__(self):
        if self.gear is not None and (not self.on or self.gear!=owned_gear(self.gear)):
            raise ValueError('gear는 ON에서만, owned_gear()의 순서로')
        if self.effects not in SEED_RULES:
            raise ValueError("effects는 'on' 또는 'off'")
        if type(self.line_scale) not in (int,float) or self.line_scale not in LINE_SCALES:
            raise ValueError('line_scale은 0.5·1·2 중 하나')
        if not set(dict(self.switches))<=set(SWITCHES) or (self.switches and not self.on):
            raise ValueError('switches는 ON의 '+', '.join(SWITCHES))
        if None in dict(self.switches).values():        # EngineAdapter reads None as "not given"
            raise ValueError('switches의 None은 무시되므로 받지 않아요. 끄는 값을 적으세요.')
        check_duty(self.charger_duty)
        if self.charger_sets not in CHARGER_SETS:
            raise ValueError("charger_sets는 'few' 또는 'all'")
        if self.rules not in RULES:
            raise ValueError("rules는 'main' 또는 's6d4'")

    @property
    def on(self):
        return self.effects=='on'

    @property
    def cfg(self):
        base = bsc.Assumptions()
        return base if self.line_scale==1 else replace(base,line=int(base.line*self.line_scale))


_gear, _run, _adapter = None, Run(), None    # of this process, set by init_worker
# A simulator that replaces the Python fights of ON runs (rust_sim) goes here. ABYSS_NATIVE = its folder: every process
# that imports this module then attaches it at the end of the file, workers included. It needs
#   name, files              text for keys, and every file its results depend on
#   generic_rows(job)        job = (team, basis, first seed, end seed)  -> one row per seed, as generic_rows below
#   pattern_rows(job)        job = (team, basis, ((pattern, end, fight seed), ...)) -> as pattern_rows below
#   reference(kind, job)     reference_rows below
# and must honour the current Run (account, switches, cfg.line). audit() and inspect() stay on Python on purpose.
#   fallback, fights         {reason: fights handed back to Python} and all fights, of this process so far
BACKEND = None
NATIVE = os.environ.get('ABYSS_NATIVE')
if NATIVE:
    sys.path.insert(0,NATIVE)
    import engine_backend


def backend(run=None):
    """The attached simulator, None = Python. OFF runs are always fought by Python."""
    return BACKEND if (run or _run).on else None


def backend_name(run):
    return 'python' if backend(run) is None else BACKEND.name


def fight_seed(k,end,vote):
    """ON: vote s of pattern k at end e fights seed 12*s + 6*e + k, so its twelve fights are independent draws.
    Teams are still paired: the same (pattern, end, vote) is the same seed for everybody."""
    return 12*vote + PATTERN_COUNT*end + k if _run.on else vote


@lru_cache(None)
def skill_text():
    import chardb
    with DB.with_name('action.csv').open(encoding='utf-8-sig', newline='') as f:
        return {(int(r['character_id']), r['context_index']): r['description']
                for r in csv.DictReader(f) if r['status'] in chardb.ALLOWED}


@dataclass(frozen=True)
class Role:
    fc: str
    damage: str | None
    support: bool


def classify(member, roles):
    damage = ('광역' if roles & {'범위딜','전체공격'} else
              '단일' if '단일딜' in roles else None)
    fc = ('buffer' if roles & BUFFERS else 'debuffer' if roles & DEBUFFERS else
          'dealer' if damage else 'unknown')
    if '딜포터' in roles:
        action = skill_text().get((member,'0'), '')
        chain = skill_text().get((member,'1'), '')
        if 'DAMAGE_PERCENT' in action:
            if '敵1体' in action:
                damage = '단일'
            elif '敵全体' in action or '範囲内' in action:
                damage = '광역'
        if '味方' in chain and 'UP' in chain:
            fc = 'buffer'
        elif 'ABNORMAL.' in chain or 'DOWN' in chain:
            fc = 'debuffer'
        elif 'DAMAGE_PERCENT' in chain:
            fc = 'dealer'
    return Role(fc, damage, bool(roles & (BUFFERS | DEBUFFERS | {'딜포터'})))


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


@lru_cache(None)
def roster():
    limit = csv.field_size_limit(1 << 27)
    try:
        with DB.open(encoding='utf-8-sig', newline='') as f:
            return {int(r['character_id']): r['name_ko'] or r['name_ja'] for r in csv.DictReader(f)}
    finally:
        csv.field_size_limit(limit)


@dataclass(frozen=True)
class Team:
    crystal: str
    front: tuple
    back: tuple
    assist: tuple
    wind: bool = False

    @property
    def ids(self):
        return self.front + self.back + self.assist

    def gems(self):
        # Lightweight Party interface for the public s41 length_verdict.
        return dict(front='열풍' if self.wind else None,back=self.crystal,assist=None)

    def slot(self, lane, k, new):
        seq = getattr(self, lane)
        return replace(self, **{lane: seq[:k] + (new,) + seq[k+1:]})

    def swap(self, i, j):
        return self.slot('back', i, self.back[j]).slot('back', j, self.back[i])


@dataclass(frozen=True)
class HeldTeam(Team):
    """A finalist with explicit holders ((item, member), ...) of all its items. The simulator reads the attribute.
    Never the base of a new team, never shown, never sent through BossCache.ensure (the fight ledger has no
    place for holders)."""
    holders: tuple = ()


def dependencies():
    """Inputs read by sources, including lazy profile/equipment loading."""
    from dc_root import DC_ROOT
    research = RESEARCH
    paths = {Path(m.__file__).resolve() for m in list(sys.modules.values())
             if getattr(m,'__file__',None) and Path(m.__file__).parent in (SIM,CONFIG.parent)}
    paths.update([Path(__file__).resolve(),*SIM.glob('*.json'),
                  research/'equipment/sheet_recommendations.csv',
                  research/'ssr_pool/SSR_STANDARD_LIMITED_20261214.csv',
                  DC_ROOT/'source/derived/master_all.json',DC_ROOT/'generated/character_details.json',
                  DC_ROOT/'generated/characters.json'])
    paths.update(CONFIG.glob('*.json'))
    paths.update((ROOT/'app/data_prep/out').glob('*.json'))
    paths.update(DB.parent.glob('*.csv'))
    # ON loads these lazily, during the first fight.
    paths.add(DB.with_name('manifest.json'))
    paths.update(SIM.glob('db_*.csv'))
    paths.update(p for p in SIM.glob('*.py') if not p.name.startswith('test_'))
    for name in ('ability_action_patterns','charge_points_prefab','crystal_timelines',
                 'flow_trees','normal_timelines','skill_timelines'):
        paths.add(research/'system_verified/dc_asset_extract'/(name+'.csv'))
    return sorted(paths)


INPUT_FILES = dependencies() + ([Path(f) for f in engine_backend.FILES if f.exists()] if NATIVE else [])


def fingerprint():
    out = {}
    for p in INPUT_FILES:
        key = str(p.relative_to(ROOT) if p.is_relative_to(ROOT) else p)
        with p.open('rb') as stream:
            out[key] = hashlib.file_digest(stream,'sha256').hexdigest()
    return out


VERSION = fingerprint()


def helper():
    for name in ('length_verdict','win_rate_verdict'):
        fn = getattr(combat,name,None)
        if callable(fn):
            return fn
    return None


def features():
    switches = ('paired_draws','heal_handover','ayame_clip')
    return {key:True for key in switches if key in Scenario.__dataclass_fields__}


MAX_WORKERS = 12  # user 12/19: keep the 16-thread PC usable (CPU <= ~90%), all runs together


def lower_priority():
    """BelowNormal priority for long runs (user 12/19). Windows only; elsewhere nice +5."""
    try:
        if sys.platform == 'win32':
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(-1), 0x4000)
        else:
            import os
            os.nice(5)
    except Exception:
        pass


def make_adapter(run):
    """The simulator's adapter for one ON run. It must know tracked_gear before a tick of the user may count."""
    kw = dict(run.switches)
    if run.gear is not None:
        if not {f.name for f in fields(EngineAdapter)}>={'tracked_gear'} or not hasattr(EngineAdapter,'holder_options'):
            raise ValueError('이 시뮬레이터는 보유 유니크 장비 입력(tracked_gear)을 받지 않아요.')
        kw['tracked_gear'] = run.gear
    return EngineAdapter(OnCards(run.rules),run.account,**kw)


def worker_args(run, equipment=None):
    """initargs of init_worker. The last one is what this process says about the run, every worker compares."""
    return VERSION, equipment, run, (run.effects,backend_name(run))


def die_with_parent():
    """In a pool worker: exit when the parent ends. A Windows worker holds both ends of its job pipe and would
    otherwise wait for ever after a killed parent. Does nothing in the main process."""
    parent = multiprocessing.parent_process()
    if parent is not None and not any(t.name=='parent-watch' for t in threading.enumerate()):
        threading.Thread(target=lambda: (parent.join(),os._exit(1)),daemon=True,name='parent-watch').start()


def init_worker(version, equipment, run, parent):
    """Call with worker_args(). No default for run: a forgotten one would silently mean OFF."""
    global _gear, _run, _adapter
    die_with_parent()
    lower_priority()
    if VERSION != version:
        raise RuntimeError('시뮬레이터가 작업자 시작 중 변경됐어요. 다시 실행하세요.')
    if tuple(parent) != (run.effects,backend_name(run)):
        raise RuntimeError(f'부모와 작업자의 효과 방식·계산 방식이 달라요: {parent} / {(run.effects,backend_name(run))}')
    party.cache_clear()
    from sources import data
    data()  # lru_cache in sources, once per process
    _gear, _run, _adapter = equipment, run, None
    fight_scenario.cache_clear()
    if run.on:
        if equipment is not None:
            raise ValueError(EQUIPMENT_REFUSED)
        if run.account is not None:
            _adapter = make_adapter(run)
            profiles.resolve(run.account)


def metadata():
    from sources import data
    return {i:(v.get('position'), v.get('roles',[]), v.get('tags',[])) for i,v in data().chars.items()}


def inventory():
    import asset_times
    from sources import data
    meta = metadata()
    capable = set()
    for i in meta:
        if i not in asset_times.CHAIN or (i,0) not in spatial.SKILLS:
            continue
        try:
            unit = data().template(i)
            if unit.stats and unit.x['basis']:
                capable.add(i)
        except (AttributeError, KeyError, ValueError, TypeError):
            continue
    if _run.on:
        capable = {i for i in capable if on_profile(i,0) and on_profile(i)}
    return meta, capable


EQUIPMENT_REFUSED = ('ON의 장비는 equipment가 아니라 보유한 유니크 장비 목록(gear, --gear)으로 정해요. '
                     '나머지 장비는 기본 구성을 씁니다.')


def on_profile(i,stage=None):
    """True when the ON tables hold this member at this breakthrough (None = its default one)."""
    try:
        return bool(profiles.profile(i,profiles.default_stage(i) if stage is None else stage))
    except (KeyError,ValueError,TypeError):
        return False


MANA_SECONDS, MANA_LEAST = 60, 4


@lru_cache(None)
def own_mana(i):
    """Mana that the member's own abilities give within the first MANA_SECONDS, at the training levels of the
    simulator. Triggers: battle start and own timer, neither needs the FC. An assist with MANA_LEAST or more
    counts as a charger in Formation, whatever the role table says."""
    if not on_profile(i):
        return D(0)
    total = D(0)
    for node in (n for slot in profiles.profile(i,profiles.default_stage(i)).slots for n in slot.links):
        times = (1 if node.trigger in (('GameStart',),('StartBattle',)) else
                 1000*MANA_SECONDS//node.period if node.trigger==('Duration',) and node.period else 0)
        if node.status=='supported' and not node.conditions:
            total += times*sum(value for kind,value in node.outputs if kind=='mana')
    return total


@lru_cache(None)
def gives_periodically(i):
    """A charger that keeps giving mana, against one that gives it at the start of the battle."""
    return any(node.trigger==('Duration',) and node.period and any(kind=='mana' for kind,_ in node.outputs)
               for slot in profiles.profile(i,profiles.default_stage(i)).slots for node in slot.links)


def charger_sets(mana, which='few'):
    """Charger combinations that get a start of their own. Up to three chargers, or 'all': every pair and triple.
    'few': disjoint pairs that cover everybody (periodic ones together, start ones together), one mixed pair of the
    strongest of both kinds, one triple of that pair and the next one. Exchanges reach the others during the climb."""
    if which=='all' or len(mana)<=3:
        return [a for size in (2,3) for a in combinations(mana,size)]
    order = sorted(mana,key=lambda i:(not gives_periodically(i),-own_mana(i),i))
    pairs = [tuple(order[k:k+2]) for k in range(0,len(order)-1,2)]
    late = [i for i in order if gives_periodically(i)]
    early = [i for i in order if i not in late]
    mixed = next(p for p in ([(a,b) for a in late for b in early] or combinations(order,2)) if p not in pairs)
    # An odd one out has no pair yet and comes first.
    third = next(i for i in [i for i in order if not any(i in p for p in pairs)]+order if i not in mixed)
    return [*pairs,mixed,(*mixed,third)]


def on_account(owned,breakthroughs):
    """profiles.account over the owned members that ON can compute. None = nobody.
    breakthroughs None = default ones. A dict = direct selection, everybody not named is 0."""
    ids = [i for i in sorted(owned) if on_profile(i,None if breakthroughs is None else breakthroughs.get(i,0))]
    if not ids:
        return None
    return profiles.account(ids,None if breakthroughs is None else {i:n for i,n in breakthroughs.items() if i in ids})


def account_digest(ref):
    """Content of every member's profile. Not Account.digest: that one moves with every file in the simulator
    folder, tests included, and files are in VERSION already."""
    if ref is None:
        return None
    body = [[getattr(p,f.name) for f in fields(p) if f.name!='digest'] for p in profiles.resolve(ref).values()]
    return hashlib.sha256(repr(body).encode()).hexdigest()


def fight_settings(run):
    """Digest per crystal and operation over EVERY field of the Scenario and the Options that the fights receive,
    the default ones too. No field is named here, so a setting the simulator gains later is covered."""
    source = make_adapter(run) if run.on else None
    out = {}
    for gem in GEMS:
        for mode in BUDGET:
            basis = Basis(gem,mode,LENGTHS[0])
            if run.on:
                cards = [source.scenario(basis)[0]] + [source.boss_card(basis,end) for end in range(len(BOUNDS))]
            else:
                cards = [scenario(basis)[0]] + [boss_card(basis,end) for end in range(len(BOUNDS))]
            seen = [[(f.name,repr(getattr(s,f.name))) for f in fields(s) if f.name!='profile_ref'] for s in cards]
            out[gem+'/'+mode] = digest([seen,repr(scenario(basis)[1])])
    return out


def run_key(run):
    """Part of every fingerprint: what decides a fight or a verdict besides files, owned set and budgets."""
    out = dict(effects=run.effects,miasma=MIASMA,seed_rule=SEED_RULES[run.effects],line_scale=float(run.line_scale),
               assumptions={k:repr(v) for k,v in asdict(run.cfg).items()},
               backend=backend_name(run),
               policy=dict(tie_percent=TIE_PERCENT,z_drop=Z_DROP,rung_ladder=RUNG_LADDER,bounds=BOUNDS,probes=PROBES,
                           patterns=bsc.PATTERNS,layouts=LAYOUTS,taps=TAPS,position_z=POSITION_Z,
                           charger_duty=run.charger_duty,charger_sets=run.charger_sets,charger_rule=(MANA_SECONDS,MANA_LEAST)))
    if run.on:
        out.update(account=account_digest(run.account),equipment='default',gear=run.gear,
                   switches={k:repr(v) for k,v in run.switches},rules=run.rules)
    out['fights'] = fight_settings(run)
    return json.loads(json.dumps(out))


def coverage(owned,meta,capable):
    ids = dict(input=set(owned),db=set(roster()),meta=set(meta),simulator=set(capable))
    reasons = {}
    for i in sorted(owned):
        missing = [why for k,why in [('db','전투 DB 없음'),('meta','메타 없음'),
                                     ('simulator','시뮬 프로필·시각·공간 자료 부족')] if i not in ids[k]]
        if i in meta and meta[i][0] not in ('front','back','assist'):
            missing.append('행 미확인')
        if i in combat.RANK_EXCLUDED:
            missing.append(str(combat.RANK_EXCLUDED[i]))
        if missing:
            reasons[i] = missing
    return reasons, {a+'_minus_'+b:sorted(x-y) for a,x in ids.items() for b,y in ids.items() if a!=b}


@lru_cache(2048)
def party(t):
    if _run.on:
        return adapter().party(t)
    from sources import data
    from inputs import GEAR
    if _gear is None:
        # Equal comparison kit plus all other recommended weapons.
        gear = set(equal_pool())
        gear.update(data().template(i).weapon['name'] for i in t.ids
                    if data().template(i).weapon['name'] in GEAR)
    else:
        gear = _gear
    fc = t.front + ((FLARE,) if FLARE in t.assist else ()) if t.wind else ()
    p = Party(t.front, t.back, t.assist, fc, t.back[:4], (), '열풍' if fc else None,
              t.crystal, tuple(sorted(gear)), False)
    if combat.rank_exclusions(p):
        raise ValueError(combat.rank_exclusions(p))
    return p


@dataclass(frozen=True)
class Basis:
    crystal: str
    mode: str
    length: int
    defense: int = 27
    area: int = 3

    def __post_init__(self):
        if self.crystal not in GEMS or self.mode not in BUDGET:
            raise ValueError('crystal / mode')
        if type(self.length) != int or self.length not in LENGTHS:
            raise ValueError('전투 길이는 60·120·180초')

    @property
    def operation(self):
        return 'idle' if self.mode == 'idle' else TAPS[self.crystal]

    def label(self):
        return dict(crystal=self.crystal, mode=self.mode, speed=2, length=self.length,
                    tap_style='auto' if self.mode=='idle' else self.operation,
                    mana={'idle':8,'pair':8,'tap':4}[self.operation])


@lru_cache(None)
def scenario(basis):
    # Use the shared synthetic boss+adds schedule, independent of the video clocks.
    s = Scenario(seconds=basis.length, mode=basis.operation, speed=2, miasma=MIASMA,
                 defense=basis.defense, auto_period=1, assault_start=None, timing='asset', **features())
    return s, combat.Options(area_count=basis.area)


def ruled_fields(card, plain):
    """{field: value} that main_card adds to the plain card. A rule that this engine does not place yet is an error, or the
    generic stage would go without it and nobody would know. A rule that the engine names and main_card no longer sets is one too."""
    new = {f.name:getattr(card,f.name) for f in fields(card) if getattr(card,f.name)!=getattr(plain,f.name)}
    unknown = set(new)-{*SET_BY_ADAPTER,*MEMBER_RULES,*PATTERN_RULES,*MEMBER_PARTS}
    for k in MEMBER_PARTS.keys()&new.keys():
        unknown |= {k+'.'+x for x in set(new[k])-{*MEMBER_PARTS[k],*PATTERN_PARTS[k]}}
    lost = {*MEMBER_RULES,*PATTERN_RULES,*MEMBER_PARTS}-set(new)
    for k in MEMBER_PARTS.keys()&new.keys():
        lost |= {k+'.'+x for x in {*MEMBER_PARTS[k],*PATTERN_PARTS[k]}-set(new[k])}
    if lost:
        raise ValueError('엔진이 아는 규칙이 main_card에 없어요: '+', '.join(sorted(lost|unknown)))
    if unknown:
        raise ValueError('main_card에 엔진이 모르는 규칙이 있어요: '+', '.join(sorted(unknown)))
    return new


def member_rules(new):
    """What the generic stage takes of ruled_fields."""
    return ({k:v for k,v in new.items() if k in MEMBER_RULES} |
            {k:tuple(x for x in new[k] if x in part) for k,part in MEMBER_PARTS.items() if k in new})


@dataclass(frozen=True)
class OnCards:
    """The cards of an ON run, asked by EngineAdapter, which adds account, switches and DEF. OFF never comes here."""
    rules: str = 'main'

    @property
    def VERSION(self):
        return VERSION

    def boss_card(self, basis, end):
        plain = boss_card(basis,end)
        if self.rules=='s6d4':
            return plain
        card = main_rules.main_card(basis.crystal,basis.mode,basis.length,BOUNDS[end],miasma=MIASMA)
        ruled_fields(card,plain)
        return card

    def scenario(self, basis):
        s, o = scenario(basis)
        if self.rules=='s6d4':
            return s, o
        new = ruled_fields(main_rules.main_card(basis.crystal,basis.mode,basis.length,BOUNDS[0],miasma=MIASMA),boss_card(basis,0))
        return replace(s,**member_rules(new)), o


def adapter():
    if _adapter is None:
        raise RuntimeError('ON 계정 없이 전투를 시작할 수 없어요.')
    return _adapter


@lru_cache(None)
def fight_scenario(basis,end=None):
    """The Scenario a fight of this process really gets. end None = generic adds, 0 / 1 = six patterns."""
    if _run.on:
        return adapter().scenario(basis)[0] if end is None else adapter().boss_card(basis,end)
    return scenario(basis)[0] if end is None else boss_card(basis,end)


def ignored_fields(job):
    """{field: value} of Scenario inputs that this run sets to something else than the default although the ON
    simulator does not honour them. The simulator owns the list (db_contract.HONOURED). job = (team, basis), the team
    plays no part."""
    basis = job[1]
    out = {}
    for end in (None,0):
        s = fight_scenario(basis,end)
        base = Scenario(db_effects=True,profile_ref=s.profile_ref,timing=s.timing)
        names = [f.name for f in fields(s) if f.name not in ('db_effects','profile_ref')]
        changed = {k for k in names if getattr(s,k)!=getattr(base,k)}
        if s.timing!='asset':       # ON knows only the asset clock, any other one drops actions
            raise ValueError(f'ON은 timing=asset만 계산해요: {s.timing}')
        out.update({k:repr(getattr(s,k)) for k in sorted(changed-set(db_contract.HONOURED))})
    return out


def participation(result):
    return tuple((event.details['count'],tuple(event.details['roster']))
                 for event in result.timeline.of('press','back'))


def fc_summary(events, fights):
    presses = len(events)
    counts = Counter(i for _,members in events for i in members)
    bonus = fmean(c for c,_ in events) if presses else None
    return dict(fc_presses=presses, fc_fights=fights, fc_participation=dict(counts),
                fc_label=f'{fights}전 백 FC {presses}회', bonus_members=bonus,
                bonus_label=None if bonus is None else f'FC 보너스 인원 평균 {bonus:g}명')


def sample(job):
    """Every generic fight of the search goes through here."""
    other = backend()
    return generic_rows(job) if other is None else other.generic_rows(job)


def reference_rows(kind, job):
    """sample / boss_rows fought by the Python simulator whatever BACKEND is. Same job as theirs."""
    return generic_rows(job) if kind=='generic' else pattern_rows(seeded(job))


def seeded(job):
    t, basis, draws = job
    return t, basis, tuple((k,end,fight_seed(k,end,s)) for k,end,s in draws)


def generic_rows(job):
    """One row per seed: (boss body damage int, {healer: (R, H per minute)} floats without all-zero members,
    collapse overlap seconds float, sum of FC bonus members int, back FC presses int,
    ((bonus members, (participants, ...)) per press, in order))."""
    t, c, start, end = job
    p, s, o = party(t), fight_scenario(c), scenario(c)[1]
    rows = []
    for seed in range(start, end):
        # evaluate4 aggregates away seed order and events. Keep the raw paired draws.
        result = combat.fight(p, s, seed=seed, opt=o)
        fc = result.timeline.of('press', 'back')
        if hasattr(result,'protection'):
            rates = {i:(float(v['R']),float(v['H_per_minute']))
                     for i,v in result.protection['by_source'].items() if v['R'] or v['H_per_minute']}
        else:
            received = Counter(e.details['source'] for e in result.timeline.events if e.kind == 'heal_received')
            rates = {i:(n*60/(7*float(s.seconds)),0.) for i,n in received.items()}
        overlap = result.battle.enemies[0].averages(s.seconds)['overlap_seconds']
        rows.append((result.totals['boss'], rates,
                     float(overlap), sum(e.details['count'] for e in fc), len(fc), participation(result)))
    return rows


def pair_stats(base, cand):
    """Aligned seed vectors. A zero difference never dislodges the incumbent."""
    n = len(base)
    if not n % 2 or n != len(cand):
        raise ValueError('짝지은 홀수 시드 필요')
    delta = [y-x for x, y in zip(base, cand)]
    # Divide once after summing integer damage so exact +0.5% passes.
    total = sum(base) or n
    gain = 100 * sum(delta) / total
    scale = 100 * n / total
    return dict(gain=gain, tie=abs(gain)<TIE_PERCENT, se=stdev(delta)*scale/sqrt(n) if n>1 else 0.,
                wins=sum(d>0 for d in delta), equal=delta.count(0), n=n)


def order_only(a,b):
    return (a.back!=b.back and set(a.back[:4])==set(b.back[:4])
            and set(a.back[4:])==set(b.back[4:]) and a.front==b.front
            and a.assist==b.assist and a.gems()==b.gems())


def decision(base, cand, stats, vote, *, slot=False):
    if vote=='제외':
        return '제외'
    # Q14 retains majority-only for a slot's member substitution.
    # Moving between core and reserve changes the FC composition.
    if not slot or order_only(base,cand):
        if stats['tie']:
            return '동률'
        if stats['gain'] < TIE_PERCENT:
            return '유지'
    return '교체' if vote=='교체' and 2*stats['wins'] > stats['n'] else '유지'


def verdict(base, cand, stats, *, slot=False):
    old = combat.swap_verdict(base, cand, [(stats['gain'], stats['se'])])
    return decision(base,cand,stats,'제외' if old['excluded'] else '교체',slot=slot)


def audit(base, cand, basis):
    """Independent public API cross-check on the final pair."""
    if _run.on:
        # combat.evaluate4 / recommend refuse ON. The simulator's own engine adapter is its public door.
        x, y = ([r.totals['boss'] for r in adapter().sample((t,basis,0,1))] for t in (base,cand))
        st = pair_stats(x,y)
        return dict(boss0=x[0], mean0=combat.swap_verdict(base,cand,[(st['gain'],st['se'])])['verdict'])
    a, b = party(base), party(cand)
    s, o = scenario(basis)
    check = combat.evaluate4(a, s, runs=1, opt=o)
    ref = combat.recommend(a, {'candidate': b}, [(s,o)], runs=1)['candidate']
    return dict(boss0=check['summary']['boss']['mean'], mean0=ref['verdict'])


class Cache:
    """One immutable equipment / growth context per detection. Extend prefixes only."""
    def __init__(self, pool):
        self.pool = pool
        self.data = defaultdict(list)
        self.fights = 0

    def ensure(self, teams, basis, n):
        jobs = []
        for t in dict.fromkeys(teams):
            if t.crystal != basis.crystal or (t.wind and basis.mode != 'manual'):
                raise ValueError('편성과 측정 기준 불일치')
            length = len(self.data[t,basis])
            chunk = min(8, max(1, (n-length)//6))
            for lo in range(length, n, chunk):
                jobs.append((t,basis,lo,min(lo+chunk,n)))
        for (t,c,lo,hi), rows in zip(jobs, self.pool.map(sample, jobs)):
            dest = self.data[t,c]
            if len(dest) != lo or len(rows) != hi-lo:
                raise RuntimeError('시드 순서 불일치')
            dest.extend(rows)
            self.fights += len(rows)

    def draws(self, t, basis, n):
        rows = self.data[t,basis][:n]
        if len(rows) != n:
            raise ValueError('시드 부족')
        return [r[0] for r in rows]

    def compare(self, a, b, basis, n):
        return pair_stats(self.draws(a,basis,n), self.draws(b,basis,n))

    def decide(self, a, b, basis, n, stats=None, *, slot=False):
        stats = stats or self.compare(a,b,basis,n)
        if fn := helper():
            pairs = zip(self.draws(a,basis,n),self.draws(b,basis,n))
            observations = pairs if fn is getattr(combat,'length_verdict',None) else [pairs]
            result = fn(a,b,observations)['verdict']
            return decision(a,b,stats,result,slot=slot)
        return verdict(a,b,stats,slot=slot)

    def summary(self, t, basis, n):
        rows = self.data[t,basis][:n]
        return dict(boss=fmean(r[0] for r in rows), overlap_seconds=fmean(r[2] for r in rows),
                    **fc_summary([e for r in rows for e in r[5]],len(rows)))


def wind_partner(t):
    if CHIHIRO not in t.front:
        return None
    return next((i for i in t.front if i in PARTNERS),
                FLARE if FLARE in t.assist else AQUA if AQUA in t.back else None)


def layout_key(t):
    return len(t.front), len(t.back), t.wind


def by_layout(teams):
    groups = defaultdict(list)
    for t in teams:
        groups[layout_key(t)].append(t)
    return groups.values()


class Formation:
    """Which teams an account can form. duty = chargers (see own_mana) that must stand in the assist row: 0, 1 or 2,
    as far as the account has them. unrestricted lifts the placement rules only, never the duty.
    sets = which charger combinations get a start of their own, see charger_sets."""
    def __init__(self, owned, meta, gem, *, locks=(), unrestricted=False, duty=2, sets='few'):
        check_duty(duty)
        self.duty, self.sets = duty, sets
        self.gem, self.meta, self.unrestricted = gem, meta, unrestricted
        self.rule = read(CONFIG/'rules.json')['formation']
        self.excluded = set(self.rule['excluded']) - DIFFICULT
        self.rule['excluded'] = sorted(self.excluded)
        self.owned = (set(owned) & meta.keys()) - set(locks) - self.excluded - combat.RANK_EXCLUDED.keys()
        self.roles = {i: set(r or ()) for i, (_, r, _) in meta.items()}
        self.catalog = {i: classify(i, r) for i,r in self.roles.items()}
        section = 'P' if gem == '붕괴' else 'S'

        def rank(i):
            return min(((tag.get('section') not in (section,'F','A'), tag.get('rank',999), i)
                        for tag in meta[i][2] or ()), default=(True,999,i))

        self.lanes = {lane: sorted((i for i in self.owned if meta[i][0] == lane),
                                   key=lambda i:(i in self.rule['lateTank'],rank(i)))
                      for lane in ('front','back','assist')}
        self.mana = [i for i in self.lanes['assist'] if own_mana(i)>=MANA_LEAST]
        self.required = min(duty,len(self.mana))
        self.fifth = set(self.rule['healerFifth'])
        self.reserve = set(self.rule['reserveOnly'])
        self.priority = {r['id'] for r in self.rule['reservePriority']
                         if r['without'] not in self.owned and r['id'] in self.owned}
        self.backs = self.lanes['back']
        self.healers = {i for i in self.backs if '힐러' in self.roles[i]}
        self.subs = (set(self.rule['secondaryHealers']) & set(self.backs)) | {
            i for i in self.backs if '보조 힐러' in self.roles[i]}
        self.core_heal = (self.healers - self.fifth) or self.subs
        self.dealer = {i:r.damage for i,r in self.catalog.items() if r.damage}
        self.fc_roles = {i:self.catalog[i].fc for i in self.backs}
        self.pairs = [frozenset(p) for p in self.rule['incompatiblePairs']]
        self.constraints = [self.feasibility(*layout) for layout in LAYOUTS]
        self.layouts = [l for l,c in zip(LAYOUTS,self.constraints) if c['feasible']]
        self.layout = next(iter(self.layouts),None)
        self._cost = {}
        self._slot = {(i,k): self.slot_rules(i,k) for i in self.backs for k in range(6)}

    def feasibility(self, nf, nb):
        # A shared endpoint need only be removed once. Assists are optional.
        fronts, backs = map(frozenset,(self.lanes['front'],self.backs))
        conflict = [sorted(p) for p in self.pairs if p <= fronts|backs]

        @lru_cache(None)
        def shortage(available):
            for pair in conflict:
                if available.issuperset(pair):
                    return min((shortage(available-{i}) for i in pair),key=lambda d:(sum(d),d))
            return max(0,nf-len(fronts & available)),max(0,nb-len(backs & available))

        front,back = shortage(fronts|backs)
        return dict(layout=f'{nf}+{nb}', feasible=not (front or back), incompatible=conflict,
                    shortage=dict(front=front,back=back), minimum_additions=front+back)

    def shortage(self):
        best = min(self.constraints,key=lambda c:c['minimum_additions'])
        need = best['shortage']
        return dict(layouts=self.constraints, minimum=best,
                    reason=f"보강 필요 · {best['layout']} 전열 {need['front']}명, 백 {need['back']}명 부족")

    def feasible(self,t):
        ids = set(t.ids)
        return (t.crystal==self.gem and len(ids)==len(t.ids) and ids<=self.owned
                and (len(t.front),len(t.back)) in LAYOUTS and len(t.assist)<=3
                and all(self.meta[i][0]==lane for lane in self.lanes for i in getattr(t,lane))
                and not any(p<=ids for p in self.pairs) and not combat.rank_exclusions(t)
                and (not t.wind or wind_partner(t) is not None))

    def front_hint(self,front,wind):
        return (front[0] in self.rule['secondFrontOnly'],
                not wind and bool(set(front).intersection(self.rule['frontFCRequired'])),
                len(front)==1 and front[0] in self.rule['preferTwoFronts'])

    def slot_rules(self,i,k):
        bad = set()
        if i in self.fifth and k!=4:
            bad.add('healerFifth')
        if i in self.healers and i not in self.fifth and k>=4:
            bad.add('mainHealerCore')
        if k<4 and i in self.reserve:
            bad.add('reserveOnly')
        if i in self.rule['onlyIfNoMainHealer'] and self.healers-self.fifth:
            bad.add('onlyIfNoMainHealer')
        return bad

    def violations(self,t):
        return set().union(*(self._slot[i,k] for k,i in enumerate(t.back)))

    def cost(self,t):
        return 0 if self.unrestricted else len(self.violations(t))

    def legal(self,t):
        """Search eligibility, with the minimum relaxation for this layout."""
        if not self.feasible(t) or len(set(self.mana).intersection(t.assist)) < self.required:
            return False
        key = layout_key(t)
        if key not in self._cost:
            self.start(layout=key[:2],wind=t.wind)
        return self.cost(t) <= self._cost.get(key,-1)

    def allowed(self, base, t):
        return self.legal(t) and (self.unrestricted or set(self.gaps(t)) <= set(self.gaps(base)))

    def role_order(self, t):
        def key(i):
            return (i not in self.fifth, i not in self.priority, ROLE_ORDER.index(self.fc_roles[i]), i)
        core = t.back[:4]
        # Keep distinct early/late seeds when an FC effect is unknown.
        if all(self.fc_roles[i]!='unknown' for i in core):
            core = tuple(sorted(core,key=key))
        tail = tuple(sorted(t.back[4:],key=key))
        return replace(t,back=core+tail)

    def front_orders(self,t):
        """The incumbent is already eligible. Never change its FC membership."""
        yield t
        if len(t.front)==2:
            other = replace(t,front=t.front[::-1])
            if self.legal(other):
                yield other

    def mirror_starts(self,seeds):
        seen = set(seeds.values())
        for name,t in list(seeds.items()):
            for v in self.front_orders(t):
                if v not in seen:
                    seeds[name+' 전열 역순'] = v
                    seen.add(v)

    def orders(self,t,*,both_fronts=True):
        base = self.role_order(t)
        tails = [tail for tail in permutations(base.back[4:])
                 if self.legal(replace(base,back=base.back[:4]+tail))]
        for team in self.front_orders(base) if both_fronts else (base,):
            for core in permutations(base.back[:4]):
                for tail in tails:
                    yield replace(team,back=core+tail)

    def gaps(self,t):
        core = t.back[:4]
        d = sum(i in self.dealer for i in core)
        missing = []
        if not self.core_heal.intersection(core):
            missing.append('핵심 힐러')
        if not (self.healers | self.subs).intersection(t.back):
            missing.append('힐러 없음')
        # Nested markers keep one missing dealer distinct from two.
        if d < 2:
            missing.append('핵심 딜러 2명')
        if not d:
            missing.append('핵심 딜러 없음')
        if d < 3 and not any(self.catalog[i].support and i not in self.core_heal for i in core):
            missing.append('지원역 또는 추가 딜러')
        for kind in ('광역','단일'):
            if not any(self.dealer.get(i)==kind for i in t.back):
                missing.append(kind)
        count = len(set(self.mana).intersection(t.assist))
        if count < self.duty:
            missing.append(f'마나 충전역 {count}/{self.duty}')
        return missing

    def solve_back(self, nb, raw, need_aqua, blocked=frozenset()):
        """Iterative deepening on distinct relaxed rules. At most six slots.
        Interchangeable IDs have identical constraints for every remaining slot.
        Guide hints only break ties inside a feasible solution.
        """
        if need_aqua and (AQUA not in self.backs or AQUA in blocked):
            return None
        prefs = [self.core_heal, {i for i in self.backs if self.catalog[i].support},
                 {i for i in self.backs if self.dealer.get(i)=='단일'},
                 {i for i in self.backs if self.dealer.get(i)=='광역'}, set(self.dealer), self.reserve]
        choices, classes = [], {}
        for i in self.backs:
            classes[i] = (tuple(frozenset(self._slot[i,k]) for k in range(nb)),
                          i in self.core_heal, i in self.priority, need_aqua and i==AQUA,
                          tuple(i in pair for pair in self.pairs))
        for k in range(nb):
            hint = raw[k] if k<len(raw) else None
            roles = self.roles.get(hint,set())
            choices.append(sorted((i for i in self.backs if i not in blocked),key=lambda i: (
                k==4 and bool(self.priority) and i not in self.priority,
                i!=hint, i in raw[k+1:nb], k==0 and i not in self.core_heal,
                k<4 and i in self.rule['frontSupportOnly'],
                k<4 and self.gem=='붕괴' and i in self.rule['noPassionDealerFocus'],
                not self.roles[i].intersection(roles), i not in prefs[k])))

        def visit(back, bad):
            k = len(back)
            if not self.unrestricted and len(bad)>budget:
                return None
            if k==nb:
                return back if not need_aqua or AQUA in back else None
            seen = set()
            for i in choices[k]:
                if i in back or classes[i] in seen:
                    continue
                seen.add(classes[i])
                if any(p.issubset(back+(i,)) for p in self.pairs):
                    continue
                if need_aqua and k==nb-1 and AQUA not in back and i!=AQUA:
                    continue
                result = visit(back+(i,), bad | self._slot[i,k])
                if result:
                    return result

        max_cost = len(set().union(*self._slot.values()))
        for budget in range(max_cost+1):
            result = visit((),set())
            if result:
                return result

    def start(self, guide=None, layout=None, wind=False):
        layout = layout or self.layout
        if layout not in self.layouts or (wind and CHIHIRO not in self.owned):
            return None
        nf, nb = layout
        q = guide or {}
        def preferred(lane):
            return list(dict.fromkeys([i for i in q.get(lane,[]) if i in self.lanes[lane]]
                                      + self.lanes[lane]))
        fronts = preferred('front')
        assists = preferred('assist')
        chargers = [i for i in assists if i in self.mana][:self.required]
        assist = tuple(dict.fromkeys(chargers+assists))[:3]
        candidates, backs = [], {}
        if wind:
            partners = [i for i in fronts if i in PARTNERS]
            # Keep one existing companion when only Flare/Aqua can supply the synergy.
            companions = partners or [i for i in fronts if i!=CHIHIRO][:1]
            choices = [(CHIHIRO,)] if nf==1 else [(CHIHIRO,i) for i in companions]
        else:
            choices = sorted(permutations(fronts,nf),key=lambda front:self.front_hint(front,wind))
        for front in choices:
            if any(p.issubset(front) for p in self.pairs):
                continue
            proto = Team(self.gem,front,(),assist,wind)
            need = wind and wind_partner(proto) is None
            if need and FLARE in assists:
                proto = replace(proto,assist=tuple(dict.fromkeys(chargers+[FLARE]+assists))[:3])
                need = wind_partner(proto) is None
            blocked = frozenset(i for p in self.pairs if p.intersection(front) for i in p)
            group = need,blocked
            if group in backs:
                continue
            backs[group] = self.solve_back(nb,q.get('back',[]),need,blocked)
            if backs[group]:
                v = self.role_order(replace(proto,back=backs[group]))
                if self.feasible(v):
                    candidates.append(v)
                    if not self.cost(v):
                        break
        if not candidates:
            return None
        t = min(candidates,key=self.cost)
        self._cost[layout_key(t)] = self.cost(t)
        while not self.unrestricted and self.gaps(t):
            best = min([t, *(v for _,v in self.moves(t, allow_gaps=True))],
                       key=lambda v: len(self.gaps(v)))
            if len(self.gaps(best)) >= len(self.gaps(t)):
                break
            t = best
        return t

    def charger_starts(self,seeds):
        """Cover charger sets with existing guide seeds first. Climb the free slot. The sets of charger_sets(), and
        below duty 2 also one start with a single charger and one without any: single exchanges do the rest."""
        if len(self.mana)<=self.required:
            return
        base = seeds['규칙']
        fillers = [i for i in self.lanes['assist'] if i not in self.mana]
        row = min(3,len(self.lanes['assist']))      # no move adds a member, so every start fills the row
        pending = charger_sets(self.mana,self.sets)
        pending[1:1] = [tuple(self.mana[:size]) for size in (1,0) if size>=self.duty]
        pending = [a for a in pending if len(a)+len(fillers)>=row]
        for key,t in list(seeds.items()):
            if not pending:
                break
            current = tuple(i for i in t.assist if i not in self.mana)
            for index,a in enumerate(pending):
                v = replace(t,assist=tuple(dict.fromkeys(a+current+tuple(fillers)))[:3])
                if self.legal(v):
                    seeds[key] = v
                    pending.pop(index)
                    break
        represented = {frozenset(t.assist).intersection(self.mana) for t in seeds.values()}
        for a in pending:
            if frozenset(a) in represented:
                continue
            v = replace(base,assist=a+tuple(fillers[:3-len(a)]))
            if v.wind and not wind_partner(v):
                if len(a)<3 and FLARE in fillers:
                    v = replace(v,assist=tuple(dict.fromkeys(a+(FLARE,)+tuple(fillers)))[:3])
                elif AQUA in self.backs:
                    back = self.solve_back(len(v.back),v.back,True)
                    if back:
                        v = self.role_order(replace(v,back=back))
            if self.legal(v):
                seeds['충전 '+str(a)] = v

    def starts(self, wind=False):
        guides = {q['key']:q for r in read(SIM/'baseline_v0.json')
                  if (q:=r.get('input',{})).get('key')}
        result = {}
        for nf,nb in self.layouts:
            label = (f'{nf}+{nb} ' if (nf,nb)!=self.layout else '') + ('열풍 ' if wind else '')
            hints = {k:guides[k] for k in GUIDES[self.gem] if k in guides}
            hints['규칙'] = {}
            seeds = {k:t for k,q in hints.items() if (t:=self.start(q,(nf,nb),wind))}
            if '규칙' not in seeds:
                continue
            self.charger_starts(seeds)
            result.update({label+k:t for k,t in seeds.items()})
            base = seeds['규칙']
            for i in self.backs:
                if self.fc_roles[i]!='unknown':
                    continue
                if i in base.back[:4]:
                    v = base
                else:
                    options = (base.swap(k,base.back.index(i)) if i in base.back else base.slot('back',k,i)
                               for k in range(4))
                    v = next((x for x in options if self.legal(x)),None)
                if v:
                    for k in (0,3):
                        result[label+f'미분류 {i} {k}'] = self.role_order(v.swap(v.back.index(i),k))
        self.mirror_starts(result)
        return result

    def slots(self, t):
        for lane in ('back','front','assist'):
            for k in range(len(getattr(t,lane))):
                yield lane,k

    def moves(self, t, slot=None, allow_gaps=False):
        for lane,k in ([slot] if slot else self.slots(t)):
            pool = self.lanes[lane]
            if t.wind and lane=='front':
                pool = [i for i in pool if i in PARTNERS]
            choices = [t.slot(lane,k,i) for i in pool if i not in t.ids]
            for v in choices:
                if (self.legal(v) if allow_gaps else self.allowed(t,v)):
                    yield (lane,k),self.role_order(v)
            # One visit per pass for the unordered pair, even with no outside ID.
            if lane=='front' and k==0 and len(t.front)==2:
                for v in self.front_orders(t):
                    if v!=t:
                        yield (lane,k),self.role_order(v)
            if lane=='back' and k<4:
                # Changing FC membership may introduce a strength gap (e.g. one
                # core dealer). Keep placement rules, let the fight decide strength.
                for j in range(4,len(t.back)):
                    v = t.swap(k,j)
                    if not self.legal(v):
                        continue
                    # Promotion can move a healer or one dealer to reserve. A
                    # second demotion still has to respect the gap budget.
                    if allow_gaps or self.unrestricted or set(self.gaps(v)) <= (
                            set(self.gaps(t)) | {'핵심 힐러','핵심 딜러 2명','지원역 또는 추가 딜러'}):
                        yield (lane,k),self.role_order(v)

    def drops(self, t):
        for k,i in reversed(list(enumerate(t.back))):
            if i in self.dealer:
                yield k,i

    def alternatives(self, t, kind):
        # Keep the outgoing slot index relative to the displayed, optimized main.
        seen = set()
        for v,k,j in self._replacements(t,kind):
            base = self.role_order(v)
            # Back replacements reopen both directions in alternative_order.
            for team in (self.front_orders(base) if kind in ('tank','wind') else (base,)):
                option = team,k,j
                if option not in seen:
                    seen.add(option)
                    yield option

    def _replacements(self, t, kind):
        """Return (team, removed slot, target). Enumerate the actual replacement, never an empty slot."""
        if kind=='healer' and len((self.healers|self.subs).intersection(t.back))>=2:
            return
        if kind=='wind':
            yield from self.wind_options(t)
            return
        if kind=='assault':
            for k,i in self.drops(t):
                if k>=4 or self.dealer[i]!='광역':
                    continue
                for j in self.backs:
                    if self.dealer.get(j)!='단일' or j in t.back[:4]:
                        continue
                    if j in t.back:
                        variants = [t.swap(k,t.back.index(j))]
                    else:
                        variants = [t.slot('back',k,j)]
                        variants += [t.slot('back',h,j).swap(k,h) for h in range(4,len(t.back))]
                    for v in variants:
                        if self.legal(v):
                            yield v,k,j
            return
        # A second main healer may take the support/third damage slot on
        # survival cards only. Never move a main healer to the reserve.
        mains = self.healers-self.fifth
        if kind=='healer' and mains.intersection(t.back[:4]):
            for k,i in enumerate(t.back[:4]):
                if i in mains or not (self.catalog[i].support or i in self.dealer):
                    continue
                for j in sorted(mains-set(t.ids)):
                    v = t.slot('back',k,j)
                    if (sum(h in self.dealer for h in v.back[:4])>=2 and self.legal(v)
                            and set(self.gaps(v))-set(self.gaps(t)) <= {'지원역 또는 추가 딜러'}):
                        yield v,k,j
        found_healer = False
        for k,i in self.drops(t):
            if kind=='type':
                for j in self.backs:
                    if j in self.dealer and self.dealer[j]!=self.dealer[i] and j not in t.ids:
                        v = t.slot('back',k,j)
                        if self.allowed(t,v):
                            yield v,k,j
            elif kind=='healer':
                for j in self.backs:
                    if j in t.ids or j not in self.healers|self.subs:
                        continue
                    new = t.slot('back',k,j)
                    choices = [new]
                    if k>=4:
                        choices.extend(new.swap(k,h) for h in range(4))
                    if j in self.fifth and k!=4:
                        choices.append(new.swap(k,4))
                    for v in dict.fromkeys(choices):
                        if self.allowed(t,v) and not mains.intersection(v.back[4:]):
                            found_healer = True
                            yield v,k,j
            elif len(t.back)==6:
                front = self.lanes['front']
                partners = [
                    j for j in front if j not in t.ids and self.roles[j].intersection(TANKS)]
                for j in partners:
                    f = t.front+(j,)
                    # Remove the dealer, preserving the order or filling its gap from the last slot.
                    for b in dict.fromkeys((t.back[:k]+t.back[k+1:], t.slot('back',k,t.back[-1]).back[:-1])):
                        v = replace(t,front=f,back=b)
                        if self.allowed(t,v):
                            yield v,k,j
        # If a direct swap fails, a reserve dealer in slot 6 can fill the
        # vacated core slot while the former fifth member moves to slot 6.
        if kind=='healer' and not found_healer and len(t.back)==6 and t.back[5] in self.dealer:
            for k,_ in self.drops(t):
                if k>=4:
                    continue
                for j in sorted(self.fifth & self.owned - set(t.ids)):
                    v = t.slot('back',k,j).swap(k,5).swap(4,5)
                    if self.allowed(t,v):
                        yield v,k,j

    def wind_options(self,t):
        if t.wind or CHIHIRO not in self.owned:
            return
        partners = [i for i in self.lanes['front'] if i in PARTNERS]
        if len(t.front)==2:
            # Keep an existing second front for a Flare/Aqua route, but
            # never expand that route to the entire front catalog.
            partners.extend(sorted(set(t.front) - {CHIHIRO} - set(partners)))
        backs = [(None,t.back)]
        if len(t.back)==6:
            for k,_ in self.drops(t):
                for b in dict.fromkeys((t.back[:k]+t.back[k+1:], t.slot('back',k,t.back[-1]).back[:-1])):
                    backs.append((k,b))
        found = False
        for k,b in backs:
            fronts = [(CHIHIRO,)] if len(b)==6 else [(CHIHIRO,j) for j in partners]
            for front in fronts:
                team = replace(t,front=front,back=b,wind=True)
                variants = [(team,k)]
                if wind_partner(team) is None:
                    if FLARE in self.owned:
                        if len(t.assist)<3:
                            variants.append((replace(team,assist=t.assist+(FLARE,)),k))
                        else:
                            variants.extend((team.slot('assist',h,FLARE),k) for h in range(3))
                    if AQUA in self.owned and k is None:
                        variants.extend((team.slot('back',h,AQUA),h) for h,_ in self.drops(t))
                for v,slot in variants:
                    partner = wind_partner(v)
                    if partner and self.allowed(t,v):
                        found = True
                        for team in self.front_orders(v):
                            yield team,slot,partner
        if not found:
            for layout in self.layouts:
                v = self.start(layout=layout,wind=True)
                if v:
                    for team in self.front_orders(v):
                        yield team,None,wind_partner(team)

    def assault_status(self,a):
        singles = {i for i in self.backs if self.dealer.get(i)=='단일'}
        reserve = singles.intersection(a.back[4:])
        area = any(self.dealer.get(i)=='광역' for i in a.back[:4])
        reason = ('보유 백 단일 딜러 없음' if not singles else
                  '핵심에서 교체할 광역 딜러 없음' if not area else
                  '단일 딜러가 예비에만 있고 승격 불가' if singles==reserve else
                  '보유·배치 조건에서 광역→단일 교체 불가')
        return bool(reserve and singles==reserve),reason

    def no_option(self,t,kind,basis):
        if kind=='assault':
            reserve,reason = self.assault_status(t)
            return dict(basis=basis.label(),reserve_only=reserve,reason=reason,status='no_candidate')
        satisfied = {'healer':len((self.healers|self.subs).intersection(t.back))>=2,
                     'tank':len(t.front)==2, 'wind':t.wind}.get(kind,False)
        reason = {'healer':'이미 힐러 둘','tank':'이미 전열 둘','wind':'이미 열풍 편성'}
        return dict(basis=basis.label(), status='satisfied' if satisfied else 'no_candidate',
                    reason=reason[kind] if satisfied else '보유·배치 조건에서 후보 없음')


def race(cache, groups, basis, seeds):
    """Screen by gain, then use paired majorities for every replacement."""
    groups = {a:list(dict.fromkeys(bs)) for a,bs in groups.items() if bs}
    for stage,n in enumerate(seeds):
        cache.ensure([v for a,bs in groups.items() for v in [a,*bs]],basis,n)
        for a,bs in groups.items():
            scores = {b:cache.compare(a,b,basis,n) for b in bs}
            bs.sort(key=lambda b:scores[b]['gain'],reverse=True)
            if stage==0:
                top = scores[bs[0]]['gain']
                groups[a] = bs[:4]+[b for b in bs[4:] if top-scores[b]['gain'] <= 2*scores[b]['se']]
            elif stage==1:
                groups[a] = bs[:2]
            else:
                winners = [b for b in bs if cache.decide(a,b,basis,n,scores[b],slot=True)=='교체']
                if len(winners)==2 and cache.decide(*winners,basis,n,slot=True)=='교체':
                    winners.reverse()
                groups[a] = winners
    return {a:bs[0] for a,bs in groups.items() if bs}


@lru_cache(None)
def training_warnings():
    return set(read(CONFIG/'rules.json')['formation']['trainingWarning'])


def warnings(t):
    return ([f'운용 난도 · {roster()[i]}는 초보 사령관에게 운용이 어려워요.'
             for i in t.ids if i in DIFFICULT] +
            [f'육성 확인 · {roster()[i]}의 육성 상태를 확인해 주세요.'
             for i in t.front if i in training_warnings()])


def show(t, basis):
    return {**asdict(t),'basis':basis.label(), 'warnings':warnings(t),
            'title':' · '.join(roster()[i] for i in t.front+t.back[:4]),
            'names':{lane:[roster()[i] for i in getattr(t,lane)]
                     for lane in ('front','back','assist')}}


def clear_order_win(stats, decision):
    """Both signs must favor this challenger against the same canonical baseline."""
    return decision=='교체' and 2*stats['wins'] > stats['n'] and stats['gain'] >= TIE_PERCENT


def final_bases(search):
    """Each front direction gets its own back-order vote and the same rank tier."""
    ends = dict.fromkeys(search.ends.values())
    # A ranking of supplied, already scored teams has no climb to expand.
    if search.starts:
        for t in list(ends):
            ends.update(dict.fromkeys(search.form.front_orders(t)))
    # Unclimbed starts remain in the trace only. A standalone order
    # comparison may supply starts without running a climb.
    return list(ends or dict.fromkeys(search.starts.values())), ends


def alternative_order(search,t):
    bases = list(search.form.front_orders(search.form.role_order(t)))
    search.optimize(bases)
    best = search.ordered[bases[0]]
    for base in bases[1:]:
        other = search.ordered[base]
        if search.wins(best,other):
            best = other
    return best


class Search:
    def __init__(self, formation, cache, mode, length, seeds, passes):
        self.form, self.cache, self.mode = formation, cache, mode
        self.basis = Basis(formation.gem, mode, length)
        self.seeds, self.passes = seeds, passes
        self.n = seeds[-1]
        self.starts = formation.starts()
        if mode=='manual':
            self.starts.update(formation.starts(wind=True))
        self.ends, self.trace = {}, defaultdict(list)
        self.rounds = {}
        self.ordered = {}
        self.order_checks = {}

    def climb(self, starts):
        active = {t:t for t in starts if t not in self.ends}
        if not active:
            return
        for group in by_layout(active):
            self._climb(group)

    def _climb(self,group):
        active = {t:t for t in group}
        slots = list(self.form.slots(group[0]))

        def advance(slot):
            groups = {t:[v for _,v in self.form.moves(t,slot)] for t in dict.fromkeys(active.values())}
            changes = race(self.cache,groups,self.basis,self.seeds)
            for start,t in active.items():
                if t in changes:
                    v = changes[t]
                    self.trace[start].append(dict(slot=slot,team=asdict(v),
                        stats=self.cache.compare(t,v,self.basis,self.n)))
                    active[start] = v

        stopped = {}
        for turn in range(1,self.passes+1):
            before = dict(active)
            for slot in slots:
                advance(slot)
            for start,t in before.items():
                self.rounds[start] = turn
                if t==active[start]:
                    stopped[start] = active.pop(start)
            if not active:
                break
        active.update(stopped)
        self.ends.update(active)
        self.cache.ensure([*active,*active.values()],self.basis,self.n)

    def optimize(self, candidates):
        # Batch all novel permutations so the process pool stays busy even late in the search.
        bases = dict.fromkeys(self.form.role_order(t) for t in candidates)
        pending = {t:list(self.form.orders(t,both_fronts=False)) for t in bases if t not in self.ordered}
        if not pending:
            return
        cache, basis, n = self.cache, self.basis, self.n
        cache.ensure((v for variants in pending.values() for v in variants),basis,n)
        for base,variants in pending.items():
            if not variants or variants[0]!=base:
                raise ValueError('합법 역할 순서 필요')
            winner = base
            best_key = (0,0)
            passed = split = ties = 0
            for v in variants[1:]:
                stats = cache.compare(base,v,basis,n)
                decision = cache.decide(base,v,basis,n,stats)
                ties += stats['tie']
                split += (2*stats['wins']>n) != (stats['gain']>=TIE_PERCENT)
                if clear_order_win(stats,decision):
                    passed += 1
                    key = (stats['wins'],stats['gain'])
                    if key > best_key:
                        winner, best_key = v,key
            self.ordered[base] = winner
            def roles(t):
                return [self.form.fc_roles[i] for i in t.back]
            self.order_checks[winner] = dict(
                baseline=base.back, baseline_roles=roles(base), selected=winner.back,
                selected_roles=roles(winner), tested=len(variants), qualified=passed,
                disagree=split, ties=ties, changed=winner!=base,
                core_changed=winner.back[:4]!=base.back[:4],
                class_changed=roles(winner)[:4]!=roles(base)[:4],
                reserve_changed=winner.back[4:]!=base.back[4:],
                baseline_boss=fmean(cache.draws(base,basis,n)),
                selected_boss=fmean(cache.draws(winner,basis,n)),
                vs_role=cache.compare(base,winner,basis,n) if winner!=base else None)

    def ranking(self):
        # Rank compositions only after each has had its own full order comparison.
        bases, ends = final_bases(self)
        self.optimize(bases)
        teams = [self.ordered[self.form.role_order(t)] for t in bases]
        best = []
        for t in teams:
            pos = next((i for i,a in enumerate(best) if self.wins(a,t)),len(best))
            best.insert(pos,t)
        climbed = {self.ordered[self.form.role_order(t)] for t in ends}
        return sorted(dict.fromkeys(best),key=lambda t:(self.form.cost(t),t not in climbed))

    def wins(self,a,b,basis=None):
        return self.cache.decide(a,b,basis or self.basis,self.n,slot=a.front!=b.front)=='교체'

    def cross(self, t):
        v = self.form.role_order(replace(t,crystal=self.form.gem))
        if self.form.legal(v):
            extra = {'반대':v}
            self.form.mirror_starts(extra)
            self.starts.update(extra)
            self.climb(extra.values())

    def alternative(self, main, kind):
        if kind=='wind' and (self.mode!='manual' or CHIHIRO not in self.form.owned):
            return None
        basis = self.basis
        options = list(dict.fromkeys(self.form.alternatives(main,kind)))
        if not options:
            return self.form.no_option(main,kind,basis)
        if kind=='tank':
            def tier(j):
                return min((TANKS.index(r),self.form.lanes['front'].index(j))
                           for r in self.form.roles[j] if r in TANKS)
            priority = min(tier(j) for _,_,j in options)
            options = [opt for opt in options if tier(opt[2])==priority]
        self.cache.ensure([main]+[v for v,_,_ in options],basis,self.n)
        def stats(v):
            return self.cache.compare(main,v,basis,self.n)
        # Within each incoming character, take the smallest team loss at this length.
        by_member = {}
        for v,k,j in options:
            loss = -stats(v)['gain']
            if j not in by_member or loss < by_member[j][0]:
                by_member[j] = (loss,v,k)
        def received(j):
            v = by_member[j][1]
            return tuple(fmean(r[1].get(j,(0.,0.))[idx] for r in self.cache.data[v,basis][:self.n])
                         for idx in (0,1))
        if kind=='healer':
            j = max(by_member,key=received)
        elif kind=='wind':
            j = next(iter(by_member))
            for challenger in by_member:
                if challenger!=j and self.wins(by_member[j][1],by_member[challenger][1]):
                    j = challenger
        else:
            j = min(by_member,key=lambda i:by_member[i][0])
        # Finalist for this alternative also gets the full order search.
        _,base,k = by_member[j]
        v = alternative_order(self,base)
        loss = -stats(v)['gain']
        by_member[j] = (loss,v,k)
        out = dict(basis=basis.label(),team=show(v,basis),order=self.order_checks[v],
                   slot=None if k is None else k+1,
                   removed=[i for i in main.ids if i not in v.ids],
                   added=[i for i in v.ids if i not in main.ids],
                   loss=loss, stats=stats(v), possibilities=len(options))
        if kind=='healer':
            out.update(received_per_ally_minute=received(j)[0],potential_per_minute=received(j)[1],
                       rates={i:received(i) for i in by_member})
        if kind=='assault':
            out.update(label='어설트 대응',promoted=j if j in main.back[4:] else None,
                       reserve_only=self.form.assault_status(main)[0])
        if kind in ('type','assault'):
            out.update(direction=self.form.dealer[main.back[k]]+'→'+self.form.dealer[j])
        return out

    def result(self, sensitivity):
        ranked = self.ranked = [t for t in self.ranking() if sum(self.cache.draws(t,self.basis,self.n))>0]
        if not ranked:
            return no_damage(self.basis)
        a = ranked[0]
        b = ranked[1] if len(ranked)>1 and self.form.cost(ranked[1])==self.form.cost(a) else a
        ref = self.cache.pool.submit(audit,a,b,self.basis).result()
        r = self.cache.compare(a,b,self.basis,1)
        old = combat.swap_verdict(a,b,[(r['gain'],r['se'])])
        if ref['boss0']!=self.cache.data[a,self.basis][0][0] or ref['mean0']!=old['verdict']:
            raise RuntimeError('공개 API와 캐시 대조 실패')
        ref['paired'] = self.cache.decide(a,b,self.basis,self.n)
        if ref['paired'] != verdict(a,b,self.cache.compare(a,b,self.basis,self.n)):
            raise RuntimeError('시뮬레이터 승률 판정 불일치')
        flips = {}
        if sensitivity and a!=b:
            probes = [dict(defense=20),dict(defense=33),dict(area=1)]
            for mod in probes:
                probe = replace(self.basis,**mod)
                self.cache.ensure([a,b],probe,self.n)
                flips[str(mod)] = self.wins(a,b,probe)
        options = {k:self.alternative(a,k) for k in ('healer','tank','type','wind')}
        if not any(self.form.dealer.get(i)=='단일' for i in a.back[:4]):
            options['assault'] = self.alternative(a,'assault')
        return dict(basis=self.basis.label(), main=show(a,self.basis), order=self.order_checks[a], needs=self.form.gaps(a), alternatives=options,
                    summary=self.cache.summary(a,self.basis,self.n), api=ref,
                    ranking=[dict(**asdict(t),order=self.order_checks[t]) for t in ranked], flips=flips,
                    starts={name:dict(start=place(ranked,self.ordered.get(self.form.role_order(t),t)), end=place(ranked,self.ordered[self.form.role_order(self.ends[t])]),
                            passes=self.rounds[t], moves=self.trace[t],
                            vs_main=self.cache.compare(a,self.ordered.get(self.form.role_order(t),t),self.basis,self.n)) for name,t in self.starts.items()})


# ---------------------------------------------------------------- STEP2: six boss patterns
PATTERN_COUNT = len(bsc.PATTERNS)
BOUNDS = bsc.BOUNDS
CHUNK = 12
ELECTRA = 1300008
NORMAL_LABEL = '평타 근사'
# STEP3 full run: prelim cycles 1 -> 5, final at the user's default seeds (idle 201, manual 101).
BOSS_BUDGET = {'idle': (1, 5, 201), 'manual': (1, 5, 101)}
FINAL_VOTES = {'native': 201, 'python': 101}     # ON, decided 12/22 after the S7 review
# Successive halving inside a final (seed counts). Only clearly losing challengers leave early.
RUNG_LADDER = (9, 33, 75)
Z_DROP = 2.5
POSITION_Z = 2.   # S7: the gains at the two ends must differ by this many standard errors to blame the position
PROBES = (dict(defense=20), dict(defense=33), dict(area=1))
CYCLE_LABEL = '위치 의존'
PEER_LABEL = '동급'


def boss_budget(mode, on):
    """Default six-pattern seeds of a full run."""
    return (*BOSS_BUDGET[mode][:2],FINAL_VOTES['native' if BACKEND else 'python']) if on else BOSS_BUDGET[mode]


def auto_rungs(n):
    """Rungs below half the final seed count: 201 -> 9·33·75, 101 -> 9·33, smoke 5 -> none."""
    return tuple(r for r in RUNG_LADDER if 2*r < n)


@lru_cache(None)
def fight_class(defense):
    """DEF probe for the six-pattern basis without touching the simulator: PatternCombat builds
    PatternEnemy with the default base DEF 27; a probe subclass resets it right after."""
    if defense == 27:
        return bsc.BossFight
    level = D(defense)

    class ProbeFight(bsc.BossFight):
        def schedule_enemies(self):
            super().schedule_enemies()
            for enemy in self.battle.enemies:
                enemy.base = level
    return ProbeFight


def boss_fight(t, basis, k, end, seed):
    """seed = the number the fight gets, see fight_seed."""
    opt = combat.Options() if basis.area == 3 else combat.Options(area_count=basis.area)
    # ON takes the DEF probe from the Scenario.
    make = bsc.BossFight if _run.on else fight_class(basis.defense)
    fight = make(party(t), fight_scenario(basis, end), seed, bsc.PATTERNS[k], _run.cfg, opt)
    if not _run.on:             # boss_scenario.main_inputs writes 2 into every OFF fight
        fight.s = replace(fight.s, miasma=MIASMA)
    return fight.finish()


def boss_rows(job):
    """Every six-pattern fight of the search goes through here. Draws are (pattern, end, vote)."""
    other = backend()
    return (pattern_rows if other is None else other.pattern_rows)(seeded(job))


def pattern_rows(job):
    """One row per (pattern, end, fight seed): (boss body damage int, {healer: (R, H per minute)} floats without
    all-zero members, ((bonus members, (participants, ...)) per back FC press, in order))."""
    t, basis, draws = job
    out = []
    for k, end, seed in draws:
        r = boss_fight(t, basis, k, end, seed)
        rates = {i: (float(v['R']), float(v['H_per_minute']))
                 for i, v in r.protection['by_source'].items() if v['R'] or v['H_per_minute']}
        out.append((r.totals['boss'], rates, participation(r)))
    return out


def cycle(c):
    """Prelim cycle c sees every pattern once, in a fixed shuffled order. Ends alternate so two
    cycles cover every (pattern, end). The seed is the cycle index, shared with the final grid."""
    order = random.Random(f'step2-cycle-{c}').sample(range(PATTERN_COUNT), PATTERN_COUNT)
    return [(p, (p+c) % 2, c) for p in order]


def prelim_draws(cycles):
    return [d for c in range(cycles) for d in cycle(c)]


def final_draws(n):
    return [(p, e, s) for s in range(n) for e in range(len(BOUNDS)) for p in range(PATTERN_COUNT)]


@lru_cache(None)
def boss_card(basis, end):
    # Neutral elements and DEF 27 come from boss_scenario.main_inputs. An ON run gets OnCards.boss_card instead.
    return replace(bsc.card(basis.crystal, basis.mode, basis.length, BOUNDS[end]), miasma=MIASMA)


RIFLE, RIFLE_EFFECT = '深蝕のライフル', 11014     # its party effect needs impact spent in the force chain. One counts per party


def carriers(holders, item):
    return tuple(i for n,i in holders if n==item)


def hold(t, holders):
    return HeldTeam(**{f.name:getattr(t,f.name) for f in fields(Team)},holders=holders)


def holder_options(job):
    """Sensible complete holder lists of a team, the simulator's own one first."""
    t, basis = job
    return rifle_lists(t,basis,tuple(tuple(map(tuple,x)) for x in adapter().holder_options(t,basis)))


def rifle_lists(t, basis, lists):
    """`lists`, then each of them with the rifle moved to every other member who can fire it: on the own list of weapons,
    impact to spend, and part of the chain (reserves join it in manual mode). The new holder gives up the own weapon, who
    had the rifle takes the first other weapon of the own list, or none. Always one holder only, the simulator would give
    the effect to the first of two. On top of a ticked weapon it is the list where nobody holds that one."""
    from gear_runtime import items, recommended
    from skill_plan import spends
    a = adapter()
    p, known = a.party(t), profiles.resolve(a.ref)
    chain = {*p.front_fc,*p.back_fc,*p.assist_fc,*(p.back if basis.mode=='manual' else ())}
    fit = [i for i in p.ids if RIFLE in p.owned_uniques and i in chain and RIFLE in recommended(known[i]) and spends(known[i])>0]
    out = list(lists)
    for h in lists if len(fit)>1 else ():
        arms = {i:n for n,i in h if items()[n][0]=='weapon'}
        for i in fit:
            new = {**arms,i:RIFLE}
            for j in carriers(h,RIFLE):
                if j!=i:
                    new[j] = next((n for n in recommended(known[j]) if n!=RIFLE and n in p.owned_uniques and n not in TRACKED.values()),None)
            rows = [(n,j) for n,j in h if items()[n][0]!='weapon']+[(n,j) for j,n in new.items() if n]
            out.append(tuple(sorted(rows,key=lambda x:(x[0]!=RIFLE,x[0],p.ids.index(x[1])))))
    return tuple(dict.fromkeys(out))


def rifle_shots(job):
    """How often the party effect of the rifle starts, in Python fights of a HeldTeam."""
    t, basis, draws = job
    return sum(x.kind=='subscription' and x.details['effect']==RIFLE_EFFECT
               for k,end,s in draws for x in boss_fight(t,basis,k,end,fight_seed(k,end,s)).timeline.events)


def rifle_order(i):
    from gear_runtime import holder_order
    return holder_order().get((RIFLE,i),1000)


def chosen_items(run):
    """The items whose holder BossSearch.fit() finds by fights."""
    single = tuple(n for n in run.gear or () if n in TRACKED.values())
    return (*single,*((RIFLE,) if run.gear is None or RIFLE in run.gear else ())) if run.on else ()


def inspect(job):
    """Python fights of a shown team: ([boss damage per draw], [effects the simulator does not support or
    could not verify]). ON only."""
    t, basis, draws = job
    done = [boss_fight(t, basis, k, end, fight_seed(k, end, s)) for k, end, s in draws]
    rows = dict.fromkeys((i, str(key), status, str(why)) for r in done for i, key, status, why in r.issues)
    return [r.totals['boss'] for r in done], list(rows)


MOVEMENT = ('넉백', '상태변경', '구속', 'provocation')


def effect_warnings(rows):
    """Issue rows of one team -> one entry per member, effects that can change damage first."""
    by = defaultdict(list)
    for i, key, status, why in rows:
        if status in ('unsupported', '미확인'):
            by[i].append(dict(key=key, status='미지원' if status == 'unsupported' else status, reason=why,
                              scope='이동·위치' if why.startswith(MOVEMENT) else '효과'))
    out = []
    for i, effects in by.items():
        count = Counter((e['scope'], e['status']) for e in effects)
        text = ', '.join(f'{scope} {status} {n}건' for (scope, status), n in sorted(count.items(), reverse=True))
        out.append(dict(id=i, name=roster().get(i, str(i)), text=f'{roster().get(i, i)} · {text}', effects=effects))
    return sorted(out, key=lambda w: all(e['scope'] != '효과' for e in w['effects']))


def labels(t, basis):
    """Card approximation labels (s43d review): distance-3 approximations, plus Electra's normal."""
    from inputs import equipment
    p = party(t)
    # The gear rows describe the OFF chase boxes. ON has its own gear, reported by effect_warnings.
    gear = () if _run.on else tuple(equipment(p, boss_card(basis, 0)))
    out = []
    for label, subject, note in spatial.approximations(p, gear):
        if label == spatial.NEAR3:
            out.append(dict(label=label, subject=subject, note=note))
        elif subject == ELECTRA:
            out.append(dict(label=NORMAL_LABEL, subject=subject, note=note))
    return out


def position_effect(ends):
    """Do the two ends really disagree, or is it noise? ON only: with its own seed at each end the two votes are
    independent, so equal teams split them half of the time. Gains in %, standard errors over votes."""
    gains, errors = [], []
    for pairs in ends.values():
        delta = [sum(b)-sum(a) for a, b in pairs]
        scale = 100/(sum(sum(a) for a, _ in pairs) or 1)
        gains.append(sum(delta)*scale)
        errors.append(stdev(delta)*sqrt(len(delta))*scale if len(delta) > 1 else float('inf'))
    gap, se = gains[0]-gains[1], sqrt(sum(x*x for x in errors))
    return dict(gap=gap, se=se if se < float('inf') else None, position=abs(gap) > 1e-9 and abs(gap) >= POSITION_Z*se)


def end_gain(v):
    return 100 * (v['candidate'] / v['base'] - 1) if v['base'] else 0.


class BossCache:
    """(team, basis) -> {(pattern, end, seed): boss damage}. Prelim and final share draws."""
    def __init__(self, pool):
        self.pool = pool
        self.data = defaultdict(dict)
        self.fc = defaultdict(dict)
        self.rates = defaultdict(lambda: defaultdict(lambda: [0., 0.]))
        self.fights = 0
        self.votes = self.gia_flips = 0
        self.conflicts = Counter()          # majority against mean, see bounds()
        self.rotated = False                # own seed per pattern and end (ON). Set by detect()
        self.dropped, self.saved, self.drops = 0, 0, []

    def ensure(self, teams, basis, draws):
        jobs = []
        for t in dict.fromkeys(teams):
            if t.crystal != basis.crystal or (t.wind and basis.mode != 'manual'):
                raise ValueError('편성과 측정 기준 불일치')
            have = self.data[t, basis]
            missing = [d for d in dict.fromkeys(draws) if d not in have]
            for lo in range(0, len(missing), CHUNK):
                jobs.append((t, basis, tuple(missing[lo:lo+CHUNK])))
        for (t, c, ds), rows in zip(jobs, self.pool.map(boss_rows, jobs)):
            if len(rows) != len(ds):
                raise RuntimeError('표본 수 불일치')
            have = self.data[t, c]
            for d, (boss, rates, *log) in zip(ds, rows):
                if log:
                    self.fc[t,c][d] = log[0]
                have[d] = boss
                acc = self.rates[t, c]
                for i, (r, h) in rates.items():
                    acc[i][0] += r
                    acc[i][1] += h
            self.fights += len(rows)

    def received(self, t, basis, j):
        """Mean (R, H per minute) of healer j over every cached draw of t (a subset of the final grid)."""
        n = len(self.data[t, basis])
        r, h = self.rates[t, basis].get(j, (0., 0.))
        return (r/n, h/n) if n else (0., 0.)

    def losing(self, a, b, basis, m):
        """Clearly losing at some end: win count 2.5 sigma below half AND mean below the tie zone."""
        for pairs in self.ends(a, b, basis, m).values():
            v = bsc.verdict(pairs)
            z = (2*v['wins'] - v['runs']) / sqrt(v['runs'])
            if z <= -Z_DROP and end_gain(v) <= -TIE_PERCENT:
                return True
        return False

    def halve(self, a, bs, basis, rungs, n):
        return self.halve_groups({a: bs}, basis, rungs, n).get(a, [])

    def halve_groups(self, groups, basis, rungs, n):
        """Successive halving inside a final, all incumbents batched per rung. Every rung is >= 9
        seeds (108 fights covering all six patterns at both ends); a challenger leaves only when
        clearly losing at one end (see losing); anything inside the tie zone runs to the full n."""
        alive = {a: list(dict.fromkeys(bs)) for a, bs in groups.items()}
        for m in rungs:
            if m >= n or not any(alive.values()):
                break
            self.ensure([v for a, bs in alive.items() if bs for v in (a, *bs)], basis, final_draws(m))
            for a, bs in alive.items():
                keep = []
                for b in bs:
                    if self.losing(a, b, basis, m):
                        self.dropped += 1
                        self.saved += len(final_draws(n)) - len(final_draws(m))
                        self.drops.append(m)
                    else:
                        keep.append(b)
                alive[a] = keep
        return alive

    def values(self, t, basis, draws):
        return [self.data[t, basis][d] for d in draws]

    def prelim(self, a, b, basis, cycles):
        """Screening only: six draws per cycle, so the count is even. No vote here."""
        ds = prelim_draws(cycles)
        x, y = self.values(a, basis, ds), self.values(b, basis, ds)
        delta = [q-p for p, q in zip(x, y)]
        total = sum(x) or len(x)
        return dict(gain=100*sum(delta)/total, n=len(delta),
                    se=stdev(delta)*100*len(delta)/total/sqrt(len(delta)) if len(delta) > 1 else 0.)

    def ends(self, a, b, basis, n):
        return {m: [(tuple(self.data[a, basis][p, e, s] for p in range(PATTERN_COUNT)),
                     tuple(self.data[b, basis][p, e, s] for p in range(PATTERN_COUNT))) for s in range(n)]
                for e, m in enumerate(BOUNDS)}

    def bounds(self, a, b, basis, n, order=None):
        """Incumbent a, challenger b. Member changes: majority at both ends (and without 기아).
        Order-only changes: majority and +0.5% at both ends (and without 기아)."""
        order = order_only(a, b) if order is None else order
        out = {**combat.rank_exclusions(a), **combat.rank_exclusions(b)}
        if out:
            return dict(verdict='제외', replace=False, gia_flip=False, excluded=out, order=order)
        pairs = self.ends(a, b, basis, n)
        v = bsc.bounds_verdict(pairs, order)
        ends = {m: dict(wins=v[m]['wins'], n=v[m]['runs'], gain=end_gain(v[m]), replace=v[m]['replace'])
                for m in BOUNDS}
        no_gia = {m: dict(wins=v['no_gia'][m]['wins'], gain=end_gain(v['no_gia'][m]),
                          replace=v['no_gia'][m]['replace']) for m in BOUNDS}
        x, y = self.values(a, basis, final_draws(n)), self.values(b, basis, final_draws(n))
        pooled = 100 * (sum(y) - sum(x)) / (sum(x) or 1)  # mean over six patterns × both ends
        self.votes += 1
        self.gia_flips += v['gia_flip']
        self.count(v['verdict'], ends, pooled, order)
        out = dict(verdict=v['verdict'], replace=v['replace'], six_verdict=v['six_verdict'],
                   no_gia_verdict=v['no_gia']['verdict'], gia_flip=v['gia_flip'],
                   ends=ends, no_gia=no_gia, gain=pooled, order=order)
        if self.rotated and v['verdict'] == CYCLE_LABEL:
            out.update(position_effect(pairs))
        return out

    def count(self, verdict, ends, pooled, order):
        """How often the majority of votes and the mean damage point to different teams."""
        c = self.conflicts
        c['votes'] += 1
        c['end_votes'] += len(ends)
        c['end_conflicts'] += sum((2*e['wins'] > e['n']) != (e['gain'] > 0) for e in ends.values())
        kind = ('replaced_with_lower_mean' if verdict == '교체' and pooled < 0 else
                'kept_against_higher_mean' if verdict == '유지' and pooled > 0 and not order else
                'position_against_higher_mean' if verdict == CYCLE_LABEL and pooled > 0 and not order else None)
        if kind:
            c[kind] += 1
            c['worst_'+kind+'_percent'] = max(c['worst_'+kind+'_percent'], abs(pooled))

    def summary(self, t, basis, n):
        rows = self.data[t, basis]
        draws = final_draws(n)
        out = {'boss': fmean(self.values(t, basis, draws))}
        logs = self.fc[t,basis]
        if all(d in logs for d in draws):
            out.update(fc_summary([event for d in draws for event in logs[d]],len(draws)))
        for e, m in enumerate(BOUNDS):
            out[m] = {bsc.PATTERNS[p]: fmean(rows[p, e, s] for s in range(n)) for p in range(PATTERN_COUNT)}
        return out


def staged_groups(cache, groups, basis, seeds, positive=False, *, incumbent=None):
    """Prelim on rotating patterns, several incumbents at once (one batched ensure per stage). Stage 0 covers all
    six patterns before any drop."""
    groups = {a: list(dict.fromkeys(bs)) for a, bs in groups.items()}
    for stage, cycles in enumerate(seeds[:2]):
        live = {a: bs for a, bs in groups.items() if bs}
        if not live:
            break
        bases = list(live) if incumbent is None else [incumbent]
        cache.ensure(bases + [v for bs in live.values() for v in bs], basis, prelim_draws(cycles))
        for a, bs in live.items():
            base = a if incumbent is None else incumbent
            scores = {b: cache.prelim(base, b, basis, cycles) for b in bs}
            bs.sort(key=lambda b: scores[b]['gain'], reverse=True)
            if positive:
                bs = [b for b in bs if scores[b]['gain'] > 0]
            if bs and stage == 0:
                top = scores[bs[0]]['gain']
                bs = bs[:4] + [b for b in bs[4:] if top - scores[b]['gain'] <= 2*scores[b]['se']]
            elif bs:
                bs = bs[:2]
            groups[a] = bs
    return groups


class HeldCache(BossCache):
    """Writes HeldTeam rows into the tables of a BossCache with an ensure() of its own, so that bounds() and summary()
    of that cache can read them."""
    ensure = BossCache.ensure       # the function of this file, also when a fight ledger wraps BossCache.ensure later

    def __init__(self, base):
        super().__init__(base.pool)
        self.data, self.fc, self.rates = base.data, base.fc, base.rates


GEAR_FINALISTS = 3                  # first places of the ranking that are fitted besides the generic main
GEAR_PASSES, GEAR_VOTES = 2, 9      # rounds of a walk over the items, votes per tried holder
GEAR_START = 50000                  # first of these votes, no search or final vote reaches it
RIFLE_REACH = 10                    # %: teams this close to the first place try their rifle holders before the finalists are named
SHOT_VOTES = 3                      # votes that count how often the rifle fires, only for holders of equal damage


def nearest(found, now, item, tracked):
    """Holder lists that differ from `now` in who holds `item`: per possible holder, nobody included, those that keep most
    of the other items where they are. An item that has to make room is tried with every other holder."""
    out = {}
    for h in found:
        if (who:=carriers(h,item))!=carriers(now,item):
            moved = sum(carriers(h,n)!=carriers(now,n) for n in tracked if n!=item)
            out.setdefault(who,{}).setdefault(moved,[]).append(h)
    return [h for by in out.values() for h in by[min(by)]]


def level(x, y):
    """Paired damage per vote: is y better than x, or worse by less than the error (the measure of 동급)?"""
    delta = [q-p for p,q in zip(x,y)]
    return sum(delta)>=0 or len(delta)>1 and -sum(delta)<POSITION_Z*stdev(delta)*sqrt(len(delta))


def boss_race(cache, groups, basis, seeds, blocked=None, rungs=()):
    """Same staging as race(); the final vote is compare_bounds on all six × both ends.
    rungs: successive halving inside the final (clearly losing challengers stop early)."""
    n = seeds[-1]
    finals = staged_groups(cache, {a: bs for a, bs in groups.items() if bs}, basis, seeds)
    finals = {a: bs for a, bs in finals.items() if bs}
    if rungs:
        finals = cache.halve_groups(finals, basis, rungs, n)
    cache.ensure([v for a, bs in finals.items() if bs for v in [a, *bs]], basis, final_draws(n))
    out = {}
    for a, bs in finals.items():
        votes = {b: cache.bounds(a, b, basis, n) for b in bs}
        if blocked is not None:
            blocked.extend((a, b, votes[b]) for b in bs if votes[b]['verdict'] in ('위치 의존', '제외'))
        winners = [b for b in bs if votes[b]['verdict'] == '교체']
        if len(winners) == 2 and cache.bounds(*winners, basis, n)['verdict'] == '교체':
            winners.reverse()
        if winners:
            out[a] = (winners[0], votes[winners[0]])
    return out


def composition(form, t):
    def count(ids):
        kinds = Counter(form.dealer.get(i, '기타') for i in ids)
        return {k: kinds.get(k, 0) for k in ('광역', '단일', '기타')}
    return dict(fc=count(t.back[:4]), reserve=count(t.back[4:]),
                fc_types=[form.dealer.get(i, '기타') for i in t.back[:4]])


class BossSearch:
    """STEP2/3 MAIN: the same climb, scored on boss body damage over six SP46 patterns, both ends."""
    def __init__(self, formation, cache, mode, length, seeds, passes, starts, rungs=()):
        self.form, self.cache, self.mode = formation, cache, mode
        self.basis = Basis(formation.gem, mode, length)
        self.seeds, self.passes = seeds, passes
        self.n = seeds[-1]
        self.rungs = tuple(r for r in rungs if r < self.n)
        self.starts = {k: formation.role_order(t) for k, t in starts.items()}
        formation.mirror_starts(self.starts)
        self.ends, self.trace, self.rounds = {}, defaultdict(list), {}
        self.ordered, self.order_checks = {}, {}
        self.blocked = []
        self.tracked = ()               # chosen_items() of the run, set by detect()
        self.lists, self.trials, self.holders, self.fitted = {}, {}, {}, {}
        self.gear_fights, self.gear_teams = 0, 0

    def climb(self, starts=None):
        active = {t: t for t in dict.fromkeys(starts or self.starts.values()) if t not in self.ends}
        if not active:
            return
        for group in by_layout(active):
            self._climb(group)

    def _climb(self,group):
        active = {t:t for t in group}
        slots = list(self.form.slots(group[0]))
        stopped = {}
        for turn in range(1, self.passes+1):
            before = dict(active)
            for slot in slots:
                groups = {t: [v for _, v in self.form.moves(t, slot)] for t in dict.fromkeys(active.values())}
                changes = boss_race(self.cache, groups, self.basis, self.seeds, self.blocked, self.rungs)
                for start, t in active.items():
                    if t in changes:
                        v, vote = changes[t]
                        self.trace[start].append(dict(slot=slot, team=asdict(v), vote=vote))
                        active[start] = v
            for start, t in before.items():
                self.rounds[start] = turn
                if t == active[start]:
                    stopped[start] = active.pop(start)
            if not active:
                break
        active.update(stopped)
        self.ends.update(active)

    def optimize(self, candidates):
        bases = dict.fromkeys(self.form.role_order(t) for t in candidates)
        pending = {t: list(self.form.orders(t,both_fronts=False)) for t in bases if t not in self.ordered}
        if not pending:
            return
        cache, basis, n = self.cache, self.basis, self.n
        for base, variants in pending.items():
            if not variants or variants[0] != base:
                raise ValueError('합법 역할 순서 필요')
        # One batched prelim / halving / final for every pending base.
        finals = staged_groups(cache, {b: vs[1:] for b, vs in pending.items()}, basis, self.seeds, positive=True)
        if self.rungs:
            finals = cache.halve_groups(finals, basis, self.rungs, n)
        cache.ensure([v for b, fs in finals.items() for v in (b, *fs)], basis, final_draws(n))
        for base, variants in pending.items():
            fs = finals.get(base, [])
            votes = {v: cache.bounds(base, v, basis, n, order=True) for v in fs}
            passed = [v for v in fs if votes[v]['verdict'] == '교체']
            winner = max(passed, key=lambda v: (sum(e['wins'] for e in votes[v]['ends'].values()), votes[v]['gain']),
                         default=base)
            self.ordered[base] = winner

            def roles(t):
                return [self.form.fc_roles[i] for i in t.back]
            self.order_checks[winner] = dict(
                baseline=base.back, baseline_roles=roles(base), selected=winner.back,
                selected_roles=roles(winner), tested=len(variants), finalists=len(fs),
                qualified=len(passed), labels=dict(Counter(v['verdict'] for v in votes.values())),
                changed=winner != base, core_changed=winner.back[:4] != base.back[:4],
                class_changed=roles(winner)[:4] != roles(base)[:4],
                reserve_changed=winner.back[4:] != base.back[4:],
                baseline_boss=fmean(cache.values(base, basis, final_draws(n))),
                selected_boss=fmean(cache.values(winner, basis, final_draws(n))),
                vs_role=votes.get(winner))

    def wins(self, a, b):
        return self.bounds(a, b)['verdict'] == '교체'

    def generic_vote(self,g,t):
        if t==g:
            return None
        if not order_only(g,t):
            return self.bounds(g,t,order=False)
        # The generic winner may itself be off canonical order. The challenger
        # against the role baseline must earn +0.5% on both ends, not vice versa.
        role = self.form.role_order(g)
        if role==g:
            return self.bounds(g,t,order=True)
        prior = self.bounds(role,g,order=True)
        vote = self.bounds(g,t,order=True)
        if role==t:
            take = prior['verdict']!='교체'
        elif role==self.form.role_order(t):
            # Same order search: the six-pattern winner already cleared its baseline.
            take = self.ordered[role]==t
        else:
            return vote
        # Preserve the directional observation separately from the role decision.
        decision = '교체' if take else '유지'
        return dict(vote, direct_verdict=vote['verdict'], role_vs_generic=prior,
                    verdict=decision, replace=take, gia_flip=prior['gia_flip'] if role==t else vote['gia_flip'])

    def ranking(self,generic_main=None):
        bases, ends = final_bases(self)
        self.optimize(bases)
        def selected(t):
            return self.ordered[self.form.role_order(t)]
        climbed = {selected(t) for t in ends}
        teams = set(map(selected,bases))
        draws = final_draws(self.n)
        measured = list(teams)
        if generic_main is not None:
            measured.append(generic_main)
        self.cache.ensure(measured,self.basis,draws)
        total = {t:sum(self.cache.values(t,self.basis,draws)) for t in teams}
        groups = defaultdict(set)
        for t in teams:
            if total[t]>0:
                groups[self.form.cost(t),t not in climbed].add(t)

        # Each tier uses the same final grid.
        self.tier = {t:k for k,g in groups.items() for t in g}
        return [t for tier in sorted(groups) for t in self.settle(groups[tier],total,generic_main if tier==min(groups) else None)]

    def settle(self, teams, total, generic_main=None):
        """Order of the teams of one tier by their duels. Pooled damage orders ties by combined gain against any
        common baseline, including a zero baseline."""
        ranked, remaining = [], set(teams)
        losses = {t:{v for v in remaining if t!=v and self.wins(t,v)} for t in remaining}
        while remaining:
            unbeaten = [t for t in remaining if not losses[t].intersection(remaining)]
            # Strict majority can cycle. Break a cycle by fewest losses, then gain.
            if not unbeaten:
                count = {t:len(losses[t] & remaining) for t in remaining}
                unbeaten = [t for t in remaining if count[t]==min(count.values())]
            def priority(t):
                vote = self.generic_vote(generic_main,t) if generic_main and not ranked else None
                wins = vote is not None and vote['verdict']=='교체'
                return (not wins,-total[t],t.front,t.back,t.assist,t.wind)
            winner = min(unbeaten,key=priority)
            ranked.append(winner)
            remaining.remove(winner)
        return ranked

    # -- holders of the ticked items and of the rifle. Before fit() every team stands for itself.
    tracked, fitted = (), {}        # nothing to choose. __init__ gives every search its own

    def held(self, t):
        return self.fitted.get(t,t)

    def bounds(self, a, b, order=None):
        """cache.bounds with the best holders of both teams."""
        return self.cache.bounds(self.held(a),self.held(b),self.basis,self.n,order=order_only(a,b) if order is None else order)

    def look_up(self, teams):
        """Holder lists of the teams, the simulator's own one first."""
        new = [t for t in dict.fromkeys(teams) if t not in self.lists]
        self.lists.update(zip(new,self.cache.pool.map(holder_options,[(t,self.basis) for t in new])))

    def trial(self, pairs):
        """Damage per vote of (team, holder list) on votes of their own, each pair once."""
        new = [x for x in dict.fromkeys(pairs) if x not in self.trials]
        votes = [[(k,e,s+GEAR_START) for k,e,s in final_draws(GEAR_VOTES)[12*v:12*v+12]] for v in range(GEAR_VOTES)]
        jobs = [(hold(t,h),self.basis,tuple(d)) for t,h in new for d in votes]
        rows = [sum(row[0] for row in x) for x in self.cache.pool.map(boss_rows,jobs)]
        self.trials.update((x,rows[len(votes)*n:len(votes)*(n+1)]) for n,x in enumerate(new))
        self.gear_fights += 12*len(jobs)

    def worth(self, t, h):
        return sum(self.trials[t,h])

    def same_ticks(self, t, h):
        """The lists of t that differ from h in the holder of the rifle only."""
        ticks = [n for n in self.tracked if n!=RIFLE]
        return [x for x in self.lists[t] if all(carriers(x,n)==carriers(h,n) for n in ticks)]

    def walk(self, now):
        """{team: first list} -> the best lists found by giving one item after the other, the item with the most possible
        holders first, to the holder, or nobody, with the most damage. The second round sees the choices of the first."""
        order = {t:sorted(self.tracked,key=lambda n:-len({carriers(h,n) for h in self.lists[t]})) for t in now}
        for step in range(GEAR_PASSES*len(self.tracked)):
            tries = {t:[h,*nearest(self.lists[t],h,order[t][step%len(self.tracked)],self.tracked)] for t,h in now.items()}
            self.trial([(t,h) for t,hs in tries.items() for h in hs])
            now = {t:max(hs,key=lambda h:self.worth(t,h)) for t,hs in tries.items()}        # the first of equals = stay
        return now

    def fit(self, teams):
        """Best holders of the ticked items and of the rifle for each team. Two walks, from the simulator's own assignment
        and from the best one without any ticked item. The better end, both starts and the other rifle holders that are
        not clearly worse then fight the final votes and the most damage counts: a team is never worse than without its
        ticks. Rifle holders within the error of the best: the one who fires more often, then the order of the simulator."""
        if not self.tracked:
            return
        teams = [t for t in dict.fromkeys(teams) if t not in self.holders]
        self.look_up(teams)
        self.holders.update((t,self.lists[t][0]) for t in teams)
        teams = [t for t in teams if len(self.lists[t])>1]
        if not teams:
            return
        cache, basis, extra, draws = self.cache, self.basis, HeldCache(self.cache), final_draws(self.n)
        ticks = [n for n in self.tracked if n!=RIFLE]
        free = {t:[h for h in self.lists[t] if not any(carriers(h,n) for n in ticks)] for t in teams}
        self.trial([(t,h) for t in teams for h in (self.lists[t][0],*free[t])])
        bare = {t:max(free[t] or self.lists[t][:1],key=lambda h:self.worth(t,h)) for t in teams}
        ends = [self.walk(x) for x in ({t:self.lists[t][0] for t in teams},bare)]
        best = {t:max((x[t] for x in ends),key=lambda h:self.worth(t,h)) for t in teams}
        self.trial([(t,h) for t in teams for h in self.same_ticks(t,best[t])])
        final = {}
        for t in teams:
            close = [h for h in self.same_ticks(t,best[t]) if level(self.trials[t,best[t]],self.trials[t,h])]
            final[t] = {h:t if h==self.lists[t][0] else hold(t,h) for h in dict.fromkeys((self.lists[t][0],best[t],bare[t],*close))}
        cache.ensure(teams,basis,draws)
        extra.ensure([x for xs in final.values() for x in xs.values() if x not in self.holders],basis,draws)
        self.gear_teams += len(teams)
        equal = {}
        for t,xs in final.items():
            votes = {h:[sum(cache.values(x,basis,draws[lo:lo+12])) for lo in range(0,len(draws),12)] for h,x in xs.items()}
            top = max(votes,key=lambda h:sum(votes[h]))
            equal[t] = [top,*(h for h in self.same_ticks(t,top) if h in votes and h!=top and level(votes[top],votes[h]))]
        jobs = [(t,h,final_draws(SHOT_VOTES)[lo:lo+12]) for t,hs in equal.items() if len(hs)>1 for h in hs for lo in range(0,12*SHOT_VOTES,12)]
        shots = Counter()
        for (t,h,_),n in zip(jobs,cache.pool.map(rifle_shots,[(hold(t,h),basis,tuple(d)) for t,h,d in jobs])):
            shots[t,h] += n
        self.gear_fights += extra.fights+12*len(jobs)
        for t,hs in equal.items():
            self.holders[t] = min(hs,key=lambda h:(-shots[t,h],min(map(rifle_order,carriers(h,RIFLE)),default=0)))
            if self.holders[t]!=self.lists[t][0]:
                self.fitted[t] = final[t][self.holders[t]]

    def finalists(self, ranked):
        """The first places that are fitted. A better rifle holder can lift a team that is close behind the first one, so
        every such team tries its holders before the places are given."""
        first = [t for t in ranked if self.tier[t]==self.tier[ranked[0]]]
        total = {t:sum(self.cache.values(t,self.basis,final_draws(self.n))) for t in first}
        near = [t for t in first if total[t]>=(1-RIFLE_REACH/100)*max(total.values())]
        self.look_up(near)
        rifles = {t:hs for t in near if len(hs:=self.same_ticks(t,self.lists[t][0]))>1}
        self.trial([(t,h) for t,hs in rifles.items() for h in hs])
        lift = {t:max(self.worth(t,h) for h in hs)/(self.worth(t,hs[0]) or 1) for t,hs in rifles.items()}
        if max(lift.values(),default=1)>1:
            first[1:] = sorted(first[1:],key=lambda t:-total[t]*lift.get(t,1))
        return first[:GEAR_FINALISTS]

    def arm(self, ranked, generic_main):
        """The gear step after ranking(): holders for the generic main and the first places, then their order again with
        the best holders of each. One call for every run, nothing happens when there is nothing to choose."""
        if not self.tracked:
            return ranked
        first = self.finalists(ranked)
        self.fit([generic_main,self.form.role_order(generic_main),*first])
        total = {t:sum(self.cache.values(self.held(t),self.basis,final_draws(self.n))) for t in first}
        return self.settle(first,total,generic_main)+[t for t in ranked if t not in first]

    def finish(self, main, v, k, j, options, extra=None):
        """Common option card: order search for the finalist, then the six-pattern vote vs main."""
        cache, basis, n = self.cache, self.basis, self.n
        v = alternative_order(self,v)
        self.fit([main, v])
        vote = self.bounds(main, v, order=False)
        out = dict(basis=basis.label(), team=show(v, basis), order=self.order_checks[v],
                   slot=None if k is None else k+1,
                   removed=[i for i in main.ids if i not in v.ids], added=[i for i in v.ids if i not in main.ids],
                   loss=-vote['gain'], vote=vote_ids(vote), possibilities=len(options),
                   composition=composition(self.form, v), score='boss_body_six_patterns')
        out.update(extra or {})
        return out, v

    def member_picks(self, main, options):
        """Run both prelims within each member, batching only stage survivors."""
        by = defaultdict(list)
        slot = {}
        for v, k, j in options:
            if v not in slot:
                slot[v] = (k, j)
                by[j].append(v)
        groups = staged_groups(self.cache, by, self.basis, self.seeds, incumbent=main)
        return slot, {j: vs[0] for j, vs in groups.items()}

    def replacement(self, main, options, assault=False):
        """Smallest loss among actual replacements, measured on the same six patterns."""
        if not options:
            return None
        cache, basis, n = self.cache, self.basis, self.n
        teams, picks = self.member_picks(main, options)
        finals = sorted(picks.values(), key=lambda v:
                        cache.prelim(main, v, basis, self.seeds[1])['gain'], reverse=True)[:2]
        cache.ensure([main, *finals], basis, final_draws(n))
        v = max(finals, key=lambda t: cache.bounds(main, t, basis, n, order=False)['gain'])
        k, j = teams[v]
        extra = dict(finalists=len(finals), direction=self.form.dealer[main.back[k]]+'→'+self.form.dealer[j])
        if assault:
            extra['promoted'] = j if j in main.back[4:] else None
            extra.update(assault_ready=True, label='어설트 대응')
        return self.finish(main, v, k, j, options, extra)

    def type_and_assault(self, a):
        """No structural assault rule. Without a single-target dealer in FC back 1-4, the smallest-loss
        AoE->single replacement inside FC 1-4 is flagged '어설트 대응' and shown under the main."""
        options = list(dict.fromkeys(self.form.alternatives(a, 'type')))
        found = self.replacement(a, options)
        alt = found[0] if found else dict(basis=self.basis.label(), reason='보유·배치 조건에서 바꿀 자리 없음')
        single = [i for i in a.back[:4] if self.form.dealer.get(i) == '단일']
        if single:
            return alt, dict(needed=False, reason='FC 1~4번에 단일 딜러 있음', singles=single)
        aoe = list(dict.fromkeys(self.form.alternatives(a,'assault')))
        reserve_only,reason = self.form.assault_status(a)
        pick = self.replacement(a, aoe, assault=True) if aoe else None
        if found and pick and found[1] == pick[1]:
            alt.update(assault_ready=True, label='어설트 대응')
        return alt, dict(needed=True, card=pick[0] if pick else None,
                         reserve_only=reserve_only, reason=None if pick else reason)

    def survival(self, main, kind):
        """STEP3: healer / tank / 열풍 options on the six-pattern basis (STEP1 rules, six-pattern votes).
        Per incoming member the prelim keeps its best placement; that one gets the full final grid.
        healer = most heals received per ally-minute (R, then H); tank = smallest loss within the
        best tank tier; wind = head-to-head, a challenger replaces only with '교체' at both ends."""
        basis, n, cache, form = self.basis, self.n, self.cache, self.form
        if kind == 'wind' and (self.mode != 'manual' or CHIHIRO not in form.owned):
            return None
        options = list(dict.fromkeys(form.alternatives(main, kind)))
        if not options:
            return form.no_option(main,kind,basis)
        if kind == 'tank':
            def tier(j):
                return min((TANKS.index(r), form.lanes['front'].index(j)) for r in form.roles[j] if r in TANKS)
            priority = min(tier(j) for _, _, j in options)
            options = [opt for opt in options if tier(opt[2]) == priority]
        slot, picks = self.member_picks(main, options)
        cache.ensure([main, *picks.values()], basis, final_draws(n))
        loss = {j: -cache.bounds(main, v, basis, n, order=False)['gain'] for j, v in picks.items()}
        if kind == 'healer':
            j = max(picks, key=lambda i: cache.received(picks[i], basis, i))
        elif kind == 'wind':
            j = next(iter(picks))
            for challenger in picks:
                if challenger != j and cache.bounds(picks[j], picks[challenger], basis, n)['verdict'] == '교체':
                    j = challenger
        else:
            j = min(picks, key=loss.get)
        extra = dict(members=len(picks), losses={i: loss[i] for i in picks})
        out, v = self.finish(main, picks[j], slot[picks[j]][0], j, options, extra)
        if kind == 'healer':
            r, h = cache.received(v, basis, j)
            out.update(received_per_ally_minute=r, potential_per_minute=h,
                       rates={i: cache.received(picks[i], basis, i) for i in picks})
        return out

    def sensitivity(self, a, b):
        """STEP3: the STEP1 probes (DEF 20 / 33, range 1) on the six-pattern basis. flip = the runner-up
        b wins at BOTH ends under the probe (agree-only). A probe whose first rung reproduces the
        base values exactly for both teams is reported as no_effect and not run further."""
        cache, n = self.cache, self.n
        out = {}
        for mod in PROBES:
            probe = replace(self.basis, **mod)
            first = final_draws(min(self.rungs[0], n) if self.rungs else n)
            cache.ensure([a, b], probe, first)
            if all(cache.data[t, probe][d] == cache.data[t, self.basis][d] for t in (a, b) for d in first):
                out[str(mod)] = dict(flip=False, verdict=None, no_effect=True, seeds=len(first)//12)
                continue
            cache.ensure([a, b], probe, final_draws(n))
            v = cache.bounds(a, b, probe, n)
            out[str(mod)] = dict(flip=v['verdict'] == '교체', verdict=v['verdict'], no_effect=False, seeds=n,
                                 ends=v['ends'], gain=v['gain'])
        return out

    def party_card(self, t, source):
        cache, basis, n = self.cache, self.basis, self.n
        cache.ensure([t], basis, final_draws(n))
        return dict(source=source, team=show(t, basis), composition=composition(self.form, t),
                    fc_single=any(self.form.dealer.get(i) == '단일' for i in t.back[:4]),
                    approximations=cache.pool.submit(labels, t, basis).result(),
                    summary=cache.summary(self.held(t), basis, n), order=self.order_checks.get(t))

    def result(self, generic, sensitivity=True):
        """generic = the finished STEP1 Search of the same card (generic adds), kept side by side.

        STEP3 display rules (user 12/19):
        1. cycle: the six-pattern #1 must beat the generic main at BOTH ends to become the main.
           Otherwise the generic main stays the main and the six-pattern party sits right below,
           labelled '위치 의존' (ends disagree) or '유지' (loses at both ends).
        2. peer: when #1 vs #2 is position-dependent, the pair is '동급', shown side by side,
           incumbent (#1) first."""
        t0, f0 = perf_counter(), self.cache.fights
        v0, g0 = self.cache.votes, self.cache.gia_flips
        d0, s0 = self.cache.dropped, self.cache.saved
        self.climb()
        ranked = self.ranked = self.ranking(generic.ranked[0])
        if not ranked:
            return no_damage(self.basis)
        basis, n = self.basis, self.n
        g = generic.ranked[0]
        cache = self.cache
        cache.ensure([g], basis, final_draws(n))
        ranked = self.ranked = self.arm(ranked,g)
        top = ranked[0]
        vs_generic = self.generic_vote(g,top)
        six_label = vs_generic['verdict'] if vs_generic else '동일 편성'
        second = ranked[1] if len(ranked) > 1 else None
        if second and isinstance(self.form, Formation) and self.form.cost(second)>self.form.cost(top):
            second = None
        vs_second = self.bounds(top, second) if second else None
        kept, rule, pair_label = arrange(six_label, vs_second['verdict'] if vs_second else None)
        if kept and not sum(cache.values(self.held(g),basis,final_draws(n))):
            kept,rule,pair_label = False,None,None
        a = g if kept else top
        # Ends that split within the error are peers, not a matter of position. The decision stays the same.
        noise = kept and six_label == CYCLE_LABEL and vs_generic.get('position') is False
        if rule == 'cycle':
            pair = dict(label=PEER_LABEL if noise else pair_label, rule=rule,
                        note='6종 1위와 일반 메인이 오차 안에서 비슷함 → 일반 메인 유지' if noise else
                             '6종 1위가 일반 메인을 두 끝 모두 이기지 못함 → 일반 메인 유지',
                        teams=[self.party_card(g, 'generic_main'), self.party_card(top, 'six_top')],
                        vote=vote_ids(vs_generic))
        elif rule == 'second':
            pair = dict(label=pair_label, rule=rule, note='1위 vs 2위가 두 끝에서 갈림 → 동급, 기존(1위) 먼저',
                        teams=[self.party_card(top, 'six_top'), self.party_card(second, 'six_second')],
                        vote=vote_ids(vs_second))
        else:
            pair = None
        runner = top if kept else second
        alt, assault = self.type_and_assault(a)
        gia = self.gia_report(top, vs_generic, vs_second, v0, g0)
        survival = {k: self.survival(a, k) for k in ('healer', 'tank', 'wind')}
        flips = self.sensitivity(a, runner) if sensitivity and runner is not None and runner != a else {}
        names = {lane: [roster()[i] for i in getattr(a, lane)] for lane in ('front', 'back', 'assist')}
        approx = cache.pool.submit(labels, a, basis).result()
        main_label = PEER_LABEL if noise else six_label
        tags = [main_label] + ([PEER_LABEL] if pair and pair['label'] == PEER_LABEL else [])
        if '제외' in (six_label, vs_second and vs_second['verdict']):
            tags.append('제외')
        return dict(
            basis=basis.label(), score='boss_body_six_patterns', main={**show(a, basis), 'names': names},
            pair=pair, assault=assault,
            main_source='generic' if kept else 'six',
            labels=list(dict.fromkeys(tags)),
            verdict=dict(vs_generic=six_label, vs_second=vs_second['verdict'] if vs_second else None,
                         main_source='generic' if kept else 'six'),
            votes=dict(vs_generic=vote_ids(vs_generic), vs_second=vote_ids(vs_second)),
            approximations=approx, composition=composition(self.form, a),
            order=self.order_checks.get(a) or dict(basis='generic', **(generic.order_checks.get(a) or {})),
            needs=self.form.gaps(a),
            alternatives=dict(type=alt, assault=assault.get('card'), **survival),
            flips=flips, runner_up=asdict(runner) if runner is not None else None,
            summary=cache.summary(self.held(a), basis, n), generic_main=asdict(g), six_top=asdict(top),
            differs_from_generic=diff(g, a), six_differs_from_generic=diff(g, top),
            generic_composition=composition(self.form, g), six_composition=composition(self.form, top),
            generic_summary=cache.summary(self.held(g), basis, n),
            ranking=[dict(**asdict(t), order=self.order_checks[t]) for t in ranked],
            starts={name: dict(start=place(ranked,self.ordered.get(self.form.role_order(t),t)),
                               end=place(ranked,self.ordered[self.form.role_order(self.ends[t])]) if t in self.ends else None,
                               passes=self.rounds.get(t), moves=[{**m, 'vote': vote_ids(m['vote'])} for m in self.trace[t]])
                    for name, t in self.starts.items()},
            blocked=[dict(incumbent=asdict(x), challenger=asdict(y), vote=vote_ids(v)) for x, y, v in self.blocked],
            blocked_labels=dict(Counter(v['verdict'] for _, _, v in self.blocked)),
            gia_check=gia,
            draws=dict(prelim_cycles=list(self.seeds[:2]), final_seeds=n, per_team_final=len(final_draws(n)),
                       rungs=list(self.rungs)),
            halving=dict(dropped=cache.dropped - d0, saved_fights=cache.saved - s0),
            cost=dict(fights=cache.fights - f0, seconds=perf_counter() - t0))

    def gia_report(self, a, vs_generic, vs_second, v0, g0):
        """Report only (12/19 user: 기아 >1/2 boss selection confirmed in game). Would the
        s43d-review check (기아-free vote must agree) have changed this card's six-pattern #1?"""
        def reaches(end):
            return any(self.ordered.get(self.form.role_order(v)) == a
                       for v in self.form.front_orders(end))
        path = [m for t in dict.fromkeys(self.starts.values()) if t in self.ends
                and reaches(self.ends[t])
                for m in self.trace[t] if m['vote'].get('gia_flip')]
        order = self.order_checks[a]['vs_role']
        reasons = []
        if vs_generic and vs_generic.get('gia_flip'):
            reasons.append('일반 메인 대비 판정')
        if path:
            reasons.append(f'메인에 이른 슬롯 교체 {len(path)}건')
        if order and order.get('gia_flip'):
            reasons.append('메인 백 순서')
        return dict(applied=False, votes=self.cache.votes - v0, flipped_votes=self.cache.gia_flips - g0,
                    main_would_change=bool(reasons), reasons=reasons,
                    vs_second_flip=bool(vs_second and vs_second.get('gia_flip')))


def arrange(vs_generic, vs_second):
    """STEP3 display rules (user 12/19). Inputs are labels: six #1 vs generic main (incumbent
    generic) and six #1 vs six #2 (incumbent #1). Returns (keep generic main, pair rule, pair label).
    1. cycle: six #1 must win at BOTH ends ('교체'); '위치 의존' or '유지' keeps the generic main with
       the six #1 right below under that label. '제외' keeps the generic main with no pair.
    2. peer: otherwise, #1 vs #2 '위치 의존' -> '동급' pair, incumbent first."""
    if vs_generic in (CYCLE_LABEL, '유지', '제외'):
        return True, (None if vs_generic == '제외' else 'cycle'), (None if vs_generic == '제외' else vs_generic)
    if vs_second == CYCLE_LABEL:
        return False, 'second', PEER_LABEL
    return False, None, None


def diff(g, a):
    out = [dict(lane=lane, slot=k+1, generic=x, main=y)
           for lane in ('front', 'back', 'assist')
           for k, (x, y) in enumerate(zip(getattr(g, lane), getattr(a, lane))) if x != y]
    for lane in ('front', 'back', 'assist'):
        gx, ax = getattr(g, lane), getattr(a, lane)
        for k in range(min(len(gx), len(ax)), max(len(gx), len(ax))):
            out.append(dict(lane=lane, slot=k+1, generic=gx[k] if k < len(gx) else None,
                            main=ax[k] if k < len(ax) else None))
    return out


def vote_ids(v):
    if not v:
        return v
    return {k: ({i: str(x) for i, x in v[k].items()} if k == 'excluded' else v[k]) for k in v}


def no_damage(basis):
    return dict(basis=basis.label(),no_damage=True,reason='보스 피해가 확인된 편성이 없어 순위를 내지 않았어요.')


def place(ranked,t):
    return ranked.index(t)+1 if t in ranked else None


def digest(obj):
    # Round-trip once so integer map keys and tuples match the on-disk representation.
    normalized = json.loads(json.dumps(obj,allow_nan=False))
    return hashlib.sha256(json.dumps(normalized,sort_keys=True,separators=(',',':')).encode()).hexdigest()


REPLACE_SECONDS = 10.


def atomic_json(path,obj):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with tmp.open('w',encoding='utf-8') as f:
            json.dump(obj,f,ensure_ascii=False,indent=1,allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        until = monotonic()+REPLACE_SECONDS
        while True:
            try:
                tmp.replace(path)
                break
            except PermissionError:         # Windows: somebody has the file open for reading
                if monotonic() >= until:
                    raise
                sleep(.05)
    finally:
        tmp.unlink(missing_ok=True)


def team_from(obj):
    t = Team(obj['crystal'],tuple(obj['front']),tuple(obj['back']),tuple(obj['assist']),obj['wind'])
    if type(t.wind)!=bool or any(type(i)!=int for i in t.ids):
        raise ValueError('잘못된 편성 값')
    return t


def check_teams(node,form,basis,unlocked):
    """Walk all nested cards, alternatives, explanatory teams and internal traces."""
    if isinstance(node,(list,tuple)):
        for item in node:
            check_teams(item,form,basis,unlocked)
    elif isinstance(node,dict):
        if ('crystal' in node or 'wind' in node) and any(k in node for k in ('front','back','assist')):
            t = team_from(node)
            if (not unlocked or not form.feasible(t) or (t.wind and basis.mode!='manual')
                    or len(set(t.assist).intersection(form.mana))<form.required
                    or node.get('basis',basis.label())!=basis.label()):
                raise ValueError('출력 편성 자격 불일치')
        for key,value in node.items():
            if key in ('team','main','generic_main','runner_up','six_top','incumbent','challenger') and value is not None:
                if isinstance(value,dict):
                    team_from(value)
                elif key!='main':
                    raise ValueError('편성 형식 오류')
            check_teams(value,form,basis,unlocked)


PREFERENCE_LABELS = {
    'reserveOnly':'예비 전용 멤버를 백 1~4번에 배치',
    'healerFifth':'5번 전용 힐러를 다른 자리에 배치',
    'mainHealerCore':'주 힐러를 백 5~6번에 배치',
    'onlyIfNoMainHealer':'주 힐러 보유 시에도 임시 힐러 허용',
}


def decorate(node,form,identity,generation):
    if isinstance(node,list):
        for child in node:
            decorate(child,form,identity,generation)
    if not isinstance(node,dict):
        return
    team = node.get('main') or node.get('team')
    if 'crystal' in node and 'back' in node:
        team = node
    if isinstance(team,dict) and 'back' in team:
        t = team_from(team)
        if 'team' in node:
            node.update(fingerprint=identity,generation=generation)
        node['warnings'] = warnings(t)
        node['relaxed'] = sorted(form.violations(t))
        if node['relaxed']:
            changes = ', '.join(PREFERENCE_LABELS[k] for k in node['relaxed'])
            node['relaxation_reason'] = (f'보유 멤버로 {len(t.front)}+{len(t.back)} 자리를 채우려면 '
                                         f'다음 조건을 완화해야 해요. {changes}')
    for key,child in node.items():
        if key not in ('generic','_internal'):
            decorate(child,form,identity,generation)


def shown_teams(card):
    """(node that carries the warnings, its team) for every party a reader sees on this card."""
    nodes = [(card,card['main'])] if 'main' in card else []
    nodes += [(x,x['team']) for x in (card.get('pair') or {}).get('teams',())]
    options = [*card.get('alternatives',{}).values(),(card.get('assault') or {}).get('card')]
    return [(node,team_from(t)) for node,t in nodes+[(x,x['team']) for x in options if x and 'team' in x]]


def attach_gear(pool,card,basis,search,run):
    """Who holds each ticked item, and who the rifle, for every shown team: item member or None."""
    nodes, known, chosen = shown_teams(card), dict(getattr(search,'lists',{})), getattr(search,'holders',{})
    missing = [t for t in dict.fromkeys(t for _,t in nodes) if t not in known]
    known.update(zip(missing,pool.map(holder_options,[(t,basis) for t in missing])))
    for node,t in nodes:
        who = chosen.get(t,known[t][0])
        if run.gear is not None:
            node['tracked_gear'] = {item:next(iter(carriers(who,item)),None) for item in run.gear if item in TRACKED.values()}
        node['tracked_gear_fitted'] = t in chosen       # False: the simulator's own choice
        first = lambda h: min(carriers(h,RIFLE),key=t.ids.index,default=None)      # who gets the effect if two carry it
        node['rifle'] = dict(item=RIFLE,holder=first(who),possible=sorted({first(h) for h in known[t]}-{None}))


def attach_effects(pool,card,basis,cache=None,fitted=None):
    """ON: effect_warnings from the issue list of real fights of each shown team. With cache these Python fights
    must also reproduce the damage the search used (all twelve of vote 0 for the main team)."""
    nodes = shown_teams(card)
    if not nodes:
        return
    main = nodes[0][1]
    fitted = fitted or {}
    teams = list(dict.fromkeys(t for _,t in nodes))
    jobs = [(fitted.get(t,t),basis,tuple(final_draws(1)) if cache and t==main else ((0,0,0),)) for t in teams]
    found = {}
    for shown,(t,_,draws),(damage,rows) in zip(teams,jobs,pool.map(inspect,jobs)):
        found[shown] = effect_warnings(rows)
        have = cache.data[t,basis] if cache else {}
        if any(have.get(d,v)!=v for d,v in zip(draws,damage)):
            raise RuntimeError('표시 편성의 재계산이 탐색 결과와 달라요.')
    for node,t in nodes:
        node['effect_warnings'] = found[t]


def stamp(card,form,identity,generation,stage):
    decorate(card,form,identity,generation)
    card.update(fingerprint=identity,generation=generation,stage=stage)
    card['checksum'] = digest(card)


def check_card(card,form,basis,unlocked,identity,generation,stage):
    if (card['fingerprint']!=identity or card['generation']!=generation or card['stage']!=stage
            or card['basis']!=basis.label()
            or digest({k:v for k,v in card.items() if k!='checksum'})!=card['checksum']):
        raise ValueError('카드 세대 불일치')
    if 'main' in card:
        if not card['ranking'] or not card['summary']['boss']>0 or not form.legal(team_from(card['main'])):
            raise ValueError('완료 카드 누락 또는 무효')
        if any(not form.legal(team_from(t)) for t in card['ranking']):
            raise ValueError('순위 편성 자격 불일치')
    elif not card.get('reason') or (unlocked and form.layouts and not card.get('no_damage')):
        raise ValueError('미완료 카드')
    if stage=='boss':
        check_card(card['generic'],form,basis,unlocked,identity,generation,'generic')
    check_teams(card,form,basis,unlocked)


def stage_path(path,key):
    return Path(path).with_suffix(f'.generic{key}.json')


def snapshot(cards,entry,identity):
    return dict(fingerprint=identity,generation=entry['generation'],
                searches={gem:dict(starts={k:asdict(v) for k,v in s.starts.items()},
                                   ranked=[asdict(v) for v in s.ranked],
                                   order=s.order_checks[s.ranked[0]],free=[asdict(v) for v in s.free])
                          for gem,s in cards.items()})


def length_identity(report,key):
    return digest([report['fingerprint'],int(key)])


def validate_length(pair,entry,formations,key,report):
    generation = entry['generation']
    identity = length_identity(report,key)
    if not generation or identity!=entry['fingerprint'] or entry['cached_fights']<0:
        raise ValueError('세대 불일치')
    done = entry.get('boss_cards',{})
    if not set(done)<=set(GEMS):
        raise ValueError('알 수 없는 카드')
    for gem,form in formations.items():
        basis = Basis(gem,report['mode'],int(key))
        check_card(pair[gem],form,basis,report['unlocks'][gem],identity,generation,
                   'boss' if gem in done else 'generic')
        if gem in done:
            if done[gem]['checksum']!=pair[gem]['checksum']:
                raise ValueError('결선 기록 불일치')
            if not all(k in done[gem] for k in ('seconds','fights','saved_fights','dropped','by_rung')):
                raise ValueError('결선 비용 누락')


class Damaged(ValueError):
    """A length of this very run that cannot be taken over."""


def restore(prev,resume,key,report,forms,boss):
    """Only publish after validating the entire length. Never deserialize executable objects.
    None = the checkpoint does not hold this length."""
    if not prev:
        return None
    try:
        if key not in prev['by_length']:
            return None
        if type(prev.get('seconds')) not in (float,int) or not 0<=prev['seconds']<float('inf'):
            raise ValueError('경과 시간 오류')
        entry = dict(prev['by_length'][key])
        pair = {g:prev['cards'][g][key] for g in GEMS}
        validate_length(pair,entry,forms,key,report)
        active = {g for g,c in pair.items() if 'main' in c or 'generic' in c}
        done = set(entry.get('boss_cards',{}))
        if (not boss and done) or not done<=active:
            raise ValueError('카드 단계 불일치')
        if not boss or not active or ('boss_seconds' in entry and done==active):
            if boss and active:
                if (entry['boss_fights']!=sum(d['fights'] for d in entry['boss_cards'].values())
                        or entry['halving']['saved_fights']!=sum(d['saved_fights'] for d in entry['boss_cards'].values())):
                    raise ValueError('전투 수 불일치')
            return entry,pair,None,None
        if 'boss_seconds' in entry:
            raise ValueError('카드 단계 불일치')
        state = read(stage_path(resume,key))
        if (state['fingerprint']!=entry['fingerprint'] or state['generation']!=entry['generation']
                or digest(state)!=entry['state_checksum'] or set(state['searches'])!=active):
            raise ValueError('일반 단계 파일 불일치')
        cards = {}
        for gem,s in state['searches'].items():
            form = forms[gem]
            check_teams(s,form,Basis(gem,report['mode'],int(key)),True)
            starts = {k:team_from(v) for k,v in s['starts'].items()}
            ranked = [team_from(v) for v in s['ranked']]
            generic = pair[gem].get('generic',pair[gem])
            if not starts or ranked[0]!=team_from(generic['main']) or not all(
                    form.legal(t) for t in [*starts.values(),*ranked]):
                raise ValueError('일반 단계 편성 불일치')
            cards[gem] = SimpleNamespace(form=form,starts=starts,ranked=ranked,
                                         order_checks={ranked[0]:s['order']},
                                         free=[team_from(v) for v in s['free']])
        return entry,pair,cards,state
    except (OSError,KeyError,TypeError,ValueError,IndexError,AttributeError,OverflowError) as x:
        raise Damaged(f'{type(x).__name__}: {x}') from x


IDENTITY = (('mode','운용'),('owned','보유'),('growth','돌파'),('locks','사용 불가 멤버'),('unlocks','크리스탈 해금'),
            ('equipment','장비'),('seeds','일반 시드'),('boss_seeds','6종 시드'),('passes','탐색 횟수'),
            ('policy_compare','정책 비교'),('boss_rule','6종 규칙'),('layout_policy','배치 규칙'),('charger_duty','마나역 의무 수'),('charger_sets','마나역 시작 조합'),('gear','보유 유니크 장비'))
RUN_IDENTITY = (('effects','효과 방식'),('backend','계산 방식(파이썬·Rust)'),('seed_rule','시드 규칙'),('line_scale','HP 줄'),
                ('switches','ON 스위치'),('account','계정 전투 자료'),('policy','판정 기준'),('assumptions','보스 가정'),
                ('fights','전투 설정'))


def foreign(prev,report):
    """Why a checkpoint belongs to another run. Empty list = same run."""
    if prev.get('fingerprint')==report['fingerprint']:
        return []
    now = json.loads(json.dumps(report))
    why = [name for key,name in IDENTITY if prev.get(key)!=now.get(key)]
    old, new = prev.get('run') or {}, now.get('run') or {}      # only ON runs report it
    why += [name for key,name in (RUN_IDENTITY if old and new else RUN_IDENTITY[:1]) if old.get(key)!=new.get(key)]
    old, new = prev.get('simulator') or {}, now['simulator']
    changed = sorted(Path(k).name for k in old.keys()|new.keys() if old.get(k)!=new.get(k))
    if changed:
        why.append(f"엔진·시뮬레이터·자료 파일 {len(changed)}개({', '.join(changed[:5])})")
    return why or ['그 밖의 입력']


def set_aside(path,prev=None,copy=False):
    """Keep a checkpoint and its generic stages instead of writing over them, under a name that is still free.
    copy: the run goes on with parts of the files. Returns the new name, None when there was nothing."""
    path = Path(path)
    files = [f for f in [path,*(stage_path(path,n) for n in LENGTHS)] if f.is_file()]
    if not files:
        return None
    if prev is None:
        try:
            prev = read(path)
        except (OSError,ValueError):
            pass
    tag = str((prev.get('fingerprint') if isinstance(prev,dict) else None) or uuid.uuid4().hex)[:8]

    def name(file,n):
        return file.with_name(f"{file.stem}.kept-{tag}{f'-{n}' if n>1 else ''}{file.suffix}")
    n = 1
    while any(name(f,n).exists() for f in files):
        n += 1
    for file in files:
        shutil.copy2(file,name(file,n)) if copy else file.replace(name(file,n))
    return name(path,n).name


def native_state(_=None):
    """Counters of this worker's attached simulator, for native_counts."""
    sleep(.02)      # leaves the other calls to the other workers
    return os.getpid(), BACKEND.fights, dict(BACKEND.fallback)


def native_counts(pool):
    """Counter over all workers: 'fights', and one entry per reason for a fight handed back to Python. The counters
    live in the workers, so every idle worker is asked until all have answered. {} without a native simulator."""
    pids = set(getattr(pool,'_processes',None) or {os.getpid()})
    seen = {}
    for _ in range(100):
        for pid,fights,reasons in pool.map(native_state,range(2*len(pids))):
            seen[pid] = Counter({'fights':fights,**reasons})
        if pids<=seen.keys():
            return sum(seen.values(),Counter())
    raise RuntimeError('작업자의 계산 방식 집계를 읽지 못했어요.')


def native_probe(job):
    """One generic fight and one per end: {reason: fights handed back to Python} for this condition."""
    before = Counter(BACKEND.fallback)
    sample((*job,0,1))
    boss_rows((*job,((0,0,0),(0,1,0))))
    return dict(Counter(BACKEND.fallback)-before)


def native_report(counts):
    fights = counts.pop('fights',0)
    return dict(name=BACKEND.name,fights=fights,handed_back=sum(counts.values()),reasons=dict(counts))


def policy_comparison(search,card,generic=None):
    """Independent unconstrained climb. Report means only for complete final grids."""
    start = perf_counter()
    cache = search.cache
    before = cache.fights
    dropped, saved = getattr(cache,'dropped',0),getattr(cache,'saved',0)
    f = search.form
    free = Formation(f.owned,f.meta,f.gem,unrestricted=True,duty=f.duty,sets=f.sets)
    args = (free,search.cache,search.mode,search.basis.length,search.seeds,search.passes)
    if generic is None:
        run = Search(*args)
        for i,t in enumerate(search.ranked[:2]):
            run.starts[f'제약 {i+1}위'] = free.role_order(t)
        free.mirror_starts(run.starts)
        run.climb(run.starts.values())
        run.ranking()
        def scores(t,rows):
            return [r[0] for r in rows[:run.n]] if len(rows)>=run.n else None
    else:
        starts = {str(i):t for i,t in enumerate(generic.free)}
        for i,t in enumerate(search.ranked[:2]):
            starts[f'제약 {i+1}위'] = t
        run = BossSearch(*args,starts,search.rungs)
        run.climb()
        run.ranking()
        draws = final_draws(run.n)
        def scores(t,rows):
            return [rows[d] for d in draws] if all(d in rows for d in draws) else None
    candidates = {}
    for (team,basis),rows in run.cache.data.items():
        if basis==run.basis and (values:=scores(team,rows)):
            candidates[team] = fmean(values)
    best = max(candidates,key=candidates.get)
    search.free = list(dict.fromkeys([*run.starts.values(),best,*run.ends.values()]))
    loss = 100 * (1 - card['summary']['boss']/candidates[best])
    card['_internal']['unrestricted'] = dict(
        team=asdict(best),boss=candidates[best],loss_percent=loss,
        violations=sorted(f.violations(best)),measured=len(candidates),
        constrained_starts=[asdict(t) for t in search.ranked[:2]],
        cost=dict(fights=cache.fights-before,seconds=perf_counter()-start),
        halving=dict(dropped=getattr(cache,'dropped',0)-dropped,
                     saved_fights=getattr(cache,'saved',0)-saved,
                     by_rung=dict(Counter(getattr(cache,'drops',[])[dropped:]))))


def finish_metadata(search,card):
    f = search.form
    search.free = []
    card['_internal'] = dict(guide_keys=list(card['starts']))
    card['starts'] = {str(i):v for i,v in enumerate(card['starts'].values(),1)}
    card['layouts'] = f.constraints
    card['searched_layouts'] = sorted({f'{len(t.front)}+{len(t.back)}' + (' 열풍' if t.wind else '')
                                       for t in search.starts.values()})


def validate_output(report,forms):
    for key,entry in report['by_length'].items():
        validate_length({g:report['cards'][g][key] for g in GEMS},entry,forms,key,report)


def detect(owned=None, *, breakthroughs=None, locks=(), mode='idle', lengths=LENGTHS, void_unlocked=True,
           seeds=None, passes=3, workers=MAX_WORKERS, equipment=None, sensitivity=True, progress=None,
           boss=True, boss_seeds=None, rungs=None, checkpoint=None, resume=None, policy_compare=False,
           effects='off', line_scale=1, switches=None, charger_duty=2, charger_sets='few', gear=None, rules='main'):
    """owned=None = whole DB. breakthroughs=None = simulator defaults, {} = request all zero.
    effects: 'on' = data-driven effects of the account's own profiles with one seed per pattern and end.
    'off' = the old rules, which know default breakthroughs only.
    line_scale: boss HP line times 0.5 / 1 / 2 (six-pattern fights only, the generic boss has no lines).
    switches: ON simulator switches {db_*: value}.
    gear: ON, the unique items of TICKED that the user owns (codes or names). None = the simulator's default.
    charger_duty: how many chargers must stand in the assist row (0, 1, 2), as far as the account has them.
    charger_sets: 'few' or 'all' charger combinations as starts. Differs from four chargers on.
    rules: ON, one of RULES. 's6d4' only for comparisons.
    boss_seeds=None: boss_budget() with the default generic seeds, else the generic seeds (smoke).
    policy_compare: optionally run and account for a second unrestricted search.
    locks: unavailable member IDs. Only the void crystal can be locked.
    rungs=None: auto_rungs(final boss seeds). checkpoint: path rewritten after the generic stage of a
    length and after every six-pattern card (generic search state in a separate JSON). resume: an
    earlier checkpoint. Valid completed lengths and cards can be reused. A checkpoint that is not taken over
    completely is kept under another name."""
    start = perf_counter()
    if type(policy_compare)!=bool:
        raise ValueError('policy_compare')
    if type(workers)!=int or workers<1:
        raise ValueError('workers')
    if mode not in BUDGET or type(passes)!=int or not 1<=passes<=3:
        raise ValueError('mode / passes')
    lengths = tuple(lengths)
    if not lengths or any(type(n)!=int or n not in LENGTHS for n in lengths) or len(set(lengths))!=len(lengths):
        raise ValueError('중복 없이 60·120·180초 중 선택')
    default_seeds = seeds is None
    seeds = BUDGET[mode] if seeds is None else tuple(seeds)
    if boss_seeds is None:
        boss_seeds = boss_budget(mode,effects=='on') if default_seeds else seeds
    boss_seeds = tuple(boss_seeds)
    if not boss_seeds:
        raise ValueError('보스 시드')
    rungs = auto_rungs(boss_seeds[-1]) if rungs is None else tuple(rungs)
    if any(type(r)!=int or r<1 or not r%2 for r in rungs) or list(rungs)!=sorted(set(rungs)):
        raise ValueError('rungs')
    for staged_seeds in (seeds,boss_seeds):
        if (len(staged_seeds)!=3 or any(type(n)!=int or n<1 or not n%2 for n in staged_seeds)
                or list(staged_seeds)!=sorted(staged_seeds)):
            raise ValueError('시드는 오름차순 홀수 3개')
    owned = set(roster() if owned is None else owned)
    locks = set(locks)
    if type(void_unlocked)!=bool or any(type(i)!=int for i in owned|locks):
        raise ValueError('보유 ID')
    on = effects=='on'
    kit = None if equipment is None else tuple(sorted(set(equipment)))
    if on and kit is not None:
        raise ValueError(EQUIPMENT_REFUSED)
    growth = dict(requested='default',applied='default')
    if breakthroughs is not None:
        if any(type(i)!=int or i not in owned or type(n)!=int or not 0<=n<=9 for i,n in breakthroughs.items()):
            raise ValueError('보유 캐릭터별 0~9돌')
        growth.update(requested='custom',levels={i:breakthroughs.get(i,0) for i in sorted(owned)})
        # OFF has one fixed template per member, so there the values really are not used.
        growth.update(dict(applied='custom') if on else dict(notice='개별 돌파 미반영 · 기본 돌파로 계산'))
    run = Run(effects,on_account(owned,breakthroughs) if on else None,line_scale,tuple(sorted((switches or {}).items())),charger_duty,charger_sets,owned_gear(gear),rules)
    key_of_run = run_key(run)
    usable = {row[0]:row[1] for row in run.account.entries} if run.account else {}
    if on and breakthroughs is None:
        growth.update(levels=usable)
    report = dict(mode=mode,lengths=lengths,owned=sorted(owned),growth=growth,seeds=seeds,passes=passes,
                  workers=workers, equipment=kit, simulator=VERSION,
                  tie_percent=TIE_PERCENT, slot_member_rule='majority',
                  charger_duty=charger_duty, charger_sets=charger_sets, gear=run.gear, features=features(),
                  protection='protection' in combat.Result.__annotations__,
                  helper=helper().__name__ if helper() else None,
                  main_score='boss_body_six_patterns' if boss else 'boss_body_generic_adds',
                  boss_seeds=boss_seeds if boss else None,
                  boss_rule=dict(bounds=list(BOUNDS),no_gia_check='report_only',labels=list(bsc.LABELS),
                                 slot_member='majority_both_ends',order='majority_and_0.5pct_both_ends',
                                 prelim='rotating_six_pattern_cycles',final='six_patterns_x_both_ends',
                                 halving=dict(rungs=list(rungs),z=Z_DROP,tie_percent=TIE_PERCENT,
                                              drop='one end: wins z<=-2.5 and mean<=-0.5%'),
                                 cycle='generic main kept unless six #1 wins both ends; six #1 beside',
                                 peer='#1 vs #2 position-dependent -> 동급, incumbent first',
                                 options='type/assault/healer/tank/wind on six patterns',
                                 sensitivity=[str(p) for p in PROBES]) if boss else None)
    if on:
        report['run'] = key_of_run
    with ProcessPoolExecutor(workers,initializer=init_worker,initargs=worker_args(run,kit)) as pool:
        # Launch all workers before waiting for the first snapshot on spawn platforms.
        futures = [pool.submit(inventory) for _ in range(workers)]
        meta,capable = futures[0].result()
        for pending in futures[1:]:
            if pending.result()!=(meta,capable):
                raise RuntimeError('작업자별 입력 자료 불일치')
        missing,deltas = coverage(owned,meta,capable)
        if on:
            missing.update({i:['이 돌파의 전투 자료 없음'] for i in sorted(owned-missing.keys()-usable.keys())})
        report.update(unsupported=sorted(missing),unsupported_reasons=missing,id_differences=deltas,
                      locks=sorted(locks),unlocks={'붕괴':True,'허공':void_unlocked},
                      rank_excluded=sorted(owned & combat.RANK_EXCLUDED.keys()))
        formations = {gem:Formation(owned-missing.keys(),meta,gem,locks=locks,duty=charger_duty,sets=charger_sets) for gem in GEMS}
        report['layout_policy'] = formations['붕괴'].rule
        report['chargers'] = sorted(formations['붕괴'].mana)
        report.update(policy_compare=policy_compare,previous_seconds=0.)
        report['fingerprint'] = digest(dict(
            owned=report['owned'],growth=growth,kit=kit,locks=report['locks'],unlocks=report['unlocks'],
            mode=mode,policy_compare=policy_compare,seeds=seeds,passes=passes,boss=boss,boss_seeds=boss_seeds,
            rungs=rungs,sensitivity=sensitivity,layout=report['layout_policy'],files=VERSION,
            meta=meta,capable=sorted(capable),unsupported=missing,run=key_of_run))
        report['formation_excluded'] = sorted(owned & formations['붕괴'].excluded)
        report['cards'] = {gem:{} for gem in GEMS}
        report['cached_fights'] = 0
        report['by_length'] = {}
        report['startup_seconds'] = perf_counter()-start
        if progress:
            progress(f"{report['startup_seconds']:.1f}s · 준비")
        try:
            prev = read(Path(resume)) if resume else None
        except (OSError,ValueError):
            prev = None
        if on:
            check_fields(pool,formations,mode,lengths[0])
        native = backend(run) is not None
        if native:
            report['native_start'] = {f'{gem}/{n}':pool.submit(native_probe,(form.start(),Basis(gem,mode,n))).result()
                                      for gem,form in formations.items() if form.layouts for n in lengths}
            if progress and any(report['native_start'].values()):
                progress(f"주의 · {BACKEND.name}이(가) 파이썬으로 넘기는 조건이 있어요: {report['native_start']}")
        same_file = resume and checkpoint and Path(checkpoint).resolve()==Path(resume).resolve()
        if checkpoint and not same_file and (kept:=set_aside(checkpoint)):
            report['checkpoint_kept'] = kept
            if progress:
                progress('이어받지 않는 시작 · 있던 중간 저장을 옮겨 보존: '+kept)
        if resume and Path(resume).is_file():
            why = foreign(prev,report) if isinstance(prev,dict) else ['읽을 수 없는 파일']
            if why:
                report['resume_refused'] = dict(source=str(resume),reasons=why)
                if same_file:
                    report['resume_refused']['kept_as'] = set_aside(resume,prev)
                prev = None
                if progress:
                    progress('이어받기 거부 · 다른 실행의 중간 저장이에요: '+', '.join(why))

        finished, damaged = {}, {}
        for key in map(str,lengths):
            try:
                finished[key] = restore(prev,resume,key,report,formations,boss)
            except Damaged as x:
                damaged[key] = str(x)
        if prev and isinstance(prev.get('by_length'),dict):
            damaged.update({key:'이번에 계산하지 않는 길이' for key in prev['by_length'] if key not in finished and key not in damaged})
        if damaged:
            report['resume_partial'] = dict(source=str(resume),not_used=damaged)
            if same_file:
                report['resume_partial']['kept_as'] = set_aside(resume,prev,copy=True)
            if progress:
                progress(f'이어받지 못한 길이: {damaged}')

        def elapsed():
            return report['previous_seconds'] + (perf_counter()-start)

        def save():
            if native:      # of this length so far, with what an interrupted run had counted
                entry['native'] = native_report(before+native_counts(pool)-counted)
            if checkpoint:
                validate_output(report,formations)
                atomic_json(checkpoint,dict(report,partial=True,seconds=elapsed()))

        for length in lengths:
            t0 = perf_counter()
            before = Counter()
            key = str(length)
            identity = length_identity(report,key)
            restored = finished.get(key)
            counted = native_counts(pool) if native else None
            if restored:
                entry,pair,cards,state = restored
                report['by_length'][key] = entry
                for gem in GEMS:
                    report['cards'][gem][key] = pair[gem]
                report['cached_fights'] += entry['cached_fights']
                report['previous_seconds'] = prev.get('seconds',0.)
                info = report.setdefault('resumed',dict(source=str(resume),previous_seconds=report['previous_seconds'],
                                                        lengths_reused=[],generic_reused=[]))
                if cards is None:
                    entry['reused'] = True
                    info['lengths_reused'].append(key)
                    report['boss_fights'] = report.get('boss_fights',0)+entry.get('boss_fights',0)
                    report['halving_saved'] = report.get('halving_saved',0)+entry.get('halving',{}).get('saved_fights',0)
                    continue
                info['generic_reused'].append(key)
                if native and 'native' in entry:
                    before = Counter(entry['native']['reasons'],fights=entry['native']['fights'])
                if checkpoint and stage_path(checkpoint,key)!=stage_path(resume,key):
                    atomic_json(stage_path(checkpoint,key),state)
                if progress:
                    progress(f'{perf_counter()-start:.1f}s · {mode} {length}초 · 일반 단계 복원')
            else:
                cards = generic_stage(formations,pool,report,key,mode,length,seeds,passes,void_unlocked,sensitivity,run)
                entry = report['by_length'][key] = dict(seconds=perf_counter()-t0-report.pop('_policy_seconds'),
                                                        cached_fights=report['_fights'],
                                                        generation=uuid.uuid4().hex,fingerprint=identity)
                report['cached_fights'] += report.pop('_fights')
                for gem,form in formations.items():
                    stamp(report['cards'][gem][key],form,identity,entry['generation'],'generic')
                if checkpoint:
                    validate_output(report,formations)
                    state = snapshot(cards,entry,identity)
                    entry['state_checksum'] = digest(state)
                    atomic_json(stage_path(checkpoint,key),state)
                save()
                if progress:
                    progress(f"{perf_counter()-start:.1f}s · {mode} {length}초 · 일반 {entry['cached_fights']}전")
            if boss:
                # STEP2 MAIN: six SP46 patterns, both movement ends. Generic card kept under 'generic'.
                # One BossCache per card (crystals never share draws), checkpoint after every card.
                done = entry.setdefault('boss_cards',{})
                for gem,search in cards.items():
                    if 'generic' in report['cards'][gem][key]:
                        continue
                    t1 = perf_counter()
                    bcache = BossCache(pool)
                    bcache.rotated = on
                    starts = dict(search.starts)
                    for rank,t in enumerate(search.ranked[:2]):
                        starts[f'일반 {rank+1}위'] = t
                    found = BossSearch(search.form,bcache,mode,length,boss_seeds,passes,starts,rungs)
                    found.tracked = chosen_items(run)
                    card = found.result(search,sensitivity)
                    if on:
                        attach_effects(pool,card,found.basis,bcache,found.fitted)
                        card['majority_check'] = dict(bcache.conflicts)
                    if on:
                        attach_gear(pool,card,found.basis,found,run)
                    card['cost'] = dict(fights=bcache.fights+found.gear_fights,gear_fights=found.gear_fights,gear_teams=found.gear_teams,seconds=perf_counter()-t1)
                    totals = dict(**card['cost'],dropped=bcache.dropped,saved_fights=bcache.saved,
                                  by_rung=dict(Counter(bcache.drops)))
                    if 'main' in card:
                        finish_metadata(found,card)
                        if policy_compare:
                            policy_comparison(found,card,search)
                    card['generic'] = report['cards'][gem][key]
                    stamp(card,search.form,identity,entry['generation'],'boss')
                    report['cards'][gem][key] = card
                    done[gem] = dict(checksum=card['checksum'],**totals)
                    save()
                    if progress:
                        progress(f"{perf_counter()-start:.1f}s · {mode} {gem} {length}초 · 6종 "
                                 f"{card['cost']['fights']}전 {card['cost']['seconds']:.0f}초")
                if done:
                    rungs_hit = Counter()
                    for d in done.values():
                        rungs_hit.update({str(k):v for k,v in d['by_rung'].items()})
                    entry.update(boss_seconds=sum(d['seconds'] for d in done.values()),
                                 boss_fights=sum(d['fights'] for d in done.values()),
                                 halving=dict(dropped=sum(d['dropped'] for d in done.values()),
                                              saved_fights=sum(d['saved_fights'] for d in done.values()),
                                              by_rung=dict(rungs_hit)))
                    report['boss_fights'] = report.get('boss_fights',0)+entry['boss_fights']
                    report['halving_saved'] = report.get('halving_saved',0)+entry['halving']['saved_fights']
            save()
    if native:
        parts = [entry['native'] for entry in report['by_length'].values()]
        report['native'] = native_report(sum((Counter(n['reasons'],fights=n['fights']) for n in parts),Counter()))
    validate_output(report,formations)
    if VERSION!=fingerprint():
        raise RuntimeError('전투 입력 파일 변경 · 새 프로세스에서 다시 실행하세요.')
    report.update(seconds=elapsed(),simulator_changed=False)
    if checkpoint:
        atomic_json(checkpoint,dict(report,partial=True))
    return report


def check_fields(pool,formations,mode,length):
    """Refuse an ON run whose Scenario carries a setting that the simulator would silently drop."""
    if getattr(db_contract,'HONOURED',None) is None:
        raise ValueError('시뮬레이터에 ON 반영 필드 목록(db_contract.HONOURED)이 없어 시작하지 않았어요.')
    out = {}
    for gem,form in formations.items():
        if form.start():
            out.update(pool.submit(ignored_fields,(form.start(),Basis(gem,mode,length))).result())
    if out:
        raise ValueError('ON 시뮬레이터가 다음 전투 설정을 반영하지 않아 시작하지 않았어요: '
                         +', '.join(f'{k}={v}' for k,v in out.items()))


def generic_stage(formations,pool,report,key,mode,length,seeds,passes,void_unlocked,sensitivity,run):
    """STEP1 generic-adds search for one length (both crystals, cross starts). Returns the searches."""
    cache = Cache(pool)
    cards = {}
    for gem,f in formations.items():
        basis = Basis(gem,mode,length).label()
        if gem=='허공' and not void_unlocked:
            report['cards'][gem][key] = dict(basis=basis,reason='허공 해금 전에는 붕괴로')
            continue
        search = Search(f,cache,mode,length,seeds,passes)
        if not search.starts:
            report['cards'][gem][key] = dict(basis=basis,**f.shortage())
            continue
        cards[gem] = search
        search.climb(search.starts.values())
    if len(cards)==2:
        first, second = cards.values()
        a,b = first.ranking()[0],second.ranking()[0]
        first.cross(b)
        second.cross(a)
    extra_seconds = extra_fights = 0
    for gem,search in list(cards.items()):
        card = search.result(sensitivity)
        if 'run' in report:
            attach_effects(pool,card,search.basis)
            if run.gear is not None:
                attach_gear(pool,card,search.basis,search,run)
        if 'main' in card:
            finish_metadata(search,card)
            if report['policy_compare']:
                policy_comparison(search,card)
                cost = card['_internal']['unrestricted']['cost']
                extra_fights += cost['fights']
                extra_seconds += cost['seconds']
        else:
            del cards[gem]
        report['cards'][gem][key] = card
    report['_fights'] = cache.fights-extra_fights
    report['_policy_seconds'] = extra_seconds
    return cards


if NATIVE:
    engine_backend.attach(sys.modules[__name__])


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--policy-compare',action='store_true',help='measure unrestricted search separately')
    parser.add_argument('--mode',choices=BUDGET,default='idle')
    parser.add_argument('--lengths',type=int,nargs='+',choices=LENGTHS,default=LENGTHS)
    parser.add_argument('--workers',type=int,default=MAX_WORKERS)
    parser.add_argument('--smoke',action='store_true')
    parser.add_argument('--step1',action='store_true',help='generic adds only (STEP1 output)')
    parser.add_argument('--resume',action='store_true',help='continue from <out>.partial.json')
    parser.add_argument('--effects',choices=SEED_RULES,default='off',help='on = data-driven effects, rotated seeds')
    parser.add_argument('--line-scale',type=float,choices=LINE_SCALES,default=1,help='boss HP line times this (six patterns)')
    parser.add_argument('--boss-seeds',type=int,nargs=3,metavar='N',help='prelim cycles twice, final votes (default 1 5 101, Rust 1 5 201)')
    parser.add_argument('--charger-sets',choices=CHARGER_SETS,default='few',help='charger combinations with a start of their own')
    parser.add_argument('--gear',nargs='+',metavar='ITEM',help='owned unique items: none, all or any of '+' '.join(TICKED))
    parser.add_argument('--charger-duty',type=int,choices=(0,1,2),default=2,help='chargers that must stand in the assist row')
    parser.add_argument('--out',help='output file name (default smoke2_/full_<mode>.json)')
    args = parser.parse_args()
    lower_priority()
    tag = ('smoke' if args.smoke else 'search')+('' if args.step1 else '2')
    if not args.smoke and not args.step1:
        tag = 'full'  # STEP3: default budgets, six-pattern main
    if args.effects=='on':
        tag += '_on'
    if args.line_scale!=1:
        tag += f'_line{args.line_scale:g}'
    dest = HERE / (args.out or (tag+'_'+args.mode+('' if tuple(args.lengths)==LENGTHS else
                                                    '_'+'_'.join(map(str,args.lengths)))+'.json'))
    result = detect(mode=args.mode,policy_compare=args.policy_compare,lengths=args.lengths,workers=args.workers,seeds=SMOKE if args.smoke else None,
                    progress=lambda msg:print(msg,flush=True),boss=not args.step1,
                    effects=args.effects,line_scale=args.line_scale,
                    boss_seeds=args.boss_seeds,charger_duty=args.charger_duty,charger_sets=args.charger_sets,gear=gear_argument(args.gear),
                    checkpoint=dest.with_suffix('.partial.json'),
                    resume=dest.with_suffix('.partial.json') if args.resume else None)
    atomic_json(dest,result)
    print(result['seconds'],dest)
    for gem,cards in result['cards'].items():
        for length,card in cards.items():
            print(card['basis'],card.get('main',{}).get('names'),card.get('reason',''))
