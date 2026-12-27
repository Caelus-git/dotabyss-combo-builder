"""s41 common random numbers. Each battle owns its counters, never a global RNG."""
from collections import Counter
from hashlib import blake2b
from random import Random


class Draws:
    def __init__(self, seed, keyed):
        self.seed = seed
        self.legacy = None if keyed else Random(seed)
        self.indices = Counter()

    def _word(self, event, index):
        # Only scalar IDs, names, and integers in keys. Stable across processes,
        # unlike hash(). A separate ordinal for each event within this namespace.
        key = repr((self.seed,event,index)).encode('utf8')
        return int.from_bytes(blake2b(key,digest_size=8).digest(),'big')

    def _next(self,event):
        n = self.indices[event]
        self.indices[event] = n+1
        return n

    def random(self,*event,index=None):
        if self.legacy is not None:
            return self.legacy.random()
        return (self._word(event,self._next(event) if index is None else index) >> 11) / (1 << 53)

    def uniform(self,a,b,*event,index=None):
        return a+(b-a)*self.random(*event,index=index)

    def randrange(self,stop,*event):
        if self.legacy is not None:
            return self.legacy.randrange(stop)
        return int(self.random(*event)*stop)

    def sample(self,ids,n,*event,identity=None):
        if self.legacy is not None:
            return self.legacy.sample(ids,n)
        # Common random priorities preserve the order of shared candidates even
        # if a roster is permuted or gains/loses an eligible ally.
        index = self._next(event)
        def priority(j):
            candidate = identity(j) if identity else j
            return self._word((*event,candidate),index),j
        return sorted(ids,key=priority)[:n]

    def choice(self,ids,*event,identity=None):
        if self.legacy is not None:
            return self.legacy.choice(ids)
        return self.sample(ids,1,*event,identity=identity)[0]
