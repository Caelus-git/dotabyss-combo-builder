"""キャラ一覧 화면 사진에서 보유 캐릭터와 돌파(0~9)를 읽는다. Pillow + 표준 라이브러리만 쓴다.

    from roster_scan import read
    결과 = read([파일 경로 | bytes | PIL.Image, ...])

좌표는 모두 '카드 좌표'다: 1920x1080 화면의 카드 왼쪽 위 바깥 모서리가 (0,0), 1단위 = 그 화면의 1픽셀.
"""
import base64, collections, io, json, math, os, re, statistics, sys, time
from math import sumprod
from PIL import Image, ImageChops, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
# ── 카드 치수(카드 좌표) ──
RING_W, RING_X, RING_B = 246, 7, 329        # 남색 테두리 폭, 왼쪽 끝, 아래 끝
PITCH_X, PITCH_Y = 292, 364
CARD_W, CARD_H = 260, 336
PORTRAIT = (18, 26, 242, 278)               # 초상화 224x252
# ── 기준값(tests의 측정으로 정함. ROSTER_SCAN_KO.md 참고) ──
MIN_SCALE = 0.55                            # 이보다 작으면 읽지 않음(1080판 대비 배율)
ID_SCORE, ID_MARGIN = 0.80, 0.15
KIND_SCORE, KIND_MARGIN = 0.65, 0.25
NUM_SCORE, NUM_MARGIN = 0.75, 0.08
ATTR_SCORE, ATTR_MARGIN = 0.70, 0.10


