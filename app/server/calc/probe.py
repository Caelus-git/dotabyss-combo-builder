"""Runs inside a real engine worker. Reports what a fight really receives: seed, pattern, bound, scenario,
assumptions, options, account, equipment and the modules in use. The ledger context is built from this,
not from what the engine says about itself."""
import hashlib
import json
import site
import sys
import time
from contextlib import contextmanager
from dataclasses import MISSING, fields, is_dataclass
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Draws asked from the engine: every pattern, both bounds, votes that tell the seed rules apart.
BOSS_DRAWS = ((0, 0, 0), (1, 1, 0), (2, 0, 1), (3, 0, 0), (4, 1, 0), (5, 1, 2))
GENERIC_SEEDS = (0, 1)
WIND = '열풍'      # the only front crystal the engine uses, stored as team.wind
_opened = None


@contextmanager
def watching(calls):
    """Every Python fight, OFF or ON, is created through Clock.__new__(cls, party, scenario, seed, ...)."""
    from party_sim import Clock
    slot = Clock.__dict__['__new__']
    make = Clock.__new__

    def new(cls, p=None, s=None, *args, **kw):
        if p is not None:
            calls.append((cls, p, s, args, dict(kw)))
        return make(cls, p, s, *args, **kw)

    Clock.__new__ = staticmethod(new)
    try:
        yield
    finally:
        Clock.__new__ = slot


# ---------------------------------------------------------------- canonical form of the inputs
def plain(v):
    """JSON value with one spelling per input. Dataclasses keep only what differs from their defaults."""
    if v is None or type(v) in (bool, int, str):
        return v
    if type(v) is float:
        return v if v - v == 0 else repr(v)
    if isinstance(v, Decimal):
        return repr(v)
    if isinstance(v, (tuple, list)):
        return [plain(x) for x in v]
    if isinstance(v, (set, frozenset)):
        return sorted((plain(x) for x in v), key=lambda x: json.dumps(x, sort_keys=True))
    if hasattr(v, 'items'):
        return [[plain(k), plain(x)] for k, x in sorted(v.items(), key=lambda kx: repr(kx[0]))]
    if is_dataclass(v):
        return changed(v)
    text = repr(v)
    if ' at 0x' in text:
        raise RuntimeError(f'fight input without a stable spelling: {text}')
    return f'{type(v).__name__} {text}'


def changed(obj, stated=()):
    """{field: value} of the dataclass fields that say something new.
    stated: what the card says about a field. Such a field is left out only when it agrees with the card. A
    default value that contradicts the card is written down, or two different fights would share one place.
    Every other field is left out when it has its default."""
    out = {}
    for f in fields(obj):
        v = getattr(obj, f.name)
        if f.name in stated:
            usual = stated[f.name]
        elif f.default is not MISSING:
            usual = f.default
        elif f.default_factory is not MISSING:
            usual = f.default_factory()
        else:
            usual = MISSING
        if usual is MISSING or type(v) is not type(usual) or v != usual:
            out[f.name] = plain(v)
    return out


def card_says(basis, **names):
    """{fight field: value on the card}. A field the basis does not have is not stated by the card."""
    return {field: getattr(basis, name) for field, name in names.items() if hasattr(basis, name)}


def describe(call, basis, simulator):
    """-> (seed, pattern or None, bound, setup). setup holds everything else that reaches the fight."""
    cls, _, s, args, kw = call
    seed = args[0] if args else kw.pop('seed', 0)
    extra = list(args[1:])
    pattern = kw.pop('pattern', None)
    if pattern is None and extra and isinstance(extra[0], str):
        pattern = extra.pop(0)
    scenario = changed(s, card_says(basis, seconds='length', defense='defense', mode='operation'))
    scenario.pop('profile_ref', None)       # the group carries a profile digest of its ten members
    if pattern is not None:
        scenario.pop('adds_move', None)     # the cell carries it
    base = next(c for c in cls.__mro__ if from_simulator(c, simulator))
    setup = dict(fight=base.__name__, scenario=scenario)
    if base is not cls:
        setup['subclass'] = cls.__name__
    given = [*extra, *kw.values()]
    combat = sys.modules.get('combat')
    if combat and not any(isinstance(v, combat.Options) for v in given):
        given.append(combat.Options())      # what the fight uses when nobody passes any
    for v in given:
        name = type(v).__name__
        if not is_dataclass(v) or name in setup:
            raise RuntimeError(f'{cls.__name__}: unexpected argument {v!r}')
        setup[name] = changed(v, card_says(basis, area_count='area'))
    # An omitted argument and an explicit default one are the same fight.
    return seed, pattern, s.adds_move, {k: v for k, v in setup.items() if v != {}}


def from_simulator(cls, simulator):
    file = getattr(sys.modules.get(cls.__module__), '__file__', None)
    return bool(file) and Path(simulator).resolve() in Path(file).resolve().parents


def equipment(engine, team, p, on):
    """-> (what the ledger key says, True when it holds for this team only)."""
    gear, kit = sorted(p.owned_uniques), getattr(engine, '_gear', None)
    if p.holders is not None:
        return dict(owned=gear, holders=plain(p.holders)), True
    if kit is not None and gear == sorted(kit):
        return gear, False
    if on:
        if gear == sorted(engine.party(team).owned_uniques):       # the usual kit and the unique items the user owns
            tracked = getattr(engine._run, 'gear', None)
            return 'default' if tracked is None else dict(tracked=list(tracked)), False
    elif kit is None and gear == sorted(engine.party(team).owned_uniques):
        return 'default', False
    return dict(owned=gear), True


