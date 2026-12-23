"""s34. Read-only loader for the reviewed battle DB (../char_db/db, cache_261216_1002).

Only values whose status is in ALLOWED may drive simulator defaults (user policy 12/18):
에셋 확인 · 마스터 · 코드 검수 완료. Everything else returns None and the caller keeps its
previous constant; every such case is recorded once in FALLBACKS and listed by report().
Units follow db/README_KO.md: seconds for clip/motion times, ‰ for gauge.direct and
chain_bonus.charge_permille, mana points for gauge.mana, ms for mana_period.
"""
import csv
import json
from decimal import Decimal as D
from functools import lru_cache
from sources import HERE

ROOT = HERE.parent/'char_db'/'db'
ALLOWED = frozenset({'에셋 확인', '마스터', '코드 검수 완료'})
FALLBACKS = {}
csv.field_size_limit(100000000)


# s35 (review §4): every record carries a kind.
#   해당 없음     the DB blank is not a missing value (no action 20, locked ability, no field normal)
#   조회 시 발견  found while building a lookup table at import; used only if that unit fights
#   실제 대체     a run used the previous constant in place of a DB value
#   충돌          the DB marks a conflict; previous value kept
#   정의 차이     two confirmed values that measure different things; previous value kept
KINDS = ('해당 없음', '조회 시 발견', '실제 대체', '충돌', '정의 차이')


def note(key, reason, kind='실제 대체'):
    """Record one fallback. A later, more specific record for the same key replaces it."""
    assert kind in KINDS, kind
    FALLBACKS[key] = (kind, reason)


def report():
    return dict(sorted(FALLBACKS.items(), key=lambda kv: str(kv[0])))


def no_action(i):
    """gauge_state=no_action_20 (에셋 확인): the unit has no action skill 20."""
    r = chars().get(i) or {}
    return r.get('gauge_state') == 'no_action_20' and r.get('gauge_state_status') in ALLOWED


def _rows(name):
    with (ROOT/name).open(encoding='utf-8') as f:
        yield from csv.DictReader(f)


@lru_cache(None)
def chars():
    return {int(r['character_id']): r for r in _rows('builder_chars.csv')}


def _json(v):
    if isinstance(v, str):
        return json.loads(v) if v else []
    return v or []


def status(i, name):
    """README: blank value = 미확인; else field_status[name], then <name>_status, then row status."""
    r = chars().get(i)
    if r is None or r.get(name, '') == '':
        return '미확인'
    fs = _json(r['field_status']) if r['field_status'] else {}
    return fs.get(name) or r.get(name+'_status') or r['status']


def value(i, name, key=None):
    """Raw string of an allowed builder column, else None (+fallback note)."""
    st = status(i, name)
    if st not in ALLOWED:
        note((i, name) if key is None else key, f'{name}: {st}', '조회 시 발견')
        return None
    return chars()[i][name]


# ---------------------------------------------------------------- gauge and timers
def gauge_limit(i):
    if no_action(i):
        note((i, 'gauge_limit'), 'gauge_state=no_action_20 · 액션 20 없음', '해당 없음')
        return None
    v = value(i, 'gauge_limit')
    return int(v) if v is not None else None


def weapon_interval(i):
    v = value(i, 'weapon_interval')
    return D(v) if v else None


def _first(i, col, kind):
    if chars().get(i, {}).get(col, '') == '':
        return None  # not applicable (e.g. no special context); not a fallback
    for e in _json(value(i, col) or '[]'):
        if e.get('kind') == kind:
            return e
    return None


def _motion_status(entry):
    m = entry['motion'][0] if entry and entry.get('motion') else None
    return m if m and m.get('status') in ALLOWED else None


