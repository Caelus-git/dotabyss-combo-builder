"""Fast recommendation for the user's PC (T4). recommend(request, on_progress) -> card, see RESULT_SCHEMA_KO.md.

Every ranking comes from whole-party fights of the requesting account, fought by the engine's own functions.
A ledger only adds parties to try, and its fights are reused only when all their inputs are the same.

  prepare  load engine, simulator and account, start the workers
  search   60 s fights, votes 0..: screen the starts, climb by one-slot changes, by pairs when they stall, back order
  carry    120 / 180 s cards: the best 60 s parties at the real length, one-slot changes there
  ledger   the same on a small scale from published parties, at the real length. It only adds finalists: what stands above is
           the same with and without a ledger
  final    back order of the finalists, fresh votes FINAL_VOTE.. : the verdict, then assault card, survival cards, relaxed placement
  mantle   Python fights of the shown parties, for the order of the フォレストマント. Display only

Budgets are fight counts that do not depend on time, workers or caches, so equal requests give equal cards.
The search runs in a thread. on_progress is called only by the thread that called recommend.
Standard library only. Everything it reads lies under `root`, this folder, or the folders named in the arguments."""
import ast
import copy
import csv
import hashlib
import importlib
import importlib.util
import json
import os
import pickle
import random
import sys
import threading
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import asdict, dataclass, replace
from functools import lru_cache, partial
from itertools import combinations, permutations, product, zip_longest
from math import ceil, inf, sqrt
from pathlib import Path
from statistics import fmean
from time import monotonic

import carriers

HERE = Path(__file__).resolve().parent
ROOT = '../detect/s7/regen_run_b11/root'     # engine + simulator + their data, relative to this folder. The published ledger is made with it
if (HERE/'root/research/detect/engine.py').is_file():     # a bundle carries its own
    ROOT = 'root'
CARRIERS = str(HERE/'carriers_main.json')       # who gains most by which ticked weapon that the simulator leaves over, measured on ROOT
SCHEMA = 1
BONDS = 5, 10               # affection points of everybody that a request can name (15 and 30 hearts), the first without the field. The app reads this
SEARCH_LENGTH = 60
FINAL_VOTE = 1000           # searches and the published ledger use votes below this
HOLDER_VOTE = 2000          # votes that choose the holders of ticked items, never those of the final
DEF_DOWN = 21               # status code of an enemy with less DEF
DEF_DOWN_LOSS = 5           # %, the most that the party of this card may lose. The other cards have no limit (user, 2026-12-23)
# Members that the cards `mob` and `mob_all` offer: good against the other enemies, which no score counts (user, 2026-12-23).
# The first of a list is worth showing next to the others of it, not the other way round
MOB, MOB_ALL = (1300008, 1200017), (1300037,)
LAST_SEAT = 1300014         # stands behind the other member of the reserve: on the fifth seat this one would join force chains by hand (user, 2026-12-23)
LATE = 1300056              # stands last in the core: only this chain hits after the debuff of the crystal (user, EQUIPMENT_CRITERIA P7)
ASSAULT_VOTE = 3000         # votes that only measure a loss: assault card with ticked items, survival cards
FIGHT_COST = {60: 1., 120: 2., 180: 3.2}    # S7_KO.md, fight time against 60 s
TICK = .4
RUST_GAIN = 30              # native fights against Python, one thread each (rust_sim/PORT_KO.md)
# Keyword arguments of the engine's Formation. duty = how many assists who give mana have to stand in the row: none, the fights decide. An account that owns only
# エミリー or チィ may be better without (manual 붕괴, orch_check/g109_duty.log, out/t4/d21/duty_main.log). The engine then starts with one of them and without any as well.
RULES = dict(duty=0)
SELF_CHECK = 12
BROAD_GAIN, BROAD_WINS, BROAD_LOST = 5, 4, 1        # %, boss patterns: the second of two equal parties is the first place alone if it is better by more
                            # than that against as many, and worse by more than that against no more (user, 2026-12-23)
MEMORY = 1_000_000          # fights kept in memory between requests


@dataclass(frozen=True)
class Budget:
    starts: int         # parties screened with one vote (12 fights)
    keep: int           # of them, parties screened with three votes
    climbs: int         # parties that climb with quick verdicts, the best of every layout first
    rough: tuple        # their race: prelim cycles 1, cycles 2, votes of the verdict
    explore: int        # fights after which such a climb stops
    climb: int          # fights after which the careful climb of the best of them stops
    chunk: int          # changes raced against the leader at once
    race: tuple         # race of the careful climb
    look: tuple         # its second look at the best one-slot changes when none has won, with more fights each
    pairs: int          # pair and layout changes tried when one-slot changes stall
    deep: int           # parties close behind the leader whose own one-slot changes are tried too, before the careful climb ends
    wild: int           # climbs from parties built around a few random members
    layouts: int        # layouts whose best party gets a careful climb of its own
    order: int          # finalists that get a full back-order search before the final
    order_race: tuple
    carry: int          # 120 / 180 s: parties taken over from the 60 s search
    again: int          # 120 / 180 s: of them, parties that climb with quick verdicts, the best of every layout first
    local: int          # 120 / 180 s: fights after which the careful climbs at that length stop
    final: int          # finalists
    near: int           # ticked items: best measured parties whose holders are tried before the finalists are named
    reach: int          # ticked items: %, climb ends and ledger parties this close to the best one are tried too
    tries: tuple        # ticked items: (votes, holder lists that stay), ... of that first look
    careful: tuple      # ticked items: the same for the finalists
    sure: int           # ticked items: of them, parties measured again with those holders. The best of these are the finalists
    fit: int            # ticked items: votes that decide between the last holder lists of a finalist
    branches: int       # ledger lane: published parties, three members or more apart, that climb
    share: int          # ledger lane: %, its fights against those of the search, by their cost
    turn: int           # other number of fronts: %, its fights against those of the search, by their cost. 0: not tried
    votes: dict         # length -> votes of the final
    assault: int        # replacements tried for the assault card
    assault_votes: int
    survive: tuple      # survival cards: placements tried per card, votes of the healing rates, back order searched or not, votes of the loss
    free: int           # parties outside the placement rules that are tried for the audit
    plan: dict          # 60 or 120 (also 180) -> stage -> usual fights: always, per owned member, with any tick, per tick.
                        # For the progress bar only, fitted to the clock (out/t4/planfit.py): repeated fights cost nothing
    last: int = 0       # ticked items: best one-slot changes of the first finalist that try their holders too


REPEATS = 2                 # how often the end is done again because a swap party beat the first place


BUDGETS = {
    'python': Budget(starts=24, keep=8, climbs=2, rough=(1, 1, 3), explore=4000, climb=4000, chunk=24, race=(1, 1, 9), look=(2, 4, 9), pairs=24, deep=0, wild=0, layouts=1,
                     order=1, order_race=(1, 1, 9), carry=6, again=0, local=300, final=4, near=8, reach=10, tries=((3, 3), (9, 1)), careful=((3, 8), (9, 1)), sure=6, fit=21, branches=2, share=25, turn=0, votes={60: 101, 120: 101, 180: 101},
                     assault=16, assault_votes=9, survive=(24, 1, False, 9), free=12,
                     plan={60: dict(screen=(300,), climb=(0, 150), order=(300,), final=(4500, 0, 3500, 4500), after=(250,), mantle=(72,)),
                           120: dict(screen=(300,), climb=(0, 150), order=(300,), carry=(600,), final=(5500, 0, 500, 3500), after=(250,), mantle=(72,))}),
    'rust': Budget(starts=60, keep=16, climbs=6, rough=(1, 1, 3), explore=5000, climb=60000, chunk=48, race=(1, 5, 21), look=(3, 9, 21), pairs=150, deep=8, wild=16, layouts=3,
                   order=4, order_race=(1, 5, 21), carry=16, again=8, local=24000, final=4, near=16, reach=12, tries=((1, 12), (3, 5), (9, 1)), careful=((1, 12), (3, 5), (9, 3), (21, 1)), sure=10, fit=51, branches=6, share=25, turn=12, votes={60: 101, 120: 101, 180: 101},
                   assault=60, assault_votes=33, survive=(240, 5, True, 101), free=60, last=24,
                   plan={60: dict(screen=(500,), climb=(0, 1700), order=(3000,), final=(3000, 0, 9000, 3000), after=(17100, 0, 0, 5200), mantle=(30,)),
                         120: dict(screen=(500,), climb=(0, 1050), order=(500,), carry=(10000, 430), final=(4500, 0, 3500, 3500), after=(15500, 0, 0, 3300), mantle=(30,))}),
}
HEALER_GAPS = {'핵심 힐러', '힐러 없음'}        # names of the engine's Formation.gaps
KIND_GAPS = {'광역', '단일'}                    # the same: nobody of this kind of dealer in the back
HEALER_GAIN = 3             # percentage points that another added healer must save to be shown beside the one who heals the most (user, 2026-12-23)
LEAVES = {'광역': 'area', '단일': 'single', None: 'other'}         # who makes room for a healer or a tank, by the kind of damage
KIND_LEAVES = 'area', 'single'
FIFTH_HEALER = True         # a healer of the fifth seat (rules.json healerFifth) who stands there is enough (user, 2026-12-23). False: the core needs one
STAGES = 'screen', 'climb', 'order', 'carry', 'ledger', 'final', 'after', 'mantle'
ASSAULT_REASONS = {'보유 백 단일 딜러 없음': 'no_single_owned', '핵심에서 교체할 광역 딜러 없음': 'no_area_to_swap',
                   '단일 딜러가 예비에만 있고 승격 불가': 'single_reserve_only',
                   '보유·배치 조건에서 광역→단일 교체 불가': 'no_legal_swap'}


class Stopped(BaseException):
    """Raised inside the search thread after a cancel."""


class NativeRefused(RuntimeError):
    pass


def sha(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def firsts(teams, key):
    """One party per key, the first of each, in the order of these first ones."""
    out = {}
    for t in teams:
        out.setdefault(key(t), t)
    return list(out.values())


def package():
    """This folder as package `precompute`. The simulator has its own modules `ledger` and `draws`."""
    if 'precompute' not in sys.modules:
        spec = importlib.util.spec_from_file_location('precompute', HERE/'__init__.py',
                                                      submodule_search_locations=[str(HERE)])
        module = sys.modules['precompute'] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)


def load_engine(root):
    path = (root/'research/detect/engine.py').resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    if 'engine' not in sys.modules:
        os.environ['ABYSS_PARTY_SIM'] = ''      # the simulator of this root and no other, workers included
        sys.path.insert(0, str(path.parent))
    e = importlib.import_module('engine')
    if Path(e.__file__).resolve() != path:
        raise RuntimeError(f'another engine is loaded already: {e.__file__}')
    return e


def stored_key(e):
    return e.digest(dict(files=e.VERSION, python=sys.version_info[:2], schema=1))


def give_data(e, path):
    """Hand the simulator the stored result of sources.data(), which costs 15 s to compute in every process.
    False without a file made from exactly these inputs, code included. Then the simulator computes it as always."""
    import db_roster
    import sources
    try:
        with open(path, 'rb') as f:
            if f.readline().decode().strip() != stored_key(e):
                return False
            if sources.data.cache_info().currsize:
                return True             # an earlier session of this process
            stored = pickle.load(f)         # our own file, as trusted as this program
    except (OSError, ValueError, pickle.UnpicklingError, EOFError, AttributeError, ImportError):
        return False
    made, supplement = sources.old.Evaluator, db_roster.supplement
    sources.old.Evaluator, db_roster.supplement = (lambda: None), (lambda _: stored)
    try:
        return sources.data() is stored     # fills its lru_cache
    finally:
        sources.old.Evaluator, db_roster.supplement = made, supplement


def store_data(e, path):
    """Write the file for give_data. A folder that cannot be written is no error."""
    import sources
    part = path.with_name(f'{path.name}.{os.getpid()}')
    try:
        part.write_bytes(stored_key(e).encode()+b'\n'+pickle.dumps(sources.data(), 5))
        os.replace(part, path)
    except OSError:
        part.unlink(missing_ok=True)


# ---------------------------------------------------------------- fights
def points(bond):
    """Every main card of this process is fought with so many affection points. Before init_worker and run_key: these read the scenarios, so a worker with
    other points is refused, and ledger, store and fights in memory never mix the two."""
    rules = importlib.import_module('main_rules')
    plain = getattr(rules.main_card, 'func', rules.main_card)
    rules.main_card = plain if bond == BONDS[0] else partial(plain, bond=bond)      # the simulator's own card has the first


def start_worker(root, args, key, prepared, bond=None):
    """Initializer of every worker. Refuses to fight under another setting than the parent (effects, account, backend, affection). bond: see points()."""
    package()
    e = load_engine(root)
    if bond:
        points(bond)
    if prepared:
        give_data(e, prepared)
    e.init_worker(*args)        # it also ends the worker when the app kills this program
    if e.run_key(e._run) != key:
        raise RuntimeError('worker settings differ from the parent')


@lru_cache(200_000)
def _suited(team, mode, ref):
    import profiles
    e = sys.modules['engine']
    p, way = e.party(team), f'{team.crystal}|{mode}'
    return carriers.carried(p, {i: x for i, x in profiles.resolve(e._run.account).items() if i in p.ids}, e.bsc.PATTERNS[0], (way,), CARRIERS)


def suited(team, basis):
    """The party as it fights: with the holders it names, else those of the simulator and the ticked weapons that it leaves over with the one who
    gains most (carriers.py). The same object where that changes nothing, so every fight of an account without those ticks stays what it was."""
    e = sys.modules['engine']
    if isinstance(team, e.HeldTeam) or not set(carriers.ITEMS) & set(e._run.gear or ()):
        return team
    new = _suited(team, basis.mode, id(e.adapter()))
    return e.hold(team, new) if new else team       # this very object: the cache may know an equal one


def holder_lists(job):
    """The engine's holder_options. The first is the one that the party fights with when it names none."""
    e, t = sys.modules['engine'], suited(*job)
    some = e.holder_options(job)
    return tuple(dict.fromkeys([tuple(map(tuple, t.holders)), *some])) if t is not job[0] else some


def ready(job):
    """The job as the simulator gets it."""
    t, basis, draws = job
    return sys.modules['engine'].seeded((suited(t, basis), basis, draws))


def python_rows(job):
    return sys.modules['engine'].pattern_rows(ready(job))


PIECE = 24                  # most fights in one message to a Rust worker
SMALL = 24                  # below this many fights per place in the queue the messages are a quarter of that
MANTLE = 2020               # armour type of the back members who can wear the フォレストマント
MANTLE_SECONDS, MANTLE_ATTACK = 15, 500


