"""Scenario.bond: affection points of every member, all in one parameter (db_bond.csv, made by party_sim/boss_tab/level/make_bond.py).

One point = crit +10 per mille, HP +200 or skill charge +10 per mille (master tables; checked on the screens of seven members,
party_sim/boss_tab/review_4/bond_solve.py). HP joins the own value before every multiplier. Crit is added to the own chance.
Charge multiplies what the battle leaves of a charge: base x (1 + efficiency) x (1 + bond), REVIEW of ActionSkill charge.
At most 10 points: affection 30. More are bought.

Rule of the table (user, 12/24 and 12/25), also for members that come later: dealer = crit, assist = charge, healer and fragile helper = HP,
tank and tank-supporter = HP, unless an ability of its own works 「会心時」 (on its critical hit): then crit (로자, 웬디, 오렐리나, 하츠네).
휴메나 and 스칼렛 stay on crit by name. A single line is changed in the table itself."""
from functools import lru_cache
import hashlib

from profiles import HERE,rows

STEP = {'crit':10,'hp':200,'charge':10}


@lru_cache(None)
def table():
    return {int(r['id']):r['parameter'] for r in rows('db_bond')}


@lru_cache(None)
def fingerprint():
    return hashlib.sha256((HERE/'db_bond.csv').read_bytes()).hexdigest()


def gains(ids,points):
    """{member: (crit, HP, charge)}."""
    if not points:
        return {}
    t = table()
    return {i:tuple(STEP[k]*points if t[i]==k else 0 for k in ('crit','hp','charge')) for i in ids}