def action_body(i):
    """Skill01 own tracks, plus move/loop tree nodes when the action has a flow tree."""
    e = _first(i, 'action_timeline', '20')
    m = _motion_status(e)
    if m is None or m.get('own_tracks') in (None, ''):
        if no_action(i):
            note((i, 'action_body'), 'gauge_state=no_action_20 · 액션 20 없음', '해당 없음')
        else:
            note((i, 'action_body'), 'action_timeline 없음 또는 미확인', '조회 시 발견')
        return None
    flow = [n for n in e.get('flow') or [] if n.get('node') != 'Sequence']
    if flow:
        total = D(0)
        for n in flow:
            if n.get('status') not in ALLOWED:
                note((i, 'action_flow'), f"flow {n.get('status')}", '조회 시 발견')
                return None
            params = json.loads(n['params'] or '{}', parse_float=D)
            seconds = params.get('Single_duration', params.get('Single_seconds'))
            if seconds is None:
                clips = json.loads(n['node_timelines'] or '{}', parse_float=D)
                seconds = sum((D(str(c['duration'])) for c in clips.values()), D(0))
            total += D(str(seconds))
        return total
    return D(m['own_tracks'])


def action_start(i):
    m = _motion_status(_first(i, 'action_timeline', '20'))
    if m is None or m.get('action_start') in (None, ''):
        note((i, 'action_start'), 'action_start 없음 또는 미확인',
             '해당 없음' if no_action(i) else '조회 시 발견')
        return None
    return D(str(m['action_start']))


def chain_body(i):
    m = _motion_status(_first(i, 'chain_timeline', '30'))
    if m is None or m.get('own_tracks') in (None, ''):
        note((i, 'chain_body'), 'chain_timeline 없음 또는 미확인', '조회 시 발견')
        return None
    return D(m['own_tracks'])


def chain_start(i):
    m = _motion_status(_first(i, 'chain_timeline', '30'))
    if m is None or m.get('chain_start') in (None, ''):
        note((i, 'chain_start'), 'chain_start 없음 또는 미확인', '조회 시 발견')
        return None
    return D(str(m['chain_start']))


# ---------------------------------------------------------------- clip times
DAMAGE = '피해'  # includes 피해(스택연동)
EFFECT_CLIPS = ('FireSkillClip', 'HitFireSkillClip', 'HitDamageSkillClip', 'RecoverSkillClip',
                'HitRecoverSkillClip')


def _branches(entry):
    return _json(entry.get('branches')) if entry else []


def _times(entry, classes, layers=('root',)):
    out = []
    for b in _branches(entry):
        if b.get('layer') not in layers or b.get('status', '에셋 확인') not in ALLOWED:
            continue
        for ev in b['events']:
            if ev.get('context_mask') != 'candidate' or ev.get('muted') not in ('0', 0):
                continue
            if ev.get('ancestor_muted') not in (0, '0'):
                # B04: an ancestor mute may change with the active branch; keep candidates only
                pass
            if ev.get('clip_class') in classes and ev.get('branch_time') is not None:
                out.append(D(str(ev['branch_time'])))
    return tuple(sorted(set(out)))


def hits(i, kind):
    """Root-layer damage times and projectile flag for action ('20') or chain ('30').

    Returns (times, projectile). times are seconds from the Skill01 start; flight is never
    included (README §3). projectile is True when any damage event lies on a secondary layer."""
    col = 'action_timeline' if kind == '20' else 'chain_timeline'
    e = _first(i, col, kind)
    if e is None or _motion_status(e) is None:
        return (), False
    root = []
    projectile = False
    for b in _branches(e):
        if b.get('status', '에셋 확인') not in ALLOWED:
            continue
        for ev in b['events']:
            if not str(ev.get('event_kind', '')).startswith(DAMAGE) or ev.get('context_mask') != 'candidate':
                continue
            if b.get('layer') == 'root':
                root.append(D(str(ev['branch_time'])))
            else:
                projectile = True
    return tuple(sorted(set(root))), projectile


def _parent_map(e):
    """owner -> (event, branch parent owner) for every allowed candidate event."""
    out = {}
    for b in _branches(e):
        if b.get('status', '에셋 확인') not in ALLOWED:
            continue
        up = (b.get('parent') or {}).get('owner')
        for ev in b['events']:
            if ev.get('context_mask') == 'candidate' and ev.get('owner'):
                out[ev['owner']] = (ev, up, b.get('layer'))
    return out


