"""Tools › Location: where this iPhone is told it is. SideInstaller's
Location page (LocationView.swift): a place set through Apple's developer
tools (device/dvt.py), which needs the developer disk image, as JIT does;
saved places; and routes, from a file (routes.py) or planned along streets
(planner.py), that the iPhone then moves along.

iOS gives an iPhone its own location back once the connection that set
another one ends, and when it isn't told again for a while. So a thread holds
that connection, on a tunnel no other task uses, and sends the place every
4 s, or where a route has got to every half second; and silent audio keeps
a-Shell running behind the app the location is for (awake.py)."""

import base64
import json
import os
import threading
import time

from . import awake, maps, planner, routes, state
from .device import dvt, tcp
from .log import line as log

TITLE = "Location spoofing"
RESEND = 4              # s between sends of a place that's held (StikDebug's)
TICK = 0.5              # s between sends along a route
FAILED = 3              # sends in a row: a connection that has died can still look open
STAY, AGAIN, RESET = "stay", "again", "reset"       # what a route does at its end
ENDS = (STAY, AGAIN, RESET)

CLOSED = ("The connection that held the location closed, so this iPhone goes back to its own. Set the location again "
          "to go on.")


class LocationError(Exception):
    pass


class Playing:
    """A route on its way."""

    def __init__(self, timeline, planned):
        self.timeline, self.planned = timeline, planned
        self.started = time.monotonic()     # when it would have left, had it never paused
        self.elapsed = 0.0
        self.paused = False


def _point(at):
    """The (latitude, longitude) the page or a command sent, or an error in
    words."""
    if isinstance(at, (list, tuple)) and len(at) == 2 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in at) and routes.valid(*at):
        return float(at[0]), float(at[1])
    raise LocationError("That isn't a valid coordinate.")


def saved():
    """The saved places: [{"id", "name", "at"}]."""
    try:
        listed = json.loads(state.read_text("places.json", "[]"))
        return [{"id": int(p["id"]), "name": str(p["name"]), "at": list(_point(p["at"]))} for p in listed]
    except (ValueError, KeyError, TypeError, LocationError):
        return []