def mantle_rows(job):
    """[({member: extra damage a フォレストマント would give, by formula}, boss damage)] of fights without it.
    A hit counts within 15 s after any force chain ended, times 500 / (1000 + attack buffs in force), with the weight
    that the score gives to that moment (research/equipment/forest_mantle/FOREST_MANTLE_KO.md)."""
    e = sys.modules['engine']
    t, basis, draws = job
    opt = e.combat.Options() if basis.area == 3 else e.combat.Options(area_count=basis.area)
    out = []
    for k, end, seed in draws:
        scenario = e.fight_scenario(basis, end)
        g = e.bsc.BossFight(e.party(suited(t, basis)), scenario, seed, e.bsc.PATTERNS[k], e._run.cfg, opt)
        window = float(getattr(scenario, 'db_end_window', 0))
        gain, ended = Counter(), [float('-inf')]
        chain_done, credit_clip = g.chain_done, g.credit_clip

        def done(key):
            ended[0] = float(g.now)
            return chain_done(key)

        def credit(n, value, actor=None, event=None):
            now = float(g.now)
            if not n and actor in g.m and now-ended[0] <= MANTLE_SECONDS:
                weight = min(1., max(0., ((1+window)*basis.length-now)/(2*window*basis.length))) if window else 1.
                v = g.channels.values[actor]
                gain[actor] += float(value)*weight*MANTLE_ATTACK/(1000+v[10]-v[11]+v[14])
            return credit_clip(n, value, actor, event)
        g.chain_done, g.credit_clip = done, credit
        boss = float(g.finish().totals['boss'])
        out.append((dict(gain), boss))
    return out


def load_native(e, folder):
    """rust_sim/native.py on the engine's current run. Raises unless the library accepts this simulator."""
    if not (folder/'native.py').is_file():
        raise NativeRefused(f'no native.py in {folder}')
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
    native = importlib.import_module('native')
    if Path(native.__file__).resolve().parent != folder.resolve():
        raise NativeRefused(f'another native.py is loaded: {native.__file__}')
    return native.Runner(e.adapter(), threads=1), 'rust-'+native.build()


_native = None


def start_native(folder, name, *args):
    """Initializer of a Rust worker."""
    global _native
    start_worker(*args)
    _native, mine = load_native(sys.modules['engine'], folder)
    if mine != name:
        raise RuntimeError(f'worker library {mine} differs from the parent {name}')


def native_rows(job):
    """[(damage,)] of a job, and why fights of it went back to Python."""
    before = Counter(_native.fallback)
    rows = _native.boss_batch([ready(job)])[0]
    return [(row[0],) for row in rows], Counter(_native.fallback)-before


def native_heals(job):
    """native_rows with (R, H per minute) of every healer: [(damage, rates)]."""
    before = Counter(_native.fallback)
    rows = _native.boss_batch([ready(job)])[0]
    return [row[:2] for row in rows], Counter(_native.fallback)-before


class PythonBackend:
    """Worker processes, one account."""
    def __init__(self, e, run, workers, root, prepared, start=start_worker, first=(), last=()):
        self.e, self.name, self.size, self.restarted = e, 'python', 2*workers, None
        self.make = lambda n: ProcessPoolExecutor(n, initializer=start, initargs=(*first, root, e.worker_args(run), e.run_key(run), prepared, *last))
        self.pool = self.make(workers)
        self.warm = [self.pool.submit(e.inventory) for _ in range(workers)]

    def works(self):
        """Whether the pool still takes work. False after a worker has died, also in the moment before the pool knows."""
        if not all(p.is_alive() for p in list((self.pool._processes or {}).values())):
            return False
        try:
            self.pool.submit(int)
            return True
        except BrokenProcessPool:
            return False

    def run(self, jobs, tick, fn=None):
        """Rows of every job, in order. Few jobs are out at a time, so a cancel leaves little behind. When a worker dies, for
        example without memory, one worker goes on from there. If that one dies too, the error leaves."""
        futures, sent, k = {}, 0, 0
        try:
            while k < len(jobs):
                pool = self.pool
                try:
                    while sent < len(jobs) and sent < k+self.size:
                        futures[sent] = pool.submit(fn or python_rows, jobs[sent])
                        sent += 1
                    while not wait([futures[k]], timeout=TICK/2).done:
                        tick()
                    row = futures[k].result()
                except BrokenProcessPool as error:
                    tick()                      # nobody waits after a cancel
                    if self.pool is pool:       # else another run() has replaced it already
                        if self.restarted:
                            raise
                        self.restarted = f'{type(error).__name__}: {error}'[:300]
                        pool.shutdown(wait=False, cancel_futures=True)
                        self.size = 2
                        self.pool = self.make(1)
                    futures, sent = {}, k
                    continue
                del futures[k]
                k += 1
                yield row
        finally:
            for f in futures.values():
                f.cancel()

    def heals(self, jobs, tick):
        """run() with the healing rates in the second place of every row."""
        yield from self.run(jobs, tick)

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)


class RustBackend(PythonBackend):
    """Worker processes that fight with the library, one thread each. Preparing a party is Python and takes longer than its
    twelve fights, so threads of one process would wait for it. Refuses unless the library accepts this simulator."""
    def __init__(self, e, run, workers, folder, root, prepared, runner=None, last=()):
        self.e, self.fallback, self.given, self.restarted, self.library = e, Counter(), None, None, None if runner else folder
        if runner is None:
            self.runner, self.name = load_native(e, folder)
        else:                   # tests: any object with boss_batch, in this process
            self.runner = self.given = runner(e.adapter(), workers)
            self.name = 'rust-given'
        self.workers = workers, folder, run, root, prepared, last
        self.pool = None

    def works(self):
        return self.given is not None or super().works()

    def open(self):
        """After the self-check, so that a refused library starts no processes."""
        if self.given is None:
            name, (workers, folder, run, root, prepared, last) = self.name, self.workers
            super().__init__(self.e, run, workers, root, prepared, start_native, (folder, name), last)
            self.name, self.size = name, 3*workers
            self.warm[0].result()       # a library that fails in the workers only

    def run(self, jobs, tick, fn=None):
        if self.given is not None:
            for job in jobs:
                tick()
                yield fn(job) if fn else self.given.boss_batch([ready(job)])[0]
            return
        if fn:
            yield from super().run(jobs, tick, fn)
            return
        # Few parties left: smaller messages, so that no worker waits for the last one. The fights of one end time go together,
        # because every end time has to be prepared.
        size = PIECE if sum(len(ds) for _, _, ds in jobs) > SMALL*self.size else PIECE//4
        places = []         # per job: the positions of its draws in every message
        for _, _, ds in jobs:
            order = range(len(ds)) if size == PIECE else sorted(range(len(ds)), key=lambda k: ds[k][1])
            cuts = [0]
            for n in range(1, len(ds)):
                if n-cuts[-1] == size or size < PIECE and ds[order[n]][1] != ds[order[n-1]][1]:
                    cuts.append(n)
            places.append([order[a:z] for a, z in zip(cuts, [*cuts[1:], len(ds)])])
        rows = super().run([(t, b, tuple(ds[k] for k in part)) for (t, b, ds), parts in zip(jobs, places) for part in parts], tick, native_rows)
        for (_, _, ds), parts in zip(jobs, places):
            out = [None]*len(ds)
            for part in parts:
                got, back = next(rows)
                self.fallback.update(back)
                for k, row in zip(part, got):
                    out[k] = row
            yield out

    def heals(self, jobs, tick):
        if self.given is not None:
            yield from self.run(jobs, tick)
            return
        for rows, back in super().run(jobs, tick, native_heals):
            self.fallback.update(back)
            yield rows

    def check(self, team, basis):
        """SELF_CHECK fights again in Python, bit for bit."""
        job = team, basis, tuple(self.e.final_draws(1)[:SELF_CHECK])
        ours, theirs = self.runner.boss_batch([ready(job)])[0], python_rows(job)
        same = [(type(a[0]), a[0]) == (type(b[0]), b[0]) for a, b in zip(ours, theirs)]
        if len(ours) != len(theirs) or not all(same):
            raise NativeRefused(f'{same.count(False)} of {len(theirs)} fights differ from Python')

    def close(self):
        if self.pool:
            super().close()


