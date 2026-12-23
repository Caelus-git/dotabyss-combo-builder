"""Append-only fight ledger.

One writer = its own new shard files, so an existing file is never touched again. A shard is a file
header followed by frames. Every frame is written in one call and fsynced before the next one, hence
a killed process can only leave one incomplete frame at the end of its last shard (a torn tail).

Identity of a fight:
  context  fingerprint components, effect mode, backend, every scenario switch, assumption and option
           the fight received, equipment rule, seed rule                     (frame header, hashed)
  card     kind (generic / boss), crystal, mode, length, probe settings     (frame header, hashed)
  group    front order, back order, assists, wind, profile digest           (frame body)
  draw     cell (6*end+pattern, 255 for generic fights) and fight seed      (frame columns)
Value: boss body damage. Repeated keys must agree bit for bit."""
import hashlib
import json
import os
import struct
import sys
import time
import uuid
import zlib
from array import array
from collections import OrderedDict, defaultdict
from math import isfinite, sqrt
from pathlib import Path

from .draws import CELLS

FILE_MAGIC = b'DAFIGHTS\x01\x00\x00\x00\x00\x00\x00\x00'
FRAME_MAGIC = b'\xf5DAF'
# magic, type, payload length, payload crc, context id, card id, then crc of everything before it
HEAD = struct.Struct('<4sB3xII16s16s')
HCRC = struct.Struct('<I')
FRAME_HEAD = HEAD.size + HCRC.size
CONTEXT, ROWS = 1, 2
GENERIC_CELL = 255
SHARD_BYTES = 64 << 20
LIVE_CARDS = 4

if sys.byteorder != 'little':
    raise RuntimeError('little-endian only')


class LedgerError(RuntimeError):
    pass


class Conflict(LedgerError):
    """The same fight key with two different results."""


class Corrupt(LedgerError):
    """Damage that is not a torn tail."""


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(obj, size=16):
    return hashlib.sha256(canonical(obj).encode('utf-8')).digest()[:size]


def same(a, b):
    if type(a) is not type(b):
        return False
    return a == b if type(a) is int else struct.pack('<d', a) == struct.pack('<d', b)


def same_json(a, b):
    """same() for any JSON value: 1, 1.0 and True differ, and so do 0.0 and -0.0."""
    if type(a) is not type(b):
        return False
    if type(a) is dict:
        return a.keys() == b.keys() and all(same_json(v, b[k]) for k, v in a.items())
    if type(a) is list:
        return len(a) == len(b) and all(map(same_json, a, b))
    return same(a, b) if type(a) is float else a == b


def pack_draw(cell, seed):
    return seed << 8 | cell


def unpack_draw(key):
    return key & 255, key >> 8


# ---------------------------------------------------------------- frames
def frame(kind, context, card, payload):
    head = HEAD.pack(FRAME_MAGIC, kind, len(payload), zlib.crc32(payload), context, card)
    return head + HCRC.pack(zlib.crc32(head)) + payload


def read_head(data, at):
    if at + FRAME_HEAD > len(data):
        return None
    head = data[at:at+HEAD.size]
    magic, kind, size, crc, context, card = HEAD.unpack(head)
    if magic != FRAME_MAGIC or HCRC.unpack_from(data, at+HEAD.size)[0] != zlib.crc32(head):
        return None
    return kind, size, crc, context, card


# What the unreadable end of a shard looks like. All three are skipped, the lost fights are fought again.
CUT = '쓰다가 끊김'
ZEROS = '0으로 채워짐(전원 차단)'
DAMAGED = '내용 손상'


def tail(data, at):
    """Kind of the unreadable bytes from `at` to the end."""
    rest = data[at:]
    if rest[:4] == FRAME_MAGIC and len(rest) < FRAME_HEAD:
        return CUT      # a frame head has zero bytes of its own (the card id of a context frame)
    if len(rest) - len(rest.rstrip(b'\0')) >= 4:
        return ZEROS
    head = read_head(data, at)
    if FRAME_MAGIC.startswith(rest[:4]) and (len(rest) < FRAME_HEAD or head and len(rest) < FRAME_HEAD + head[1]):
        return CUT
    return DAMAGED


