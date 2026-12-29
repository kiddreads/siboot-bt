"""A zstd decoder (RFC 8878), for the tweaks packed that way (deb.py):
Python has one of its own from 3.14 on, and a-Shell ships 3.13. No
dictionaries, and the checksum at a frame's end isn't checked (the tar inside
has its own)."""

import struct

MAGIC = b"\x28\xb5\x2f\xfd"
BLOCK = 1 << 17     # the most one block unpacks to


class ZstdError(ValueError):
    pass


# Extra bits and first value of each literal length and match length code.
_LL = [(0, n) for n in range(16)] + [(1, 16), (1, 18), (1, 20), (1, 22), (2, 24), (2, 28), (3, 32), (3, 40), (4, 48)] + [
    (n, 1 << n) for n in range(6, 17)]
_ML = [(0, n + 3) for n in range(32)] + [(1, 35), (1, 37), (1, 39), (1, 41), (2, 43), (2, 47), (3, 51), (3, 59), (4, 67),
                                         (4, 83), (5, 99)] + [(n, (1 << n) + 3) for n in range(7, 17)]
_OF = [(n, 1 << n) for n in range(32)]


class _Backward:
    """Bits read from the end of `data` to its start, the way its two kinds
    of code are: the last byte's highest set bit ends the padding."""

    def __init__(self, data):
        if not data or not data[-1]:
            raise ZstdError("a bit stream has no end")
        self.data = data
        self.left = len(data) * 8 - 9 + data[-1].bit_length()       # bits not read yet
        self.held = self.first = 0      # `held`: the bits from `first` on
        self._fill()

    def _fill(self):
        """Holds the 32 bytes before what's left, so no read is done on a
        number as long as the stream."""
        end = (self.left + 7) >> 3
        start = max(end - 32, 0)
        self.held, self.first = int.from_bytes(self.data[start:end], "little"), start * 8

    def read(self, n):
        """Past the start of the data the bits are zeros (and `left` is below 0)."""
        if not n:
            return 0
        at = self.left - n
        if at < self.first and self.first:
            self._fill()
        self.left = at
        at -= self.first
        return (self.held >> at if at >= 0 else self.held << -at) & ((1 << n) - 1)


def _counts(data, at, most):
    """An FSE table's description at `at`: (its accuracy, each symbol's
    count, where it ends)."""
    held = int.from_bytes(data[at:at + 512], "little")
    accuracy, used = (held & 15) + 5, 4
    if accuracy > most:
        raise ZstdError("a table is bigger than it may be")
    left, out = 1 << accuracy, []
    while left > 0:
        bits = (left + 1).bit_length()
        value = held >> used & ((1 << bits) - 1)
        low = (1 << bits - 1) - 1
        spare = (1 << bits) - 2 - left
        used += bits
        if value & low < spare:
            used -= 1
            value &= low
        elif value > low:
            value -= spare
        out.append(value - 1)
        left -= abs(value - 1)
        while value == 1:       # how many zeros follow, 3 at a time
            more = held >> used & 3
            used += 2
            out += [0] * more
            if more != 3:
                break
        if len(out) > 256:
            raise ZstdError("a table names too many symbols")
    end = at + (used + 7 >> 3)
    if left or end > len(data):
        raise ZstdError("a table is damaged")
    return accuracy, out, end


def _table(accuracy, counts):
    """[(symbol, bits to read, what to add to them for the next state)]."""
    size = 1 << accuracy
    symbols, high, seen = [0] * size, size, list(counts)
    for s, n in enumerate(counts):
        if n == -1:
            high -= 1
            symbols[high], seen[s] = s, 1
    at, step = 0, (size >> 1) + (size >> 3) + 3
    for s, n in enumerate(counts):
        for _ in range(n):
            symbols[at] = s
            at = (at + step) % size
            while at >= high:
                at = (at + step) % size
    out = []
    for s in symbols:
        n = seen[s]
        seen[s] += 1
        bits = accuracy + 1 - n.bit_length()
        out.append((s, bits, (n << bits) - size))
    return accuracy, out


_DEFAULT = [
    _table(6, [4, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 1, 1, 1, 2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 2, 1, 1, 1, 1, 1] + [-1] * 4),
    _table(5, [1] * 6 + [2] * 3 + [1] * 15 + [-1] * 5),
    _table(6, [1, 4, 3] + [2] * 6 + [1] * 37 + [-1] * 7),
]
_MOST = (9, 8, 9)       # the accuracy each may have: literal lengths, offsets, match lengths