def _arrival(owners, owner, child_start):
    """Seconds after Skill01 start when a child event of `owner` starts its own clock.

    Returns (seconds, cls). cls: 'time' (flight known: landing_time), 'speed' (distance unknown;
    seconds = fire + delay, flight not added), 'summon' (summon execution 미확인), 'open'."""
    ev, up, _ = owners[owner]
    cls = 'time'
    extra = D(0)
    seen = set()
    while True:
        if owner in seen:
            return child_start, 'open'
        seen.add(owner)
        clip = ev.get('clip_class', '')
        if 'Summon' in clip:
            cls = 'summon'
        mode = ev.get('flight_mode')
        if mode == 'Time':
            extra += D(str(ev.get('delay') or 0)) + D(str(ev.get('landing_time') or 0))
        elif mode == 'Speed':
            extra += D(str(ev.get('delay') or 0))
            if cls == 'time':
                cls = 'speed'
        if up is None or up not in owners:
            break
        owner = up
        ev, up, _ = owners[owner]
    return child_start + extra, cls


ALTERNATIVE = ('Succeed', 'Suceed', 'Success', 'Failure', 'Failed', 'Fail')


def _alt_key(b):
    """Sibling branches that exclude each other (…/ImpactSucceed vs …/ImpactFailed, same parent)."""
    name = str(b.get('branch', ''))
    head, _, last = name.rpartition('/')
    for s in ALTERNATIVE:
        if last.endswith(s):
            return (b.get('layer'), (b.get('parent') or {}).get('owner'), head, last[:-len(s)])
    return None


def schedule(i, kind, kinds=None, exclusive=True, rule='s38'):
    """s35/s36 (review §1.1): per-event effect times for action ('20') or chain ('30').

    One entry per candidate event of the given event kinds (default 피해*): (seconds, cls).
    Root events keep their own time ('root'). A secondary event adds every Time-type ancestor's
    delay + landing_time to its view time (fire + child offset, README §3); Speed-type ancestors
    add delay only and mark the entry 'speed' (flight distance 미확인); summon parents 'summon'.
    s36: simultaneous hits keep their multiplicity; of mutually exclusive sibling branches
    (Succeed/Failed under one parent) only one is counted (the one with more events)."""
    col = 'action_timeline' if kind == '20' else 'chain_timeline'
    e = _first(i, col, kind)
    if e is None or _motion_status(e) is None:
        return ()
    owners = _parent_map(e)
    per, flat, conds = [], [], []
    for b in _branches(e):
        if b.get('status', '에셋 확인') not in ALLOWED:
            continue
        rows, conds = [], []
        for ev in b['events']:
            k = str(ev.get('event_kind', ''))
            ok = k.startswith(DAMAGE) if kinds is None else k in kinds
            if not ok or ev.get('context_mask') != 'candidate' or ev.get('branch_time') is None:
                continue
            t = D(str(ev['branch_time']))
            up = (b.get('parent') or {}).get('owner')
            if b.get('layer') == 'root' or up is None:
                rows.append((t, 'root'))
            elif up in owners:
                rows.append(_arrival(owners, up, t))
            else:
                rows.append((t, 'open'))
            if rule in ('s37', 's38'):
                conds.append((_conditions(owners, b, ev, up), ev.get('owner')))
        if rows:
            per.append((_alt_key(b), str(b.get('branch', '')), rows))
            if rule in ('s37', 's38'):
                flat.extend((r, a, o) for r, (a, o) in zip(rows, conds))
        conds = []
    if rule in ('s37', 's38') and exclusive:
        return tuple(r for r, _ in _resolve(i, kind, flat, rule))
    out, chosen = [], {}
    for key, name, rows in per:
        if key is None or not exclusive:
            out.extend(rows)
        elif key not in chosen or len(rows) > len(chosen[key][1]):
            chosen[key] = (name, rows)
    for name, rows in chosen.values():
        out.extend(rows)
    return tuple(sorted(out))


