"""Reads the game's character list. One process for one scan, so the page and the calculation never wait for it.

stdin: a JSON line {"pictures":[sizes]} or {}, the bytes of the pictures, later "finish". stdout: JSON lines
{update}, then {result} or {error}. After the result of the game window it waits; "go" reads on with everything that is
known already. The server ends it. Pictures stay in memory. Nothing is sent to the game.

NOTE_FAKE_SCAN, for tests and screenshots: JSON {steps:[{after, ...update}], auto, end:{result}, pictures:{result},
frames:folder, every:n (only each n-th picture), more:{the same for the part after "go"}}. When it is set, the game window is never looked for.
"""
import json
import os
from pathlib import Path
import sys
import threading

sys.path.insert(0,str(Path(__file__).resolve().parent/"scan"))


def fake_watch(play,update,stop,known):
    now = dict(values={},unsure=[])|known|dict(state="not_found")
    update(dict(now))
    for step in play.get("steps",[]):
        if stop.wait(step.get("after",.1)):
            break
        if step.get("crash"):
            os._exit(3)
        now.update({k:v for k,v in step.items() if k!="after"})
        update(dict(now))
    if not play.get("auto"):
        stop.wait()
    return play.get("end",now)


def keep(module):
    """watch() makes its collector itself. Here every part of a scan gets the same one."""
    make,kept = module.Collector,[]

    def collector(*args,**more):
        if not kept:
            kept.append(make(*args,**more))
        return kept[0]
    module.Collector = collector


def frames(folder,every=1):
    """A recorded scroll as the source of the real reader: every picture twice, as if the list stood still."""
    from PIL import Image
    files,calls = sorted(Path(folder).iterdir())[::every],iter(range(10**9))
    return lambda:Image.open(files[min(next(calls)//2,len(files)-1)]).convert("RGB")


class Counted(list):
    """The pictures, telling which one is being read."""
    update = None

    def __iter__(self):
        for n,data in enumerate(super().__iter__()):
            self.update(dict(state="ok",done=n))
            yield data


def read_pictures(pictures,update):
    """read() compares all pictures: a character with two different values comes back as unsure."""
    import roster_scan
    pictures = Counted(pictures)
    pictures.update = update
    found = roster_scan.read(pictures)
    return dict(values=found["values"],unsure=found["unsure"],bad=sum(not p["ok"] for p in found["images"]))


def main():
    out = os.fdopen(os.dup(1),"w",encoding="utf-8",newline="\n",buffering=1)
    os.dup2(2,1)
    sys.stdout = sys.stderr
    stop,go,source = threading.Event(),threading.Event(),sys.stdin.buffer
    job = json.loads(source.readline())
    pictures = [source.read(n) for n in job.get("pictures",[])]
    play = json.loads(os.environ["NOTE_FAKE_SCAN"]) if "NOTE_FAKE_SCAN" in os.environ else None

    def orders():
        for line in source:
            if line.strip()==b"finish":
                stop.set()
            elif line.strip()==b"go":
                stop.clear()
                go.set()
        os._exit(0)                                 # the server is gone

    def send(**row):
        out.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+"\n")

    def update(row):
        row["unsure"] = [{k:v for k,v in q.items() if k!="crop"} for q in row.get("unsure",[])]
        send(update=row)

    threading.Thread(target=orders,daemon=True).start()
    try:
        if pictures:
            result = play["pictures"] if play and "pictures" in play else read_pictures(pictures,update)
        elif play is None or "frames" in play:
            import window_capture
            keep(window_capture)
        known = {}
        while not pictures:
            if play is not None and "frames" not in play:
                result = fake_watch(play,update,stop,known)
            else:
                more = dict(source=frames(play["frames"],play.get("every",1))) if play else {}
                result = window_capture.watch(update,stop,auto_finish=True,trust_moving=True,**more)
            known = result
            send(result=result)
            go.wait()
            go.clear()
            play = play and play.get("more",{})
        send(result=result)
    except Exception as exc:                        # the type only: a message could hold what was on the screen
        send(error=type(exc).__name__)
