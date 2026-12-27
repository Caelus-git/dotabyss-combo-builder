"""ON spatial inputs. One serialized value supplies both the key and execution."""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json

import spatial
import sp46
from profiles import freeze


@dataclass(frozen=True)
class Geometry:
    digest: str
    db: object
    moves: object
    data: object
    skills: object


@lru_cache(8)
def _decode(payload):
    db,moves,data,skills = json.loads(payload)
    return Geometry(hashlib.sha256(payload.encode()).hexdigest(),
                    freeze(db),freeze(moves),freeze(data),
                    freeze({(i,mode):rule for i,mode,rule in skills}))


def snapshot():
    # Capture the actual working tables, including in-memory overrides, not just
    # the source JSON files. Tuple keys are represented explicitly on the wire.
    db = {k:spatial.DB[k] for k in ('bodies','enemies','commands')}
    skills = [(i,mode,rule) for (i,mode),rule in sorted(spatial.SKILLS.items())]
    return _decode(json.dumps((db,spatial.MOVES,sp46.DATA,skills),
                              separators=(',',':'),sort_keys=True,allow_nan=False))