def torn_text(torn):
    """Log line for Ledger.torn. Damage must stand out: neither a kill nor a power cut explains it."""
    text = ', '.join(f'{name} 끝 {size}바이트({kind})' for name, size, kind in torn)
    if any(kind == DAMAGED for _, _, kind in torn):
        text += '\n!!! 경고: 끊긴 흔적이 아닌 손상이 있습니다. 디스크 상태를 확인하세요. 해당 전투는 다시 계산합니다.'
    return text


def scan(path):
    """-> ([(type, payload offset, size, context, card)], None or (torn byte count, kind))."""
    data = Path(path).read_bytes()
    if data[:len(FILE_MAGIC)] != FILE_MAGIC:
        if FILE_MAGIC.startswith(data):
            return [], (len(data), CUT) if data else None  # killed while creating the file
        if not data.strip(b'\0'):
            return [], (len(data), ZEROS)
        raise Corrupt(f'{path}: not a ledger shard')
    out, at = [], len(FILE_MAGIC)
    while at < len(data):
        head = read_head(data, at)
        if head:
            kind, size, crc, context, card = head
            body = at + FRAME_HEAD
            if body + size <= len(data) and zlib.crc32(data[body:body+size]) == crc:
                out.append((kind, body, size, context, card))
                at = body + size
                continue
        # First bad frame. Only the end of a file can be torn, so nothing valid may follow.
        later = data.find(FRAME_MAGIC, at+1)
        while later >= 0:
            if read_head(data, later):
                raise Corrupt(f'{path}: damaged frame at byte {at} with intact data after it. '
                              'Move this shard away before continuing.')
            later = data.find(FRAME_MAGIC, later+1)
        return out, (len(data) - at, tail(data, at))
    return out, None


def new_file(folder, ending):
    """Path nobody has used. The time is for people only. Clocks here advance in 15.6 ms steps and may be set
    back, so the random part makes it unique and no reader may rely on the order of names."""
    return Path(folder)/f'{time.strftime("%Y%m%d-%H%M%S")}-{os.getpid()}-{uuid.uuid4().hex}{ending}'


def planes(raw, width=8):
    """Byte planes: columns of small integers compress far better."""
    return b''.join(raw[i::width] for i in range(width))


def unplanes(raw, width=8):
    n = len(raw) // width
    out = bytearray(len(raw))
    for i in range(width):
        out[i::width] = raw[i*n:(i+1)*n]
    return bytes(out)


def encode_rows(card, groups):
    """groups: [(group key, cells, seeds, values)]"""
    flat = [v for _, _, _, values in groups for v in values]
    kinds = {type(v) for v in flat}
    if not flat or not kinds <= {int, float}:
        raise LedgerError(f'damage must be int or float, got {kinds}')
    code = 'mixed' if len(kinds) == 2 else 'q' if kinds == {int} else 'd'
    flags = bytes(type(v) is float for v in flat) if code == 'mixed' else b''
    values = b''.join(struct.pack('<d' if type(v) is float else '<q', v) for v in flat)
    cells, seeds = bytearray(), array('Q')
    names = []
    for (front, back, assist, wind, profile), c, s, v in groups:
        names.append([front, back, assist, wind, profile, len(c)])
        cells.extend(c)
        seeds.extend(s)
    meta = canonical(dict(card=card, code=code, groups=names)).encode('utf-8')
    return zlib.compress(struct.pack('<I', len(meta)) + meta + bytes(cells) + planes(seeds.tobytes())
                         + planes(values) + flags, 6)


