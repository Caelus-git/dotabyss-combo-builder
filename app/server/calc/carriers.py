"""Who carries the single weapons that a user ticked and that the simulator leaves in the box. Both tabs use this.

gear_runtime.assign gives a ticked weapon only to somebody whose recommended plan names it. For four weapons that is one, three, one and nobody of
all characters, so a search that fights with its assignment does not see what they are worth (3 to 10 % of the time of a good party). Here the one
who gains most by a table takes each of them. The table is measured by fights (out/t4/boss/carry.py), never written by hand. The final choice of
holders by fights stays with the search. Bow and dress keep the rule of the simulator."""
import json
from functools import lru_cache
from itertools import product
from pathlib import Path
from types import SimpleNamespace

ITEMS = '怨魔の大剣', '深蝕の弓', '深蝕のナックル', 'エーテルノヴァブラスター'
NONE = '-'
AUTO = SimpleNamespace(equipment='auto', armour=False)      # all that assign asks of a Scenario. Armour is not a matter of holders


@lru_cache(4)
def table(path):
    """{item: {member or lane: {question: gain in per mille}}}. question = <crystal>|<mode> or <boss>|<crystal>|<mode>, and the same with |<weapon given up for it>, NONE
    for an empty hand: what the item is worth depends on that, and what somebody has depends on the other ticks. Lane: for a member without an entry."""
    return json.loads(Path(path).read_text(encoding='utf-8'))['gain']


def unused(p, pairs):
    """The ticked weapons that nobody holds in this assignment."""
    held = {n for n, _ in pairs}
    return [n for n in ITEMS if n in p.owned_uniques and n not in held]


def able(p, profiles, pairs, item):
    """Who can take the item. Whoever holds another of these four keeps that. The other ticked bow is given up like any weapon, and goes back into the box."""
    from gear_runtime import eligible
    busy = {i for n, i in pairs if n in ITEMS}
    return [i for i in p.ids if i not in busy and eligible(profiles[i], item)]


def given(p, profiles, pattern, pairs, new):
    """The complete list with these (item, member) on top of the assignment: whoever takes one gives up the own weapon, the others choose again."""
    from gear_runtime import TRACKED, assign, items
    who = {i for _, i in new}
    return assign(p, AUTO, profiles, pattern, (*(x for x in pairs if x[0] in TRACKED and not (x[1] in who and items()[x[0]][0] == 'weapon')), *new))


def arms(pairs):
    """{member: weapon} of an assignment."""
    from gear_runtime import items
    return {i: n for n, i in pairs if items()[n][0] == 'weapon'}


def gain(rows, i, lane, question, own):
    """Of the item for this member who gives up `own`: the entry of the member with this weapon, else that of the lane with it, else those without a weapon's name, else nothing.
    question: from the narrowest to the widest key."""
    for tail in (f'|{own or NONE}', ''):
        for who in (str(i), lane):
            for q in question:
                if q+tail in rows.get(who, ()):
                    return rows[who][q+tail]
    return 0


def choose(p, profiles, pattern, question, path):
    """[(item, member)] and the assignment of the simulator."""
    from gear_runtime import assign, items
    pairs = assign(p, AUTO, profiles, pattern)
    left = unused(p, pairs) if p.holders is None else []
    if not left:
        return [], pairs
    had = arms(pairs)
    known, lane = table(path), {i: k for k in ('front', 'back', 'assist') for i in getattr(p, k)}
    ways = []
    for n in left:
        rows = known.get(n, {})
        worth = {i: gain(rows, i, lane[i], question, had.get(i)) for i in able(p, profiles, pairs, n)}
        ways.append([None, *((n, i) for i, v in worth.items() if v > 0)])
        ways[-1] = [(x, worth[x[1]] if x else 0) for x in ways[-1]]
    def apart(way):         # one weapon each
        who = [x[1] for x, _ in way if x]
        return len(set(who)) == len(who)
    best = max((way for way in product(*ways) if apart(way)), key=lambda way: (sum(v for _, v in way), [-p.ids.index(x[1]) if x else -99 for x, _ in way]))
    return [x for x, _ in best if x], pairs


def carried(p, profiles, pattern, question, path):
    """The complete holder list a party fights with when nobody chose one, or None: the simulator's own is the same."""
    new, pairs = choose(p, profiles, pattern, question, path)
    return tuple(map(tuple, given(p, profiles, pattern, pairs, new))) if new else None
