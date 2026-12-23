"""Battle source aggregation. A capped accumulator is separate from ordinary grants."""
from types import MappingProxyType
from typing import NamedTuple

class Policy(NamedTuple):
    higher: bool
    mask: int
    evidence: str

# 63 all sources. This engine grants from mask 39 only. Supply/Abyss (24) sum separately.
SUM = Policy(False,63,'Allow / SumIfEnableBuffs, SYSTEM_RULES D1, ActionSkillCharge:1363')
HIGH = Policy(True,39,'DamageModifier / GetMaxIfEnableBuffsAtBuffController ISIL 183,303-307')
POLICY = MappingProxyType({
    **dict.fromkeys((10,11,12,13,20,21,22,23,30,31,32,33,70,71,80,81,90,91,110,111,
                     120,121,130,131,160,*range(1001,1005),
                     *(base+k for base in range(1010,1070,10) for k in range(1,6))),SUM),
    **dict.fromkeys((41,42,43,51,52,53,54,55,56,57,58,140,141,3101,
                     *range(3000,3012),*range(3020,3032),*range(3200,3212)),HIGH),
    **dict.fromkeys((61,62,63,64,82,83,112,113,150,180,181,200,201,202,203,2001,4001,20000002),SUM),
    # The reader sums, but only one grant can be live: BuffStrategy.get_Coexistence == 1.
    **dict.fromkeys((190,20000001),Policy(True,63,'HigherValue / BuffStrategy.get_Coexistence')),
    14:Policy(True,63,'HigherValue / attack'),
})
# BuffStrategy.get_BuffEffectType == 1. BuffType.cs distinguishes 140 Up vs 141
# Down even though the Down strategy also returns 140 from its own getter.
UNIQUE = frozenset((10001,10002,10003,10004,20001,20002,30001,30002,40001,50001,60001,*range(1000002,1000006)))
DEBUFFS = frozenset((11,13,21,23,31,33,42,43,51,53,55,57,62,64,71,81,83,91,111,113,
                     121,131,141,181,201,203,501,601,606,701,1002,1004,
                     *(base+k for base in range(1010,1070,10) for k in (2,4)),
                     2001,*range(3001,3012,2),*range(3021,3032,2),*range(3201,3212,2),
                     50002,50003,20000003))
HIGHER = frozenset(k for k,p in POLICY.items() if p.higher)
ADDITIVE = frozenset(POLICY)-HIGHER
