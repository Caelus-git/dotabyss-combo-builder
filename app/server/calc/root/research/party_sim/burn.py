"""Scenario.burn_hurt: a burning enemy loses HP every second (AbnormalConditionEffectBurnt, DamageOverTime, OverTimer).

Points = floor(max HP x 15 per mille), fixed when the burn is laid: the line the boss is in at that moment, also during the assault.
Enemies with is_hp_ratio_damage_resistance (m_enemies) take floor(that x 0.1). No DEF, buffs, crit, element, reduction or barrier.
First tick after 1.0 s, the last one at the end of the burn. A new burn that is accepted starts the second again. It runs on the clock of the states:
it stands in a force chain and in the change to the assault. Nothing while the enemy is invincible. The one who laid it owns the damage and the kill.
Main cards: each pattern by its own flag, like its ailment resistances. The size of a line there is an assumption: the HP of the default
level of the boss tab, for 복음 (no card there) that of Lv116, 458,640. The 745,503 of the main cards is not the HP of a boss level.
Assets: BurntSkillLevelParameter (15, 1.0), IngameRuleAsset._damageRule (0.1). No member lays the hell burn (type 101).
"""
from math import floor
from struct import pack,unpack

MODES = ('','data','low')          # off | the flag of each boss | every boss with the flag
FREE = {'혜성'}                     # bosses without the flag, all levels from 106 on. Minions never have it.
# Main cards, HP of one line: the lowest level of boss_tab.json (105, 110, 115, 100, 106), 복음 Lv116 (m_enemy_parameters).
LINE = {'빙하':262080,'기아':215760,'천사':264690,'연옥':228960,'혜성':380800,'복음':458640}


def f32(x):
    return unpack('f',pack('f',x))[0]


def points(hp,flag):
    v = floor(f32(f32(hp)*f32(.015)))
    return floor(f32(v*f32(.1))) if flag else v


class Burn:
    def burn_points(self,n):
        if n:
            return points(self.enemy_max[n],False)
        hp = self.val['line_hp'] if self.s.boss_tab else LINE[self.pattern]
        return points(hp,self.s.burn_hurt=='low' or self.pattern not in FREE)

    def scorch(self,n,actor,event):
        """A burn has just been laid on enemy n."""
        if not self.s.burn_hurt or not self.pattern:
            return
        key = self.enemy_key(n)
        token = self.scorched[key] = self.scorched.get(key,0)+1
        self.at(self.now+1,0,self.scorch_tick,n,key,token,self.burn_points(n),actor,event,1)

    def scorch_tick(self,n,key,token,value,actor,event,k):
        if (n and n not in self.adds) or self.enemy_key(n)!=key or self.scorched.get(key)!=token or self.enemies[n].until.get(1,0)<self.now:
            return
        self.at(self.now+1,0,self.scorch_tick,n,key,token,value,actor,event,k+1)
        if value and not self.enemies[n].flags&1:
            self.emit_db('burn_hurt',actor,target=key,value=value,index=k)
            self.credit_clip(n,value,actor,('burn_hurt',event,key,k))