class _Refs:
    """data/의 견본. 처음 한 번만 읽는다."""
    def __init__(self):
        d = json.load(open(os.path.join(HERE, "data", "refs.json"), encoding="utf8"))
        self.chars, self.list = d["characters"], d["refs"]
        self.pw, self.ph = d["portrait"]; self.ms = d["mark_scale"]
        sheet = Image.open(os.path.join(HERE, "data", "portraits.png")).convert("RGBA")
        cols = d["cols"]
        self.art = [sheet.crop((i % cols * self.pw, i // cols * self.ph, (i % cols + 1) * self.pw, (i // cols + 1) * self.ph))
                    for i in range(len(self.list))]
        marks = Image.open(os.path.join(HERE, "data", "marks.png")).convert("RGBA")
        self.marks = {k: marks.crop(b) for k, b in d["marks"].items()}
        self.tiny, self.small = (14, 16), (28, 32)
        self.free = {s: _free_mask(*s) for s in (self.tiny, self.small, (self.pw, self.ph))}
        self.first = [self._tpl(a, self.tiny) for a in self.art]
        self.coarse = [self._tpl(a, self.small) for a in self.art]
        self._fine = {}
        self._mark = {}

    def _tpl(self, art, size):
        a = art if art.size == size else art.resize(size, Image.BOX)
        m = [1.0 if v > 235 and f else 0.0 for v, f in zip(a.getchannel("A").tobytes(), self.free[size])]
        return _template(a.convert("RGB"), m)

    def fine(self, i):
        if i not in self._fine:
            self._fine[i] = self._tpl(self.art[i], (self.pw, self.ph))
        return self._fine[i]

    def digit(self, d):
        if d not in self._mark:
            a = self.marks["dig_" + d]; bg = Image.new("RGBA", a.size, (55, 45, 40, 255)); bg.alpha_composite(a)
            self._mark[d] = _template(bg.getchannel("R"), [1.0] * (a.width * a.height))
        return self._mark[d]

    def mark(self, name):
        if name not in self._mark:
            a = self.marks[name]
            self._mark[name] = (a.size, _template(a.convert("RGB"), [1.0 if v > 128 else 0.0 for v in a.getchannel("A").tobytes()]))
        return self._mark[name]


def _free_mask(w, h):
    """초상화에서 다른 표시(등급·속성·문장·編成中·레벨·무기)가 덮지 않는 칸."""
    out = []
    for j in range(h):
        for i in range(w):
            x, y = (i + .5) * 224 / w, (j + .5) * 252 / h
            out.append(not (y < 38 or y > 208 or (x < 78 and y < 62) or (x > 174 and y < 48) or (x < 52 and 52 < y < 118)
                            or (x > 105 and y > 168) or (x < 62 and y > 196) or x < 4 or x > 220))
    return out


def _channels(im):
    return [list(map(float, c.tobytes())) for c in im.split()]


def _template(im, mask):
    n = sum(mask) or 1.0; chans = []; var = 0.0
    for c in _channels(im):
        mean = sumprod(mask, c) / n
        z = [m * (v - mean) for m, v in zip(mask, c)]
        var += sumprod(z, z); chans.append(z)
    return mask, n, chans, math.sqrt(var) + 1e-6


def _ncc(px, sq, t):
    """px=채널별 값, sq=채널별 제곱. 채널마다 평균을 뺀 정규화 상관(-1~1)."""
    mask, n, chans, norm = t
    num = var = 0.0
    for c, q, z in zip(px, sq, chans):
        num += sumprod(c, z); s = sumprod(mask, c); var += sumprod(mask, q) - s * s / n
    return num / (norm * math.sqrt(max(var, 1.0)))


_refs = None
def _load():
    global _refs
    if _refs is None: _refs = _Refs()
    return _refs


# ───────────────────────── 카드 찾기 ─────────────────────────
def _lut(lo, hi): return [255 if lo <= v <= hi else 0 for v in range(256)]


def _navy(im):
    """카드 테두리·이름 칸의 남색만 255."""
    r, g, b = im.split()
    m = ImageChops.multiply(ImageChops.multiply(r.point(_lut(22, 68)), g.point(_lut(30, 74))), b.point(_lut(40, 108)))
    m = ImageChops.multiply(m, ImageChops.subtract(b, r).point(_lut(4, 80)))
    return m.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(3))


def _frac(mask, box, n, axis):
    """상자를 n칸으로 나눈 남색 비율(0~1)."""
    x0, y0, x1, y1 = box
    if x1 - x0 < .5 or y1 - y0 < .5 or x0 < 0 or y0 < 0 or x1 > mask.width or y1 > mask.height:
        x0, x1 = max(0, x0), min(mask.width, x1); y0, y1 = max(0, y0), min(mask.height, y1)
        if x1 - x0 < .5 or y1 - y0 < .5: return [0.0] * n
    size = (1, n) if axis == "y" else (n, 1)
    return [v / 255 for v in mask.resize(size, Image.BOX, box=(x0, y0, x1, y1)).tobytes()]


def _band(mask, card, box, n):
    """카드 좌표 상자의 y방향 남색 비율. 화면 밖 칸은 0."""
    X, Y, s = card; x0, y0, x1, y1 = box; step = (y1 - y0) / n; out = []
    for i in range(n):
        a, b = Y + (y0 + i * step) * s, Y + (y0 + (i + 1) * step) * s
        out.append(0.0 if a < 0 or b > mask.height else _frac(mask, (X + x0 * s, a, X + x1 * s, b), 1, "y")[0])
    return out


def _find_cards(mask):
    """이름 칸 아래쪽의 꽉 찬 가로줄 묶음에서 카드 후보를 찾는다 → [(x0, x1, 아래끝)]"""
    w, h = mask.size; data = mask.tobytes(); minlen = max(24, int(RING_W * .2))
    pat = re.compile(b"\xff{%d,}" % minlen); live = []; done = []
    for y in range(h + 1):
        runs = [m.span() for m in pat.finditer(data, y * w, y * w + w)] if y < h else []
        runs = [(a - y * w, b - y * w) for a, b in runs]; nxt = []
        for bl in live:
            hit = next((r for r in runs if abs(r[0] - bl[0]) <= 1 and abs(r[1] - bl[1]) <= 1), None)
            if hit: runs.remove(hit); bl[3] = y; nxt.append(bl)
            elif y - bl[3] <= 1 and y < h: nxt.append(bl)
            else: done.append(bl)
        live = nxt + [[a, b, y, y] for a, b in runs]
    out = []
    for x0, x1, ya, yb in done:
        s = (x1 - x0) / RING_W; hh = yb + 1 - ya
        if not 7 * s <= hh <= 20 * s: continue
        X, Y = x0 - RING_X * s, yb + 1 - RING_B * s; card = (X, Y, s)
        if Y < -30 * s: continue
        side = _band(mask, card, (247, 80, 252, 280), 20); left = _band(mask, card, (9, 146, 14, 222), 8)
        inner = _frac(mask, (X + 40 * s, Y + 90 * s, X + 220 * s, Y + 200 * s), 1, "y")[0]
        below = _band(mask, card, (30, 332, 230, 336), 1)[0]    # 이름 글자 위쪽 줄 묶음을 거른다
        if below < .3 and sum(v > .6 for v in side) >= 16 and sum(v > .6 for v in left) >= 6 and inner < .85:
            out.append((x0, x1, yb + 1))
    return out


def _lattice(cards):
    """같은 크기 카드들을 바둑판에 맞춘다 → (배율, 열 x들, 행 y들)"""
    widths = [b - a for a, b, _ in cards]
    best = max(widths, key=lambda v: (sum(abs(u - v) <= max(2, v * .025) for u in widths), v))
    cards = [c for c in cards if abs(c[1] - c[0] - best) <= max(2, best * .025)]
    s = statistics.fmean(c[1] - c[0] for c in cards) / RING_W
    for _ in range(3):
        xs = [((c[0] + c[1]) / 2) for c in cards]; base = min(xs)
        idx = [round((x - base) / (PITCH_X * s)) for x in xs]
        if max(idx) < 1: x0 = statistics.median(xs); break
        mi, mx = statistics.fmean(idx), statistics.fmean(xs)
        s = sum((i - mi) * (x - mx) for i, x in zip(idx, xs)) / sum((i - mi) ** 2 for i in idx) / PITCH_X
        x0 = mx - mi * PITCH_X * s
    ncol = max(idx) + 1
    ys = sorted(c[2] for c in cards); rows = []
    for y in ys:
        if rows and y - rows[-1][-1] < PITCH_Y * s * .3: rows[-1].append(y)
        else: rows.append([y])
    rowy = [statistics.median(r) - RING_B * s for r in rows]
    return s, x0 - 130 * s, ncol, rowy, len(cards)


def _frame_score(mask, card):
    """좌우 테두리 자리의 남색 비율에서 바로 바깥 밝은 외곽선 자리의 남색 비율을 뺀 값."""
    f = lambda a, b, c, d: _band(mask, card, (a, b, c, d), 1)[0]
    return min(f(247, 90, 252, 280), f(9, 146, 14, 222)) - max(f(255.5, 90, 259, 280), f(1, 146, 5, 222))


def _refine(mask, s, X0, ncol, rowy):
    """열마다 테두리를 실제로 재서 배율과 시작 x를 다시 맞춘다 → (배율, 시작 x, 찾은 열 번호)"""
    w = mask.width; found = {}
    def look(i):
        x = X0 + i * PITCH_X * s
        if x < -CARD_W * s * .2 or x + CARD_W * s > w + CARD_W * s * .2: return None
        reach = max(2, round(9 * s)); best = []
        for y in rowy:
            sc = [(_frame_score(mask, (x + d / 2, y, s)), d / 2) for d in range(-2 * reach, 2 * reach + 1)]
            top = max(sc)[0]
            if top > .6: best.append(statistics.fmean(d for v, d in sc if v > top - .08))
        return x + statistics.median(best) if best else None
    order = list(range(ncol)); lo, hi = -1, ncol
    for i in order:
        x = look(i)
        if x is not None: found[i] = x
    for step, i in ((-1, -1), (1, ncol)):
        while -14 < i < ncol + 14:
            if len(found) > 1: s, X0 = _line(found)
            x = look(i)
            if x is None: break
            found[i] = x; i += step
    if len(found) > 1: s, X0 = _line(found)
    return s, X0, set(found) or set(range(ncol))


def _line(pts):
    mi, mx = statistics.fmean(pts), statistics.fmean(pts.values())
    a = sum((i - mi) * (x - mx) for i, x in pts.items()) / sum((i - mi) ** 2 for i in pts)
    return a / PITCH_X, mx - mi * a


def _grid(mask):
    cards = _find_cards(mask)
    if not cards: return None
    s, X0, ncol, rowy, n = _lattice(cards); w, h = mask.size; bottom = [y + RING_B * s for y in rowy]
    s, X0, known = _refine(mask, s, X0, ncol, rowy); rowy = [b - RING_B * s for b in bottom]
    cols = [(X0 + i * PITCH_X * s, i in known) for i in range(min(known) - 3, max(known) + 4)]
    cols = [(x, k) for x, k in cols if x > -CARD_W * s * .5 and x + CARD_W * s * .5 < w]
    ys = list(rowy)
    for base in rowy:
        for k in range(-6, 7):
            y = base + k * PITCH_Y * s
            if y > -CARD_H * s and y < h and all(abs(y - o) > PITCH_Y * s * .3 for o in ys): ys.append(y)
    return s, cols, sorted(ys), n


def _visibility(mask, card, known):
    """카드 테두리가 어디까지 보이는지 → 'full' | 'cut' | 'covered' | None(카드 없음)"""
    right = _band(mask, card, (247, 76, 252, 286), 21)
    left = _band(mask, card, (9, 146, 14, 222), 8)
    top = max(_band(mask, card, (168, 9, 192, 14), 1)[0], _band(mask, card, (72, 9, 95, 14), 1)[0])
    bottom = _band(mask, card, (120, 285, 240, 290), 1)[0]
    outer = _band(mask, card, (255.5, 76, 259, 286), 21)
    if sum(v > .5 for v in outer) > 6: return None             # 바깥까지 같은 색이면 카드 테두리가 아님
    R = [v > .55 for v in right]; L = [v > .55 for v in left]
    ends = top > .6 and bottom > .6 and statistics.fmean(right[-4:]) > .6
    if ends and R.count(False) <= 2 and L.count(False) <= 1: return "full"
    if sum(R) < 3 and sum(L) < 2:
        name = _band(mask, card, (14, 318, 246, 327), 1)[0]; head = _band(mask, card, (168, 9, 192, 14), 1)[0]
        return "cut" if known and (name > .8 or head > .9) else None
    if not known and (sum(R) < 3 or sum(L) < 2): return None
    first, last = R.index(True) if any(R) else 0, len(R) - R[::-1].index(True) if any(R) else 0
    return "covered" if R[first:last].count(False) > 2 or ends else "cut"


def _empty(im, mask, card, small):
    """끝 줄에서 카드가 없어 보이는 자리가 정말 배경뿐인지. small = 줄인 그림(mask)에서의 같은 자리.
    카드 둘레의 두 변 이상에서 색이 끊기거나 남색이 있으면 '가려진 카드일 수 있음'으로 보고 거짓을 돌려준다."""
    X, Y, s = small
    if X < 0 or Y < 0 or X + CARD_W * s > mask.width or Y + CARD_H * s > mask.height: return False
    if statistics.fmean(_band(mask, small, (0, 0, CARD_W, CARD_H), 24)) > .06: return False
    W, H = CARD_W, CARD_H; cut = 0
    for a, b, size in (((-12, 10, -5, H - 10), (5, 10, 12, H - 10), (1, 24)), ((W - 12, 10, W - 5, H - 10), (W + 5, 10, W + 12, H - 10), (1, 24)),
                       ((10, -12, W - 10, -5), (10, 5, W - 10, 12), (20, 1)), ((10, H - 12, W - 10, H - 5), (10, H + 5, W - 10, H + 12), (20, 1))):
        d = ImageChops.difference(_crop(im, card, a, size), _crop(im, card, b, size)).tobytes()
        if sum(max(d[i:i + 3]) > 24 for i in range(0, len(d), 3)) > .4 * max(size): cut += 1
    return cut < 2                                            # 배경 무늬가 우연히 한 변과 겹치는 것은 넘어간다


# ───────────────────────── 카드 읽기 ─────────────────────────
def _crop(im, card, box, size, dx=0.0, dy=0.0):
    X, Y, s = card
    b = (X + (box[0] + dx) * s, Y + (box[1] + dy) * s, X + (box[2] + dx) * s, Y + (box[3] + dy) * s)
    b = (max(0, b[0]), max(0, b[1]), min(im.width, b[2]), min(im.height, b[3]))
    if b[2] - b[0] < 1 or b[3] - b[1] < 1: return Image.new("RGB", size)       # 화면 밖
    up = (b[2] - b[0]) < size[0]
    return im.resize(size, Image.BICUBIC if up else Image.BOX, box=b)


_SQ = [v * v for v in range(256)].__getitem__


def _px(im):
    """채널별 값과 제곱. 정수 그대로 넘겨도 sumprod의 답은 같고 두 배 빠르다"""
    c = [b.tobytes() for b in im.split()]; return c, [list(map(_SQ, b)) for b in c]


def _coarse(im, card, refs):
    """14x16에서 40장을 고르고 28x32로 다시 줄 세운다 → [(점수, 견본 번호)]"""
    p = _px(_crop(im, card, PORTRAIT, refs.tiny))
    pick = [i for _, i in sorted(((_ncc(*p, t), i) for i, t in enumerate(refs.first)), reverse=True)[:40]]
    p = _px(_crop(im, card, PORTRAIT, refs.small))
    return sorted(((_ncc(*p, refs.coarse[i]), i) for i in pick), reverse=True)


def _identify(im, card, refs, order=None):
    order = (order or _coarse(im, card, refs))[:12]
    size = (refs.pw, refs.ph); best = (-2.0,)
    for i in [o[1] for o in order[:1 if order[0][0] - order[1][0] > .2 else 2]]:                       # 자리를 조금씩 옮겨 맞춘다
        for dy in (-2, 0, 2):
            for dx in (-2, 0, 2):
                v = _ncc(*_px(_crop(im, card, PORTRAIT, size, dx, dy)), refs.fine(i))
                if v > best[0]: best = (v, dx, dy, i)
    _, bx, by, i = best
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            v = _ncc(*_px(_crop(im, card, PORTRAIT, size, bx + dx, by + dy)), refs.fine(i))
            if v > best[0]: best = (v, bx + dx, by + dy, i)
    dx, dy = best[1], best[2]
    p = _px(_crop(im, card, PORTRAIT, size, dx, dy))
    ranked = sorted(((_ncc(*p, refs.fine(i)), i) for _, i in order), reverse=True)
    out = []; seen = set()
    for v, i in ranked:
        r = refs.list[i]; key = r["id"] or r["asset"]
        if key in seen: continue
        seen.add(key); out.append((v, r))
    return out, (dx, dy)


def _quick(order, refs):
    """거친 비교만으로 뚜렷하면 캐릭터 번호, 아니면 None"""
    v, i = order[0]; me = refs.list[i]; other = next(u for u, j in order if refs.list[j]["id"] != me["id"])
    return me["id"] if v > .85 and v - other > .22 and me["kind"] in ("base", "costume") else None


def _pick(scorer, names):
    """이름마다 제자리 점수를 내고, 앞선 셋만 한 칸 주변까지 다시 잰다."""
    v = {n: scorer(n, 0) for n in names}
    for n in sorted(v, key=v.get, reverse=True)[:3]: v[n] = scorer(n, 1)
    return v


def _match(im, card, refs, name, cx, cy, shift, reach=1):
    """스프라이트 하나를 (cx,cy) 중심에 대 본 점수."""
    (w, h), t = refs.mark(name); hw, hh = w / refs.ms / 2, h / refs.ms / 2; best = -1.0
    for dy in range(-reach, reach + 1, 1):
        for dx in range(-reach, reach + 1, 1):
            c = _crop(im, card, (cx - hw, cy - hh, cx + hw, cy + hh), (w, h), shift[0] + dx, shift[1] + dy)
            best = max(best, _ncc(*_px(c), t))
    return best


DIGIT = (210, 243, 234, 272)      # '+' 뒤 숫자 한 글자 자리
DIGIT_PX = (24, 29)

def _digits(im, card, refs, shift):
    """숫자 1~5의 흰 글자 모양만 비교한다(빨강 채널: 글자 255, 외곽선·바탕은 어두움)."""
    best = {}
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            p = _px(_crop(im, card, DIGIT, DIGIT_PX, shift[0] + dx, shift[1] + dy).getchannel("R"))
            for d in "12345": best[d] = max(best.get(d, -1.0), _ncc(*p, refs.digit(d)))
    return best


def _choice(scores):
    o = sorted(((v, k) for k, v in scores.items()), reverse=True)
    return o[0][1], o[0][0], o[0][0] - o[1][0]


def _attributes(im, card, refs, shift):
    """등급·속성·열. 확실하지 않은 것은 None."""
    out = {}
    e = _choice(_pick(lambda n, k: _match(im, card, refs, "elem_" + n, 225, 41, shift, k), ("Artifact", "Fire", "Water", "Earth", "Light", "Dark")))
    r = _choice({n: _match(im, card, refs, "rar_" + n, 50, 47, shift, 1) for n in ("SSR", "SR", "R")})
    for k, c in (("element", e), ("rarity", r)): out[k] = c[0] if c[1] >= ATTR_SCORE and c[2] >= ATTR_MARGIN else None
    # 열 표시: 글자 칸 바탕색
    c = _crop(im, card, (62, 243, 100, 247), (12, 1), *shift).tobytes()
    R, G, B = (statistics.median(c[i::3]) for i in range(3))
    out["lane"] = "F" if R > 190 and G < 130 and B < 170 else "B" if B > 190 and R < 160 else "A" if R > 190 and G > 160 and B < 110 else None
    return out


def _area(im, card, shift):
    """표식 띠의 색 넓이(카드 좌표 제곱 단위): 노랑, 파랑, 흰색(숫자 자리)"""
    c = _crop(im, card, (132, 238, 238, 276), (106, 38), *shift)
    h, s, v = c.convert("HSV").split()
    bright = v.point(_lut(150, 255))
    def cnt(m): return m.histogram()[255]
    sat = ImageChops.multiply(s.point(_lut(120, 255)), bright)
    yellow = cnt(ImageChops.multiply(sat, h.point(_lut(8, 45)))); blue = cnt(ImageChops.multiply(sat, h.point(_lut(125, 160))))
    white = ImageChops.multiply(s.point(_lut(0, 60)), v.point(_lut(205, 255))).crop((64, 5, 104, 33))
    return yellow, blue, cnt(white)


def _value(im, card, refs, shift):
    """돌파 표식 → (값, 점수, 차이, 이유 또는 None)"""
    M = lambda n, x, y, k: _match(im, card, refs, n, x, y, shift, k)
    spot = {"0": [("off", 186, 256)], "1": [("yellow", 186, 256.5)], "2": [("yellow", x, 256.5) for x in (170, 202)],
            "3": [("yellow", x, 256.5) for x in (154, 186, 218)], "4": [("core", 188, 256)], "n": [("core", 169, 256)]}
    kinds = _pick(lambda n, k: min(M(*q, k) for q in spot[n]), spot)
    if kinds["3"] > KIND_SCORE - .1: kinds["1"] = min(kinds["1"], 1 - kinds["3"])   # 가운데 결정 하나와 셋은 양옆으로 가른다
    k, score, margin = _choice(kinds); yel, blu, white = _area(im, card, shift)
    info = dict(kinds={a: round(b, 3) for a, b in kinds.items()}, area=(yel, blu, white))
    if score < KIND_SCORE: return None, score, margin, "돌파 표식이 견본과 맞지 않음", info
    if margin < KIND_MARGIN: return None, score, margin, "돌파 표식 후보가 둘 이상", info
    want = {"0": 0, "1": 1, "2": 2, "3": 3, "4": 0, "n": 0}[k]
    if abs(yel / YELLOW_AREA - want) > .15 + .3 * want: return None, score, margin, "노란 결정 개수가 모양과 맞지 않음", info
    if (blu > BLUE_AREA * .5) != (k in "4n"): return None, score, margin, "파란 결정 유무가 모양과 맞지 않음", info
    if k != "n":
        if white > WHITE_MIN * .5 and k in "04": return None, score, margin, "표식 옆에 다른 것이 보임", info
        return int(k), score, margin, None, info
    if white < WHITE_MIN * .5: return None, score, margin, "숫자가 보이지 않음", info
    nums = _digits(im, card, refs, shift)
    d, ns, nm = _choice(nums); info["nums"] = {a: round(b, 3) for a, b in nums.items()}
    if ns < NUM_SCORE or nm < NUM_MARGIN: return None, ns, nm, "+숫자를 확실히 읽지 못함", info
    return 4 + int(d), min(score, ns), min(margin, nm), None, info


YELLOW_AREA, BLUE_AREA, WHITE_MIN = 640, 550, 120


def scrollbar(im, grid):
    """목록 오른쪽 스크롤 막대 → dict(top, bottom: 0~1, size, track) 또는 None. grid = 결과의 images[i]["grid"]"""
    if im.mode != "RGB": im = im.convert("RGB")
    X, s = grid; x = X + (1859 - 1563) * s; w = 6 * s
    if x + w > im.width: return None
    strip = im.resize((1, im.height), Image.BOX, box=(x - w / 2, 0, x + w / 2, im.height)).tobytes()
    kind = ["B" if min(p) > 130 else "D" if max(p) < 75 and max(p) - min(p) < 22 else "-" for p in zip(strip[::3], strip[1::3], strip[2::3])]
    spans = []; run = None                                   # 어두운 홈과 밝은 손잡이가 붙어 있는 가장 긴 구간
    for y, k in enumerate(kind + ["-"] * 6):
        if k != "-":
            if run is None: run = [y, y]
            run[1] = y
        elif run and y - run[1] > 3: spans.append(run); run = None
    spans = [r for r in spans if r[1] - r[0] > 680 * s - 2]    # 온전한 홈은 세 창 크기에서 691~693. 짧으면 가려진 것이라 줄 수를 잘못 셈한다
    if not spans: return None
    a, b = max(spans, key=lambda r: r[1] - r[0]); bright = [y for y in range(a, b + 1) if kind[y] == "B"]
    if not bright or bright[-1] - bright[0] + 1 > len(bright) * 1.1 + 2 or len(bright) < 12 * s: return None
    n = b - a + 1; size = (bright[-1] - bright[0] + 1) / n
    return dict(top=round((bright[0] - a) / n, 4), bottom=round((bright[-1] + 1 - a) / n, 4), size=round(size, 4), track=(a, b + 1),
                rows_estimate=round(684 / PITCH_Y / size))


def filter_mark(im, grid, bar):
    """정렬·필터 단추의 깔때기 표시 → "off" | "on"(정렬이나 필터를 바꾼 상태) | None(못 읽음)"""
    if im.mode != "RGB": im = im.convert("RGB")
    refs = _load(); X, s = grid; best = (-1.0,)
    y0 = bar["track"][0] / s - 77 if bar else 140
    for dy in range(-8, 9, 2) if bar else range(-110, 111, 2):
        for dx in (-4, -2, 0, 2, 4):
            card = (X + (1540 - 1563) * s, 0, s); c = _match(im, card, refs, "funnel", dx, y0 + dy, (0, 0), 0) if y0 + dy > 12 else -1
            if c > best[0]: best = (c, dx, y0 + dy)
    if best[0] < .6: return None
    v, dx, y = best; p = _crop(im, (X - 23 * s, 0, s), (dx - 11, y - 11, dx + 9, y - 8), (6, 1)).tobytes()
    R, B = statistics.median(p[::3]), statistics.median(p[2::3])
    return "off" if B > R + 8 else "on" if R > B + 15 else None


def _thumb(im, card):
    X, Y, s = card
    b = [round(v) for v in (X, Y, X + CARD_W * s, Y + CARD_H * s)]
    b = (max(0, b[0]), max(0, b[1]), min(im.width, b[2]), min(im.height, b[3]))
    c = im.crop(b); c.thumbnail((130, 168)); f = io.BytesIO(); c.save(f, "PNG")
    return "data:image/png;base64," + base64.b64encode(f.getvalue()).decode()


def _open(src):
    im = src if isinstance(src, Image.Image) else Image.open(io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src)
    if im.width * im.height > 60_000_000: raise ValueError("그림이 너무 큼")
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA"); bg = Image.new("RGB", im.size); bg.paste(im, (0, 0), im); return bg
    return im.convert("RGB")


NOT_LIST = "캐릭터 목록(キャラ一覧) 화면을 찾지 못했습니다. 목록 화면에서 카드 한 줄이 온전히 보이게 찍어 주세요."
TOO_SMALL = "게임 화면이 너무 작습니다. 게임 창을 키워서 다시 찍어 주세요."


GROWN = 1.02                      # 스크롤하며 누르고 있는 카드는 게임이 제자리에서 이만큼 키워 보여 준다(12/22 실제 그림)


def _grown(card):
    """가운데를 그대로 두고 커진 카드의 자리"""
    x, y, s = card
    return x - CARD_W * s * (GROWN - 1) / 2, y - CARD_H * s * (GROWN - 1) / 2, s * GROWN


def _read_one(src, index, skip=(), side=0):
    """side: 큰 그림에서 목록만 잘라 온 것이면 원래 그림의 긴 변(줄이는 배수를 똑같이 맞춘다)"""
    t = time.perf_counter(); res = dict(ok=False, reason=None, cells=[])
    try: im = _open(src)
    except Exception as e:
        res["reason"] = f"그림 파일을 열 수 없습니다 ({type(e).__name__})."; return res
    refs = _load(); k = 1
    while (side or max(im.size)) / k > 2800: k += 1                    # 아주 큰 화면은 정수배로 줄여 찾는다
    mask = _navy(im.reduce(k) if k > 1 else im); g = _grid(mask)
    if k > 1 and (g is None or g[0] < .6):                   # 큰 바탕화면 속 작은 창: 원래 크기로 다시
        k = 1 if g is None else max(1, int(k * g[0] / .6)); mask = _navy(im.reduce(k) if k > 1 else im); g = _grid(mask)
    res["size"] = im.size
    if g is None: res["reason"] = NOT_LIST; res["seconds"] = round(time.perf_counter() - t, 2); return res
    s, cols, ys, n = g; res["scale"] = round(s * k, 4)
    if s * k < MIN_SCALE:
        res["reason"] = TOO_SMALL; res["seconds"] = round(time.perf_counter() - t, 2); return res
    good = 0
    res["grid"] = (cols[max(i for i, c in enumerate(cols) if c[1])][0] * k, s * k)
    for ry, y in enumerate(ys):
        states = [_visibility(mask, (x, y, s), known) for x, known in cols]
        for cx, (x, vis) in enumerate(zip((c[0] for c in cols), states)):
            if vis is None: continue
            if vis == "cut" and states.count("full") > states.count("cut"): vis = "covered"       # 스크롤이면 줄 전체가 같이 잘린다
            elif vis != "cut" and states.count("cut") > states.count("full"): vis = "cut"
            card = (x * k, y * k, s * k)
            c = dict(image=index, box=[round(v) for v in (card[0], card[1], card[0] + CARD_W * card[2], card[1] + CARD_H * card[2])],
                     row=ry, col=cx, state=vis, id=None, score=None, margin=None, value=None, value_score=None)
            res["cells"].append(c)
            if vis == "cut": continue
            order = _coarse(im, card, refs)
            if skip:                                             # 이미 확실히 읽은 캐릭터는 값까지 다시 읽지 않는다
                quick = _quick(order, refs)
                if quick in skip and vis == "full": c.update(state="known", id=quick, score=1.0); good += 1; continue
            ranked, shift = _identify(im, card, refs, order); top = ranked[0]
            c.update(score=round(top[0], 3), margin=round(top[0] - ranked[1][0], 3), asset=top[1]["asset"],
                     guesses=[dict(id=r["id"], score=round(v, 3), asset=r["asset"]) for v, r in ranked[:3] if r["id"]], shift=shift)
            why = []; r = top[1]; bad = []; at_card = card
            v, vs, vm, vw, info = _value(im, card, refs, shift)
            if vw and vis == "full":
                again = _value(im, _grown(card), refs, shift)
                if again[3] is None: at_card = _grown(card); v, vs, vm, vw, info = again; info["grown"] = True
            if vis == "covered": why.append("카드 일부가 가려짐")
            if top[0] < ID_SCORE: why.append("초상화가 견본과 맞지 않음(새 의상이나 새 캐릭터일 수 있음)")
            elif c["margin"] < ID_MARGIN: why.append("비슷한 초상화가 둘 이상")
            elif r["id"] is None: why.append("아직 목록에 없는 캐릭터")
            elif r["kind"] == "work": why.append("평소 목록에 나오지 않는 의상")
            if top[0] > .5 or vis == "full": good += 1
            if r["id"]:
                at = c["attributes"] = _attributes(im, at_card, refs, shift); want = refs.chars[str(r["id"])]
                bad = [n for a, n in (("rarity", "등급"), ("element", "속성"), ("lane", "열")) if at[a] and at[a] != want[a]]
                if bad: why.append("초상화와 " + "·".join(bad) + "이 다름")
                if sum(v is not None for v in at.values()) < 2: why.append("등급·속성·열 표시를 읽지 못함")
            c.update(value=v, value_score=round(vs, 3), value_margin=round(vm, 3), value_info=info)
            c["id_sure"] = not why                  # 가림·초상화·속성까지 통과. 돌파만 따로 묻는다
            if vw: why.append(vw)
            if not why: c["id"] = r["id"]
            else: c["reason"] = " / ".join(why); c["crop"] = _thumb(im, card)
    seen = {}                                                # 줄의 오른쪽 빈자리: 정말 비었는지 확인된 것만 적는다
    for c in res["cells"]:
        if c["state"] != "cut" and (c["score"] or 0) > .5: seen[c["row"]] = max(c["col"], seen.get(c["row"], -1))
    res["empty"] = [(ry, cx) for ry, last in seen.items() for cx, (x, known) in enumerate(cols)
                    if known and cx > last and _empty(im, mask, (x * k, ys[ry] * k, s * k), (x, ys[ry], s))]
    if not any(c["state"] != "cut" for c in res["cells"]) or not any((c["score"] or 0) > .5 for c in res["cells"]):
        res.update(reason=NOT_LIST, cells=[])
    else: res["ok"] = True
    res["seconds"] = round(time.perf_counter() - t, 2)
    return res


class Layout:
    """그림마다 보인 칸을 하나의 긴 목록 위 자리(줄, 열)로 맞춘다.
    스크롤 막대를 읽었으면 막대 위치로 줄 번호를 바로 셈하고(parts 중 fixed), 못 읽었으면 같은 캐릭터가 보이는 그림끼리 잇는다."""
    VIEW = 662                                                 # 손잡이 길이 비율 × 목록 전체 길이(카드 좌표). tools/fit_scroll.py로 잼
    def __init__(self): self.parts, self.rows, self.epoch = [], None, 0       # epoch = 정렬·길이가 바뀐 횟수

    @classmethod
    def count(cls, bar):
        """목록의 줄 수. 손잡이 길이는 1픽셀 단위라 줄 수로 맞춰 쓴다"""
        return round((cls.VIEW / bar["size"] + 52) / PITCH_Y)

    @classmethod
    def whole(cls, bar):
        """막대 위치만으로 셈한 온전히 보이는 줄들(0부터). 맨 위·맨 아래에 닿았으면 -1과 줄 수도 넣는다. 실제 142장에서 위치 오차 8 이하, 온전한 범위 -28~389"""
        rows = cls.count(bar); down = bar["top"] * (rows * PITCH_Y - 52)
        return {r for r in range(rows) if -27 <= r * PITCH_Y - down <= 388} | {r for r, on in ((-1, bar["top"] < .015), (rows, bar["bottom"] > .985)) if on}

    def add(self, cells, bar=None, grid=None, y=None, empty=()):
        """cells: [(확실한 캐릭터 번호 또는 None, 줄, 열, 확인할 항목 또는 None)]. y = {줄: 카드 위쪽 화면 y}"""
        new = dict(pos={}, ask=[], empty=set(), fixed=False); shift = 0
        if bar and y:
            rows = self.count(bar); H = rows * PITCH_Y - 52
            r0, y0 = next(iter(y.items())); at = (bar["top"] * H + (y0 - bar["track"][0]) / grid[1]) / PITCH_Y
            if abs(at - round(at)) < .2:
                new["fixed"], shift = True, round(at) - r0
                if self.rows not in (None, rows): self.parts = []; self.epoch += 1        # 목록 길이가 바뀜(필터 등): 자리만 새로 시작
                self.rows = rows
        for i, r, c, item in cells:
            if i: new["pos"][i] = (r + shift, c)
            if item is not None: new["ask"].append((r + shift, c, item))
        new["empty"] = {(r + shift, c) for r, c in empty}
        if not new["pos"] and not new["ask"]: return
        fresh = dict(new, pos=new["pos"].copy(), ask=new["ask"][:], empty=new["empty"].copy())
        rest = []
        for p in self.parts:
            off = {(p["pos"][i][0] - new["pos"][i][0], p["pos"][i][1] - new["pos"][i][1]) for i in new["pos"].keys() & p["pos"].keys()}
            if p["fixed"] and new["fixed"]: off.add((0, 0))
            if not off: rest.append(p); continue
            if len(off) > 1: rest = []; new = fresh; self.epoch += 1; break          # 정렬이 바뀜: 이번 그림만 남긴다
            dr, dc = off.pop(); a, b = (p, new) if p["fixed"] or not new["fixed"] else (new, p)      # b를 a의 자리로 옮긴다
            if a is new: dr, dc = -dr, -dc
            a["pos"].update({i: (r + dr, c + dc) for i, (r, c) in b["pos"].items() if i not in a["pos"]}); a["ask"] += [(r + dr, c + dc, it) for r, c, it in b["ask"]]; a["empty"] |= {(r + dr, c + dc) for r, c in b["empty"]}; new = a
        self.parts = rest + [new]

    def end_sure(self):
        """끝 줄의 오른쪽 빈자리가 모두 '정말 비었음'으로 확인됐는지"""
        p = next((p for p in self.parts if p["fixed"]), None)
        if not p: return False
        at = set(p["pos"].values()) | {(r, c) for r, c, _ in p["ask"]}; r, c = max(at)
        if self.rows >= 2 and max(q for _, q in at) - min(q for _, q in at) != 5: return False
        return r == self.rows - 1 and all((r, x) in p["empty"] for x in range(c + 1, max(q for _, q in at) + 1))

    def missing(self):
        """막대로 자리를 안 부분에서 아직 못 본 것 → (못 본 줄 번호들, 본 줄 안의 빈칸 수). 모르면 None"""
        p = next((p for p in self.parts if p["fixed"]), None)
        if not p: return None
        at = set(p["pos"].values()) | {(r, c) for r, c, _ in p["ask"]}; cols = [c for _, c in at]; rows = {r for r, _ in at}; end = max(at)
        holes = sum((r, c) not in at and not (r == self.rows - 1 and (r, c) > end) for r in rows for c in range(min(cols), max(cols) + 1))
        if self.rows >= 2: holes += max(0, 6 - (max(cols) - min(cols) + 1)) * sum(r < self.rows - 1 for r in rows)
        return [r for r in range(self.rows) if r not in rows], holes

    def lines(self):
        """막대로 자리를 안 부분의 줄마다 왼쪽부터 캐릭터 번호(모르는 칸은 None. 끝 줄은 마지막 카드까지만) → ({줄: [번호]}, 한 줄의 카드 수)"""
        p = next((p for p in self.parts if p["fixed"]), None)
        if not p: return {}, None
        at = {**{(r, c): None for r, c, _ in p["ask"]}, **{q: i for i, q in p["pos"].items()}}; cols = [c for _, c in at]; a, b = min(cols), max(cols) + 1
        return {r: [at.get((r, c)) for c in range(a, b if r < self.rows - 1 else max(q for n, q in at if n == r) + 1)] for r in {r for r, _ in at}}, b - a

    def wants(self, sure, once):
        """본 줄마다 그림이 몇 장 더 필요한지: 다 확정이면 0, 한 번씩은 읽었으면 1, 못 읽은 칸이 있으면 2"""
        p = next((p for p in self.parts if p["fixed"]), None); lines, n = self.lines()
        if not p: return {}
        a = min([c for _, c in p["pos"].values()] + [c for _, c, _ in p["ask"]])
        return {r: max(0 if i in sure or i is None and (r, a + c) in p["empty"] else 1 if i in once else 2 for c, i in enumerate(ids + [None] * (n - len(ids)))) for r, ids in lines.items()}

    def settled(self, item, values):
        """그 칸이 다른 그림에서 확실히 읽혔는지"""
        for p in self.parts:
            at = {q: i for i, q in p["pos"].items()}
            for r, c, it in p["ask"]:
                if it is item: return at.get((r, c)) in values
        return False


def read(images):
    """images: 파일 경로·bytes·PIL 그림의 목록(하나만 줘도 됨). 예외를 내지 않는다."""
    if isinstance(images, (str, bytes, bytearray, os.PathLike, Image.Image)): images = [images]
    pics = []
    for i, src in enumerate(images):
        try: pics.append(_read_one(src, i))
        except Exception as e: pics.append(dict(ok=False, reason=f"읽는 중 오류 ({type(e).__name__}: {e})", cells=[]))
    chars = _load().chars; seen = {}; unsure = []; cut = []
    label = lambda i: dict(id=i, name=chars[str(i)]["ko"], name_ja=chars[str(i)]["ja"])
    def ask(c, reason):
        unsure.append(dict(image=c["image"], box=c["box"], reason=reason, value=c["value"], id_sure=bool(c.get("id_sure")),
                           guesses=[{**label(g["id"]), "score": g["score"]} for g in c.get("guesses", [])], crop=c.get("crop")))
    who = lambda c: c["id"] or (c["guesses"][0]["id"] if c.get("id_sure") else None)
    lay = Layout(); twice = set()
    for p in pics:
        n = collections.Counter(who(c) for c in p["cells"] if c["state"] != "cut")
        twice |= {i for i in n if i and n[i] > 1}
    for p in pics:
        for c in p["cells"]:
            if c["state"] != "cut" and who(c) in twice:       # 같은 캐릭터는 한 장에 한 번뿐이다: 어느 쪽이 맞는지 모르니, 다른 사진의 것까지 모두 묻는다
                c.update(id=None, id_sure=False, reason="한 사진에 같은 캐릭터가 두 번 나옴", crop=c.get("crop") or _crop_again(images, c))
        lay.add([(c["guesses"][0]["id"] if c.get("id_sure") else None, c["row"], c["col"], None if c["id"] else c) for c in p["cells"] if c["state"] != "cut"])
        for c in p["cells"]:
            if c["state"] == "cut": cut.append(dict(image=c["image"], box=c["box"], row=c["row"], col=c["col"]))
            elif c["id"] and c["state"] != "known": seen.setdefault(c["id"], []).append(c)
    values = {}
    for i, cs in seen.items():
        if len({c["value"] for c in cs}) > 1: why = "사진마다 값이 다름: " + ", ".join(map(str, sorted({c["value"] for c in cs})))
        else: values[i] = cs[0]["value"]; continue
        for c in cs: c["crop"] = _crop_again(images, c); ask(c, why)
    for p in pics:
        for c in p["cells"]:
            if c["state"] == "cut" or c["id"]: continue
            if c.get("id_sure") and c["guesses"][0]["id"] in values or lay.settled(c, values): continue   # 다른 사진에서 확실히 읽음
            ask(c, c["reason"])
    return dict(values=dict(sorted(values.items())), unsure=unsure, cut=cut,
                cells=[[{k: v for k, v in c.items() if k != "crop"} for c in p["cells"]] for p in pics],
                images=[{k: v for k, v in p.items() if k != "cells"} for p in pics])


def _crop_again(images, c):
    x0, y0, x1, y1 = c["box"]
    try: return _thumb(_open(images[c["image"]]), (x0, y0, (x1 - x0) / CARD_W))
    except Exception: return None


def main(argv):
    if not argv: print("사용법: python roster_scan.py [--json] [--detail] 그림..."); return 2
    js, detail = "--json" in argv, "--detail" in argv; files = [a for a in argv if not a.startswith("--")]
    r = read(files); chars = _load().chars
    if js: print(json.dumps(r, ensure_ascii=False)); return 0
    for f, p, cs in zip(files, r["images"], r["cells"]):
        print(f"■ {f}: " + (f"배율 {p.get('scale')} · {p.get('seconds')}초" if p["ok"] else p["reason"]))
        for c in cs:
            if c["state"] == "cut": print(f"  {c['row']}-{c['col']} 잘림"); continue
            g = c["guesses"][0] if c["guesses"] else dict(id=None); n = chars[str(g["id"])]["ja"] if g["id"] else "?"
            print(f"  {c['row']}-{c['col']} {'확실' if c['id'] else '확인'} {n} {c.get('asset')} 돌파 {c['value']}  초상 {c['score']}(+{c['margin']}) 표식 {c['value_score']}(+{c['value_margin']})"
                  + (f"  ← {c['reason']}" if c.get("reason") else ""))
            if detail: print("     ", c["attributes"] if "attributes" in c else "", c["value_info"], c["shift"])
    print("values", r["values"]); print("확인 필요", len(r["unsure"]), "· 잘림", len(r["cut"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