def _atoms(text):
    """'met:X@ | not_met:Y@' -> {(X, True), (Y, False)}."""
    out = set()
    for part in str(text or '').split('|'):
        pol, _, cond = part.strip().partition(':')
        if pol in ('met', 'not_met') and cond:
            out.add((cond.strip(), pol == 'met'))
    return out


def _conditions(owners, b, ev, up):
    """s37 (s36 re-review §1): branch conditions of the event and of every parent (fire) event.

    A child branch named '(공통)'/'ChainSkill' inherits the met/not_met condition of the fire clip it
    hangs on. Sibling names (…Succeed/…Failed) without a condition text become a pseudo condition."""
    atoms = _atoms(ev.get('active_branch')) | _atoms((b.get('parent') or {}).get('active_branch'))
    seen = set()
    while up is not None and up in owners and up not in seen:
        seen.add(up)
        pev, up2, _ = owners[up]
        atoms |= _atoms(pev.get('active_branch'))
        up = up2
    key = _alt_key(b)
    if key is not None and not atoms:
        atoms.add((('alt',) + key, not str(b.get('branch', '')).endswith(('Failed', 'Failure', 'Fail'))))
    return frozenset(atoms)


SCHEDULE_VARIANTS = {}  # (i, kind) -> sorted distinct outcomes when branch conditions change timing/count


def _path(flat, val):
    return tuple(sorted(((r, o) for r, atoms, o in flat if all(val.get(c, True) == pol for c, pol in atoms)),
                        key=lambda x: (x[0], str(x[1]))))


def _resolve(i, kind, flat, rule='s38', evaluate=None):
    """Keep the rows consistent with one assignment of the branch conditions → ((row, owner), …).

    Every assignment of the met/not_met atoms is tried. If all give the same multiset of times, that
    is the schedule (a representative path). If they differ, the actual condition is needed: the
    variants are recorded in SCHEDULE_VARIANTS / FALLBACKS and the path with every condition met is
    used (s38: that exact assignment; s37 picked the first-seen mask nearest to it, which can differ).
    evaluate(cond) -> True/False/None decides the conditions at run time (None = unknown → met)."""
    names = sorted({c for _, atoms, _ in flat for c, _ in atoms}, key=str)
    if not names:
        return tuple(sorted(((r, o) for r, _, o in flat), key=lambda x: (x[0], str(x[1]))))
    if evaluate is not None:
        val = {}
        for c in names:
            v = evaluate(c)
            if v is None:
                note((i, kind, 'condition', str(c)[:60]), '분기 조건 미모델 · 충족으로 가정', '실제 대체')
                v = True
            val[c] = v
        return _path(flat, val)
    if len(names) > 10:
        note((i, kind, 'conditions'), f'분기 조건 {len(names)}개 · 전체 합집합 사용', '실제 대체')
        return tuple(sorted(((r, o) for r, _, o in flat), key=lambda x: (x[0], str(x[1]))))
    outcomes = {}
    for mask in range(1 << len(names)):
        val = {c: bool(mask >> n & 1) for n, c in enumerate(names)}
        rows = _path(flat, val)
        outcomes.setdefault(tuple(r for r, _ in rows), (mask, rows))
    if len(outcomes) == 1:
        return next(iter(outcomes.values()))[1]
    SCHEDULE_VARIANTS[i, kind] = sorted(outcomes, key=len)
    note((i, kind, 'branch'), f'분기 조건에 따라 타격 {sorted({len(r) for r in outcomes})}개로 달라짐 · 조건 충족 경로 사용',
         '실제 대체')
    if rule == 's38':
        return _path(flat, {c: True for c in names})  # re-review §2: the all-met rows themselves
    full = (1 << len(names)) - 1
    best = min((m for m, _ in outcomes.values()), key=lambda m: bin(m ^ full).count('1'))
    return next(rows for m, rows in outcomes.values() if m == best)