def party(team, p):
    """What the party holds beyond the team: nothing for a normal one."""
    if (p.front, p.back, p.assist, p.back_crystal, bool(p.front_fc)) != (
            team.front, team.back, team.assist, team.crystal, bool(team.wind)):
        raise RuntimeError(f'the fight got another party than the job asked for: {p} for {team}')
    if p.front_crystal != (WIND if team.wind else None):
        raise RuntimeError(f'front crystal {p.front_crystal!r} for a team with wind={team.wind}')
    normal = dict(back_fc=team.back[:4], assist_fc=(), healer=False)
    return {k: plain(getattr(p, k)) for k, v in normal.items() if getattr(p, k) != v}


def account(ref):
    """{member: [breakthrough, skill level, ability levels, digest of the whole profile]} of an ON account."""
    from profiles import resolve
    out = {}
    for i, p in resolve(ref).items():
        # Not p.digest: it moves with every file in party_sim, tests included. Files are in the fingerprint.
        body = [(f.name, getattr(p, f.name)) for f in fields(p) if f.name != 'digest']
        out[str(i)] = [p.stage, p.skill, [[a.slot, a.tier, a.level] for a in p.slots],
                       hashlib.sha256(repr(body).encode('utf-8')).hexdigest()]
    return out


# ---------------------------------------------------------------- files in use
def ours(path):
    """Not part of the Python installation (the user's own site-packages included) and not this package."""
    roots = {Path(p).resolve() for p in (sys.prefix, sys.base_prefix, sys.exec_prefix, site.getusersitepackages())} | {HERE}
    return not roots.intersection(path.parents)


def loaded(pause=0.):
    """(process id, module files outside the Python installation). The pause spreads calls over all workers."""
    import os
    time.sleep(pause)
    files = {Path(m.__file__).resolve() for m in list(sys.modules.values()) if getattr(m, '__file__', None)}
    return os.getpid(), sorted(str(p) for p in files if p.is_file() and ours(p))


def record_opens():
    """--check only: remember every data file this process opens from now on."""
    global _opened
    _opened = set()
    mark = _opened.add

    def hook(event, args):
        if event == 'open' and isinstance(args[0], str) and not args[0].endswith(('.py', '.pyc')):
            mark(args[0])
    sys.addaudithook(hook)


def opened():
    paths = {Path(p).resolve() for p in list(_opened or ())}
    return sorted(str(p) for p in paths if p.is_file() and ours(p))


# ---------------------------------------------------------------- the probe
def same_for_all(name, values):
    if any(v != values[0] for v in values):
        raise RuntimeError(f'fights of one job disagree on {name}: {values}')
    return values[0]


def questions(kind, job):
    """-> ([(pattern, end, vote)], [jobs that fight them in this order]). The first draw of the job itself is
    always among them, so the rows of this job can be compared with the probe before they are stored."""
    team, basis, *rest = job
    if kind == 'generic':
        n = len(GENERIC_SEEDS)
        asked, asks = list(GENERIC_SEEDS), [(team, basis, 0, n)]
        if rest and rest[0] >= n:
            asked.append(rest[0])
            asks.append((team, basis, rest[0], rest[0]+1))
        return [(None, None, s) for s in asked], asks
    asked = list(BOSS_DRAWS)
    if rest and tuple(rest[0][0]) not in asked:
        asked.append(tuple(rest[0][0]))
    return asked, [(team, basis, tuple(asked))]


def run(kind, job, simulator):
    """Fight a few draws of one team and report their inputs.

    Hook for a simulator that is not Python (rust_sim): the engine sets
      BACKEND.name                  text for the ledger key
      BACKEND.files                 paths of the DLL and anything else its results depend on
      BACKEND.reference(kind, job)  the same rows as sample / boss_rows, fought by the Python simulator
    The inputs are then read from the reference fights, and both sides must give equal damage."""
    engine = sys.modules['engine']
    asked, asks = questions(kind, job)
    work = engine.sample if kind == 'generic' else engine.boss_rows
    backend = getattr(engine, 'BACKEND', None)
    team, basis = job[0], job[1]
    calls = []
    with watching(calls):
        rows = [row for ask in asks for row in (work(ask) if backend is None else backend.reference(kind, ask))]
    if len(calls) != len(asked) or len(rows) != len(asked):
        raise RuntimeError(f'{kind}: {len(asked)} fights asked, {len(calls)} seen, {len(rows)} returned. '
                           'A simulator that is not Python must be declared as engine.BACKEND.')
    damage = [row[0] for row in rows]
    if backend is not None:
        other = [row[0] for ask in asks for row in work(ask)]
        if [(type(v), v) for v in other] != [(type(v), v) for v in damage]:
            raise RuntimeError(f'{backend.name} and Python disagree: {other} != {damage}')
    seeds, patterns, bounds, setups = zip(*(describe(c, basis, simulator) for c in calls))
    parties, scenarios = [c[1] for c in calls], [c[2] for c in calls]
    p = same_for_all('party', parties)
    on = same_for_all('effect mode', [bool(getattr(s, 'db_effects', False)) for s in scenarios])
    ref = same_for_all('account', [getattr(s, 'profile_ref', None) for s in scenarios])
    setup = same_for_all('setup', setups)
    sim_version = None
    if on:
        from profiles import version
        sim_version = version()
    gear, single = equipment(engine, team, p, on)
    odd = party(team, p)
    return dict(asked=asked, seeds=list(seeds), patterns=list(patterns), bounds=list(bounds),
                effects='on' if on else 'off', setup=setup, switches=setup.get('scenario', {}),
                equipment=gear, party=odd, single_team=single or bool(odd),
                backend='python' if backend is None else backend.name,
                backend_files=[] if backend is None else [str(Path(f).resolve()) for f in backend.files],
                profiles=None if ref is None else account(ref), mode=None if ref is None else ref.mode,
                sim_version=sim_version, files=loaded()[1], damage=damage, python=sys.version.split()[0])
