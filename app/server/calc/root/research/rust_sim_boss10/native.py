"""Rust battle simulator behind the Python reference's inputs and outputs.

The simulator package it was compared with must be importable first (now party_sim_ref_s6c). This module takes its Party,
Scenario and profile objects and exports plain data. A changed rule file is refused, see `reference`.
Callers use `Runner`: the outputs of engine.boss_rows and engine.sample on the ON path. What the port does not cover runs
in Python and is counted by reason in `Runner.fallback`.
"""
import ctypes as C
import hashlib
import json
import re
from array import array
from collections import Counter, OrderedDict
from pathlib import Path

import combat
try:
    import native_export as ex
except ImportError as e:  # an older simulator lacks a module or a name: refused below, not a crash
    ex, OLD = None, e
from db_geometry import snapshot
from profiles import bind
from sp46 import Assumptions, PATTERNS

HERE = Path(__file__).resolve().parent
DLL = HERE/'bin/abyss_sim.dll'
ACCEPTED = HERE/'reference.json'
# Every module whose rules src/sim.rs repeats or native_export.py relies on.
RULES = ('action_plan', 'asset_times', 'boss_scenario', 'buff_policy', 'character_effects', 'chardb', 'clip_dispatch', 'combat',
         'crystal', 'db_clips', 'db_contract', 'db_coverage', 'db_engine', 'db_geometry', 'db_roster', 'draws', 'effect_ir',
         'gear_runtime', 'inputs', 'ledger', 'listeners', 'observed_rewards', 'ordinary', 'party_sim', 'party_stats', 'procs', 'profiles',
         'skill_plan', 'skill_runtime', 'sources', 'sp46', 'spatial', 'status_effects', 'subscriptions', 'summons', 'waves', 'boss_buffs',
         'incoming', 'follow', 'fc_place', 'boss_tab', 'tab_walk', 'late_death', 'jam', 'bond', 'wear', 'main_rules', 'burn', 'foes')
# The native side: everything here decides a result, so a change after the acceptance is refused.
NATIVE = ('native.py', 'native_export.py', 'engine_backend.py', 'baseline.json')



# Inputs the export carries, all varied by compare.py. Any other field may only hold a value the comparison ran with.
CARRIED = frozenset('''
weak miasma db_assist_bonus db_break_mana db_entry_cleanse db_update_hz seconds mode enemy defense speed auto_period auto_phase start_mana time_gain charge_tick tick cooldown finish_cutin first_tick
damage_ratio natural db_rank db_building db_armor db_pre_battle db_pre_battle_shift db_orb_delay db_boss_buffs boss_tab tab_strength tab_hand tab_walk late_death kill_mana jam gear2 main_group main_heart add_seat boss_level cast_safe armour hit_rules bond heal_atk aim_rules crest_stats burn_hurt foe_rules db_incoming db_standing db_heal_follow db_end_window db_fc_place db_ore front_per_back block_rule front_hits damage_weapons equipment synthetic_ep absences fallen unable
positioning initial_crests damage_roll procs fc_charge press_at_end new_stage_on_tick wind_auto front_first assist_skills
review43 review43c enemy_drops drop_delay summons replacements kills assault_start break_time enemy_names time_stop adds_move
db_humena_dodge db_nina_dodge db_vespera_shock db_vespera_crit db_vespera_staff
area_count chip hp heal_event_on_full chip_charge'''.split())
BASELINE = HERE/'baseline.json'


class Unported(Exception):
    """The native side refused this party, card or fight. The reason is the text."""


def token(v):
    return repr(sorted(v)) if isinstance(v, frozenset) else repr(v)


def digest(path):
    """Line endings ignored in text files."""
    b = path.read_bytes()
    return hashlib.sha256(b if path.suffix == '.dll' else b.replace(b'\r\n', b'\n')).hexdigest()[:16]


def reference():
    """{file: digest} of the simulator that is imported now: the rule modules and every table beside them."""
    folder = Path(combat.__file__).parent
    tables = {f.name for x in ('db_*.csv', '*.json') for f in folder.glob(x)}
    return {n: digest(folder/n) if (folder/n).exists() else None for n in sorted({f'{n}.py' for n in RULES} | tables)}


