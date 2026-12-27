"""PC판 ドットアビス / ドットアビスX 창을 찍어 캐릭터 목록을 읽는다. ctypes + Pillow만 쓴다.

하는 일: 창 제목·창 종류로 찾기, 그 창의 그림 받기, 사용자가 손으로 스크롤하는 동안 읽어 합치기.
하지 않는 일: 게임 프로세스 열기, 명령줄·메모리·통신 읽기, 키·마우스 입력, 창 앞으로 꺼내기·옮기기.
"""
import collections, ctypes, itertools, os, sys, threading, time
from contextlib import contextmanager
from ctypes import wintypes as W
from PIL import Image, ImageChops
import roster_scan as R

TITLES = ("ドットアビス", "ドットアビスX")
CLASS = "UnityWndClass"
FAST, SURE, CHECK = .13, .4, 3     # 초: 목록이 보일 때 찍는 간격, 이만큼 그대로면 멈춘 그림, 다 본 뒤 한 번 더 확인하는 데 쓰는 시간

u, g, dwm = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32"), ctypes.WinDLL("dwmapi")
kernel = ctypes.WinDLL("kernel32")
H, V, I, B = W.HWND, ctypes.c_void_p, ctypes.c_int, W.BOOL
_ENUM = ctypes.WINFUNCTYPE(B, H, W.LPARAM)
_MON = ctypes.WINFUNCTYPE(B, V, V, ctypes.POINTER(W.RECT), W.LPARAM)
_UINTP = ctypes.POINTER(W.UINT)
for f, res, args in (
        (u.EnumDisplayMonitors, B, (V, ctypes.POINTER(W.RECT), _MON, W.LPARAM)),
        (u.GetDisplayConfigBufferSizes, W.LONG, (W.UINT, _UINTP, _UINTP)),
        (u.QueryDisplayConfig, W.LONG, (W.UINT, _UINTP, V, _UINTP, V, V)),
        (u.DisplayConfigGetDeviceInfo, W.LONG, (V,)), (kernel.SetThreadPriority, B, (V, I)),
        (u.EnumWindows, B, (_ENUM, W.LPARAM)), (u.IsWindow, B, (H,)), (u.IsWindowVisible, B, (H,)), (u.IsIconic, B, (H,)),
        (u.GetClassNameW, I, (H, W.LPWSTR, I)), (u.GetWindowTextW, I, (H, W.LPWSTR, I)), (u.GetClientRect, B, (H, ctypes.POINTER(W.RECT))),
        (u.GetWindowRect, B, (H, ctypes.POINTER(W.RECT))), (u.ClientToScreen, B, (H, ctypes.POINTER(W.POINT))), (u.GetWindow, H, (H, W.UINT)),
        (u.GetDC, V, (H,)), (u.ReleaseDC, I, (H, V)), (u.PrintWindow, B, (H, V, W.UINT)), (u.GetSystemMetrics, I, (I,)),
        (u.SetThreadDpiAwarenessContext, V, (V,)), (u.MonitorFromWindow, V, (H, W.DWORD)), (u.GetMonitorInfoW, B, (V, V)),
        (g.CreateCompatibleDC, V, (V,)), (g.CreateDIBSection, V, (V, V, W.UINT, ctypes.POINTER(V), V, W.DWORD)), (g.SelectObject, V, (V, V)),
        (g.DeleteObject, B, (V,)), (g.DeleteDC, B, (V,)), (g.BitBlt, B, (V, I, I, I, I, V, I, I, W.DWORD)), (g.GdiFlush, B, ()),
        (dwm.DwmGetWindowAttribute, ctypes.c_long, (H, W.DWORD, V, W.DWORD))):
    f.restype, f.argtypes = res, args


