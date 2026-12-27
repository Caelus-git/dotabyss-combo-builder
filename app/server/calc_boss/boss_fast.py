"""Fast recommendation of the boss tab (T4). recommend(request, on_progress) -> card, see party_sim/boss_tab/BOSS_RESULT.md chapter 4.

The rules of a party, its neighbours and the card format are those of fast.py, whose Job is the base class here. New are the fights
(one boss, one seed = one fight, won or not), the race, the strength of our side and the choice of holders and swaps.

  prepare  load engine, boss simulator and account, start the workers
  screen   starting parties: the engine's own, names of the main ledger, prescriptions of the boss, the prepared list. First strength
  climb    quick climbs from good parties that bring members whom the starts before them did not have. Then the strength is settled
  settle   careful climbs from the best party of either number of front members
  heal     climbs without the main healer of the best party
  gear     holders of the ticked items for the best parties and for the neighbours of the first one, order of the back
  final    fresh seeds FINAL.. : boss_score.order, a look one strength lower
  after    swap parties, fresh seeds too. One that beats the first place joins and the end is done again

The search has one number per party: mean over its fights of the seconds, 360 + LOST * (2 - progress) for a fight that is not won. Less is
better. It is one formula from the weakest to the strongest party, so nothing can change its mind inside a climb. The fights of a card have different
strengths of our side (request: strengths, per mille, [lowest, highest]), one for a seed; the plain mean over them is as good as one of times relative to the
best party of a strength (out/t4/boss/score_mix.py).
A process holds one simulator only: this module must not share one with the main cards."""
import copy
import hashlib
import importlib.util
import json
import os
import random
import sys
import threading
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from itertools import combinations, islice, product, zip_longest
from math import ceil, sqrt
from pathlib import Path
from time import monotonic

import carriers
try:
    import fast21 as fast
except ImportError:         # a bundle has it as fast.py
    import fast

HERE = Path(__file__).resolve().parent
FOLDER = 'boss10'            # the simulator: everything below goes by this name
ENGINE = 'b11'              # the engine folder regen_run_<ENGINE> of the main tab: the program has one engine for both tabs, so the searches here run on it too
ROOT, NATIVE, PREPARED = f'out/t4/boss/root_{FOLDER}_{ENGINE}', f'../rust_sim_{FOLDER}', f'out/t4/prepared_{FOLDER}_{ENGINE}.pickle'      # relative to this folder. A copy of that engine folder with its simulator a second time as party_sim_<FOLDER>, as in a bundle
if (HERE/'root/research/party_sim/boss_tab.py').is_file():     # a bundle carries its own
    ROOT, NATIVE = 'root', 'root/research/rust_sim'
SCHEMA = 1
BONDS = fast.BONDS          # what a request can name, the same as in the main tab. The app reads this
BOSSES = '빙하', '기아', '천사', '연옥', '혜성'
FLYERS = frozenset({1300008, 1300035, 1300055, 1300061, 1200019})     # Inferno does not hit them (user, 2026-12-25). The list of the simulator, spatial.FLYERS
LOST = 60                   # seconds between a fight lost at the first line and one lost just before the end, twice that much
NOISE = 1.96
FINAL, HOLDER, LOWER_SEEDS = 1000, 2000, 100     # first seeds of the final and of the holder choice. The searches use seeds from 0
HOLDER_LOUD = 3000          # the holder choice of a card whose final has more than HOLDER-FINAL fights
SIFT, SIFTED = 4000, 300    # first seed and fights of the sift before the final. A good party loses one fight in a hundred, which the search with its 96 seeds rarely sees: its best ones are the lucky ones
LAST = 10000                # first seed of the second round of the final
# How much more a card needs whose fights differ much. The noise of a card = standard deviation of the difference of two leaders on one seed, against their mean, on fresh seeds: 96
# seeds of the search do not see it where one fight in fifty is lost. 10 to 28 % for the bosses other than 혜성, 50 to 105 % there (out/t4/boss/unrest.py). Up to LOUD nothing changes.
LOUD = .30
HEARD = 6                   # leaders of the quick climbs that are compared for it, on the first SIFTED seeds of the sift
CERTAIN = .007              # standard error of the difference between the last parties that is wanted, against their mean
LONGEST = 10000             # most seeds of the last round for it
LAST_STEPS = 2000, 4500, LONGEST        # after each of them those clearly behind leave
EQUAL = .015                # parties of the final this close in the number of the search are equal: the rules of boss_score decide among them alone
STEPS = 1000, 1250, 1500                         # boss_score.LADDER in per mille
SPAN = 1000, 1280           # per mille: the strengths of the main characters that a card is for when the request names no level. Every seed has its own, spread evenly
# Level of the main characters -> attack, defence and HP as a multiple of those at level 100, mean of the three over front and back (out/t4/boss/levels.py: basic value x (1 + 0.1 x level), the
# bonus from the assists grows with it, weapons do not; the back's attack alone is 1.259 at 135, HP 1.318). m_level_synchros ends at 160. 40 to 80 by the same way (levels_low_orch.py).
LEVELS = {40: 515, 50: 596, 60: 677, 70: 758, 80: 838, 90: 919, 95: 960, 100: 1000, 105: 1040, 110: 1081, 115: 1121, 120: 1162, 125: 1202, 130: 1242, 135: 1283, 140: 1323, 145: 1364, 150: 1404, 155: 1444, 160: 1485}
ENDS = 100                  # fights of the first place at either end of the range
ABOUT = 30                  # per mille: a card for one level is fought from so much below its strength to so much above
BOSS_LEVELS = {'빙하': (66, 105, 120, 125, 145, 155, 180, 195), '기아': (71, 110, 120, 130, 145, 160, 180, 195), '천사': (76, 115, 120, 135, 145, 165, 185, 195), '연옥': (96, 100, 120, 140, 145, 170, 185, 195), '혜성': (106, 150, 175, 190, 195)}
HIGH = 165                  # from this level on the bosses resist other elements more (m_enemies): lists of their own, <boss>-<mode>-<crystal>-high.json, read before the usual ones
NOBODY = False              # True: a fight counts as won only when nobody fell. The user wants False (2026-12-24)
SMALL = dict(time=3, win=.025, progress=.025)                   # a difference below this is shown as `same` even when it is no chance. The order does not know it
FALLS = .3                  # share of the fights from which a member is named as one who falls
MEMORY = 400_000            # fights kept between requests
HINTS = 40                  # most hints that are read
SHELF, REFILLED = 400, 400  # most parties of the prepared list that the account can form, and of those that lack up to TORN members
TORN = 4                    # a list of a full roster has hardly a party that a smaller account can form, so many may be refilled
SHELF_CLIMBS = 4            # more quick climbs when there is a list
TURNS = 3                   # quick climbs of each extra step, and parties of each whose holders are chosen for the final
NEAR = 1.3                  # a quick climb starts from a party whose mean is below so many times that of the best start
MILTIU = 1300024
CHARM = 5                   # abnormalConditionType
LEAST = 4                   # fewest seeds in one job of a small round: a worker that sees the party for the first time prepares it for about as long as one to three fights take
STAGES = 'screen', 'climb', 'settle', 'heal', 'gear', 'final', 'after', 'mantle'


@dataclass(frozen=True)
class Budget:
    starts: int         # starting parties
    keep: int           # of them, those with the second number of seeds
    climbs: int         # quick climbs
    wild: int           # eight times so many parties around a few random members are screened too
    explore: int        # fights after which a quick climb stops
    waves: tuple        # then (how many of the climbs go on, fights of each), ...
    mixes: int          # parties put together from the ends of a wave before the next one
    careful: int        # fights of the careful climbs together
    ladder: tuple       # race: (seeds, how many stay), ...
    rough: tuple        # the same for the quick climbs
    sweep: tuple        # the same for the careful climbs, which look at all changes at once
    shield: tuple       # the same for all front rows with all healers, () = not at all
    dare: float         # a change is taken when it is ahead by this many standard errors at the last number of seeds
    chunk: int
    pairs: int
    ends: int           # careful climbs go on until so many parties, two members apart, are ends
    rounds: int         # how often the first place of the final is looked at again when it was no end
    leader: int         # most seeds of a leader when the back order is chosen
    dress: tuple        # holder lists: (seeds, how many stay)
    near: int           # best measured parties whose holders are tried
    sides: int          # and neighbours of the first place
    sure: int           # of them all, parties measured again with their holders
    final: int
    votes: int
    calm: int           # the same for a boss whose fights differ little
    last: tuple         # (parties, votes, votes one step lower) of the second round of the final
    again: int          # fights of the climb from a swap party that beat the first place
    plan: dict
    loud: bool = False  # more of everything where the noise is large
    sift: int = 0       # best parties of the search that fight on fresh seeds for the places in the final
    turn: int = 0       # fights of the climbs with the other number of front members than the best party has, in percent of those of all climbs before: 0 = no such climbs
    deep: tuple = ()    # (best parties of a search above the real strength that are fought one step lower, most fights of each of the two climbs there), () = no such climbs
    heal: int = 0       # like turn, without the main healer of the best party. Neither step counts the other


RUST = Budget(starts=200, keep=40, climbs=10, wild=3, explore=5000, waves=((5, 6000),), mixes=200, careful=90000, ladder=((8, 14), (24, 5), (96, 5)), rough=((4, 14), (12, 6), (36, 3), (96, 2)),
              sweep=((8, 50), (24, 16), (96, 6), (192, 3)), shield=((8, 80), (24, 24), (96, 8), (192, 3)), dare=.5, chunk=40, pairs=120, ends=3, rounds=3, leader=384, dress=((8, 4), (24, 2), (96, 1)), near=12, sides=40, sure=20, final=5, votes=400, calm=400, last=(4, 800, 300), again=8000,
              plan=dict(screen=1500, climb=110000, settle=60000, gear=25000, final=2500, after=10000, mantle=30),
              sift=24, loud=True, turn=40, deep=(60, 16000), heal=40)
PYTHON = Budget(starts=16, keep=6, climbs=2, wild=0, explore=300, waves=(), mixes=0, careful=500, ladder=((4, 4), (12, 2)), rough=((4, 4), (12, 2)), sweep=((4, 4), (12, 2)), shield=(), dare=.5, chunk=12,
                pairs=12, ends=1, rounds=0, leader=48, dress=((2, 2), (6, 1)), near=2, sides=0, sure=2, final=2, votes=24, calm=24, last=(0, 0, 0), again=100,
                plan=dict(screen=150, climb=600, settle=500, gear=150, final=80, after=900, mantle=10))
BUDGETS = dict(python=PYTHON, rust=RUST)
# 빙하: twice the climbs. Of five seen cards two lost 4 to 5 % to a search with twice the budget, no card of the other bosses more than 2.2 % (out/t4/boss/ice.log, x2_duty.log)
TWICE = replace(RUST, climbs=16, wild=5, explore=10000, waves=((10, 6000),), careful=180000, sweep=((8, 60), (24, 24), (96, 10), (384, 4)), ends=7, near=20, sides=60, again=16000, turn=40,
                plan={**RUST.plan, 'climb': 1.7*RUST.plan['climb'], 'settle': 3*RUST.plan['settle']})      # as measured, for the progress only
WIDE = '빙하',
CALM = '천사',


def louder(b, noise, seconds):
    """The budget b for a card of this noise whose best parties take so many seconds. The number of fights at the end of every race grows with the noise,
    the budgets of the climbs with it as far as the time allows: long fights take longer to compute."""
    r = min(3., noise/LOUD)                                     # standard errors stay about those of a calm card
    m = max(1., min(r, 1+180/seconds))
    few = lambda ladder: tuple((min(FINAL, round(n*(min(r, 1.5) if n < 24 else r))), stay) for n, stay in ladder)      # the search stays below the seeds of the final
    return replace(b, waves=tuple((round(stay*min(m, 2)), round(fights*m)) for stay, fights in b.waves), careful=round(b.careful*m), again=round(b.again*m), ends=round(b.ends*m), leader=min(FINAL, round(b.leader*r)),
                   ladder=few(b.ladder), rough=few(b.rough), sweep=few(b.sweep), shield=few(b.shield), dress=few(b.dress), votes=round(b.votes*r), calm=round(b.calm*r),
                   plan={**b.plan, **{k: b.plan[k]*m for k in ('climb', 'settle')}, **{k: b.plan[k]*r for k in ('gear', 'final')}})


