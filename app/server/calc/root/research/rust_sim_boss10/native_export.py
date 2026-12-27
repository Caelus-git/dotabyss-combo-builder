"""Plain-data export of the ON simulator inputs for the Rust port. The reference modules must be importable.

Every table comes from the reference code itself (compile_plan, sequence, skill_plan, subscription, assign, validate,
Equipment.bind_equipment, waves.schedule), so a data or compiler change needs no change here.
Anything the Rust side does not implement raises Refused, and the caller falls back to Python.
"""
import json
from collections import Counter, defaultdict
from decimal import Decimal as D
from struct import pack
from types import SimpleNamespace

import boss_scenario as bs
import buff_policy
import burn
import combat
import crystal
import fc_place
import ledger
import sp46
import spatial
import status_effects
import tab_walk
import waves
from asset_times import GEM_DURATION
from clip_dispatch import Dispatch, Op, boxes, execute_count, flying_clips, sequence
from db_clips import normal_data
from db_contract import StateEvents, end_window, enemy_attack, pre_battle, validate
from db_engine import Simulation
try:
    import incoming  # S6D A7 and later
    from boss_buffs import FAITH, table
except ModuleNotFoundError:
    incoming = None
try:
    import bond
    import main_rules
    import boss_tab
except ModuleNotFoundError:
    boss_tab = None
from db_geometry import snapshot
from effect_ir import COND, IMPACT, PASSION, STACKS, UP, Channels
from action_plan import compile_plan
from gear_runtime import Equipment, assign
from inputs import number
from listeners import handles, subscription
from profiles import LANES, bind, chain_eligibility, eligibility, require
from skill_plan import skill_plan
from skill_runtime import WIND_COMBO, crystal_hits
from observed_rewards import CRIT, HUMENA, SOURCE, STAFF
from summons import Summon

FORMAT = 1


class Refused(Exception):
    """unsupported: reason"""


def need(ok, *why):
    if not ok:
        raise Refused(': '.join(map(str, why)))


# ---- wire format: tagged little-endian values -------------------------------------------------

def enc(v, out):
    t = type(v)
    if v is None:
        out.append(b'N')
    elif t is bool or t is int:
        need(-2**63 <= v < 2**63, 'integer range', v)
        out.append(pack('<cq', b'i', v))
    elif t is str:
        b = v.encode('utf-8')
        out.append(pack('<cI', b's', len(b)))
        out.append(b)
    elif isinstance(v, float):
        out.append(pack('<cd', b'f', v))
    elif t is D:
        enc(str(v), out)
    elif t in (tuple, list):
        out.append(pack('<cI', b'l', len(v)))
        for x in v:
            enc(x, out)
    else:
        raise Refused(f'unsupported: export type {t.__name__}')


def blob(v):
    out = []
    enc(v, out)
    return b''.join(out)


def integer(v, *why):
    need(type(v) is int, 'integer expected', *why, v)
    return v


def dec(v):
    return str(number(v)) if type(v) is not D else str(v)


# ---- shared context ----------------------------------------------------------------------------

def enemy(e, db):
    b = spatial.body(e, db)
    row = db['enemies'].get(str(e))
    speed, attack = (row[1], row[2]) if row else (None, None)
    return e, tuple(b[:3]), tuple(b[3]) if b[3] else None, 3000 if row is None else speed, 0 if row is None else attack, \
        str(row[0] if row else '').startswith('2008'), str(row[0] if row else '')[:4] in spatial.STAY, \
        bool(spatial.aerial()['minions'].get(str(row[0] if row else ''), 1))  # spatial.flying, stays, misses_fliers


def context():
    g = snapshot()
    patterns = []
    for name in sp46.PATTERNS:
        d = g.data[name]
        patterns.append((name, d['instance'], tuple((int(k), tuple(v)) for k, v in d['commands'].items()),
                         tuple((m[0], tuple(m[1]), m[2], m[3], tuple(m[4])) for m in g.moves[name]),
                         tuple(status_effects.resistance(name)), tuple(status_effects.resistance(name, True))))
    ids = sorted({e for p in patterns for _, r in p[2] for e in r} | {p[1] for p in patterns} |
                 {e for r in main_rules.table()['start_group'].values() for e in r})
    enemies = [enemy(e, g.db) for e in ids]
    def box(owner):
        b = boxes()[owner]
        return tuple(b[4:8])
    policy = ([k for k in buff_policy.POLICY if k in buff_policy.HIGHER], [k for k in buff_policy.POLICY if k in buff_policy.ADDITIVE],
              sorted(buff_policy.UNIQUE), sorted(buff_policy.DEBUFFS),
              [(k, dict(allow=0, higher=1, latest=2)[v]) for k, v in status_effects.STRATEGY.items()])
    need(STACKS == (10000001, 10000002, 1000001, 1000002, 1000003, 1000004, 1000005), 'stack codes')
    need(status_effects.STATUS_BASE == (0, 1010, 1020, 1040, 1030, 1050, 1060), 'status codes')
    need((spatial.SETUP_X, spatial.BOSS, sp46.SOUL) == (3.0, (6.5, 1.5), 220460402), 'spatial constants')
    return (FORMAT, policy, patterns, enemies, tuple(spatial.SET), tuple(spatial.SUMMON), sp46.FAITH, sp46.METEOR, sp46.SHOWER,
            box('1300014/ctx0/3102'), box('1300014/ctx0/3104'), (dec(ledger.CHAIN_WAIT), dec(ledger.LAST_WAIT)),
            tuple(ledger.CRYSTAL_TIMES), None if incoming is None else enemy_attacks())


# Target rules that sp46 or boss_buffs.BossScript run themselves.
SCRIPTED = {'ice', 'integration', 'resonance', 'pulsation'}


def at(v):
    return dec(D(str(v)))


