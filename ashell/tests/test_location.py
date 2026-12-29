"""Tools › Location: the messages it sends the iPhone's developer service, the
routes it reads from files and plans along streets, the map's pictures, and
the thread that holds a place or moves along a route.

    python3 -I tests/test_location.py"""

import http.client
import http.server
import json
import os
import plistlib
import struct
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import rmtree  # noqa: E402
from siboot import app as app_mod, awake, location, maps, planner, routes, state, web  # noqa: E402
from siboot.device import dvt, tcp  # noqa: E402
from test_tools import Case  # noqa: E402

PARIS, LOUVRE, SYDNEY = (48.8584, 2.2945), (48.8606, 2.3376), (-33.8568, 151.2153)
PNG = b"\x89PNG\r\n\x1a\nmap"


# ------------------------------------------------------------ the iPhone's side

class Phone:
    """The iPhone's developer service, as a connection to it. `mode`: "ok",
    "silent" (it answers nothing), "refuse" (with an NSError) or "gone"."""

    def __init__(self):
        self.mode, self.lock = "ok", threading.Lock()
        self.out, self.got, self.opened, self.closed = bytearray(), [], 0, False
        self.acks = []
        # What it has can come in pieces, the first a head alone.
        said = self.payload(2, dvt.archive("_notifyOfPublishedCapabilities:"), self.values(dvt.archive("none")))
        self.out += self.head(1, 0, 0, 0, len(said), 0, 3) + self.head(1, 0, 0, 0, 20, 1, 3) + said[:20]
        self.out += self.head(1, 0, 0, 0, len(said) - 20, 2, 3) + said[20:]

    @staticmethod
    def head(number, index, channel, wants, length, fragment=0, count=1):
        return struct.pack("<IIHHIIIiI", 0x1F3D5B79, 32, fragment, count, length, number, index, channel, wants)

    @staticmethod
    def payload(kind, what=b"", arguments=b""):
        return struct.pack("<BBBBIII", kind, 0, 0, 0, len(arguments), len(arguments) + len(what), 0) + arguments + what

    @staticmethod
    def values(*args):
        out = b"".join(struct.pack("<III", 10, 2, len(a)) + a if isinstance(a, bytes) else
                       struct.pack("<III", 10, 3, a) for a in args)
        return struct.pack("<4I", 496, 0, len(out), 0) + out

    @staticmethod
    def arguments(data):
        """A call's arguments, read by themselves: null keys, each before a
        number or an archived object."""
        if not data:
            return []
        _, _, size, _ = struct.unpack_from("<4I", data)
        assert size == len(data) - 16
        at, found = 16, []
        while at < len(data):
            key, kind, n = struct.unpack_from("<III", data, at)
            assert key == 10 and kind in (2, 3)
            at += 12
            if kind == 3:
                found.append(n)
            else:
                whole = plistlib.loads(data[at:at + n])
                assert whole["$archiver"] == "NSKeyedArchiver" and whole["$version"] == 100000
                found.append(whole["$objects"][whole["$top"]["root"].data])
                at += n
        return found

    # -------------------------------------------------- a connection, as Hub uses it

    def write_all(self, data, timeout=0):
        with self.lock:
            if self.mode == "gone" or self.closed:
                raise tcp.TcpError("the device closed the connection")
            magic, head, fragment, count, length, number, index, channel, wants = struct.unpack_from("<IIHHIIIiI", data)
            assert (magic, head, fragment, count, length) == (0x1F3D5B79, 32, 0, 1, len(data) - 32)
            kind, _, _, _, arguments, total, _ = struct.unpack_from("<BBBBIII", data, 32)
            assert total == length - 16
            if index:
                self.acks.append((number, index, channel, kind))
                return
            assert (kind, wants) == (2, 1)
            selector = plistlib.loads(data[48 + arguments:])["$objects"][1]
            values = self.arguments(data[48:48 + arguments])
            self.got.append((channel, selector, values))
            if self.mode == "silent":
                return
            # It asks for a channel of its own meanwhile, and waits for the answer.
            ask = self.payload(2, dvt.archive("_requestChannelWithCode:identifier:"),
                               self.values(number, dvt.archive("com.apple.example")))
            self.out += self.head(900 + number, 0, 0, 1, len(ask)) + ask
            answer = self.payload(0)
            if self.mode == "refuse":
                answer = self.payload(4, plistlib.dumps({
                    "$version": 100000, "$archiver": "NSKeyedArchiver", "$top": {"root": plistlib.UID(1)}, "$objects": [
                        "$null", {"$class": plistlib.UID(6), "NSCode": 3, "NSDomain": plistlib.UID(5),
                                  "NSUserInfo": plistlib.UID(2)},
                        {"NS.keys": [plistlib.UID(3)], "NS.objects": [plistlib.UID(4)]}, "NSLocalizedDescription",
                        "not permitted", "DTX", {"$classname": "NSError"}]}, fmt=plistlib.FMT_BINARY))
            self.out += self.head(number, 1, channel, 0, len(answer)) + answer

    def read_exact(self, n, timeout=0):
        with self.lock:
            if self.mode == "gone" or self.closed:
                raise tcp.TcpError("the device closed the connection")
            if len(self.out) < n:
                raise TimeoutError("the device did not answer in time")
            data = bytes(self.out[:n])
            del self.out[:n]
            return data

    def close(self):
        self.closed = True

    # --------------------------------------------------------------- as a session

    def connect(self, names):
        assert names == ("com.apple.instruments.dtservicehub",)
        self.opened += 1
        self.closed = False
        return self

    @property
    def places(self):
        """Where it was told it is, None once it was given back its own."""
        return [tuple(v) if s.startswith("simulate") else None for _, s, v in list(self.got)
                if s != "_requestChannelWithCode:identifier:"]


