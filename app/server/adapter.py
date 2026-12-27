"""The only door to the calculator. calc/calculator.json (made by tools/bundle_calc.py) names the module, see APP_KO.md."""
import ctypes
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys

import contract

HERE = Path(__file__).resolve().parent
GB = 2**30
CPU = 80                        # percent of the PC that all calculation and scan processes may use together
SPARE = 2*GB                    # stays free: the game may be running
# Highest private memory measured with 93 characters and all ledger files: calculator 1059 MB (while it reads the ledger for
# a first card of 180 seconds; 856 MB in a row of twelve cards), each of its processes 470 MB.
MAIN,WORKER = 1200*2**20,600*2**20


def spec(path=None):
    path = Path(path) if path else HERE/"calc/calculator.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["_root"] = str((path.parent/data.get("path",".")).resolve())
    return data


def boss_path(path=None):
    """The configuration of the second calculator, for the bosses: the folder beside the first one, so that calc/ and the
    cards that were saved with it stay as they are. Another configuration (tests) names its own. None: no tab for them."""
    if path:
        other = json.loads(Path(path).read_text(encoding="utf-8")).get("boss")
        return Path(path).parent/other if other else None
    other = HERE/"calc_boss/calculator.json"
    return other if other.is_file() else None


def levels(cfg):
    """What can be chosen for the bosses: bundle_calc.py copies it from the calculator into its configuration."""
    return contract.level_lists(cfg.get("levels"))


def bond(cfg):
    """Whether it can calculate with every step of the affection."""
    return contract.takes_bond(cfg.get("bond"))


def describe(cfg):
    """Cheap facts for the server, without importing the calculator.
    versions = fingerprint of the listed files, so an updated calculator never shows old results."""
    root,digest = Path(cfg["_root"]),hashlib.sha256()
    for pattern in cfg.get("fingerprint") or [cfg["module"].replace(".","/")+".py"]:
        files = sorted(p for p in root.glob(pattern) if p.is_file())
        if not files:
            raise FileNotFoundError(f"fingerprint: {pattern}")
        for file in files:
            digest.update(file.relative_to(root).as_posix().encode()+b"\0"+file.read_bytes())
    extra = json.dumps(cfg.get("options",{}),sort_keys=True).encode()
    return dict(versions=dict(calculator=cfg["module"],files=digest.hexdigest()[:24],
                              options=hashlib.sha256(extra).hexdigest()[:12]),fake=bool(cfg.get("fake")))


def loadable(cfg):
    """The fast library starts on this PC. A missing runtime or a blocked file shows here, not after minutes."""
    if "library" not in cfg:
        return True
    try:
        ctypes.CDLL(str(Path(cfg["_root"])/cfg["library"]))
        return True
    except OSError as exc:
        print("library:",exc.__class__.__name__,exc,file=sys.stderr)
        return False


def room():
    """Bytes that programs can still get. Windows refuses memory by its commit limit, which can be lower than the free RAM."""
    if os.name!="nt":
        return 1024*GB

    class Status(ctypes.Structure):
        _fields_ = [("size",ctypes.c_uint32),("load",ctypes.c_uint32),
                    *((n,ctypes.c_uint64) for n in ("ram","ram_free","commit","commit_free","space","space_free","more"))]
    now = Status(size=ctypes.sizeof(Status))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(now)):
        return 0                # unknown: one worker
    return min(now.ram_free,now.commit_free)


def cpu():
    """--cpu, for measurements, comes to all processes by their environment."""
    return int(os.environ.get("NOTE_CPU",CPU))


def workers(cores,free):
    """The calculator itself keeps one core busy too. At least one: slow is better than nothing."""
    return max(1,min(12,cores*cpu()//100-1,(free-SPARE-MAIN)//WORKER))


def tight():
    """Another calculator that rests would cost the next one some of its workers."""
    cores = os.cpu_count() or 1
    return workers(cores,room())<workers(cores,1024*GB)


def load(cfg,one=False):
    """-> recommend(request, on_progress) -> card, and whether the library is missing. Runs in the worker process only.
    one: a single worker, whatever the free memory promises."""
    sys.path.insert(0,cfg["_root"])
    for name,value in cfg.get("env",{}).items():        # folders of the bundle, also for its own processes
        os.environ[name] = str(Path(cfg["_root"])/value)
    slow = not loadable(cfg)
    module = importlib.import_module(cfg["module"])
    fn,options = getattr(module,cfg.get("function","recommend")),dict(cfg.get("options",{}))
    if slow:
        options.update(cfg.get("without_library",{}))
    if cfg.get("workers")=="auto":      # once per calculator: another number would end all processes and start new ones
        cores,free = os.cpu_count() or 1,room()
        options.setdefault("workers",workers(cores,free))
        print(f"workers: {options['workers']} ({cores} logical cores, {free/GB:.1f} GB free)",file=sys.stderr)
    elif "workers" in cfg:              # a number: not one of the options, so the saved cards stay valid with another one
        options.setdefault("workers",cfg["workers"])
    if one and "workers" in options:
        options["workers"] = 1
        print("workers: 1, others have died twice",file=sys.stderr)
    if "ledger" in cfg:         # the folder with none/ and all/: the calculator chooses
        options["ledger"] = cfg["ledger"]
    return lambda request,on_progress:fn(request,on_progress,**options),slow
