"""Parameters every member brings into battle, fixed once when the party is created.

PlayerData -> PartyCharacterParameters.Create -> ParameterCalculator.Calculate_Unit (float32):
    base = basic + equipment (weapon ATK, armour DEF)
    P    = floor((1000 + own built-in + friends' built-in + count-linked + enchant + building) * base * 0.001f)
           + assist bonus
SupportBuff.Create: floor(0.1f * sum over the assists) for front and back members only. An assist counts
with its own equipment, own built-in, enchant and building part, without friends' and count-linked parts.
Buildings (CreateBuildingParameters, param_type 400) give every position the same permille.
Bond, accessory HP and levels above 100 are account inputs that the builder does not use (audit_stats.csv).
Battle buffs multiply P later, and nothing here changes when a member falls.
"""
from math import floor
from struct import pack,unpack

UP = {10:('atk',1),11:('atk',-1),20:('defence',1),21:('defence',-1),80:('hp',1),81:('hp',-1)}
STATS = ('atk','defence','hp')


def f32(x):
    return unpack('f',pack('f',x))[0]


def scaled(base,permille):
    return floor(f32(f32((1000+permille)*base)*f32(.001)))


def bonus(total):
    return floor(f32(f32(total)*f32(.1)))


def parameters(basic,links,equipment,assists,assist_bonus=True,building=0):
    """links: (owner, member, stat, permille, count linked). equipment: {stat: {member: flat value}}."""
    own,party = {},{}
    for a,i,stat,v,linked in links:
        side = own if a==i and not linked else party
        side[i,stat] = side.get((i,stat),0)+v
    out = {i:{} for i in basic}
    for stat in STATS:
        flat = equipment.get(stat,{})
        base = {i:b[stat]+flat.get(i,0) for i,b in basic.items()}
        support = bonus(sum(scaled(base[i],building+own.get((i,stat),0)) for i in assists)) if assist_bonus else 0
        for i,v in base.items():
            out[i][stat] = (scaled(v,building+own.get((i,stat),0)+party.get((i,stat),0))
                            +(0 if i in assists else support))
    return out