class _BMI(ctypes.Structure):
    _fields_ = [("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG), ("biPlanes", W.WORD), ("biBitCount", W.WORD), ("biCompression", W.DWORD),
                ("biSizeImage", W.DWORD), ("x", W.LONG), ("y", W.LONG), ("used", W.DWORD), ("imp", W.DWORD), ("colors", W.DWORD * 3)]


class CaptureError(Exception):
    """code: not_found | several | minimized | closed | covered | off_screen | blank | failed"""
    TEXT = dict(not_found="ドットアビス 창을 찾지 못했습니다. 게임을 켜 주세요.", several="ドットアビス 창이 둘 이상입니다. 하나만 남겨 주세요.",
                minimized="게임 창이 최소화되어 있습니다. 창을 다시 열어 주세요.", closed="게임 창이 닫혔습니다.",
                covered="다른 창이 게임을 가리고 있습니다. 게임 창이 다 보이게 해 주세요.", off_screen="게임 창이 화면 밖으로 나가 있습니다. 창 전체가 보이게 해 주세요.",
                blank="게임 화면이 빈 그림으로 찍힙니다. 사진 붙여넣기를 이용해 주세요.", failed="게임 화면을 찍지 못했습니다. 사진 붙여넣기를 이용해 주세요.")

    def __init__(self, code): super().__init__(self.TEXT[code]); self.code = code


@contextmanager
def _dpi():
    """이 스레드만 잠깐 모니터별 배율 인식(v2)으로 바꾼다. 부르는 프로그램의 설정은 그대로다."""
    old = u.SetThreadDpiAwarenessContext(V(-4))
    try: yield
    finally:
        if old: u.SetThreadDpiAwarenessContext(old)


def _text(fn, hwnd):
    b = ctypes.create_unicode_buffer(256); fn(hwnd, b, 256); return b.value


def _cloaked(hwnd):
    v = W.DWORD(); dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(v), 4); return bool(v.value)


def find(titles=TITLES, cls=CLASS):
    """게임 창 핸들. 못 찾으면 CaptureError."""
    hits = []
    def each(hwnd, _):
        if u.IsWindowVisible(hwnd) and _text(u.GetClassNameW, hwnd) == cls and _text(u.GetWindowTextW, hwnd) in titles and not _cloaked(hwnd): hits.append(hwnd)
        return True
    u.EnumWindows(_ENUM(each), 0)
    if not hits: raise CaptureError("not_found")
    if len(hits) > 1: raise CaptureError("several")
    if u.IsIconic(hits[0]): raise CaptureError("minimized")
    return hits[0]


def _client(hwnd):
    r, p = W.RECT(), W.POINT(0, 0)
    if not u.GetClientRect(hwnd, ctypes.byref(r)) or not u.ClientToScreen(hwnd, ctypes.byref(p)): raise CaptureError("closed")
    return p.x, p.y, r.right, r.bottom


