"""Read-only adapter to the snapshot prepared by app/tools."""
import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parents[1] / "app/tools"))
import party_eval as old
import estimate as model


@lru_cache(maxsize=1)
def data():
    from db_roster import supplement
    return supplement(old.Evaluator())


def reference(q):
    result = data().evaluate(q)
    f, b = result["fight"], result["budget"]
    return dict(backFC=round(b["count"], 5), D=round(f["D"]), G=round(f["G"], 5),
                supportedD=round(f["supportedD"]), branches=[
                    dict(count=s["count"], times=list(s["times"]), weight=s["weight"])
                    for s in b["scenarios"]])


def frozen():
    return old.read(HERE / "baseline_v0.json")