class Location:
    def __init__(self, app):
        self.app = app
        self.lock = threading.RLock()       # what's below
        self.sending = threading.Lock()     # one message at a time to the iPhone; taken before `lock`, never after
        self.session = self.sim = None      # the tunnel and the service on it, while a place is held
        self.over = self.release = None     # what ends its thread, and what lets a-Shell stop again
        self.at = None                      # where the iPhone is told it is
        self.playing = None
        self.places = saved()
        self.stops, self.numbers = [], 0
        self.mode, self.from_here = routes.DRIVE, True
        self.route = self.planned = None    # the way on the map: from a file or planned, one at a time
        self.asked = None                   # the plan that's on its way
        self.speed, self.end = routes.WALK, STAY
        self.way = 0                        # which way is on the map: the page asks for its points once it changes

    # ------------------------------------------------------------ the page

    def shown(self):
        """What the page shows of it."""
        with self.lock:
            p, planned, route = self.playing, self.planned, self.route
            return {
                "at": self.at and list(self.at), "places": list(self.places), "stops": list(self.stops),
                "mode": self.mode, "from_here": self.from_here, "speed": self.speed, "end": self.end, "way": self.way,
                "route": route and {"name": route.name, "distance": route.distance,
                                    "speeds": [[s, route.duration(s)] for s in route.speeds]},
                "planned": planned and {"mode": planned.mode, "distance": planned.distance, "mapped": planned.mapped,
                                        "duration": planned.timeline.duration,
                                        "start": planned.start and list(planned.start)},
                "playing": p and {"elapsed": p.elapsed, "duration": p.timeline.duration, "paused": p.paused,
                                  "planned": p.planned is not None,
                                  "road": p.planned and p.planned.road(p.elapsed)._asdict()},
            }

    def drawn(self):
        """The way on the map, as few points as it takes."""
        with self.lock:
            way, number = self.planned or self.route, self.way
        points = routes.drawn(way.points) if way else []
        return {"way": number, "points": [[round(a, 5), round(b, 5)] for a, b in points]}

    # ------------------------------------------------------------ holding a place

    def _open(self):
        """The connection the location is held on, unless it's open."""
        if self.sim is not None:
            return
        s = self.app.developer_device(TITLE)
        self.app.status("Opening the location service")
        sim = dvt.LocationSimulation.open(s)
        self.app.hand_over(s)
        with self.lock:
            self.session, self.sim = s, sim

    def _close(self, clear):
        """Lets go of the connection, and of a-Shell. `clear`: the iPhone's
        own location is asked for first; the connection's end gives it back
        too."""
        with self.sending:
            with self.lock:
                sim, session, over, release = self.sim, self.session, self.over, self.release
                self.sim = self.session = self.over = self.release = None
            if over is not None:
                over.set()
            if sim is not None:
                if clear:
                    try:
                        sim.clear(timeout=5)
                    except Exception as e:
                        log("location: not reset (%s); its connection's end does it" % e)
                sim.close()
            if session is not None:
                session.close()
        if release is not None:
            release()

    def _forget(self):
        """Nothing is held any more: a route planned from there wouldn't start
        there."""
        with self.lock:
            held, self.at, self.playing = self.at, None, None
            if held and self.from_here:
                self._drop_plan()

    def _send(self, point):
        with self.sending:
            if self.sim is None:
                raise tcp.TcpError("the connection closed")
            self.sim.set(*point)
            with self.lock:
                self.at = point

    def _put(self, point):
        """Tells the iPhone it's at `point` and goes on telling it, in a task:
        the connection is opened first when there's none. One that closed
        without a word is opened again."""
        while True:
            kept = self.sim is not None
            try:
                self._open()
                self._send(point)
                break
            except Exception as e:
                self._close(clear=False)
                if not kept:
                    self._forget()
                    raise
                log("location: the connection had closed (%s); opening it again" % e)
        with self.lock:
            if self.over is None:
                self.over, self.release = threading.Event(), awake.hold()
                threading.Thread(target=self._keep, args=(self.over,), daemon=True, name="location").start()

    def _keep(self, over):
        """The thread that goes on telling the iPhone where it is, until it's
        `over`."""
        failed, tried = 0, time.monotonic()
        while not over.wait(TICK):
            with self.sending:
                now = time.monotonic()
                with self.lock:
                    sim, p, point = self.sim, self.playing, self.at
                    if over.is_set() or sim is None:
                        return
                    moving = p is not None and not p.paused
                    if moving:
                        elapsed = min(now - p.started, p.timeline.duration)
                        point = p.timeline.at(elapsed)
                    elif now - tried < RESEND:
                        continue
                error, tried = None, now
                try:
                    sim.set(*point)
                except Exception as e:
                    error = e
                else:
                    failed = 0
                    with self.lock:
                        self.at = point
                        if moving:
                            p.elapsed = elapsed
            if error is None:
                if moving and elapsed >= p.timeline.duration:
                    self._arrived(p)
                continue
            failed += 1
            log("location: not sent (%s)" % error)
            if isinstance(error, tcp.TcpError) or failed >= FAILED:
                self._close(clear=False)
                self._forget()
                self.app.note("location", TITLE, error=CLOSED)
                return
            if moving:
                # The iPhone stays where it got to, and is told so again below.
                self._halt(p)
                self.app.note("location", TITLE, error="The route stopped: %s." % str(error).rstrip("."))

    def _halt(self, p):
        """Ends the route `p` where it is. False when it isn't playing."""
        with self.lock:
            if self.playing is not p or p is None:
                return False
            self.playing = None
            return True

    def _arrived(self, p):
        with self.lock:
            end = self.end
            if end == AGAIN and p.timeline.duration > 0 and self.playing is p:
                p.started, p.elapsed = time.monotonic(), 0.0
                log("location: the route's end, starting again")
                return
        if not self._halt(p):
            return
        if end == RESET:
            self._close(clear=True)
            self._forget()
            said = "Route finished. This iPhone is using its own location again."
        else:
            said = "Route finished. This iPhone stays at its last point."
        self.app.note("location", TITLE, result=said)

    # ------------------------------------------------------------ what tasks do

    def set(self, at, name="", put=None):
        """Tells the iPhone it's at `at`, called `name` where that's a saved
        place."""
        point = _point(at)
        with self.lock:
            self.playing = None
        (put or self._put)(point)
        with self.lock:
            if self.from_here:
                self._drop_plan()       # it started where the iPhone was
        log("location: set to %s" % routes.shown(point))
        return "Location set to %s." % (name or routes.shown(point))

    def play(self):
        """Puts the iPhone at the way's first point and moves it along."""
        with self.lock:
            if self.playing is not None:
                raise LocationError("A route is playing already.")
            planned = self.planned
            if planned is None and self.route is None:
                raise LocationError("Plan a route or import one first.")
            timeline = planned.timeline if planned else self.route.timeline(self.speed)
        self._put(timeline.points[0])
        with self.lock:
            self.playing = Playing(timeline, planned)
        log("location: playing %s, %d s" % ("a planned route" if planned else "a route from a file",
                                            timeline.duration))
        return ""

    def travel(self, to, name="", start=None, start_name="", mode=routes.WALK):
        """Plans a route to a place and plays it, from `start` or else from
        where the iPhone is told it is: Shortcuts' Travel to Place in
        SideInstaller. The page shows it as if it had been planned there."""
        ends = ([(start, start_name)] if start else []) + [(to, name)]
        with self.lock:
            if not start and self.at is None:
                raise LocationError("Set a location first, or say where the route starts.")
            self.playing = None
            self.mode, self.from_here, self.end = mode if mode in planner.COSTING else routes.WALK, not start, STAY
            self.stops = []
            self._drop_plan()
        for at, called in ends:
            self.add_stop(at, called)
        changed = self.find_route()
        if changed:
            raise LocationError(changed)
        planned = self.planned
        self.play()
        return "Route started: %s." % routes.in_words(planned.distance, planned.timeline.duration)

    def play_file(self, data, file_name, speed=""):
        """Plays the way in a file, at `speed` or else as it was recorded, or
        walking: SideInstaller's Play GPX Route."""
        with self.lock:
            self.playing = None
        spot = self.load(data, file_name).get("place")
        if spot:
            return self.set(spot, os.path.splitext(file_name)[0])
        self.choose(speed=speed, end=STAY)
        route = self.route
        self.play()
        return "Route started: %s." % routes.in_words(route.distance, route.duration(self.speed))

    def ask(self, r):
        """What a command asks for, in a task: `r` as the page's requests are."""
        name = str(r.get("name") or "")
        if r.get("do") == "travel":
            return self.travel(r.get("at"), name, r.get("start"), str(r.get("start_name") or ""), r.get("mode"))
        if r.get("do") == "file":
            return self.play_file(base64.b64decode(r.get("data") or ""), name or "Route", r.get("speed"))
        return self.set(r.get("at"), name)

    def find_route(self):
        """Plans a route through the stops, from where the iPhone is told it
        is when that's how it's set."""
        with self.lock:
            self._still("plan another")
            start = self.at if self.from_here else None
            stops, mode = ([start] if start else []) + [tuple(s["at"]) for s in self.stops], self.mode
            self.asked = asked = object()
        if len(stops) < 2:
            raise LocationError("Add one more stop to plan a route." if stops else "Add two stops to plan a route.")
        self.app.mobile.require_internet("route")
        self.app.status("Finding the route")
        planned = planner.plan(stops, mode, self.app.check_cancel)
        planned.start = start
        with self.lock:
            if self.asked is not asked:
                return "The stops changed meanwhile. Find the route again."
            self.route, self.planned, self.asked = None, planned, None
            self.way += 1
        log("location: planned a %s route through %d places: %d points, %d m, %d s%s" % (
            mode, len(stops), len(planned.points), planned.distance, planned.timeline.duration,
            "" if planned.mapped is None else ", %d%% of the limits mapped" % (planned.mapped * 100)))
        return ""

    # ------------------------------------------------------------ what's done at once

    def move(self, at, name=""):
        """`set` with no task, while the connection is open. None when it
        takes one."""
        if self.sim is None:
            return None
        try:
            return self.set(at, name, self._send)
        except LocationError:
            raise
        except Exception as e:
            log("location: not moved at once: %s" % e)
            return None

    def reset(self):
        """The iPhone's own location again."""
        self._close(clear=True)
        self._forget()
        log("location: reset")
        return "Location reset. This iPhone is using its own again."

    def _still(self, what):
        if self.playing is not None:
            raise LocationError("A route is playing. Stop it to %s." % what)

    def _drop_plan(self):
        """Forgets the planned route, and one that's on its way, once what it
        was made from changed. One that's playing goes on."""
        if self.playing is not None and self.playing.planned is not None:
            return
        self.asked = None
        if self.planned is not None:
            self.planned = None
            self.way += 1

    def pause(self):
        with self.lock:
            if self.playing is not None:
                self.playing.paused = True

    def resume(self):
        with self.lock:
            p = self.playing
            if p is not None and p.paused:
                p.started, p.paused = time.monotonic() - p.elapsed, False

    def stop(self):
        """Ends the route where it has got to, and keeps the iPhone there."""
        if not self._halt(self.playing):
            raise LocationError("No route is playing.")
        self.app.note("location", TITLE, result="Route stopped. This iPhone stays where it got to.")

    def choose(self, mode=None, from_here=None, speed=None, end=None):
        """How a route is travelled. Its end can change on the way."""
        with self.lock:
            if mode in planner.COSTING and mode != self.mode:
                self._still("change it")
                self.mode = mode
                self._drop_plan()
            if isinstance(from_here, bool) and from_here != self.from_here:
                self._still("change it")
                self.from_here = from_here
                self._drop_plan()
            if self.route is not None and speed in self.route.speeds:
                self._still("change it")
                self.speed = speed
            if end in ENDS:
                self.end = end

    def load(self, data, file_name):
        """A route from a file: kept as the way on the map. A file with one
        spot in it only says where that is, and the page moves the map there:
        {"place": …}."""
        route = routes.read(data, file_name)
        if route.single:
            return {"place": list(route.points[0])}
        with self.lock:
            self._still("import another")
            self.asked = self.planned = None
            self.route, self.speed = route, route.speeds[0]
            self.way += 1
        log("location: a route from a file: %d points, %d m%s" % (len(route.points), route.distance,
                                                                  ", timed" if route.times else ""))
        return {"way": self.way}

    def drop(self):
        """Takes the way off the map."""
        with self.lock:
            self._still("remove it")
            self.route = self.planned = self.asked = None
            self.way += 1

    # ------------------------------------------------------------ stops

    def _stops(self):
        if self.playing is not None and self.playing.planned is not None:
            raise LocationError("The route is playing. Stop it to change its stops.")

    def add_stop(self, at, name=""):
        """Adds a stop. One with no name is looked up, and named once the
        answer comes."""
        point = _point(at)
        with self.lock:
            self._stops()
            self.numbers += 1
            stop = {"id": self.numbers, "name": name.strip(), "at": list(point)}
            self.stops.append(stop)
            self._drop_plan()
        if not stop["name"]:
            threading.Thread(target=self._name, args=(stop,), daemon=True, name="stop").start()

    def _name(self, stop):
        try:
            name = maps.name_of(*stop["at"])
        except maps.MapError as e:
            log("location: a stop's name: %s" % e)
            return
        with self.lock:
            stop["name"] = stop["name"] or name

    def _stop_at(self, number):
        at = next((i for i, s in enumerate(self.stops) if s["id"] == number), None)
        if at is None:
            raise LocationError("That stop isn't there any more.")
        return at

    def move_stop(self, number, by):
        with self.lock:
            self._stops()
            at = self._stop_at(number)
            to = at + (1 if by > 0 else -1)
            if 0 <= to < len(self.stops):
                self.stops[at], self.stops[to] = self.stops[to], self.stops[at]
                self._drop_plan()

    def remove_stop(self, number):
        with self.lock:
            self._stops()
            del self.stops[self._stop_at(number)]
            self._drop_plan()

    def clear_stops(self):
        with self.lock:
            self._stops()
            self.stops = []
            self._drop_plan()

    # ------------------------------------------------------------ saved places

    def _save(self):
        state.write_private(state.path("places.json"), json.dumps(self.places))

    def save_place(self, name, at):
        """Saved under its coordinate when it isn't given a name."""
        point = _point(at)
        with self.lock:
            self.places = saved()       # a command can have changed them meanwhile
            place = {"id": max([p["id"] for p in self.places] + [0]) + 1, "name": name.strip() or routes.shown(point),
                     "at": list(point)}
            self.places = self.places + [place]
            self._save()
        return place

    def rename_place(self, number, name):
        with self.lock:
            self.places = [dict(p, name=name.strip() or routes.shown(tuple(p["at"]))) if p["id"] == number else p
                           for p in saved()]
            self._save()

    def delete_place(self, number):
        with self.lock:
            self.places = [p for p in saved() if p["id"] != number]
            self._save()

    def shut(self):
        """siboot ends, or starts again into a new build."""
        if self.sim is not None:
            log("location: given back as siboot ends")
            self._close(clear=True)
