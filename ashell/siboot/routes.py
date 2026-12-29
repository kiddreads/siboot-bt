"""Routes for Tools › Location: the way in a file, how long it is, and where
along it the iPhone should be at any moment.

SideInstaller's (LocationView.swift): a GPX, KML or GeoJSON file, other JSON
with latitudes and longitudes, or CSV or plain text with a coordinate on each
line, the formats StikDebug imports. What's in a file decides how it's read,
not its name. Its path wins (a GPX track, then its route; a KML or GeoJSON
line), then its single places, so that the points of interest a track often
carries don't end up in the way."""

import bisect
import calendar
import json
import math
import os
import re
import xml.parsers.expat

WALK, CYCLE, DRIVE, RECORDED = "walk", "cycle", "drive", "recorded"
# m/s: walking pace (5 km/h), a bicycle's (20), and StikDebug's for a route (48).
PACES = {WALK: 1.4, CYCLE: 5.5, DRIVE: 13.4}
EARTH = 6371008.8       # m, its mean radius


class RouteError(Exception):
    pass


def valid(latitude, longitude):
    return -90 <= latitude <= 90 and -180 <= longitude <= 180


def shown(point):
    return "%.5f, %.5f" % point


def in_words(meters, seconds):
    """How long a way is, for a command's answer: "12.4 km, about 9 min"."""
    minutes = max(1, round(seconds / 60))
    far = "%d m" % meters if meters < 1000 else "%.1f km" % (meters / 1000) if meters < 1e5 else "%d km" % (meters / 1000)
    return "%s, about %s" % (far, "%d min" % minutes if minutes < 60 else
                             "%d h %02d min" % divmod(minutes, 60) if minutes % 60 else "%d h" % (minutes // 60))


def distance(a, b):
    """Meters from `a` to `b`, (latitude, longitude) each."""
    la, lb = math.radians(a[0]), math.radians(b[0])
    h = (math.sin((lb - la) / 2) ** 2
         + math.cos(la) * math.cos(lb) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2)
    return 2 * EARTH * math.asin(min(1.0, math.sqrt(h)))


_TYPED = re.compile(r"\(?\s*([-+]?\d{1,3}(?:\.\d+)?)\s*°?\s*([NS]?)\s*[,;\s]\s*([-+]?\d{1,3}(?:\.\d+)?)\s*°?\s*([EW]?)"
                    r"\s*\)?", re.I)


_COMMAS = re.compile(r"^([-+]?\d{1,3}),(\d+)(?:\s*;\s*|,?\s+)([-+]?\d{1,3}),(\d+)$")


def coordinate(text):
    """The place typed or pasted as "45.4642, 9.19", or as Apple's Maps copies
    it ("45.46420° N, 9.19000° E"), or None. With decimal commas too, as
    Shortcuts writes a number in half of Europe: "45,4642 9,19"."""
    text = _COMMAS.sub(r"\1.\2 \3.\4", text.strip())
    m = _TYPED.fullmatch(text)
    if m is None:
        return None
    point = float(m[1]) * (-1 if m[2].upper() == "S" else 1), float(m[3]) * (-1 if m[4].upper() == "W" else 1)
    return point if valid(*point) else None


# --------------------------------------------------------------------- files

def _place(latitude, longitude):
    return (latitude, longitude) if valid(latitude, longitude) else None


def _either(first, second):
    """Latitude first, or the other way round when that isn't a place and the
    other is."""
    return _place(first, second) or _place(second, first)


def _number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return math.nan         # no place has it


_TIME = re.compile(r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(?:[.,](\d+))?\s*(?:Z|([-+])(\d\d):?(\d\d))?", re.I)


def _time(text):
    """A GPX or KML time in seconds, or None."""
    m = _TIME.fullmatch((text or "").strip())
    if m is None:
        return None
    try:
        at = calendar.timegm(tuple(int(m[i]) for i in range(1, 7)))
    except ValueError:
        return None
    if m[8]:
        off = int(m[9]) * 3600 + int(m[10]) * 60
        at += off if m[8] == "-" else -off
    return at + (float("0." + m[7]) if m[7] else 0)


class _Xml:
    """A GPX or KML file's points, each [place, time or None].

    GPX: `trkpt`, `rtept` and `wpt`, each with its `<time>`. KML: the
    `coordinates` of a `LineString` or `LinearRing` (the path) and of a
    `Point` (a place), and a `gx:Track`'s `gx:coord`s, timed by its `when`s,
    which it lists separately in the same order."""

    POINTS = {"trkpt": 0, "rtept": 1, "wpt": 2}

    def __init__(self):
        self.found = [], [], []         # tracks, routes, places
        self.root = None
        self.point = self.text = self.geometry = None
        self.track = None               # (times, places) in a gx:Track

    def read(self, data, encoding=None):
        p = xml.parsers.expat.ParserCreate(encoding)
        p.buffer_text, p.buffer_size = True, 1 << 20    # a KML's way is one long text
        p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = self.start, self.end, self.characters
        # A route needs no entities, and a file that nests them could take all of the iPhone's memory.
        p.EntityDeclHandler = self.entity
        p.Parse(data, True)
        return next((points for points in self.found if points), [])

    def entity(self, *_):
        raise RouteError("entities")

    def start(self, name, attributes):
        name = name.rsplit(":", 1)[-1].lower()
        self.root = self.root or name
        if name in self.POINTS:
            place = _place(_number(attributes.get("lat")), _number(attributes.get("lon")))
            self.point = [place, None] if place else None
        elif name == "time" and self.point is not None:
            self.text = ""
        elif name in ("point", "linestring", "linearring"):
            self.geometry = name
        elif name == "coordinates" and self.geometry is not None:
            self.text = ""
        elif name == "track":
            self.track = [], []
        elif name in ("when", "coord") and self.track is not None:
            self.text = ""

    def characters(self, text):
        if self.text is not None:
            self.text += text

    def end(self, name):
        name = name.rsplit(":", 1)[-1].lower()
        if name == "time":
            if self.text is not None and self.point is not None:
                self.point[1] = _time(self.text)
            self.text = None
        elif name in self.POINTS:
            if self.point is not None:
                self.found[self.POINTS[name]].append(self.point)
            self.point = None
        elif name == "coordinates":
            if self.text is not None and self.geometry is not None:
                # `longitude,latitude[,altitude]`, a space between places.
                into = self.found[2 if self.geometry == "point" else 0]
                for one in self.text.split():
                    values = [_number(v) for v in one.split(",")]
                    place = _place(values[1], values[0]) if len(values) > 1 else None
                    if place:
                        into.append([place, None])
            self.text = None
        elif name in ("point", "linestring", "linearring"):
            self.geometry = None
        elif name == "when" and self.track is not None:
            self.track[0].append(_time(self.text))
            self.text = None
        elif name == "coord" and self.track is not None:
            values = [_number(v) for v in (self.text or "").split()]
            place = _place(values[1], values[0]) if len(values) > 1 else None
            if place:
                self.track[1].append(place)
            self.text = None
        elif name == "track" and self.track is not None:
            times, places = self.track
            timed = len(times) == len(places)       # the times only fit when there's one for each
            self.found[0].extend([place, times[i] if timed else None] for i, place in enumerate(places))
            self.track = None


def _json_number(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else \
        _number(v) if isinstance(v, str) else math.nan


def _from_json(whole):
    """GeoJSON, whose places are [longitude, latitude], or any other JSON
    whose objects have latitude and longitude keys, or whose pairs are
    [latitude, longitude]. GeoJSON's lines and outer rings are the path, its
    points the places; anything else is the path, in the order it's listed."""
    path, places = [], []

    def position(v):
        return _place(_json_number(v[1]), _json_number(v[0])) if isinstance(v, list) and len(v) > 1 else None

    def positions(v):
        return [p for p in map(position, v) if p] if isinstance(v, list) else []

    def rows(v):
        return v if isinstance(v, list) else []

    def collect(o):
        if isinstance(o, dict):
            kind, at = str(o.get("type")).lower(), o.get("coordinates")
            if kind in ("featurecollection", "geometrycollection"):
                for one in rows(o.get("features" if kind == "featurecollection" else "geometries")):
                    collect(one)
            elif kind == "feature":
                collect(o.get("geometry"))
            elif kind == "point":
                places.extend(positions([at]))
            elif kind == "multipoint":
                places.extend(positions(at))
            elif kind == "linestring":
                path.extend(positions(at))
            elif kind == "multilinestring":
                for line in rows(at):
                    path.extend(positions(line))
            elif kind == "polygon":
                path.extend(positions(rows(at)[0] if rows(at) else None))
            elif kind == "multipolygon":
                for polygon in rows(at):
                    path.extend(positions(rows(polygon)[0] if rows(polygon) else None))
            else:
                keyed = {}
                for k, v in o.items():
                    keyed.setdefault(k.lower(), v)
                latitude, longitude = (next((n for n in (_json_number(keyed.get(k)) for k in names)
                                             if not math.isnan(n)), math.nan)
                                       for names in (("latitude", "lat"), ("longitude", "lon", "lng", "long")))
                if math.isnan(latitude) or math.isnan(longitude):
                    for v in o.values():        # a wrapper
                        collect(v)
                elif valid(latitude, longitude):
                    path.append((latitude, longitude))
        elif isinstance(o, list):
            pair = [_json_number(v) for v in o[:2]]
            if len(pair) == 2 and not any(map(math.isnan, pair)):
                place = _either(*pair)
                if place:
                    path.append(place)
            else:
                for one in o:
                    collect(one)

    collect(whole)
    return [[p, None] for p in path or places]


_NUMBERS = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)")
LATITUDES, LONGITUDES = ("lat", "latitude"), ("lon", "lng", "long", "longitude")


def _from_text(text):
    """One place a line: from the columns a first line names, or else the
    first two numbers of the line, latitude first, as maps copy them. Between
    semicolons or tabs a number may have a decimal comma, as spreadsheets
    write it in half of Europe."""
    columns, found = None, []
    for line in text.splitlines():
        between = next((c for c in ";\t" if c in line), ",")
        fields = [f.strip().strip("\"'") for f in line.split(between)]
        if between != ",":
            fields = [re.sub(r"^([-+]?\d+),(\d+)$", r"\1.\2", f) for f in fields]
        if columns is None:
            named = [next((i for i, f in enumerate(fields) if f.lower() in names), None)
                     for names in (LATITUDES, LONGITUDES)]
            if None not in named:
                columns = named
                continue
        if columns and max(columns) < len(fields):
            pair = [_NUMBERS.search(fields[i]) for i in columns]
            if all(pair):
                place = _place(float(pair[0][0]), float(pair[1][0]))
                if place:
                    found.append([place, None])
                continue
        values = [float(n) for n in _NUMBERS.findall(" ".join(fields))[:2]]
        place = _either(*values) if len(values) == 2 else None
        if place:
            found.append([place, None])
    return found


def read(data, file_name):
    """The Route in a file."""
    encoding = None
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        data, encoding = data.decode("utf-16", "replace").encode(), "utf-8"
    start = data[:256].decode("utf-8", "replace").lstrip("\ufeff \t\r\n\v\f")[:1]
    unreadable = RouteError("siboot couldn't read %s as a route. Import a GPX, KML or GeoJSON file, or one with a "
                            "latitude and longitude on each line." % file_name)
    if start == "<":
        reader = _Xml()
        try:
            found = reader.read(data, encoding)
        except (xml.parsers.expat.ExpatError, RouteError, ValueError, LookupError) as e:
            raise unreadable from e
    elif start in ("{", "["):
        try:
            found = _from_json(json.loads(data.decode("utf-8-sig", "replace")))
        except (ValueError, RecursionError) as e:
            raise unreadable from e
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", "replace")
        found = _from_text(text)
    if not found:
        raise RouteError("%s has no track, route or places in it." % file_name)
    return Route(os.path.splitext(file_name)[0] or file_name, [p for p, _ in found], [t for _, t in found])


# -------------------------------------------------------------------- routes

class Route:
    """A way read from a file. `times`: when each point was recorded, in
    seconds, if every one has a time and they never go backwards."""

    def __init__(self, name, points, times=None):
        self.name, self.points = name, points
        self.distance = sum(distance(a, b) for a, b in zip(points, points[1:]))
        timed = times and None not in times and times[-1] > times[0] and all(a <= b for a, b in zip(times, times[1:]))
        self.times = times if timed else None

    @property
    def single(self):
        """One spot rather than a way: the page moves the map there."""
        return self.distance == 0

    @property
    def speeds(self):
        return ([RECORDED] if self.times else []) + list(PACES)

    def timeline(self, speed):
        if speed == RECORDED and self.times:
            return Timeline(self.points, [t - self.times[0] for t in self.times])
        pace = PACES.get(speed, PACES[WALK])
        return Timeline.paced(self.points, [pace] * (len(self.points) - 1))

    def duration(self, speed):
        """How long it takes at `speed`, without a timeline."""
        if speed == RECORDED and self.times:
            return self.times[-1] - self.times[0]
        return self.distance / PACES.get(speed, PACES[WALK])


class Timeline:
    """When a way's points are reached, in seconds from its start. Each send
    asks where the iPhone should be at the time that has really passed, so
    it doesn't fall behind by what sending takes."""

    def __init__(self, points, offsets):
        self.points, self.offsets = points, offsets
        self.duration = offsets[-1]

    @classmethod
    def paced(cls, points, speeds):
        """`speeds`: m/s from each point to the next."""
        offsets, at = [0.0], 0.0
        for a, b, speed in zip(points, points[1:], speeds):
            at += distance(a, b) / max(speed, 0.1)
            offsets.append(at)
        return cls(points, offsets)

    def _after(self, elapsed):
        """The first point reached after `elapsed`, at least the second."""
        return max(1, min(bisect.bisect_right(self.offsets, elapsed), len(self.offsets) - 1))

    def segment(self, elapsed):
        """From which point to the next the way is on."""
        return self._after(elapsed) - 1

    def at(self, elapsed):
        if elapsed <= 0 or len(self.points) == 1:
            return self.points[0]
        if elapsed >= self.duration:
            return self.points[-1]
        i = self._after(elapsed)
        (a, b), (c, d) = self.points[i - 1], self.points[i]
        span = self.offsets[i] - self.offsets[i - 1]
        part = (elapsed - self.offsets[i - 1]) / span if span > 0 else 1
        return a + (c - a) * part, b + (d - b) * part


def drawn(points, most=1500):
    """The way with no more points than a map needs to show it (Douglas and
    Peucker's way of picking them): those that stray the most from the
    straight line between the ones kept."""
    if len(points) <= most:
        return points
    # Flat enough for a drawing: a degree of longitude is as short as at the way's middle.
    narrow = math.cos(math.radians(sum(p[0] for p in points) / len(points)))
    step = max(1, len(points) // 20000)         # a day recorded every second has 86,400
    kept = points[::step] + ([points[-1]] if (len(points) - 1) % step else [])
    flat = [(p[0], p[1] * narrow) for p in kept]

    def stray(i, first, last):
        (ay, ax), (by, bx), (y, x) = flat[first], flat[last], flat[i]
        dy, dx = by - ay, bx - ax
        long = dy * dy + dx * dx
        t = max(0.0, min(1.0, ((y - ay) * dy + (x - ax) * dx) / long)) if long else 0.0
        return (y - ay - t * dy) ** 2 + (x - ax - t * dx) ** 2

    # How far each point strays when it's the farthest between its neighbours: the farthest `most` stay.
    weight = [0.0] * len(flat)
    weight[0] = weight[-1] = math.inf
    todo = [(0, len(flat) - 1, math.inf)]
    while todo:
        first, last, limit = todo.pop()
        if last - first < 2:
            continue
        far, at = max((stray(i, first, last), i) for i in range(first + 1, last))
        weight[at] = min(far, limit)        # never more than what it hangs on
        todo += [(first, at, weight[at]), (at, last, weight[at])]
    stays = sorted(range(len(kept)), key=weight.__getitem__, reverse=True)[:most]
    return [kept[i] for i in sorted(stays) if weight[i] > 1e-14]        # 1 cm off a straight line isn't seen