@lru_cache(None)
def _clip_damage():
    """clip.csv owner → damage % by level (에셋 확인 rows only)."""
    out = {}
    for r in _rows('clip.csv'):
        if r.get('damage') and str(r.get('event_kind', '')).startswith(DAMAGE):
            out[r['owner']] = json.loads(r['damage'])
    return out


def hit_rule(i, kind, at=None):
    """s39: DB target table for the opponent hit checks of action 20 / chain 30.

    0 = general search without a count limit (target_rule any, effective_count 0: every enemy in
    range), k = at most k targets, None = undecided (SkillTargets hand-over, mixed or no row).
    at: the damage clip's root time; hit checks within 0.01 s are preferred (CODE_B B04 grouping)."""
    col = 'action_timeline' if kind == '20' else 'chain_timeline'
    e = _first(i, col, kind)
    if e is None:
        return None
    top = 'ActionSkill' if kind == '20' else 'ChainSkill'
    rows = [h for h in _json(value(i, 'hit_checks') or '[]')
            if h.get('action_id') == e['action_id'] and h.get('clip_class') == 'HitCheckClip'
            and h.get('side') == 1 and h.get('status') in ALLOWED
            and (str(h.get('branch', '')) == '(공통)' or str(h.get('branch', '')).startswith(top))]
    if at is not None:
        near = [h for h in rows if abs(D(str(h['root_start'])) - D(str(at))) < D('0.01')]
        rows = near or rows
    rules = {(h.get('effective_count'), h.get('target_rule')) for h in rows}
    if rules == {(0, 'any')}:
        return 0
    counts = {c for c, _ in rules}
    if len(counts) == 1 and isinstance(next(iter(counts)), int) and next(iter(counts)) > 0:
        return next(iter(counts))
    return None


def damage_plan(i, kind, level, evaluate=None):
    """s38: per-hit (seconds, cls, damage %) of the selected path, from clip.csv at the skill level.

    Body hits only (root / Time / Speed); summon and unlinked candidates are left out as in s36.

    For units whose template has no attack row (フェルトゥーナ FC, ファリス 20·30): the DB clips are
    the 에셋 확인 source of both timing and coefficients. evaluate decides branch conditions at run
    time (crest spend/stack); unknown conditions are assumed met and recorded."""
    col = 'action_timeline' if kind == '20' else 'chain_timeline'
    e = _first(i, col, kind)
    if e is None or _motion_status(e) is None:
        return ()
    owners = _parent_map(e)
    flat = []
    for b in _branches(e):
        if b.get('status', '에셋 확인') not in ALLOWED:
            continue
        up = (b.get('parent') or {}).get('owner')
        for ev in b['events']:
            if (not str(ev.get('event_kind', '')).startswith(DAMAGE) or ev.get('context_mask') != 'candidate'
                    or ev.get('branch_time') is None):
                continue
            t = D(str(ev['branch_time']))
            row = (t, 'root') if b.get('layer') == 'root' or up is None else (
                _arrival(owners, up, t) if up in owners else (t, 'open'))
            flat.append((row, _conditions(owners, b, ev, up), ev.get('owner')))
    dmg = _clip_damage()
    out = []
    for (t, cls), owner in _resolve(i, kind, flat, 's38', evaluate):
        if cls in ('summon', 'open'):  # s36 rule: summon/unlinked candidates carry no coefficient
            note((i, kind, cls), '소환체 실행 시각 미확인 · 팝업 즉시, 계수 연결 제외' if cls == 'summon'
                 else '부모 연결 미확인 · 팝업 즉시, 계수 연결 제외')
            continue
        d = dmg.get(owner)
        v = d.get(f'level{level}') if d else None
        if v is None:
            note((i, kind, 'damage', owner), f'clip 피해 계수 없음(level{level})', '실제 대체')
            continue
        out.append((t, cls, D(str(v))))
    return tuple(out)


