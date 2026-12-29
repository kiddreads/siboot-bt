"""Routes along streets for Tools › Location: SideInstaller's
(RoutePlanner.swift).

They're planned on FOSSGIS's public Valhalla server, which routes over
OpenStreetMap and is free for fair use: about one request a second from each
user, so siboot spaces its own, and says who it is.

A drive takes a `route` request for the way, then a `trace_attributes`
request for each leg, for the speed limit of every road on it: the route
itself only has Valhalla's guesses of the time it takes, which in town are
around half the limit. Walking and cycling go at those guesses, Valhalla's
walking and cycling paces. (The OSRM servers over the same map give no speed
limits.)"""

import collections
import threading
import time

from . import http, maps
from .routes import CYCLE, DRIVE, PACES, WALK, Timeline, distance

SERVER = "https://valhalla1.openstreetmap.de/"
SPACING = 1.1               # s between requests
BUSY = 3                    # s to wait when the server says it's too many
COSTING = {DRIVE: "auto", CYCLE: "bicycle", WALK: "pedestrian"}
CHUNK = 4000                # places in one trace_attributes request: 4,928, Milan to Rome, went through in one
MATCHED = 150000            # m in one request that matches a way to the map; the server takes 200 km
ATTRIBUTES = ["edge.speed_limit", "edge.begin_shape_index", "edge.end_shape_index", "edge.road_class", "edge.use",
              "edge.names", "edge.density", "edge.speed", "node.admin_index", "admin.country_code",
              "matched.edge_index"]

# A limit is (kind, the number on its sign, whether that's in mph): one mapped in OpenStreetMap for the road, or for
# the rest of its street; the usual one for such a road; or none, as on parts of the Autobahn.
POSTED, ESTIMATED, UNLIMITED = "posted", "estimated", "unlimited"
ADVISED = 130               # km/h, advised where there's no limit
# Countries whose signs are in mph.
MILES = frozenset("US PR GU VI AS MP GB IM JE GG LR BS BZ AG DM GD LC KN VC KY TC VG AI MS FK SH".split())

# A part of a route along one road, at one speed (m/s). `limit`: None on foot, by bike, on a ferry, and where
# Valhalla couldn't say.
Stretch = collections.namedtuple("Stretch", "name limit speed")

_turn = threading.Lock()
_next = 0.0                 # the earliest the next request may go out (time.monotonic)


class PlanError(Exception):
    pass


class Refused(PlanError):
    """The server turned a request down."""

    def __init__(self, status, code, message):
        self.status = status
        super().__init__({
            170: NO_ROUTE, 442: NO_ROUTE,
            171: "A stop is too far from any road or path. Move it closer and try again.",
            150: "Too many stops for the route server. Take some out and try again.",
            154: TOO_LONG, 155: TOO_LONG,
        }.get(code) or ("The route server is busy. Try again in a minute." if status == 429 else
                        "The route server couldn't plan this route (%s)." % (message or "HTTP %d" % status)))


NO_ROUTE = ("No route found between these stops. Move them onto roads or paths, or travel another way.")
TOO_LONG = "That route is too long for the route server. Make it shorter, or split it up."


def _ask(what, body, check):
    """The server's answer, `check()` called while this request waits for its
    turn (a Cancel raises there)."""
    global _next
    client = maps.client(30)
    for attempt in (1, 2):
        with _turn:
            turn = max(_next, time.monotonic())
            _next = turn + SPACING
        while True:
            check()
            left = turn - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(left, 0.2))
        try:
            r = client.post(SERVER + what, json=body)
            if r.status == 429 and attempt == 1:
                r.read()
                with _turn:
                    _next = time.monotonic() + BUSY
                continue
            if r.ok:
                answer = r.json()
                break
            try:
                said = r.json()
            except http.HttpError:
                said = None
            said = said if isinstance(said, dict) else {}
            raise Refused(r.status, said.get("error_code"), said.get("error"))
        except http.HttpError as e:
            raise PlanError("siboot couldn't reach the route server (%s)." % e) from e
    if not isinstance(answer, dict):
        raise PlanError("The route server's answer can't be read.")
    return answer


def decode(shape):
    """The places of Valhalla's shapes: Google's encoded polylines, with six
    decimals rather than five."""
    places, values, value, shift = [], [], 0, 0
    latitude = longitude = 0
    for c in shape.encode("ascii", "replace"):
        c -= 63
        value |= (c & 0x1F) << shift
        shift += 5
        if c >= 0x20:
            continue
        values.append(~(value >> 1) if value & 1 else value >> 1)
        value = shift = 0
        if len(values) == 2:
            latitude, longitude = latitude + values[0], longitude + values[1]
            places.append((latitude / 1e6, longitude / 1e6))
            values = []
    return places