def _weights(data, at):
    """A Huffman tree's description at `at`: (each symbol's weight, where it
    ends)."""
    n = data[at]
    at += 1
    if n >= 128:
        count = n - 127
        end = at + (count + 1 >> 1)
        return [data[at + (i >> 1)] >> 4 & 15 if i % 2 == 0 else data[at + (i >> 1)] & 15 for i in range(count)], end
    accuracy, counts, start = _counts(data, at, 6)
    table = _table(accuracy, counts)[1]
    bits = _Backward(data[start:at + n])
    states = [bits.read(accuracy), bits.read(accuracy)]
    out, turn = [], 0
    while True:
        symbol, more, base = table[states[turn]]
        out.append(symbol)
        states[turn] = base + bits.read(more)
        turn ^= 1
        if bits.left < 0:
            out.append(table[states[turn]][0])
            return out, at + n
        if len(out) > 255:
            raise ZstdError("a Huffman tree is damaged")


def _huffman(weights):
    """(the longest code's bits, [(symbol, bits)] by the next that many)."""
    total = sum(1 << w - 1 for w in weights if w)
    if not total:
        raise ZstdError("a Huffman tree is empty")
    longest = total.bit_length()
    rest = (1 << longest) - total
    if rest & rest - 1 or longest > 11:
        raise ZstdError("a Huffman tree is damaged")
    weights = weights + [rest.bit_length()]
    out = []
    for w in range(1, longest + 1):
        for s, its in enumerate(weights):
            if its == w:
                out += [(s, longest + 1 - w)] * (1 << w - 1)
    return longest, out


def _literals(data, table, size):
    """`size` literals of one Huffman stream."""
    longest, codes = table
    if not data or not data[-1]:
        raise ZstdError("a literal stream has no end")
    out = bytearray(size)
    left = len(data) * 8 - 9 + data[-1].bit_length()
    mask, i = (1 << longest) - 1, 0
    while i < size:
        # 32 bytes at a time: their number is short, so reading it is quick.
        end = left + 7 >> 3
        start = max(end - 32, 0)
        held, at = int.from_bytes(data[start:end], "little") << longest, left - start * 8
        stop = longest if start else 1
        while i < size and at >= stop:
            symbol, bits = codes[held >> at & mask]
            out[i] = symbol
            at -= bits
            i += 1
        left = at + start * 8
        if i < size and left <= 0:
            raise ZstdError("a literal stream is cut short")
    if left:
        raise ZstdError("a literal stream has bytes left")
    return out


