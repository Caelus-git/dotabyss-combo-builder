"""Records every fight the detection engine computes, from outside.

Patched on the loaded engine module, never in its file:
  Cache.ensure, BossCache.ensure  the pool is swapped for a recording proxy for the duration of a call
  atomic_json                     the ledger is flushed before any checkpoint is written, so a card the
                                  engine will skip on resume always has its fights on disk
The proxy passes the same jobs to the same pool and hands back the same rows in the same order.

RULE: one worker pool = one account and one configuration (HP line, switches, equipment). A job names only
team, basis and draws, so nothing else may differ between two jobs of a pool. Another account or another HP
line needs another pool, which detect() opens on every call. What catches a breach:
  - the first job of every basis is probed in a worker: seeds, pattern, bound, scenario, assumptions,
    options, equipment and account of real fights make up the context
  - the probe also fights the first draw of that job. A row the probe knows is compared before it enters the
    ledger, and nothing of a context is written before one of its rows was compared
  - every AUDIT_SECONDS the latest job is probed again and must give the same context and the same damage
  - an account that differs between two probes of one pool stops the run
A breach between two probes on a team that is not probed would pass.

Any failure (tee, probe, ledger, changed input file) raises out of ensure() and is latched: every later
ensure() and atomic_json() raises too, and nothing pending is written."""
import hashlib
import os
import sys
import time
from dataclasses import asdict, fields
from pathlib import Path

from . import draws, probe
from .ledger import GENERIC_CELL, canonical, digest, pack_draw, same, unpack_draw

KINDS = {'generic': ('Cache', 'sample'), 'boss': ('BossCache', 'boss_rows')}
TEAM_FIELDS = {'crystal', 'front', 'back', 'assist', 'wind'}  # what card and group store of a team
AUDIT_SECONDS = 600.
SAME_RUN = 'effects', 'backend', 'equipment', 'seed_rule', 'setup', 'patterns', 'party'   # key parts that two cards of a report share
RETRY = .1, .3, 1., 2.              # waits for an input file that is locked or missing for a moment


class TeeError(RuntimeError):
    pass