def decode_rows(payload):
    raw = zlib.decompress(payload)
    size, = struct.unpack_from('<I', raw)
    meta = json.loads(raw[4:4+size])
    names = meta['groups']
    n = sum(g[5] for g in names)
    at = 4 + size
    cells = raw[at:at+n]
    mixed = meta['code'] == 'mixed'
    if len(raw) != at + (18 if mixed else 17)*n:
        raise Corrupt('row columns do not match the group table')
    seeds = array('Q')
    seeds.frombytes(unplanes(raw[at+n:at+9*n]))
    body = unplanes(raw[at+9*n:at+17*n])
    if mixed:
        values = [struct.unpack_from('<d' if f else '<q', body, 8*i)[0] for i, f in enumerate(raw[at+17*n:])]
    else:
        values = array(meta['code'])
        values.frombytes(body)
    out, at = [], 0
    for front, back, assist, wind, profile, k in names:
        key = tuple(front), tuple(back), tuple(assist), wind, profile
        out.append((key, cells[at:at+k], seeds[at:at+k], values[at:at+k]))
        at += k
    return meta['card'], out


# ---------------------------------------------------------------- statistics
def statistics(fights):
    """fights: {(cell, seed): damage}, in any order. Cells carry equal weight.

    se clusters by seed (R4): fights sharing a seed are one observation, however many cells they fill.
    Residuals are taken inside each cell, so the fixed differences between patterns do not count as
    noise when every fight has its own seed. Two cases are exact:
      same seed in all cells -> sd(seed means)/sqrt(seeds)
      one seed per fight     -> the usual stratified standard error.
    A cell with a single fight has no residual. Then every residual is taken from the overall mean, still
    with equal cell weights and one cluster per seed (se_kind = 'overall'). The differences between cells
    then count as noise, which is conservative."""
    by_cell = defaultdict(list)
    for (cell, seed), v in sorted(fights.items()):   # fixed order of the float sums, whatever shard came first
        by_cell[cell].append((seed, v))
    n = len(fights)
    if not n:
        raise ValueError('no fights')
    means = {c: sum(v for _, v in rows) / len(rows) for c, rows in by_cell.items()}
    mean = sum(means[c] for c in sorted(means)) / len(means)
    seeds = {seed for _, seed in fights}
    se = kind = None
    if len(seeds) > 1:
        total = defaultdict(float)
        if min(map(len, by_cell.values())) > 1:
            kind = 'cell'
            for c, rows in by_cell.items():
                k = len(rows)
                w = sqrt(k / (k-1)) / (k * len(means))
                for seed, v in rows:
                    total[seed] += w * (v - means[c])
            se = sqrt(sum(x*x for x in total.values()))
        else:
            kind = 'overall'
            for rows in by_cell.values():
                w = 1 / (len(rows) * len(means))
                for seed, v in rows:
                    total[seed] += w * (v - mean)
            g = len(seeds)
            se = sqrt(g / (g-1) * sum(x*x for x in total.values()))
    boss = any(c != GENERIC_CELL for c in means)
    return dict(n=n, seeds=len(seeds), mean=mean, se=se, se_kind=kind,
                cells=[means.get(c) for c in range(CELLS)] if boss else None)


