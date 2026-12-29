"""Apple's developer tools service (DTX messages over
`com.apple.instruments.dtservicehub`), as far as simulating a location needs
it: what Xcode's Simulate Location uses, and SideInstaller's Location page.
It's there once the developer disk image is on the iPhone (jit.ensure_ddi).

iOS keeps a simulated location for as long as the connection that set it is
open, and drops one that isn't sent again now and then (location.py does).

Protocol read from jkcoxson/idevice (MIT): services/dvt."""

import plistlib
import struct
import time

SERVICE = ("com.apple.instruments.dtservicehub",)
LOCATION = "com.apple.instruments.server.services.LocationSimulation"

MAGIC = 0x1F3D5B79
# A message's head: the magic, the head's own length, which fragment of how many, the length of what follows, the
# conversation's number, how far into it, the channel, and whether an answer is wanted.
HEAD = struct.Struct("<IIHHIIIiI")
# A payload's: its kind, three bytes of flags, the length of the arguments, that of arguments and object, more flags.
PAYLOAD = struct.Struct("<4BIII")
CALL, FAILED = 2, 4                 # kinds: a method call, and an answer that is an NSError
ARGUMENTS = struct.Struct("<4I")    # the arguments' own head: a buffer size (Xcode's 496), 0, their length, 0
NULL, BYTES, NUMBER = 10, 2, 3      # an argument's type; each comes after a null key
MOST = 32 << 20                     # a longer message isn't one


class DvtError(Exception):
    pass


def archive(value):
    """A string or a number as NSKeyedArchiver writes it."""
    return plistlib.dumps({"$version": 100000, "$archiver": "NSKeyedArchiver", "$top": {"root": plistlib.UID(1)},
                           "$objects": ["$null", value]}, fmt=plistlib.FMT_BINARY)


def unarchive(data):
    """What an NSKeyedArchiver archive holds, in plain Python: an NSError is
    a dictionary of its fields."""
    try:
        whole = plistlib.loads(data)
        objects = whole["$objects"]

        def value(v, depth=0):
            if depth > 32:
                return None
            if isinstance(v, plistlib.UID):
                if v.data == 0:
                    return None         # "$null"
                v = objects[v.data]
            if isinstance(v, dict):
                if "NS.keys" in v:
                    return dict(zip([value(k, depth + 1) for k in v["NS.keys"]],
                                    [value(o, depth + 1) for o in v.get("NS.objects", ())]))
                if "NS.objects" in v:
                    return [value(o, depth + 1) for o in v["NS.objects"]]
                if "NS.string" in v:
                    return value(v["NS.string"], depth + 1)
                return {k: value(o, depth + 1) for k, o in v.items() if k != "$class"}
            return v

        return value(whole["$top"]["root"])
    except Exception as e:
        raise DvtError("an answer siboot can't read (%s)" % e) from e


def _arguments(args):
    """A call's arguments: archived objects (bytes) and numbers."""
    out = b""
    for a in args:
        out += struct.pack("<I", NULL)
        out += struct.pack("<II", BYTES, len(a)) + a if isinstance(a, bytes) else struct.pack("<II", NUMBER, a)
    return ARGUMENTS.pack(496, 0, len(out), 0) + out if args else b""


def why(answer):
    """An NSError's words."""
    if not isinstance(answer, dict):
        return str(answer or "no reason given")
    info = answer.get("NSUserInfo")
    said = info.get("NSLocalizedDescription") if isinstance(info, dict) else None
    return str(said or "%s %s" % (answer.get("NSDomain") or "error", answer.get("NSCode")))


class Hub:
    """One connection to the service. For one thread at a time."""

    def __init__(self, conn):
        self.conn = conn
        self.calls = self.channels = 0
        self.head, self.body = None, b""    # of a message that isn't all here yet

    def close(self):
        self.conn.close()

    # ------------------------------------------------------------ messages

    def _send(self, number, index, channel, wants, kind=0, arguments=b"", what=b""):
        payload = PAYLOAD.pack(kind, 0, 0, 0, len(arguments), len(arguments) + len(what), 0) + arguments + what
        self.conn.write_all(HEAD.pack(MAGIC, HEAD.size, 0, 1, len(payload), number, index, channel, wants) + payload,
                            timeout=10)

    def _read(self, n, end):
        return self.conn.read_exact(n, max(end - time.monotonic(), 0.01))

    def _next(self, end):
        """The next message whole: (its head, its kind, its object). One that
        doesn't arrive in time is carried on with the next time: reading it
        from its middle would lose every message after it."""
        while True:
            if self.head is None:
                head = HEAD.unpack(self._read(HEAD.size, end))
                if head[0] != MAGIC or head[1] != HEAD.size or head[4] > MOST:
                    raise DvtError("the developer service sent something siboot can't read")
                self.head = head
            _, _, fragment, count, size = self.head[:5]
            if count > 1 and fragment == 0:
                # The first of several is a head alone.
                self.head, self.body = None, b""
                continue
            piece = self._read(size, end) if size else b""
            head, self.head = self.head, None
            self.body += piece
            if fragment < count - 1:
                if len(self.body) > MOST:
                    raise DvtError("the developer service sent something siboot can't read")
                continue
            body, self.body = self.body, b""
            if len(body) < PAYLOAD.size:
                return head, 0, b""
            kind, _, _, _, arguments, total, _ = PAYLOAD.unpack_from(body)
            return head, kind, body[PAYLOAD.size + arguments:PAYLOAD.size + max(arguments, total)]

    def call(self, channel, selector, args=(), timeout=10):
        """Calls a method and waits for its answer: the object in it, None
        when it's only acknowledged. What the iPhone asks meanwhile is
        acknowledged too, or it would wait for it."""
        self.calls += 1
        number = self.calls
        self._send(number, 0, channel, 1, CALL, _arguments(args), archive(selector))
        end = time.monotonic() + timeout
        while True:
            (_, _, _, _, _, theirs, index, wire, wants), kind, what = self._next(end)
            if index and theirs == number:
                answer = unarchive(what) if what else None
                if kind == FAILED:
                    raise DvtError(why(answer))
                return answer
            if wants:
                self._send(theirs, index + 1, wire, 0)

    def channel(self, name):
        """A channel to one of the services the hub has."""
        self.channels += 1
        code = self.channels
        if self.call(0, "_requestChannelWithCode:identifier:", (code, archive(name))) is not None:
            raise DvtError("the developer service has no %s" % name.rsplit(".", 1)[-1])
        return code


class LocationSimulation:
    """Where the iPhone is told it is."""

    def __init__(self, hub):
        self.hub, self.channel = hub, hub.channel(LOCATION)

    @classmethod
    def open(cls, session):
        conn = session.connect(SERVICE)
        try:
            return cls(Hub(conn))
        except BaseException:
            conn.close()
            raise

    def set(self, latitude, longitude, timeout=10):
        self.hub.call(self.channel, "simulateLocationWithLatitude:longitude:",
                      (archive(float(latitude)), archive(float(longitude))), timeout)

    def clear(self, timeout=10):
        """The iPhone's own location again."""
        self.hub.call(self.channel, "stopLocationSimulation", (), timeout)

    def close(self):
        self.hub.close()