def parts(dll=DLL):
    return {DLL.name: digest(Path(dll))} | {n: digest(HERE/n) for n in NATIVE}


def compared(dll=DLL):
    """What decides the results of compare.py: both sides without the engine's adapter."""
    x = parts(dll) | reference()
    del x['engine_backend.py']
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()[:16]


def build(dll=DLL):
    """Identity of the native side, for result cache keys."""
    return hashlib.sha256(json.dumps(parts(dll), sort_keys=True).encode()).hexdigest()[:16]


def accepted(dll=DLL):
    """Raises Unported, one line with the remedy, unless exactly these files passed the comparison (tools/accept.py)."""
    python = '파이썬으로 돌리려면 환경변수 ABYSS_NATIVE를 지우세요.'
    if not ACCEPTED.exists():
        raise Unported(f'Rust 계산이 아직 승인되지 않았어요(reference.json 없음). 전체 대조를 마치고 tools/accept.py로 승인하세요. {python}')
    known = json.loads(ACCEPTED.read_text(encoding='utf-8'))
    def changed(old, new):
        return ', '.join(sorted(n for n in old.keys() | new.keys() if old.get(n) != new.get(n)))
    if x := changed(known['modules'], reference()):
        raise Unported(f'지금 시뮬레이터가 Rust와 대조한 판이 아니에요(다른 파일: {x}). ABYSS_PARTY_SIM을 대조한 고정 사본으로 바꾸거나 '
                       f'다시 대조해 승인하세요. {python}')
    if x := changed(known['native'], parts(dll)):
        raise Unported(f'승인한 뒤에 Rust 쪽 파일이 바뀌었어요({x}). 승인한 파일로 되돌리거나 다시 대조해 승인하세요. {python}')
    return known.get('scope', 'all')


class Job(C.Structure):
    _fields_ = [('card', C.c_void_p), ('seed', C.c_int64), ('pattern', C.c_int32), ('hold', C.c_int32), ('strength', C.c_int32)]


class Handle:
    def __init__(self, dll, kind, p):
        self.dll, self.kind, self.p = dll, kind, p

    def __del__(self):
        if self.p:
            self.dll.abyss_free(self.kind, self.p, 0)
            self.p = None


class Fight:
    """What the callers read from one battle. Integers and float bits as the simulator produced them."""
    __slots__ = ('boss', 'total', 'boss_at_length', 'total_at_length', 'overlap', 'ids', 'field', 'minutes', 'received', 'points', 'coeff', 'presses',
                 'tab')

    def rates(self, i):
        k, n = self.ids.index(i), len(self.ids)
        got = self.received[k*n:(k+1)*n]
        return sum(got[:self.field])/self.field/self.minutes, self.points[k]/self.minutes

    def by_source(self):
        """engine.boss_rows: {member: (R, H per minute)} for members with any, in id order like the reference."""
        rows = ((i, self.rates(i)) for i in sorted(self.ids))
        return {i: (float(r), float(h)) for i, (r, h) in rows if r or h}


def tab_result(card, w, f, k):
    """Result.tab of the boss tab from the words at k (sim.TabResult), and the next index."""
    pattern, need, last = card.tab
    time = lambda x: None if x != x else x
    won, entry, broken, failed, lost = map(time, f[k:k+5])
    stage, dealt, n = w[k+5:k+8]
    k += 8
    barriers = tuple((f[k+2*j], time(f[k+2*j+1])) for j in range(n))
    k += 2*n
    n = w[k]
    fallen = tuple((w[k+3*j+1], f[k+3*j+2], w[k+3*j+3]) for j in range(n))
    k += 3*n+1
    n = w[k]
    down = tuple(w[k+1:k+1+n])
    progress = round(min(1, dealt/need) if broken is None else 2 if won is not None else 1+min(1, (dealt-need)/last), 4)
    return dict(boss=pattern, won=won, entry=entry, broken=broken, failed=failed, barriers=barriers, lost=lost, stage=stage, fallen=fallen,
                down=down, progress=progress), k+1+n


