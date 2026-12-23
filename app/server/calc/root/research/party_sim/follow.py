"""Healing-weapon members (weapon 1070, normal attack context anim4) in the front or back row.

ReadyActionCheckBase.CheckReady needs move type ActionTarget (0) for 20, 11 and 10. CheckMoveTargetComponent
gives type 0 to a healing weapon when an ally of the two rows is hurt, else FollowTarget (1) behind the nearest
front member who is not the healer, not fallen and not casting 20. With no such member the search ends Missing,
the state machine re-enters Waiting with type 0, and a ready action starts at once.
In Moving the ready check of a healing weapon runs only when the Move cool time is up. It is 1.0 s times a factor
of 0.8 to 1.2 drawn once per member, and restarts each time the member stands in position.
Not modelled: servants as hurt allies, a rise of max HP that leaves a gap, walking to the hurt ally.
"""
from decimal import Decimal as D
from math import ceil


class Follow:
    def init_follow(self):
        self.healers = {i for i in self.p.front+self.p.back
                        if self.s.db_heal_follow and self.plans[i].context.endswith('/anim4')}
        self.followers = set()
        self.follow_from = dict.fromkeys(self.p.ids,D(0))
        self.move_every = {i:D(800+int(401*self.streams.priority(i,'follow','interval',i)))/1000 for i in self.healers}

    def follow_gate(self,i):
        """Next time member i may start an action, None while it follows the front row."""
        if any(self.present(j) and self.channels.hp[j]<1000 for j in self.p.front+self.p.back):
            every = self.move_every[i]
            since = self.now-self.follow_from[i]
            return self.follow_from[i]+ceil(since/every)*every if since>0 else self.now+every
        if any(j!=i and self.present(j) and self.action_until.get(j,0)<=self.now for j in self.p.front):
            return None
        return self.now

    def wake_followers(self):
        for i in sorted(self.followers):
            self.check_ready(i)