def _bitmap(w, h, draw):
    """32비트 그림을 만들어 draw(dc)로 채운다."""
    dc = g.CreateCompatibleDC(None); bits = V(); info = _BMI(40, w, -h, 1, 32, 0)
    if not dc: raise CaptureError("failed")
    bmp = old = None
    try:
        bmp = g.CreateDIBSection(dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
        if not bmp or not bits.value: raise CaptureError("failed")
        old = g.SelectObject(dc, bmp)
        if not old: raise CaptureError("failed")
        ok = draw(dc); g.GdiFlush()
        return Image.frombuffer("RGB", (w, h), (ctypes.c_char * (w * h * 4)).from_address(bits.value), "raw", "BGRX", 0, 1).copy() if ok else None
    finally:
        if old: g.SelectObject(dc, old)
        if bmp: g.DeleteObject(bmp)
        g.DeleteDC(dc)


def _blank(im):
    """검거나 한 가지 색뿐인 그림"""
    return im is None or max(b - a for a, b in im.resize((64, 36), Image.BOX).getextrema()) < 8


def _over(hwnd, box):
    """게임보다 앞에 있으면서 겹치는 창이 있는지(투명한 덧씌우기 창도 가린 것으로 본다)"""
    x, y, w, h = box; top = u.GetWindow(hwnd, 3)
    seen = {hwnd}
    while top:
        if top in seen: return True
        seen.add(top)
        if u.IsWindowVisible(top) and not u.IsIconic(top) and not _cloaked(top):
            r = W.RECT()
            if dwm.DwmGetWindowAttribute(top, 9, ctypes.byref(r), 16) != 0: u.GetWindowRect(top, ctypes.byref(r))
            if min(r.right, x + w) > max(r.left, x) and min(r.bottom, y + h) > max(r.top, y): return True
        top = u.GetWindow(top, 3)
    return False


def _on_screen(x, y, w, h):
    """모니터 사각형들을 빼고도 창이 남으면 화면 밖이다."""
    left = [(x, y, x + w, y + h)]
    def each(mon, dc, rect, data):
        m = rect.contents; rest = []
        for a, b, c, d in left:
            l, t, r, bot = max(a, m.left), max(b, m.top), min(c, m.right), min(d, m.bottom)
            if l >= r or t >= bot: rest.append((a, b, c, d)); continue
            if a < l: rest.append((a, b, l, d))
            if c > r: rest.append((r, b, c, d))
            if b < t: rest.append((l, b, r, t))
            if d > bot: rest.append((l, bot, r, d))
        left[:] = rest
        return True
    return bool(u.EnumDisplayMonitors(None, None, _MON(each), 0)) and not left


def _screen_copy(hwnd, box):
    x, y, w, h = box; vx, vy, vw, vh = (u.GetSystemMetrics(i) for i in (76, 77, 78, 79))
    if x < vx or y < vy or x + w > vx + vw or y + h > vy + vh or not _on_screen(*box): raise CaptureError("off_screen")
    if _over(hwnd, box): raise CaptureError("covered")
    scr = u.GetDC(None)
    try: im = _bitmap(w, h, lambda dc: g.BitBlt(dc, 0, 0, w, h, V(scr), x, y, 0x00CC0020))
    finally: u.ReleaseDC(None, V(scr))
    if _over(hwnd, box) or _client(hwnd) != box: raise CaptureError("covered")     # 찍는 사이에 가려졌으면 버린다
    return im


def grab(hwnd, way=None):
    """창 안쪽을 실제 픽셀로 찍는다 → (그림, "print" | "screen"). way로 한쪽만 시킬 수 있다(시험용)."""
    with _dpi():
        if not u.IsWindow(hwnd): raise CaptureError("closed")
        if u.IsIconic(hwnd): raise CaptureError("minimized")
        box = _client(hwnd); w, h = box[2:]
        if w < 64 or h < 64: raise CaptureError("minimized")
        if way != "screen":
            im = _bitmap(w, h, lambda dc: u.PrintWindow(hwnd, V(dc), 3))           # 3 = 창 안쪽만 + 합성된 화면 그대로
            if not _blank(im): return im, "print"
            if way == "print": raise CaptureError("blank")
        im = _screen_copy(hwnd, box)
        if _blank(im): raise CaptureError("blank")
        return im, "screen"


def hdr_on(hwnd):
    """그 창이 있는 모니터의 HDR(고급 색) 켜짐 여부. 모르면 None."""
    try:
        import struct
        mi = ctypes.create_string_buffer(104); struct.pack_into("I", mi, 0, 104)
        monitor = u.MonitorFromWindow(hwnd, 2)
        if not monitor or not u.GetMonitorInfoW(monitor, mi): return None
        want = mi.raw[40:104].decode("utf-16-le").split("\0")[0]; np, nm = W.UINT(), W.UINT()
        if not want or u.GetDisplayConfigBufferSizes(2, ctypes.byref(np), ctypes.byref(nm)): return None
        paths, modes = ctypes.create_string_buffer(72 * np.value), ctypes.create_string_buffer(64 * nm.value)
        if u.QueryDisplayConfig(2, ctypes.byref(np), paths, ctypes.byref(nm), modes, None): return None
        for i in range(np.value):
            p = paths.raw[i * 72:i * 72 + 72]
            name = ctypes.create_string_buffer(struct.pack("II", 1, 84) + p[0:12], 84)
            if u.DisplayConfigGetDeviceInfo(name): continue
            if name.raw[20:84].decode("utf-16-le").split("\0")[0] != want: continue
            col = ctypes.create_string_buffer(struct.pack("II", 9, 32) + p[20:32], 32)
            if u.DisplayConfigGetDeviceInfo(col): return None
            return bool(struct.unpack_from("I", col, 20)[0] & 2)
    except Exception: pass
    return None


# ───────────────────────── 지켜보기 ─────────────────────────
class Shot:
    """찍은 그림 한 장. still = SURE초 뒤에도 그대로였음(멈춰 있음), rows = 막대로 셈한 온전히 보이는 줄(모르면 None), sent = 읽을 줄에 세웠음, must = 다 읽은 줄뿐이어도 읽음, size = 자르기 전 크기"""
    def __init__(self, im, rows=None):
        if im.mode != "RGB": im = im.convert("RGB")
        self.im, self.still, self.todo, self.retry, self.at, self.rows, self.sent, self.must, self.size = im, False, None, 0, time.perf_counter(), rows, False, False, im.size
        self.mini = im.resize((160, 90), Image.BOX, box=(im.width * .05, im.height * .18, im.width * .95, im.height * .85)).convert("L")

    def same(self, other):
        """멈춰 있을 때도 카드가 반짝이고 알림이 뜬다: 실제 화면에서 멈춤은 다른 칸이 4% 이하, 스크롤 중은 38% 이상이었다."""
        return self.size == other.size and sum(ImageChops.difference(self.mini, other.mini).histogram()[13:]) < .05 * 160 * 90


class Collector:
    """그림을 차례로 받아 합친다. 누가 스크롤하는지, 어떤 순서인지는 상관하지 않는다."""
    def __init__(self, trust_moving=False):
        """trust_moving: 움직이는 중에 한 번만 읽은 값도 결과에 넣는다. 확정은 아니라서 계속 다시 읽고, 다르게 읽히면 확인으로 보낸다"""
        self.trust = trust_moving; self.values, self.pending, self.tries, self.conflict, self.asks = {}, {}, {}, {}, []
        self.lay = R.Layout(); self.bar = None; self.ends = [False, False]; self.filters = set(); self.reads = 0; self._crop = {}
        self.want, self.grid, self.area, self.bad = {}, {}, {}, 0      # 줄마다 더 필요한 그림 수(없으면 못 본 줄), 창 크기마다 읽은 격자와 목록 자리, 목록이 아닌 그림이 이어진 수
        self.lock = threading.RLock()

    def feed(self, shot):
        """그림 하나를 읽는다 → {ok, reason, ...}"""
        self.reads += 1; im = shot.im
        with self.lock: still = shot.still; self.bad += 1
        try: r = R._read_one(im, 0, skip=set(self.values) - set(self.conflict), side=max(shot.size))
        except Exception as e: return dict(ok=False, reason=f"읽는 중 오류 ({type(e).__name__})")
        shot.todo = []; shot.im = None
        if not r["ok"]: return r
        bar = R.scrollbar(im, r["grid"])
        with self.lock:
            self.bad = 0
            if bar and im.size == shot.size:                   # 자르지 않은 그림에서만 배운다. 왼쪽은 여섯 칸까지 늘 남긴다
                X, s = self.grid[shot.size] = r["grid"]; x0 = min([X - 5 * R.PITCH_X * s] + [c["box"][0] for c in r["cells"]])
                self.area[shot.size] = tuple(int(v) // 4 * 4 for v in (max(0, x0 - 40 * s), max(0, bar["track"][0] - 120 * s), min(im.width, X + 320 * s), min(im.height, bar["track"][1] + 40 * s)))
        self.bar = bar or self.bar; cells = []; X, s = r["grid"]
        base = next((c["col"] + round((X - c["box"][0]) / R.PITCH_X / s) for c in r["cells"]), 0)     # 열은 맨 오른쪽 열부터 센다: 그림을 잘라도 번호가 같다
        who = lambda c: c["id"] or (c["guesses"][0]["id"] if c.get("id_sure") else None)
        counts = collections.Counter(who(c) for c in r["cells"] if c["state"] != "cut")
        for c in r["cells"]:
            if c["state"] == "cut": continue
            i = who(c); item = None; duplicate = bool(i and counts[i] > 1)
            if duplicate:
                c = dict(c, state="full", id=None, reason="한 사진에 같은 캐릭터가 두 번 나옴",
                         guesses=c.get("guesses") or [dict(id=i, score=c.get("score"))])
                i = None
            if c["state"] != "known":
                crop = None if i in self.values and c["id"] else R._thumb(im, (c["box"][0], c["box"][1], (c["box"][2] - c["box"][0]) / R.CARD_W))
                if c["id"]: self._crop[i] = crop or self._crop.get(i); self._value(i, c["value"], still); shot.todo.append((i, c["value"]))
                else:
                    item = dict(reason=c["reason"], value=c["value"], guesses=c["guesses"], crop=crop, id=i, still=still, duplicate=duplicate)
                    shot.todo.append(item)
            if item and i not in self.values:
                with self.lock: shot.retry += 1
            cells.append((i, c["row"], c["col"] - base, item))
        epoch = self.lay.epoch
        self.lay.add(cells, bar, r["grid"], {c["row"]: c["box"][1] for c in r["cells"] if c["state"] != "cut"}, [(ry, cx - base) for ry, cx in r["empty"]])
        if epoch != self.lay.epoch: self.ends = [False, False]; self.filters = set()      # 정렬·필터가 바뀜: 본 범위를 새로 센다
        if bar: self.ends = [self.ends[0] or bar["top"] < .015, self.ends[1] or bar["bottom"] > .985]
        self._compact({i for i, _, _, item in cells if i and not item})
        self.filters.add(R.filter_mark(im, r["grid"], bar)); self._wants()
        return r

    def _compact(self, read):
        """현재 정렬의 미해결 칸만 남긴다. 같은 자리면 멈춘 그림을 우선한다."""
        known = self.values.keys() | self.pending.keys()
        self.asks = []; loose = {}; parts = []; fixed = any(p["fixed"] for p in self.lay.parts)
        for p in self.lay.parts:
            settled = {q: i for i, q in p["pos"].items() if i in known}
            keep = {}
            for r, c, it in p["ask"]:
                # 중복은 이전 자리로 지우지 않고 그 칸을 다시 읽어야 푼다
                if it["duplicate"]:
                    if settled.get((r, c)) in read: continue
                elif it["id"] in known or (r, c) in settled: continue
                if not p["fixed"] and not p["pos"]:          # 줄을 이을 단서가 없으면 자리와 후보별로 묻는다
                    if fixed and not it["still"]: continue      # 화면이 나타나는 중의 그림: 자리를 아는 목록이 있으면 그 줄을 다시 읽으면 된다
                    guess = it["guesses"][0]["id"] if it["guesses"] else None
                    key = (r, c, guess)
                    if key in loose and loose[key]["still"] and not it["still"]: continue
                    loose[key] = it
                    continue
                old = keep.get((r, c))
                if not old or (it["duplicate"], it["still"]) >= (old["duplicate"], old["still"]): keep[r, c] = it
            p["ask"] = [(r, c, it) for (r, c), it in keep.items()]
            if p["pos"] or p["ask"]: parts.append(p)
            self.asks.extend(keep.values())
        if loose:
            parts.append(dict(fixed=False, pos={}, empty=set(), ask=[(r, c, it) for (r, c, _), it in loose.items()]))
            self.asks.extend(loose.values())
        self.lay.parts = parts

    def _wants(self):
        want = self.lay.wants(self.values, {i for i in self.pending if len(self.tries[i]) < 2})
        with self.lock: self.want = {**want, **{r: 0 for r, end in zip((-1, self.lay.rows), self.ends) if end}}

    def rows_in(self, im):
        """다 읽지 않고 스크롤 막대만 보고(약 0.5ms) 온전히 보이는 줄. 격자를 아직 모르면 게임 배치(가운데 맞춤, 높이 기준)로 짐작한다. 모르면 None"""
        with self.lock: grid, bad = self.grid.get(im.size), self.bad
        w, h = im.size; bar = R.scrollbar(im, grid or (w / 2 + 603 * h / 1080, h / 1080)) if bad < 2 else None
        return R.Layout.whole(bar) if bar else None

    def rank(self, shot):
        """읽는 차례: 못 본 줄(3) > 못 읽은 칸이 있는 줄(2) > 한 번 읽은 줄(1). 줄을 모르는 그림은 맨 앞"""
        return [9] if shot.rows is None else sorted((self.want.get(r, 3) for r in shot.rows), reverse=True)

    def confirm(self, shot):
        """이미 읽은 그림이 멈춰 있었다는 것이 뒤늦게 확인됨 → 미뤄 둔 값을 받아들인다."""
        for t in shot.todo or []:
            if isinstance(t, dict): t["still"] = True
            else: self._value(*t, True)
        done = bool(shot.todo); shot.todo = []; self._wants(); return done

    def _value(self, i, v, sure):
        """멈춘 그림이면 바로, 움직이는 중이면 두 그림이 같을 때만 받아들인다."""
        if i in self.values:
            if self.values[i] != v: self.conflict.setdefault(i, {self.values[i]}).add(v)
        elif sure or self.pending.get(i) == v: self.values[i] = v; self.pending.pop(i, None)
        else: self.pending[i] = v; self.tries.setdefault(i, set()).add(v)

    def _doubt(self):
        """아직 믿지 않는 값: trust_moving이면 서로 다르게 읽힌 것만, 아니면 한 번만 본 것 모두"""
        return {i: v for i, v in self.pending.items() if not self.trust or len(self.tries[i]) > 1}

    def progress(self):
        """seen_all: 목록을 맨 위부터 맨 아래까지 빈틈없이 봤는지. 스크롤 막대를 못 읽으면 None.
        gaps: 아직 못 본 줄 [(첫 줄, 끝 줄)] 1부터, again: 스치듯 한 번만 보여 다시 보면 좋은 줄, holes: 본 줄 안의 빈칸 수, rows: 목록의 줄 수
        near: gaps와 again마다 바로 위·아래 줄의 캐릭터(게임에는 줄 번호가 없어 이것으로 찾는다), columns: 한 줄의 카드 수"""
        m = self.lay.missing()
        if m is None: return dict(seen_all=None, gaps=[], again=[], holes=0, rows=None, near=[], columns=None)
        gaps = []; doubt = self._doubt()
        for r in m[0]:
            if gaps and gaps[-1][1] == r: gaps[-1][1] = r + 1
            else: gaps.append([r + 1, r + 1])
        again = sorted({p["pos"][i][0] + 1 for p in self.lay.parts if p["fixed"] for i in doubt if i in p["pos"]}); lines, columns = self.lay.lines()
        return dict(seen_all=not m[0] and not m[1] and not doubt and all(self.ends) and (self.lay.rows < 2 or columns == 6), gaps=[tuple(q) for q in gaps], again=again, holes=m[1], rows=self.lay.rows,
                    near=[self._near(lines, *q) for q in sorted([(a, b, "gap") for a, b in gaps] + [(r, r, "again") for r in again])], columns=columns)

    def _near(self, lines, a, b, kind):
        """a~b줄(1부터)의 위·아래에서 읽은 가장 가까운 줄. off = 몇 줄 떨어졌는지(보통 1, 없으면 0과 빈 목록)"""
        up, down = (next(((abs(r - n), lines[r - 1]) for r in rs if any(lines.get(r - 1, ()))), (0, [])) for n, rs in ((a, range(a - 1, 0, -1)), (b, range(b + 1, self.lay.rows + 1))))
        return dict(rows=[a, b], kind=kind, above=up[1], above_off=up[0], below=down[1], below_off=down[0], **(dict(row=lines.get(a - 1, [])) if kind == "again" else {}))

    def result(self):
        chars = R._load().chars; name = lambda i: dict(id=i, name=chars[str(i)]["ko"], name_ja=chars[str(i)]["ja"]); unsure = []; seen = set()
        for i, vs in self.conflict.items():
            unsure.append(dict(reason="그림마다 값이 다름: " + ", ".join(map(str, sorted(vs))), value=None, id_sure=True, guesses=[name(i)], crop=self._crop.get(i)))
        doubt = self._doubt(); values = {**self.values, **{i: v for i, v in self.pending.items() if i not in doubt}}
        for i, v in doubt.items():
            many = sorted(self.tries[i]); unsure.append(dict(reason="스크롤 중에 한 번만 보임" if len(many) == 1 else "그림마다 값이 다름: " + ", ".join(map(str, many)), value=v if len(many) == 1 else None, id_sure=True, guesses=[name(i)], crop=self._crop.get(i)))
        for a in sorted(self.asks, key=lambda a: not a["still"]):           # 멈춘 그림을 앞에
            key = a["id"] or id(a)
            if key in seen: continue
            seen.add(key); unsure.append(dict(reason=a["reason"], value=a["value"], id_sure=bool(a["id"]), crop=a["crop"], guesses=[{**name(q["id"]), "score": q["score"]} for q in a["guesses"]]))
        p = self.progress(); mark = "on" if "on" in self.filters else "off" if "off" in self.filters else None
        # complete는 '여기 없는 캐릭터는 보유하지 않음'이라고 믿어도 될 때만 참이다
        complete = None if p["seen_all"] is None else p["seen_all"] and mark == "off" and self.lay.end_sure() and all(q["id_sure"] for q in unsure)
        return dict(values={i: v for i, v in sorted(values.items()) if i not in self.conflict}, unsure=unsure, filter=mark, complete=complete,
                    position=self.bar and (self.bar["top"], self.bar["bottom"]), **p)


def watch(on_update, stop, hwnd=None, interval=0.5, titles=TITLES, cls=CLASS, drain=15.0, auto_finish=False, trust_moving=False, debug_dir=None, source=None):
    """사용자가 목록을 손으로 넘기는 동안 찍고 읽는다. 읽은 결과를 돌려준다.

    on_update(dict): 그림을 읽었거나 상태가 바뀔 때마다 이 함수를 부른 스레드에서 불린다.
    stop(threading.Event): 켜면 더 찍지 않고, 밀린 그림을 drain초까지만 마저 읽고 끝낸다. 그때까지 읽은 값은 그대로 남는다.
    auto_finish: 필터가 꺼지고 보유 목록을 모두 확인했으면 스스로 끝낸다.
    source: 창 대신 그림을 주는 함수(시험용). 게임에는 아무 입력도 보내지 않는다.
    찍기: 목록이 보이면 FAST초마다 찍고(코어 하나의 1/3까지) 막대로 보이는 줄을 셈해 더 필요한 줄이 있는 그림만 읽을 줄에 세운다. 막대를 모르면 바뀐 그림을 interval초마다 세운다.
    자동 스크롤을 붙이기로 하면 on_update의 gaps를 보는 바깥 코드가 맡는다(여기는 그림만 본다)."""
    c = Collector(trust_moving); q = collections.deque(); wake = threading.Event(); quit_ = threading.Event(); lock = c.lock; LIMIT = 300_000_000; info = dict(hdr=None, dropped=0); busy = []
    low = lambda: kernel.SetThreadPriority(V(-2), -1)          # -2 = 지금 스레드, 보통보다 낮게

    def put(kind, x):
        with lock: q.append((kind, x))
        wake.set()

    def spare(x, tight=False):
        """없어도 되는 그림인지: 그 줄들이 확정됐거나, 다른 그림이 이미 넉넉히(다 못 읽은 줄 3장, 12장 넘게 밀렸으면 2장, 한 번 읽은 줄 1장) 기다린다. 다 읽은 뒤 남은 것은 읽지 않고 버린다.
        tight = 메모리가 모자랄 때: 못 읽은 줄도 다른 그림이 1장 있으면 된다"""
        n = collections.Counter(r for y in [y for k, y in q if k == "new" and y is not x] + busy for r in y.rows or ()); w = c.want; most = 3 if len(q) < 12 else 2
        return x.rows is not None and all(n[r] >= (w.get(r, 3) > 1 if tight else most if w.get(r, 3) > 1 else w[r]) for r in x.rows)

    def trim(x):
        """목록 자리만 남긴다: 메모리와 읽는 시간이 준다. 막대가 제자리에 없으면(다른 화면일 수 있다) 그대로 둔다"""
        if x.im and x.rows is not None and x.im.size == x.size in c.area: x.im = x.im.crop(c.area[x.size])

    def send(x):
        pics = [(y, y.im) for k, y in q if k == "new"]
        if sum(im.width * im.height * 3 for _, im in pics if im) > LIMIT:            # 300MB 넘게 밀리면 다른 그림에도 있는 줄뿐인 것을, 없으면 이번 것을 버린다(빈 곳으로 드러난다)
            info["dropped"] += 1; old = next((y for y, _ in pics if spare(y, True)), None)
            if not old: return False
            q.remove(("new", old))
        trim(x); x.sent = True; put("new", x); return True

    def shoot():
        low(); hw = hwnd; last = state = monitor = None; n = tries = 0; cost = .03; sent = listed = -9.0
        while not (stop.is_set() or quit_.is_set()):
            t, cpu = time.perf_counter(), time.thread_time(); code = "ok"
            try:
                if source: im = source()
                else:
                    if not hw: hw = find(titles, cls)
                    current = u.MonitorFromWindow(hw, 2)
                    if current != monitor:
                        state = None
                        monitor = current; hdr = hdr_on(hw) if current else None
                        with lock: info["hdr"] = hdr
                    im, _ = grab(hw)
                if quit_.is_set(): break
                shot = Shot(im); shot.rows = c.rows_in(shot.im); listed = t if shot.rows is not None else listed
                with lock:
                    if quit_.is_set(): break
                    if not (last and shot.same(last) and shot.rows in (None, last.rows)): last = shot; tries = 0
                    elif not last.still:
                        if t - last.at > SURE:
                            last.still = True
                            if last.sent: put("still", last)
                    elif last.sent and last.retry and tries < 4 and t - last.at > 1.0: shot.still = True; last = shot; tries += 1
                    late = t - sent > interval - .05; idle = late and not q and not busy
                    added = False
                    if not last.sent and (late if last.rows is None else not spare(last) or idle):
                        last.must = idle
                        added = send(last)
                        if added: sent = t
                if added and debug_dir and not quit_.is_set():
                    n += 1; os.makedirs(debug_dir, exist_ok=True); im.save(os.path.join(debug_dir, f"{n:04}.webp"), quality=92)
            except CaptureError as e:
                code = e.code; last = None
                if code == "closed":
                    hw = monitor = None
                    with lock: info["hdr"] = None
            except Exception: code = "failed"; last = None
            if code != state: state = code; put("state", code)
            cost += (time.thread_time() - cpu - cost) * .2
            quit_.wait(max((FAST if t - listed < 2 else interval) - (time.perf_counter() - t), 2 * cost, .05))

    def pick():
        """다음 할 일: 멈춤 알림은 바로, 그림은 못 본 줄이 많은 것부터(같으면 먼저 찍은 것), 창 상태는 온 차례대로"""
        with lock:
            if not q: wake.clear(); return None, None
            i = next((n for n, (k, _) in enumerate(q) if k == "still"), 0)
            if q[i][0] == "new": i = max((n for n, _ in enumerate(itertools.takewhile(lambda y: y[0] == "new", q))), key=lambda n: c.rank(q[n][1]))
            kind, x = q[i]; del q[i]; busy[:] = [x] if kind == "new" else []; return kind, x

    low(); th = threading.Thread(target=shoot, daemon=True); th.start(); state, text, end, out, full = "ok", None, None, None, None
    try:
        while True:
            if stop.is_set() and end is None: end = time.perf_counter() + drain; quit_.set()
            full = (full or time.perf_counter()) if out and out["complete"] else None
            with lock:
                if end and (time.perf_counter() > end or not q and not th.is_alive()): break
                if auto_finish and full:
                    wait = CHECK * (3 if any(k == "new" and c.rank(y)[:1] > [1] for k, y in q) else 1)
                    if (not q and not out["unsure"]) or time.perf_counter() - full > wait: break
                kind, x = pick()
            if kind is None: wake.wait(.2); continue
            if kind == "state": state, text = x, None if x == "ok" else CaptureError.TEXT[x]
            elif kind == "still":
                if not c.confirm(x): continue
            elif not x.must and not any(c.rank(x)):
                with lock: x.im = None; busy.clear()
                continue
            else:
                r = c.feed(x)
                with lock:
                    busy.clear()
                    for k, y in q:
                        if k == "new": trim(y)
                state, text = ("ok", None) if r["ok"] else ("small" if r["reason"] == R.TOO_SMALL else "not_list", r["reason"])
            out = c.result()
            with lock: status = dict(waiting=len(q), **info)
            on_update(dict(state=state, message=text, known=len(out["values"]), **status, **out))
    finally:
        quit_.set()
        th.join(timeout=2)
    with lock: status = info.copy()
    return dict(stopped=stop.is_set(), reads=c.reads, **status, **c.result())


if __name__ == "__main__":
    ev = threading.Event()
    def show(d): print(f"[{d['state']}] 읽음 {d['known']} · 확인 {len(d['unsure'])} · 위치 {d['position']} · 빈 곳 {d['gaps']} · 필터 {d['filter']} {d['message'] or ''}", flush=True)
    try: r = watch(show, ev, auto_finish="--auto" in sys.argv, debug_dir=sys.argv[sys.argv.index("--debug") + 1] if "--debug" in sys.argv else None)
    except KeyboardInterrupt: sys.exit()
    print(r["values"])