# -------------------------------------------------------------------- limits

def signed(kmh, country, kind=POSTED):
    """A limit as signed in `country`: Valhalla gives them all in km/h. In mph
    it's the number on the sign, and a guess goes to the nearest 5."""
    if country not in MILES:
        return kind, int(kmh + 0.5), False
    mph = kmh / 1.609344
    return kind, max(5, int(mph / 5 + 0.5) * 5) if kind == ESTIMATED else int(mph + 0.5), True


def pace(limit):
    """A limit in m/s."""
    kind, value, miles = limit
    return ADVISED / 3.6 if kind == UNLIMITED else value * 0.44704 if miles else value / 3.6


SLOW = {"ramp": (40, 60), "turn_channel": (40, 40), "track": (30, 30)}
SLOW.update(dict.fromkeys(("living_street", "footway", "pedestrian", "path", "sidewalk", "steps", "cycleway",
                           "bridleway", "pedestrian_crossing", "mountain_bike"), (10, 10)))
SLOW.update(dict.fromkeys(("driveway", "alley", "parking_aisle", "drive_through", "culdesac", "service_road",
                           "emergency_access", "rest_area", "service_area"), (20, 20)))
ROADS = {"motorway": (80, 110), "trunk": (50, 90), "primary": (50, 80), "secondary": (50, 70), "tertiary": (50, 60),
         "unclassified": (50, 50), "residential": (30, 30)}


def usual(edge):
    """A cautious guess at a road's limit in km/h: the lower usual ones across
    Europe and North America, in town (a road density of 9 or more) or out of
    it."""
    town, country = SLOW.get(edge.get("use")) or ROADS.get(edge.get("road_class")) or (20, 20)
    return town if (edge.get("density") or 0) >= 9 else country


def limits(edges):
    """The limit to drive each road at; None on a ferry. A road with none
    mapped takes the nearest one mapped on the same street: OpenStreetMap
    often has a street in pieces, a few of them untagged. Failing that, the
    usual one for such a road."""
    mapped = []
    for e in edges:
        limit = e.get("speed_limit")
        if limit == "unlimited":
            mapped.append((UNLIMITED, None, False))
        elif isinstance(limit, (int, float)) and limit > 0:
            mapped.append(signed(limit, e.get("country")))
        else:
            mapped.append(None)
    names = [frozenset(e.get("names") or ()) for e in edges]

    def same_street(at):
        found = []
        for step in (-1, 1):
            other = at + step
            while 0 <= other < len(edges) and names[at] & names[other]:
                if mapped[other]:
                    found.append((abs(other - at), step, mapped[other]))
                    break
                other += step
        return min(found)[2] if found else None

    out = []
    for i, e in enumerate(edges):
        if mapped[i]:
            out.append(mapped[i])
        elif e.get("use") in ("ferry", "rail-ferry"):
            out.append(None)
        else:
            out.append(same_street(i) or signed(usual(e), e.get("country"), ESTIMATED))
    return out


def _pieces(points, first, last, places=None, meters=None):
    """The way from point `first` to `last` in pieces of at most `places`
    points or about `meters`, each from the point the one before ended on."""
    pieces, start, far = [], first, 0.0
    for i in range(first + 1, last + 1):
        far += distance(points[i - 1], points[i]) if meters else 0
        if i == last or (places and i - start + 1 >= places) or (meters and far >= meters):
            pieces.append((start, i))
            start, far = i, 0.0
    return pieces


def _roads(points, check):
    """Valhalla's roads along a drive, in order, with their limits. A part it
    can't follow is left out, for the route's own times to cover."""
    edges = []
    for first, last in _pieces(points, 0, len(points) - 1, places=CHUNK):
        found = _trace(points, first, last, True, check)
        if found is None:
            # It couldn't follow its own route road by road, as when that starts on a private one (London's New
            # Palace Yard). Matching it to the map copes.
            found = []
            for a, b in _pieces(points, first, last, meters=MATCHED):
                found += _trace(points, a, b, False, check) or []
        edges += found
    return edges