class Native:
    def __init__(self, dll=DLL, cards=4096, unchecked=False):
        if not Path(dll).exists():
            raise Unported(f'Rust 계산 파일이 없어요({dll}). rust_sim 폴더에서 `sh build.sh`로 만들거나, '
                           '파이썬으로 돌리려면 환경변수 ABYSS_NATIVE를 지우세요.')
        # Until the main patterns are compared, too, reference.json covers the boss tab only.
        self.scope = 'all' if unchecked else accepted(dll)
        if ex is None:
            raise Unported(f'지금 시뮬레이터가 너무 옛 판이라 Rust에 연결할 수 없어요({OLD}). ABYSS_PARTY_SIM을 대조한 고정 사본으로 바꾸세요.')
        self.baseline = json.loads(BASELINE.read_text(encoding='utf-8'))
        try:
            self.dll = d = C.CDLL(str(dll))
        except OSError as e:
            raise Unported(f'Rust 계산 파일을 열 수 없어요({dll}: {e}). `sh build.sh`로 다시 만들거나, 파이썬으로 돌리려면 '
                           '환경변수 ABYSS_NATIVE를 지우세요.') from None
        ptr, size = C.c_void_p, C.c_size_t
        d.abyss_error.argtypes, d.abyss_error.restype = [ptr, size], size
        d.abyss_context.argtypes, d.abyss_context.restype = [C.c_char_p, size], ptr
        d.abyss_profile.argtypes, d.abyss_profile.restype = [ptr, C.c_char_p, size], ptr
        d.abyss_card.argtypes, d.abyss_card.restype = [ptr, ptr, size, C.c_char_p, size], ptr
        d.abyss_free.argtypes, d.abyss_free.restype = [C.c_int32, ptr, size], None
        d.abyss_run.argtypes, d.abyss_run.restype = [ptr, size, size, ptr], ptr
        d.abyss_trace.argtypes, d.abyss_trace.restype = [ptr, ptr], ptr
        self.geometry = snapshot()
        b = ex.blob(ex.context())
        self.ctx = self.handle(0, d.abyss_context(b, len(b)))
        self.profiles, self.cards, self.limit = {}, OrderedDict(), cards

    def error(self):
        n = self.dll.abyss_error(None, 0)
        b = C.create_string_buffer(n+1)
        self.dll.abyss_error(b, n)
        return b.raw[:n].decode('utf-8', 'replace')

    def handle(self, kind, p):
        if not p:
            raise Unported(self.error())
        return Handle(self.dll, kind, p)

    def profile(self, a):
        # Profile content decides the export: the digest covers stage, levels and slots.
        h = self.profiles.get(a)
        if h is None:
            b = ex.blob(ex.profile_blob(a, self.geometry))
            h = self.profiles[a] = self.handle(1, self.dll.abyss_profile(self.ctx.p, b, len(b)))
        return h

    def guard(self, s, opt):
        """Refuse a value of an input the port does not carry unless the comparison ran with it."""
        if not s.db_effects:
            raise Unported('OFF path')
        for name, x in (('Scenario', s), ('Options', opt)):
            for field, known in self.baseline[name].items():
                if token(getattr(x, field)) not in known:
                    raise Unported(f'input {field} changed')

    def card(self, p, s, opt=combat.Options(), patterned=True, cfg=Assumptions(), pattern=None):
        """Prepared party on one scenario. Reference validation errors propagate unchanged.
        A card of the boss tab (s.boss_tab) belongs to the boss `pattern`."""
        pattern = pattern if getattr(s, 'boss_tab', None) else None
        key = (p, s, opt, patterned, cfg, pattern)
        try:
            h = self.cards.get(key)
        except TypeError:
            key = h = None
        if h is not None:
            self.cards.move_to_end(key)
            return h
        self.guard(s, opt)
        if self.scope == 'main' and s.boss_tab:
            raise Unported('이 Rust 빌드는 메인 카드만 승인됐어요(보스 탭 대조가 끝나지 않음). 보스 탭은 파이썬으로 계산하세요')
        if self.scope == 'boss' and not s.boss_tab:
            raise Unported('아직 보스 탭만 대조를 마쳤어요. 메인 카드는 승인 뒤에 쓸 수 있어요')
        try:
            b = ex.blob(ex.card_blob(p, s, opt, patterned, cfg, pattern))
            members = [self.profile(a) for a in bind(p, s.profile_ref)[0]]
        except ex.Refused as e:
            raise Unported(str(e)) from None
        pointers = (C.c_void_p*len(members))(*(m.p for m in members))
        h = self.handle(2, self.dll.abyss_card(self.ctx.p, pointers, len(members), b, len(b)))
        h.tab = None
        if pattern:
            h.tab = pattern, *ex.tab_goal(pattern, s.boss_level)
            s = ex.boss_tab.tab_inputs(s, pattern)[0]
        h.shape = p.ids, len(p.front)+len(p.back), float(ex.end_window(s, patterned)[1])/60, s.adds_move == 'hold'
        if key is not None:
            self.cards[key] = h
            while len(self.cards) > self.limit:
                self.cards.popitem(False)
        return h

    def jobs(self, rows):
        a = (Job*len(rows))()
        for x, (card, pattern, seed, *own) in zip(a, rows):
            if own and not (type(own[0]) is int and 0 < own[0] < 2**31 and card.tab):
                raise ValueError(f'strength {own[0]!r} for this card')
            x.strength = own[0] if own else 0
            x.card, x.seed, x.pattern, x.hold = card.p, seed, -1 if pattern is None else PATTERNS.index(pattern), card.shape[3]
        return a

    def run(self, rows, threads=1):
        """rows: (card, pattern name or None, integer seed[, strength]). The strength (per mille, boss tab only) replaces the
        Scenario.tab_strength of the card for this fight: no new card is needed. One Fight or error text per row, in order."""
        if not rows:
            return []
        n = C.c_size_t()
        p = self.dll.abyss_run(self.jobs(rows), len(rows), threads, C.byref(n))
        if not p:
            raise Unported(self.error())
        try:
            raw = C.string_at(p, n.value)
        finally:
            self.dll.abyss_free(3, p, n.value)
        w, f = array('q', raw), array('d', raw)
        out, k = [], 0
        for card, *_ in rows:
            if w[k]:
                size = w[k+1]
                out.append(raw[8*k+16:8*k+16+size].decode('utf-8', 'replace'))
                k += 2+(size+7)//8
                continue
            r = Fight()
            r.ids, r.field, r.minutes, _ = card.shape
            r.boss, r.total, r.boss_at_length, r.total_at_length = w[k+1:k+5]
            r.overlap, m = f[k+5], w[k+6]
            k += 7
            r.received = tuple(w[k:k+m*m])
            k += m*m
            r.points = tuple(w[k:k+m])
            r.coeff = tuple(f[k+m:k+2*m])
            count = w[k+2*m]
            k += 2*m+1
            presses = []
            for _ in range(count):
                size = w[k+1]
                presses.append((w[k], tuple(w[k+2:k+2+size])))
                k += 2+size
            r.presses, r.tab = tuple(presses), None
            if card.tab:
                r.tab, k = tab_result(card, w, f, k)
            out.append(r)
        return out

    def trace(self, card, pattern, seed, *own):
        """(event lines, note lines) of one fight. For comparison only."""
        n = C.c_size_t()
        p = self.dll.abyss_trace(self.jobs([(card, pattern, seed, *own)]), C.byref(n))
        if not p:
            raise Unported(self.error())
        try:
            events, notes = C.string_at(p, n.value).decode('utf-8').split('\n\n', 1)
        finally:
            self.dll.abyss_free(3, p, n.value)
        return events.split('\n'), notes.split('\n')