def blow(h):
    need(h['who'] in incoming.AIMED | SCRIPTED | incoming.STATES, 'enemy target rule', h['who'])
    strange = set(h)-incoming.PLAIN-incoming.LAID
    need(not strange, 'state of a boss attack', sorted(strange))
    return (at(h['t']), h['who'], integer(h['rate']), integer(h.get('n', 1)),
            integer(h.get('k', 0)), float(h.get('reach', 0)), float(h['splash']) if 'splash' in h else None, integer(h.get('ice', 0)),
            integer(h['faith']) if 'faith' in h else None, 'res' in h, integer(h.get('heal', 0)), float(h.get('width', 0)),
            integer(h.get('hungry', 0)), integer(h.get('hunger', 0)), integer(h.get('gospel', 0)),
            tuple(map(integer, h['burn'])) if 'burn' in h else None, integer(h.get('satiety', 0)))


def raid(name, more=()):
    """Actions and scripts of one boss. more: names that only the lists of the boss tab use, they have no hits."""
    t = table()
    b = t['boss'][name]
    def step(r):
        return (r[0], *r[1:-1], at(r[-1])) if len(r) > 1 else tuple(r)
    acts = {k.split('/')[1]: (at(a['length']), tuple(map(blow, a['hits'])), True) for k, a in t['actions'].items() if k.split('/')[0] == name}
    acts = tuple((k, *v) for k, v in ({k: ('0', (), False) for k in more} | acts).items())
    scripts = tuple(tuple(tuple(map(step, t['scripts'][f'{name}/{phase}'][part])) for part in ('first', 'loop')) for phase in (1, 2))
    return integer(b['crit']), integer(b['crit_damage']), tuple(map(at, b['interval'])), acts, scripts


def raider(k, a):
    return (int(k), at(a['length']), at(a['interval']), integer(a['crit']), integer(a['crit_damage']), a['who'],
            tuple((at(x), integer(r)) for x, r in a['hits']), integer(a['combo']), str(a['asset'])[:4] in incoming.HEALERS,
            integer(a['attack']), (lambda x: x and tuple(str(D(v)) for v in x))(incoming.HEALS.get(str(a['asset'])[:4])))


def enemy_attacks():
    """incoming.json as the port reads it: the action lists of the bosses, the attacks of the adds, losses, blessing by faith."""
    return (tuple((name, raid(name)) for name in sp46.PATTERNS), tuple(raider(k, a) for k, a in table()['adds'].items()),
            (incoming.BURN, incoming.HUNGER, incoming.BLIZZARD), tuple(FAITH))


# ---- one boss of the boss tab --------------------------------------------------------------------

def tab_step(r):
    """One row of an action list, see boss_tab.BossTab.step."""
    kind, *x = r
    if kind == 'pick':
        return kind, tuple(map(tab_step, x[0]))
    if kind == 'skill':
        return kind, x[0], at(x[1])
    if kind == 'unless_adds':
        return kind, x[0], at(x[1]), integer(x[2])
    if kind == 'pose':
        return kind, at(x[1])
    if kind == 'down':
        return 'pose', at(x[0])
    if kind == 'move':
        return kind, at(x[0]), float(x[0]), float(x[1])
    if kind == 'summon':
        cmd, how, r, delay = x
        return kind, integer(cmd), how, None if r in (None, 'faith') else integer(r), r == 'faith', at(delay) if delay else None  # no delay: made at once, not queued
    if kind == 'pause_normal':
        return kind, at(10**6 if x[0] is None else x[0])
    if kind == 'nightmare':
        return kind, integer(x[0])
    if kind in ('appeal', 'meteor'):
        need(x[0] in ('A', 'B') if kind == 'appeal' else type(x[0]) is bool, 'step argument', kind, x[0])
        return kind, x[0] in ('A', True)
    if kind == 'resonate':
        return kind, integer(x[0]), at(x[1])
    if kind in ('wait', 'charge', 'hibernate', 'predation', 'burn', 'pulse', 'absorb'):
        return kind, at(x[0])
    need(kind == 'assault_skill' or kind in ('resume_normal', 'faith') and not x, 'step', kind)
    return kind,


def tab_actions(rows):
    for r in rows:
        if r[0] == 'pick':
            yield from tab_actions(r[1])
        elif r[0] in ('skill', 'unless_adds'):
            yield r[1]


def tab_hand(s):
    need(s.tab_hand == '' or s.tab_hand == ('auto' if s.mode == 'idle' else 'save'), 'tab_hand', s.tab_hand, s.mode)
    return s.tab_hand, (boss_tab.SAVE, boss_tab.FULL)


def start_places(p, group):
    """BossTab.place and MainRules.place for the group of the start."""
    for j, enemy in enumerate(group):
        yield integer(enemy), float(p['x']+p['step']*j), float(p['z'][j % len(p['z'])])


def walk_blob(s, ids):
    if not s.tab_walk:
        return None
    w = tab_walk
    need(set(w.GAIN) == {0, 'special', 20, 30}, 'threat', w.GAIN)
    return (at(w.EVERY), float(w.EDGE), float(w.FALL), *(float(w.GAIN[k]) for k in (0, 'special', 20, 30)),
            tuple(m and (at(m[0]), *map(float, m[1:])) for m in map(w.MOVES.get, ids)))


