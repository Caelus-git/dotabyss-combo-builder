"""Calculator process. JSON lines: stdin {id,request,fast,one} / {cancel:id};
stdout {id,slow|update|result|cancelled|error|still|restart}.
fast: only when the fast way works, otherwise the answer is `still` (still slow). one: a single worker.
restart: the library is back, only a new process can use it."""
import json
import os
import queue
import sys
import threading
import traceback

import adapter


class Cancelled(BaseException):
    """BaseException: a calculator's own `except Exception` must not swallow it."""


class StillSlow(BaseException):
    pass


def refused(card):
    """-> why, or None. The calculator found the library but did not trust it. A running card names only the way it takes."""
    if not isinstance(card,dict):
        return None
    return (card.get("audit") or {}).get("backend_refused") or \
        ((card.get("versions") or {}).get("backend")=="python" and "calculates in Python") or None


def pipes():
    """-> private ends of stdin and stdout. The calculator and its processes see an empty stdin and stderr as stdout.
    A child that inherits the pipe which a thread is reading here hangs in its own start, and a print in it would
    break the protocol. A program without a console must be told about the new handles itself."""
    source,out = os.fdopen(os.dup(0),"rb"),os.fdopen(os.dup(1),"w",encoding="utf-8",newline="\n",buffering=1)
    nothing = os.open(os.devnull,os.O_RDONLY)
    os.dup2(nothing,0)
    os.close(nothing)
    os.dup2(2,1)
    sys.stdin,sys.stdout = open(0,closefd=False),sys.stderr
    if os.name=="nt":
        import ctypes
        import msvcrt
        k = ctypes.WinDLL("kernel32")
        k.SetStdHandle.argtypes = [ctypes.c_uint32,ctypes.c_void_p]
        for fd in range(3):
            k.SetStdHandle(2**32-10-fd,msvcrt.get_osfhandle(fd))
    return source,out


def main(spec_path=None):
    source,out = pipes()
    jobs,cancelled = queue.Queue(),set()

    def send(**row):
        out.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+"\n")

    def reader():
        for line in source:
            row = json.loads(line)
            if "cancel" in row:
                cancelled.add(row["cancel"])
            else:
                jobs.put(row)
        # The server is gone. Leave at once, whatever the calculator is doing.
        os._exit(0)

    threading.Thread(target=reader,daemon=True).start()
    recommend = missing = cfg = None
    slow = False
    while True:
        job = jobs.get()
        jid = job["id"]

        def look(card):
            nonlocal slow
            why = not slow and refused(card)
            if why:
                print("library:",why,file=sys.stderr)
                slow = True
                send(id=jid,slow=slow)
            if slow and job.get("fast"):
                raise StillSlow

        def on_progress(update=None,*_,**__):
            if jid in cancelled:
                raise Cancelled
            if update is not None:
                look(update)
                send(id=jid,update=update)

        try:
            if recommend is None:
                try:
                    cfg = adapter.spec(spec_path)
                    recommend,missing = adapter.load(cfg,job.get("one"))
                except Exception:
                    traceback.print_exc()
                    send(id=jid,error="calculator_load")
                    continue
            elif missing and adapter.loadable(cfg):
                send(id=jid,restart=True)
                continue
            on_progress()
            slow = missing
            send(id=jid,slow=slow)
            look(None)
            card = recommend(job["request"],on_progress)
            look(card)
            send(id=jid,result=card)
        except StillSlow:
            send(id=jid,still=True)
        except Cancelled:
            send(id=jid,cancelled=True)
        except Exception:
            traceback.print_exc()
            send(id=jid,error="calculator_failed")