class Messages(unittest.TestCase):
    def test_a_place_is_set_and_given_back(self):
        phone = Phone()
        sim = dvt.LocationSimulation.open(phone)
        sim.set(*PARIS)
        sim.set(-33, 151)
        sim.clear()
        self.assertEqual(phone.got, [
            (0, "_requestChannelWithCode:identifier:",
             [1, "com.apple.instruments.server.services.LocationSimulation"]),
            (1, "simulateLocationWithLatitude:longitude:", [48.8584, 2.2945]),
            (1, "simulateLocationWithLatitude:longitude:", [-33.0, 151.0]),
            (1, "stopLocationSimulation", [])])
        self.assertIsInstance(phone.got[2][2][0], float)
        # What it asked in between was acknowledged, each once, in its own conversation.
        self.assertEqual(phone.acks, [(900 + n, 1, 0, 0) for n in range(1, 5)])

    def test_a_refusal_is_said(self):
        phone = Phone()
        sim = dvt.LocationSimulation.open(phone)
        phone.mode = "refuse"
        with self.assertRaisesRegex(dvt.DvtError, "not permitted"):
            sim.set(*PARIS)
        phone.mode = "ok"
        sim.set(*PARIS)

    def test_an_answer_that_comes_late_doesnt_mix_up_the_next(self):
        phone = Phone()
        sim = dvt.LocationSimulation.open(phone)
        phone.mode = "silent"
        with self.assertRaises(TimeoutError):
            sim.set(*PARIS)
        # Its answer, but for the last bytes: the next call reads those first.
        late = phone.head(sim.hub.calls, 1, 1, 0, 16) + phone.payload(0)
        phone.out += late[:40]
        with self.assertRaises(TimeoutError):
            sim.set(*PARIS)
        phone.out += late[40:]
        phone.mode = "ok"
        sim.set(*LOUVRE)
        self.assertEqual(phone.places, [PARIS, PARIS, LOUVRE])
        self.assertEqual(phone.out, b"")

    def test_what_isnt_a_message_ends_it(self):
        phone = Phone()
        phone.out[:0] = b"HTTP/1.1 400 Bad Request\r\n\r\n    "
        with self.assertRaisesRegex(dvt.DvtError, "can't read"):
            dvt.LocationSimulation.open(phone)
        self.assertTrue(phone.closed)


# ------------------------------------------------------------ files

def read(text, name="route"):
    return routes.read(text.encode() if isinstance(text, str) else text, name)


class Files(unittest.TestCase):
    """SideInstaller's RouteFileTests, and what siboot adds."""

    def test_gpx(self):
        r = read("""<?xml version="1.0"?>
            <gpx version="1.1"><metadata><time>2026-01-01T00:00:00Z</time></metadata><wpt lat="1" lon="1"/>
              <trk><trkseg>
                <trkpt lat="48.85" lon="2.35"><time>2026-11-01T10:00:00Z</time></trkpt>
                <trkpt lat="98.85" lon="2.35"><time>2026-11-01T10:00:10Z</time></trkpt>
                <trkpt lat="48.86" lon="2.36"><time>2026-11-01T12:00:30.5+02:00</time></trkpt>
              </trkseg></trk>
            </gpx>""", "Morning run.gpx")
        self.assertEqual((r.name, r.points), ("Morning run", [(48.85, 2.35), (48.86, 2.36)]))
        self.assertEqual((r.times[1] - r.times[0], r.speeds), (30.5, ["recorded", "walk", "cycle", "drive"]))
        self.assertEqual((r.duration("recorded"), r.timeline("recorded").offsets), (30.5, [0, 30.5]))
        # Times that go backwards, or that one point lacks, aren't followed.
        for second in ("<time>2026-11-01T09:00:00Z</time>", "", "<time>soon</time>"):
            r = read('<gpx><rte><rtept lat="1" lon="1"><time>2026-11-01T10:00:00Z</time></rtept>'
                     '<rtept lat="2" lon="2">%s</rtept></rte></gpx>' % second)
            self.assertEqual((r.points, r.speeds), ([(1, 1), (2, 2)], ["walk", "cycle", "drive"]))

    def test_kml(self):
        r = read("""<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
              <Placemark><Point><coordinates>9.0,45.0,0</coordinates></Point></Placemark>
              <Placemark><LineString><coordinates>
                2.35,48.85,0 2.36,48.86,0
                2.37,48.87 nonsense
              </coordinates></LineString></Placemark>
            </Document></kml>""")
        self.assertEqual(r.points, [(48.85, 2.35), (48.86, 2.36), (48.87, 2.37)])
        r = read("<kml><Placemark><Point><coordinates>9.19,45.46,0</coordinates></Point></Placemark></kml>")
        self.assertEqual((r.points, r.single), ([(45.46, 9.19)], True))
        r = read("""<kml xmlns:gx="http://www.google.com/kml/ext/2.2"><Placemark><gx:Track>
              <when>2026-11-01T10:00:00Z</when><when>2026-11-01T10:01:00Z</when>
              <gx:coord>2.35 48.85 0</gx:coord><gx:coord>2.36 48.86 0</gx:coord>
            </gx:Track></Placemark></kml>""")
        self.assertEqual((r.points, r.duration("recorded")), ([(48.85, 2.35), (48.86, 2.36)], 60))

    def test_json(self):
        r = read("""{"type": "FeatureCollection", "features": [
              {"type": "Feature", "geometry": {"type": "Point", "coordinates": [9.0, 45.0]}},
              {"type": "Feature", "geometry": {"type": "LineString",
                "coordinates": [[2.35, 48.85], [2.36, 48.86, 30]]}}
            ]}""")
        self.assertEqual(r.points, [(48.85, 2.35), (48.86, 2.36)])
        self.assertEqual(read('{"type": "Point", "coordinates": [139.69, 35.68]}').points, [(35.68, 139.69)])
        r = read('{"type": "MultiPolygon", "coordinates": [[[[1, 2], [3, 4]], [[9, 9], [8, 8]]], [[[5, 6]]]]}')
        self.assertEqual(r.points, [(2, 1), (4, 3), (6, 5)])
        r = read('[{"Lat": 48.85, "lng": "2.35"}, {"latitude": 48.86, "longitude": 2.36}, {"lat": true, "lon": 1}]')
        self.assertEqual(r.points, [(48.85, 2.35), (48.86, 2.36)])
        self.assertEqual(read("[[48.85, 2.35], [139.69, 35.68]]").points, [(48.85, 2.35), (35.68, 139.69)])
        self.assertEqual(read('{"data": {"way": [[1, 2], [3, 4]]}}').points, [(1, 2), (3, 4)])

    def test_text(self):
        r = read("name,lon,lat\nTour Eiffel,2.2945,48.8584\nLouvre;2.3376;48.8606\n")
        self.assertEqual(r.points, [PARIS, LOUVRE])
        r = read("48.8584, 2.2945\n\n-33.8568 151.2153\nnot a coordinate\n")
        self.assertEqual(r.points, [PARIS, SYDNEY])
        # An empty column, and a spreadsheet's decimal commas.
        self.assertEqual(read("lat,name,lon\n48.8584,,2.2945\n48.8606,,2.3376").points, [PARIS, LOUVRE])
        self.assertEqual(read("lat;lon\n48,8584;2,2945\n48,8606;2,3376").points, [PARIS, LOUVRE])

    def test_other_encodings(self):
        text = "caffè,48.8584,2.2945\nmusée,48.8606,2.3376\n"
        for encoding in ("utf-8-sig", "utf-16", "cp1252"):
            self.assertEqual(read(text.encode(encoding)).points, [PARIS, LOUVRE], encoding)
        gpx = '<gpx><rte><rtept lat="1" lon="2"/><rtept lat="3" lon="4"/></rte></gpx>'
        for encoding, says in (("utf-8-sig", ""), ("utf-16", '<?xml version="1.0" encoding="UTF-16"?>'),
                               ("latin-1", '<?xml version="1.0" encoding="ISO-8859-1"?>')):
            self.assertEqual(read((says + gpx).encode(encoding)).points, [(1, 2), (3, 4)], encoding)

    def test_whats_refused(self):
        for text in ("<kml><Placemark>", '{"type": ', "[" * 100000):
            with self.assertRaisesRegex(routes.RouteError, "couldn't read bad.kml as a route", msg=text[:20]):
                read(text, "bad.kml")
        for text in ("no numbers here", "<gpx/>", "{}", "", "[[1000, 2000]]"):
            with self.assertRaisesRegex(routes.RouteError, "has no track", msg=text):
                read(text)
        # One that nests entities to fill the memory.
        bomb = '<!DOCTYPE gpx [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;">]><gpx>&b;</gpx>'
        with self.assertRaisesRegex(routes.RouteError, "couldn't read"):
            read(bomb)

    def test_typed_coordinates(self):
        for text, place in (("48.8584, 2.2945", PARIS), (" (48.8584,2.2945) ", PARIS), ("-33.8568 151.2153", SYDNEY),
                            ("48.85840° N, 2.29450° E", PARIS), ("33.8568° S, 151.2153° E", SYDNEY), ("0,0", (0, 0)),
                            ("Via Roma 1, 20", None), ("91, 2", None), ("48.8584", None), ("", None),
                            ("10 20 30", None)):
            self.assertEqual(routes.coordinate(text), place, text)