def tab_blob(s, pattern, ids=()):
    """boss_tab.json for one boss as the fight uses it, without the parts that Scenario.boss_tab leaves out."""
    b, v, g = boss_tab.boss_data(pattern, s.boss_level), boss_tab.values(pattern, s.boss_level), boss_tab.tab_geometry(snapshot(), pattern, s.boss_level)
    off = set(s.boss_tab if type(s.boss_tab) is tuple else ())
    if 'facilities' in off:
        off |= {'statue', 'tune', 'trap'}
    placed = [k for k in v['facilities'] if k not in off]
    need(set(placed) <= {'statue', 'tune', 'trap'}, 'facility', placed)
    def part(name, build):
        return build(v[name]) if name in v and name not in off else None
    def element(enemy):
        if 'element' in off:
            return ((False, 0.),)*6
        return tuple((bool(w), float(r)) for w, r in (boss_tab.element_factor(pattern, enemy, e, s.boss_level) for e in range(1, 7)))
    def verdict(key, seconds=True):
        return lambda x: (at(x['at']), integer(x.get('charge', 0)), integer(x['targets']), tuple(map(integer, x[key])),
                          tuple(map(at, x['seconds'])) if seconds else ('0',)*6)
    lists = tuple(tuple(map(tab_step, b['scripts'][name].get(k, ()))) for name in ('assault', 'broken') for k in ('first', 'loop'))
    d = g.data[pattern]
    resist = tuple(map(integer, boss_tab.resist(pattern, s.boss_level)))
    scale = lambda x: int(x*v['attack_scale'])
    level = lambda name: tuple((scale(a), integer(d), float(e), at(e)) for a, d, e in zip(
        *((*v[k][:3], v['assault_'+k]) for k in ('attack', 'defense', 'interval'))))
    code, cut, seconds = v['entry_cut']
    grow = None if 'growth' in off else v.get('summon_ratio')
    ratios = tuple(map(integer, grow['ratio'])) if grow else ()
    need(not grow or ratios and grow['by'] in ('resonance', 'faith'), 'summon ratio', grow)
    def numbers(x):  # its own row, then the row of every level of the summon skill
        for k in (1000, *ratios):
            y = {q: integer(x[q])*k//1000 for q in boss_tab.GROWS}
            yield y['hp'], scale(y['attack']), y['defense'], y['crit'], y['crit_damage'], y['combo']
    adds = tuple((int(k), raider(k, x), tuple(numbers(x)), tuple(x['ailment_resist']),
                  boss_tab.weak_mask(x['element_weak']), element(int(k)),
                  integer(x['drop_energy']) if getattr(s, 'kill_mana', False) else 0) for k, x in b['adds'].items())
    return (sp46.PATTERNS.index(pattern),
            (pattern, d['instance'], tuple((int(k), tuple(r)) for k, r in d['commands'].items()),
             tuple((m[0], tuple(m[1]), m[2], m[3], tuple(m[4])) for m in g.moves[pattern]), resist, resist),
            raid(pattern, tuple(tab_actions([r for rows in lists for r in rows]))),
            tuple(enemy(e, g.db) for e in (b['instance'], *map(int, b['adds']))), adds,
            (boss_tab.weak_mask(v['element_weak']), element(None)), level('stages'),
            (integer(v['line_hp']), integer(v['assault_hp']), v['line_hp']*(1000-v['break_damage'])//1000),
            (v.get('start_faith', 0), b['soul']['v'] if 'soul' in b else -1, v.get('breath_ice', 0), v['tune_resist'] if 'tune' in placed else 0,
             v['frozen_speed'], v['boss_crit'], v['crit_damage'], v['satiety_crit'], 0 if 'satiety' in off else v['satiety_interval'],
             v['absorb_taken'], v['absorb_crit'], v['absorb_crit_damage']),
            (code, cut, at(seconds), v.get('entry_hellfire') or 0, v.get('entry_resonance') or 0,
             tuple(v['entry_burn']) if v.get('entry_burn') else None),
            (integer(v['break_orbs'][0]), at(v['break_orbs'][1]), at(v['break_orb_delay'])),
            (part('barrier', lambda x: (x['hp'], at(x['seconds']), at(x['down']), at(x['length']), x['resonance'], x['max_hp'])),
             None if 'mana' in off else part('heart', lambda x: (at(x['count']), at(x['absorb']), at(x['delay']), x['base'])),
             part('dread', verdict('chance')), part('sinner', verdict('cut')), part('fanatic', verdict('drain', False)),
             part('grace', lambda x: (at(x['at']), at(x['length']), at(x['replaces']))),
             part('appeal', lambda x: (at(x['at']), x['code'], x['v'], at(x['seconds']))),
             part('stardust', lambda x: (at(x['at']), x['up'], at(x['seconds']))),
             part('cure', lambda x: (at(x['at']), x['heal'], x['burning'], x['crest'])),
             part('stars', lambda x: (x['cut'], at(x['seconds']))), part('shower', lambda x: (x['cut'], at(x['seconds']))),
             (v['beta']['per'], at(v['beta']['delay'])) if 'beta' in v else None,
             (at(v['hibernation']['every']), v['hibernation']['heal'], v['hibernation']['ice']),
             (float(v['statue']['power']), float(v['statue']['ratio']), at(v['statue']['every']), float(v['statue']['spread']))
             if 'statue' in placed else None,
             tuple([v['trap']['chance'], *(at(v['trap'][k]) for k in ('seconds', 'repair', 'ready'))]) if 'trap' in placed else None),
            lists, tab_hand(s), () if 'group' in off else tuple(start_places(v['start_place'], v['start_group'])),
            (integer(grow['cmd']), grow['by'] == 'resonance', len(ratios)) if grow else None, walk_blob(s, ids), getattr(s, 'late_death', ''),
            (tuple(v['jam_skills']), integer(v['jam_charm'])) if getattr(s, 'jam', False) else None)


def tab_goal(pattern, level=None):
    """boss_tab.finish: HP up to the break, HP of line 3 after it."""
    v = boss_tab.values(pattern, level)
    return 2*v['line_hp']+v['assault_hp'], v['line_hp']*(1000-v['break_damage'])//1000


# ---- rules of both tabs ----------------------------------------------------------------------------

def steps_blob(p, profiles, walk):
    """fc_place.walk and most_hated: the numbers of the walk, by member the ranges of 0, 48 and 20 and what cannot choose a flying enemy."""
    f, table = fc_place, fc_place.normal_ranges()
    weapon = {a.id: str(a.weapon) for a in profiles}
    def range_(r):
        return r and (r[0], *map(float, r[1:5]))
    return (f.WALK_SPEED, f.WALK_STEP, f.WALK_LEFT, f.START_RATIO, f.RIGHT_EDGE,
            tuple(tuple((range_(r), key in table['ground_only']) for r, key in (
                (table['normal'].get(weapon[i]), weapon[i]), (table['special'].get(str(i)), f'{i}/48'), (f.ranges().get(f'{i}/20'), f'{i}/20')))
                  for i in p.ids),
            f.WALK_PAUSE, f.LINE, walk, tuple(i in spatial.FLYERS for i in p.ids))


def rules_blob(p, s, patterned, gains, profiles, pattern=None):
    need(set(s.foe_rules) <= set(FOES), 'foe_rules', s.foe_rules)
    need(set(s.cast_safe) <= {'skill', 'dot', 'state'}, 'cast_safe', s.cast_safe)
    need(set(s.hit_rules) <= {'crit', 'order', 'lane'}, 'hit_rules', s.hit_rules)
    need(set(s.aim_rules) <= {'clip_box', 'ally_box', 'far_adds', 'late_branch', 'near_once', 'member_hate', 'newborn', 'last_two', 'sniper', 'flyer', 'add_heal', 'plant_box', 'aerial', 'cut_first', 'search_all', 'flight', 'fly_hate', 'servants'}, 'aim_rules', s.aim_rules)
    main = None
    if patterned and not s.boss_tab and main_rules.switches(s):
        t = main_rules.table()
        heart = t['heart']
        main = (tuple((name, tuple(start_places(t['start_place'], g))) for name, g in t['start_group'].items()) if s.main_group else (),
                s.late_death, tuple((int(k), integer(v)) for k, v in t['drop_energy'].items()) if s.kill_mana else None,
                ((at(heart['count']), at(heart['absorb']), at(heart['delay']), heart['base']),
                 tuple(at(x+heart['count']) for x in main_rules.HEART)) if s.main_heart else None,
                s.add_seat, walk_blob(s, p.ids))
    return (tuple(k in s.cast_safe for k in ('skill', 'dot', 'state')), tuple(k in s.hit_rules for k in ('crit', 'order', 'lane')), s.heal_atk,
            tuple((integer(gains[i][0]), integer(gains[i][2])) for i in p.ids) if gains else (), main,
            ('clip_box' in s.aim_rules, 'ally_box' in s.aim_rules,
             (spatial.FAR, .5*(1-spatial.START), None, spatial.INTO_SPEED, dec(D(str(spatial.EDGE_TIME))), spatial.RISE) if 'far_adds' in s.aim_rules else None,
             'late_branch' in s.aim_rules, 'near_once' in s.aim_rules,
             (float(incoming.ADD_THREAT), float(incoming.BOSS_THREAT)) if 'member_hate' in s.aim_rules else None,
             'newborn' in s.aim_rules, 'last_two' in s.aim_rules, incoming.HEAL_REACH, 'sniper' in s.aim_rules,
             tuple(i in spatial.FLYERS for i in p.ids) if 'flyer' in s.aim_rules else None, steps_blob(p, profiles, 'hate_walk' in s.aim_rules) if 'hate_first' in s.aim_rules else None,
             (float(spatial.FAR), (1-spatial.START)/2*spatial.FAR) if 'add_heal' in s.aim_rules else None,
             tuple(map(float, boxes()['1300019/ctx0/4666'][4:8])) if 'plant_box' in s.aim_rules else None,
             spatial.INTO_SPEED, aerial_blob(p) if 'aerial' in s.aim_rules else None, spatial.RIGHT_EDGE,
             'cut_first' in s.aim_rules, 'search_all' in s.aim_rules, 'flight' in s.aim_rules,
             tuple(i in spatial.FLYERS for i in p.ids) if 'fly_hate' in s.aim_rules else None, 'servants' in s.aim_rules),
            10 if s.crest_stats else 0, burn_blob(s, pattern) if s.burn_hurt and patterned else None, tuple(k in s.foe_rules for k in FOES))


FOES = ('stone', 'weaken', 'frozen', 'loss', 'star', 'hp_link', 'statue', 'taunt')
KINDS = ('빙하', '기아', '천사', '연옥', '혜성', '복음')  # Sim.kind


def burn_blob(s, pattern):
    """burn.Burn.burn_points of the body for every kind of boss. A card of the boss tab has one, so all have its value."""
    if s.boss_tab:
        hp, flag = boss_tab.values(pattern, s.boss_level)['line_hp'], s.burn_hurt == 'low' or pattern not in burn.FREE
        return (integer(burn.points(hp, flag)),)*len(KINDS)
    return tuple(integer(burn.points(burn.LINE[k], s.burn_hurt == 'low' or k not in burn.FREE)) for k in KINDS)


def aerial_blob(p):
    t = spatial.aerial()['actions']
    fly, sink, ground = spatial.FLY, spatial.SINK, spatial.GROUND
    reach = tuple(tuple(bool(t.get(str(i), {}).get(k, 1)) for k in ('0', '48', '20', '30')) for i in p.ids)
    own = spatial.aerial()['search']  # of a skill or chain with a search of its own
    look = tuple((*r[:2], *(bool(own.get(str(i), {}).get(k, v)) for k, v in zip(('20', '30'), r[2:]))) for i, r in zip(p.ids, reach))
    return (look, tuple(i in spatial.FLYERS for i in p.ids),
            (fly, sink, ground, spatial.HIGH, spatial.RISE_LOW), tuple(dec(D(str(round(x, 6)))) for x in (sink, ground, sink, fly)), reach)


# ---- one profile ---------------------------------------------------------------------------------

def before(s, pattern):
    """None: the reference refuses this pattern, so the native fight refuses it too."""
    try:
        return dec(pre_battle(s, pattern))
    except ValueError:
        return None


def flight(op, mode):
    """(0, ()) thrown, (1, ()) at its target at once, (2 or 3, children that fly with the box): clip_dispatch.sweep, the part that never changes.
    2 = the first contact is the only one, 3 = each body once."""
    still, moving = flying_clips()
    if op.owner in still:
        return 1, ()
    clips = tuple(k for k, c in enumerate(op.children) if c.owner in moving)
    check = next((op.children[k] for k in clips if op.children[k].kind == '검사'), None)
    damage = next((op.children[k] for k in clips if op.children[k].kind.startswith('피해')), None)
    if mode != 'Speed' or not check or not damage or check.target[:3] != (0, 1, 0):
        return 0, ()
    need(check.owner in boxes(), 'a flying box without a size')
    return 3 if execute_count(damage.owner) else 2, clips


def operation(op, skill):
    k, v = op.kind, op.value
    need(not any(isinstance(x, bool) for x in op.target), 'target bool')
    if k == '검사':
        b = boxes().get(op.owner)
        v = tuple(b[4:9]) if b else None
    elif k == '발사':
        mode, delay, amount, missing, count, spacing = v
        v = (mode == 'Time', delay, amount, None if not missing else (float(missing[0]), float(missing[1]), repr(('offset', missing))),
             integer(count), float(spacing), *flight(op, mode))
    elif k in ('피해', '피해(흡수)', '피해(분산)'):
        raw, enhance, drain = v
        need(not skill or all(type(m) is int for m, _ in enhance), 'enhance mask')
        v = (float(raw), dec(raw), tuple((m, float(x)) for m, x in enhance) if skill else (), integer(drain, 'drain'))
    elif k in ('부여', '일회부여'):
        v = (integer(v[0]), integer(v[1], 'buff value'), v[2], integer(v[3], 'buff limit'))
    elif k == '회복':
        kind, source, rate, cap, fixed = v
        v = (integer(kind), integer(source), float(rate), integer(cap, 'heal cap'), integer(fixed, 'fixed heal'))
    elif k == '배리어':
        v = (integer(v[0]), integer(v[1]), v[2])
    elif k == '상태이상':
        v = (integer(v[0]), integer(v[1]), v[2])
    elif k == 'DoT':
        v = (integer(v[0]), integer(v[1]), v[2], v[3])
    elif k == '피해(스택연동)' or k == '문장분배':
        v = tuple(integer(x) for x in v)
    elif k == '충전(게이지)' or k == '해제':
        v = (integer(v[0]),)
    elif k == '충전(마나)':
        v = (dec(v[0]),)
    elif k == '소환':
        need(type(v) is Summon, 'summon')
        hits = (v.hits[0], repr(v.hits[0]), v.hits[1], v.hits[2], float(v.hits[3])) if v.hits else None
        shot = tuple(map(dec, v.projectile[:4])) + (float(v.projectile[4]),) if v.projectile else None
        v = (v.life, integer(v.ratio), (float(v.offset[0]), float(v.offset[1])), hits, shot, tuple(map(float, v.aim)), v.mirror)
    elif k == '부활':
        v = (integer(json.loads(v[0])['recover']['fixedValue']),)
    elif k == '상태이상해제':
        v = (integer(json.loads(v[0])['bySpecified']['conditionType']),)
    elif k == '채굴신호':
        v = ()
    else:
        raise Refused(f'unsupported: operation {k}')
    if skill:
        cond = tuple((gate, k2 if gate != 'lane' else LANES.index(k2), n, bool(want)) for gate, k2, n, want in op.condition)
        need(all(c[0] in ('lane', 'BuffSpend', 'HasBuffStack', 'HasBuff') for c in cond), 'condition')
    elif not op.condition:
        cond = ()
    elif op.condition == ('crit',):
        cond = (('crit', 0, 0, True),)
    else:
        code, n, positive = op.condition
        cond = (('stack', code, n, bool(positive)),)
    return (k, op.owner, repr(op.owner), repr(op.key), op.offset, cond, search(op.target), v,
            tuple(operation(c, skill) for c in op.children), op.owner in spatial.aerial()['clips'])


def search(t):
    if not t:
        return None
    need(len(t) == 12, 'target shape')
    return tuple(t[:11]) + (tuple(t[11]),)


def destination(dst):
    if not dst:
        return ('none',)
    need(dst[0] in ('self', 'recipient', 'assigned', 'enemy', 'friends'), 'destination', dst[0])
    if dst[0] == 'enemy':
        return ('enemy', tuple(dst[1]))
    if dst[0] == 'friends':
        return ('friends', *map(int, dst[1:5]))
    return (dst[0],)


def code_of(k):
    """Filtered damage bonuses (41, flag slot, mask) keep their own channel."""
    return tuple(k) if type(k) is tuple else (k,)


def scale_of(n):
    if not n.scale:
        return None
    if n.scale[0] == 'hp':
        return ('hp', *(float(integer(x)) for x in n.scale[1:]))
    if n.scale[0] == 'stack':
        return ('stack', integer(n.scale[1]))
    need(n.scale[0] == 'party', 'scale')
    return ('party', *map(int, n.scale[1:]))


def conditions_of(n):
    for c in n.conditions:
        need(c[0] in COND, 'node condition', c[0])
    return tuple((c[0], *map(integer, c[1:])) for c in n.conditions)


RULES = {'ActionSkillRestriction': (), 'ChainSkillRestriction': ('_buffType', '_requiredStackCount'),
         'ManaCrystalLevelUp': ('_levelUpValue',),
         'CrestRequirementReduction': ('_targetCrestBuffType', '_includeSelf', '_reductionAmount')}


def node(n):
    outs = []
    built_in = n.trigger == ('BuiltIn',)
    for k, v in n.outputs:
        if built_in and k in UP:
            continue  # part of the party parameters, see card_blob
        if k == 'mana':
            outs.append(('mana', dec(v)))
        elif k == 'charge':
            outs.append(('charge', integer(v)))
        elif isinstance(k, str):
            need(k in RULES, 'rule', k)
            d = dict(v)
            outs.append(('rule', tuple(RULES).index(k), tuple(int(d[f]) for f in RULES[k])))
        else:
            outs.append(('value', code_of(k), integer(v, 'channel value')))
    # A built-in ability never passes the battle executor, so its probability is never read.
    p = 1000 if built_in else integer(n.probability[0]) if len(n.probability) == 1 else None
    need(p is not None, 'node probability')
    return (repr(n.key), n.effect, p, destination(n.target), tuple(outs), scale_of(n), conditions_of(n), n.period, n.duration, built_in)


def listener(n, g, dst, outputs, topic):
    outs = []
    for k, v, duration, cap in outputs:
        if k == 'append':
            delay, rate, order, count, width, depth = v
            outs.append(('append', delay, float(rate), order, count, float(width), float(depth)))
        elif k == 'charge':
            outs.append(('charge', integer(v)))
        elif k == 'Revive':
            outs.append(('Revive', integer(v['_fixedValue']), dec(v['_invincibleTime'])))
        elif k == 'RecoverHp':
            outs.append(('RecoverHp', v['_healType'], v['_statusSourceType'], float(v['_ratePerMille']/10), integer(v['_maxHeal']),
                         integer(v['_fixedValue'])))
        else:
            outs.append(('buff', integer(k), integer(v, 'listener value'), dec(duration), integer(cap, 'listener cap')))
    if topic == 'OtherAllyActivateActionSkill':
        need('_includeActionSkill' in g and '_includeChainSkill' in g, 'gate field')
    for t, f in (('AllyReceiveAbnormal', '_abnormalType'), ('BelowHp', '_hpThreshold'), ('NormalAttackCount', '_skillTypeFlag'),
                 ('Duration', '_milliSec'), ('ActivateForceChainAssignedOnlyOnStart', '_stackCount'),
                 ('ActivateForceChainAssignedOnlyOnStart', '_buffType')):
        need(topic != t or f in g, 'gate field', f)
    p, = n.probability
    def get(f, default=0):
        return int(g.get(f, default))
    gate = (g['limit'], tuple(tuple(c) for c in g['costs']), g['every'], g['random'], g['search'], get('_includeActionSkill'),
            get('_includeChainSkill'), get('_includeSelf'), g.get('_buffType'), get('_stackCount'), get('_abnormalType'),
            get('_excludeSelf'), get('_threshold'), tuple(g.get('_excludeAbilityEffectIds', ())), get('_specifyBuffType'),
            get('_criticalOnly'), get('_hpThreshold'), get('_skillTypeFlag'), get('_milliSec'), g.get('linked'))
    need(g['search'] in (0, 1, 2, 11), 'listener search')
    owner = str(n.key)
    return (topic, n.kind, repr(n.key), owner, repr(owner), n.effect, integer(p), gate, destination(dst), tuple(outs))


def cursor(a):
    def branch(b):
        c = b.condition
        if a.mode == 'OnceChange' and c:
            c = (c[0], 0, 0, 0, dec(c[1]))
        elif a.mode == 'AlwaysChange' and c:
            c = (*map(integer, c), None)
        else:
            c = ()
        return (b.steps, b.limit, b.code, b.cost, b.fallback == 'N', c)
    need(a.mode in ('', 'AlwaysChange', 'OnceChange'), 'cursor mode', a.mode)
    return (a.mode, bool(a.source), a.duration, a.special_duration, a.interval, a.special_interval, a.wait, tuple(a.combo),
            branch(a.default), tuple(branch(b) for b in a.choices), bool(a.context), bool(a.special), a.context.endswith('/anim4'),
            a.context, a.special)


def profile_blob(p, geometry):
    a = compile_plan(p)
    normal = tuple(operation(o, False) for o in sequence(p, a.context)[0])
    special = tuple(operation(o, False) for o in sequence(p, a.special)[0]) if a.special else ()
    skills = []
    for kind in (20, 30):
        s = skill_plan(p, kind)
        skills.append(None if not s else (s.context, s.prep, s.body, search(s.search), tuple(operation(o, True) for o in s.roots),
                                          tuple(tuple(c) for c in s.costs), bool(s.requires_empty),
                                          any(o.kind == '해제' and o.value == (170,) for o in s.roots)))
    nodes, subs = [], []
    for slot in p.slots:
        for n in slot.links:
            if n.status == 'supported' and not n.join:
                nodes.append(node(n))
            if handles(n):
                try:
                    spec = subscription(n)
                except (KeyError, ValueError, TypeError):
                    continue  # the reference lists it as an issue and never registers it
                subs.append(listener(n, *spec, n.trigger[0]))
    rules = []
    for mode in (0, 48, 20, 30):
        r = geometry.skills.get((p.id, mode), {})
        hit = r.get('hit')
        rules.append((tuple(hit[4:9]) if hit and len(hit) >= 9 else None, float(r.get('reach', (0, 1))[1] or 1)))
    return (p.id, tuple(getattr(p, f) for f in ('atk', 'defence', 'hp', 'crit', 'crit_damage', 'dodge', 'element', 'row', 'weapon',
                                                'union', 'crest')),
            normal_data().get(p.id), tuple(chain_eligibility(p, lane) for lane in LANES), cursor(a), normal, special, skills, nodes,
            subs, rules)


class Parameters(Channels):
    """The reference's own party parameters. Battle channels are rebuilt in Rust, so nothing is merged here."""
    def refresh(self):
        pass


INSTALLED = SimpleNamespace(chance=lambda *a: True)


# ---- one party on one card -----------------------------------------------------------------------

def dodge_rewards(p, s):
    """observed_rewards.reward / observed, resolved for this profile and these scenario switches."""
    def stack(code, key):
        return ('stack', code, repr(key))
    if p.id == HUMENA:
        return (stack(PASSION, SOURCE),) if s.db_humena_dodge else ()
    if p.id not in (1300030, 1300057):
        return ()
    slot = p.slots[int(p.id == 1300057)]
    if slot.state != 'open':
        return ()
    rules, out = s.dodge_rules, []
    if rules[int(p.id == 1300057)]:
        out.append(stack(IMPACT, (slot.ability, 'dodge', 2 if p.id == 1300057 else 0)))
    if p.id == 1300057:
        for on, code, rate in ((rules[2], 30, CRIT), (rules[3], 120, STAFF)):
            if on:
                key = (slot.ability, 'dodge', int(code == 30))
                out.append(('buff', code, rate[slot.level], str(key), repr(str(key)), repr(key), key == (130005702, 'dodge', 0)))
    return tuple(out)


SCENARIO = ('procs', 'damage_roll', 'fc_charge', 'press_at_end', 'new_stage_on_tick', 'wind_auto', 'front_first', 'assist_skills',
            'initial_blue', 'review43', 'review43c', 'enemy_drops')
NUMBERS = ('seconds', 'start_mana', 'time_gain', 'charge_tick', 'tick', 'cooldown', 'finish_cutin', 'drop_delay', 'damage_ratio')


def caster(s, p, a):
    """fc_place.Place for one member: metres from the boss face, box at the target, range rules of 20 and 30."""
    row = fc_place.stands().get('front' if a.id in p.front else 'back' if a.id in p.back else None, {}).get(str(a.weapon))
    if row is None:
        return None
    rules = [fc_place.ranges().get(f'{a.id}/{k}') for k in (20, 30)]
    near = fc_place.normal_ranges()
    rules += near['normal'].get(str(a.weapon)), near['special'].get(str(a.id))
    return float(row[s.db_standing]), a.id in fc_place.CENTRED, *(r and (r[0], *map(float, r[1:5])) for r in rules), not rules[0] or rules[0][5] < 2


WALK_ALONE = 'main card with tab_walk but without enemy attacks (db_incoming empty)'


def card_blob(p, s, opt, patterned, cfg, pattern=None):
    """p, s: reference Party / Scenario. Raises whatever the reference constructor would raise.
    A card of the boss tab belongs to one boss, `pattern`."""
    tab, strength = None, getattr(s, 'tab_strength', 1000)
    need(not s.tab_hand or s.boss_tab, 'tab_hand without boss_tab')
    need(not s.jam or s.boss_tab, 'jam without boss_tab')
    if getattr(s, 'boss_tab', None):
        require(bool(pattern) and patterned and cfg == sp46.Assumptions(), 'boss_tab needs a boss and no other assumptions')
        s, cfg = boss_tab.tab_inputs(s, pattern)
        tab = tab_blob(s, pattern, p.ids)
    profiles, _ = bind(p, s.profile_ref)
    require(not s.debuff_resist and s.level == 100, 'unconverted scenario')
    if patterned:
        require(s.spatial and not cfg.attack_period, 'pattern arguments')
    records, gear = validate(p, s, opt, patterned)
    pairs = assign(p, s, {a.id: a for a in profiles}, patterned)
    need(s.timing == 'asset' and s.time_stop, 'timing')
    need(not s.db_enemy_traits, 'enemy traits')
    attack = enemy_attack(s, patterned) or None
    # The reference stops here with an AttributeError: tab_walk.py asks incoming.can_strike, which is not there without enemy attacks.
    need(attack or not (patterned and s.tab_walk and not s.boss_tab), WALK_ALONE)
    require(patterned or not s.db_boss_buffs, 'db_boss_buffs needs an SP46 pattern')
    need(s.block_rule in ('mode', 'wait_all', 'exclude') and s.resolved_auto == 'tick', 'scheduler')
    need(s.natural in ('9', '13.5'), 'natural mana')
    index = {i: j for j, i in enumerate(p.ids)}
    # Equipment binding by the reference, on a recorder.
    channels = Parameters(profiles, INSTALLED)
    channels.effects.clear()
    channels.bond = bond.gains(p.ids, s.bond)
    rec = SimpleNamespace(p=p, s=s, gear=gear, out=SimpleNamespace(), listeners=defaultdict(list), counters=Counter(), issues=[],
                          channels=channels)
    Equipment.bind_equipment(rec, pairs)
    party = tuple(tuple(integer(channels.party[i][f]) for f in ('atk', 'defence', 'hp')) for i in p.ids)
    effects = []
    for a, i, n, k, v in rec.channels.effects:
        need(a == i and not n.duration, 'gear effect')
        effects.append((index[i], code_of(k), integer(v, 'gear value'), scale_of(n), conditions_of(n), n.topic == 'BuiltIn'))
    subs = tuple((index[i], listener(n, g, dst, out, topic)) for topic, rows in rec.listeners.items() for i, n, g, dst, out in rows)
    start = tuple((index[i], listener(n, n.gate, n.dst, n.outputs, 'StartBattle')) for i, n in rec.gear_start)
    # Enemy schedule by the reference, on a recorder.
    queue, live = [], (0,)
    dynamic = False
    if not patterned and s.enemy in ('multi3', 'boss_adds'):
        w = SimpleNamespace(s=s, end=number(s.seconds), field=p.front+p.back, live=(0,), dynamic=False, generations={},
                            spawn='spawn', defeat='defeat')
        w.at = lambda t, priority, fn, *args: queue.append((dec(t), int(priority*4), fn, args))
        waves.schedule(w)
        dynamic = w.dynamic
        live = () if dynamic else (0, 1, 2) if s.enemy == 'multi3' else (0,)
        need(dynamic or s.enemy == 'multi3', 'static enemies')
        rows = []
        for t, priority, fn, args in queue:
            if fn == 'spawn':
                slot, serial, row, enemy = args
                rows.append((t, priority, 0, slot, serial, repr(row), 0, None))
            else:
                slot, serial, row, enemy, energy, killer = args
                rows.append((t, priority, 1, slot, serial, repr(row), energy, None if killer is None else index[killer]))
        queue = rows
    if not patterned and s.enemy == 'multi3' and not dynamic:
        need(s.kills is not None, 'kill trials')
    base = number(s.defense)
    # status_effects.Landing.decays: temporary resistance never shrinks at the default 60 updates per second.
    need(round(D(str(s.speed))/s.db_update_hz*10) <= 0, 'temporary resistance decay')
    early = next((k for k, x in enumerate(queue) if x[2] == 0 and x[3] == 0), None) if not patterned and s.enemy == 'boss_adds' else None
    need(base == int(base) and base > 0, 'fractional defence')
    need(patterned or all(type(v) is int for v in s.synthetic_ep), 'synthetic EP')
    rules = eligibility(s.profile_ref or p.db_account).rules['fc']['crystals']
    o = WIND_COMBO
    need(o.kind == '부여' and not o.condition and not o.target and o.value[0] not in STACKS+(1,), 'crystal buff')
    combo = (dec(o.offset), integer(o.value[0]), integer(o.value[1]), dec(o.value[2]), integer(o.value[3]), o.owner, repr(o.owner),
             repr(o.key))
    gems = []
    for lane in ('front', 'back'):
        gem = p.gems()[lane]
        if not gem:
            gems.append(None)
            continue
        r = rules[gem]
        require(gem in GEM_DURATION, 'unsupported gem', gem)
        b = r.get('bonus', {})
        code = PASSION if b.get('crest') == '정열' else IMPACT
        rates = tuple(int((number(b['basePercent'])+number(b['perMemberPoints'])*n)*10) for n in range(11)) if b else ()
        rank = crystal.RANK.get(gem)
        times = () if not rank else tuple(ledger.CRYSTAL_TIMES) if rank[2] == 6 else ('1.4167',)
        gems.append((gem, repr(gem), integer(r['cost'], 'crystal cost'), integer(r['limit']), dec(r['auto'].get('manaMin', 0)),
                     code, integer(b.get('min', 5)), rates, dec(b['seconds']) if b else '0', 51 if gem == '허공' else 21,
                     dec(GEM_DURATION[gem]), rank[:2] if rank else None, times, gem == '열풍',
                     tuple(1.0 if x is None else x/1000 for x in crystal_hits()[gem]) if rank else (), combo if gem == '열풍' else None))
    need(p.back_crystal and p.back_fc, 'back crystal')
    windows = tuple((index[i], dec(a), dec(b)) for i, a, b in s.absences+s.fallen)
    crests = []
    for i, n in s.initial_crests:
        k = {a.id: a for a in profiles}[i].crest
        require(k in (2, 3), 'no crest type', i)
        crests.append((index[i], PASSION if k == 2 else IMPACT, n))
    if s.initial_blue:
        owners = [i for i in p.ids if (sk := skill_plan(profiles[index[i]], 30)) and
                  any(o.kind == '해제' and o.value == (170,) for o in sk.roots)]
        require(len(owners) == 1, 'initial_blue owner')
        blue = index[owners[0]]
    else:
        blue = None
    weak = tuple(bool(v) for v in s.weak)
    need(type(cfg.line) in (int, float) and cfg.line < 2**50 and cfg.line*2 == int(cfg.line*2), 'boss HP line')
    for v in (cfg.add, cfg.hellfire, cfg.burn_gain, cfg.resonance):
        need(type(v) is int, 'pattern assumption')
    return (tuple(index), (len(p.front), len(p.back), len(p.assist)), tuple(index[i] for i in p.front_fc),
            tuple(index[i] for i in p.back_fc), tuple(gems), tuple(gear[i] for i in p.ids), tuple(effects), start, subs,
            bool(rec.has_chase), tuple(bool(getattr(s, f)) for f in SCENARIO), tuple(dec(getattr(s, f)) for f in NUMBERS)+tuple(map(dec, end_window(s, patterned))),
            s.mode, s.natural, s.db_rank, s.front_per_back, s.block_rule, s.speed, dec(s.auto_period),
            None if s.auto_phase is None else dec(s.auto_phase), dec(s.first_tick if s.first_tick is not None else s.tick),
            dec(s.front_hits), windows, tuple(crests), tuple((index[i], dec(v)) for i, v in opt.hp), blue,
            tuple((index[j], dec(a), dec(b)) for j, a, b in s.unable if j in index),
            tuple((index[j], dec(a), dec(b)) for j, a, b in s.positioning if j in index),
            None if s.assault_start is None else (dec(s.assault_start), dec(s.break_time)),
            tuple((dec(D(str(t))), index[i], repr(num)) for num, (t, i) in enumerate(s.kills or ())) if not patterned else (),
            tuple(dodge_rewards(a, s) for a in profiles),
            (bool(opt.heal_event_on_full), bool(opt.chip_charge), dec(D(str(opt.chip))), opt.area_count),
            (float(cfg.line), cfg.add, dec(cfg.reappear), dec(cfg.absorption), cfg.hellfire, cfg.burn_gain, cfg.resonance,
             cfg.barrier_survives, cfg.one_strong, cfg.cap_special, cfg.extend, cfg.reactions, cfg.summons),
            patterned, dynamic, live, tuple(queue), int(base), tuple(s.synthetic_ep), weak, s.enemy == 'boss1',
            s.adds_move == 'hold', early, s.db_entry_cleanse, (integer(strength), party), s.miasma,
            tuple((dec(number(t)), dec(number(v))) for t, v in s.db_break_mana), s.db_ore,
            tuple((name or '', before(s, name)) for name in (sp46.PATTERNS if patterned else (None,))),
            dec(number(s.db_orb_delay)/number(s.speed)),
            tuple(dec(D(str(t))) for t in Simulation.resonance_times+(sp46.Patterns if cfg.barrier_survives else Simulation).pulsation_times),
            attack, tuple(float(incoming.Incoming.standing(SimpleNamespace(s=s, p=p), i)) if attack else 0.
                        for i in p.front+p.back), s.db_heal_follow,
            tuple(k in fc_place.KINDS[s.db_fc_place] for k in (20, 30)), tuple(caster(s, p, a) for a in profiles), s.db_boss_buffs, tab, rules_blob(p, s, patterned, channels.bond, profiles, pattern))