class _Frame:
    def __init__(self, out):
        self.out, self.start = out, len(out)
        self.huffman, self.tables, self.offsets = None, [None] * 3, [1, 4, 8]

    def block(self, data):
        literals, at = self.read_literals(data)
        if at >= len(data):
            raise ZstdError("a block is cut short")
        n = data[at]
        at += 1
        if n == 255:
            n, at = data[at] + (data[at + 1] << 8) + 0x7F00, at + 2
        elif n >= 128:
            n, at = (n - 128 << 8) + data[at], at + 1
        if n:
            at = self.read_tables(data, at)
            self.sequences(_Backward(data[at:]), n, literals)
        else:
            self.out += literals

    def read_literals(self, data):
        kind, form = data[0] & 3, data[0] >> 2 & 3
        if kind < 2:
            size, at = [(data[0] >> 3, 1), (int.from_bytes(data[:2], "little") >> 4, 2), (data[0] >> 3, 1),
                        (int.from_bytes(data[:3], "little") >> 4, 3)][form]
            if size > BLOCK:
                raise ZstdError("a block is bigger than it may be")
            return (data[at:at + size], at + size) if kind == 0 else (data[at:at + 1] * size, at + 1)
        width, at = ((10, 3), (10, 3), (14, 4), (18, 5))[form]
        header = int.from_bytes(data[:at], "little") >> 4
        size, packed = header & ((1 << width) - 1), header >> width
        end = at + packed
        if end > len(data) or size > BLOCK:
            raise ZstdError("a block's literals run past it")
        if kind == 2:
            weights, at = _weights(data, at)
            self.huffman = _huffman(weights)
        if self.huffman is None:
            raise ZstdError("a block repeats a tree no other had")
        if form == 0:
            return _literals(data[at:end], self.huffman, size), end
        ends, each = struct.unpack_from("<3H", data, at), size + 3 >> 2
        at += 6
        out = bytearray()
        for n in ends:
            out += _literals(data[at:at + n], self.huffman, each)
            at += n
        return out + _literals(data[at:end], self.huffman, size - 3 * each), end

    def read_tables(self, data, at):
        modes = data[at]
        at += 1
        for i in range(3):
            mode = modes >> 6 - 2 * i & 3
            if mode == 0:
                self.tables[i] = _DEFAULT[i]
            elif mode == 1:
                self.tables[i], at = (0, [(data[at], 0, 0)]), at + 1
            elif mode == 2:
                accuracy, counts, at = _counts(data, at, _MOST[i])
                self.tables[i] = _table(accuracy, counts)
            elif self.tables[i] is None:
                raise ZstdError("a block repeats a table no other had")
        return at

    def sequences(self, bits, count, literals):
        (la, lt), (oa, ot), (ma, mt) = self.tables
        read, out, used = bits.read, self.out, 0
        limit = len(out) + BLOCK
        r1, r2, r3 = self.offsets
        ls, os, ms = read(la), read(oa), read(ma)
        for left in range(count - 1, -1, -1):
            (lc, lb, ln), (oc, ob, on), (mc, mb, mn) = lt[ls], ot[os], mt[ms]
            more, offset = _OF[oc]
            offset += read(more)
            more, match = _ML[mc]
            match += read(more)
            more, plain = _LL[lc]
            plain += read(more)
            if left:
                ls, ms, os = ln + read(lb), mn + read(mb), on + read(ob)
            if offset > 3:
                offset -= 3
                r1, r2, r3 = offset, r1, r2
            else:
                if not plain:
                    offset += 1
                if offset == 2:
                    offset = r2
                    r1, r2 = r2, r1
                elif offset > 2:
                    offset = r3 if offset == 3 else r1 - 1
                    r1, r2, r3 = offset, r1, r2
                else:
                    offset = r1
            if plain:
                out += literals[used:used + plain]
                used += plain
            size = len(out)
            at = size - offset
            if at < self.start or offset < 1 or size + match > limit:
                raise ZstdError("a match is outside the data")
            if offset >= match:
                out += out[at:at + match]
            else:
                out += (out[at:] * (match // offset + 1))[:match]
        if bits.left or used > len(literals):
            raise ZstdError("a block's sequences don't end where it does")
        self.offsets = [r1, r2, r3]
        out += literals[used:]


def decompress(data, most=1 << 30):
    """Every frame in `data`, decompressed; ZstdError when it's damaged, or
    unpacks to more than `most` bytes."""
    out, at = bytearray(), 0
    try:
        while at < len(data):
            magic = data[at:at + 4]
            if len(magic) == 4 and magic[1:] == b"\x2a\x4d\x18" and magic[0] >> 4 == 5:     # a frame to skip
                at += 8 + struct.unpack_from("<I", data, at + 4)[0]
                continue
            if magic != MAGIC:
                raise ZstdError("it isn't zstd data")
            flags = data[at + 4]
            single, at = flags & 0x20, at + 5
            at += 0 if single else 1
            named = (0, 1, 2, 4)[flags & 3]
            if any(data[at:at + named]):
                raise ZstdError("it needs a dictionary")
            at += named + (1 if single else 0, 2, 4, 8)[flags >> 6]
            frame, last = _Frame(out), False
            while not last:
                header = int.from_bytes(data[at:at + 3], "little")
                at += 3
                last, kind, size = header & 1, header >> 1 & 3, header >> 3
                if kind == 3 or at + (1 if kind == 1 else size) > len(data):
                    raise ZstdError("it's cut short")
                if kind == 1:
                    out += data[at:at + 1] * size
                    size = 1
                elif kind == 0:
                    out += data[at:at + size]
                else:
                    frame.block(data[at:at + size])
                at += size
                if len(out) > most:
                    raise ZstdError("it unpacks to more than it may")
            at += 4 if flags & 4 else 0
    except (IndexError, struct.error):
        raise ZstdError("it's damaged")
    return bytes(out)