class Ways(unittest.TestCase):
    def test_distances(self):
        self.assertAlmostEqual(routes.distance((0, 0), (0, 1)), 111195, delta=1)
        self.assertAlmostEqual(routes.distance(PARIS, SYDNEY), 16960e3, delta=40e3)
        self.assertEqual(routes.distance(PARIS, PARIS), 0)

    def test_where_a_route_is(self):
        t = routes.Timeline.paced([(0, 0), (0, 0.001), (0, 0.001), (0, 0.003)], [routes.distance((0, 0), (0, 0.001)) / 10,
                                                                               5, routes.distance((0, 0), (0, 0.002)) / 20])
        self.assertEqual([round(o, 6) for o in t.offsets], [0, 10, 10, 30])
        for elapsed, east, segment in ((-1, 0, 0), (0, 0, 0), (5, 0.0005, 0), (10, 0.001, 2), (20, 0.002, 2),
                                       (30, 0.003, 2), (99, 0.003, 2)):
            self.assertAlmostEqual(t.at(elapsed)[1], east, places=9, msg=str(elapsed))
            self.assertEqual(t.segment(elapsed), segment, elapsed)
        still = routes.Timeline([(1, 1), (1, 1)], [0, 0])
        self.assertEqual((still.at(0), still.at(5), still.duration), ((1, 1), (1, 1), 0))

    def test_a_long_way_is_drawn_with_few_points(self):
        # A zigzag of 9 corners, recorded every few meters.
        corners = [(i * 0.01, (i % 2) * 0.01) for i in range(9)]
        points = [(a + (c - a) * k / 500, b + (d - b) * k / 500)
                  for (a, b), (c, d) in zip(corners, corners[1:]) for k in range(500)] + [corners[-1]]
        few = routes.drawn(points, 100)
        self.assertLessEqual(len(few), 100)
        for c in corners:
            self.assertTrue(any(routes.distance(c, p) < 1 for p in few), c)
        self.assertEqual((few[0], few[-1], routes.drawn(points[:80], 100)), (points[0], points[-1], points[:80]))
        started = time.monotonic()
        wild = [(45 + (i * 7919 % 1000) / 1e4, 9 + (i * 104729 % 1000) / 1e4) for i in range(86400)]
        self.assertEqual(len(routes.drawn(wild)), 1500)
        self.assertLess(time.monotonic() - started, 5)


# ------------------------------------------------------------ stand-in servers

