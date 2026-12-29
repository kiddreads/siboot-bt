"""What a Mach-O loads, read and changed before it's signed (SideInstaller's
`MachOEditor`): the libraries it no longer loads, the ones it loads as well
(tweaks), the ones it finds somewhere else, a run path, and the SDK it says
it was built with.

Load commands sit between the header and the first section's bytes, and only
point at offsets elsewhere, never at each other: they are rewritten in place,
and grow into the padding the linker leaves after them. So a big binary needs
no more than its first bytes in memory (`codesign.read_head`), and the signer
takes those changed ones in place of the archive's (`bundle.Entry.edited`)."""

import struct

from . import codesign

LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB = 0xC, 0x80000018, 0x8000001F
LC_LAZY_LOAD_DYLIB, LC_LOAD_UPWARD_DYLIB = 0x20, 0x80000023
LOADS = (LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB, LC_LAZY_LOAD_DYLIB, LC_LOAD_UPWARD_DYLIB)
LC_RPATH = 0x8000001C
LC_BUILD_VERSION, LC_VERSION_MIN_IPHONEOS = 0x32, 0x25

ARM64, ARM64E = 0x0100000C, 2
FAT, FAT_64 = b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"

NOWHERE = "/-"      # what a library that only keeps its place is pointed at: nothing is there


class NoRoom(codesign.SignError):
    """The commands no longer fit before the first section."""


def commands(head):
    """[(command, its bytes)] of a thin 64-bit Mach-O, from its first bytes;
    [] when it's none, or its load commands aren't all there."""
    if head[:4] != codesign.THIN or len(head) < 32:
        return []
    count, size = struct.unpack_from("<II", head, 16)
    out, at, end = [], 32, 32 + size
    if end > len(head):
        return []
    for _ in range(count):
        if at + 8 > end:
            return []
        cmd, length = struct.unpack_from("<II", head, at)
        if length < 8 or at + length > end:
            return []
        out.append((cmd, bytes(head[at:at + length])))
        at += length
    return out


def _text(command):
    """The path a dylib or run path command names, at the offset it gives."""
    if len(command) < 12:
        return None
    at = struct.unpack_from("<I", command, 8)[0]
    if not 12 <= at < len(command):
        return None
    try:
        return command[at:].split(b"\0", 1)[0].decode("utf-8")
    except UnicodeDecodeError:
        return None


def dylibs(head):
    """The libraries it loads, in load order."""
    return [p for p in (_text(c) for cmd, c in commands(head) if cmd in LOADS) if p is not None]


def rpaths(head):
    return [p for p in (_text(c) for cmd, c in commands(head) if cmd == LC_RPATH) if p is not None]


def _named(cmd, middle, path):
    """A load command: its number and size, `middle`, then `path` padded to 8."""
    name = path.encode() + b"\0"
    at = 12 + len(middle)
    size = (at + len(name) + 7) & ~7
    return struct.pack("<III", cmd, size, at) + middle + name + b"\0" * (size - at - len(name))


def _dylib(path, cmd=LC_LOAD_DYLIB, versions=struct.pack("<III", 2, 0x10000, 0x10000)):
    """`versions`: its timestamp, current and compatibility version."""
    return _named(cmd, versions, path)


