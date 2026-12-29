"""A tweak's .deb, read for the files in it (SideInstaller's deb.rs): an `ar`
archive of `debian-binary`, `control.tar.*` and `data.tar.*`, of which only
`data.tar` matters here. What built it decides how that's compressed: Theos
and dpkg-deb have made gzip, xz, lzma (the old "alone" format), bzip2 and
zstd ones over the years.

Only regular files are taken. A package's links point at the jailbreak's own
paths (/var/jb/…), which mean nothing inside an app."""

import ctypes
import io
import tarfile
import zlib

from . import zstd

MAGIC = b"!<arch>\n"
MOST = 1 << 30      # a broken or hostile package may not fill the memory
COMPRESSION_LZMA = 0x306


class DebError(ValueError):
    pass


def members(data):
    """[(name, bytes)] of an `ar` archive. GNU names end in `/`; BSD ones
    longer than 16 bytes are `#1/<length>`, with the name ahead of the data."""
    if not data.startswith(MAGIC):
        raise DebError("it isn't a .deb (no ar archive inside)")
    out, at = [], len(MAGIC)
    while at + 60 <= len(data):
        header = data[at:at + 60]
        try:
            size = int(header[48:58])
        except ValueError:
            size = -1
        if header[58:60] != b"`\n" or size < 0:
            raise DebError("its archive is damaged")
        start, end = at + 60, at + 60 + size
        if end > len(data):
            raise DebError("it's cut short")
        name, body = header[:16].decode("latin-1").strip(), data[start:end]
        if name.startswith("#1/") and name[3:].isdigit():
            length = min(int(name[3:]), len(body))
            name, body = body[:length].decode("latin-1").rstrip("\0"), body[length:]
        out.append((name.rstrip("/"), body))
        at = end + (size & 1)       # each starts on an even offset
    return out


def _whole(make, data):
    """Everything `make()`, a decompressor, gets out of `data`, one stream
    after another."""
    out = bytearray()
    while data:
        d = make()
        out += d.decompress(data, MOST + 1 - len(out))
        if len(out) > MOST:
            raise DebError("it unpacks to more than 1 GB")
        if not d.eof:
            raise DebError("it's cut short")
        data = d.unused_data.lstrip(b"\0")
    return bytes(out)


def _xz_size(data):
    """How much an .xz unpacks to: the sum of its blocks' sizes in the index
    at its end, which the last 12 bytes give the size of."""
    size = (int.from_bytes(data[-8:-4], "little") + 1) * 4
    if data[-2:] != b"YZ" or size + 12 > len(data):
        raise DebError("it's cut short")
    numbers, n, shift = [], 0, 0
    for b in data[-12 - size + 1:-12]:      # after its zero: 7 bits a byte, the lowest first
        n |= (b & 127) << shift
        shift += 7
        if b < 128:
            numbers.append(n)
            n = shift = 0
    return sum(numbers[2:2 + 2 * numbers[0]:2]) if numbers else 0


def _apple_xz(data):
    """xz through iOS's own Compression library, for a Python without lzma
    (Apple once refused one in a-Shell's: createModuleFrameworks.sh)."""
    size = _xz_size(data)
    if size > MOST:
        raise DebError("it unpacks to more than 1 GB")
    decode = ctypes.CDLL("/usr/lib/libcompression.dylib").compression_decode_buffer
    decode.restype = ctypes.c_size_t
    decode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_int]
    out = ctypes.create_string_buffer(size + 1)
    if decode(out, size + 1, data, len(data), None, COMPRESSION_LZMA) != size:
        raise DebError("it couldn't be decompressed")
    return out.raw[:size]


def _lzma(data, kind):
    try:
        import lzma
    except ImportError:
        if kind == "xz":
            return _apple_xz(data)
        raise DebError("its data is compressed as .lzma, which this app's Python can't read")
    try:
        return _whole(lzma.LZMADecompressor, data)
    except lzma.LZMAError as e:
        raise DebError(str(e))


def _bz2(data):
    import bz2
    return _whole(bz2.BZ2Decompressor, data)


def decompress(name, data):
    """`data` decompressed as its member's name says."""
    kind = name.rsplit(".", 1)[-1]
    how = {"tar": lambda: data, "gz": lambda: _whole(lambda: zlib.decompressobj(31), data),
           "xz": lambda: _lzma(data, kind), "lzma": lambda: _lzma(data, kind), "bz2": lambda: _bz2(data),
           "zst": lambda: zstd.decompress(data, MOST)}.get(kind)
    if how is None:
        raise DebError("its data is compressed as .%s, which siboot can't read" % kind)
    try:
        return how()
    except DebError:
        raise
    except (ValueError, OSError, EOFError, zlib.error, ImportError) as e:
        raise DebError("its data couldn't be decompressed (%s)" % e)


def files(data):
    """{path: bytes} of the regular files a .deb installs, the path without
    its leading `./` or `/`. Left out: links, a path that climbs out with
    `..`, and the `._` files of a package made on a Mac, which a signed app
    mustn't have."""
    name, packed = next(((n, d) for n, d in members(data) if n.startswith("data.tar")), (None, None))
    if name is None:
        raise DebError("it has no data.tar, so it isn't a package of files")
    out = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(decompress(name, packed)), mode="r:") as tar:
            for entry in tar:
                parts = [p for p in entry.name.split("/") if p not in ("", ".")]
                if not entry.isreg() or not parts or ".." in parts or parts[-1].startswith("._"):
                    continue
                out["/".join(parts)] = tar.extractfile(entry).read()
    except (tarfile.TarError, EOFError, OSError) as e:
        raise DebError("its file list is damaged (%s)" % e)
    return out