def sha(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def settled(path):
    """((size, mtime), sha) of an input file. Virus scanners, indexers and backups lock files for a moment, and
    an atomic replacement leaves a short gap. TeeError when it stays unreadable."""
    for pause in (*RETRY, None):
        try:
            s = os.stat(path)       # before reading, so that a later change still shows
            return (s.st_size, s.st_mtime_ns), sha(path)
        except OSError as e:
            if pause is None:
                raise TeeError(f'input file cannot be read ({sum(RETRY):.1f} s tried): {path}: {e!r}') from e
            time.sleep(pause)


class Inputs:
    """Hashes of every file that can change a fight, with a cheap test whether one of them moved."""
    def __init__(self):
        self.known, self.stat = {}, {}

    def add(self, path, value=None):
        if path not in self.known:
            now, real = settled(path)
            if value is not None and real != value:
                raise TeeError(f'{path} changed after the engine was loaded')
            self.known[path], self.stat[path] = real, now

    @staticmethod
    def look(path):
        try:
            s = os.stat(path)
            return s.st_size, s.st_mtime_ns
        except OSError:
            return None

    def moved(self):
        out = []
        for path, before in self.stat.items():
            if self.look(path) != before:
                now, real = settled(path)
                if real != self.known[path]:
                    out.append(str(path))
                else:
                    self.stat[path] = now   # touched, same content
        return out


def part_of(engine, path):
    """Fingerprint component of an input file."""
    path = Path(path)
    if path == Path(engine.__file__).resolve():
        return 'engine'
    if path.name in ('spatial.json', 'sp46.json'):
        return 'spatial'
    if path.parent == engine.CONFIG:
        return 'rules'
    if path.parent == engine.DB.parent or path.name.startswith('db_') and path.suffix == '.csv':
        return 'db'
    if path.suffix == '.py':
        return 'simulator'
    return 'data'


def seed_rule(seen):
    """Name of the rule that explains the seeds the fights really received."""
    fits = [name for name, rule in draws.SEED_RULES.items()
            if all(rule(p, e, s) == seed for (p, e, s), seed in zip(seen['asked'], seen['seeds']))]
    if len(fits) != 1:
        raise TeeError(f"unknown seed rule: asked {seen['asked']}, fights got {seen['seeds']}. "
                       'Add it to draws.SEED_RULES before running.')
    return fits[0]


def cells_of(seen):
    """Pattern names by number, after checking that end 0 / 1 was fought as advance / hold."""
    names = {}
    for (p, e, _), name, bound in zip(seen['asked'], seen['patterns'], seen['bounds']):
        if names.setdefault(p, name) != name:
            raise TeeError(f'pattern {p} is both {names[p]} and {name}')
        if bound != draws.BOUNDS[e]:
            raise TeeError(f'end {e} was fought as {bound!r}, the ledger stores it as {draws.BOUNDS[e]!r}')
    if None in names.values() or len(set(names.values())) != len(names):
        raise TeeError(f'patterns {names}')
    return [names.get(p) for p in range(draws.PATTERNS)]


class Proxy:
    """Stands in for cache.pool during one ensure()."""
    def __init__(self, tee, kind, pool):
        self.tee, self.kind, self.pool = tee, kind, pool
        self.count, self.last = 0, None

    def __getattr__(self, name):
        return getattr(self.pool, name)

    def map(self, fn, jobs):
        if fn is not self.tee.worker[self.kind]:
            raise self.tee.fail(TeeError(f'unexpected pool job {fn!r}'))
        jobs = list(jobs)
        if not jobs:
            return self.pool.map(fn, jobs)
        for job in jobs:
            self.tee.context(self.kind, job, self.pool)
        return self.stream(jobs, self.pool.map(fn, jobs))

    def stream(self, jobs, results):
        try:
            for job, rows in zip(jobs, results):
                self.count += self.tee.record(self.kind, self.tee.context(self.kind, job, self.pool), job, rows)
                self.last = job
                yield rows
        finally:
            # After a failure the queued jobs must be cancelled now. The traceback keeps `results` alive, and
            # the engine's pool would otherwise finish every one of them before the run can stop.
            if hasattr(results, 'close'):
                results.close()


class Tee:
    def __init__(self, engine, ledger, *, simulator=None, log=None, log_seconds=600., audit_seconds=AUDIT_SECONDS):
        self.engine, self.ledger = engine, ledger
        self.simulator = Path(simulator or engine.SIM).resolve()
        if Path(engine.SIM).resolve() != self.simulator:
            raise TeeError(f'engine uses {engine.SIM}, not {self.simulator}')
        self.worker = {k: getattr(engine, fn) for k, (_, fn) in KINDS.items()}
        self.version = digest(engine.VERSION).hex()
        self.log, self.log_seconds, self.logged = log, log_seconds, time.monotonic()
        self.audit_seconds, self.audited = audit_seconds, time.monotonic()
        self.pool, self.contexts, self.table = None, {}, None   # of the current worker pool
        self.used = {}                        # (kind, card id) -> {context id: profile table} of this run
        self.alike = {}                       # (kind, card without crystal and length) -> [shared key parts]
        self.probed = {}                      # (context id, card id, group) -> {draw: damage} of probe fights
        self.proven = set()                   # (context id, card id) with a stored row that equals its probe
        self.fights = self.audits = 0
        self.saved = None
        self.inputs, self.outside = Inputs(), set()
        self.gather()
        ledger.guard = self.unchanged

    # -- failures
    def fail(self, error):
        self.ledger.fail(error)
        return error

    # -- input files
    def gather(self):
        """Everything known before the first fight: the engine's own list, every module at the top of
        party_sim (tests excepted), its tables. Modules found loaded in a worker are added by the first probe."""
        e = self.engine
        for name, value in e.VERSION.items():
            path = Path(name)
            self.inputs.add((path if path.is_absolute() else e.ROOT/path).resolve(), value)
        own = set(self.inputs.known)
        extra = {Path(e.__file__), e.DB.parent/'manifest.json', *self.simulator.glob('db_*.csv'),
                 *(p for p in self.simulator.glob('*.py') if not p.name.startswith('test_'))}
        for path in sorted(p.resolve() for p in extra if p.is_file()):
            self.inputs.add(path)
        self.outside = set(self.inputs.known) - own   # not in the engine's fingerprint
        self.static = {(p.name, v) for p, v in self.inputs.known.items()}

    def modules(self, files, first):
        """Files a worker really uses. New ones are accepted only before the first context exists."""
        new = {Path(p) for p in files} - set(self.inputs.known)
        if new and not first:
            raise TeeError(f'modules loaded after the fingerprint was taken: {sorted(map(str, new))}. '
                           'Import them when the engine is imported.')
        for path in sorted(new):
            self.inputs.add(path)
            self.outside.add(path)

    def unchanged(self):
        """Runs before anything is written, at every checkpoint and at the end (Ledger.guard)."""
        loose = [canonical(self.ledger.cards[card]) for ident, card in self.ledger.pending if (ident, card) not in self.proven]
        if loose:
            raise TeeError(f'no fight of these cards was compared with its probe, pending fights dropped: {loose}')
        moved = self.inputs.moved()
        if moved:
            raise TeeError(f'input files changed during the run, pending fights dropped: {moved}')

    # -- patching
    def install(self):
        e = self.engine
        if self.saved is not None:
            raise TeeError('already installed')
        self.saved = [(getattr(e, name), 'ensure', getattr(e, name).ensure) for name, _ in KINDS.values()]
        self.saved.append((e, 'atomic_json', e.atomic_json))
        for (owner, name, original), kind in zip(self.saved, KINDS):
            setattr(owner, name, self.wrap(kind, original))
        write = e.atomic_json

        def atomic_json(path, obj):
            self.ledger.flush()     # raises after any earlier failure and when an input file changed
            return write(path, obj)

        e.atomic_json = atomic_json
        return self

    def uninstall(self):
        for owner, name, original in self.saved or ():
            setattr(owner, name, original)
        self.saved = None

    def __enter__(self):
        return self.install()

    def __exit__(self, *exc):
        self.uninstall()

    def wrap(self, kind, original):
        def ensure(cache, *args, **kw):
            self.ledger.check()
            pool, before = cache.pool, cache.fights
            proxy = cache.pool = Proxy(self, kind, pool)
            try:
                out = original(cache, *args, **kw)
            finally:
                cache.pool = pool
            if cache.fights - before != proxy.count:
                raise self.fail(TeeError(f'engine counted {cache.fights-before} fights, tee recorded {proxy.count}'))
            self.fights += proxy.count
            if proxy.last and time.monotonic() - self.audited >= self.audit_seconds:
                self.audit(kind, proxy.last, pool)
            if self.ledger.due():
                self.ledger.flush()
            if self.log and time.monotonic() - self.logged >= self.log_seconds:
                self.logged = time.monotonic()
                self.log(self.status())
            return out
        return ensure

    def status(self):
        x = self.ledger
        return (f'원장: 이번 실행 {self.fights:,}전 중 새 기록 {x.added:,}전, 이미 있던 전투 {x.repeats:,}전, '
                f'{x.bytes/1e6:.1f}MB, 저장 {x.flushes}회, 조건 재확인 {self.audits}회')

    # -- identity
    def context(self, kind, job, pool):
        if pool is not self.pool:
            self.pool, self.contexts, self.table = pool, {}, None
            self.watch_end(pool)
        found = self.contexts.get((kind, job[1]))
        if found is None:
            found = self.contexts[kind, job[1]] = self.look(kind, job, pool)
        return found

    def look(self, kind, job, pool):
        """Probe one job in a worker and turn what its fights received into a context."""
        try:
            seen = pool.submit(probe.run, kind, job, str(self.simulator)).result()
            context = self.describe(kind, job[1], seen, job[0])
            table = [seen['profiles']]
            if self.table not in (None, table):
                raise TeeError('the account changed inside one worker pool')
            self.table = table
            self.used.setdefault((kind, context['slot']), {})[context['id']] = seen['profiles']
            shared, seen_before = shared_parts(context['key']), self.alike.setdefault(family(context['card']), [])
            if shared not in seen_before:
                seen_before.append(shared)
            cells = [GENERIC_CELL if p is None else draws.cell(p, e) for p, e, _ in seen['asked']]
            fights = {pack_draw(c, s): v for c, s, v in zip(cells, seen['seeds'], seen['damage'])}
            group = self.group(context, job[0])
            # Against what is known already (an audit, an earlier run), then kept for the rows still to come.
            self.compare(context, group, fights, self.ledger.stored(context['id'], context['card'], group))
            known = self.probed.setdefault((context['id'], context['slot'], group), {})
            self.compare(context, group, fights, known)
            known.update(fights)
            return context
        except BaseException as e:
            self.fail(e)
            raise

    def describe(self, kind, basis, seen, team=None):
        e = self.engine
        self.modules([*seen['files'], *seen['backend_files']], first=not self.used)
        backend = {Path(p) for p in seen['backend_files']}
        parts = {}
        for path, value in sorted(self.inputs.known.items(), key=lambda x: (x[0].name, str(x[0]))):
            parts.setdefault('backend' if path in backend else part_of(e, path), []).append([path.name, value])
        if kind == 'generic':
            if seen['seeds'] != [s for _, _, s in seen['asked']]:
                raise TeeError(f"generic fights no longer use their own seed number: {seen['seeds']}")
            rule, patterns = 'plain', None
        else:
            rule, patterns = seed_rule(seen), cells_of(seen)
        key = dict(schema=2, effects=seen['effects'], backend=seen['backend'],
                   fingerprint={k: digest(v).hex() for k, v in sorted(parts.items())},
                   equipment=seen['equipment'], seed_rule=rule, setup=seen['setup'])
        if patterns:
            key.update(patterns=patterns, bounds=list(draws.BOUNDS))
        if seen['party']:
            key['party'] = seen['party']
        info = dict(kind=kind, engine_files=self.version, python=seen['python'], account=seen['mode'],
                    profiles=seen['profiles'], sim_version=seen['sim_version'],
                    outside_engine_fingerprint=sorted(p.name for p in self.outside), files=parts)
        card = dict(kind=kind, **asdict(basis))
        return dict(id=self.ledger.context(key, info), rule=draws.SEED_RULES.get(rule), table=seen['profiles'],
                    seen=seen, key=key, card=card, slot=digest(card),
                    only=team if seen['single_team'] else None)

    def profile(self, context, team):
        """Digest over (member, breakthrough, skill, ability) of the ten members, in party order."""
        return profile_digest(context['table'], team.ids, context.setdefault('digests', {}))

    def group(self, context, team):
        return team.front, team.back, team.assist, team.wind, self.profile(context, team)

    # -- rows
    def record(self, kind, context, job, rows):
        try:
            team, basis = job[0], job[1]
            if kind == 'generic':
                seeds = list(range(job[2], job[3]))
                cells = [GENERIC_CELL] * len(seeds)
            else:
                seeds = [context['rule'](*d) for d in job[2]]
                cells = [draws.cell(p, e) for p, e, _ in job[2]]
            if len(rows) != len(seeds):
                raise TeeError(f'{len(seeds)} fights asked, {len(rows)} rows returned')
            if context['only'] not in (None, team):
                raise TeeError('equipment or party set per team is not stored with the team: '
                               f"{context['key']['equipment']} was seen on {context['only']}, now {team}")
            if 'crystal' in context['card'] and team.crystal != basis.crystal:
                raise TeeError(f'{team} on a {basis.crystal} card')
            if 'fields' not in context:
                context['fields'] = {f.name for f in fields(team)}
                if context['fields'] != TEAM_FIELDS:
                    raise TeeError(f"team fields {sorted(context['fields'])}, the ledger stores {sorted(TEAM_FIELDS)}")
            group, values = self.group(context, team), [row[0] for row in rows]
            known = self.probed.get((context['id'], context['slot'], group))
            if known:       # add() may write to disk, so the comparison comes first
                self.compare(context, group, {pack_draw(c, s): v for c, s, v in zip(cells, seeds, values)}, known)
            self.ledger.add(context['id'], context['card'], group, cells, seeds, values)
            return len(rows)
        except BaseException as e:
            self.fail(e)
            raise

    # -- checks against real fights
    def compare(self, context, group, fights, other):
        """The same draw must have the same damage in the probe and in the engine's own rows."""
        both = fights.keys() & other.keys()
        for draw in both:
            if not same(fights[draw], other[draw]):
                raise TeeError(f'probe and engine disagree on {context["card"]} {group} {unpack_draw(draw)}: '
                               f'{fights[draw]} != {other[draw]}')
        if both:
            self.proven.add((context['id'], context['slot']))

    def audit(self, kind, job, pool):
        """Same question again, for the latest team: does this pool still fight what its context says?"""
        old = self.context(kind, job, pool)
        now = self.look(kind, job, pool)
        if now['id'] != old['id']:
            raise self.fail(TeeError(f"configuration changed inside one worker pool: {old['key']} -> {now['key']}"))
        self.audits += 1
        self.audited = time.monotonic()

    def watch_end(self, pool):
        """Just before the engine closes its pool, ask all workers which modules they ended up with."""
        size, stop = getattr(pool, '_max_workers', None), getattr(pool, 'shutdown', None)
        if not size or not stop:
            return

        def shutdown(*args, **kw):
            del pool.shutdown
            try:
                if sys.exc_info()[0] is None and self.ledger.failed is None:
                    for work in [pool.submit(probe.loaded, .2) for _ in range(size)]:
                        self.modules(work.result()[1], first=False)
            except BaseException as e:
                self.fail(e)
                raise
            finally:
                stop(*args, **kw)
        pool.shutdown = shutdown


def profile_digest(table, ids, cache=None):
    if table is None:
        return 'off-default'  # legacy template growth, fully covered by the fingerprint
    cache = {} if cache is None else cache
    if ids not in cache:
        cache[ids] = digest([[i, table[str(i)]] for i in ids], 12).hex()
    return cache[ids]


def shared_parts(key):
    return {k: key.get(k) for k in SAME_RUN}


def family(card):
    """Cards that differ in nothing but crystal and length."""
    return canonical({k: v for k, v in card.items() if k not in ('crystal', 'length')})


def finals(engine, report):
    """(label, kind, basis, team, card, number of final seeds) for the main team of every published card."""
    for gem, cards in report['cards'].items():
        for length, card in cards.items():
            label = f'{gem} {report["mode"]} {length}초'
            if 'generic' in card:
                parts = (' 6종', 'boss', card, report['boss_seeds']), (' 일반', 'generic', card['generic'], report['seeds'])
            else:
                parts = (' 일반', 'generic', card, report['seeds']),
            for name, kind, part, seeds in parts:
                if 'main' in part and seeds:
                    b = part['basis']
                    yield (label + name, kind, engine.Basis(b['crystal'], b['mode'], b['length']),
                           engine.team_from(part['main']), part, seeds[-1])


def coverage(engine, ledger, report, tee=None):
    """Problems found when the published cards are recomputed from the ledger alone. Every card's main
    team (six patterns and generic stage) must be there with all its final draws and the same mean.

    With tee, only fights under the conditions of this run count. For a card this run probed that means its
    context and its profile digest. For a card taken over from a checkpoint without a probe (run_regen_tee
    probes them all, see finished_before) it means the same engine and input files, one of the accounts of this run
    and equal SAME_RUN parts as this run's own cards of that kind. Nothing to compare with is a problem.
    Without tee any context of the same engine files will do and mixed conditions are not noticed."""
    version = digest(engine.VERSION).hex()
    problems, checked = [], 0

    def usable(doc):
        if doc['info'].get('engine_files') != version:
            return False
        files = {tuple(x) for part in doc['info'].get('files', {}).values() for x in part}
        return tee is None or tee.static <= files

    old = {c: docs[0]['key'] for c, docs in ledger.contexts.items() if any(map(usable, docs))}
    tables = {} if tee is None else {id(t): t for used in tee.used.values() for t in used.values()}

    for label, kind, basis, team, card, n in finals(engine, report):
        checked += 1
        doc = dict(kind=kind, **asdict(basis))
        slot = digest(doc)
        run = tee.used.get((kind, slot)) if tee else None
        if run:
            want_profiles = {c: {profile_digest(t, team.ids)} for c, t in run.items()}
        elif tee:
            alike = tee.alike.get(family(doc))
            if not alike:
                problems.append(f'{label}: 이번 실행이 이 종류의 전투를 확인하지 않아 조건을 비교할 수 없음')
                continue
            accounts = {profile_digest(t, team.ids) for t in tables.values()}
            want_profiles = {c: accounts for c, key in old.items() if shared_parts(key) in alike}
        else:
            want_profiles = dict.fromkeys(old)
        means = []
        for ident, profiles in want_profiles.items():
            if ident not in ledger.contexts:
                continue
            key = ledger.contexts[ident][0]['key']
            if kind == 'generic':
                want = [s << 8 | GENERIC_CELL for s in range(n)]
            elif key['seed_rule'] in draws.SEED_RULES:
                rule = draws.SEED_RULES[key['seed_rule']]
                want = [rule(p, e, s) << 8 | draws.cell(p, e) for p, e, s in engine.final_draws(n)]
            else:
                continue
            for group, rows in ledger.rows(ident, slot).items():
                if (group[:4] == (team.front, team.back, team.assist, team.wind)
                        and (profiles is None or group[4] in profiles) and all(d in rows for d in want)):
                    means.append(sum(rows[d] for d in want) / len(want))
        score = card['summary']['boss']
        if not means:
            problems.append(f'{label}: 1위 편성의 결선 전투가 {"이번 실행과 같은 조건으로 " if tee else ""}원장에 없음')
        elif kind == 'boss' and card.get('tracked_gear_fitted'):
            pass    # The engine chose who holds the unique items by fights that the ledger has no place for. The card shows
                    # the damage with that choice, the ledger holds the same draws with the simulator's own assignment.
        elif not any(abs(m - score) <= 1e-9 * max(1, abs(m)) for m in means):
            problems.append(f'{label}: 원장 평균 {means} ≠ 카드 {score}')
    return problems, checked