# ---------------------------------------------------------------- ledger
class Ledger:
    """Reader and writer over one directory. Memory: index of frames, pending rows and the rows of
    the few cards in use (LIVE_CARDS), never the whole ledger.

    The order in which shards are read has no meaning: a repeated fight must agree bit for bit, otherwise
    reading raises, and there is no "latest" value."""
    def __init__(self, folder, *, readonly=False, flush_fights=8192, flush_seconds=20.,
                 shard_bytes=SHARD_BYTES, guard=None):
        """guard(): called before anything pending is written. If it raises, the pending fights are dropped."""
        self.guard = guard
        self.folder = Path(folder)
        self.readonly = readonly
        self.flush_fights, self.flush_seconds, self.shard_bytes = flush_fights, flush_seconds, shard_bytes
        if not readonly:
            self.folder.mkdir(parents=True, exist_ok=True)
        elif not self.folder.is_dir():
            raise LedgerError(f'no ledger at {self.folder}')
        self.contexts = {}              # id -> [context document, ...] (same key, different info)
        self.cards = {}                 # card id -> card
        self.index = defaultdict(list)  # (context id, card id) -> [(path, offset, size)]
        self.torn = []                  # [(file name, bytes, kind)]
        self.live = OrderedDict()       # (context id, card id) -> {group: {draw: damage}}
        self.pending = OrderedDict()    # (context id, card id) -> {group: ([cell], [seed], [damage])}
        self.waiting = 0
        self.last = time.monotonic()
        self.file = self.path = None
        self.known = {}                 # context id -> documents already in the open shard
        self.failed = None
        self.added = self.repeats = self.bytes = self.flushes = 0
        for path in sorted(self.folder.glob('*.led')):
            frames, torn = scan(path)
            if torn:
                self.torn.append((path.name, *torn))
            for kind, at, size, context, card in frames:
                if kind == CONTEXT:
                    self._remember(json.loads(zlib.decompress(self._read(path, at, size))))
                elif kind == ROWS:
                    self.index[context, card].append((path, at, size))
                else:
                    raise Corrupt(f'{path}: unknown frame type {kind}')
        orphans = {c for c, _ in self.index} - set(self.contexts)
        if orphans:
            raise Corrupt('rows without their context')

    @staticmethod
    def _read(path, at, size):
        with open(path, 'rb') as f:
            f.seek(at)
            data = f.read(size)
        if len(data) != size:
            raise Corrupt(f'{path}: short read')
        return data

    def _remember(self, doc):
        ident = digest(doc['key'])
        docs = self.contexts.setdefault(ident, [])
        if doc not in docs:
            docs.append(doc)
        return ident

    # -- reading
    def rows(self, context, card):
        """{group: {draw: damage}} of one card from disk. Raises on conflicting repeats."""
        out = {}
        for path, at, size in self.index.get((context, card), ()):
            found, groups = decode_rows(self._read(path, at, size))
            if digest(found) != card:
                raise Corrupt(f'{path}: card does not match its frame')
            self.cards[card] = found
            for key, cells, seeds, values in groups:
                have = out.setdefault(key, {})
                for c, s, v in zip(cells, seeds, values):
                    self._put(have, found, key, c, s, v)
        return out

    @staticmethod
    def _put(have, card, group, cell, seed, value):
        draw = pack_draw(cell, seed)
        old = have.setdefault(draw, value)
        if old is not value and not same(old, value):
            raise Conflict(f'{canonical(card)} {group} cell {cell} seed {seed}: {old!r} != {value!r}')

    def walk(self):
        """(context id, card, group, {(cell, seed): damage}) over everything on disk, card by card."""
        for context, card in sorted(self.index):
            rows = self.rows(context, card)
            for group in sorted(rows):
                yield context, self.cards[card], group, {unpack_draw(k): v for k, v in rows[group].items()}

    def summary(self):
        for context, card, group, fights in self.walk():
            front, back, assist, wind, profile = group
            yield dict(context=context.hex(), card=card, front=front, back=back, assist=assist, wind=wind,
                       profile=profile, **statistics(fights))

    def content(self):
        """Order-free digest and fight count. Equal content <=> equal digest."""
        h, n = hashlib.sha256(), 0
        for context, card, group, fights in self.walk():
            h.update(canonical([context.hex(), card, group]).encode('utf-8'))
            for draw, v in sorted(fights.items()):
                h.update(repr((draw, v)).encode())
            n += len(fights)
        return h.hexdigest(), n

    # -- writing
    def context(self, key, info=None):
        """Register a context document. key: everything that identifies results, info: provenance."""
        return self._remember(json.loads(canonical(dict(key=key, info=info or {}))))

    def _live(self, slot):
        if slot in self.live:
            self.live.move_to_end(slot)
            return self.live[slot]
        while len(self.live) >= LIVE_CARDS:
            old = next(iter(self.live))
            if old in self.pending:
                self.flush()
            del self.live[old]
        rows = self.live[slot] = self.rows(*slot)
        return rows

    def add(self, context, card, group, cells, seeds, values):
        """Queue fights of one group. Repeats that agree are counted, not stored again."""
        self.check()
        if self.readonly:
            raise LedgerError('ledger opened read-only')
        try:
            if context not in self.contexts:
                raise LedgerError('unknown context')
            if not len(cells) == len(seeds) == len(values):
                raise LedgerError('column lengths differ')
            for c, s, v in zip(cells, seeds, values):
                if type(c) is not int or not 0 <= c <= 255:
                    raise LedgerError(f'cell {c!r}')
                if type(s) is not int or not 0 <= s < 1 << 64:
                    raise LedgerError(f'seed {s!r}')
                if not (type(v) is int and -1 << 63 <= v < 1 << 63 or type(v) is float and isfinite(v)):
                    raise LedgerError(f'damage {v!r}')
            ident = digest(card)
            slot = context, ident
            have = self._live(slot).setdefault(group, {})
            self.cards.setdefault(ident, card)
            for c, s, v in zip(cells, seeds, values):
                before = len(have)
                self._put(have, card, group, c, s, v)
                if len(have) == before:
                    self.repeats += 1
                    continue
                queue = self.pending.setdefault(slot, {}).setdefault(group, ([], [], []))
                for column, x in zip(queue, (c, s, v)):
                    column.append(x)
                self.waiting += 1
                self.added += 1
        except BaseException as e:
            self.fail(e)
            raise
        if self.waiting >= self.flush_fights or self.due():
            self.flush()

    def stored(self, context, card, group):
        """{draw: damage} known for one group, pending fights included."""
        return self._live((context, digest(card))).get(group, {})

    def fail(self, error):
        """Latch the first failure. Nothing pending is written after it."""
        if self.failed is None:
            self.failed = error

    def check(self):
        """A failure is final: nothing may be appended after a write whose outcome is unknown."""
        if self.failed is not None:
            raise LedgerError(f'ledger already failed: {self.failed!r}') from self.failed

    def due(self):
        return self.waiting and time.monotonic() - self.last >= self.flush_seconds

    def _append(self, data):
        done = self.file.write(data)
        if done != len(data):
            raise LedgerError(f'short write: {done} of {len(data)} bytes')
        os.fsync(self.file.fileno())
        self.bytes += len(data)

    def _open(self):
        self.path = new_file(self.folder, '.led')
        self.file = open(self.path, 'xb', buffering=0)
        self.known = {}
        self._append(FILE_MAGIC)

    def flush(self):
        self.check()
        if self.guard:
            try:
                self.guard()
            except BaseException as e:
                self.fail(e)
                self.pending.clear()
                self.waiting = 0
                raise
        if not self.waiting:
            self.last = time.monotonic()
            return
        try:
            if self.file is not None and self.file.tell() >= self.shard_bytes:
                self.file.close()
                self.file = None
            if self.file is None:
                self._open()
            for (context, ident), groups in self.pending.items():
                docs = self.contexts[context]
                for doc in docs[self.known.get(context, 0):]:
                    body = zlib.compress(canonical(doc).encode('utf-8'), 6)
                    self._append(frame(CONTEXT, context, bytes(16), body))
                self.known[context] = len(docs)
                body = encode_rows(self.cards[ident], [(g, *columns) for g, columns in groups.items()])
                at = self.file.tell() + FRAME_HEAD
                self._append(frame(ROWS, context, ident, body))
                self.index[context, ident].append((self.path, at, len(body)))
        except BaseException as e:
            self.fail(e)
            raise
        self.pending.clear()
        self.waiting = 0
        self.flushes += 1
        self.last = time.monotonic()

    def close(self):
        """Flush and close. After a failure only the handle is released."""
        try:
            if self.failed is None and not self.readonly:
                self.flush()
        finally:
            if self.file is not None:
                self.file.close()
                self.file = None