class Web:
    """A web server that answers what `answer(path, headers, body)` says:
    (status, headers, body)."""

    def __init__(self, answer):
        outer, self.asked = self, []

        class Handler(http.server.BaseHTTPRequestHandler):
            def handle_one(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.asked.append((self.path, dict(self.headers), body))
                status, headers, body = answer(self.path, self.headers, body)
                body = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
                self.send_response(status)
                for k, v in dict(headers, **{"Content-Length": len(body)}).items():
                    self.send_header(k, str(v))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = handle_one
            log_message = lambda *a: None

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d/" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def encoded(points):
    """Valhalla's shape of `points`."""
    out, before = "", (0, 0)
    for p in points:
        now = tuple(round(v * 1e6) for v in p)
        for d in (now[0] - before[0], now[1] - before[1]):
            v = ~(d << 1) if d < 0 else d << 1
            while v >= 0x20:
                out += chr((0x20 | (v & 0x1F)) + 63)
                v >>= 5
            out += chr(v + 63)
        before = now
    return out


STREET = [(45.0, 9.0 + i / 1000) for i in range(7)]


class Valhalla(unittest.TestCase):
    """Routes, planned on a stand-in for the server."""

    def setUp(self):
        self.edges, self.refuse, self.legs = [], {}, [STREET]
        self.web = Web(self.answer)
        self.addCleanup(self.web.close)
        for name, value in (("SERVER", self.web.url), ("SPACING", 0), ("BUSY", 0.05)):
            p = mock.patch.object(planner, name, value)
            p.start()
            self.addCleanup(p.stop)

    def answer(self, path, headers, body):
        asked = json.loads(body)
        key = asked.get("shape_match") or path
        if self.refuse.get(key):
            status, code, message = self.refuse[key].pop(0)
            return status, {}, {"error_code": code, "error": message}
        if path == "/route":
            return 200, {}, {"trip": {"legs": [shape and {"shape": encoded(shape), "maneuvers": [
                {"time": 100, "length": 0.2, "begin_shape_index": 0, "end_shape_index": len(shape) - 1,
                 "street_names": ["Via Roma"]}]} for shape in self.legs]}}
        return 200, {}, {"edges": self.edges, "admins": [{"country_code": "IT"}, {"country_code": "US"}],
                         "matched_points": [{"edge_index": i} for i in (0, 0, None, 1, 1, 2, 2)]}

    def test_a_drive_keeps_to_each_roads_limit(self):
        def edge(first, end, limit=None, admin=0, **more):
            return dict({"begin_shape_index": first, "end_shape_index": end, "end_node": {"admin_index": admin},
                         "names": ["Via %d" % first]}, **dict(more, **({"speed_limit": limit} if limit else {})))
        self.edges = [edge(0, 1, 50), edge(1, 2, 40, admin=1), edge(2, 3, "unlimited"),
                      edge(3, 4, road_class="primary", density=10), edge(4, 5, use="ferry", speed=18)]
        p = planner.plan([STREET[0], STREET[-1]], "drive")
        self.assertEqual([(s.name, s.limit, round(s.speed, 2)) for s in p.stretches], [
            ("Via 0", ("posted", 50, False), 13.89), ("Via 1", ("posted", 25, True), 11.18),
            ("Via 2", ("unlimited", None, False), 36.11), ("Via 3", ("estimated", 50, False), 13.89),
            ("Via 4", None, 5.0), ("Via Roma", None, 2.0)])
        self.assertEqual((p.on, len(p.points)), ([0, 1, 2, 3, 4, 5], 7))
        self.assertAlmostEqual(p.mapped, 0.75, places=3)
        self.assertEqual((p.road(0).name, p.road(1e9).name), ("Via 0", "Via Roma"))
        self.assertAlmostEqual(p.distance, 6 * routes.distance(STREET[0], STREET[1]), delta=0.1)
        # What it asked for, and as whom.
        (path, headers, body), (_, _, trace) = self.web.asked
        self.assertEqual((path, headers["User-Agent"].split("/")[0]), ("/route", "siboot"))
        self.assertEqual(json.loads(body), {"locations": [{"lat": 45.0, "lon": 9.0}, {"lat": 45.0, "lon": 9.006}],
                                            "costing": "auto", "directions_type": "maneuvers", "units": "kilometers"})
        self.assertEqual((json.loads(trace)["shape_match"], len(json.loads(trace)["shape"])), ("edge_walk", 7))

    def test_a_road_with_no_limit_takes_its_streets(self):
        roads = [{"names": ["A"], "speed_limit": 30}, {"names": ["A", "B"]}, {"names": ["B"]},
                 {"names": ["B"], "speed_limit": 70}, {"names": ["C"], "use": "service_road"},
                 {"road_class": "motorway", "country": "GB"}, {"use": "ferry"}, {}]
        self.assertEqual(planner.limits(roads), [
            ("posted", 30, False), ("posted", 30, False), ("posted", 70, False), ("posted", 70, False),
            ("estimated", 20, False), ("estimated", 70, True), None, ("estimated", 20, False)])

    def test_a_route_it_cant_follow_is_matched_to_the_map(self):
        self.edges = [{"names": [n], "speed_limit": 30 + 20 * i} for i, n in enumerate("ABC")]
        self.refuse = {"edge_walk": [(400, 443, "edge_walk algorithm failed")]}
        p = planner.plan([STREET[0], STREET[-1]], "drive")
        self.assertEqual([p.stretches[i].name for i in p.on], ["A", "A", "B", "B", "C", "C"])
        # Not matched either: the route's own pace.
        self.refuse = {"edge_walk": [(400, 443, "no")], "map_snap": [(400, 444, "no")]}
        p = planner.plan([STREET[0], STREET[-1]], "drive")
        self.assertEqual(([s.speed for s in p.stretches], p.mapped), ([2.0], None))

    def test_walking_through_stops(self):
        self.legs = [STREET[:4], STREET[3:]]
        p = planner.plan([STREET[0], STREET[3], STREET[-1]], "walk")
        self.assertEqual((p.points, len(self.web.asked), len(p.on)), (STREET, 1, 6))
        self.assertEqual({s.speed for s in p.stretches}, {2.0})

    def test_what_it_says_when_there_is_none(self):
        for (status, code, message), said in (((400, 442, "No path"), "No route found"), ((400, 171, "x"), "too far from"),
                                              ((400, 150, "x"), "Too many stops"), ((400, 154, "x"), "too long"),
                                              ((500, 0, "broken"), r"couldn't plan this route \(broken\)")):
            self.refuse = {"/route": [(status, code, message)]}
            with self.assertRaisesRegex(planner.PlanError, said):
                planner.plan([STREET[0], STREET[-1]], "walk")
        # Too many requests: once more, then it's said.
        self.refuse = {"/route": [(429, 0, "")]}
        planner.plan([STREET[0], STREET[-1]], "walk")
        self.refuse = {"/route": [(429, 0, "")] * 2}
        with self.assertRaisesRegex(planner.PlanError, "busy"):
            planner.plan([STREET[0], STREET[-1]], "walk")
        self.legs = []
        with self.assertRaisesRegex(planner.PlanError, "No route found"):
            planner.plan([STREET[0], STREET[-1]], "walk")
        self.legs = [None]
        with self.assertRaisesRegex(planner.PlanError, "can't be read"):
            planner.plan([STREET[0], STREET[-1]], "walk")

    def test_requests_take_turns_and_a_cancel_ends_the_wait(self):
        with mock.patch.object(planner, "SPACING", 0.2):
            planner.plan([STREET[0], STREET[-1]], "walk")
            started = time.monotonic()
            planner.plan([STREET[0], STREET[-1]], "walk")
            self.assertGreater(time.monotonic() - started, 0.15)

            def cancelled():
                raise app_mod.Cancelled("Cancelled.")

            asked = len(self.web.asked)
            with self.assertRaises(app_mod.Cancelled):
                planner.plan([STREET[0], STREET[-1]], "walk", cancelled)
            self.assertEqual(len(self.web.asked), asked)


class Pictures(unittest.TestCase):
    """The map's pictures, and places by name."""

    def setUp(self):
        rmtree(state.home())
        os.makedirs(state.home())
        self.status, self.headers = 200, {"Cache-Control": "public, max-age=604800", "Age": "4800", "ETag": '"t1"'}
        self.features = []
        self.web = Web(self.answer)
        self.addCleanup(self.web.close)
        for name, value in (("TILES", self.web.url + "%d/%d/%d.png"), ("PLACES", self.web.url), ("_client", None),
                            ("_unreachable", 0.0), ("_written", 0)):
            p = mock.patch.object(maps, name, value)
            p.start()
            self.addCleanup(p.stop)

    def answer(self, path, headers, body):
        if path.endswith(".png"):
            if self.status == 200 and headers.get("If-None-Match") == self.headers.get("ETag"):
                return 304, self.headers, b""
            return self.status, self.headers, PNG + path.encode()
        return self.status, {}, {"features": self.features}

    def age(self, seconds):
        """The kept pictures, `seconds` later."""
        for name in os.listdir(state.path("map")):
            p = os.path.join(state.path("map"), name)
            until, tag, picture = maps._read(p)
            maps._keep(p, until - seconds, tag, picture)

    def test_a_picture_is_asked_for_once(self):
        picture, good = maps.tile(3, 4, 5)
        self.assertEqual((picture, good), (PNG + b"/3/4/5.png", 600000))
        self.assertEqual(maps.tile(3, 4, 5)[0], picture)
        self.assertEqual(len(self.web.asked), 1)
        self.assertRegex(self.web.asked[0][1]["User-Agent"], r"^siboot/\S+ \(\+https://github\.com/")
        # Once it's old, only whether it changed.
        self.age(600001)
        self.assertEqual(maps.tile(3, 4, 5), (picture, 600000))
        self.assertEqual(self.web.asked[1][1]["If-None-Match"], '"t1"')
        maps.tile(3, 4, 5)
        self.assertEqual(len(self.web.asked), 2)

    def test_several_at_once_make_one_request(self):
        with mock.patch.object(maps, "tile", maps.tile):
            threads = [threading.Thread(target=maps.tile, args=(1, 0, 0)) for _ in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(len(self.web.asked), 1)

    def test_an_old_one_is_better_than_none(self):
        picture, _ = maps.tile(1, 1, 1)
        self.age(10 ** 6)
        self.status = 503
        self.assertEqual(maps.tile(1, 1, 1), (picture, 60))
        with self.assertRaisesRegex(maps.MapError, "HTTP 503"):
            maps.tile(1, 0, 1)
        self.web.close()
        self.assertEqual(maps.tile(1, 1, 1), (picture, 60))
        with self.assertRaises(maps.MapError):
            maps.tile(1, 0, 0)
        # Not asked again at once for each one the page shows.
        started = time.monotonic()
        for x in range(8):
            with self.assertRaisesRegex(maps.MapError, "couldn't be reached"):
                maps.tile(5, x, 1)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_there_are_no_others(self):
        for key in ((20, 0, 0), (1, 2, 0), (0, 0, 1), (2, -1, 0)):
            with self.assertRaises(maps.MapError):
                maps.tile(*key)
        self.assertEqual(self.web.asked, [])

    def test_the_oldest_go_when_there_are_many(self):
        with mock.patch.object(maps, "KEPT", 700):
            for x in range(12):
                maps.tile(4, x, 0)
                p = os.path.join(state.path("map"), "4-%d-0" % x)
                os.utime(p, (x, x))
            with mock.patch.object(maps, "_written", 100):
                maps.tile(4, 12, 0)
        left = sorted(int(n.split("-")[1]) for n in os.listdir(state.path("map")))
        self.assertTrue(0 < len(left) < 12, left)
        self.assertEqual(left, list(range(13 - len(left), 13)))

    def test_places(self):
        def place(name, at, **p):
            return {"geometry": {"coordinates": at}, "properties": dict(p, name=name)}
        self.features = [place("Duomo", [9.19, 45.46], street="Piazza del Duomo", city="Milan", state="Lombardy",
                               country="Italy"),
                         place(None, [1, 2], street="Via Roma", housenumber="1", city="Turin", country="Italy"),
                         place(None, [1.1, 2], street="Via Roma", housenumber="1", city="Turin", country="Italy"),
                         place("Berlin", [13, 52], city="Berlin", state="Berlin", country="Germany"), {"geometry": None}]
        self.assertEqual(maps.search("duomo & co"), [
            {"at": [45.46, 9.19], "name": "Duomo", "where": "Piazza del Duomo, Milan, Lombardy, Italy"},
            {"at": [2, 1], "name": "Via Roma 1", "where": "Turin, Italy"},
            {"at": [52, 13], "name": "Berlin", "where": "Germany"}])
        self.assertTrue(self.web.asked[0][0].startswith("/api/?q=duomo+%26+co&"))
        self.assertEqual(maps.name_of(45.46, 9.19), "Duomo")
        self.assertIn("/reverse?lat=45.460000&lon=9.190000", self.web.asked[1][0])
        self.features = []
        self.assertEqual((maps.search("x"), maps.name_of(1, 1)), ([], ""))
        self.status = 429
        with self.assertRaisesRegex(maps.MapError, "busy"):
            maps.search("x")


# ------------------------------------------------------------ the page's side

class Held(Case):
    """A place held on a stand-in iPhone, with the clock run fast."""

    def setUp(self):
        self.phones, self.cut, self.awake, self.ready = [], [], [], None
        self.patch(location, "TICK", 0.01)
        self.patch(location, "RESEND", 0.05)
        self.patch(location, "log", lambda text: self.lines.append(text))
        self.patch(awake, "hold", self.hold)
        self.patch(app_mod.App, "developer_device", lambda a, what: self.dial(what))
        self.patch(maps, "name_of", lambda *at: "Looked up")
        super().setUp()
        self.addCleanup(lambda: self.siboot.location.shut())

    def hold(self):
        self.awake.append("on")
        return lambda: self.awake.append("off")

    def dial(self, what):
        if self.ready:
            raise self.ready
        self.assertEqual(what, "Location spoofing")
        phone = Phone()
        self.phones.append(phone)
        self.siboot.session = phone
        return phone

    def loc(self, do, **r):
        return self.act("location", do=do, **r)

    @property
    def shown(self):
        return self.siboot.snapshot()["location"]

    @property
    def phone(self):
        return self.phones[-1]

    def set(self, at=PARIS, **r):
        self.assertEqual(self.loc("set", at=list(at), **r), {"ok": True})
        t = self.ended()
        self.assertEqual(t["error"], "")
        return t["result"]


class Places(Held):
    def test_a_place_is_held_until_its_reset(self):
        self.assertIsNone(self.shown["at"])
        self.assertEqual(self.set(), "Location set to 48.85840, 2.29450.")
        self.assertEqual((self.shown["at"], self.awake), (list(PARIS), ["on"]))
        # The task's tunnel is the location's now: another task would open its own.
        self.assertIsNone(self.siboot.session)
        self.until(lambda: len(self.phone.places) > 3, "it being sent again")
        self.assertEqual(set(self.phone.places), {PARIS})
        # Moved at once, with no task, and called what the saved place is.
        self.assertEqual(self.loc("set", at=list(SYDNEY), name="Opera"),
                         {"ok": True, "message": "Location set to Opera."})
        self.assertEqual((self.phone.places[-1], self.shown["at"], len(self.phones)), (SYDNEY, list(SYDNEY), 1))
        self.assertEqual(self.loc("reset")["message"], "Location reset. This iPhone is using its own again.")
        self.assertEqual((self.phone.places[-1], self.phone.closed, self.shown["at"], self.awake),
                         (None, True, None, ["on", "off"]))
        told = len(self.phone.got)
        time.sleep(0.1)
        self.assertEqual(len(self.phone.got), told)
        self.assertEqual(self.loc("reset")["ok"], True)     # nothing to reset
        self.set(LOUVRE)
        self.assertEqual((len(self.phones), self.awake), (2, ["on", "off", "on"]))

    def test_what_isnt_a_place_is_refused(self):
        for at in (None, [91, 0], [0, 181], [1], ["1", "2"], [True, 1], [float("nan"), 0]):
            self.loc("set", at=at)
            self.assertEqual(self.ended()["error"], "That isn't a valid coordinate.", at)
        self.assertEqual(self.phones, [])

    def test_a_connection_that_closed_is_opened_again_when_its_needed(self):
        self.set()
        self.patch(location, "RESEND", 60)      # nobody noticed yet
        time.sleep(0.05)
        self.phone.mode = "gone"
        self.assertEqual(self.set(LOUVRE), "Location set to 48.86060, 2.33760.")
        self.assertEqual((len(self.phones), self.phones[0].closed, self.phone.places[0]), (2, True, LOUVRE))
        self.assertEqual(self.awake, ["on", "off", "on"])

    def test_a_connection_that_closes_meanwhile_is_said(self):
        self.set()
        self.phone.mode = "gone"
        self.until(lambda: self.shown["at"] is None, "the closed connection")
        self.until(lambda: self.siboot.snapshot()["task"]["error"], "what's said")
        self.assertEqual(self.siboot.snapshot()["task"]["error"], location.CLOSED)
        self.assertEqual(self.awake, ["on", "off"])

    def test_one_answer_missed_is_let_go_and_three_arent(self):
        self.set()
        self.phone.mode = "refuse"
        self.until(lambda: self.said("not sent (not permitted)"), "a send that fails")
        self.phone.mode = "ok"
        time.sleep(0.15)
        self.assertEqual(self.shown["at"], list(PARIS))
        self.phone.mode = "silent"
        self.until(lambda: self.shown["at"] is None, "it giving up")
        self.assertEqual(self.siboot.snapshot()["task"]["error"], location.CLOSED)

    def test_a_setup_that_fails_is_said_and_holds_nothing(self):
        self.ready = app_mod.Cancelled("Location spoofing cancelled.")
        self.loc("set", at=list(PARIS))
        self.assertEqual(self.ended()["error"], "Location spoofing cancelled.")
        self.assertEqual((self.shown["at"], self.awake, self.siboot.location.sim), (None, [], None))

    def test_saved_places(self):
        self.assertEqual(self.loc("place_save", at=list(PARIS), name=" Eiffel "), {"ok": True, "message": ""})
        self.loc("place_save", at=list(SYDNEY), name="  ")
        self.assertEqual(self.shown["places"], [{"id": 1, "name": "Eiffel", "at": list(PARIS)},
                                                {"id": 2, "name": "-33.85680, 151.21530", "at": list(SYDNEY)}])
        self.loc("place_rename", id=2, name="Opera")
        self.loc("place_delete", id=1)
        self.loc("place_save", at=list(LOUVRE), name="Louvre")
        self.siboot = app_mod.App()             # the next start
        self.assertEqual([(p["id"], p["name"]) for p in self.shown["places"]], [(2, "Opera"), (3, "Louvre")])
        self.loc("place_rename", id=3, name="")
        self.assertEqual(self.shown["places"][1]["name"], "48.86060, 2.33760")
        state.write_private(state.path("places.json"), '[{"id": 1}]')
        self.assertEqual(location.saved(), [])


class Routes(Held):
    FAST = [(0, 0), (0, 0.0001), (0, 0.0002)]       # 22 m

    def load(self, points=FAST, seconds=0.2):
        """A route recorded over `seconds`."""
        route = routes.Route("Run", points, [i * seconds / (len(points) - 1) for i in range(len(points))])
        with mock.patch.object(routes, "read", lambda data, name: route):
            return self.siboot.location.load(b"", "Run.gpx")

    def play(self):
        self.assertEqual(self.loc("play"), {"ok": True})
        self.assertEqual(self.ended()["error"], "")
        self.assertEqual(self.phone.places[-1][0], 0)       # on its way along the equator

    def test_a_route_is_played_to_its_end_and_stays_there(self):
        self.assertEqual(self.load(), {"way": 1})
        shown = self.shown
        self.assertEqual((shown["route"]["name"], shown["speed"], [s for s, _ in shown["route"]["speeds"]]),
                         ("Run", "recorded", ["recorded", "walk", "cycle", "drive"]))
        self.assertEqual(self.loc("way"), {"ok": True, "way": 1, "points": [[0, 0], [0, 0.0001], [0, 0.0002]]})
        self.play()
        self.until(lambda: self.siboot.snapshot()["task"]["result"], "the end")
        self.assertEqual(self.siboot.snapshot()["task"]["result"], "Route finished. This iPhone stays at its last point.")
        self.assertEqual((self.shown["at"], self.shown["playing"]), ([0, 0.0002], None))
        east = [p[1] for p in self.phone.places]
        self.assertEqual((east[0], east, max(east)), (0, sorted(east), 0.0002))
        self.assertGreater(len(set(east)), 5)
        told = len(east)
        self.until(lambda: len(self.phone.places) > told + 2, "it being held there")

    def test_it_starts_again_or_goes_home(self):
        self.load(seconds=0.1)
        self.loc("choose", end="again")
        self.play()
        self.until(lambda: self.said("starting again"), "the second time round")
        self.until(lambda: self.phone.places.count((0, 0.0002)) > 1, "its end again")
        self.loc("choose", end="reset")         # on the way
        self.until(lambda: self.shown["at"] is None, "the end")
        self.until(lambda: self.siboot.snapshot()["task"]["result"], "what's said")
        self.assertIn("using its own location again", self.siboot.snapshot()["task"]["result"])
        self.assertEqual((self.phone.places[-1], self.phone.closed, self.awake), (None, True, ["on", "off"]))

    def test_it_pauses_and_carries_on(self):
        self.load(seconds=0.6)
        self.play()
        self.until(lambda: self.shown["playing"]["elapsed"] > 0.1, "it moving")
        self.loc("pause")
        time.sleep(0.05)
        at = self.shown["at"]
        time.sleep(0.2)
        self.assertEqual((self.shown["at"], self.shown["playing"]["paused"]), (at, True))
        self.assertEqual(self.phone.places[-1], tuple(at))
        self.loc("resume")
        time.sleep(0.05)
        now = self.shown
        self.assertFalse(now["playing"]["paused"])
        self.assertTrue(at[1] < now["at"][1] < 0.0002, now["at"])
        self.loc("stop")
        stopped = self.shown
        self.assertEqual((stopped["playing"], self.siboot.snapshot()["task"]["result"]),
                         (None, "Route stopped. This iPhone stays where it got to."))
        time.sleep(0.1)
        self.assertEqual(self.shown["at"], stopped["at"])
        self.assertEqual(self.loc("stop"), {"ok": False, "message": "No route is playing."})

    def test_whats_refused_on_the_way(self):
        self.load(seconds=30)
        self.play()
        for do, r in (("drop", {}), ("find", {}), ("play", {}), ("choose", {"speed": "walk"}), ("choose", {"mode": "walk"})):
            answer = self.loc(do, **r)
            said = answer.get("message") or self.ended()["error"]
            self.assertIn("playing", said, do)
        with self.assertRaisesRegex(location.LocationError, "playing"):
            self.load()
        # A place set meanwhile ends it.
        self.loc("set", at=list(PARIS))
        self.assertEqual((self.shown["playing"], self.shown["at"]), (None, list(PARIS)))
        time.sleep(0.05)
        self.assertEqual(self.phone.places[-1], PARIS)

    def test_a_send_that_fails_ends_the_route_and_holds_the_place(self):
        self.load(seconds=30)
        self.play()
        self.phone.mode = "refuse"
        self.until(lambda: self.shown["playing"] is None, "the route's end")
        self.phone.mode = "ok"
        self.until(lambda: "not permitted" in self.siboot.snapshot()["task"]["error"], "what's said")
        told = len(self.phone.places)
        self.until(lambda: len(self.phone.places) > told + 2, "the place being held")
        self.assertIsNotNone(self.shown["at"])

    def test_a_file_with_one_place_only_says_where(self):
        self.assertEqual(self.siboot.location.load(b"48.8584, 2.2945", "place.txt"), {"place": list(PARIS)})
        self.assertIsNone(self.shown["route"])
        self.assertEqual(self.loc("way"), {"ok": True, "way": 0, "points": []})

    def test_a_planned_route(self):
        asked = []

        def plan(stops, mode, check):
            asked.append((stops, mode))
            check()
            return planner.Planned(mode, self.FAST, [planner.Stretch("Via Roma", ("posted", 50, False), 50 / 3.6),
                                                     planner.Stretch(None, None, 100)], [0, 1])

        self.patch(planner, "plan", plan)
        self.load()
        self.loc("find")
        self.assertEqual(self.ended()["error"], "Add two stops to plan a route.")
        self.loc("stop_add", at=[1, 1], name="One")
        self.loc("find")
        self.assertEqual(self.ended()["error"], "Add one more stop to plan a route.")
        self.loc("stop_add", at=[2, 2])
        self.until(lambda: self.shown["stops"][1]["name"] == "Looked up", "the stop's name")
        self.loc("stop_add", at=[3, 3], name="Three")
        self.loc("stop_move", id=3, up=True)
        self.loc("stop_move", id=1, up=True)
        self.loc("stop_remove", id=2)
        self.assertEqual([s["name"] for s in self.shown["stops"]], ["One", "Three"])
        self.loc("choose", mode="walk")
        self.loc("find")
        self.assertEqual((self.ended()["error"], asked), ("", [([(1, 1), (3, 3)], "walk")]))
        shown = self.shown
        self.assertEqual((shown["route"], shown["planned"]["mode"], shown["planned"]["mapped"], shown["planned"]["start"]),
                         (None, "walk", 1.0, None))
        # From where the iPhone is told it is.
        self.set()
        self.assertIsNone(self.shown["planned"])
        self.loc("find")
        self.ended()
        self.assertEqual((asked[-1][0], self.shown["planned"]["start"]), ([PARIS, (1, 1), (3, 3)], list(PARIS)))
        self.loc("choose", from_here=False)
        self.assertIsNone(self.shown["planned"])
        self.loc("find")
        self.ended()
        self.assertEqual(asked[-1][0], [(1, 1), (3, 3)])
        self.play()
        p = self.until(lambda: self.shown["playing"], "it playing")
        self.assertEqual((p["planned"], p["road"]["name"], p["road"]["limit"]), (True, "Via Roma", ("posted", 50, False)))
        self.assertIn("playing", self.loc("stops_clear")["message"])
        self.until(lambda: self.shown["playing"] is None, "its end")
        self.assertEqual((self.shown["at"], self.shown["planned"] is None), ([0, 0.0002], False))
        self.loc("stops_clear")
        self.assertEqual((self.shown["stops"], self.shown["planned"]), ([], None))

    def test_stops_changed_while_its_planned(self):
        def plan(stops, mode, check):
            self.loc("stops_clear")
            return planner.Planned(mode, self.FAST, [planner.Stretch(None, None, 1)], [0, 0])

        self.patch(planner, "plan", plan)
        for at in ([1, 1], [2, 2]):
            self.loc("stop_add", at=at, name="x")
        self.loc("find")
        self.assertIn("stops changed", self.ended()["result"])
        self.assertIsNone(self.shown["planned"])


class Page(Held):
    """What the page asks its server for, over HTTP."""

    def setUp(self):
        super().setUp()
        self.page = web.Web(self.siboot, 0, "k" * 32, lambda: None)
        self.page.start()
        self.addCleanup(self.page.stop)
        self.page.port = self.page.server.server_address[1]

    def ask(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.page.port, timeout=10)
        c.request(method, "/%s/%s" % (self.page.key, path), body)
        r = c.getresponse()
        answer = r.status, r.getheader("Cache-Control"), r.read()
        c.close()
        return answer

    def test_the_maps_pictures(self):
        def tile(z, x, y):
            if z == 9:
                raise maps.MapError("no")
            return PNG, 1234

        self.patch(maps, "tile", tile)
        self.assertEqual(self.ask("GET", "map/3/4/5.png"), (200, "private, max-age=1234", PNG))
        for path in ("map/9/1/1.png", "map/3/4/x.png", "map/3/4/5", "map/../settings.json"):
            self.assertEqual(self.ask("GET", path)[0], 404, path)

    def test_a_route_is_sent_like_an_ipa(self):
        answers = [json.loads(self.ask("POST", "api/route?name=" + name, data)[2]) for name, data in (
            ("Way%20home.csv", b"1,1\n1,2"), ("place.txt", b"1,1"), ("..%2Fx.gpx", b"<gpx>"), ("empty", b""))]
        self.assertEqual(answers[:2], [{"ok": True, "way": 1}, {"ok": True, "place": [1, 1]}])
        self.assertEqual((self.shown["route"]["name"], self.shown["speed"]), ("Way home", "walk"))
        self.assertIn("couldn't read x.gpx as a route", answers[2]["message"])
        self.assertEqual(answers[3], {"ok": False, "message": "The file is empty."})
        self.assertFalse(os.path.exists(state.path("route.part")))

    def test_a_search(self):
        self.patch(maps, "search", lambda text: [{"at": [1, 2], "name": text, "where": ""}])
        self.assertEqual(self.loc("search", text=" duomo "),
                         {"ok": True, "found": [{"at": [1, 2], "name": "duomo", "where": ""}]})

        def none(text):
            raise maps.MapError("The search server is busy. Try again in a minute.")

        self.patch(maps, "search", none)
        self.assertEqual(self.loc("search", text="x"),
                         {"ok": False, "message": "The search server is busy. Try again in a minute."})

    def test_quitting_gives_the_location_back(self):
        self.set()
        self.siboot.location.shut()
        self.assertEqual((self.phone.places[-1], self.phone.closed, self.awake), (None, True, ["on", "off"]))


if __name__ == "__main__":
    unittest.main()