@lru_cache(None)
def _recovery():
    """Index only playable contexts. anim20/48 duplicate the skill timelines."""
    return {r['owner']:r for r in _rows('clip.csv')
            if r['heal_type'] and r['status'] in ALLOWED and r['context_mask']=='candidate'
            and r['muted']=='0' and '/ctx' in r['owner']}


@lru_cache(None)
def _heal_events(i,kind):
    col = {'20':'action_timeline','30':'chain_timeline','special':'special_timeline'}[kind]
    e = _first(i,col,kind)
    if not _motion_status(e):
        return ()
    owners = _parent_map(e)
    flat = []
    for b in _branches(e):
        up = (b.get('parent') or {}).get('owner')
        for ev in b['events']:
            owner = ev.get('owner')
            if ev.get('event_kind')!='회복' or owner not in owners or owner not in _recovery():
                continue
            t = D(str(ev['branch_time']))
            if up:
                if up not in owners:
                    note((i,kind,owner),'회복 발사체 부모 미결')
                    continue
                t,cls = _arrival(owners,up,t)
                if cls=='speed':
                    note((i,kind,owner),'회복 발사체 비행 거리 미확인 · 비행 시간 0초 하한')
            flat.append((t,_conditions(owners,b,ev,up),owner))
    return tuple(flat)


@lru_cache(None)
def _heal_target(i,owner):
    receive = next(r for r in _json(value(i,'heal_targets')) if r['owner']==owner)
    if receive['clip_target']!=1:
        return receive
    # A skill list is inherited through HitTargets / SkillTargets. Retain the
    # last concrete search and the centre search for a secondary area.
    checks = [r for r in _json(value(i,'hit_checks')) if r['action_id']==receive['action_id']
              and r['side']==2 and r.get('target_rule') in ('any','lowest-HP','lowest-HP-ratio','highest-ATK')
              and r['status'] in ALLOWED and D(str(r['root_start']))<=D(str(receive['root_start']))]
    checks.sort(key=lambda r:D(str(r['root_start'])))
    if not checks:
        raise ValueError(f'회복 인계 대상 미결 {owner}')
    target = dict(checks[-1])
    if not target['effective_count'] and _recovery()[owner]['layer']=='secondary':
        target['center'] = next((r['target_rule'] for r in checks if r['effective_count']==1),None)
    # Keep the concrete search that precedes the projectile, separately from
    # its collision filter. An inherited SkillTargets list has no new search.
    if _recovery()[owner]['layer']=='secondary':
        launch = next((r for r in checks if r['effective_count']==1),None) if target.get('center') else target
        if launch and D(str(launch['root_start'])) < D(str(receive['root_start'])):
            target['launch'] = dict(launch)
    return target


def heal_plan(i,kind,level,evaluate=None):
    """Selected (offset, owner, target, type, stat source, ratio, cap, fixed points)."""
    for t,owner in _resolve(i,kind,_heal_events(i,kind),evaluate=evaluate):
        r = _recovery()[owner]
        key = 'level1' if r['param_type']=='0' else f'level{level}'
        typ,src,pct,cap,fixed = (json.loads(r[k])[key] for k in
                                 ('heal_type','stat_source','heal','heal_cap','fixed_heal'))
        yield t,owner,_heal_target(i,owner),typ,src,D(str(pct))/100,cap,fixed


def fire_times(i, kind):
    """Root fire events (search time, flight mode) — スティミア 4.05 s, Speed, delay 0."""
    col = 'action_timeline' if kind == '20' else 'chain_timeline'
    e = _first(i, col, kind)
    out = []
    for b in _branches(e):
        if b.get('layer') != 'root' or b.get('status', '에셋 확인') not in ALLOWED:
            continue
        for ev in b['events']:
            if ev.get('event_kind') == '발사' and ev.get('context_mask') == 'candidate':
                out.append((D(str(ev['branch_time'])), ev.get('flight_mode'),
                            D(str(ev.get('delay') or 0)), ev.get('landing_time')))
    return tuple(sorted(set(out)))