def changed(head, length, name="It", remove=(), repoint=None, rpath=None, add=(), sdk=None):
    """The first bytes `head` of a Mach-O of `length` bytes with its load
    commands changed: as many bytes, the same ones when nothing changes.

    `remove`: libraries it stops loading. Symbols are bound to libraries by
    their place in the load order, so taking out one that others follow, as
    zsign does, would bind theirs to the wrong library: those at the end,
    where tweaks are injected, are taken out, and one further up becomes a
    weak load of a path that isn't there, which dyld skips, in its place.
    `repoint(path)`: another path for a library, or None. `rpath`: a run path
    it has from now on. `add`: libraries it loads as well, last, so none
    already there changes place. `sdk`: raised to this number when lower.

    dyld refuses a binary that names a library twice ("duplicate linked
    dylib", for one built with a recent SDK), so where two would become the
    same path, the second is written another way: `/./-`, `@rpath/./X`."""
    mach = codesign.Thin(head, length)
    listed = commands(head)
    remove = set(remove)
    loads = [i for i, (cmd, _) in enumerate(listed) if cmd in LOADS]
    gone = set()
    for i in reversed(loads):
        if _text(listed[i][1]) not in remove:
            break
        gone.add(i)
    paths = {i: _text(listed[i][1]) for i in loads if i not in gone}
    after = {i: NOWHERE if path in remove else repoint(path) or path if repoint else path
             for i, path in paths.items() if path is not None}
    taken = {path for i, path in paths.items() if after.get(i) == path}
    out = []
    for i, (cmd, c) in enumerate(listed):
        if i in gone:
            continue
        if i in after and after[i] != paths[i]:
            path = after[i]
            while path in taken:
                path = path.replace("/", "/./", 1)
            taken.add(path)
            c = _dylib(path, LC_LOAD_WEAK_DYLIB) if paths[i] in remove else _dylib(path, cmd, c[12:24])
        elif sdk and cmd in (LC_BUILD_VERSION, LC_VERSION_MIN_IPHONEOS):
            at = 16 if cmd == LC_BUILD_VERSION else 12      # after the platform and minimum; after the minimum
            if len(c) >= at + 4 and struct.unpack_from("<I", c, at)[0] < sdk << 16:
                c = c[:at] + struct.pack("<I", sdk << 16) + c[at + 4:]
        out.append(c)
    if rpath and rpath not in rpaths(head):
        out.append(_named(LC_RPATH, b"", rpath))
    out += [_dylib(path) for path in dict.fromkeys(add) if path not in taken]
    body, old = b"".join(out), 32 + mach.sizeofcmds
    end = 32 + len(body)
    if end > old and (mach.first_section is None or end > min(mach.first_section, len(head)) or any(head[old:end])):
        raise NoRoom("%s has no room left for another library to load." % name)
    new = bytearray(head)
    new[32:max(end, old)] = body + b"\0" * (old - end)
    struct.pack_into("<II", new, 16, len(out), len(body))
    return bytes(new)


def slices(data):
    """[(cpu, subtype, offset, size)] of a fat Mach-O; [] for anything else,
    and for one whose slices don't lie inside it."""
    if data[:4] not in (FAT, FAT_64) or len(data) < 8:
        return []
    wide = data[:4] == FAT_64
    form, count = (">IIQQII" if wide else ">IIIII"), struct.unpack_from(">I", data, 4)[0]
    step = struct.calcsize(form)
    if not 0 < count <= 16 or len(data) < 8 + count * step:
        return []
    out = [struct.unpack_from(form, data, 8 + i * step)[:4] for i in range(count)]
    return out if all(at + size <= len(data) for _, _, at, size in out) else []


def changed_file(data, name="It", **changes):
    """A whole Mach-O, thin or fat, with every 64-bit slice's load commands
    changed as `changed` does."""
    if codesign.is_thin(data):
        head = codesign.head_of(data)
        return changed(head, len(data), name, **changes) + data[len(head):]
    out = bytearray(data)
    for _, _, at, size in slices(data):
        piece = data[at:at + size]
        if codesign.is_thin(piece):
            head = codesign.head_of(piece)
            out[at:at + len(head)] = changed(head, size, name, **changes)
    return bytes(out)


def is_arm64(cpu, subtype):
    return cpu == ARM64 and subtype & 0xFFFFFF != ARM64E


def arm64(data):
    """A library cut down to its arm64 slice, the one an app's process loads.
    The others only add size, and an arm64e slice of the old ABI makes iOS 26
    refuse the whole file ("does not match fat header"). None when it has
    none: arm64e alone, 32-bit, or no Mach-O."""
    if codesign.is_thin(data) and len(data) >= 12:
        return data if is_arm64(*struct.unpack_from("<II", data, 4)) else None
    return next((data[at:at + size] for cpu, sub, at, size in slices(data) if is_arm64(cpu, sub)), None)