class Runner:
    """engine.boss_rows / engine.sample on the ON path for one account.

    adapter: db_adapter.EngineAdapter. It prepares parties and scenarios and runs the Python fights.
    check: every check-th fight also runs in Python and must be equal, 0 = never.
    cfg: SP46 assumptions of the boss fights, for example Assumptions(line=...) for the HP line sensitivity.
    """
    def __init__(self, adapter, native=None, threads=1, check=0, cfg=Assumptions()):
        self.a, self.n, self.threads, self.every, self.cfg = adapter, native or Native(), threads, check, cfg
        self.fallback, self.fights, self.checked = Counter(), 0, 0
        self.cards = {}

    def fights_of(self, wanted):
        """wanted: (card thunk, pattern, seed, python thunk) -> a Fight or an error text for each."""
        rows, where, out = [], [], [None]*len(wanted)
        for k, (card, pattern, seed, _) in enumerate(wanted):
            try:
                rows.append((card(), pattern, seed))
                where.append(k)
            except Unported as e:
                out[k] = str(e)
        for k, r in zip(where, self.n.run(rows, self.threads)):
            out[k] = r
        return out

    def rows(self, wanted, native_row, python_row):
        result = []
        for w, r in zip(wanted, self.fights_of(wanted)):
            self.fights += 1
            row = native_row(r) if isinstance(r, Fight) else None
            if row is None:
                self.fallback[re.sub(r'[0-9]{2,}', '#', r if isinstance(r, str) else 'no enemy left at the end')] += 1
                row = python_row(w[3]())
            elif self.every and self.fights % self.every == 0:
                self.checked += 1
                expected = python_row(w[3]())
                if row != expected:
                    raise AssertionError(f'native differs from Python: seed {w[2]}, {w[1]}: {row!r} / {expected!r}')
            result.append(row)
        return result

    def boss_batch(self, jobs):
        """[(team, basis, draws)] -> [rows of engine.boss_rows]. All jobs share one native batch."""
        wanted, options = [], {}
        for t, basis, draws in jobs:
            p = self.a.party(t)
            opt = options.setdefault(basis.area, combat.Options(area_count=basis.area))
            for k, end, seed in draws:
                wanted.append((lambda p=p, b=basis, end=end, opt=opt: self.card(p, self.boss_card(b, end), opt, True), PATTERNS[k], seed,
                               lambda t=t, b=basis, k=k, end=end, seed=seed: self.boss_fight(t, b, k, end, seed)))
        flat = iter(self.rows(wanted, lambda r: (r.boss, r.by_source(), r.presses), python_boss_row))
        return [[next(flat) for _ in draws] for _, _, draws in jobs]

    def card(self, p, s, opt, patterned):
        if getattr(self.a, 'strikes', ()):
            raise Unported('scheduled enemy strikes')
        return self.n.card(p, s, opt, patterned, self.cfg if patterned else Assumptions())

    def boss_fight(self, t, basis, k, end, seed):
        """The Python fight."""
        if self.cfg == Assumptions():
            return self.a.boss_fight(t, basis, k, end, seed)
        from boss_scenario import BossFight
        f = BossFight(self.a.party(t), self.boss_card(basis, end), seed, PATTERNS[k], self.cfg, combat.Options(area_count=basis.area))
        return getattr(self.a, 'scheduled', lambda f: f)(f).finish()

    def boss_card(self, basis, end):
        key = basis, end
        if key not in self.cards:
            self.cards[key] = self.a.boss_card(basis, end)
        return self.cards[key]

    def boss_rows(self, job):
        return self.boss_batch([job])[0]

    def sample(self, job):
        """engine.sample: generic stage, seeds start..end-1."""
        t, basis, start, end = job
        p = self.a.party(t)
        s, opt = self.a.scenario(basis)
        run = getattr(self.a, 'scheduled', lambda f: f)
        wanted = [(lambda: self.card(p, s, opt, False), None, seed, lambda seed=seed: run(combat.Fight(p, s, seed, opt)).finish())
                  for seed in range(start, end)]
        return self.rows(wanted, native_sample_row, lambda r: python_sample_row(r, s))


def participation(result):
    return tuple((e.details['count'], tuple(e.details['roster'])) for e in result.timeline.of('press', 'back'))


def python_rates(result):
    return {i: (float(v['R']), float(v['H_per_minute'])) for i, v in result.protection['by_source'].items()
            if v['R'] or v['H_per_minute']}


def python_boss_row(r):
    return r.totals['boss'], python_rates(r), participation(r)


def python_sample_row(r, s):
    presses = participation(r)
    return (r.totals['boss'], python_rates(r), float(r.battle.enemies[0].averages(s.seconds)['overlap_seconds']),
            sum(c for c, _ in presses), len(presses), presses)


def native_sample_row(r):
    if r.overlap < 0:
        return None  # nobody left: the reference has no enemies[0] and raises
    return r.boss, r.by_source(), r.overlap, sum(c for c, _ in r.presses), len(r.presses), r.presses