def effect_times(i, kind):
    """Root heal/buff times for actions without damage (e.g. ミルティーユ 4.45 s, ピコ 3.4167 s)."""
    col = 'action_timeline' if kind == '20' else 'chain_timeline'
    e = _first(i, col, kind)
    if e is None or _motion_status(e) is None:
        return (), False
    root, secondary = [], False
    for b in _branches(e):
        if b.get('status', '에셋 확인') not in ALLOWED:
            continue
        for ev in b['events']:
            if ev.get('event_kind') not in ('회복', '부여') or ev.get('context_mask') != 'candidate':
                continue
            if b.get('layer') == 'root':
                root.append(D(str(ev['branch_time'])))
            else:
                secondary = True
    return tuple(sorted(set(root))), secondary


def launch_hits(i, kind):
    """Secondary-layer hit times = fire time + child offset, flight/landing NOT added (README §3)."""
    col = 'action_timeline' if kind == '20' else 'chain_timeline'
    e = _first(i, col, kind)
    out = []
    for b in _branches(e):
        if b.get('layer') == 'secondary' and b.get('status', '에셋 확인') in ALLOWED:
            out.extend(D(str(t)) for t in b.get('hit_times') or [])
    return tuple(sorted(set(out)))


class Motion(tuple):
    __slots__ = ()

    def __new__(cls, animation, duration, clips):
        return tuple.__new__(cls, (animation, duration, clips))
    animation = property(lambda s: s[0])
    duration = property(lambda s: s[1])
    clips = property(lambda s: s[2])


def _clip_list(entry):
    clips = _times(entry, EFFECT_CLIPS)
    if not clips:
        clips = _times(entry, ('HitCheckClip', 'BuffSkillClip', 'HitBuffSkillClip'))
    return clips


def normal_motions(i):
    """{False: ordinary (anim 0 or 4), True: special (anim 48 / special context)}."""
    out = {}
    nm = _json(value(i, 'normal_motion') or '[]')
    for e in nm:
        a = e.get('animation_type')
        if a not in ('0', '4', '48'):
            continue
        m = e['motion'][0] if e.get('motion') else {}
        if m.get('status') not in ALLOWED or not m.get('duration'):
            continue
        key = a == '48'
        out[key] = Motion(int(a), D(m['duration']), _clip_list(e))
    if True not in out:
        sp = _first(i, 'special_timeline', 'special')
        m = _motion_status(sp)
        if m and m.get('own_tracks'):
            out[True] = Motion(48, D(m['own_tracks']), _clip_list(sp))
    return out


# ---------------------------------------------------------------- combo
def combo(i):
    """(base ratio, cap, decay ratio) or None per field."""
    base = value(i, 'combo_base_permille')
    cap = value(i, 'combo_cap')
    decay = value(i, 'combo_decay')
    return (D(base)/1000 if base not in (None, '') else None,
            int(cap) if cap not in (None, '') else None,
            D(decay) if decay not in (None, '') else None)


# ---------------------------------------------------------------- abilities (gauge.csv)
@lru_cache(None)
def _gauge():
    table = {}
    for r in _rows('gauge.csv'):
        if r['trigger'] != 'ability':
            continue
        key = (int(r['character_id']), int(r['effect_id']))
        table.setdefault(key, {})[(int(r['awakening']), int(r['level']))] = r
    return table


def ability(i, effect_id, awakening, level, field='direct'):
    """One ability value at the selected awakening tier and level.

    direct is ‰ of the gauge limit, mana is mana points. None if missing/not allowed/conflict."""
    rows = _gauge().get((i, effect_id))
    key = (i, effect_id, awakening, level, field)
    if not rows:
        note(key, 'gauge.csv 능력 행 없음')
        return None
    r = rows.get((awakening, level))
    if r is None:
        note(key, f'각성 {awakening} Lv{level} 행 없음(미해금)', '해당 없음')
        return None
    fs = json.loads(r['field_status']) if r['field_status'] else {}
    st = fs.get(field) or r['status']
    if r.get('conflict'):
        note(key, f"conflict {r['conflict'][:80]} · {r.get('conflict_status')}", '충돌')
        return None
    if st not in ALLOWED or r[field] in ('', None):
        note(key, f'{field}: {st if r[field] else "빈 값"}')
        return None
    return D(r[field])