@dataclass(frozen=True)
class Ground:
    """What a fight depends on besides party and seed. mode is that of the card: the manual hand differs by boss (boss_tab.boss_card), and that of
    혜성 runs on Scenario.mode 'idle'. So nothing may be told apart by Scenario.mode, everything by this mode."""
    boss: str
    crystal: str
    mode: str
    strength: int       # step of the ladder, on top of the range
    span: tuple = SPAN
    level: int = 0      # of the boss, 0 = the first one of BOSS_LEVELS
    bond: int = fast.BONDS[0]

    def at(self, seed):
        """The strength of the fight with this seed, the same for all parties. The bits of the seed in reverse order: the seeds of every step of a race (4, 8, 12 ...) lie
        evenly over the range. A loss at one certain strength may be chance (damage beyond the last bit of a line is lost), and an account may be stronger than we know."""
        low, high = self.span
        return self.strength*(low+(high-low)*(2*int(f'{seed % 1024:010b}'[::-1], 2)+1)//2048)//1000


# ---------------------------------------------------------------- fights
def scenario(ground):
    import boss_tab
    e = sys.modules['engine']
    return replace(boss_tab.boss_card(ground.crystal, ground.mode, strength=ground.strength, boss=ground.boss, boss_level=ground.level or BOSS_LEVELS[ground.boss][0], bond=ground.bond, **(dict(armour=WORN) if _dresses() else {})), profile_ref=e.adapter().ref)


@lru_cache(1024)
def _scenario(ground, ref):
    return scenario(ground)


WORN = True                 # mantles and armour have their effect in the fights. The simulator puts them on (wear.py), one without that module fights without them


def armour(form, team, shock, sheet):
    """Only for a simulator without wear.py. {member: armour series}, the rule of fast21.armour: that of the sheet, and what counts once per party goes to one member. The elemental cloak to one of
    the back, a healer before others, the dark one to the next helper with shock in the core, the dark armour to a front member who spends shock in the chain."""
    dark, quilt = 1005, 1003
    out = {i: sheet[i][0] for i in team.front if sheet.get(i, (None,))[0]}
    wants = [i for i in team.front if out.get(i) == dark]
    for i in set(wants)-{*[i for i in wants if team.wind and i in shock][:1]}:
        out[i] = sheet[i][1] or quilt
    first = {i: sheet.get(i, (None,))[0] or (fast.FOREST if i in form.dealer else fast.ELEMENTAL) for i in team.back}
    out.update(first)
    helpers = [i for i in team.back if first[i] == fast.ELEMENTAL]
    if helpers:
        keeper = min(helpers, key=lambda i: (i not in form.healers, i not in form.subs, team.back.index(i)))
        other = [i for i in helpers if i != keeper and i in team.back[:4] and i in shock][:1]
        out.update((i, fast.DARK if i in other else fast.FOREST) for i in helpers if i != keeper)
    else:
        out[max(team.back, key=form.backs.index)] = fast.ELEMENTAL
    return out


@lru_cache(8)
def _roles(crystal, ref):
    e = sys.modules['engine']
    return e.Formation(set(e.inventory()[1]) & {r[0] for r in e._run.account.entries}, e.metadata(), crystal, duty=1)


@lru_cache(200_000)
def _outfit(team, ground, ref):
    import profiles
    from gear_runtime import assign, items
    from skill_plan import spends
    e = sys.modules['engine']
    refs, p, s = profiles.resolve(e._run.account), suited(team, ground), _scenario(ground, ref)
    gear = tuple(assign(p, s, refs, ground.boss))
    if _dresses():
        from wear import NAME, series
        worn = {i: k for i, k in series(p, refs).items() if k}
        named = {(NAME.get(k), i) for i, k in worn.items()}
        return tuple(x for x in gear if x not in named), worn, tuple(x for x in gear if x in named)
    shock = {i for i in (*team.front, *team.back) if refs[i].crest == 3 and (i in team.back or spends(refs[i]) > 0)}
    return gear, armour(_roles(team.crystal, ref), team, shock, fast.sheet_armour(e.DB.with_name('loadout.csv'))), ()


@lru_cache(1)
def _dresses():
    """The simulator knows who wears which armour (wear.py, from party_sim_s7 on). Then its rule is the only one."""
    return importlib.util.find_spec('wear') is not None


def outfit(team, ground):
    """(weapons and items, {member: armour series}, the armour that has its effect in the fight) of a party, asked from the simulator itself. The card shows it."""
    return _outfit(team, replace(ground, strength=STEPS[0], span=(1000, 1000)), id(sys.modules['engine'].adapter()))


CARRIERS = str(HERE/'carriers_boss.json')      # who gains most by which ticked weapon, measured on this simulator


@lru_cache(200_000)
def _suited(team, boss, mode, ref):
    import profiles
    e = sys.modules['engine']
    p = e.adapter().party(team)
    way = f'{team.crystal}|{mode}'
    new = carriers.carried(p, {i: x for i, x in profiles.resolve(e._run.account).items() if i in p.ids}, boss, (f'{boss}|{way}', way), CARRIERS)
    return e.adapter().party(e.hold(team, new)) if new else p


def suited(team, ground):
    """The party as it fights: with the holders it names, else those of the simulator and the ticked weapons that it leaves over with the one who gains most."""
    return _suited(team, ground.boss, ground.mode, id(sys.modules['engine'].adapter()))


def holder_lists(job):
    """The holder lists worth comparing. The first is the one that the party fights with when it names none."""
    team, ground, basis = job
    e = sys.modules['engine']
    p, some = suited(team, ground), e.holder_options((team, basis))
    return some if p.holders is None else tuple(dict.fromkeys([tuple(map(tuple, p.holders)), *some]))


def python_fight(team, ground, seed):
    import boss_scenario
    e = sys.modules['engine']
    return boss_scenario.BossFight(suited(team, ground), _scenario(replace(ground, strength=ground.at(seed)), id(e.adapter())), seed, ground.boss).finish()


def row(tab):
    """What the search keeps of a fight: (won, broken, progress, who fell)."""
    return tab['won'], tab['broken'], tab['progress'], tuple(dict.fromkeys(x[0] for x in tab['fallen']))


def way(fight, nobody=False):
    """How far a fight came: 0 nothing done, .5 the assault broken, 1 won. For boss_score.difference."""
    return 1. if fight['won'] is not None else min(2., max(0., fight['progress']))/2


def gap(rules, best, other):
    """boss_score.gap, but a first place that loses more than half of its fights is not `the same` as a party that comes less far: kind 'progress', difference of way()."""
    x = rules.gap(best, other, nobody=NOBODY)
    if x['kind'] == 'win' and rules.summary(best, NOBODY)['wins'] < rules.WANTED*len(best) and (not x['sure'] or abs(x['value']) < SMALL['win']):
        m, noise = rules.difference(other, best, way)
        if abs(m) > noise and (not x['sure'] or m*x['value'] > 0):
            return dict(kind='progress', value=m, noise=noise, sure=True)
    return x


def placed(rules, rows, worth, lower=None):
    """Names, best first, as the user wants them (12/23): who is sure to win, the faster one first, then the others by win share. rows: name -> fights as boss_score wants them, worth: name ->
    the number of the search. Shares that differ by no more than chance count as the same: then the smaller number, and with fights one step lower boss_score.order among those within EQUAL of it."""
    share = {t: sum(rules.won(f, NOBODY) for f in fights)/len(fights) for t, fights in rows.items()}
    sure, left, out = [t for t in rows if share[t] >= rules.SURE], [t for t in rows if share[t] < rules.SURE], []
    def leaders(some):
        low = min(worth[t] for t in some)
        near = [t for t in some if worth[t] <= (1+EQUAL)*low]
        return rules.order({t: rows[t] for t in near}, {t: lower[t] for t in near}, nobody=NOBODY) if lower else [min(some, key=worth.get)]
    if sure:
        out = leaders(sure)
        out += sorted((t for t in sure if t not in out), key=worth.get)
    while left:
        top = max(left, key=lambda t: (share[t], -worth[t]))
        out += leaders([t for t in left if t == top or rules.same(rows[top], rows[t], rules.won, NOBODY)])
        left = [t for t in left if t not in out]
    return out


def length(tab):
    return next((tab[k] for k in ('won', 'failed', 'lost') if tab[k] is not None), 360.)


_native, _dll = None, None


def native_run(team, ground, seeds):
    """[Fight or error text] through the library."""
    import combat
    from sp46 import Assumptions
    a = sys.modules['engine'].adapter()
    card = _dll.card(suited(team, ground), _scenario(ground, id(a)), combat.Options(), True, Assumptions(), ground.boss)
    return _dll.run([(card, ground.boss, s) if ground.at(s) == ground.strength else (card, ground.boss, s, ground.at(s)) for s in seeds], 1)


def fights(job):
    """([row], fights that went back to Python) of (team, ground, seeds)."""
    team, ground, seeds = job
    if _dll is None:
        return [row(python_fight(team, ground, s).tab) for s in seeds], 0
    out = native_run(team, ground, seeds)
    back = [k for k, r in enumerate(out) if isinstance(r, str)]
    for k in back:
        out[k] = python_fight(team, ground, seeds[k])
    return [row(r.tab) for r in out], len(back)


def heals(job):
    """[({healer: points}, seconds)] of the fights."""
    team, ground, seeds = job
    out = []
    for s, r in zip(seeds, native_run(team, ground, seeds) if _dll else [None]*len(seeds)):
        if r is None or isinstance(r, str):
            r = python_fight(team, ground, s)
            points = {i: float(v['potential']) for i, v in r.protection['by_source'].items()}
        else:
            points = {i: h*r.minutes for i, (_, h) in r.by_source().items()}
        out.append(({i: p for i, p in points.items() if p}, length(r.tab)))
    return out


def mantles(job):
    """fast.mantle_rows for a fight of the boss tab, without the weight that the main score has near the end."""
    import boss_scenario
    e = sys.modules['engine']
    team, ground, seeds = job
    out = []
    for s in seeds:
        g = boss_scenario.BossFight(suited(team, ground), _scenario(replace(ground, strength=ground.at(s)), id(e.adapter())), s, ground.boss)
        gain, ended, chain_done, credit_clip = Counter(), [float('-inf')], g.chain_done, g.credit_clip

        def done(key):
            ended[0] = float(g.now)
            return chain_done(key)

        def credit(n, value, actor=None, event=None):
            if not n and actor in g.m and float(g.now)-ended[0] <= fast.MANTLE_SECONDS:
                v = g.channels.values[actor]
                gain[actor] += float(value)*fast.MANTLE_ATTACK/(1000+v[10]-v[11]+v[14])
            return credit_clip(n, value, actor, event)
        g.chain_done, g.credit_clip = done, credit
        boss = float(g.finish().totals['boss'])
        out.append((dict(gain), boss))
    return out


SIM = f'party_sim_{FOLDER}'


def load_engine(root):
    """The engine of the main cards with the simulator of the bosses, which lies beside theirs."""
    if 'engine' not in sys.modules:
        os.environ['ABYSS_PARTY_SIM'] = SIM
        sys.path.insert(0, str(root/'research/detect'))
        importlib.import_module('engine')
    return fast.load_engine(root)


def load_native(folder):
    """The library, refused unless it was accepted with this simulator."""
    global _dll
    if not (folder/'native.py').is_file():
        raise fast.NativeRefused(f'no native.py in {folder}')
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
    native = importlib.import_module('native')
    if Path(native.__file__).resolve().parent != folder.resolve():
        raise fast.NativeRefused(f'another native.py is loaded: {native.__file__}')
    _dll = native.Native()
    return 'rust-'+native.build()


def start_worker(folder, name, root, args, key, prepared):
    """Initializer of every worker."""
    load_engine(root)
    fast.start_worker(root, args, key, prepared)
    if folder is not None and load_native(folder) != name:
        raise RuntimeError('the library of a worker differs from that of the parent')


class Backend(fast.PythonBackend):
    """Worker processes with the library, or with the Python simulator when folder is None."""
    def __init__(self, e, run, workers, root, prepared, folder, runner=None):
        global _dll
        self.given, self.fallback, self.library, self.restarted = runner, Counter(), folder, None
        if runner:              # tests: runner(job) -> what fights(job) returns, runner.heals(job) the same, in this process
            self.name, self.size = 'given', 1
            return
        _dll = None
        name = 'python' if folder is None else load_native(folder)
        if folder is not None:
            self.check(e)
        super().__init__(e, run, workers, root, prepared, start_worker, (folder, name))
        self.name, self.size = name, 3*workers
        if folder is not None:
            self.warm[0].result()       # a library that fails in the workers only

    def check(self, e):
        """A few fights again in Python, equal in everything that the search reads."""
        form = e.Formation(set(e.inventory()[1]) & {r[0] for r in e._run.account.entries}, e.metadata(), e.GEMS[0], duty=1)
        team = form.start()
        for boss in ('빙하', '혜성') if team else ():
            ground = Ground(boss, e.GEMS[0], 'idle', 1500)
            if any(row(native_run(team, ground, [k])[0].tab) != row(python_fight(team, ground, k).tab) for k in (7, 8)):
                raise fast.NativeRefused(f'a fight against {boss} differs from Python')

    def works(self):
        return self.given is not None or super().works()

    def piece(self, fights):
        """Seeds in one job of a round with so many fights. Most rounds have few parties: then smaller jobs, so that no worker waits for the last one."""
        return 48 if self.given is not None else min(48, max(LEAST, -(-fights//self.size)))

    def run(self, jobs, tick, fn=fights):
        if self.given is None:
            yield from super().run(jobs, tick, fn)
            return
        for job in jobs:
            tick()
            yield self.given(job) if fn is fights else getattr(self.given, fn.__name__, fn)(job)

    def close(self):
        if self.given is None and getattr(self, 'pool', None):
            super().close()


class Session:
    """Engine, workers and known fights of one account. It has what fast.Job and fast.Published read of a session."""
    card = staticmethod(fast.Session.card)

    def __init__(self, key, root, levels, tracked, backend, workers, native, runner, prepared, rules):
        self.key, self.audit = key, {}
        e = self.e = load_engine(root)
        everybody = e.on_account(e.roster(), None)
        ids = [r[0] for r in everybody.entries]
        account = everybody if levels is None else e.on_account(ids, {i: levels.get(i, 0) for i in ids})
        run = e.Run('on', account, gear=e.owned_gear(tracked), **{'charger_'+k: v for k, v in rules.items() if k in ('duty', 'sets')})
        if prepared and not fast.give_data(e, prepared):
            fast.store_data(e, prepared)
        e.init_worker(*e.worker_args(run))
        for known in _scenario, _roles, _outfit, _dresses, _suited:        # they go by the id of the adapter, which may come again
            known.cache_clear()
        self.account, self.run = account, run
        self.meta, capable = e.inventory()
        self.usable = capable & {r[0] for r in account.entries}
        self.backend = None
        if backend == 'rust' or runner:
            try:
                self.backend = Backend(e, run, workers, root, prepared, native, runner)
            except Exception as error:
                self.audit['backend_refused'] = f'{type(error).__name__}: {error}'[:500]
        self.backend = self.backend or Backend(e, run, workers, root, prepared, None)
        self.version = e.digest(e.VERSION)
        self.known = defaultdict(lambda: defaultdict(dict))         # ground -> team -> {seed: row}
        self.lists, self.given, self.store = {}, Counter(), None

    def forget(self, ground):
        """Make room for a card: the grounds of other bosses, crystals and modes first."""
        for keep in (lambda g: replace(g, strength=0) == replace(ground, strength=0)), (lambda g: False):
            if sum(len(rows) for teams in self.known.values() for rows in teams.values()) > MEMORY:
                for g in [g for g in self.known if not keep(g)]:
                    del self.known[g]

    def close(self):
        self.backend.close()


# ---------------------------------------------------------------- members with an answer to a boss
@lru_cache(1)
def gifted(path):
    """{'down': members whose hits lower the DEF of an enemy, 'charm': members who can charm one}, from the clips of all their skills."""
    import csv
    limit, out = csv.field_size_limit(1 << 30), dict(down=set(), charm=set())
    try:
        with open(path, encoding='utf-8-sig', newline='') as f:
            for r in csv.DictReader(f):
                if r['context_mask'] != 'candidate' or r['muted'] != '0':
                    continue
                if r['clip_class'] in ('HitBuffSkillClip', 'BuffSkillClip') and fast.DEF_DOWN in json.loads(r['buff_type'] or '{}').values():
                    out['down'].add(int(r['character_id']))
                elif r['clip_class'] == 'HitAbnormalConditionSkillClip' and any(v.get('abnormalConditionType') == CHARM for v in json.loads(r['levels'] or '{}').values()):
                    out['charm'].add(int(r['character_id']))
    finally:
        csv.field_size_limit(limit)
    return out


def clean(request, known=None):
    """Normal form of a request. Everything that can change the card is in it."""
    if request.get('boss') not in BOSSES:
        raise ValueError('boss')
    req = fast.clean({**request, 'length': 180}, known)
    del req['length']
    hints = set()
    for h in list(request.get('hints') or [])[:HINTS]:
        rows = tuple(tuple(int(i) for i in h.get(k) or ()) for k in ('front', 'back', 'assist'))
        if (len(rows[0]), len(rows[1])) in ((1, 6), (2, 5)) and len(rows[2]) <= 3 and len(set(sum(rows, ()))) == len(sum(rows, ())):
            hints.add((*rows, bool(h.get('wind'))))
    level, boss_level = request.get('level'), request.get('boss_level')
    if level is not None and level not in LEVELS:
        raise ValueError('level')
    boss_level = BOSS_LEVELS[request['boss']][0] if boss_level is None else boss_level
    if boss_level not in BOSS_LEVELS[request['boss']]:
        raise ValueError('boss_level')
    span = [int(x) for x in request.get('strengths') or (SPAN if level is None else (LEVELS[level]*(1000-ABOUT)//1000, LEVELS[level]*(1000+ABOUT)//1000))]      # strengths: for measurements, the app sends levels
    if len(span) != 2 or not 400 <= span[0] <= span[1] <= 3000:
        raise ValueError('strengths')
    return dict(req, boss=request['boss'], level=level, boss_level=boss_level, strengths=span, hints=[dict(front=list(f), back=list(b), assist=list(a), wind=w) for f, b, a, w in sorted(hints)])


def people(t):
    """The people in their rows. Two orders of one front row are one party for the reader."""
    return frozenset(t.front), frozenset(t.back), frozenset(t.assist), t.wind


# ---------------------------------------------------------------- one request
class Job(fast.Job):
    def __init__(self, request, budget, options):
        self.req, self.opt = {k: v for k, v in request.items() if k != 'hints'}, options
        self.hints = request['hints']       # apart: nothing that the card does without them may depend on them
        six = fast.codes(options['session']['root'])[0]
        self.ticks = [t for t in request['tracked_gear'] if t in six]
        self.stop, self.lock = threading.Event(), threading.Lock()
        self.stage, self.asked, self.seconds, self.stage_start = 'prepare', Counter(), {}, monotonic()
        self.fought, self.fought_cost, self.fight_seconds = 0, 0., 0.
        self.result = self.error = None
        self.repeats = 0
        self.used = defaultdict(lambda: defaultdict(set))       # ground -> team -> seeds asked for by this card, known or not
        self.use(budget)
        self.card = dict(schema=SCHEMA, card=f"boss-{request['boss']}-{request['mode']}-{request['crystal']}", request_hash=fast.sha([self.req, prints(options['session']['root'])]),
                         versions=None, status='running', boss=request['boss'], best=None, tied=None, raised=None, hard=None, swaps=[], falls=[], notes=[],
                         relaxed=[], warnings=[], shortage=None, audit={})

    def use(self, budget):
        self.b, self.plan, self.usual, self.noise = budget, {k: float(v) for k, v in budget.plan.items()}, budget, 0.
        self.heal = budget.heal
        if self.heal:
            self.plan_heal()
            self.plan = {k: self.plan[k] for k in STAGES if k in self.plan}

    def plan_heal(self, fights=None):
        """The estimate until the step knows its limit, zero if it has no start."""
        with self.lock:
            self.plan['heal'] = self.heal*sum(self.plan[k] for k in ('screen', 'climb', 'settle'))/100 if fights is None else fights

    def cost(self, stage):
        return 1.

    furthest, reached = 0, False

    def progress(self):
        """A first place that is climbed on from after the final does not turn the display back, and neither does a plan that grows: the share never falls."""
        p = super().progress()
        self.furthest = max(self.furthest, p['done']/p['total'])
        p['done'] = min(p['total'], ceil(self.furthest*p['total']))
        if self.heal:       # keep even the rounding when the estimate gives way to the limit
            self.furthest = p['done']/p['total']
        self.reached = self.reached or p['stage'] == 'final'
        if self.reached:
            p['stage'] = 'final'
        return p

    def run(self, turn):
        try:
            while not turn.acquire(timeout=fast.TICK):
                self.tick()
            try:
                self.s = session(self.req, **self.opt['session'])
                self.e = self.s.e
                if self.opt['name'] == 'rust' and self.s.backend.name == 'python':
                    self.opt = {**self.opt, 'name': 'python'}
                    self.use(PYTHON)
                self.tick()
                self.result = self.recommend()
            finally:
                turn.release()
        except BaseException as error:
            self.error = error

    # -- fights and what they say
    def ensure(self, ground, teams, seeds):
        s, seeds, todo = self.s, tuple(seeds), []
        known = s.known[ground]
        for t in dict.fromkeys(teams):
            used = self.used[ground][t]
            self.asked[self.stage] += len(set(seeds)-used)      # counted whether another card has fought them or not
            used.update(seeds)
            have = known[t]
            need = [q for q in seeds if q not in have]
            todo.append((t, need))
        size = s.backend.piece(sum(len(need) for _, need in todo))
        todo = [(t, ground, tuple(need[k:k+size])) for t, need in todo for k in range(0, len(need), size)]
        t0 = monotonic()
        for (t, _, need), (rows, back) in zip(todo, s.backend.run(todo, self.tick, fights)):
            self.tick()
            known[t].update(zip(need, rows))
            now = monotonic()
            if back:
                s.backend.fallback['library'] += back
            self.fought += len(need)
            self.fought_cost += len(need)
            self.fight_seconds += now-t0
            t0 = now

    def late(self, r):
        """Seconds of a row, those of a lost fight by how far it came. The number of the whole search."""
        return r[0] if r[0] is not None and not (NOBODY and r[3]) else 360+LOST*(2-r[2])

    def values(self, ground, t, seeds):
        rows = self.s.known[ground][t]
        return [self.late(rows[q]) for q in seeds]

    def mean(self, ground, t, n, first=0):
        x = self.values(ground, t, range(first, first+n))
        return sum(x)/n

    def better(self, a, b):
        """Whether the values a are less than the values b by more than their noise. Common seeds help nobody here."""
        (ma, va), (mb, vb) = ((m, sum((v-m)**2 for v in x)/max(1, len(x)-1)/len(x)) for x in (a, b) for m in [sum(x)/len(x)])
        return mb-ma > NOISE*sqrt(va+vb)

    def share(self, ground, t, n, first=0):
        rows = self.s.known[ground][t]
        return sum(rows[q][0] is not None and not (NOBODY and rows[q][3]) for q in range(first, first+n))/n

    def dicts(self, ground, t, seeds):
        """Rows as boss_score wants them."""
        rows = self.s.known[ground][t]
        return [dict(won=w, broken=b, progress=p, fallen=[(i,) for i in who]) for w, b, p, who in (rows[q] for q in seeds)]

    def measured(self, ground, n=None, only=None):
        """Every party with that many seeds, best first. After a swap has gone back to the final its other parties are among them, and a swap may break the rules of the search."""
        n = n or self.full
        only = only or (self.fits if self.repeats else None)
        teams = [t for t, seeds in self.used[ground].items() if len(seeds) >= n and all(q in seeds for q in range(n)) and not isinstance(t, self.e.HeldTeam) and (not only or only(t))]
        return sorted(teams, key=lambda t: (self.mean(ground, t, n), repr(t)))

    @property
    def full(self):
        return self.b.ladder[-1][0]

    # -- the thread
    def recommend(self):
        e, s, req, b = self.e, self.s, self.req, self.b
        import boss_score
        self.rules = boss_score
        self.books = fast.books(self.opt['ledger'], req['tracked_gear'])
        budget = asdict(b)
        if not self.heal:
            budget.pop('heal')          # the same budget as before
        self.card['versions'] = dict(engine=s.version[:16], fast=CODE['fast'], boss_fast=CODE['boss_fast'], carriers=carriers_print(), **prints(self.opt['session']['root']),
                                     ledger=fast.ledger_print(self.books), backend=s.backend.name, budget=fast.sha(budget)[:8], rules=self.opt['rules'],
                                     hints=fast.sha(self.hints)[:16] if self.hints else None)
        files = [self.opt['lists']/f"{req['boss']}-{req['mode']}-{req['crystal']}{kind}.json" for kind in (('-high', '') if req['boss_level'] >= HIGH else ('',))] if self.opt.get('lists') else []
        self.book = [file.read_bytes() for file in files if file.is_file()]
        if self.book:
            self.card['versions']['list'] = hashlib.sha256(b''.join(self.book)).hexdigest()[:16]
        key = fast.sha([req, self.card['versions'], self.opt['name']])
        if key in fast.RESULTS:
            return json.loads(fast.RESULTS[key])
        audit = self.card['audit']
        audit.update(s.audit, backend=s.backend.name, profile=self.opt['name'])
        unknown = [i for i in req['owned'] if i not in s.usable]
        if unknown:
            audit['not_computable'] = unknown
        if req['crystal'] == '허공' and not req['void_unlocked']:
            return self.finish('error', reason='void_locked')
        form = self.form = self.formation()
        if self.heal and len(self.main_healers) < 2:
            with self.lock:
                self.heal = 0
                del self.plan['heal']
        if not form.layouts:
            need = form.shortage()['minimum']['shortage']
            return self.finish('impossible', shortage={k: v for k, v in need.items() if v})
        ground = Ground(req['boss'], req['crystal'], req['mode'], STEPS[0], tuple(req['strengths']), req['boss_level'], req['bond'])
        s.forget(ground)
        self.gains, self.ends, self.mantle, self.wear, self.lists = defaultdict(dict), [], {}, {}, {}
        self.settled, self.climbed, self.looked, self.rounds, self.far, self.lowered = defaultdict(dict), set(), set(), 0, [], False      # ends of careful climbs by ground, in the order found
        self.other = []
        self.items = self.chosen()
        starts, hints, origin = self.beginnings()
        self.enter('screen')
        for step in STEPS:          # the first strength at which somebody wins now and then
            ground = replace(ground, strength=step)
            kept = self.screen(ground, starts)
            if max(self.share(ground, t, b.ladder[1][0]) for t in kept[:8]) >= .25:
                break
        self.show(kept[0])
        self.enter('climb')
        climbed = []
        for t in self.covering(ground):
            climbed.append(self.climb(ground, t, b.explore))
        climbed += self.listen(ground, climbed)
        climbed = self.waves(ground, climbed)
        if hints:           # climbs of their own, after those of the card itself
            kept = self.screen(ground, hints)
            climbed += [self.climb(ground, t, b.explore) for t in fast.firsts(kept, lambda t: len(t.front))]
        before, ground = ground, self.settled_strength(ground, climbed)
        if ground != before:
            self.listen(ground, climbed)
        self.enter('settle')
        self.careful(ground, climbed)
        self.before_turn = sum(self.asked[k] for k in ('screen', 'climb', 'settle'))
        if self.b.turn:
            self.turned(ground)
        if self.heal:
            self.another(ground)
        return self.end(ground, origin)

    def end(self, ground, origin, join=(), old=()):
        """From the measured parties to the card."""
        self.enter('gear')
        finalists = self.dressed(ground, old, join) if self.items else fast.firsts([*join, *old, *(self.sifted(ground, [*list(self.settled[ground])[:3], *self.measured(ground)]) if self.b.sift else [*list(self.settled[ground])[:3], *self.measured(ground)])], people)[:self.b.final+len(join)+len(old)]
        finalists += self.farther(ground, finalists)
        finalists = self.arranged(ground, [*finalists, *self.deeper(ground, finalists)])
        self.enter('final')
        ground, ranked = self.final(ground, finalists)
        best = ranked[0]
        self.show(best)
        plain = self.canon(best)
        if self.rounds < self.b.rounds and (self.items and plain not in self.looked or (ground, plain) not in self.climbed and plain not in self.settled[ground]):        # it came from the holders, a mixture or another strength: it has to be an end too
            self.rounds += 1
            self.enter('gear')
            self.ends = [t for t in self.settled[ground] if t != plain][:9]
            v = plain if plain in self.settled[ground] or (ground, plain) in self.climbed else self.climb(ground, plain, self.b.again, careful=True)
            self.climbed.add((ground, plain))
            return self.end(ground, origin, [v], ranked)
        self.card['audit']['end'] = dict(first=plain in self.settled[ground], holders=plain in self.looked, rounds=self.rounds, ends=len(self.settled[ground]))
        self.enter('after')
        fought = lambda t: (people(t), t.front, frozenset(t.back[:4]), getattr(self.held(t), 'holders', ()))      # the same people in another front row, with others in the core or with other holders are another party
        met, role = set(map(fought, finalists)), self.chain.role_order                      # before the swaps choose holders
        self.ranked = set(ranked)
        swaps, ahead = self.swaps(ground, best)
        ahead = [v for v in ahead if fought(v) not in met and self.fits(v)]
        audit = self.card['audit']
        if ahead:
            audit.setdefault('repeats', []).append(dict(best=asdict(best), ahead=[asdict(v) for v in ahead]))
            if self.repeats < fast.REPEATS:
                self.repeats += 1
                self.plan['after'] += self.asked['after']
                self.ends = [best]
                v = self.climb(ground, self.canon(ahead[0]), self.b.again, careful=True)
                if people(v) == people(ahead[0]):       # it keeps the holders that it won with
                    if v.front == ahead[0].front:
                        v = ahead[0]
                    elif ahead[0] in self.wear and v not in self.wear:
                        self.wear[v] = self.e.hold(v, self.wear[ahead[0]].holders)
                self.rounds = min(self.rounds, self.b.rounds-1)     # the new first place may be looked at once more
                for t in ahead:
                    origin.setdefault(role(t), 'swap')
                return self.end(ground, origin, fast.firsts([v, *ahead], people)[:self.b.final], ranked)
            audit['stronger_swap'] = audit['repeats'].pop()
        return self.write(ground, best, ranked, swaps, origin.get(role(best), 'search'))

    def apart(self, x, y):
        """(standard deviation of the difference on one seed, mean of the smaller) of two lists of values on the same seeds."""
        d = [p-q for p, q in zip(x, y)]
        m = sum(d)/len(d)
        return sqrt(sum((v-m)**2 for v in d)/(len(d)-1)), min(sum(x), sum(y))/len(d)

    def listen(self, ground, climbed):
        """Measures the noise of the card and sets its budget. Returns the ends of further quick climbs, none in a calm card."""
        if not self.usual.loud:
            return []
        teams = sorted(dict.fromkeys(climbed), key=lambda t: (self.mean(ground, t, self.usual.ladder[-1][0]), repr(t)))[:HEARD] if ground in self.used and climbed else []
        if len(teams) < 2:
            return []
        self.ensure(ground, teams, range(SIFT, SIFT+SIFTED))
        x = [self.values(ground, t, range(SIFT, SIFT+SIFTED)) for t in teams]
        noise = sorted(sd/m for i, j in combinations(range(len(x)), 2) for sd, m in [self.apart(x[i], x[j])])
        self.noise = noise[len(noise)//2]
        seconds = min(sum(v)/len(v) for v in x)
        first, before = 'noise' not in self.card['audit'], self.b
        self.card['audit'].setdefault('noise', []).append(dict(strength=ground.strength, noise=round(self.noise, 3), seconds=round(seconds, 1), loud=self.noise > LOUD))
        self.b = louder(self.usual, self.noise, seconds) if self.noise > LOUD else self.usual
        self.plan.update({k: max(float(self.b.plan[k]), self.plan[k]) for k in ('climb', 'settle', 'gear', 'final')})
        if self.heal:
            self.plan_heal()
        if self.b == before:
            return []
        self.ensure(ground, climbed, range(self.full))
        if not first:
            return []
        more, started = [], {self.canon(self.e.Team(self.req['crystal'], *(tuple(c['start'][k]) for k in ('front', 'back', 'assist')), c['start']['wind'])) for c in self.card['audit'].get('climbs', [])}
        self.b = replace(self.b, climbs=round(self.usual.climbs*min(2, self.b.careful/self.usual.careful)))
        for t in self.covering(ground):
            if self.canon(t) not in started and len(more) < self.b.climbs-self.usual.climbs:
                more.append(self.climb(ground, t, self.usual.explore*2))
        return more

    # -- candidates
    def beginnings(self):
        """(parties to screen, those of the hints, {party in the shown order: where from})."""
        b, form, e = self.b, self.form, self.e
        own = self.starts()
        role, more, hints = self.chain.role_order, {}, {}
        for h in self.hints:
            t = e.Team(self.req['crystal'], *(tuple(h[k]) for k in ('front', 'back', 'assist')), h['wind'] and self.req['mode'] == 'manual')
            if set(t.ids) <= form.owned and all(self.s.meta[i][0] == lane for lane in ('front', 'back', 'assist') for i in getattr(t, lane)):
                hints[self.canon(t)] = None
        for t in self.published(e.Basis(self.req['crystal'], self.req['mode'], 60), e.Basis(self.req['crystal'], self.req['mode'], 120)):
            more.setdefault(t, 'ledger')
        first = fast.firsts(own, lambda t: len(t.front))
        rng = random.Random(fast.sha([self.req['owned'], self.req['boss']]))
        for t in first:
            for way in self.answers():
                some, _ = way(t)
                for v in rng.sample(some, min(len(some), 8)):
                    more.setdefault(self.canon(v), 'prescription')
        more = {t: why for t, why in more.items() if self.fits(t) and t not in own}
        own = list(own)[:max(b.starts//2, b.starts-len(more))]
        rest = list(more)[:max(0, b.starts-len(own))]
        shelf = [t for t in self.shelf() if self.fits(t) and t not in own and t not in rest]
        hints = [t for t in hints if self.fits(t) and t not in own and t not in rest and t not in shelf]
        for name, some in ('hints', hints), ('list', shelf):
            if some:
                self.card['audit'][name] = len(some)
        return [*own, *rest, *shelf], hints, {**{role(t): 'hint' for t in hints}, **{role(t): 'list' for t in shelf}, **{role(t): more[t] for t in rest}, **{role(t): 'engine' for t in own}}

    def shelf(self):
        """Parties of the prepared list of this question, names only, best first: those that the account can form, then those with up to
        TORN members missing, refilled as fast.published does."""
        if not self.book:
            return []
        form, meta, whole, torn = self.form, self.s.meta, {}, {}
        for front, back, assist, wind in (x for place in zip_longest(*(json.loads(book)['parties'] for book in self.book)) for x in place if x):
            t = self.e.Team(self.req['crystal'], tuple(front), tuple(back), tuple(assist), bool(wind) and self.req['mode'] == 'manual')
            if not all(meta.get(i, (None,))[0] == lane for lane in ('front', 'back', 'assist') for i in getattr(t, lane)):
                continue        # someone this version does not know
            missing = len(set(t.ids)-form.owned)
            if not missing and len(whole) < SHELF:
                whole[self.canon(t)] = None
            elif 0 < missing <= TORN and len(torn) < REFILLED and (len(t.front), len(t.back)) in form.layouts:
                v = form.start(dict(front=t.front, back=t.back, assist=t.assist), (len(t.front), len(t.back)), t.wind)
                if v and self.healed(v):
                    torn[self.canon(v)] = None
        self.starts()       # as in fast.published: legal() goes by the engine's latest start of a layout
        return list(dict.fromkeys([*whole, *torn]))

    def screen(self, ground, teams):
        """These parties, best first. The best of either number of front members stays."""
        for k, (n, _) in enumerate(self.b.ladder[:2]):
            self.ensure(ground, teams, range(n))
            teams = sorted(teams, key=lambda t: (self.mean(ground, t, n), repr(t)))
            if not k:
                teams = teams[:self.b.keep]+[ts for ts in fast.firsts(teams, lambda t: len(t.front)) if ts not in teams[:self.b.keep]]
        return teams

    def covering(self, ground):
        """Where the quick climbs start. What a climb does not find is a member whom no start had (B/T4_PROGRESS, 12/24), so the starts are chosen for the
        members they bring. All parties of the screen are the pool, with some random ones, and for a member of the back or an assist whom nobody there
        has, that member in every seat of the best ones. A start has to be near the best one; then it counts how good the best parties of its new members are."""
        b, form = self.b, self.form
        n, more = b.ladder[0][0], b.ladder[1][0]
        lanes = {i: lane for lane in ('back', 'assist') for i in form.lanes[lane]}
        self.ensure(ground, self.wild(8*b.wild, set()) if b.wild else (), range(n))
        pool, seats = self.measured(ground, n), []
        for t in pool:
            if len(seats) < 8 and all(len(set(t.ids)-set(v.ids)) > 2 for v in seats):
                seats.append(t)
        lone = sorted(set(lanes)-{i for t in pool for i in t.ids})
        self.ensure(ground, [v for i in lone for t in seats for k in range(len(getattr(t, lanes[i]))) for v in [self.canon(t.slot(lanes[i], k, i))] if self.fits(v)], range(n))
        pool, first = self.measured(ground, n), {}
        for t in pool:
            for i in t.ids:
                first.setdefault(i, t)
        pool = list(dict.fromkeys([*pool[:b.keep], *fast.firsts(pool, lambda t: len(t.front)), *first.values()]))
        self.ensure(ground, pool, range(more))
        mean = {t: self.mean(ground, t, more) for t in pool}
        pool.sort(key=lambda t: (mean[t], repr(t)))
        near = {t: max(0., 1-(mean[t]/mean[pool[0]]-1)/(NEAR-1)) for t in pool}
        worth = {}
        for t in pool:
            for i in t.ids:
                worth.setdefault(i, near[t])
        kind = lambda t: (len(t.front), tuple(sorted(form.healers & set(t.back))))
        pairs = lambda t: set(combinations(sorted(t.ids), 2))
        out, held, met, kinds, note = [], set(), set(), set(), []
        while len(out) < b.climbs+(SHELF_CLIMBS if self.book else 0) and len(out) < len(pool):
            def gain(t):        # new members by the best party they are in, a new pair counts little; of equal ones another kind (front members, healers) first
                new = sum(worth[i] for i in t.ids if i in lanes and i not in held)
                return round(near[t]*(new+len(pairs(t)-met)/len(pairs(t))), 1), kind(t) not in kinds, -mean[t], repr(t)
            t = max((t for t in pool if t not in out), key=gain) if out else pool[0]
            if not near[t]:     # too few good ones: the next best that brings somebody
                rest = [t for t in pool if t not in out]
                t = next((t for t in rest if any(i in lanes and i not in held for i in t.ids)), rest[0])
            note.append(dict(front=len(t.front), healers=kind(t)[1], mean=mean[t], new=sorted(i for i in t.ids if i in lanes and i not in held)))
            out.append(t)
            held |= set(t.ids)
            met |= pairs(t)
            kinds.add(kind(t))
        good = {i for i in lanes if worth.get(i, 0)}
        self.card['audit']['starts'] = dict(taken=note, lone=len(lone), pool=len(pool), good=len(good), held=len(good & held))
        return out

    def mixed(self, ground, teams):
        """Parties with the front of one end, the back of another and the assists of a third, the best first."""
        own = {t: self.mean(ground, t, self.full) for t in teams}
        parts = [{}, {}, {}]
        for t in sorted(teams, key=lambda t: (own[t], repr(t))):
            for d, part in zip(parts, ((t.front, t.wind), t.back, t.assist)):
                d.setdefault(part, own[t])
        rows = sorted(((sum(d[p] for d, p in zip(parts, x)), x) for x in product(*parts)), key=lambda x: (x[0], repr(x[1])))
        out, known = {}, set(teams)
        for _, ((front, wind), back, assist) in rows:
            if len(out) >= self.b.mixes:
                break
            if (len(front), len(back)) in self.form.layouts and len({*front, *back, *assist}) == len(front)+len(back)+len(assist):
                t = self.canon(self.e.Team(self.req['crystal'], front, back, assist, wind))
                if t not in known and self.fits(t):
                    out[t] = None
        return self.screen(ground, list(out))[:8] if out else []

    def waves(self, ground, ends):
        """The best ends climb on, and with them the best mixtures of all ends. Two that go on differ in two members or more."""
        every = list(dict.fromkeys(ends))
        for stay, limit in self.b.waves:
            pool = [*dict.fromkeys(every), *(self.mixed(ground, every) if self.b.mixes else ())]
            self.ensure(ground, pool, range(self.full))
            pool.sort(key=lambda t: (self.mean(ground, t, self.full), repr(t)))
            on = []
            for t in pool:
                if len(on) < stay and all(len(set(t.ids)-set(v.ids)) > 1 for v in on):
                    on.append(t)
            every = list(dict.fromkeys([*(self.climb(ground, t, limit) for t in on), *every]))
        return every

    # -- climb
    def race(self, ground, t, chunk, ladder, held=0):
        """The best of these parties if it beats the leader, else None. Clear losers stop early, a leader collects seeds while it leads."""
        n = min(self.b.leader, ladder[-1][0]*(1+held))
        self.ensure(ground, [t], range(n))
        ours, live = self.values(ground, t, range(n)), list(chunk)
        for n, stay in ladder:
            self.ensure(ground, live, range(n))
            live.sort(key=lambda v: (self.mean(ground, v, n), repr(v)))
            live = [v for v in live if not self.better(ours, self.values(ground, v, range(n)))][:stay]
            if not live:
                return None
        return next((v for v in live if self.better(self.values(ground, v, range(n)), ours)), None)

    def step(self, ground, t, chunk, ladder):
        """The best of these parties by the mean of the last number of seeds if it is ahead of the leader there, else None. All on the same seeds: every
        step lowers one number, so a climb cannot go in circles, and the sweep after a wrong step may take it back."""
        live = list(chunk)
        self.ensure(ground, [t], range(ladder[-1][0]))
        for n, stay in ladder:
            self.ensure(ground, live, range(n))
            ours = self.values(ground, t, range(n))
            live.sort(key=lambda v: (self.mean(ground, v, n), repr(v)))
            live = [v for v in live if not self.better(ours, self.values(ground, v, range(n)))][:stay]
            if not live:
                return None
        def far(v):
            x = self.values(ground, v, range(n))
            return self.mean(ground, t, n)-self.mean(ground, v, n) > self.b.dare*sqrt(sum((q-sum(y)/n)**2 for y in (x, ours) for q in y)/(n-1)/n)
        return next((v for v in live[:1] if far(v)), None)

    def handovers(self, t):
        return () if self.alone else (v for v in super().handovers(t) if not self.barred or self.barred.isdisjoint(v.ids))

    alone, only, barred, aside = False, None, frozenset(), False

    def healed(self, t):
        """Both neighbours and fits ask this before a change takes a place in a list."""
        return (not self.barred or self.barred.isdisjoint(t.ids)) and super().healed(t)

    def bridges(self, t):
        """In a climb with one number of front members those with the other one take no place in the list."""
        return (v for v in super().bridges(t) if (not self.only or len(v.front) == self.only) and (not self.barred or self.barred.isdisjoint(v.ids)))

    def beside(self, t, ground):
        """{party: change} of all one-member changes and the healer handovers, which change two seats at once."""
        rows = self.neighbours(t, ground, True)
        worth = self.worth(ground)
        hand = [v for v in dict.fromkeys(self.handovers(t)) if v != t and v not in rows and self.fits(v)]
        hand.sort(key=lambda v: (len(set(v.ids)-set(t.ids)), -sum(worth.get(i, 0) for i in set(v.ids)-set(t.ids))))
        return rows, hand

    def trios(self, t, ground):
        """Two of the three assists changed at once, all ways: they are few, and the force chains of a party ask for a set of them."""
        rest = [i for i in self.form.lanes['assist'] if i not in t.assist]
        out = (self.canon(replace(t, assist=(keep, *two))) for keep in t.assist for two in combinations(rest, 2))
        return [v for v in dict.fromkeys(out) if self.fits(v)]

    def climb(self, ground, t, limit, careful=False, fronts=None):
        """One-member changes and handovers until a complete sweep finds nothing, then crossings, bridges and pairs. A quick climb goes in chunks, a careful
        one looks at the changes that were good lately and then at all others at once. It ends early at the end of another climb."""
        b, start = self.b, self.asked[self.stage]
        gains, log, ladder = self.gains[ground], self.card['audit'].setdefault('climbs', []), b.sweep if careful else b.rough
        note = dict(strength=ground.strength, careful=careful, start=asdict(t), steps=0, races=0, end='budget', **({'fronts': fronts} if fronts else {}))
        log.append(note)
        done, pairs, fresh = {t}, False, True

        def key(item):
            gain = gains.get(item[1])
            return (1, -sum(worth.get(new, 0) for _, new in item[1])) if gain is None else (0 if gain > 0 else 2, -gain)
        while self.asked[self.stage]-start < limit:
            if careful and t in self.settled[ground]:
                note['end'] = 'met another'
                break
            if fresh:
                worth, (rows, hand) = self.worth(ground), self.beside(t, ground)
                rows = dict(sorted(rows.items(), key=key))
                good = [v for v in rows if gains.get(rows[v], 0) > 0][:b.chunk]
                todo = {v: rows.get(v) for v in dict.fromkeys([*hand[:8], *good, *rows, *hand])}
                fresh, pairs, first = False, False, len(good) >= 8
            left = {v: c for v, c in todo.items() if v not in done and (not fronts or len(v.front) == fronts)}
            if not left:
                if pairs:
                    note['end'] = 'local best'
                    if careful:
                        self.settled[ground][t] = None
                    break
                self.alone, self.only = True, fronts
                try:
                    todo, pairs = dict.fromkeys([*self.twice(t, ground, b.pairs), *(self.trios(t, ground) if careful else ())]), True
                finally:
                    self.alone, self.only = False, None
                continue
            chunk = list(left)[:b.chunk if not careful or first else None]
            first = False
            new = self.step(ground, t, chunk, ladder)
            note['races'] += 1
            for v in chunk:
                done.add(v)
                if left[v]:
                    gains[left[v]] = self.mean(ground, t, ladder[0][0])-self.mean(ground, v, ladder[0][0])
            if new:
                t, done, fresh = new, {new}, True
                note['steps'] += 1
                if not self.aside:      # in an extra step t is ahead of its start only
                    self.show(t)
        n = self.full
        self.ensure(ground, [t], range(n))
        note.update(fights=self.asked[self.stage]-start, best=asdict(t), mean=self.mean(ground, t, n), share=self.share(ground, t, n))
        return t

    def careful(self, ground, teams):
        """Careful climbs until the best party and the next ones two members apart, one of them with the other number of front members, are ends."""
        b, before, tried = self.b, self.asked[self.stage], Counter()
        self.ensure(ground, teams, range(self.full))
        while (left := b.careful-self.asked[self.stage]+before) > 0:
            ranked, goal = self.measured(ground), []
            for t in ranked:
                if len(goal) < b.ends and all(len(set(t.ids)-set(v.ids)) > 1 for v in goal):
                    goal.append(t)
            if len({len(t.front) for t in goal}) == 1:
                goal += [t for t in ranked if len(t.front) != len(goal[0].front)][:1]
            t = next((t for t in map(self.canon, goal) if t not in self.settled[ground] and not tried[t]), None)
            if t is None:
                t = self.shielded(ground)
                if t is None:
                    break
            tried[t] += 1
            self.ends = [v for v in ranked[:9] if v != t]
            self.climb(ground, t, left, careful=True)

    def turned(self, ground):
        """The other number of front members than the best party has, climbed for itself as in the main tab: from the best parties with it that the search has met and from
        the best party with one front member more and one of the back less, or the other way round. Such a step costs damage until the rest fits, so the
        usual climbs, which leave a party only for a better one, go back. One of the 51 judged cards lost 9.2 % to a party with two, all its climbs had ended at
        parties with one; twice the climbs still lost 7.5 % (T21-천사-manual-허공, out/t4/boss/depth_try_angel/try.log).
        It only adds: up to three parties for farther(), of which one gets into the final. Whatever else the search knows is afterwards as it was before. All its
        fights together stay below b.turn percent of those of the climbs before, up to the last race. When the final moves to another strength there is no second stage: both numbers
        of front members are in that final already, and its winner is climbed on from there."""
        best = self.canon(self.measured(ground)[0])
        other = 3-len(best.front)
        teams = [t for t in map(self.canon, self.measured(ground, self.b.ladder[0][0])) if len(t.front) == other][:self.b.keep]
        self.detour(ground, best, [*teams, *self.sides(best)], fronts=other)

    @property
    def main_healers(self):
        return self.form.core_heal | self.form.fifth & self.form.healers

    def filled(self, back, spare):
        """The empty seats, one after the other, to the first of spare whom the rules of that seat allow."""
        if None not in back:
            yield back
            return
        k = back.index(None)
        for i in spare:
            if i not in back and len(self.form.slot_rules(i, k)) <= self.least:
                yield from self.filled((*back[:k], i, *back[k+1:]), spare)

    def refilled(self, ground, best, rest):
        """Every other healer on a seat of hers. The other empty seats go to those of the best parties before the rest, a second healer last.
        When nobody is left who may take them, those who stayed change seats too, and at last a front member more stands for one of the back."""
        empty = [None if i in self.barred else i for i in best.back]
        others = dict.fromkeys([*best.back, *(i for t in self.measured(ground) for i in t.back), *self.form.backs])
        fronts = dict.fromkeys([*(i for t in self.measured(ground) for i in t.front), *self.form.lanes['front']])
        spare = sorted((i for i in others if i not in self.barred), key=lambda i: i in rest)
        for i in sorted(rest):
            stay, free, k = empty.copy(), [None]*len(empty), empty.index(None)
            stay[4 if i in self.form.fifth else k if k < 4 else 0] = free[4 if i in self.form.fifth else 0] = i
            rows = [(best.front, stay), (best.front, free), *(((*best.front, f), free[:5]) for f in fronts if len(free) == 6 and f not in best.front)]
            teams = (self.canon(replace(best, front=front, back=b)) for front, back in rows for b in islice(self.filled(tuple(back), spare), 1000))
            yield from islice(filter(self.fits, teams), 1)

    def another(self, ground):
        """Without the main healer of the best party. The dealers that fit another one may take several changes to find."""
        main, best = self.main_healers, self.canon(self.measured(ground)[0])
        barred = main & set(best.back)
        if not barred:
            return self.plan_heal(0)
        self.barred = barred
        try:
            rest = main-barred
            k = next(k for k, i in enumerate(best.back) if i in barred)
            seen = [t for t in map(self.canon, self.measured(ground, self.b.ladder[0][0])) if barred.isdisjoint(t.ids)]
            teams = seen[:self.b.keep]
            for i in sorted(rest):
                teams += self.spaced(t for t in seen if i in t.back)
                if len(barred) == 1:
                    teams.append(self.canon(best.slot('back', k, i)))
            if len(barred) > 1 and rest:
                teams.extend(self.refilled(ground, best, rest))
            self.detour(ground, best, [*teams, *self.handovers(best)], main=rest)
        finally:
            self.barred = frozenset()

    def spaced(self, teams, first=()):
        """Keep the first starts. Fill the remaining places with parties two members apart from all taken."""
        out = list(first)
        for t in teams:
            if len(out) == TURNS:
                break
            if all(len(set(t.ids)-set(v.ids)) > 1 for v in out):
                out.append(t)
        return out

    def detour(self, ground, best, teams, fronts=None, main=()):
        """A screen, quick climbs and one careful climb on a copy of what the search knows."""
        b, barred = self.b, self.barred
        teams = [t for t in dict.fromkeys(teams) if self.fits(t)]
        limit = (b.turn if fronts else self.heal)*self.before_turn//100
        if not teams or barred and limit <= 0:
            if barred:
                self.plan_heal(0)
            return
        if barred:
            self.plan_heal(limit)
            self.enter('heal')
        stage, before = self.stage, self.asked[self.stage]
        room = lambda: limit-self.asked[stage]+before
        used, gains, settled, ends = self.used[ground], self.gains[ground], self.settled[ground], self.ends
        self.used[ground] = defaultdict(set, {t: set(seeds) for t, seeds in used.items()})
        # twice takes only the first 40 changes, before it tries any pair.
        self.gains[ground] = {c: x for c, x in gains.items() if not barred or all(i not in barred for _, i in c)}
        self.settled[ground], self.ends, self.aside = dict(settled), [best], True
        try:
            if fronts:
                starts = self.spaced(self.screen(ground, teams))
            else:
                n = b.ladder[0][0]       # one race, no cut that might leave a healer out
                self.ensure(ground, teams, range(n))
                teams.sort(key=lambda t: (self.mean(ground, t, n), repr(t)))
                near = NEAR*self.mean(ground, teams[0], n)
                first, met = [], set()
                for t in teams:
                    if len(first) == TURNS or self.mean(ground, t, n) > near:
                        break
                    if main.intersection(t.back)-met:
                        first.append(t)
                        met.update(t.back)
                starts = self.spaced(teams, first)
            explore = min(b.explore*b.careful//self.usual.careful, room()//2//len(starts))      # in a noisy card every race costs more
            tops = []
            for t in starts:
                if barred and room() <= 0:
                    break
                tops.append(self.climb(ground, t, min(explore, room()) if barred else explore, fronts=fronts))
            tops.sort(key=lambda t: (self.mean(ground, t, self.full), repr(t)))
            self.ends = [*dict.fromkeys(tops[1:]), best]
            last = self.climb(ground, tops[0], room(), careful=True, fronts=fronts) if fronts or room() > 0 else (tops or teams)[0]
            far = self.spaced(self.measured(ground, only=lambda t: (not fronts or len(t.front) == fronts) and self.fits(t)))
            if fronts:
                self.far = far
            else:
                self.other = far
            note = dict(teams=len(teams), limit=limit, asked=self.asked[stage]-before, first=asdict(best), starts=[asdict(t) for t in starts[:len(tops)]], best=asdict(last), far=[asdict(t) for t in far])
            if barred:
                note['barred'] = sorted(barred)
            self.card['audit']['turned' if fronts else 'another'] = note
        finally:
            self.used[ground], self.gains[ground], self.settled[ground], self.ends, self.aside = used, gains, settled, ends, False
            self.show(best)

    def farther(self, ground, finalists):
        """One party of each step for the first final, unless there already. Choose and sift its holders as for the others."""
        both, self.far, self.other = (self.far, self.other), [], []
        met, out = set(map(people, finalists)), []
        for far in both:
            if not far or people(far[0]) in met:
                continue
            far = [t for t in far if people(t) not in met]
            self.dress(ground, [t for t in far if t not in self.lists])
            t = (self.sifted(ground, far) if self.b.sift else far)[0]
            out.append(t)
            met.add(people(t))
        return out

    def deeper(self, ground, finalists):
        """Of a card whose search was above the real strength: up to two parties that were climbed for one step lower, for the first final. Above it almost everybody wins, so the search
        there wants the fastest party only and leaves one that is slower and wins more often where it counts: a beginner's card had 41 % at the real strength and missed a party with
        69 % (T12-연옥-idle-붕괴, boss level 195, out/t4/boss/angel/weak3.log). From the best of the parties met so far, by their fights one step lower, and from the best with the
        other number of front members. They only join the final, which goes down when one of the finalists wins half of its fights there. Only before the first final, whose strength is that
        of the careful climbs: a card that was climbed at the real strength never comes further than the second line."""
        k, once, self.lowered = STEPS.index(ground.strength), not self.lowered, True
        if not k or not once or not self.b.deep:
            return []
        b, stage, lower, best = self.b, self.stage, replace(ground, strength=STEPS[k-1]), finalists[0]
        before, n, limit, plan = self.asked[stage], self.full, min(b.again, b.deep[1]), self.plan
        plan[stage] += 2*limit

        def sieved(teams):
            """The best of them one step lower, first, by a few fights of all and those of the search of b.near. The best of either number of front members stays."""
            for q, stay in (b.ladder[0][0], b.keep), (b.ladder[1][0], b.near), (n, b.near):
                plan[stage] += sum(q-len(self.used[lower][t]) for t in teams if len(self.used[lower][t]) < q)
                self.ensure(lower, teams, range(q))
                teams = sorted(teams, key=lambda t: (-self.share(lower, t, q), self.mean(lower, t, q), repr(t)))
                teams = [t for t in teams if t in teams[:stay] or t in fast.firsts(teams, lambda t: len(t.front))]
            return teams
        met = sieved([t for t in dict.fromkeys(map(self.canon, [*finalists, *self.measured(ground)[:b.deep[0]]])) if self.fits(t)])
        tops = [self.climb(lower, met[0], limit, careful=True)]
        other = 3-len(tops[0].front)
        near = sieved([t for t in dict.fromkeys(map(self.canon, [*met, *self.sides(tops[0])])) if len(t.front) == other and self.fits(t)])      # around the first end too: the one of farther() alone is no choice
        if near:
            settled = dict(self.settled[lower])
            tops.append(self.climb(lower, near[0], limit, careful=True, fronts=other))
            self.settled[lower] = settled       # an end among those with its number of front members only: as the first place it is climbed on from with every change
        self.card['audit']['deeper'] = dict(strength=lower.strength, looked=len(met), start=self.share(lower, met[0], n), ends=[dict(party=asdict(t), share=self.share(lower, t, n)) for t in tops])
        known = set(map(people, finalists))
        tops = [t for t in tops if people(t) not in known]
        if self.items and tops:         # those that the search has fitted for its own strength too
            self.look_up(lower, tops)
            plan[stage] += sum(len(self.lists[t]) for t in tops)*b.dress[0][0]+len(tops)*sum(q*(stay+1) for (_, stay), (q, _) in zip(b.dress, b.dress[1:]))
            self.dress(lower, tops)
        self.card['audit']['deeper']['asked'] = self.asked[stage]-before
        self.show(best)
        return tops

    def sides(self, t):
        """Also with the two front members the other way round, and in a manual fight with the wind."""
        for v in super().sides(t):
            for w in self.form.front_orders(v):
                for wind in dict.fromkeys((w.wind, self.req['mode'] == 'manual')):
                    yield self.canon(replace(w, wind=wind))

    def shielded(self, ground):
        """All front rows with all healers of the core before the best end, once for each: who keeps the party alive is a set, a healer may be good
        with one tank only, and no one or two changes lead from one set to another. The better party that is found, or None."""
        t = min(self.settled[ground], key=lambda t: (self.mean(ground, t, self.full), repr(t)), default=None)
        if not self.b.shield or t is None or (ground, t) in self.climbed:
            return None
        self.climbed.add((ground, t))
        form = self.form
        inside = [k for k, i in enumerate(t.back[:4]) if i in form.core_heal]
        backs = [t.back]
        if len(inside) == 1:
            k, = inside
            backs += [(*t.back[:k], i, *t.back[k+1:]) for i in sorted(form.core_heal) if i not in t.ids]
        rows = [r for r in combinations(form.lanes['front'], len(t.front))]
        some = {self.canon(v): None for back in backs for r in rows for v in [next((v for v in form.front_orders(replace(t, front=r, back=back)) if form.legal(v)), None)] if v}
        some = [v for v in some if v != t and self.fits(v)]
        new = self.step(ground, t, some, self.b.shield) if some else None
        self.card['audit'].setdefault('shield', []).append(dict(party=asdict(t), looked=len(some), gain=self.mean(ground, t, self.full)-self.mean(ground, new, self.full) if new else None))
        return new

    # -- strength of our side
    def settled_strength(self, ground, climbed):
        """The step of the ladder at which the best parties win half of their fights, by those of the quick climbs."""
        n, seen = self.full, {ground.strength}
        note = self.card['audit'].setdefault('strength', [])
        while True:
            top = self.measured(ground)[:4]
            k = STEPS.index(ground.strength)
            now = max(self.share(ground, t, n) for t in top)
            note.append(dict(strength=ground.strength, share=now))
            to = None
            if k and STEPS[k-1] not in seen:
                lower = replace(ground, strength=STEPS[k-1])
                self.ensure(lower, top, range(n))
                if max(self.share(lower, t, n) for t in top) >= self.rules.WANTED:
                    to = lower
            if to is None and now < self.rules.WANTED and k+1 < len(STEPS) and STEPS[k+1] not in seen:
                to = replace(ground, strength=STEPS[k+1])
            if to is None:
                return ground
            seen.add(to.strength)
            self.ensure(to, [*climbed, *top], range(n))
            self.gains[to].update(self.gains[ground])
            ground = to

    # -- holders of ticked items and the order of the back
    def look_up(self, ground, teams):
        new = [t for t in dict.fromkeys(teams) if t not in self.lists]
        basis = self.e.Basis(self.req['crystal'], self.req['mode'], 180)
        for t, hs in zip(new, self.s.backend.run([(t, ground, basis) for t in new], self.tick, holder_lists)):
            self.lists[t] = list(hs)

    def dress(self, ground, teams, ladder=None, keep={}):
        """The best holder lists of these parties -> self.wear. {party: mean with them, on seeds of their own}. keep: {party: holders} that stay until the end and win a tie."""
        e, ladder = self.e, ladder or self.b.dress
        if not self.items:
            return {}
        teams = [t for t in dict.fromkeys(teams)]
        self.look_up(ground, teams)
        left, mean, first = {t: list(dict.fromkeys([*([keep[t]] if t in keep else ()), *self.lists[t]])) for t in teams}, {}, HOLDER_LOUD if self.votes(ground) > HOLDER-FINAL else HOLDER
        for n, stay in ladder:
            self.ensure(ground, [e.hold(t, h) for t, hs in left.items() for h in hs], range(first, first+n))
            for t, hs in left.items():
                worth = {h: self.mean(ground, e.hold(t, h), n, first) for h in hs}
                order = sorted(hs, key=worth.get)
                mean[t] = worth[order[0]]
                left[t] = list(dict.fromkeys([*([keep[t]] if t in keep else ()), *order[:stay], self.lists[t][0]]))
        for t, hs in left.items():
            top = min(hs, key=lambda h: self.mean(ground, e.hold(t, h), ladder[-1][0], first))
            if top != self.lists[t][0]:
                self.wear[t] = e.hold(t, top)
            else:
                self.wear.pop(t, None)
        return mean

    def held(self, t):
        return self.wear.get(t, t)

    def dressed(self, ground, old, join):
        """Finalists of an account with ticked items. The search fights with the holders of the simulator and the table (suited), the best ones help one party much and
        its neighbour not at all: the best parties and the neighbours of the first one try theirs."""
        b, n = self.b, self.b.ladder[0][0]
        ranked = self.measured(ground)
        ends = sorted(self.settled[ground], key=lambda t: (self.mean(ground, t, self.full), repr(t)))[:b.near]
        teams = [*ends, *ranked[:b.near*2//3]]
        teams += [t for t in ranked if len(t.front) != len(ranked[0].front)][:max(0, b.near-b.near*2//3)]
        for t in dict.fromkeys([ranked[0], *map(self.canon, old[:1])]):     # the best one of the search, the first place of the last final
            if b.sides and t not in self.looked:
                near = [v for v in self.neighbours(t, ground, True)]
                self.ensure(ground, near, range(n))
                near.sort(key=lambda v: (self.mean(ground, v, n), repr(v)))
                teams += near[:b.sides]
                self.looked.add(t)
        teams = [t for t in dict.fromkeys(teams) if t not in self.lists] or teams[:1]
        self.look_up(ground, teams)
        extra = [*join, *old]
        keep = {t: self.wear[t].holders for t in extra if t in self.wear} if self.repeats else {}       # a swap may have won with holders that this choice did not find
        first, *rest = b.dress
        worth = self.dress(ground, teams, b.dress[:2], keep)
        likely = list(dict.fromkeys([ranked[0], *sorted(teams, key=lambda t: (worth[t], repr(t)))[:b.sure]]))
        worth = self.dress(ground, likely, keep=keep)
        self.card['audit'].setdefault('holders', []).append(dict(tried=len(teams), lists=sum(len(self.lists[t]) for t in teams), means=[[asdict(t), worth[t]] for t in likely]))
        likely.sort(key=lambda t: (worth[t], repr(t)))
        if b.sift:
            found = self.sifted(ground, [*likely, *ends[:2], *ranked])[:b.final]
        else:
            found = likely[:b.final]
            found += [t for t in ends[:2] if t not in found]
        self.dress(ground, [t for t in extra if t not in self.lists], keep=keep)
        return fast.firsts([*extra, *found], people)

    def sifted(self, ground, teams):
        """The first of these parties, by fights that nothing was chosen by."""
        teams = fast.firsts(teams, people)[:self.b.sift]
        if self.b is not self.usual and self.noise > LOUD:
            return self.sieved(ground, teams)
        self.ensure(ground, map(self.held, teams), range(SIFT, SIFT+SIFTED))
        worth = {t: self.mean(ground, self.held(t), SIFTED, SIFT) for t in teams}
        out = sorted(teams, key=lambda t: (worth[t], repr(t)))
        self.card['audit'].setdefault('sift', []).append(dict(looked=len(teams), first=teams.index(out[0]), means=[round(worth[t], 2) for t in teams]))
        return out

    def sieved(self, ground, teams):
        """sifted() of a noisy card: the better half goes on with more seeds. A party fights with its chosen holders and with the default ones, and the chosen ones stay
        only if they are ahead by more than chance on these seeds, which did not choose them."""
        r, left, note = min(3., self.noise/LOUD), list(teams), []
        fallen = []
        for stay, n in ((len(teams), SIFTED), (max(self.b.final*2, 10), 3*SIFTED), (self.b.final+1, max(3, round(2*r))*SIFTED)):
            seeds = range(SIFT, SIFT+n)
            left, out = left[:stay], left[stay:]
            fallen = [*out, *fallen]
            self.ensure(ground, [v for t in left for v in dict.fromkeys((t, self.held(t)))], seeds)
            worth = {}
            for t in left:
                x = self.values(ground, t, seeds)
                worth[t] = sum(x)/n
                if self.held(t) != t:
                    y = self.values(ground, self.held(t), seeds)
                    if worth[t]-sum(y)/n > self.apart(x, y)[0]/sqrt(n):
                        worth[t] = sum(y)/n
                    elif n > SIFTED:
                        note.append(dict(party=asdict(self.held(t)), seeds=n, chosen=round(sum(y)/n, 2), default=round(worth[t], 2)))
                        self.wear.pop(t)
            left.sort(key=lambda t: (worth[t], repr(t)))
        out = [*left, *fallen]
        self.card['audit'].setdefault('sift', []).append(dict(looked=len(teams), first=teams.index(out[0]), means=[round(worth[t], 2) for t in left], default_again=note))
        return out

    def arranged(self, ground, teams):
        """These parties in the back order of the card, in another allowed one if that is clearly better. Holders stay with their members."""
        out = []
        for t in teams:
            base, wear = self.chain.role_order(t), self.wear.get(t)
            give = (lambda v: self.e.hold(v, wear.holders)) if wear else (lambda v: v)
            ways = [give(v) for v in dict.fromkeys(self.chain.orders(base, both_fronts=False)) if v != base]
            new = self.race(ground, give(base), ways, self.b.ladder, 1) if ways else None
            v = replace(base, back=new.back) if new else base
            if wear:
                self.wear[v] = give(v)
            out.append(v)
        return fast.firsts(out, people)

    # -- final
    def votes(self, ground):
        return self.b.calm if ground.boss in CALM else self.b.votes

    def below(self, ground):
        return replace(ground, strength=round(1000*self.rules.LOWER[ground.strength/1000]))

    def final(self, ground, teams, moved=False):
        """(ground, parties best first) on fresh seeds. The strength may move once more, when the first place says so."""
        n, low = self.votes(ground), min(LOWER_SEEDS, self.votes(ground))
        fresh, lower = range(FINAL, FINAL+n), self.below(ground)
        self.ensure(ground, map(self.held, teams), fresh)
        self.ensure(lower, map(self.held, teams), range(FINAL, FINAL+low))
        order = self.rules.order({t: self.dicts(ground, self.held(t), fresh) for t in teams}, {t: self.dicts(lower, self.held(t), range(FINAL, FINAL+low)) for t in teams}, nobody=NOBODY)
        best = self.held(order[0])
        shares = {ground.strength: self.share(ground, best, n, FINAL), lower.strength: self.share(lower, best, low, FINAL)}
        self.shares = {str(k): v for k, v in sorted(shares.items())}
        k = STEPS.index(ground.strength)
        if not moved:       # down when any of the finalists wins there, not only the first one of this step
            to = STEPS[k-1] if k and max(self.share(lower, self.held(t), low, FINAL) for t in teams) >= self.rules.WANTED else STEPS[k+1] if shares[ground.strength] < self.rules.WANTED and k+1 < len(STEPS) else None
            if to:
                self.card['audit'].setdefault('strength', []).append(dict(strength=to, share=None))
                return self.final(replace(ground, strength=to), teams, True)
        return ground, self.closest(ground, lower, order, fresh, range(FINAL, FINAL+low))

    def closest(self, ground, lower, order, fresh, low):
        """The leaders fight on. Two parties 5 s apart are the same after the first round, and then the few fights of the lower step would decide."""
        k, n, m = self.b.last
        self.fought_last = None
        if not k or len(order) < 2:
            return order
        number = lambda t, some: sum(self.values(ground, self.held(t), some))/len(some)
        lead = list(dict.fromkeys([order[0], *self.places(ground, order, fresh)]))[:k]
        if self.noise > LOUD:
            m, n = m*len(fresh)//self.usual.votes, self.long_round(ground, lead)
            lead = [t for t in lead if len(self.used[ground][self.held(t)]) and all(q in self.used[ground][self.held(t)] for q in range(LAST, LAST+n))]
        more, less = [*fresh, *range(LAST, LAST+n)], [*low, *range(LAST, LAST+m)]
        self.ensure(ground, map(self.held, lead), more)
        self.ensure(lower, map(self.held, lead), less)
        worth = {t: number(t, more) for t in lead}
        first = placed(self.rules, {t: self.dicts(ground, self.held(t), more) for t in lead}, worth, {t: self.dicts(lower, self.held(t), less) for t in lead})
        self.card['audit']['last'] = [dict(party=asdict(self.held(t)), mean=worth[t], share=self.wins(ground, t, more), equal=worth[t] <= (1+EQUAL)*min(worth.values())) for t in first]
        self.fought_last = {self.held(t) for t in lead}, more
        return [*first, *(t for t in order if t not in lead)]

    def wins(self, ground, t, seeds):
        rows = self.dicts(ground, self.held(t), seeds)
        return sum(self.rules.won(f, NOBODY) for f in rows)/len(rows)

    def places(self, ground, teams, seeds):
        return placed(self.rules, {t: self.dicts(ground, self.held(t), seeds) for t in teams}, {t: sum(self.values(ground, self.held(t), seeds))/len(seeds) for t in teams})

    def long_round(self, ground, lead):
        """How many seeds of the last round these parties fight: until one is left, or the difference to the first is known well enough. Who is clearly behind leaves earlier:
        who is slower without winning more often, or who wins less often than a first one that is not sure to win."""
        left = list(lead)
        for n in LAST_STEPS:
            seeds = range(LAST, LAST+n)
            self.ensure(ground, map(self.held, left), seeds)
            x = {t: self.values(ground, self.held(t), seeds) for t in left}
            left.sort(key=lambda t: (sum(x[t]), repr(t)))
            top, rows = self.places(ground, left, seeds)[0], {t: self.dicts(ground, self.held(t), seeds) for t in left}
            left = [top, *(t for t in left if t != top)]
            less = {t for t in left if self.wins(ground, t, seeds) < min(self.rules.SURE, self.wins(ground, top, seeds)) and not self.rules.same(rows[top], rows[t], self.rules.won, NOBODY)}
            errors = {t: self.apart(x[t], x[left[0]])[0]/sqrt(n) for t in left[1:]}
            mean = sum(x[left[0]])/n
            left = [t for t in left if t == left[0] or t not in less and (sum(x[t])/n-mean) <= 2*errors[t]]
            if all(errors[t] <= CERTAIN*mean for t in left[1:]):
                break
        return n

    # -- answers to a boss: ways of (party) -> ([parties], reason when there are none)
    def answers(self):
        return {'빙하': [self.with_down], '천사': [self.with_charm], '기아': [self.with_healer], '연옥': [self.with_miltiu]}.get(self.req['boss'], [])

    def swapped(self, best, new, lanes=('back',)):
        """best with one of `new` for one member of its lane."""
        form = self.form
        out = [v for lane in lanes for i in new if self.s.meta[i][0] == lane and i in form.lanes[lane] and i not in best.ids for k in range(len(getattr(best, lane)))
               for v in ([best.slot(lane, k, i)] if lane == 'back' else form.front_orders(best.slot(lane, k, i)))]
        return self.allowed(out)

    def allowed(self, teams):
        """In the order of the card, the legal ones with a healer."""
        return [v for v in dict.fromkeys(map(self.chain.sort, teams)) if self.form.legal(v) and self.healed(v)]

    def with_down(self, best):
        able = gifted(self.clips)['down'] & set(self.form.backs)
        if able & set(best.back):
            return [], 'already_in'
        return self.or_reason(self.swapped(best, sorted(able)), able)

    def with_charm(self, best):
        """One more, also when there is one."""
        able = gifted(self.clips)['charm'] & {*self.form.backs, *self.form.lanes['front']}
        healers = self.form.healers | self.form.subs
        some = [v for v in self.swapped(best, sorted(able), ('back', 'front')) if not healers & (set(best.ids)-set(v.ids))]
        return self.or_reason(some, able-set(best.ids))

    def with_healer(self, best):
        """One more of the back who heals at all, not only the one who heals the most."""
        some = list(self.healer_options(best)[1])
        return some, None if some else self.unsaved(best, 'healer')

    def with_miltiu(self, best):
        if MILTIU in best.ids:
            return [], 'already_in'
        healers = (self.form.healers | self.form.subs) & set(best.back)
        some = [v for v in self.swapped(best, [MILTIU]) if not healers or healers & (set(best.ids)-set(v.ids))]
        if not some and MILTIU in self.form.backs:      # the healer stands on the fifth seat, the new one belongs into the core
            some = self.allowed([best.slot('back', best.back.index(h), i).slot('back', k, MILTIU) for h in healers for k, i in enumerate(best.back[:4]) if i != h])
        return self.or_reason(some, {MILTIU} & set(self.form.backs))

    @staticmethod
    def or_reason(some, able):
        return some, None if some else 'no_legal_swap' if able else 'none_owned'

    @property
    def clips(self):
        return self.e.DB.with_name('clip.csv')

    # -- swap parties
    def pick(self, ground, options, stay=3):
        """The best of these changes of the first place, best first, by boss_score.order at the end."""
        live = list(dict.fromkeys(options))
        for k, (n, keep) in enumerate(self.b.ladder):
            self.ensure(ground, live, range(n))
            live.sort(key=lambda v: (self.mean(ground, v, n), repr(v)))
            live = live[:max(keep, len(live)//4) if not k else keep]
        return self.rules.order({v: self.dicts(ground, v, range(n)) for v in live}, nobody=NOBODY)[:stay]

    def healer_options(self, best):
        """(formation chain, {party: newcomer}, reserve): one healer more, by the rules of fast.Job.survival."""
        form, loose = self.form, fast.any_dealer_may_leave(self.form)
        chain, spare = self.spare_healers(best)
        behind = spare and (form.healers-form.fifth) & set(best.back[:4])
        usual = {} if behind else {self.chain.role_order(self.canon(v)): j for v, _, j in loose.alternatives(best, 'healer') if self.healed(v)}
        return chain, usual or spare

    def one_more(self, ground, best, kind):
        """[(party, area | single | other)] with one healer or tank more: a party without an area dealer, one without a single-target dealer, one
        without somebody else only if that costs least. The healer who heals the most per minute, the tank of the best grade."""
        e, form = self.e, self.form
        if kind == 'healer':
            options = self.healer_options(best)[1]
        else:
            options = {self.chain.role_order(self.canon(v)): j for v, _, j in fast.any_dealer_may_leave(form).alternatives(best, 'tank') if self.healed(v)}
        by = defaultdict(list)
        for v, j in options.items():
            by[j].append(v)
        if not by:
            return [], self.unsaved(best, kind)

        def leaves(v):
            gone, = set(best.ids)-set(v.ids)
            return fast.LEAVES[form.dealer.get(gone)]

        def newcomer(by):
            if kind == 'tank':
                return min(by, key=lambda j: (min(e.TANKS.index(r) for r in form.roles[j] if r in e.TANKS), form.lanes['front'].index(j)))
            if len(by) == 1:
                return next(iter(by))
            n = self.b.ladder[0][0]
            self.ensure(ground, [v for vs in by.values() for v in vs], range(n))
            stand = {j: min(vs, key=lambda v: (self.mean(ground, v, n), repr(v))) for j, vs in by.items()}
            rates = self.healing(ground, stand)
            self.card['audit'].setdefault('healing', {}).update({str(j): round(x) for j, x in rates.items()})
            return max(rates, key=lambda j: (rates[j], -j))
        j, rows = newcomer(by), []
        for who in fast.LEAVES.values():
            able = {i: some for i, vs in by.items() for some in [[v for v in vs if leaves(v) == who]] if some}
            if j in able or able and who != 'other':
                rows.append((self.pick(ground, able[j if j in able else newcomer(able)])[0], who))
        return rows, None

    def healing(self, ground, stand):
        """{newcomer: healing points per minute} in the parties where they stand."""
        n = self.b.ladder[1][0]
        jobs = [(v, ground, tuple(range(n))) for v in stand.values()]
        self.asked[self.stage] += n*len(jobs)
        out = {}
        for j, rows in zip(stand, self.s.backend.run(jobs, self.tick, heals)):
            out[j] = sum(points.get(j, 0.) for points, _ in rows)/(sum(t for _, t in rows)/60 or 1)
        return out

    def dealer_options(self, best):
        """[[parties]]: one dealer more in the back for each of the two front members, as fast.Job.dealer."""
        form, core, tail = self.form, best.back[:4], best.back[4:]
        if len(best.front) != 2:
            return [], 'one_front'
        new = [i for i in form.backs if i in form.dealer and i not in best.ids]
        if not new:
            return [], 'no_dealer'
        backs = [back for i in new for back in ((*core, *tail, i), *((*core[:k], i, *core[k+1:], *tail, j) for k, j in enumerate(core) if j in form.dealer))]
        found = []
        for wind in dict.fromkeys((best.wind, False)):
            for keep in best.front:
                some = self.allowed([replace(best, front=(keep,), back=back, wind=wind) for back in backs]) if keep not in form.rule['secondFrontOnly'] else []
                found += [some] if some else []
            if found:
                break
        return found, None if found else 'no_legal_swap'

    def mob_options(self, best, offered):
        new = [i for i in offered if i in self.form.backs]
        if not new:
            return [], 'none_owned'
        if set(offered) & set(best.ids):
            return [], 'already_in'
        return self.or_reason(self.allowed([best.slot('back', k, i) for i in new for k, j in enumerate(best.back) if j not in fast.MOB+fast.MOB_ALL]), new)

    def front_down(self, best):
        """A front member who lowers the DEF of enemies, for people who time their force chains (붕괴, manual)."""
        form = self.form
        if (self.req['crystal'], self.req['mode']) != ('붕괴', 'manual'):
            return [], 'not_applicable'
        able = {i for i, ways in fast.def_down_fronts(self.clips).items() if 'action' in ways or best.wind and 'chain' in ways}
        if able & set(best.front):
            return [], 'already_in'
        able = [i for i in form.lanes['front'] if i in able]
        return self.or_reason(self.allowed([o for k, i in enumerate(best.front) if not (best.wind and i == self.e.CHIHIRO) for j in able for o in form.front_orders(best.slot('front', k, j))]), able)

    def swaps(self, ground, best):
        """([(why, party or None, kind of dealer who leaves or None, reason)], parties that beat the first place, best first)."""
        rows = []
        for way in self.answers():
            why = {self.with_down: 'boss_def_down', self.with_charm: 'boss_charm', self.with_healer: 'boss_healer', self.with_miltiu: 'boss_miltiu'}[way]
            some, reason = way(best)
            rows.append((why, self.pick(ground, some)[0] if some else None, None, reason))
        for kind in ('healer', 'tank'):
            some, reason = self.one_more(ground, best, kind)
            rows += [(kind, v, who, None) for v, who in some] or [(kind, None, None, reason)]
        some, reason = self.dealer_options(best)
        rows += [('dealer', self.pick(ground, x)[0], None, None) for x in some] or [('dealer', None, None, reason)]
        for why, (some, reason) in (('mob', self.mob_options(best, fast.MOB)), ('mob_all', self.mob_options(best, fast.MOB_ALL)), ('def_down', self.front_down(best))):
            rows.append((why, self.pick(ground, some)[0] if some else None, None, reason))
        n = self.votes(ground)
        shown = list(dict.fromkeys(v for _, v, *_ in rows if v))
        self.dress(ground, [v for v in shown if v not in self.wear and v not in self.ranked])       # a finalist keeps the holders that it fought with, also the usual ones
        seeds = range(FINAL, FINAL+n)
        self.ensure(ground, map(self.held, shown), seeds)
        ours = self.dicts(ground, self.held(best), seeds)
        theirs = {v: self.dicts(ground, self.held(v), seeds) for v in shown}
        self.gaps = {v: gap(self.rules, ours, x) for v, x in theirs.items()}
        order = self.rules.order(theirs, nobody=NOBODY) if theirs else []
        place = {v: k for k, v in enumerate(order)}
        out = []
        for why in dict.fromkeys(w for w, *_ in rows):
            some = sorted((r for r in rows if r[0] == why), key=lambda r: place.get(r[1], 0))
            if len(some) > 1 and some[0][2] != 'other':
                some = [r for r in some if r[2] != 'other']
            out += some
        ahead = [v for v in order if self.gaps[v]['sure'] and (self.gaps[v]['value'] < 0) == (self.gaps[v]['kind'] == 'time')]
        return out, ahead

    # -- result
    def party(self, team, loss=None):
        """The party format of the main card. gear: what the simulator hands out in these fights."""
        numbers = fast.item_numbers(self.e)
        items, wear, _ = outfit(team, Ground(self.req['boss'], self.req['crystal'], self.req['mode'], STEPS[0], level=self.req['boss_level'], bond=self.req['bond']))
        gear = defaultdict(list)
        for name, i in items:
            if name not in numbers:
                raise RuntimeError(f'item without a number: {name}')
            gear[str(i)].append(numbers[name])
        for i, series in wear.items():
            gear[str(i)].append(fast.ARMOURS[series])
        return dict(front=list(team.front), back=list(team.back), assist=list(team.assist), wind=team.wind, crystal_back=team.crystal,
                    crystal_front='열풍' if team.wind else None, gear=dict(gear), mantle_order=[i for i in self.mantle.get(team, []) if wear[i] == fast.FOREST], loss_percent=None)

    def mantle_orders(self, ground, teams):
        """Display only: who of each party should get the フォレストマント first."""
        from gear_runtime import assignments
        kinds, seeds = assignments(), (1, 2)
        jobs = [(t, ground, (q,)) for t in teams for q in seeds]
        rows = self.s.backend.run(jobs, self.tick, mantles) if self.s.backend.given is None else iter([[({}, 1.)]]*len(jobs))
        for t in teams:
            gain = Counter()
            for _ in seeds:
                gain.update(next(rows)[0][0])
                self.asked['mantle'] += 1
            who = [i for i in t.back if i in kinds and int(kinds[i]['armor']) == fast.MANTLE and gain[i] > 0]
            self.mantle[t] = sorted(who, key=lambda i: -gain[i])

    def assumed(self):
        """What the fights take for granted without a tick, as the simulator was told: affection points of everybody, mantles and armour."""
        r = self.req
        s = _scenario(Ground(r['boss'], r['crystal'], r['mode'], STEPS[0], level=r['boss_level'], bond=r['bond']), id(self.e.adapter()))
        return dict(bond=getattr(s, 'bond', 0), worn=bool(getattr(s, 'armour', False)))

    def equals(self, ground, best, t, seeds):
        """Whether t can be shown as good as the first place. In a very noisy card, one whose first round has more than HOLDER-FINAL fights, by all fights that both have, and also by
        the number of the search, which knows how long the lost fights took. In the others the first round is enough: with more fights half a second would be a difference (T21-빙하, T19-기아 of the
        proof), and in the 57 stored cards of 12/26 no second party shown was more than 1.9 % slower after all fights. Where the share of won fights decides, the number of
        the search has to agree: a party that wins as often may take much longer."""
        fought, more = self.votes(ground) > HOLDER-FINAL and self.fought_last or ((), ())
        loud = {self.held(best), self.held(t)} <= set(fought)
        seeds = more if loud else seeds
        g = gap(self.rules, *(self.dicts(ground, self.held(v), seeds) for v in (best, t)))
        if g['sure'] or not loud and g['kind'] != 'win':
            return not g['sure']
        x, y = (self.values(ground, self.held(v), seeds) for v in (t, best))
        return sum(x)/len(x)-sum(y)/len(y) <= NOISE*self.apart(x, y)[0]/sqrt(len(x))

    def write(self, ground, best, ranked, swaps, origin):
        e, n, form = self.e, self.votes(ground), self.form
        seeds = range(FINAL, FINAL+n)
        ours = self.dicts(ground, self.held(best), seeds)
        facts = self.rules.summary(ours, NOBODY)
        tied = next((t for t in ranked[1:2] if self.equals(ground, best, t, seeds)), None)
        shown = {}          # one row per composition
        for why, v, who, reason in swaps:
            key = people(v) if v else why
            x = shown.setdefault(key, dict(why=[], team=v, leaves=who, reason=reason))
            x['why'] += [why] if why not in x['why'] else []
            x['leaves'] = x['leaves'] or who
        self.enter('mantle')
        self.mantle_orders(ground, list(dict.fromkeys(self.held(t) for t in (best, tied, *(x['team'] for x in shown.values())) if t)))
        rows = []
        for x in shown.values():
            v = x['team']
            d = self.gaps[v] if v else None
            rows.append(dict(why=x['why'], party=self.party(self.held(v)) if v else None, leaves=x['leaves'],
                             difference=dict(kind=d['kind'], value=round(d['value']) if d['kind'] == 'time' else 5*round(round(20*d['value'], 6)), same=not d['sure'] or abs(d['value']) <= SMALL[d['kind']]+5e-8) if v else None, reason=x['reason']))
        ends, some = [], range(FINAL, FINAL+min(ENDS, n))
        for x in sorted(set(ground.span)) if self.req['level'] is None else [LEVELS[self.req['level']]]:       # how long the first place takes at both ends of the range or at the level, without the help of the ladder
            g = replace(ground, strength=STEPS[0], span=(x, x))
            self.ensure(g, [self.held(best)], some)
            f = self.rules.summary(self.dicts(g, self.held(best), some), NOBODY)
            ends.append(dict(strength=x/1000, seconds=f['seconds'], share=f['wins']/len(some)))      # seconds: a lost fight counts as 360, the app relies on it
        low = [i for i in best.back if i < 1300000 and i not in FLYERS]
        falls = [dict(id=i, share=round(k/n, 2)) for i, k in facts['fallen'].items() if k/n >= FALLS]
        self.card['audit'].update(
            origin=origin, strength_used=ground.strength, share=facts['wins']/n, clean=facts['clean']/n, seconds_mean=facts['seconds'], progress_mean=facts['progress'], votes=n,
            shares=self.shares, finalists=[dict(party=asdict(self.held(t)), share=f['wins']/n, seconds=f['seconds'], progress=f['progress']) for t in ranked for f in [self.rules.summary(self.dicts(ground, self.held(t), seeds), NOBODY)]],
            swaps=[dict(why=x['why'], party=asdict(self.held(x['team'])), **self.gaps[x['team']]) for x in shown.values() if x['team']],
            fights=dict(asked=dict(self.asked), fought=self.fought), fallback=dict(self.s.backend.fallback))
        hurt = [i for i in best.ids if i in e.DIFFICULT]
        training = [i for i in best.front if i in e.training_warnings() and not self.req['breakthroughs'].get(str(i))]
        return self.finish('done', best=self.party(self.held(best)), tied=self.party(self.held(tied)) if tied else None, raised=ground.strength > STEPS[0], weak=ground.strength > STEPS[0] or facts['wins']/n < self.rules.WANTED,        # weak: at the strength of the account it wins less than half
                           hard=ground.strength == STEPS[-1] and facts['wins']/n < self.rules.WANTED, swaps=rows, falls=falls, level=self.req['level'], boss_level=self.req['boss_level'], at_ends=ends, win_share=facts['wins']/n,
                           notes=[dict(code='inferno_low_rarity', ids=low)] if ground.boss == '연옥' and low else [],
                           relaxed=[k for k in e.PREFERENCE_LABELS if k in form.violations(best)],
                           warnings=[dict(code='hard_to_play', id=i) for i in hurt]+[dict(code='training_check', id=i) for i in training])


CODE = {name: hashlib.sha256(file.read_bytes()).hexdigest()[:16] for name, file in (('fast', Path(fast.__file__)), ('boss_fast', Path(__file__)))}      # of the loaded files, not of what lies there later


@lru_cache(None)
def carriers_print():
    return hashlib.sha256(Path(carriers.__file__).read_bytes()+Path(CARRIERS).read_bytes()).hexdigest()[:16]


@lru_cache(None)
def prints(root):
    folder = Path(root)/'research'/SIM
    return {name.split('.')[0]: hashlib.sha256((folder/name).read_bytes().replace(b'\r\n', b'\n')).hexdigest()[:16] for name in ('boss_tab.json', 'boss_score.py')}


# ---------------------------------------------------------------- entry
_session = None


def session(req, *, root, backend, workers, native, runner, prepared, rules):
    global _session
    levels = None if req['breakthrough_mode'] == 'default' else {int(i): n for i, n in req['breakthroughs'].items()}
    key = str(root), None if levels is None else tuple(sorted(levels.items())), tuple(req['tracked_gear']), backend, workers, str(native), runner, fast.sha(rules)
    if _session is None or _session.key != key or not _session.backend.works():
        close()
        _session = Session(key, root, levels, req['tracked_gear'], backend, workers, native, runner, prepared, rules)
    return _session


def close():
    """End the workers. The next request starts new ones."""
    global _session
    old, _session = _session, None
    if old is not None:
        old.close()


def recommend(request, on_progress=None, *, root=ROOT, ledger=None, backend='rust', profile=None, workers=None, native=NATIVE,
              prepared=PREPARED, rules=None, runner=None, lists=None):
    """Card of BOSS_RESULT.md. Relative paths count from this folder. native: folder of the library. lists: folder of the prepared parties, one file per question. The rest as in fast.recommend. An exception of on_progress cancels."""
    root = (HERE/root).resolve()
    req = clean(request, sum(fast.codes(root), ()))
    if backend not in ('python', 'rust'):
        raise ValueError('backend')
    name, rules = profile or backend, {**fast.RULES, **(rules or {})}
    options = dict(ranker=fast.plain_order, rules=rules, ledger=None if ledger is None else (HERE/ledger).resolve(), lists=None if lists is None else (HERE/lists).resolve(), name=name if isinstance(name, str) else 'given',
                   session=dict(root=root, backend=backend, workers=workers or min(8, max(1, (os.cpu_count() or 4)-2)),
                                native=(HERE/native).resolve(), runner=runner, rules=rules, prepared=(HERE/prepared).resolve() if prepared else None))
    job = Job(req, name if isinstance(name, Budget) else TWICE if name == 'rust' and req['boss'] in WIDE else BUDGETS[name], options)
    thread = threading.Thread(target=job.run, args=(fast._TURN,), daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            if on_progress:
                on_progress(job.message())
            thread.join(fast.TICK)
    except BaseException:
        job.stop.set()
        thread.join(1.5)
        raise
    if job.error is not None:
        if not isinstance(job.error, (fast.Stopped, ValueError)):
            close()
        raise job.error
    return job.result