class Session:
    """Engine, workers and known fights of one (root, breakthroughs, affection, backend, workers, store). Outlives a request."""
    def __init__(self, key, root, levels, tracked, backend, workers, store, native, runner, prepared, rules, bond):
        self.key, self.audit = key, {}
        e = self.e = load_engine(root)
        points(bond)
        everybody = e.on_account(e.roster(), None)      # a fight depends only on its ten members, see tests
        ids = [row[0] for row in everybody.entries]
        account = everybody if levels is None else e.on_account(ids, {i: levels.get(i, 0) for i in ids})
        run = e.Run('on', account, gear=e.owned_gear(tracked), **{'charger_'+k: v for k, v in rules.items() if k in ('duty', 'sets')})
        if prepared and not give_data(e, prepared):
            store_data(e, prepared)         # once per version, then the workers have it too
        self.backend = PythonBackend(e, run, workers, root, prepared, last=(bond,)) if backend == 'python' else None
        e.init_worker(*e.worker_args(run))              # this process decides, displays and drives Rust
        _suited.cache_clear()                           # it goes by the id of the adapter, which may come again
        self.meta, capable = e.inventory()
        self.usable = capable & {row[0] for row in account.entries}
        if backend == 'rust':
            try:
                self.backend = RustBackend(e, run, workers, native, root, prepared, runner, (bond,))
                form = e.Formation(self.usable, self.meta, e.GEMS[0], **rules)
                self.backend.check(form.start(), e.Basis(e.GEMS[0], 'idle', SEARCH_LENGTH))
                self.backend.open()
            except Exception as error:      # any trouble with the library: the Python path is always there
                self.audit['backend_refused'] = f'{type(error).__name__}: {error}'[:500]
                if self.backend:
                    self.backend.close()
                self.backend = PythonBackend(e, run, workers, root, prepared, last=(bond,))
        self.account, self.run, self.settings = account, run, e.run_key(run)
        self.settings.pop('account')
        self.version = e.digest(e.VERSION)
        self.known = defaultdict(lambda: defaultdict(dict))      # basis -> team -> {(pattern, end, vote): damage}
        self.rates = defaultdict(lambda: defaultdict(dict))      # the same for healing rates, only of fights that were asked for them, never stored
        self.checked, self.trusted, self.lists = {}, set(), {}
        self._table = self.store = None
        if store:
            package()
            from precompute.ledger import Ledger
            self.store = Ledger(store)
            who = dict(carriers=carriers_print()) if set(carriers.ITEMS) & set(run.gear or ()) else {}       # who holds what when the party does not say
            self.context = self.store.context(dict(schema='fast-1', engine=self.version, backend=self.backend.name, tracked_gear=tracked,
                                                   settings=self.settings, **who))
        self.read = set()
        self.given = Counter()          # basis -> fights in known that came from a published ledger

    # -- identity of members, the same digest as the published ledger
    def profile(self, team):
        package()
        from precompute import probe, tee
        if self._table is None:
            self._table, self._digests = probe.account(self.account), {}
        return tee.profile_digest(self._table, team.ids, self._digests)

    def fields(self, team, basis, mode):
        """The engine's own refusal of Scenario settings that ON would silently drop."""
        if mode not in self.checked:
            found = self.e.ignored_fields((team, basis))
            if found:
                raise ValueError(f'the simulator ignores these settings: {found}')
            self.checked[mode] = found

    def recall(self, basis):
        """Fights of this basis from the store on disk, once per session."""
        if self.store is None or basis in self.read:
            return
        self.read.add(basis)
        from precompute import draws
        from precompute.ledger import digest, unpack_draw
        for group, rows in self.store.rows(self.context, digest(self.card(basis))).items():
            team = self.e.Team(basis.crystal, *group[:4])
            if set(team.ids) <= self.usable and group[4] == self.profile(team):
                have = self.known[basis][team]
                for key, value in rows.items():
                    cell, seed = unpack_draw(key)
                    have[cell % draws.PATTERNS, cell//draws.PATTERNS, seed//draws.CELLS] = value

    @staticmethod
    def card(basis):
        return dict(kind='boss', **asdict(basis))

    def keep(self, basis, team, draws, values):
        self.known[basis][team].update(zip(draws, values))
        if self.store is not None and not isinstance(team, self.e.HeldTeam):     # the ledger has no place for holders
            self.store.add(self.context, self.card(basis), (team.front, team.back, team.assist, team.wind, self.profile(team)),
                           [6*end+k for k, end, _ in draws], [self.e.fight_seed(*d) for d in draws], values)

    def forget(self, search, basis):
        """Make room for a card. Every length of a crystal and mode starts with the same search at 60 s: its fights go last, and those that a
        ledger gave do not count against them, the card alone would hold those as well."""
        def size(b):
            return sum(map(len, self.known[b].values()))
        for others, given in ((lambda b: (b.crystal, b.mode) != (basis.crystal, basis.mode)), 0), (lambda b: b not in (search, basis), 0), (lambda b: True, 1):
            if sum(size(b)-given*self.given[b] for b in self.known) > MEMORY:
                for b in [*filter(others, self.known)]:
                    del self.known[b], self.given[b]
                self.read = {b for b in self.read if not others(b)}

    def close(self):
        self.backend.close()
        if self.store is not None:
            self.store.close()


# ---------------------------------------------------------------- published ledger
def books(folder, tracked):
    """Ledgers that this request reads. `folder` holds one ledger, or the sets `none` and `all` (fought without and with all
    ticked items, as the regeneration writes them). Everybody tries the parties of both, those of the nearer set first: the
    best party of one set can beat the best one of the other under the conditions of that other. Fights are taken only from
    a set with the same conditions, see Published."""
    if folder is None:
        return []
    sets = {n: folder/n/'ledger' if (folder/n/'ledger').is_dir() else folder/n for n in ('none', 'all') if (folder/n).is_dir()}
    if not sets:
        return [folder]
    want = ['all', 'none'] if tracked else ['none', 'all']
    return [sets[n] for n in want if n in sets]


def ledger_print(folders):
    try:
        return sha([[p.name, p.stat().st_size] for f in folders for p in sorted(f.glob('*.led'))])[:16] if folders else None
    except OSError as error:
        return type(error).__name__


LIBRARY, EQUAL = 'abyss_sim.dll', 'equal_libraries.json'


def equal_libraries(folder):
    """sha256 of the library in this folder of native.py and of those whose fights are bit for bit the same: the file EQUAL beside native.py,
    {sha256: [sha256 of older ones]}, written by hand after a complete comparison. Nothing else makes two libraries equal."""
    mine = hashlib.sha256((folder/'bin'/LIBRARY).read_bytes()).hexdigest()
    listed = json.loads((folder/EQUAL).read_text(encoding='utf-8')) if (folder/EQUAL).is_file() else {}
    return {mine, *listed.get(mine, [])}


class Published:
    """Parties of a T1 ledger, best first. Fights enter the session only from a context whose inputs are the same."""
    def __init__(self, session, folder):
        package()
        from precompute.ledger import Ledger
        self.s, self.book, self.notes = session, Ledger(folder, readonly=True), []

    def contexts(self, basis):
        """Context ids fought under the inputs of this session."""
        from precompute import draws, probe
        e = self.s.e
        docs = {c: d[0] for c, d in self.book.contexts.items() if d[0]['info'].get('kind') == 'boss'}
        files = {(Path(name).name, value) for name, value in e.VERSION.items()}
        have = {c: {tuple(x) for part in d['info'].get('files', {}).values() for x in part} for c, d in docs.items()}
        same = {c: d for c, d in docs.items() if files <= have[c]}
        folder = getattr(self.s.backend, 'library', None)
        if same and folder:         # the library is no part of e.VERSION
            equal = equal_libraries(folder)
            same = {c: d for c, d in same.items() if {v for name, v in have[c] if name == LIBRARY} <= equal}
            if not same:
                self.notes.append('ledger of another library: party names only')
        if not same:
            return set()
        form = e.Formation(self.s.usable, self.s.meta, basis.crystal, duty=self.s.run.charger_duty)
        old, e.BACKEND = e.BACKEND, None
        try:
            seen = probe.run('boss', (form.start(), basis), str(e.SIM))
        finally:
            e.BACKEND = old
        want = dict(effects=seen['effects'], equipment=seen['equipment'], setup=seen['setup'], seed_rule=draws.ROTATED,
                    patterns=list(e.bsc.PATTERNS), bounds=list(e.BOUNDS))
        return {c for c, d in same.items() if all(json.loads(json.dumps(v)) == d['key'].get(k) for k, v in want.items())}

    @staticmethod
    def plain(team, basis):
        """The ledger was fought with the simulator's own holders. Is that how this party fights here?"""
        return suited(team, basis) is team

    def replay(self, basis, team, fights):
        """Bit for bit check of stored fights against this PC."""
        draws = tuple(sorted(fights))[:SELF_CHECK]
        rows = self.s.e.pattern_rows(self.s.e.seeded((team, basis, draws)))
        return all(type(r[0]) is type(fights[d]) and r[0] == fights[d] for d, r in zip(draws, rows))

    def load(self, basis):
        """[Team], best first. Score = mean against the best-measured party on common draws, less one error."""
        from precompute import draws
        from precompute.ledger import digest, unpack_draw
        e, slot = self.s.e, digest(self.s.card(basis))
        cards = [c for c, card in self.book.index if card == slot]
        try:
            trusted = self.contexts(basis) if cards else set()
        except Exception as error:
            trusted = set()
            self.notes.append(f'ledger used for party names only: {type(error).__name__}: {error}'[:300])
        scores = {}
        for context in cards:
            docs = {}
            for group, rows in self.book.rows(context, slot).items():
                if set(group[0]+group[1]+group[2]) <= self.s.meta.keys():
                    docs[group] = {(c % 6, c//6, seed//draws.CELLS): v
                                   for (c, seed), v in ((unpack_draw(k), v) for k, v in rows.items())}
            if not docs:
                continue
            if context in trusted:
                mine = {g: f for g, f in docs.items() if set(g[0]+g[1]+g[2]) <= self.s.usable
                        and self.s.profile(e.Team(basis.crystal, *g[:4])) == g[4] and self.plain(e.Team(basis.crystal, *g[:4]), basis)}
                first = max(mine, key=lambda g: len(mine[g]), default=None)
                if first and self.replay(basis, e.Team(basis.crystal, *first[:4]), mine[first]):
                    for g, f in mine.items():
                        self.s.known[basis][e.Team(basis.crystal, *g[:4])].update(f)
                    self.s.given[basis] += sum(map(len, mine.values()))
                    self.notes.append(f'{sum(map(len, mine.values()))} ledger fights reused')
                elif first:
                    self.notes.append('ledger replay differs on this PC: party names only')
            base = docs[max(docs, key=lambda g: (len(docs[g]), g))]
            for group, fights in docs.items():
                common = [d for d in fights if d in base]
                total = sum(base[d] for d in common)
                if total:
                    score = sum(fights[d] for d in common)/total * (1-.23/sqrt(len(common)))
                    team = e.Team(basis.crystal, *group[:4])
                    scores[team] = max(score, scores.get(team, 0))
        return sorted(scores, key=lambda t: (-scores[t], repr(t)))


# ---------------------------------------------------------------- one request
def plain_order(base, basis, teams, form):
    """Default of the `ranker` hook: guide rank, slots in turn. A table may return another order of `teams`.
    The order decides only what is fought first within a budget."""
    return teams


class Feed:
    """Pool of an engine BossCache. Shifts the vote numbers, serves known fights, has the others fought.
    wear: {party: the same party with chosen holders}, that one fights."""
    def __init__(self, job, offset, wear):
        self.job, self.offset, self.wear = job, offset, wear

    def map(self, fn, jobs):
        if fn in (self.job.e.holder_options, self.job.e.rifle_shots):       # no damage: lists of holders, counts of an effect
            return self.job.s.backend.run(list(jobs), self.job.tick, holder_lists if fn is self.job.e.holder_options else fn)
        if fn is not self.job.e.boss_rows:
            raise RuntimeError(f'unexpected job {fn!r}')
        return self.job.fight([(self.wear.get(t, t), b, tuple((k, end, s+self.offset) for k, end, s in ds)) for t, b, ds in jobs])


@lru_cache(None)
def codes(root):
    """(TRACKED, OWNABLE) of the engine of this root, codes only, sorted. TRACKED: one copy each, fights decide who holds it.
    OWNABLE: only whether it is there, the simulator hands it out. An engine without OWNABLE has none. Read from the source,
    {code: name} written out as dict(...) or {...}, because a request is checked before the engine is loaded."""
    found = {}
    for x in ast.parse((root/'research/detect/engine.py').read_text(encoding='utf-8-sig')).body:
        if isinstance(x, ast.Assign) and len(x.targets) == 1 and getattr(x.targets[0], 'id', None) in ('TRACKED', 'OWNABLE'):
            found[x.targets[0].id] = tuple(sorted([k.arg for k in x.value.keywords] if isinstance(x.value, ast.Call) else [k.value for k in x.value.keys]))
    return found['TRACKED'], found.get('OWNABLE', ())


def __getattr__(name):
    if name not in ('TRACKED', 'TICKS'):
        raise AttributeError(name)
    e = sys.modules.get('engine')       # the loaded one, else that of ROOT
    six, more = codes(Path(e.__file__).resolve().parents[2] if e else (HERE/ROOT).resolve())
    return six if name == 'TRACKED' else tuple(sorted(six+more))        # TRACKED: the holder is chosen by fights. TICKS: all that a request may name


def clean(request, known=None):
    """Normal form of a request. Everything that can change the card is in it. known: the codes that may be ticked."""
    if request.get('schema') != SCHEMA:
        raise ValueError('request schema')
    mode, crystal, length = request['mode'], request['crystal'], request['length']
    if mode not in ('idle', 'manual') or crystal not in ('붕괴', '허공') or type(length) is not int or length not in FIGHT_COST:
        raise ValueError('mode / crystal / length')
    how = request.get('breakthrough_mode', 'default')
    if how not in ('default', 'custom') or type(request['void_unlocked']) is not bool:
        raise ValueError('breakthrough_mode / void_unlocked')
    owned = sorted({int(i) for i in request['owned']})
    tracked = sorted(request.get('tracked_gear') or [])
    if known is not None and not set(tracked) <= set(known) or len(set(tracked)) != len(tracked):
        raise ValueError(f'tracked_gear: {tracked}')
    levels = {str(int(i)): n for i, n in (request.get('breakthroughs') or {}).items()} if how == 'custom' else {}
    if any(type(n) is not int or not 0 <= n <= 9 for n in levels.values()):
        raise ValueError('breakthroughs are 0..9')
    bond = request.get('bond', BONDS[0])
    if type(bond) is not int or bond not in BONDS:
        raise ValueError(f'bond: {bond}')
    # Named or not, 0 is 0. Members that are not owned do not matter.
    levels = {i: n for i, n in sorted(levels.items()) if n and int(i) in owned}
    return dict(schema=SCHEMA, owned=owned, breakthrough_mode=how, breakthroughs=levels, tracked_gear=tracked,
                void_unlocked=request['void_unlocked'], mode=mode, crystal=crystal, length=length, bond=bond)


def any_dealer_may_leave(form):
    """The same Formation without the rule that one area dealer and one single-target dealer stand in the back."""
    class Loose(type(form)):
        def gaps(self, t):
            return [gap for gap in super().gaps(t) if gap not in KIND_GAPS]
    new = copy.copy(form)
    new.__class__ = Loose
    return new


def late_last(form):
    """The same Formation with LATE on the last core seat in every order it gives, so searches never judge her elsewhere."""
    def push(t):
        core = t.back[:4]
        return replace(t, back=(*(i for i in core if i != LATE), LATE, *t.back[4:])) if LATE in core[:-1] else t

    class Late(type(form)):
        def sort(self, t):              # only shown_chain has one
            return push(super().sort(t))

        def role_order(self, t):
            return push(super().role_order(t))

        def orders(self, t, *, both_fronts=True):
            return (v for v in super().orders(t, both_fronts=both_fronts) if v == push(v))
    new = copy.copy(form)
    new.__class__ = Late
    return new


def shown_chain(form):
    """The same Formation with the back orders that a card may show: in the core healers and buffers, then debuffers, unknown,
    dealers with LATE last, and LAST_SEAT behind the other member of the reserve (user, 2026-12-23). Its role_order() is the usual one brought into
    this order, and its orders() are only those, so the order searches decide inside a class and among the reserves. The climbs keep the engine's own order."""
    order = sys.modules['engine'].ROLE_ORDER
    rank, moved = {i: 0 if i in form.healers | form.subs else order.index(fc) for i, fc in form.fc_roles.items()}, {}

    class Shown(type(form)):
        def sort(self, t):
            t = replace(t, back=(*sorted(t.back[:4], key=rank.get), *sorted(t.back[4:], key=LAST_SEAT.__eq__)))
            return self.last(t) if LAST_SEAT in t.back[:-1] else t

        def last(self, t):
            """The same people with LAST_SEAT behind them, if that breaks no other rule and keeps the healer. Only a small account has her in the core."""
            if t not in moved:
                gaps, able = set(self.gaps(t)), {}
                for back in permutations([i for i in t.back if i != LAST_SEAT]):
                    v = replace(t, back=(*sorted(back[:4], key=rank.get), *back[4:], LAST_SEAT))
                    more = set(self.gaps(v))-gaps
                    if self.legal(v) and self.violations(v) <= self.violations(t) and (not more & HEALER_GAPS or v.back[4] in self.fifth & self.healers):
                        able[v] = len(more), sum(a != b for a, b in zip(v.back, t.back)), v.back
                moved[t] = min(able, key=able.get, default=t)
            return moved[t]

        def role_order(self, t):
            new = self.sort(super().role_order(t))
            return new if set(new.back[:4]) == set(t.back[:4]) else self.sort(super().role_order(new))       # else others are in the core now

        def orders(self, t, *, both_fronts=True):
            return (v for v in super().orders(t, both_fronts=both_fronts) if v == self.sort(v))
    new = copy.copy(form)
    new.__class__ = Shown
    return late_last(new)


class Job:
    _chain = None

    def __init__(self, request, budget, options):
        self.req, self.opt = request, options
        six = codes((options.get('session') or {}).get('root') or (HERE/ROOT).resolve())[0]
        self.ticks = [t for t in request['tracked_gear'] if t in six]      # those that need a holder, see codes()
        self.stop, self.lock = threading.Event(), threading.Lock()
        self.stage, self.stage_length, self.asked = 'prepare', SEARCH_LENGTH, Counter()
        self.fought, self.fought_cost, self.fight_seconds = 0, 0., 0.
        self.seconds, self.stage_start = {}, monotonic()
        self.result = self.error = None
        self.lead, self.repeats = {}, 0
        self.use(budget)
        self.card = dict(schema=SCHEMA, card=f"{request['mode']}-{request['crystal']}-{request['length']}",
                         request_hash=sha(request), versions=None, status='running', best=None, tied=None, position=None,
                         assault=None, survival=None, def_down=None, mob=None, mob_all=None, dealer=None, relaxed=[], warnings=[], shortage=None, audit={})

    def use(self, budget):
        self.b, ticks = budget, len(self.ticks)
        times = 1, len(self.req['owned']), ticks > 0, ticks
        self.plan = {k: sum(n*x for n, x in zip(row, times)) for k, row in budget.plan[min(self.req['length'], 120)].items()}
        turn = sum(self.plan[k]*FIGHT_COST[self.req['length'] if k == 'carry' else SEARCH_LENGTH] for k in ('climb', 'carry') if k in self.plan)
        turn = turn*budget.turn/100/FIGHT_COST[self.req['length']]
        if self.opt.get('ledger'):
            cost = sum(self.plan[k]*(FIGHT_COST[self.req['length']] if k == 'carry' else 1) for k in ('climb', 'carry') if k in self.plan)
            self.plan['ledger'] = cost*budget.share/100/FIGHT_COST[self.req['length']]
            self.plan['final'] *= 1.2       # one finalist more
            self.plan = {k: self.plan[k] for k in sorted(self.plan, key=STAGES.index)}
        self.plan['final'] += turn

    @property
    def chain(self):
        """shown_chain of the current formation."""
        if self._chain is None or self._chain[0] is not self.form:
            self._chain = self.form, shown_chain(self.form)
        return self._chain[1]

    # -- progress
    def tick(self):
        if self.stop.is_set():
            raise Stopped

    def cost(self, stage):
        """Of one fight of this stage, in 60 s fights of the backend."""
        c = FIGHT_COST[self.req['length'] if stage in ('carry', 'ledger', 'final', 'after', 'mantle') else SEARCH_LENGTH]
        if stage == 'mantle' and self.opt['session']['backend'] == 'rust' and not self.card['audit'].get('backend_refused'):
            c *= RUST_GAIN*self.opt['session']['workers']       # one Python thread instead
        return c

    def progress(self):
        done = total = 0.
        passed = True
        for stage, usual in self.plan.items():
            c = self.cost(stage)
            total += usual*c
            passed = passed and stage != self.stage
            if passed and self.stage != 'prepare':
                done += usual*c
            elif stage == self.stage:
                done += min(self.asked[stage], .98*usual)*c
        left = None
        if self.fought >= 60 and self.fight_seconds > 1:
            left = max(1, ceil((total-done)*self.fight_seconds/self.fought_cost))
        name = 'prepare' if self.stage == 'prepare' else 'final' if self.stage in ('final', 'after', 'mantle') else 'search'
        return dict(done=int(done), total=int(total), stage=name, seconds_left=left)

    def message(self):
        with self.lock:
            return dict(self.card, audit={}, progress=self.progress())     # the thread is still writing the audit

    def enter(self, stage):
        self.tick()
        now = monotonic()
        self.seconds[self.stage] = self.seconds.get(self.stage, 0)+now-self.stage_start
        with self.lock:
            self.stage, self.stage_start = stage, now

    def show(self, team):
        """Intermediate best party."""
        with self.lock:
            self.card['best'] = self.party(self.chain.sort(team))

    # -- fights
    def fight(self, jobs):
        """Rows for BossCache.ensure: (damage, no healing rates)."""
        s = self.s
        plan = []
        for team, basis, draws in jobs:
            have = s.known[basis][team]
            plan.append(tuple(d for d in draws if d not in have))
        todo = [(t, b, need) for (t, b, _), need in zip(jobs, plan) if need]
        rows, t0 = s.backend.run(todo, self.tick), monotonic()
        for (team, basis, draws), need in zip(jobs, plan):
            self.tick()
            if need:
                s.keep(basis, team, need, [r[0] for r in next(rows)])
                now = monotonic()
                self.fought += len(need)
                self.fought_cost += len(need)*FIGHT_COST[basis.length]
                self.fight_seconds += now-t0
                t0 = now
            self.asked[self.stage] += len(draws)
            have = s.known[basis][team]
            yield [(have[d], {}) for d in draws]

    def cache(self, offset=0, wear={}):
        c = self.e.BossCache(Feed(self, offset, wear))
        c.rotated = True
        return c

    # -- the thread
    def run(self, turn):
        try:
            while not turn.acquire(timeout=TICK):       # an abandoned search is still on its way out
                self.tick()
            try:
                self.s = session(self.req, **self.opt['session'])
                self.e = self.s.e
                if self.opt['name'] == 'rust' and self.s.backend.name == 'python':     # refused: Python cannot pay the Rust budget
                    self.opt = {**self.opt, 'name': 'python'}
                    self.use(BUDGETS['python'])
                self.tick()
                self.result = self.recommend()
            finally:
                turn.release()
        except BaseException as error:
            self.error = error

    def recommend(self):
        e, s, req, b = self.e, self.s, self.req, self.b
        self.books = books(self.opt['ledger'], req['tracked_gear'])
        self.card['versions'] = dict(engine=s.version[:16], fast=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16],
                                     ledger=ledger_print(self.books), backend=s.backend.name, budget=sha(asdict(b))[:8], carriers=carriers_print(),
                                     rules=self.opt.get('rules', RULES))
        if self.opt['ranker'] is not plain_order:
            self.card['versions']['ranker'] = str(getattr(self.opt['ranker'], 'version', repr(self.opt['ranker'])))
        key = sha([req, self.card['versions'], self.opt['name']])
        if key in RESULTS:
            card = json.loads(RESULTS[key])
            card['audit'].pop('workers_restarted', None)
            return card
        audit = self.card['audit']
        audit.update(s.audit, backend=s.backend.name, profile=self.opt['name'])
        unknown = [i for i in req['owned'] if i not in s.usable]
        if unknown:
            audit['not_computable'] = unknown
        if req['crystal'] == '허공' and not req['void_unlocked']:
            return self.finish('error', reason='void_locked')
        form = self.form = self.formation()
        if not form.layouts:
            need = form.shortage()['minimum']['shortage']
            return self.finish('impossible', shortage={k: v for k, v in need.items() if v})
        search = e.Basis(req['crystal'], req['mode'], SEARCH_LENGTH)
        basis = e.Basis(req['crystal'], req['mode'], req['length'])
        s.forget(search, basis)
        s.recall(search)
        s.recall(basis)
        self.gains = defaultdict(dict)      # basis -> change -> gain in the first cycle, against its latest leader
        self.ends, self.mantle = [], {}     # where other climbs ended; party -> mantle order
        starts = self.starts()
        published = self.published(search, basis)       # before the first fight: its fights save time, they are the same fights
        s.fields(next(iter(starts)), search, (req['mode'], req['crystal']))
        self.enter('screen')
        cache, wide = self.cache(), search
        kept = self.screen(cache, search, starts, b.starts, b.keep)
        self.enter('climb')
        first = [ts[0] for ts in map(list, e.by_layout(kept))]
        climbed = []
        for t in dict.fromkeys(first+kept):
            if len(climbed) < b.climbs:
                climbed.append(self.climb(cache, search, t, b.explore, b.rough))
        climbed.extend(self.climb(cache, search, t, b.explore, b.rough) for t in self.wild(b.wild, set(climbed)))
        # 120 / 180 s climb again at their own length: 60 s only finds the branches for them.
        ranked = self.settle(cache, search, climbed, b.climb if basis == search or not b.again else 0)
        self.enter('order')
        orders = e.BossSearch(self.chain, cache, req['mode'], SEARCH_LENGTH, b.order_race, 1, {}, e.auto_rungs(b.order_race[2]))
        orders.optimize(ranked[:b.order if basis == search or not b.again else 1])
        role = self.chain.role_order
        found = [orders.ordered.get(role(t), role(t)) for t in ranked]
        origin = {role(t): starts[t] for t in reversed(ranked) if t in starts}
        if basis != search:
            self.enter('carry')
            cache, wide = self.cache(), basis
            teams = dict.fromkeys(v for t, o in zip(ranked[:b.carry], found) for v in (o, t))
            # The best parties at 60 s are often one party with small changes. Another length can prefer quite another one:
            # the ends of all climbs come along.
            teams.update(dict.fromkeys(climbed if b.again else ()))
            kept = self.screen(cache, basis, teams, len(teams) if b.again else 2*b.carry, 2*b.carry if b.again else b.carry)
            self.gains[basis].update(self.gains[search])        # what helped at 60 s is tried first
            self.ends = []
            first = dict.fromkeys(self.canon(t) for t in [*[ts[0] for ts in map(list, e.by_layout(kept))], *kept])
            apart = []
            for t in first:         # parties at least three members apart, then the rest
                if all(len(set(t.ids)-set(v.ids)) > 2 for v in apart):
                    apart.append(t)
            first = dict.fromkeys([*apart, *first])
            climbed = [self.climb(cache, basis, t, b.explore, b.rough) for t in list(first)[:b.again]]
            found = self.settle(cache, basis, [*climbed, *kept[:2]], b.local)
            orders = e.BossSearch(self.chain, cache, req['mode'], req['length'], b.order_race, 1, {}, e.auto_rungs(b.order_race[2]))
        # One order per composition, best first.
        self.wear, self.lists, self.fitting, self.gear_fights, self.tried = {}, {}, None, 0, {}
        finalists = firsts(found, role)[:b.final]
        more, ends = self.lane(basis, published, found[0]) if published else ([], [])
        self.enter('final')
        if self.ticks:
            orders = e.BossSearch(self.chain, self.cache(0, self.tried), req['mode'], req['length'], b.order_race, 1, {}, e.auto_rungs(b.order_race[2]))
            finalists = self.dressed(cache, basis, found, [*climbed, *kept], orders)
            if more:
                more = self.dressed(cache, basis, more, ends, orders, replace(b, near=3, sure=3, final=1))
        else:
            more = self.arranged(basis, more[:1], orders)
            if basis != search:     # at 60 s the search has done it
                finalists = self.arranged(basis, finalists, orders)
        if more:                # they join, nobody leaves
            known = set(map(role, finalists))
            origin.update((role(t), 'ledger') for t in more if role(t) not in known)
            finalists = firsts([*finalists, *more], role)
        more, ends = self.turned(basis, finalists[0], found) if b.turn else ([], [])
        if more:                # the same
            more = self.dressed(self.cache(), basis, more, ends, orders, replace(b, near=3, sure=3, final=1)) if self.ticks else self.arranged(basis, more[:1], orders)
            known = set(map(role, finalists))
            origin.update((role(t), 'fronts') for t in more if role(t) not in known)
            finalists = firsts([*finalists, *more], role)
        if self.ticks and b.last:       # the searches fight with the holders of the simulator: a neighbour can be better with its own ones
            for _ in range(ROUNDS):         # until the best one is the best of its neighbours
                more = self.beside(cache, basis, finalists, orders)
                if not more:
                    break
                known = set(map(role, finalists))
                origin.update((role(t), 'neighbour') for t in more if role(t) not in known)
                finalists = firsts([*finalists, *more], role)
        return self.final(finalists, basis, cache, wide, orders, origin)

    def beside(self, cache, basis, finalists, orders):
        """The best one-slot change of the best finalist, both with their best holders. Nothing when this party was looked at before."""
        b, before, notes = self.b, self.asked[self.stage], self.card['audit'].setdefault('beside', [])
        held, draws = self.cache(HOLDER_VOTE, self.wear), self.e.final_draws(self.fitting.n)
        held.ensure(finalists, basis, draws)
        best = self.canon(max(finalists, key=lambda t: self.score(held, basis, t, self.fitting.n)))
        if any(x['first'] == asdict(best) for x in notes):
            return []
        last = b.last//3 if notes else b.last       # the first round finds most of it
        near = [t for t in dict.fromkeys([*self.neighbours(best, basis), *self.reseated(best)]) if self.fits(t)]
        for votes, stay in (b.race[0], 3*last), (b.race[1], last):
            cache.ensure(near, basis, self.e.final_draws(votes))
            near = sorted(near, key=lambda t: (-self.score(cache, basis, t, votes), repr(t)))[:stay]
        more = self.dressed(cache, basis, near, [], orders, replace(b, near=last, final=1)) if near else []
        notes.append(dict(first=asdict(best), tried=len(near), asked=self.asked[self.stage]-before))
        return more

    def reseated(self, t):
        """One-slot changes of the back together with one move between the seats of the chain and the last ones: the newcomer comes into the chain
        and somebody of it takes the free last seat, or somebody from a last seat moves up and the newcomer sits there."""
        lane = [i for i in self.form.lanes['back'] if i not in t.ids]
        for r in range(4, len(t.back)):
            for k, new in product(range(4), lane):
                for up, down in (new, t.back[k]), (t.back[r], new):
                    back = list(t.back)
                    back[k], back[r] = up, down
                    yield self.canon(replace(t, back=tuple(back)))

    def turned(self, basis, best, found):
        """The other number of fronts than the first place has, climbed for itself: from the first place with one front member more and one
        of the back less, or the other way round, and from the best parties that the search has met. Such a step costs damage until
        the rest of the party fits, so the usual climbs, which leave a party only for a better one, do not take it. (parties, best first,
        [where the quick climbs ended])."""
        b, best, before = self.b, self.canon(best), self.asked[self.stage]
        other = 3-len(best.front)
        teams = dict.fromkeys([*[t for t in map(self.canon, found) if len(t.front) == other][:b.keep], *self.sides(best)])
        teams = [t for t in teams if self.fits(t)]
        if not teams:
            return [], []
        limit = sum(n*self.cost(stage) for stage, n in self.asked.items() if stage in ('screen', 'climb', 'order', 'carry'))*b.turn/100/self.cost(self.stage)
        cache, self.ends = self.cache(), [best]
        kept = self.screen(cache, basis, teams, len(teams), b.keep)
        room = limit-self.asked[self.stage]+before      # a half is for the careful climb
        ends = [self.climb(cache, basis, t, min(b.explore, room/4), b.rough, other) for t in kept[:2]]
        ranked = self.measured(cache, basis, b.race[2], list(dict.fromkeys(ends)))
        v = self.climb(cache, basis, self.canon(ranked[0]), limit-self.asked[self.stage]+before, b.race, other)
        ranked = self.measured(cache, basis, b.race[2], [v])
        self.card['audit']['turned'] = dict(starts=len(teams), limit=round(limit), asked=self.asked[self.stage]-before, first=asdict(best), start=asdict(kept[0]), best=asdict(ranked[0]))
        return ranked, ends

    def sides(self, t):
        """t with one front member more or less, whoever that is, and one of the back less or more."""
        form = self.form
        for wind in dict.fromkeys((t.wind, False)):
            if len(t.front) == 2:
                for f, i in product(t.front, form.backs):
                    if i not in t.ids:
                        yield self.canon(replace(t, front=(f,), back=(*t.back, i), wind=wind))
            else:
                for i, k in product(form.lanes['front'], range(len(t.back))):
                    if i not in t.ids:
                        rest = t.back[:k]+t.back[k+1:]
                        for back in dict.fromkeys((rest, (*rest[:k], *rest[-1:], *rest[k:-1]))):       # the last one can take the free seat
                            yield self.canon(replace(t, front=(*t.front, i), back=back, wind=wind))

    def lane(self, basis, published, winner):
        """Climbs from published parties at the length of the card, with a cache of their own. Runs after the search, which
        therefore does not depend on a ledger. ([party], best first, [where the quick climbs ended])."""
        e, b = self.e, self.b
        self.enter('ledger')
        fought = self.fought
        limit = sum(n*self.cost(stage) for stage, n in self.asked.items())*b.share/100/self.cost('ledger')
        cache, apart = self.cache(), []
        for t in self.screen(cache, basis, published, len(published), len(published)):
            if len(apart) < b.branches and all(len(set(t.ids)-set(v.ids)) > 2 for v in apart):
                apart.append(t)
        self.ends = [winner]
        room = limit-self.asked['ledger']       # a third is for the careful climb
        ends = [self.climb(cache, basis, t, min(b.explore, room*2/3/len(apart)), b.rough) for t in apart]
        ranked = self.measured(cache, basis, b.race[2], list(dict.fromkeys(ends)))
        if len(set(ranked[0].ids)-set(winner.ids)) > 2:
            self.ends = [winner, *(t for t in ranked[:9] if t != ranked[0])]
            v = self.climb(cache, basis, self.canon(ranked[0]), limit-self.asked['ledger'], b.race)
            ranked = self.measured(cache, basis, b.race[2], [v])
        self.card['audit']['lane'] = dict(starts=len(published), climbs=len(apart), limit=round(limit), asked=self.asked['ledger'], fought=self.fought-fought,
                                          search=asdict(winner), best=asdict(ranked[0]), start=asdict(apart[0]))
        return ranked, ends

    # -- candidates
    def formation(self, **kw):
        """The engine's rules. `rules` goes to the engine as it is, for example the number of chargers it demands."""
        return late_last(self.e.Formation(set(self.req['owned']) & self.s.usable, self.s.meta, self.req['crystal'],
                                          **self.opt.get('rules', RULES), **kw))

    def starts(self):
        """{party: where it came from}, canonical back order, only the least relaxed ones."""
        e, form = self.e, self.form
        winds = (False, True) if self.req['mode'] == 'manual' else (False,)
        out = dict.fromkeys((self.canon(t) for wind in winds for t in form.starts(wind).values()), 'engine')
        out = {t: why for t, why in out.items() if form.legal(t)}
        if not out:
            raise RuntimeError('no legal party although the seats can be filled')
        if min(map(self.bare, out)) and form.healers | form.subs:       # no start shows it: every healer, kind of seat and front member
            more = (form.start(dict(front=(f,), back=(None,)*k+(j,)), layout, wind) for j in form.backs if j in form.healers | form.subs
                    for k in (0, 4, 5) for layout in form.layouts for wind in winds for f in form.lanes['front'])
            out.update((t, 'engine') for t in [self.canon(t) for t in more if t] if form.legal(t))
            if FIFTH_HEALER and min(map(self.bare, out)):       # the engine may give the fifth seat to another member first
                five = form.fifth & form.healers
                out.update((t, 'engine') for t in [self.canon(t.slot('back', 4, i)) for t in list(out) if len(t.back) > 4 for i in sorted(five-set(t.ids))] if form.legal(t))
        # The engine fills the core with a healer. One start per layout that leaves this to the healer of the fifth seat.
        seen = set()
        for t in list(out):
            if e.layout_key(t) not in seen:
                ways = [v for v in self.handovers(t) if form.legal(v)]
                if ways and t.back[4] not in form.fifth:
                    seen.add(e.layout_key(t))
                    out.setdefault(min(ways, key=lambda v: (form.cost(v), len(form.gaps(v)))), 'engine')
        self.most_bare = min(map(self.bare, out))
        out = {t: why for t, why in out.items() if self.healed(t)}
        self.least = min(map(form.cost, out))
        return {t: why for t, why in out.items() if form.cost(t) == self.least}

    def bare(self, t):
        """0: a healer in the core, or the healer of the fifth seat there. 1: only one elsewhere. 2: none."""
        form = self.form
        if FIFTH_HEALER and len(t.back) > 4 and t.back[4] in form.fifth & form.healers:
            return 0
        return len(HEALER_GAPS & set(form.gaps(t)))

    def healed(self, t):
        """A healer at least as good placed as this account can have, whatever the damage. Which of the two ways, core or fifth
        seat, is left to the fights, like the other gaps of the engine (dealers, area or single target, mana)."""
        return self.bare(t) <= self.most_bare

    def handovers(self, t):
        """The only healer of the core leaves and the healer of the fifth seat comes in, or the other way round: two seats at
        once, because neither half alone is a party with a healer (or a better one). The core seat goes to anybody."""
        form = self.form
        five, core, tail = form.fifth & form.healers, t.back[:4], t.back[4:]
        inside = [i for i in core if i in form.core_heal]
        if not FIFTH_HEALER or not five or not tail:
            return
        if tail[0] not in five and len(inside) == 1 and not five & set(t.ids):
            k = core.index(inside[0])
            for new in sorted(five):
                for i in (*tail, *(i for i in form.backs if i not in t.ids and i not in form.core_heal and i != new)):
                    for x in [(x,) for x in tail if x != i] if len(tail) == 2 else [()]:
                        yield self.canon(replace(t, back=(*core[:k], i, *core[k+1:], new, *x)))
        elif tail[0] in five and not inside:
            for new in form.backs:
                if new in form.core_heal and new not in five:
                    for k in range(4):
                        yield self.canon(replace(t, back=(*core[:k], new, *core[k+1:], core[k], *tail[1:])))

    def fits(self, t):
        """Whether the search may fight t for a place on the card."""
        return self.form.legal(t) and self.form.cost(t) <= self.least and self.healed(t)

    def published(self, search, basis):
        """Parties of the ledgers that this account can form, then those with one or two members missing, refilled: the first of
        each set, then only parties at least three members apart, best first. The ledgers hold hundreds of variants of their
        first places. Empty when no ledger can be used."""
        form = self.form
        whole, broken, torn, notes = [], [], [], []

        def add(out, t, top):
            new = top or all(len(set(t.ids)-set(v.ids)) > 2 for v in out)
            if new:
                out.append(t)
            return new
        for b in dict.fromkeys((basis, search)):
            rows = []
            for folder in self.books:
                try:
                    if folder not in self.s.lists:
                        self.s.lists[folder] = Published(self.s, folder), {}
                    book, lists = self.s.lists[folder]
                    if b not in lists:
                        lists[b] = [t for t in book.load(b) if all(self.s.meta[i][0] == lane for lane in ('front', 'back', 'assist') for i in getattr(t, lane))]
                    rows.append(lists[b])
                    notes += [n for n in book.notes if n not in notes]
                except Exception as error:      # missing, damaged, foreign: the card is made without it
                    notes.append(f'ledger {folder.name} not used: {type(error).__name__}: {error}'[:300])
            tops = {r[0] for r in rows if r}
            for t in dict.fromkeys(t for place in zip_longest(*rows) for t in place if t):      # two ledgers take turns
                self.tick()
                missing = len(set(t.ids)-form.owned)
                if not missing and len(whole) < self.b.starts//3:
                    if self.healed(t):
                        add(whole, self.canon(t), t in tops)
                elif 0 < missing <= 2 and len(broken) < self.b.starts//4 and (len(t.front), len(t.back)) in form.layouts and add(torn, t, t in tops):
                    # The engine's own guide filling: the same roles first, then the usual rules.
                    v = form.start(dict(front=t.front, back=t.back, assist=t.assist), (len(t.front), len(t.back)), t.wind)
                    if v and self.healed(v):
                        add(broken, self.canon(v), t in tops)
        if notes:
            self.card['audit']['ledger'] = notes
        self.starts()       # legal() goes by the engine's latest start of a layout: the usual ones once more after those above
        return [t for t in dict.fromkeys([*whole, *broken]) if self.fits(t)]

    def wild(self, n, known):
        """n starts built around a few random members: units that no guide and no climb puts together. Same request,
        same starts. They fight at the
        search length: the other lengths of the account have the same ones, and find these fights in memory."""
        form, rng = self.form, random.Random(sha([{**self.req, 'length': SEARCH_LENGTH}, n]))
        winds = (False, True) if self.req['mode'] == 'manual' else (False,)
        out, tries = {}, 0
        while len(out) < n and tries < 20*n:
            tries += 1
            nf, nb = layout = rng.choice(form.layouts)
            pick = {lane: tuple(rng.sample(form.lanes[lane], min(k, len(form.lanes[lane])))) for lane, k in
                    (('front', rng.randint(0, nf)), ('back', rng.randint(2, 4)), ('assist', rng.randint(0, 2)))}
            t = form.start(pick, layout, rng.choice(winds))
            t = t and self.canon(t)
            if t and self.fits(t) and t not in known:
                out[t] = None
        return list(out)

    def score(self, cache, basis, team, votes):
        return fmean(cache.values(team, basis, self.e.final_draws(votes)))

    def screen(self, cache, basis, teams, first, second):
        teams = list(teams)
        if len(teams) > first:      # ledger parties lead the list, the engine's own must not be cut off
            teams = teams[:first//2] + teams[len(teams)-(first-first//2):]
        for votes, keep in ((1, second), (3, None)):
            cache.ensure(teams, basis, self.e.final_draws(votes))
            teams.sort(key=lambda t: -self.score(cache, basis, t, votes))
            if keep:                # the best of every layout stays
                teams = teams[:keep] + [ts[0] for ts in map(list, self.e.by_layout(teams)) if ts[0] not in teams[:keep]]
        self.show(teams[0])
        return teams

    def measured(self, cache, basis, votes, first):
        """Every party that reached a full verdict, best mean first."""
        draws = self.e.final_draws(votes)
        cache.ensure(first, basis, draws)
        teams = [t for (t, b), rows in cache.data.items() if b == basis and all(d in rows for d in draws)]
        return sorted(teams, key=lambda t: (-self.score(cache, basis, t, votes), repr(t)))

    def settle(self, cache, basis, teams, limit):
        """Careful climbs from the best of these parties until the best party measured is the end of one."""
        b, before = self.b, self.asked[self.stage]
        ranked, settled = self.measured(cache, basis, b.race[2], teams), set()
        # The best of every layout first: from one layout no small change leads to another.
        tops = [ts[0] for ts in map(list, self.e.by_layout(ranked))][:b.layouts]
        while True:
            left = limit-self.asked[self.stage]+before
            # A party measured on the way can be better than the one where the climb ended: go on from there.
            share, t = (3, tops.pop(0)) if tops else (1, ranked[0])
            if left <= 0 or t in settled and share == 1:
                break
            self.ends = [v for v in ranked[:9] if v != t]
            v = self.climb(cache, basis, self.canon(t), left//share, b.race)
            settled.add(t if v != t else None)
            if self.card['audit']['climbs'][-1]['end'] == 'local best':
                settled.add(v)
            ranked = self.measured(cache, basis, b.race[2], [v])
        return ranked

    def canon(self, t):
        """One name per composition. The order of the assists changes no fight (out/t4/assist_order.py)."""
        t = self.form.role_order(t)
        return replace(t, assist=tuple(sorted(t.assist)))

    # -- climb
    @staticmethod
    def change(t, v):
        """What turns t into v, as sorted (member, new member) pairs. Two pairs = two seats swapped."""
        gone, new = set(t.ids)-set(v.ids), set(v.ids)-set(t.ids)
        if len(gone) == len(new) == 1:
            return (gone.pop(), new.pop()),
        if gone or new:
            return None
        if t.front != v.front:
            a, b = t.front
        else:
            (a,), (b,) = set(t.back[:4])-set(v.back[:4]), set(v.back[:4])-set(t.back[:4])
        return tuple(sorted(((a, b), (b, a))))

    def apply(self, t, change):
        new = dict(change)
        lanes = {k: tuple(new.get(i, i) for i in getattr(t, k)) for k in ('front', 'back', 'assist')}
        return self.canon(replace(t, **lanes))

    def neighbours(self, t, basis, gaps=False):
        """{party: change} of every one-slot change, slots in turn. The engine leaves out those that empty a role
        (the only single-target dealer, say). With gaps they are in: the placement rules allow them, fights decide.
        The healer is never emptied, see healed()."""
        at, rows = Counter(), {}
        for slot, v in self.form.moves(t, allow_gaps=gaps):
            v = self.canon(v)
            if v != t and v not in rows and self.form.cost(v) <= self.least and self.healed(v):
                rows[v] = at[slot]
                at[slot] += 1
        teams = sorted(rows, key=rows.get)      # stable: slot order within a rank
        return {v: self.change(t, v) for v in self.opt['ranker'](t, basis, teams, self.form)}

    def bridges(self, t):
        """Changes of the layout or of the front crystal, which no one-slot change reaches."""
        form, e = self.form, self.e
        for kind in ('tank', 'wind') if self.req['mode'] == 'manual' else ('tank',):
            for v, _, _ in form.alternatives(t, kind):
                yield self.canon(v)
        if len(t.front) == 2:
            for wind in dict.fromkeys((t.wind, False)):
                for f in t.front:
                    for i in form.backs:
                        if i not in t.ids:
                            yield self.canon(replace(t, front=(f,), back=t.back+(i,), wind=wind))
        if t.wind:
            yield replace(t, wind=False)

    def worth(self, basis):
        """{member: mean gain of the changes that brought it in, any leader}. Only orders what is tried next."""
        got = defaultdict(list)
        for change, gain in self.gains[basis].items():
            for _, new in change:
                got[new].append(gain)
        return {i: fmean(v) for i, v in got.items()}

    def crossings(self, t):
        """The leader with the front, back or assist row of the parties where other climbs ended."""
        for o in self.ends:
            for rows in (('front',), ('back',), ('assist',), ('front', 'assist'), ('front', 'back'), ('back', 'assist')):
                yield self.canon(replace(t, **{k: getattr(o, k) for k in rows}, wind=o.wind if 'front' in rows else t.wind))

    def twice(self, t, basis, limit):
        """Crossings, healer handovers, bridges and pairs of the least bad single changes."""
        form, gains, worth = self.form, self.gains[basis], self.worth(basis)
        out = {v: None for v in (*self.crossings(t), *self.handovers(t)) if v != t and self.fits(v)}
        bridges = sorted(dict.fromkeys(self.bridges(t)), key=lambda v: -sum(worth.get(i, 0) for i in set(v.ids)-set(t.ids)))
        room = len(out)+limit//2
        for v in self.opt['ranker'](t, basis, bridges, form):
            if len(out) >= room:
                break
            if self.fits(v):
                out[v] = None
        ids, singles = set(t.ids), []
        for c in sorted(gains, key=lambda c: (-gains[c], c)):
            old, new = {a for a, _ in c}, {b for _, b in c}
            if old <= ids and (new == old or not new & ids):
                singles.append((c, old, new, gains[c]))
            if len(singles) >= 40:
                break
        pairs = [(-(x[3]+y[3]), x[0]+y[0]) for x, y in combinations(singles, 2) if not x[1] & y[1] and not x[2] & y[2]]
        room = max(len(out), limit)
        for _, c in sorted(pairs):
            if len(out) >= room:
                break
            v = self.apply(t, c)
            if v not in out and v != t and form.allowed(t, v) and self.fits(v):
                out[v] = None
        return out

    def climb(self, cache, basis, t, limit, race, fronts=None):
        """Race chunks of changes against the leader until nothing wins or the budget ends. fronts: only parties with so many."""
        e, b = self.e, self.b
        rungs, start = e.auto_rungs(race[2]), self.asked[self.stage]
        gains, log = self.gains[basis], self.card['audit'].setdefault('climbs', [])
        row = dict(length=basis.length, votes=race[2], start=asdict(t), steps=0, races=0, end='budget')
        log.append(row)
        led, done, step, asked, careful = {t}, {t}, 0, set(), race == b.race
        near, opened = {}, set()    # what this leader beat -> gain; those whose own changes were tried

        def key(item):
            """Changes that helped an earlier leader, then new ones by what is known of the newcomer, then those that hurt."""
            gain = gains.get(item[1])
            return (1, -sum(worth.get(new, 0) for _, new in item[1])) if gain is None else (0 if gain > 0 else 2, -gain)

        # Three questions per leader: the usual one-slot changes, a second look at the best of them, then several slots
        # at once and changes that empty a role. Then the same one step further: every one-slot change of the parties that
        # came closest. Two members can be worth much together although each of them alone costs damage.
        while self.asked[self.stage]-start < limit:
            how = race
            if step == 0:
                worth = self.worth(basis)
                todo = dict(sorted(((v, c) for v, c in self.neighbours(t, basis).items() if v not in done), key=key))
            elif step == 1:
                how, again = b.look, self.neighbours(t, basis)
                again = [v for v in sorted(again, key=lambda v: -gains.get(again[v], -100.)) if v not in led]
                todo = dict.fromkeys(again[:b.chunk]) if careful and step not in asked else {}
            elif step == 3:
                todo = {}
                while not todo and len(opened) < b.deep and careful and len(opened) < len(near):
                    v = min((v for v in near if v not in opened), key=lambda v: (-near[v], repr(v)))
                    opened.add(v)
                    todo = {w: None for w in self.neighbours(v, basis, True) if w not in done}
            else:
                todo = self.neighbours(t, basis, True) if careful else {}
                todo = {v: c for v, c in {**dict.fromkeys(self.twice(t, basis, b.pairs)), **todo}.items() if v not in done}
            if fronts:
                todo = {v: c for v, c in todo.items() if len(v.front) == fronts}
            if not todo:
                if step == 3:
                    row['end'] = 'local best'
                    break
                step += 1
                continue
            asked.add(step)
            chunk = list(todo)[:b.chunk if step < 3 else None]
            won = e.boss_race(cache, {t: chunk}, basis, how, None, rungs)
            row['races'] += 1
            for v in chunk:
                done.add(v)
                if step != 1:
                    near[v] = cache.prelim(t, v, basis, race[0])['gain']
                if todo[v]:
                    gains[todo[v]] = near[v]
            if t in won:
                t, step, asked = won[t][0], 0, set()
                row['steps'] += 1
                led.add(t)
                done = set(led)         # never back to an earlier leader
                near, opened = {}, set()
                self.show(t)
        row.update(fights=self.asked[self.stage]-start, best=asdict(t))
        return t

    # -- holders of ticked items
    def halved(self, basis, lists, ladder):
        """{party: [(holder list, damage)], best first} of {party: holder lists}: all lists fight a few votes, the best
        ones more, as the ladder ((votes, how many stay), ...) says. The simulator's own list always stays."""
        e, pool, left = self.e, self.cache(HOLDER_VOTE+self.e.GEAR_START).pool, {t: list(hs) for t, hs in lists.items()}
        for votes, stay in ladder:
            jobs = [(e.hold(t, h), basis, tuple(e.final_draws(votes))) for t, hs in left.items() for h in hs]
            total = iter([sum(row[0] for row in rows) for rows in pool.map(e.boss_rows, jobs)])
            self.gear_fights += 12*votes*len(jobs)
            worth = {t: {h: next(total) for h in hs} for t, hs in left.items()}
            left = {t: list(dict.fromkeys([*sorted(hs, key=lambda h: -worth[t][h])[:stay], lists[t][0]])) for t, hs in left.items()}
        return {t: [(h, worth[t][h]) for h in hs] for t, hs in left.items()}

    def lifts(self, basis, teams):
        """{party: damage with the best holders found by a short look / with those of the simulator}, {party: both lists}."""
        self.lists.update(zip(teams, self.s.backend.run([(t, basis) for t in teams], self.tick, holder_lists)))
        best = self.halved(basis, {t: self.lists[t] for t in teams}, self.b.tries)
        lift, both = {}, {}
        for t, rows in best.items():
            own = self.lists[t][0]
            lift[t], both[t] = rows[0][1]/(dict(rows)[own] or 1), (own, rows[0][0])
        return lift, both

    def arranged(self, basis, teams, orders, chain=None):
        """These parties in their best back order at the length of the card. It can add as much as the holders, to one party
        and not to its neighbour, so finalists do not meet without it. Ticked items stay where the usual order wants them
        during the search, then the new order chooses again."""
        chain, out = chain or self.chain, []
        role = chain.role_order
        bases = list(dict.fromkeys(map(role, teams)))
        if self.ticks:
            self.dress(basis, bases)
            for t in bases:
                if t in self.wear and t not in orders.ordered:
                    self.tried.update((v, self.e.hold(v, self.wear[t].holders)) for v in chain.orders(t, both_fronts=False))
        orders.cache.ensure(bases, basis, self.e.final_draws(self.b.order_race[2]))
        orders.optimize(bases)
        for t in teams:
            new = orders.ordered[role(t)]
            if new == role(t) != t == chain.sort(t):       # an earlier search, at 60 s or with other holders, liked this order better
                if self.ticks:
                    self.dress(basis, [t])
                both, n = self.cache(0, self.wear), self.b.order_race[2]
                both.ensure([new, t], basis, self.e.final_draws(n))
                usual, other = (self.score(both, basis, v, n) for v in (new, t))
                self.card['audit'].setdefault('orders', []).append(dict(party=asdict(t), usual=new.back, gain_percent=100*(other/usual-1) if usual else None,
                                                                        kept='earlier' if other > usual else 'usual'))
                new = t if other > usual else new
            out.append(new)
        if self.ticks:
            self.dress(basis, out)
        return out

    def dressed(self, cache, basis, found, others, orders, b=None):
        """Finalists with ticked items, best first. The searches fight with the holders of the simulator, but the best
        holders add 0 to 10 % and more, to one party much and to its neighbour nothing. So the best measured parties and
        the ends of the other climbs try their holders first. Sets self.wear, chosen on votes of their own."""
        e, b = self.e, b or self.b
        votes = b.race[2]

        def who(t):         # the order of the front row makes no other party here
            return frozenset(t.front), frozenset(t.back), frozenset(t.assist), t.wind
        teams = firsts(found, who)[:b.near]
        rough = e.final_draws(min(9, votes))
        seen = set(map(who, teams))
        others = [t for t in dict.fromkeys(map(self.canon, others)) if who(t) not in seen]
        cache.ensure([*teams, *others], basis, rough)
        mean = {t: fmean(cache.values(t, basis, rough)) for t in [*teams, *others]}
        least = (1-b.reach/100)*max(mean.values())
        for t in sorted(others, key=lambda t: (-mean[t], repr(t))):
            if mean[t] >= least and all(len(set(t.ids)-set(v.ids)) > 1 for v in teams):
                teams.append(t)
        cache.ensure(teams, basis, e.final_draws(votes))
        mean = {t: self.score(cache, basis, t, votes) for t in teams}
        lift, lists = self.lifts(basis, teams)
        # A few votes per holder say little about the gain, so the best guesses fight once more with and without. The best
        # party of the search is always one of them.
        likely = dict.fromkeys([teams[0], *sorted(teams, key=lambda t: (-mean[t]*lift[t], repr(t)))[:b.sure]])
        worn = {t: e.hold(t, lists[t][1]) for t in likely if lists[t][1] != lists[t][0]}
        own, held = self.cache(HOLDER_VOTE), self.cache(HOLDER_VOTE, worn)
        for c, ts in (own, likely), (held, worn):
            c.ensure(list(ts), basis, e.final_draws(votes))
        value = {t: max(self.score(c, basis, t, votes) for c, ts in ((own, likely), (held, worn)) if t in ts) for t in likely}
        ranked = sorted(likely, key=lambda t: (-value[t], repr(t)))[:b.final]
        ranked += [teams[0]] if teams[0] not in ranked else []      # its lead comes from many more fights than the others had here
        self.card['audit'].setdefault('holders', []).extend(
            dict(party=asdict(t), mean=mean[t], lift=round(lift[t], 4), again=value.get(t), taken=t in ranked) for t in teams)
        ranked = self.arranged(basis, ranked, orders)
        held = self.cache(HOLDER_VOTE, self.wear)
        held.ensure(ranked, basis, e.final_draws(self.fitting.n))
        ranked.sort(key=lambda t: -self.score(held, basis, t, self.fitting.n))
        return ranked

    def chosen(self):
        """The items whose holder is chosen by fights: the ticked ones of TRACKED and the rifle, unless the account lacks it."""
        e = self.e
        lacks = {name for code, name in getattr(e, 'OWNABLE', {}).items() if code not in self.req['tracked_gear']}
        return tuple(n for n in e.chosen_items(self.s.run) if (n in e.TRACKED.values() or n == e.RIFLE) and n not in lacks)

    def dress(self, basis, teams):
        """The holder choice of the engine for these parties, with a wider search."""
        e = self.e
        if self.fitting is None:
            self.fitting = e.BossSearch(self.form, self.cache(HOLDER_VOTE), basis.mode, basis.length, (1, 1, self.b.fit), 1, {}, ())
            self.fitting.tracked = self.chosen()

            def walk(now, fit=self.fitting, best={}):       # the engine's, from item to item, can stop at a chance result: all lists fight
                new = {t: fit.lists[t] for t in now if t not in best}       # called once for each of two starts
                if new:
                    best.update((t, rows[0][0]) for t, rows in self.halved(basis, new, self.b.careful).items())
                    fit.trial(best.items())
                return {t: best[t] for t in now}
            self.fitting.walk = walk
        before = self.fitting.gear_fights
        self.fitting.fit(teams)
        self.wear.update(self.fitting.fitted)
        for t in self.wear.keys() & self.fitting.holders.keys():
            if t not in self.fitting.fitted:       # the default won
                del self.wear[t]
        self.gear_fights += self.fitting.gear_fights-before

    # -- final
    def final(self, finalists, basis, cache, wide, orders, origin):
        """Fresh votes only. The search winner is the incumbent, others need both ends (engine rules)."""
        e, form, b, req = self.e, self.form, self.b, self.req
        n, self.lead = b.votes[req['length']], {}
        plain = fresh = self.cache(FINAL_VOTE)
        if self.ticks:                      # every party fights with its own best holders from here on
            fresh = self.cache(FINAL_VOTE, self.wear)
        judge = e.BossSearch(self.chain, fresh, req['mode'], req['length'], (*b.order_race[:2], n), 1, {}, e.auto_rungs(n))
        first, *rivals = finalists
        judge.tracked = () if self.ticks else self.chosen()
        alive = fresh.halve_groups({first: rivals}, basis, judge.rungs, n)[first]
        fresh.ensure([first, *alive], basis, e.final_draws(n))
        judge.ends.update({t: t for t in [first, *alive]})
        judge.ordered.update({self.chain.role_order(t): t for t in [first, *alive]})
        ranked = judge.ranking(first)
        if not ranked:
            return self.finish('error', reason='no_damage')
        ranked = judge.arm(ranked, first)       # holders of the ticked items and of the rifle, by fights
        top, second = ranked[0], ranked[1] if len(ranked) > 1 else None
        vote = judge.generic_vote(first, top)
        versus = judge.bounds(top, second) if second else None
        kept, rule, _ = e.arrange(vote['verdict'] if vote else '동일 편성', versus['verdict'] if versus else None)
        if kept and not sum(fresh.values(judge.held(first), basis, e.final_draws(n))):
            kept, rule = False, None
        best = first if kept else top
        tied = position = None
        if rule == 'second':
            tied = second
        elif rule == 'cycle' and vote['verdict'] == e.CYCLE_LABEL:
            tied, position = (top, None) if vote.get('position') is False else (None, top)
        if tied:                    # one boss alone may have made the other one the first
            size = len(e.bsc.PATTERNS)
            now, new = ([sum(fresh.values(judge.held(t), basis, e.final_draws(n))[k::size]) for k in range(size)] for t in (best, tied))
            gain = [100*(b/(a or 1)-1) for a, b in zip(now, new)]
            broad = sum(x > BROAD_GAIN for x in gain) >= BROAD_WINS and sum(x < -BROAD_GAIN for x in gain) <= BROAD_LOST
            self.card['audit']['tied_by_boss'] = dict(best=asdict(best), tied=asdict(tied), gain_percent=dict(zip(e.bsc.PATTERNS, gain)), first=broad)
            if broad:
                best, tied = tied, None
        self.show(best)
        self.enter('after')

        def held(t):
            return self.wear.get(t) or judge.held(t)
        order = dict(searched=True, changed=False)
        role = self.chain.role_order(best)
        if role == best and orders.ordered.get(role) != best:        # the ledger lane may have found an order that waits here
            orders.cache.ensure([role], wide, e.final_draws(b.order_race[2]))
            orders.optimize([role])
            other = orders.ordered[role]
            if other != best:
                if self.ticks:
                    self.dress(basis, [other])
                fresh.ensure([other], basis, e.final_draws(n))
                judge.fit([other])
                if judge.bounds(best, other, order=True)['verdict'] == '교체':
                    order['changed'], best = True, other
        loss = {t: -judge.bounds(best, t, order=False)['gain'] for t in (tied, position) if t and t != best}
        assault = self.assault(plain, best, basis, judge)
        saved = self.survival(best, basis, orders, judge)
        free = self.outside(best, basis, cache, plain)
        rows = {t: fresh.values(judge.held(t), basis, e.final_draws(n)) for t in dict.fromkeys([best, first, *alive])}
        extra = {name: way(best, loss, basis, plain, fresh, judge) for name, way in (
            ('def_down', self.def_down), ('mob', partial(self.mob, 'mob', MOB)), ('mob_all', partial(self.mob, 'mob_all', MOB_ALL)))}
        saved['dealer'] = self.dealer(best, loss, basis, plain, fresh, judge)       # the three cards with several parties
        ahead = {v: name for name, some in [*((k, some) for k, (some, _) in saved.items()), *((k, [row]) for k, row in extra.items() if row[0])] for v, *_ in some}
        ahead = {v: ahead[v] for v in sorted(ahead, key=lambda v: -self.lead[v][0]) if self.lead[v][0] > 2*self.lead[v][1]}
        if ahead:
            met, notes = set(map(self.chain.role_order, finalists)), [dict(name=ahead[v], party=asdict(v), gain_percent=self.lead[v][0], error_percent=self.lead[v][1]) for v in ahead]
            join = [v for v in ahead if self.lead[v][2] and self.fits(v) and self.chain.role_order(v) not in met]
            if join and self.repeats < REPEATS:
                self.card['audit'].setdefault('repeats', []).append(dict(best=asdict(best), ahead=notes))
                return self.final(self.joined(best, join, finalists, basis, cache, orders, origin), basis, cache, wide, orders, origin)
            self.card['audit']['stronger_swap'] = notes
        votes = [fmean(rows[best][12*k:12*k+12]) for k in range(n)]
        mean = fmean(votes)
        self.card['audit'].update(
            order=order, outside=free, origin=origin.get(role, 'search'), votes=n, gear_fights=judge.gear_fights+self.gear_fights, verdict=vote and vote['verdict'],
            versus=versus and versus['verdict'], mean=mean,
            error_percent=100*sqrt(sum((v-mean)**2 for v in votes)/(n-1)/n)/mean if n > 1 and mean else None,
            finalists=[dict(party=asdict(t), mean=fmean(rows[t]) if t in rows else None, dropped=t not in rows) for t in finalists],
            fights=dict(asked=dict(self.asked), fought=self.fought), fallback=dict(getattr(self.s.backend, 'fallback', {})))
        ids = [i for i in best.ids if i in e.DIFFICULT]
        training = [i for i in best.front if i in e.training_warnings() and not self.req['breakthroughs'].get(str(i))]       # what helps opens with the first one
        if assault:
            v, lost, reason = assault
            assault = v and held(v), lost, reason
        saved = {kind: ([(held(v), *row) for v, *row in some], reason) for kind, (some, reason) in saved.items()}
        self.enter('mantle')
        self.mantles([held(best), *map(held, loss), assault and assault[0], *(v for some, _ in saved.values() for v, *_ in some), *(row[0] and held(row[0]) for row in extra.values())], basis)
        if assault:
            assault = dict(needed=True, party=self.party(assault[0], lost) if v else None,
                           loss_percent=None if lost is None else round(lost, 2), reason=reason)
        saved = {kind: dict(options=[dict(party=self.party(v, lost), loss_percent=round(lost, 2), leaves=who, **dict(zip(['by'], by))) for v, lost, who, *by in some], reason=reason)
                 for kind, (some, reason) in saved.items()}
        return self.finish(
            'done', best=self.party(held(best)), assault=assault, dealer=saved.pop('dealer'), survival=saved,
            **{name: dict(party=self.party(held(v), lost) if v else None, loss_percent=None if lost is None else round(lost, 2), reason=reason)
               for name, (v, lost, reason) in extra.items()},
            tied=self.party(held(tied), loss[tied]) if tied in loss else None,
            position=self.party(held(position), loss[position]) if position in loss else None,
            relaxed=[k for k in e.PREFERENCE_LABELS if k in form.violations(best)],
            warnings=[dict(code='hard_to_play', id=i) for i in ids]+[dict(code='training_check', id=i) for i in training])

    def leads(self, v, vote, ours, theirs):
        """Remembers by how much the swap party v is ahead of the first place (behind: below 0), the error of that, and the verdict."""
        n = len(ours)//12
        diff = [sum(theirs[12*k:12*k+12])-sum(ours[12*k:12*k+12]) for k in range(n)]
        error = sqrt(sum((x-fmean(diff))**2 for x in diff)/max(1, n-1)/n)
        self.lead[v] = vote['gain'], 100*error*n/(sum(ours) or 1), vote['replace']

    def joined(self, best, join, finalists, basis, cache, orders, origin):
        """The finalists of one more end: the first place, now the incumbent, the others, the swap parties that beat it and where a short climb
        from the best of them ends. No climb may have seen their layout."""
        role, audit = self.chain.role_order, self.card['audit']
        self.repeats += 1
        self.plan['after'] += self.asked['after']+self.b.local
        for name in ('survival', 'def_down', 'mob', 'mob_all', 'dealer', 'tied_by_boss'):
            audit.pop(name, None)
        self.ends = [best]
        more = [self.climb(cache, basis, self.canon(join[0]), self.b.local, self.b.race), *join]
        more = self.arranged(basis, list(dict.fromkeys(more)), orders)
        for t in more:
            origin.setdefault(role(t), 'swap')
        return firsts([best, *finalists, *more], role)

    def as_shown(self, basis, teams, judge):
        """{party: the same with its chosen holders}, those of the card: of the ticked items, or of the rifle alone. Chooses them first."""
        if self.ticks:
            self.dress(basis, teams)
            return self.wear
        judge.fit(teams)
        return judge.fitted

    def assault(self, fresh, best, basis, judge):
        """(party, loss, reason) without a single-target dealer in the back 1-4: the replacement that loses least,
        or why there is none. None = not needed."""
        e, form, b = self.e, self.form, self.b
        if any(form.dealer.get(i) == '단일' for i in best.back[:4]):
            return None
        options = [self.chain.role_order(self.canon(v)) for v, _, _ in form.alternatives(best, 'assault') if self.healed(v)]
        options = self.opt['ranker'](best, basis, list(dict.fromkeys(options)), form)[:b.assault]
        if not options:
            return None, None, ASSAULT_REASONS.get(form.assault_status(best)[1], 'no_legal_swap')
        few = e.staged_groups(fresh, {best: options}, basis, b.race)[best]
        fresh.ensure([best, *few], basis, e.final_draws(b.assault_votes))
        gain = {v: fresh.bounds(best, v, basis, b.assault_votes, order=False)['gain'] for v in few}
        v = max(few, key=gain.get)
        if self.ticks or judge.tracked:     # the card shows both parties with chosen holders: so is the loss, on votes of its own
            worn, n = self.cache(ASSAULT_VOTE, self.as_shown(basis, [best, v], judge)), b.votes[basis.length]
            worn.ensure([best, v], basis, e.final_draws(n))
            gain[v] = worn.bounds(best, v, basis, n, order=False)['gain']
        return v, max(0., -gain[v]), None

    def survival(self, best, basis, orders, judge):
        """{healer, tank: ([(party, loss, who leaves[, 'heal' or 'damage'])], reason)}: one healer more, one tank more. Two parties each, the smaller loss first: one without
        an area dealer, one without a single-target dealer, each the member of that kind whose loss costs least. The people who
        play decide (user, 2026-12-23), so the last dealer of a kind may leave too. Somebody who is no dealer comes first, on top of them, if that costs less than both.
        They never change the first place. The newcomer is the healer who heals the most points per minute (BossSearch.survival
        counts how often) or the tank of the best grade; another one only for a kind that has no party with this one. Behind a main healer in the core a second one
        stands on the reserve seats, with the healer of the fifth seat in the core, and the other way round only if the account can do
        nothing else. The loss comes from votes of its own. After them on the healer card: the main healer who costs least, whoever leaves, if that is
        somebody else and saves HEALER_GAIN. The votes of the healing rates name two of them, the votes of the loss choose. She has a party for each kind too,
        but none that costs as much as the one of the healer who heals the most."""
        e, form, b, out = self.e, self.form, self.b, {}
        limit, votes, search, n = b.survive
        n = min(n, b.assault_votes) if self.ticks else n        # with other holders these votes are new fights, 2 % of a card for each party
        cache, note, loose = self.cache(FINAL_VOTE), self.card['audit'].setdefault('survival', {}), any_dealer_may_leave(form)

        def leaves(v):
            gone, = set(best.ids)-set(v.ids)
            return LEAVES[form.dealer.get(gone)]

        def newcomer(by):
            if kind == 'tank':
                return min(by, key=lambda j: (min(e.TANKS.index(r) for r in form.roles[j] if r in e.TANKS), form.lanes['front'].index(j)))
            if len(by) == 1:
                return next(iter(by))
            groups = {j: vs[:max(1, limit//len(by))] for j, vs in by.items()}
            stand = {j: vs[0] for j, vs in e.staged_groups(cache, groups, basis, b.race, incumbent=best).items()}
            rates = self.received(stand, basis, e.final_draws(votes))
            seen.update(rates)
            placed.append(stand)
            return max(rates, key=lambda j: rates[j][::-1])         # the healing points per minute, not how often (user, 2026-12-23)

        def measured(teams):
            """[(party in its best order, loss)]"""
            if search:                      # the first place stands in its best order too
                teams = self.arranged(basis, teams, look, chain)
            worn = self.cache(ASSAULT_VOTE, self.as_shown(basis, [best, *teams], judge))
            worn.ensure([best, *teams], basis, e.final_draws(n))
            for v in teams:
                self.leads(v, worn.bounds(best, v, basis, n, order=False), *(worn.values(t, basis, e.final_draws(n)) for t in (best, v)))
            return [(v, -self.lead[v][0]) for v in teams]
        for kind in ('healer', 'tank'):
            asked, by, seen, placed = self.asked[self.stage], defaultdict(list), {}, []         # newcomer -> placements
            chain, spare = self.spare_healers(best) if kind == 'healer' else (None, {})
            behind = spare and (form.healers-form.fifth) & set(best.back[:4])
            usual = {} if behind else {self.chain.role_order(self.canon(v)): j for v, _, j in loose.alternatives(best, kind) if self.healed(v)}
            spare = {} if usual else spare
            for v, j in (usual or spare).items():
                by[j].append(v)
            if not by:
                out[kind] = [], self.unsaved(best, kind)
                continue
            j, ways, new = newcomer(by), {}, {}
            for who in LEAVES.values():
                able = {i: some for i, vs in by.items() for some in [[v for v in vs if leaves(v) == who]] if some}
                if j in able or able and who != 'other':
                    new[who] = j if j in able else newcomer(able)
                    ways[who] = able[new[who]][:limit]
            picks = [vs[0] for vs in e.staged_groups(cache, ways, basis, b.race, incumbent=best).values()]
            look = orders
            if search and spare:            # the usual formation has no legal order for these parties
                look = copy.copy(orders)
                look.form, look.ordered, look.order_checks = chain, {}, {}
            picks, lost = zip(*measured(picks))
            lost = dict(zip(ways, lost))
            party, order = dict(zip(ways, picks)), sorted(lost, key=lost.get)
            if order[0] != 'other':
                order = [who for who in order if who != 'other']
            rows = [(party[who], max(0., lost[who]), who, *['heal']*(kind == 'healer')) for who in order]
            out[kind] = rows, None
            note[kind] = dict(new=new, members=len(by), placements=sum(map(len, by.values())), tried=sum(map(len, ways.values())), rates={str(i): x for i, x in seen.items()},
                              gain_percent={who: -x for who, x in lost.items()}, votes=n, reserve=bool(spare))
            if kind == 'healer' and placed:             # the first of them holds every newcomer in the best place, whoever leaves
                stand, draws = placed[0], e.final_draws(votes)
                mains = [i for i in stand if i in form.healers]
                cache.ensure([stand[i] for i in mains], basis, draws)
                mains = sorted(mains, key=lambda i: -sum(cache.values(stand[i], basis, draws)))[:2]
                tried = dict(zip(mains, measured([stand[i] for i in mains]))) if mains else {}
                cheap = min(tried, key=lambda i: tried[i][1], default=None)
                if cheap is not None and cheap not in {i for v, *_ in rows for i in v.ids} and rows[0][1]-max(0., tried[cheap][1]) >= HEALER_GAIN:
                    split = {leaves(tried[cheap][0]): tried[cheap]}         # her best place is raced already, the other kind is not
                    more = {who: some[:limit] for who in KIND_LEAVES if who not in split for some in [[v for v in by[cheap] if leaves(v) == who]] if some}
                    if more:
                        split.update(zip(more, measured([vs[0] for vs in e.staged_groups(cache, more, basis, b.race, incumbent=best).values()])))
                    order, most = sorted(split, key=lambda who: split[who][1]), {who: x for _, x, who, _ in rows}
                    rows += [(split[who][0], max(0., split[who][1]), who, 'damage') for who in order
                             if (who != 'other' or who == order[0]) and max(0., split[who][1]) < most.get(who, inf)]
                    note[kind]['split'] = {who: -x for who, (_, x) in split.items()}
                note[kind]['cheapest'] = {str(i): -x for i, (_, x) in tried.items()}
            note[kind]['asked'] = self.asked[self.stage]-asked
        return out

    def spare_healers(self, best):
        """(formation, {party: newcomer}): one healer more on the reserve seats, for one dealer or for anybody there, if the first place has one healer,
        a main healer in the core or the one of the fifth seat. A leaving core dealer is replaced from the reserve. Of the
        placement rules only 'main healers stand in the core' is lifted, in this formation, and only for the newcomer, and every dealer may leave."""
        form, out = self.form, {}
        healers = form.healers | form.subs
        there = healers & set(best.back)
        if len(there) != 1 or not there & {*(form.healers-form.fifth & set(best.back[:4])), *(form.fifth & set(best.back[4:5]))}:
            return None, out
        form.legal(best)            # the relaxation that this layout needs is counted with the usual rules
        free = any_dealer_may_leave(form)
        free._slot = {(i, k): bad if i in best.ids else bad-{'mainHealerCore'} for (i, k), bad in form._slot.items()}
        chain, core, tail = shown_chain(free), best.back[:4], best.back[4:]
        for k, i in reversed(list(enumerate(best.back))):       # the engine's drops(), and everybody of the reserve but a healer
            if i not in form.dealer and (k < 4 or i in healers):
                continue
            for up in tail if k < 4 else (i,):          # who leaves the reserve: into the core, or the party
                head, rest = tuple(up if x == i else x for x in core), tuple(x for x in tail if x != up)
                for j in sorted(healers-set(best.ids)):
                    for s in range(len(rest)+1):
                        v = replace(best, back=(*head, *rest[:s], j, *rest[s:]))
                        v = replace(v, back=(*chain.role_order(v).back[:4], *v.back[4:]))
                        if v == chain.sort(v) and free.allowed(best, v) and free.violations(v) <= form.violations(best) and self.healed(v):
                            out[v] = j
        return chain, out

    def received(self, picks, basis, draws):
        """{newcomer: (healing received per member and minute, healing points per minute)}, means of these fights."""
        jobs = [(t, basis, tuple((k, end, s+FINAL_VOTE) for k, end, s in draws)) for t in picks.values()]
        known = self.s.rates[basis]
        todo = [job for job in jobs if job[0] not in known or not set(job[2]) <= set(known[job[0]])]
        t0 = monotonic()
        for (t, _, ds), rows in zip(todo, self.s.backend.heals(todo, self.tick)):
            self.tick()
            self.s.keep(basis, t, ds, [row[0] for row in rows])
            known[t].update(zip(ds, (row[1] for row in rows)))
            now = monotonic()
            self.fought += len(ds)
            self.fought_cost += len(ds)*FIGHT_COST[basis.length]
            self.fight_seconds += now-t0
            t0 = now
        self.asked[self.stage] += sum(len(ds) for _, _, ds in jobs)
        out = {j: tuple(sum(known[t][d].get(j, (0., 0.))[k] for d in ds)/len(ds) for k in (0, 1)) for (t, _, ds), j in zip(jobs, picks)}
        return out

    def unsaved(self, best, kind):
        """Why a survival card has no party, as a code of RESULT_SCHEMA_KO.md."""
        form = self.form
        if kind == 'healer':
            pool = form.healers | form.subs
            if len(pool & set(best.back)) >= 2:
                return 'two_healers'
        else:
            pool = {i for i in form.lanes['front'] if form.roles[i] & set(self.e.TANKS)}
            if len(best.front) == 2:
                return 'two_fronts'
        return 'no_legal_swap' if pool-set(best.ids) else 'none_owned'

    def def_down(self, best, shown, basis, plain, fresh, judge):
        """(party, loss, reason): the first place with a front member who lowers the DEF of enemies, for people who time their
        force chains (붕괴, manual)."""
        e, form = self.e, self.form
        if basis.crystal != '붕괴' or basis.mode != 'manual':
            return None, None, 'not_applicable'
        able = {i for i, ways in def_down_fronts(e.DB.with_name('clip.csv')).items() if 'action' in ways or best.wind and 'chain' in ways}
        if able & set(best.front):
            return None, None, 'already_in'
        able = [i for i in form.lanes['front'] if i in able]
        if not able:
            return None, None, 'none_owned'
        v, lost, why = self.one_change('def_down', best, [o for k, i in enumerate(best.front) if not (best.wind and i == e.CHIHIRO)
                                                          for j in able for o in form.front_orders(best.slot('front', k, j))], DEF_DOWN_LOSS, basis, plain, fresh, judge)
        if v and any((set(v.ids), v.wind) == (set(t.ids), t.wind) for t in shown):
            return None, None, 'already_shown'
        return v, lost, why

    def mob(self, name, offered, best, shown, basis, plain, fresh, judge):
        """(party, loss, reason): the first place with one of `offered` for one of the back row, the pair that costs least. The score
        counts the boss only, so nothing else shows what they are good for. If one of them is on the card already, only the first of
        the list is still offered. Nobody of MOB and MOB_ALL leaves for another. Shown whatever it costs: it tells who could make room."""
        new, there = [i for i in offered if i in self.form.backs], set(best.ids).union(*(t.ids for t in shown))
        if not new:
            return None, None, 'not_owned'
        if there & set(offered):
            new = [i for i in new if i == offered[0] and i not in there]
        if not new:
            return None, None, 'already_in' if set(best.ids) & set(offered) else 'already_shown'
        return self.one_change(name, best, [best.slot('back', k, i) for i in new for k, j in enumerate(best.back) if j not in MOB+MOB_ALL],
                               inf, basis, plain, fresh, judge)

    def dealer(self, best, shown, basis, plain, fresh, judge):
        """([(party, loss, None)], reason): the first place with one more dealer in the back for one of its two front members, a party for each of them
        with the dealer and the seat that lose least, the smaller loss first (user, 2026-12-23). The new dealer stands in the reserve, or in
        the core for a dealer who goes there. A wind crystal stays: without it only if no party is legal with it."""
        form, core, tail = self.form, best.back[:4], best.back[4:]
        if len(best.front) != 2:
            return [], 'one_front'
        new = [i for i in form.backs if i in form.dealer and i not in best.ids]
        if not new:
            return [], 'no_dealer'
        backs = [back for i in new for back in ((*core, *tail, i), *((*core[:k], i, *core[k+1:], *tail, j) for k, j in enumerate(core) if j in form.dealer))]
        found, notes = {}, {}
        for wind in dict.fromkeys((best.wind, False)):
            for keep, gone in (best.front[::-1], best.front):
                options = [v for v in dict.fromkeys(self.chain.sort(replace(best, front=(keep,), back=back, wind=wind)) for back in backs) if form.legal(v) and self.healed(v)]
                if options and keep not in form.rule['secondFrontOnly']:
                    found[gone] = self.one_change('dealer', best, options, inf, basis, plain, fresh, judge)[:2]
                    notes[gone] = self.card['audit'].pop('dealer')
            if found:
                break
        if not found:
            return [], 'no_legal_swap'
        order = sorted(found, key=lambda gone: -notes[gone]['gain_percent'])
        self.card['audit']['dealer'] = dict(gain_percent=notes[order[0]]['gain_percent'], leaves={str(gone): notes[gone] for gone in order})
        some = [(*found[gone], None) for gone in order if not any((set(found[gone][0].ids), found[gone][0].wind) == (set(t.ids), t.wind) for t in shown)]
        return some, None if some else 'shown'

    def one_change(self, name, best, options, most, basis, plain, fresh, judge):
        """(party, loss, reason): of these changes of one member the one that loses least against the first place. Nothing is searched, the back
        keeps the order of the first place. The loss is that of the parties as shown, on the votes of the final."""
        e, form, b = self.e, self.form, self.b
        options = [o for o in dict.fromkeys(map(self.chain.sort, options)) if form.legal(o) and self.healed(o)]
        if not options:
            return None, None, 'no_legal_swap'
        asked, before = self.asked[self.stage], self.gear_fights
        few = e.staged_groups(plain, {best: options}, basis, b.race)[best]
        rough = {v: plain.prelim(best, v, basis, b.race[1]) for v in few}
        note = self.card['audit'][name] = dict(options=len(options), rough=[dict(front=v.front, back=v.back, gain_percent=x['gain'], error=x['se']) for v, x in rough.items()])
        # Far behind: other holders do not bring back that much, see BUDGETS reach.
        few, gain = [v for v, x in rough.items() if x['gain']+3*x['se'] >= -most-(b.reach if self.ticks else 0)], None
        if few:
            note['lists'] = [self.hand_over(basis, best, v, judge) for v in few]
            if len(few) > 1:                # the seat first, with fewer votes
                k = min(b.race[2], judge.n)
                fresh.ensure([judge.held(t) for t in (best, *few)], basis, e.final_draws(k))
                few.sort(key=lambda v: -fresh.bounds(judge.held(best), judge.held(v), basis, k, order=False)['gain'])
            fresh.ensure([judge.held(best), judge.held(few[0])], basis, e.final_draws(judge.n))
            vote = judge.bounds(best, few[0], order=False)
            gain = vote['gain']
            self.leads(few[0], vote, *(fresh.values(judge.held(t), basis, e.final_draws(judge.n)) for t in (best, few[0])))
            note.update(front=few[0].front, back=few[0].back, gain_percent=gain, votes=judge.n)
        note.update(asked=self.asked[self.stage]-asked, gear_fights=self.gear_fights-before)
        return (None, None, 'too_weak') if gain is None or gain < -most else (few[0], max(0., -gain), None)

    def hand_over(self, basis, best, v, judge):
        """Holders for v, which has one other member than best: everybody keeps the ticked items that the first place gives them, and a few
        votes decide who takes over those of the leaving member, whether the new one takes an item that nobody holds there, and who has
        the rifle. Much cheaper than dress()."""
        e = self.e
        fit = self.fitting if self.ticks else judge
        if not fit or not fit.tracked or v in self.wear or v in fit.holders:
            return 0
        (self.dress if self.ticks else lambda _, ts: judge.fit(ts))(basis, [best])        # was chosen before: only makes the list
        own = fit.holders[best]
        fit.look_up([v])
        new, had = set(v.ids)-set(best.ids), {n: set(e.carriers(own, n)) for n in fit.tracked if n != e.RIFLE}
        lists, shot = list(fit.lists[v]), e.carriers(own, e.RIFLE)
        if e.RIFLE in fit.tracked and set(shot) < set(v.ids) and not any(e.carriers(h, e.RIFLE) == shot for h in lists):
            # The engine moves the rifle only between members of the chain. The new one may hold it on a reserve seat: then it goes back too.
            lists += [h for h in e.rifle_lists(v, replace(basis, mode='manual'), fit.lists[v]) if e.carriers(h, e.RIFLE) == shot]
        lists = [h for h in lists if all(has == who or not who <= set(v.ids) or not who and has <= new
                                         for n, who in had.items() for has in [set(e.carriers(h, n))])] or lists
        before = fit.gear_fights
        fit.trial([(v, h) for h in lists] if len(lists) > 1 else ())
        best_list = max(lists, key=lambda h: fit.worth(v, h)) if len(lists) > 1 else lists[0]
        if self.ticks:
            self.gear_fights += fit.gear_fights-before
            self.wear[v] = e.hold(v, best_list)
        else:
            fit.holders[v] = best_list
            if best_list != fit.lists[v][0]:
                fit.fitted[v] = e.hold(v, best_list)
        return len(lists)

    def mantles(self, teams, basis):
        """Display only: who of each party should get the フォレストマント first. 36 more fights per party, Python."""
        from gear_runtime import assignments
        kinds, seeds, count = assignments(), range(1, 7), len(self.e.bsc.PATTERNS)
        teams = list(dict.fromkeys(t for t in teams if t))
        jobs = [(t, basis, ((k, n % 2, n),)) for t in teams for k in range(count) for n in seeds]
        rows = self.s.backend.run(jobs, self.tick, mantle_rows)
        note = self.card['audit']['mantle'] = []
        for t in teams:
            gain, total = Counter(), 0.
            for _ in range(count*len(seeds)):
                extra, boss = next(rows)[0]
                gain.update(extra)
                total += boss
                self.asked['mantle'] += 1
            who = [i for i in t.back if i in kinds and int(kinds[i]['armor']) == MANTLE and gain[i] > 0]
            self.mantle[t] = sorted(who, key=lambda i: -gain[i])        # stable: equal gains by back position
            note.append(dict(party=asdict(t), percent={str(i): round(100*gain[i]/total, 3) for i in self.mantle[t]}))

    def outside(self, best, basis, cache, fresh):
        """For the audit: the best party one change away that the placement rules forbid."""
        e, b = self.e, self.b
        free = self.formation(unrestricted=True)
        teams = [self.canon(v) for _, v in free.moves(free.role_order(best)) if not self.form.legal(v)]
        teams = self.opt['ranker'](best, basis, list(dict.fromkeys(teams)), self.form)
        step = max(1, len(teams)//b.free) if b.free else 0
        teams = teams[::step][:b.free] if step else []
        if not teams:
            return None
        pick = e.staged_groups(cache, {best: teams}, basis, (b.race[0], b.race[0]))[best][0]
        fresh.ensure([best, pick], basis, e.final_draws(b.assault_votes))
        vote = fresh.bounds(best, pick, basis, b.assault_votes, order=False)
        return dict(party=asdict(pick), broken=sorted(self.form.violations(pick)), loss_percent=-vote['gain'], votes=b.assault_votes)

    # -- result
    def party(self, team, loss=None):
        """Format v1. gear: what the simulator itself hands out for these fights, by item number, and the recommended
        armour, which is display only."""
        e = self.e
        from gear_runtime import assign
        import profiles
        numbers = item_numbers(e)
        basis, refs = e.Basis(team.crystal, self.req['mode'], self.req['length']), profiles.resolve(self.s.account)
        given = [assign(e.party(suited(team, basis)), e.fight_scenario(basis, end), refs, p) for p in e.bsc.PATTERNS for end in range(len(e.BOUNDS))]
        if any(set(g) != set(given[0]) for g in given):
            self.card['audit']['gear_varies'] = True        # by boss pattern: the card shows the first
        gear = defaultdict(list)
        for name, i in given[0]:
            if name not in numbers:         # the card would show "no weapon" for a fight that had one
                raise RuntimeError(f'item without a number: {name}')
            gear[str(i)].append(numbers[name])
        if importlib.util.find_spec('wear') is not None:        # the simulator knows who wears which armour: then its rule is the only one
            from wear import series as worn
            wear = {i: k for i, k in worn(e.party(team), refs).items() if k}
        else:
            wear = armour(self.form, team, shocking(team, refs), sheet_armour(e.DB.with_name('loadout.csv')))
        for i, series in wear.items():
            gear[str(i)].append(ARMOURS[series])
        return dict(front=list(team.front), back=list(team.back), assist=list(team.assist), wind=team.wind,
                    crystal_back=team.crystal, crystal_front='열풍' if team.wind else None, gear=dict(gear),
                    mantle_order=[i for i in self.mantle.get(team, []) if wear[i] == FOREST], loss_percent=None if loss is None else round(max(0., loss), 2))

    def assumed(self):
        """What the fights take for granted without a tick, as the simulator was told: affection points of everybody, mantles and armour."""
        s = self.e.fight_scenario(self.e.Basis(self.req['crystal'], self.req['mode'], self.req['length']), 0)
        return dict(bond=getattr(s, 'bond', 0), worn=bool(getattr(s, 'armour', False)))

    def finish(self, status, **values):
        self.enter('done')
        self.card['audit']['seconds'] = {k: round(v, 2) for k, v in self.seconds.items()}
        if getattr(self.s.backend, 'restarted', None):
            self.card['audit']['workers_restarted'] = self.s.backend.restarted
        card = dict(self.card, status=status, progress=None, **values)
        if status != 'done':
            card['best'] = None
        else:
            card['assumed'] = self.assumed()
        text = json.dumps(card, ensure_ascii=False, allow_nan=False)
        if status != 'error':
            RESULTS[sha([self.req, card['versions'], self.opt['name']])] = text
        if self.s.store is not None:
            self.s.store.flush()
        return json.loads(text)


NUMBERS, ARMOURS = {}, {}   # item name -> number; armour series -> number
FOREST, ELEMENTAL, DARK = 3004, 2004, 3005      # armour series of the back row
DARK_FRONT, QUILT = 1005, 1003
ONE_EACH = ELEMENTAL, DARK, DARK_FRONT          # what they do for the others counts once per party


def item_numbers(e):
    """{Japanese item name of the simulator: number of that item at its highest grade}. Fills ARMOURS too."""
    if not NUMBERS:
        text = next(p for p in e.INPUT_FILES if p.name == 'master_all.json').read_text(encoding='utf-8-sig')
        for table in ('m_weapons', 'm_armors', 'm_accessories'):    # the whole file would take a second
            start = text.index('[', text.index(f'"{table}"'))
            best = {}
            for row in sorted(json.JSONDecoder().raw_decode(text, start)[0], key=lambda row: (-row[5], row[0])):
                best.setdefault(row[2], row[0])
                if table == 'm_armors':
                    ARMOURS.setdefault(row[4], row[0])
            for name, number in best.items():
                NUMBERS.setdefault(name, number)
    return NUMBERS


@lru_cache(1)
def sheet_armour(path):
    """{member: (first, second) armour series} of the approved sheet."""
    with open(path, encoding='utf-8-sig', newline='') as f:
        plans = {int(r['character_id']): json.loads(r['gear_plan'] or '{}').get('armor') or {} for r in csv.DictReader(f)}
    return {i: (a.get('first'), a.get('second')) for i, a in plans.items()}


@lru_cache(1)
def def_down_fronts(path):
    """{member: ways} whose hits lower the DEF of an enemy: 'action' or 'chain', the skill in which that clip plays."""
    limit, out = csv.field_size_limit(1 << 30), defaultdict(set)
    try:
        with open(path, encoding='utf-8-sig', newline='') as f:
            for r in csv.DictReader(f):
                if r['clip_class'] == 'HitBuffSkillClip' and r['context_mask'] == 'candidate' and r['muted'] == '0' and DEF_DOWN in json.loads(r['buff_type'] or '{}').values():
                    skill = json.loads(r['track_path'])[0].split(' ')[0]
                    for name, way in ('ActionSkillParameter', 'action'), ('ChainSkillParameter', 'chain'):
                        if skill.endswith(':'+name):
                            out[int(r['character_id'])].add(way)
    finally:
        csv.field_size_limit(limit)
    return dict(out)


ROUNDS = 3         # most parties whose neighbours are looked at before the final


def shocking(team, refs):
    """The shock argument of armour(): back members with shock, front members who also spend it in the chain."""
    from skill_plan import spends
    return {i for i in (*team.front, *team.back) if refs[i].crest == 3 and (i in team.back or spends(refs[i]) > 0)}


def armour(form, team, shock, sheet):
    """{member: armour series}, display only (EQUIPMENT_CRITERIA_KO.md E12, E15). No fight and no score sees it.
    Assists stay empty: the dress comes from the simulator. Two members are not in the sheet, their role decides.
    What counts once per party goes to one member (user, 12/24): the dark armour to a front member who spends shock in the chain of the
    front crystal, the others take the next armour of the sheet. A helper without a cloak of the party takes the forest cloak."""
    out = {i: sheet[i][0] for i in team.front if sheet.get(i, (None,))[0]}
    dark = [i for i in team.front if out.get(i) == DARK_FRONT]
    for i in set(dark)-{*[i for i in dark if team.wind and i in shock][:1]}:
        out[i] = sheet[i][1] or QUILT
    first = {i: sheet.get(i, (None,))[0] or (FOREST if i in form.dealer else ELEMENTAL) for i in team.back}
    out.update(first)
    helpers = [i for i in team.back if first[i] == ELEMENTAL]
    if helpers:
        # One of them takes the elemental cloak, a healer before others. The next one with shock in the core the dark one.
        keeper = min(helpers, key=lambda i: (i not in form.healers, i not in form.subs, team.back.index(i)))
        other = [i for i in helpers if i != keeper and i in team.back[:4] and i in shock]
        if other:
            out[other[0]] = DARK
        out.update((i, FOREST) for i in helpers if i not in (keeper, *other[:1]))
    else:
        out[max(team.back, key=form.backs.index)] = ELEMENTAL       # the last of the guide order
    return out


# ---------------------------------------------------------------- entry
RESULTS = {}                # full key -> finished card
_TURN = threading.Lock()    # the engine keeps the current account in module globals: one search at a time
_session = None


def carriers_print():
    """The rule and the table of the default holders. A bundle without one of them must not start."""
    return hashlib.sha256((HERE/'carriers.py').read_bytes()+Path(CARRIERS).read_bytes()).hexdigest()[:16]


def session(req, *, root, backend, workers, store, native, runner, prepared, rules=RULES):
    global _session
    levels = None if req['breakthrough_mode'] == 'default' else {int(i): n for i, n in req['breakthroughs'].items()}
    key = str(root), None if levels is None else tuple(sorted(levels.items())), tuple(req['tracked_gear']), backend, workers, str(store), str(native), runner, sha(rules), req['bond']
    if (_session is None or _session.key != key or _session.store is not None and _session.store.failed
            or getattr(_session.backend, 'restarted', None) or not _session.backend.works()):
        close()
        _session = Session(key, root, levels, req['tracked_gear'], backend, workers, store, native, runner, prepared, rules, req['bond'])
    return _session


def close():
    """End the workers. The next request starts new ones."""
    global _session
    old, _session = _session, None
    if old is not None:
        old.close()


def recommend(request, on_progress=None, *, root=ROOT, ledger=None, backend='python', profile=None, workers=None,
              store=None, native=None, prepared='out/t4/prepared_b11.pickle', ranker=plain_order, rules=None, runner=None):
    """Card of format v1 (RESULT_SCHEMA_KO.md). Relative paths count from this folder.

    root      folder with research/detect/engine.py and everything it reads
    ledger    folder of one published T1 ledger, or of the two sets none/ and all/ (see books), or None
    backend   'python' or 'rust'. Rust falls back to Python and says so in audit.backend_refused
    profile   'python' / 'rust' budget, a Budget, or None = the one of the backend
    workers   processes or threads, None = logical cores - 2, at most 8
    store     folder for the fights of this PC, so that a killed search goes on. None = memory only
    native    folder with native.py, None = root/research/rust_sim
    prepared  file that saves about 15 s per process at the start. Made on first use, or shipped. None = without
    ranker    (leader, basis, parties, formation) -> the parties in the order in which to try them
    rules     keyword arguments for the engine's Formation, for example how many chargers the assist row must hold.
              None = RULES
    An exception of on_progress cancels: the search stops and the exception leaves recommend."""
    root = (HERE/root).resolve()
    req = clean(request, sum(codes(root), ()))
    if backend not in ('python', 'rust'):
        raise ValueError('backend')
    name = profile or backend
    rules = {**RULES, **(rules or {})}
    options = dict(ranker=ranker, rules=rules, ledger=None if ledger is None else (HERE/ledger).resolve(),
                   name=name if isinstance(name, str) else 'given',
                   session=dict(root=root, backend=backend, workers=workers or min(8, max(1, (os.cpu_count() or 4)-2)),
                                store=None if store is None else (HERE/store).resolve(),
                                native=(HERE/native).resolve() if native else root/'research/rust_sim',
                                runner=runner, rules=rules,
                                prepared=(HERE/prepared).resolve() if prepared else None))
    job = Job(req, name if isinstance(name, Budget) else BUDGETS[name], options)
    thread = threading.Thread(target=job.run, args=(_TURN,), daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            if on_progress:
                on_progress(job.message())
            thread.join(TICK)
    except BaseException:
        job.stop.set()
        thread.join(1.5)        # normally well below: known fights stay in the session
        raise
    if job.error is not None:
        if not isinstance(job.error, Stopped) and not isinstance(job.error, ValueError):
            close()             # a broken pool must not poison the next request
        raise job.error
    return job.result
