"""The icon in the notification area of Windows, as long as the program lives: opens the page, ends the program.
A hidden window with a thread of its own. A message-only window would not hear that Explorer has started again.
NOTE_NO_TRAY: none, for tests. NOTE_FAKE_TRAY=<file>: everything but the icon itself, which is written there line by line."""
import ctypes
from ctypes import wintypes as w
import json
import logging
import os
import threading
import time

CLASS = "AbyssPartyNoteTray"
OPEN,QUIT = 1,2                                     # commands of the menu
CLICK,REFRESH,LEAVE = 0x8001,0x8002,0x8003          # messages of our own
SMALL = 49                                          # SM_CXSMICON
TWICE = 1.                                          # seconds: a double click and Enter say it twice
ADD,MODIFY,DELETE,VERSION = 0,1,2,4                 # Shell_NotifyIconW
TRIES = 20                                          # one a second. After that only when the taskbar is made anew

U,S,K = (ctypes.WinDLL(n,use_last_error=True) for n in ("user32","shell32","kernel32"))
PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t,w.HWND,w.UINT,w.WPARAM,w.LPARAM)


class Class(ctypes.Structure):
    _fields_ = [("style",w.UINT),("proc",PROC),("extra",ctypes.c_int),("more",ctypes.c_int),("instance",w.HINSTANCE),("icon",w.HANDLE),
                ("cursor",w.HANDLE),("brush",w.HANDLE),("menu",w.LPCWSTR),("name",w.LPCWSTR)]


class Icon(ctypes.Structure):
    """NOTIFYICONDATAW"""
    _fields_ = [("size",w.DWORD),("hwnd",w.HWND),("id",w.UINT),("flags",w.UINT),("message",w.UINT),("icon",w.HANDLE),("tip",w.WCHAR*128),
                ("state",w.DWORD),("mask",w.DWORD),("info",w.WCHAR*256),("version",w.UINT),("title",w.WCHAR*64),("kind",w.DWORD),
                ("guid",ctypes.c_byte*16),("balloon",w.HANDLE)]


def _types(dll,**rows):
    for name,(result,*args) in rows.items():
        call = getattr(dll,name)
        call.restype,call.argtypes = result,args


_types(U,DefWindowProcW=(ctypes.c_ssize_t,w.HWND,w.UINT,w.WPARAM,w.LPARAM),RegisterClassW=(w.ATOM,ctypes.POINTER(Class)),
       UnregisterClassW=(w.BOOL,w.LPCWSTR,w.HINSTANCE),
       CreateWindowExW=(w.HWND,w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,*[ctypes.c_int]*4,w.HWND,w.HANDLE,w.HINSTANCE,w.LPVOID),
       DestroyWindow=(w.BOOL,w.HWND),PostMessageW=(w.BOOL,w.HWND,w.UINT,w.WPARAM,w.LPARAM),RegisterWindowMessageW=(w.UINT,w.LPCWSTR),
       GetMessageW=(ctypes.c_int,ctypes.POINTER(w.MSG),w.HWND,w.UINT,w.UINT),DispatchMessageW=(ctypes.c_ssize_t,ctypes.POINTER(w.MSG)),
       PostQuitMessage=(None,ctypes.c_int),SetTimer=(ctypes.c_size_t,w.HWND,ctypes.c_size_t,w.UINT,w.LPVOID),
       CreatePopupMenu=(w.HANDLE,),AppendMenuW=(w.BOOL,w.HANDLE,w.UINT,ctypes.c_size_t,w.LPCWSTR),DestroyMenu=(w.BOOL,w.HANDLE),EndMenu=(w.BOOL,),
       SetMenuDefaultItem=(w.BOOL,w.HANDLE,w.UINT,w.UINT),SetForegroundWindow=(w.BOOL,w.HWND),
       TrackPopupMenuEx=(w.BOOL,w.HANDLE,w.UINT,ctypes.c_int,ctypes.c_int,w.HWND,w.LPVOID),DestroyIcon=(w.BOOL,w.HANDLE),
       LoadImageW=(w.HANDLE,w.HINSTANCE,w.LPCWSTR,w.UINT,ctypes.c_int,ctypes.c_int,w.UINT),FindWindowW=(w.HWND,w.LPCWSTR,w.LPCWSTR))
_types(S,Shell_NotifyIconW=(w.BOOL,w.DWORD,ctypes.POINTER(Icon)))
_types(K,GetModuleHandleW=(w.HMODULE,w.LPCWSTR))


def wanted():
    return "NOTE_FAKE_TRAY" in os.environ or not {"NOTE_NO_TRAY","NOTE_NO_BROWSER"}&set(os.environ)


def notify(message,data):
    file = os.environ.get("NOTE_FAKE_TRAY")
    if not file:
        return bool(S.Shell_NotifyIconW(message,ctypes.byref(data)))
    with open(file,"a",encoding="utf-8") as out:
        out.write(json.dumps(dict(do=message,hwnd=data.hwnd,pid=os.getpid(),tip=data.tip),ensure_ascii=False)+"\n")
    return True


def icon_size():
    """In pixels, of the taskbar's screen. Before Windows 10 1607: of the system."""
    try:
        bar = U.FindWindowW("Shell_TrayWnd",None)
        return U.GetSystemMetricsForDpi(SMALL,U.GetDpiForWindow(w.HWND(bar)) if bar else U.GetDpiForSystem())
    except AttributeError:
        return U.GetSystemMetrics(SMALL)


