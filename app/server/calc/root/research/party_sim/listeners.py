"""Single registration and emission boundary shared by P2 and P3."""
from subscriptions import Subscriptions,handles,subscription
from summons import Summons
from effect_ir import IMPACT,STACKS


class Listeners(Subscriptions,Summons):
    def crest_need(self,i,k,base,roster):
        need = base
        if k==IMPACT:
            for j in roster:
                for owner,data in self.channels.rules[j,'CrestRequirementReduction']:
                    d = dict(data)
                    if d['_targetCrestBuffType']==k and (i!=owner or d['_includeSelf']):
                        need = max(1,need-d['_reductionAmount'])
        return need

    def consume(self,i,k,base,roster,event):
        need = self.crest_need(i,k,base,roster)
        held = self.channels.stacks[i,k]
        ok = held>=need>0
        guard = ok and self.channels.temporary[i,608]==k
        used = need if ok and not guard else 0
        record = dict(code=k,base=base,need=need,held=held,qualified=ok,nullified=guard,used=used)
        self.emit_db('consume',i,**record)
        self.m[i].consumption.append(record)
        if ok:
            if guard:
                self.cancel_code(i,608)
            else:
                self.stack(i,k,-used,'spend',event)
            if k==IMPACT:
                for j,c in self.cursor.items():
                    if self.present(j):
                        c.notify(5)
            self.notify_db('SpendBuff',i,event,value=k)
            self.notify_db('AllySpendBuff',i,event,value=k)
        return ok

    def spend(self,i,k,v):
        return self.consume(i,k,v,(),('normal',i,self.ordinal('cost',i,k)))

    def cancel_code(self,i,k):
        if k in STACKS:
            n = self.channels.stacks[i,k]
            if n:
                self.stack(i,k,-n,'cancel',self.now)
        else:
            for key in self._timed_by_jc.pop((i,k),()):
                del self.timed[key]
                self.once.discard(key)
            self.revalue(i,k)
        self.emit_db('cancel',i,code=k)
