"""Scenario.late_death: nobody dies and no HP line changes while a force chain runs (REVIEW_DEATH_KO.md, section 7).

UnitRegisterExtension.TryDeadCheck, once per frame, is the only place that marks death and changes an HP line, and it does
nothing from the press of a chain to FinishForceChain. HP stops at 0; until the chain ends the unit is a target like any
other (targets, places of a target limit, split counts and the summon cap ask for death only). A chain is played at one
moment here (skill_runtime: self.local), so nothing heals or acts in between.
'minions' = minions only, the line changes at once as before (for measuring).
'full'    = also the first line of the boss: the next one starts full when the chain ends, what went beyond is lost.
'carry'   = the same, but what went beyond during the chain is taken off the next line (the main cards). A line that ends
            outside a chain drops the excess in every mode: on the average 1 % of a line, and the score counts it anyway.
The second line, the assault and the last line are queued behind the chain in any case.
The score of the main cards counts the full value on the body in every mode.
Not modelled: the same wait outside a chain (HitCheckReceive, UnitRegisterExtension.TryDeadCheck): a unit at 0 HP stays while a member or
a projectile that hit it has hit checks to come. Built and measured on 12/25, party_sim/boss_tab/late_hits/ has the code: mostly 0 s, 2.6 s at the
most; the first places of the boss cards change by less than 2 s, those of the main cards by about 1 % or less.
"""

MODES = ('','minions','carry','full')


class LateDeath:
    def __init__(self,*args):
        self.dying,self.over = {},None          # add -> (key, first killer, event); damage beyond the line, None = line stands
        super().__init__(*args)

    def credit_clip(self,n,value,actor=None,event=None):
        if n and self.pattern and self.local is not None and value>=self.enemy_hp[n]:
            self.score('total',self.enemy_hp[n])
            self.enemy_hp[n] = 0
            self.dying.setdefault(n,(self.enemy_key(n),actor,event))
            return
        super().credit_clip(n,value,actor,event)

    def body_lines(self):
        if self.phase==1 and self.enemy_hp[0]<=0 and self.s.late_death!='minions':
            over,self.enemy_hp[0] = -self.enemy_hp[0],0
            if self.local is not None:
                self.over = (self.over or 0)+over
                return
        super().body_lines()

    def settle(self):
        for n,(key,actor,event) in tuple(self.dying.items()):
            del self.dying[n]
            if n in self.adds and self.enemy_key(n)==key:
                super().credit_clip(n,0,actor,event)
        if self.over is not None:
            over,self.over = self.over,None
            self.body_lines()
            if self.s.late_death=='carry' and over:
                self.enemy_hp[0] -= over
                if self.s.boss_tab:
                    self.dealt += min(over,self.enemy_hp[0]+over)
                self.body_lines()

    def chain_done(self,key):
        self.settle()
        super().chain_done(key)