def load(path,size):
    """A size that the file does not have is made from the next larger one; LoadImageW alone would drop lines of the drawing."""
    icon = w.HANDLE()
    try:
        done = ctypes.WinDLL("comctl32").LoadIconWithScaleDown(None,ctypes.c_wchar_p(str(path)),size,size,ctypes.byref(icon))
        if done==0 and icon:
            return icon.value
    except (OSError,AttributeError):
        pass
    return U.LoadImageW(None,str(path),1,size,size,0x10)


class Tray:
    def __init__(self,path,texts,on_open,on_quit):
        """texts() -> dict(tip, open, quit), of this moment."""
        self.path,self.texts,self.actions = path,texts,{OPEN:on_open,QUIT:on_quit}
        self.hwnd = self.icon = None
        self.there,self.shown,self.tries,self.opened = False,None,0,-TWICE
        self.ready = threading.Event()              # the window is there, or never will be
        self.thread = threading.Thread(target=self._run,daemon=True)

    def start(self):
        self.thread.start()

    def refresh(self):
        self._post(REFRESH)

    def close(self):
        if self.thread.is_alive():
            self.ready.wait(2)
            self._post(LEAVE)
            self.thread.join(3)

    def _post(self,message):
        if self.hwnd:
            U.PostMessageW(self.hwnd,message,0,0)

    def _run(self):
        instance,made = K.GetModuleHandleW(None),False
        try:
            try:
                U.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))         # else every size would be that of 100 %
            except AttributeError:
                pass
            self.again = U.RegisterWindowMessageW("TaskbarCreated")
            kind = Class(proc=PROC(self._message),instance=instance,name=CLASS)
            made = bool(U.RegisterClassW(ctypes.byref(kind)))
            hwnd = U.CreateWindowExW(0,CLASS,CLASS,0,0,0,0,0,None,None,instance,None)
            if not hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            for message in (self.again,CLICK):      # also from an Explorer with fewer rights than this program
                U.ChangeWindowMessageFilterEx(w.HWND(hwnd),message,1,None)
            self.hwnd = hwnd
            self._update()
            U.SetTimer(hwnd,1,1000,None)
            self.ready.set()
            message = w.MSG()
            while U.GetMessageW(ctypes.byref(message),None,0,0)>0:
                U.DispatchMessageW(ctypes.byref(message))
        except Exception as exc:
            logging.warning("no icon in the notification area: %s",exc)
        finally:
            self.hwnd = None
            self.ready.set()
            if made:
                U.UnregisterClassW(CLASS,instance)

    def _message(self,hwnd,message,wparam,lparam):
        try:
            if self._handle(hwnd,message,wparam,lparam):
                return 0
        except Exception:
            logging.exception("tray")
        return U.DefWindowProcW(hwnd,message,wparam,lparam)

    def _handle(self,hwnd,message,wparam,lparam):
        if message==CLICK:
            what = lparam&0xffff
            if what in (0x400,0x401):               # NIN_SELECT, NIN_KEYSELECT
                self._do(OPEN)
            elif what==0x7b:                        # WM_CONTEXTMENU
                self._menu(hwnd,*(ctypes.c_short(wparam>>k&0xffff).value for k in (0,16)))
        elif message==0x111:                        # WM_COMMAND
            self._do(wparam&0xffff)
        elif message in (REFRESH,0x113):            # WM_TIMER
            self._update()
        elif message==self.again:
            self.there,self.tries = False,0
            self._update()
        elif message==0x10 or message==0x16 and wparam:         # WM_CLOSE from outside, WM_ENDSESSION
            self._do(QUIT)
        elif message==LEAVE:
            U.EndMenu()
            if self.there:
                self._notify(DELETE)
            U.DestroyWindow(hwnd)
        elif message==2:                            # WM_DESTROY
            if self.icon:
                U.DestroyIcon(self.icon)
            U.PostQuitMessage(0)
        else:
            return False
        return True

    def _do(self,command):
        if command==OPEN:
            now = time.monotonic()
            if now-self.opened<TWICE:
                return
            self.opened = now
        if command in self.actions:
            threading.Thread(target=self.actions[command],daemon=True).start()

    def _notify(self,message,tip="",flags=0):
        return notify(message,Icon(size=ctypes.sizeof(Icon),hwnd=self.hwnd,id=1,flags=flags,message=CLICK,icon=self.icon,tip=tip[:127],version=4))

    def _update(self):
        """Puts the icon there, or changes what is different now."""
        size,tip = icon_size(),self.texts()["tip"]
        if self.there and self.shown==(size,tip) or not self.there and self.tries>=TRIES:
            return
        if not self.icon or self.shown and self.shown[0]!=size:
            old,self.icon = self.icon,load(self.path,size)
        else:
            old = None
        done = self._notify(MODIFY if self.there else ADD,tip,0x87)         # message, icon, tip, and the tip is shown
        if not self.there:
            self.tries += 1
            if done:
                self._notify(VERSION)
            elif self.tries==1:
                logging.warning("the notification area did not take the icon")
        self.there,self.shown = done,(size,tip)
        if old:
            U.DestroyIcon(old)

    def _menu(self,hwnd,x,y):
        texts,menu = self.texts(),U.CreatePopupMenu()
        for command in (OPEN,QUIT):
            U.AppendMenuW(menu,0,command,texts["open" if command==OPEN else "quit"])
        U.SetMenuDefaultItem(menu,OPEN,0)
        U.SetForegroundWindow(hwnd)                 # else a click beside the menu would not close it
        U.TrackPopupMenuEx(menu,0x2|0x20,x,y,hwnd,None)         # above the taskbar, with either button. The choice comes as WM_COMMAND
        U.PostMessageW(hwnd,0,0,0)
        U.DestroyMenu(menu)