def _trace(points, first, last, walk, check):
    """The roads along `points[first:last + 1]`, or None when Valhalla can't
    match them. `walk`: road by road, which says where each begins and ends;
    matching says instead which road each point is on, and a part is taken to
    be on its end point's (the same on 99.7 % of them in Milan)."""
    try:
        answer = _ask("trace_attributes", {
            "shape": [{"lat": a, "lon": b} for a, b in points[first:last + 1]],
            "shape_match": "edge_walk" if walk else "map_snap", "costing": "auto", "units": "kilometers",
            "filters": {"attributes": ATTRIBUTES, "action": "include"}}, check)
    except Refused as e:
        if e.status == 400:
            return None         # "edge_walk algorithm failed to find exact route match"
        raise
    edges = [dict(e) for e in answer.get("edges") or ()]
    if not walk:
        on = [p.get("edge_index") for p in answer.get("matched_points") or ()]
        spans = {}
        for part in range(last - first):
            at = next((on[p] for p in (part + 1, part) if p < len(on) and on[p] is not None), None)
            if at is not None:
                spans[at] = (min(spans.get(at, (part, 0))[0], part), part + 1)
        for i, e in enumerate(edges):
            e["begin_shape_index"], e["end_shape_index"] = spans.get(i, (0, 0))
    countries = [a.get("country_code") for a in answer.get("admins") or ()]
    for e in edges:
        e["begin_shape_index"] += first
        e["end_shape_index"] += first
        admin = (e.get("end_node") or {}).get("admin_index")
        e["country"] = countries[admin] if isinstance(admin, int) and 0 <= admin < len(countries) else None
    return edges


# -------------------------------------------------------------------- routes

class _Leg:
    """Which stretch each part of a leg is on. The first to claim a part keeps
    it, so limits go in before the times that fill the gaps."""

    def __init__(self, parts):
        self.stretches, self.on = [], [None] * parts

    def claim(self, stretch, first, end):
        free = [i for i in range(max(0, first), min(end, len(self.on))) if self.on[i] is None]
        if not free:
            return
        if not self.stretches or self.stretches[-1] != stretch:
            self.stretches.append(stretch)
        for i in free:
            self.on[i] = len(self.stretches) - 1

    def whole(self, otherwise):
        """(stretches, each part's): a part nobody claimed is on the one
        before it, or after it at the start."""
        last = next((i for i in self.on if i is not None), None)
        if last is None:
            return [otherwise], [0] * len(self.on)
        filled = []
        for i in self.on:
            last = last if i is None else i
            filled.append(last)
        return self.stretches, filled


class Planned:
    """A route, and how fast to go along each part of it. `start`: where the
    iPhone was when it was planned from there; None from the first stop."""

    def __init__(self, mode, points, stretches, on):
        self.mode, self.points, self.stretches, self.on = mode, points, stretches, on
        self.start = None
        parts = [distance(a, b) for a, b in zip(points, points[1:])]
        limited = sum(m for m, i in zip(parts, on) if stretches[i].limit)
        mapped = sum(m for m, i in zip(parts, on) if stretches[i].limit and stretches[i].limit[0] != ESTIMATED)
        self.distance = sum(parts)
        self.mapped = mapped / limited if limited else None     # how much of a drive goes by a mapped limit
        self.timeline = Timeline.paced(points, [stretches[i].speed for i in on])

    def road(self, elapsed):
        """The stretch the route is on."""
        return self.stretches[self.on[min(self.timeline.segment(elapsed), len(self.on) - 1)]]


def plan(stops, mode, check=lambda: None):
    """A route from the first of `stops`, (latitude, longitude) each, through
    the others in turn."""
    try:
        return _plan(stops, mode, check)
    except (KeyError, TypeError, AttributeError, IndexError) as e:
        raise PlanError("The route server's answer can't be read (%s)." % type(e).__name__) from e


def _plan(stops, mode, check):
    answer = _ask("route", {"locations": [{"lat": round(a, 6), "lon": round(b, 6)} for a, b in stops],
                            "costing": COSTING[mode], "directions_type": "maneuvers", "units": "kilometers"}, check)
    points, stretches, on = [], [], []
    for leg in answer["trip"]["legs"]:
        shape = decode(leg["shape"])
        if len(shape) < 2:
            continue
        parts = _Leg(len(shape) - 1)
        if mode == DRIVE:
            edges = _roads(shape, check)
            for e, limit in zip(edges, limits(edges)):
                name = next(iter(e.get("names") or ()), None)
                if limit:
                    stretch = Stretch(name, limit, pace(limit))
                elif (e.get("speed") or 0) > 0:
                    stretch = Stretch(name, None, e["speed"] / 3.6)         # a ferry, at its own speed
                else:
                    continue
                parts.claim(stretch, e["begin_shape_index"], e["end_shape_index"])
        # On foot and by bike, and where a drive got no limits: Valhalla's own pace for each maneuver.
        for m in leg.get("maneuvers") or ():
            if m["time"] > 0 and m["length"] > 0:
                parts.claim(Stretch(next(iter(m.get("street_names") or ()), None), None,
                                    m["length"] * 1000 / m["time"]), m["begin_shape_index"], m["end_shape_index"])
        found, each = parts.whole(Stretch(None, None, PACES[mode]))
        points += shape[1:] if points else shape       # each leg starts where the one before ended
        on += [i + len(stretches) for i in each]
        stretches += found
    if len(points) < 2:
        raise PlanError(NO_ROUTE)
    return Planned(mode, points, stretches, on)