def unlocked(i, effect_id, awakening):
    rows = _gauge().get((i, effect_id)) or {}
    return any(a == awakening for a, _ in rows)


@lru_cache(None)
def _chain_bonus():
    out = {}
    for r in _rows('chain_bonus.csv'):
        out.setdefault((int(r['character_id']), int(r['effect_id'])), []).append(r)
    return out


def chain_bonus(i, effect_id):
    return _chain_bonus().get((i, effect_id), [])


# ---------------------------------------------------------------- equipment
@lru_cache(None)
def equipment():
    out = {}
    for r in _rows('equipment.csv'):
        rules = json.loads(r['rules']) if r['rules'] else {}
        effects = json.loads(r['effects']) if r['effects'] else []
        out[r['name']] = dict(detail=int(r['detail_id']), rules=rules, effects=effects,
                              job=int(r['type_id'] or 0),family=next(iter(_json(r['families'])),None),
                              status=r['status'], missing=r['sim_missing'] == '1', slot=r['slot'])
    return out


def gear_hit(name):
    """s35 (review §1.2): first allowed damage clip of an equipment append-skill timeline.

    Returns (offset seconds, damage ratio) e.g. 深蝕の剣 (0.383333, 0.33), 深蝕の杖 (0.439054, 1.0)."""
    g = equipment().get(name)
    if not g or g['status'] not in ALLOWED:
        return None
    for e in g['effects']:
        for a in e.get('assets', []):
            for t in a.get('timeline', []):
                if t.get('damage_percent') is not None and t.get('status') in ALLOWED and not t.get('track_muted'):
                    return D(str(t['offset_s'])), D(str(t['damage_percent']))/100
    return None


@lru_cache(None)
def append_hit(name):
    """Damage clip and its final HitCheck. The initial check only sets the anchor."""
    g = equipment()[name]
    t, ratio = gear_hit(name)
    checks = [c for a in g['effects'][0]['assets'] for c in a.get('timeline',())
              if 'skill_target' in c and not c['track_muted'] and c['status'] in ALLOWED]
    return t, ratio, checks[-1]['skill_target'], checks[-1]['levels']['_default']['targetCount']


def gear_rule(name, key, default=None):
    """A reviewed equipment rule (equip_check + REVIEW, 코드 검수 완료)."""
    g = equipment().get(name)
    if g is None or g['status'] not in ALLOWED:
        note(('equipment', name, key), 'equipment 행 없음 또는 미확인')
        return default
    return g['rules'].get(key, default)


def gear_buff(name, index=0):
    """(value_ratio or count, end seconds or None) of the first ParameterBuff, asset status only."""
    g = equipment().get(name)
    if g is None:
        return None
    for eff in g['effects']:
        for a in eff.get('assets', []):
            if a.get('kind') != 'AbilitySubAsset_AbilityEffect_ParameterBuff' or a.get('status') not in ALLOWED:
                continue
            level = next(v for k, v in a['payload'].items() if k.startswith('_level') and k != '_levelType')
            buffs = level.get('_buffs') or []
            if len(buffs) <= index:
                continue
            b = buffs[index]
            end = level.get('_endSituation') or {}
            seconds = D(end['value'])/1000 if end.get('situation') == 7 else None
            v = b.get('value_ratio', b.get('value'))
            return D(str(v)), seconds, b.get('mode'), b.get('limit_permille')
    return None


def missing_equipment():
    return sorted((g['detail'], name, g['slot']) for name, g in equipment().items() if g['missing'])
