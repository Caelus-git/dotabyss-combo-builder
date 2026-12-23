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
import combat
import crystal
import fc_place
import ledger
import sp46
import spatial
import status_effects
import waves
from asset_times import GEM_DURATION
from clip_dispatch import Dispatch, Op, boxes, sequence
from db_clips import normal_data
from db_contract import StateEvents, end_window, enemy_attack, pre_battle, validate
from db_engine import Simulation
try:
    import incoming  # S6D A7 and later
    from boss_buffs import table
except ModuleNotFoundError:
    incoming = None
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

def context():
    g = snapshot()
    patterns = []
    for name in sp46.PATTERNS:
        d = g.data[name]
        patterns.append((name, d['instance'], tuple((int(k), tuple(v)) for k, v in d['commands'].items()),
                         tuple((m[0], tuple(m[1]), m[2], m[3], tuple(m[4])) for m in g.moves[name]),
                         tuple(status_effects.resistance(name)), tuple(status_effects.resistance(name, True))))
    ids = sorted({e for p in patterns for _, r in p[2] for e in r} | {p[1] for p in patterns})
    enemies = []
    for e in ids:
        b = spatial.body(e, g.db)
        row = g.db['enemies'].get(str(e))
        speed, attack = (row[1], row[2]) if row else (None, None)
        enemies.append((e, tuple(b[:3]), tuple(b[3]) if b[3] else None, 3000 if row is None else speed, 0 if row is None else attack))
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


def enemy_attacks():
    """incoming.json as the port reads it: the action lists of the bosses, the attacks of the adds."""
    t = table()
    at = lambda v: dec(D(str(v)))
    def blow(h):
        need(h['who'] in incoming.AIMED | SCRIPTED | incoming.STATES, 'enemy target rule', h['who'])
        return (at(h['t']), 'state' if h['who'] in incoming.STATES else h['who'], integer(h['rate']), integer(h.get('n', 1)),
                integer(h.get('k', 0)), float(h.get('reach', 0)), float(h['splash']) if 'splash' in h else None, integer(h.get('ice', 0)),
                integer(h['faith']) if 'faith' in h else None, 'res' in h, integer(h.get('heal', 0)), float(h.get('width', 0)))
    def step(r):
        return (r[0], *r[1:-1], at(r[-1])) if len(r) > 1 else tuple(r)
    bosses = []
    for name in sp46.PATTERNS:
        b = t['boss'][name]
        acts = tuple((k.split('/')[1], at(a['length']), tuple(map(blow, a['hits']))) for k, a in t['actions'].items() if k.split('/')[0] == name)
        scripts = tuple(tuple(tuple(map(step, t['scripts'][f'{name}/{phase}'][part])) for part in ('first', 'loop')) for phase in (1, 2))
        bosses.append((name, (integer(b['crit']), integer(b['crit_damage']), tuple(map(at, b['interval'])), acts, scripts)))
    adds = tuple((int(k), at(a['length']), at(a['interval']), integer(a['crit']), integer(a['crit_damage']), a['who'],
                  tuple((at(x), integer(r)) for x, r in a['hits']), integer(a['combo'])) for k, a in t['adds'].items())
    return tuple(bosses), adds


# ---- one profile ---------------------------------------------------------------------------------

def before(s, pattern):
    """None: the reference refuses this pattern, so the native fight refuses it too."""
    try:
        return dec(pre_battle(s, pattern))
    except ValueError:
        return None


def operation(op, skill):
    k, v = op.kind, op.value
    need(not any(isinstance(x, bool) for x in op.target), 'target bool')
    if k == '검사':
        b = boxes().get(op.owner)
        v = tuple(b[4:9]) if b else None
    elif k == '발사':
        mode, delay, amount, missing, count, spacing = v
        v = (mode == 'Time', delay, amount, None if not missing else (float(missing[0]), float(missing[1]), repr(('offset', missing))),
             integer(count), float(spacing))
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
        v = (v.life, integer(v.ratio), (float(v.offset[0]), float(v.offset[1])), hits, shot)
    elif k == '부활':
        v = (integer(json.loads(v[0])['recover']['fixedValue']),)
    elif k == '상태이상해제':
        v = ()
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
            tuple(operation(c, skill) for c in op.children))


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
    return float(row[s.db_standing]), a.id in fc_place.CENTRED, *(r and (r[0], *map(float, r[1:5])) for r in rules)


def card_blob(p, s, opt, patterned, cfg):
    """p, s: reference Party / Scenario. Raises whatever the reference constructor would raise."""
    profiles, _ = bind(p, s.profile_ref)
    require(not s.debuff_resist and s.level == 100, 'unconverted scenario')
    if patterned:
        require(s.spatial and not cfg.attack_period, 'pattern arguments')
    records, gear = validate(p, s, opt, patterned)
    pairs = assign(p, s, {a.id: a for a in profiles}, patterned)
    need(s.timing == 'asset' and s.time_stop, 'timing')
    need(not s.db_enemy_traits, 'enemy traits')
    need(not s.db_boss_buffs, 'boss buffs')
    raid = enemy_attack(s, patterned) or None
    need(s.block_rule in ('mode', 'wait_all', 'exclude') and s.resolved_auto == 'tick', 'scheduler')
    need(s.natural in ('9', '13.5'), 'natural mana')
    index = {i: j for j, i in enumerate(p.ids)}
    # Equipment binding by the reference, on a recorder.
    channels = Parameters(profiles, INSTALLED)
    channels.effects.clear()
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
            s.adds_move == 'hold', early, s.db_entry_cleanse, party, s.miasma,
            tuple((dec(number(t)), dec(number(v))) for t, v in s.db_break_mana), s.db_ore,
            tuple((name or '', before(s, name)) for name in (sp46.PATTERNS if patterned else (None,))),
            dec(number(s.db_orb_delay)/number(s.speed)),
            tuple(dec(D(str(t))) for t in Simulation.resonance_times+(sp46.Patterns if cfg.barrier_survives else Simulation).pulsation_times),
            raid, tuple(float(incoming.Incoming.standing(SimpleNamespace(s=s, p=p), i)) if raid else 0.
                        for i in p.front+p.back), s.db_heal_follow,
            tuple(k in fc_place.KINDS[s.db_fc_place] for k in (20, 30)), tuple(caster(s, p, a) for a in profiles))
