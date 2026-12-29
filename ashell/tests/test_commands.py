"""The commands for Shortcuts (commands.py): asked of a siboot that runs, done
without one, or done by one they open.

    python3 -I tests/test_commands.py"""

import base64
import contextlib
import io
import os
import queue
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import helpers  # noqa: E402
from siboot import app as app_mod, ashell, awake, bridge, catalog, commands, location, main, maps  # noqa: E402
from siboot import planner, routes, state, web  # noqa: E402
from siboot.pairing import flow  # noqa: E402
from test_command import WINDOW, Asked, Case, View  # noqa: E402
from test_import import KEYS, as_file  # noqa: E402
from test_location import LOUVRE, PARIS, SYDNEY, Phone  # noqa: E402

LONG = ashell.LONG_COMMAND + "1"
SHORT_WAY = '<gpx><rte><rtept lat="48.8584" lon="2.2945"/><rtept lat="48.8606" lon="2.3376"/></rte></gpx>'


class Base(Case):
    def setUp(self):
        super().setUp()
        helpers.rmtree(state.home())
        os.makedirs(state.home())
        self.phone = Phone()
        self.patch(app_mod.App, "developer_device", lambda a, what: self.phone)
        self.patch(app_mod.App, "hand_over", lambda a, s: None)
        self.patch(location, "TICK", 0.01)
        self.patch(location, "RESEND", 0.05)
        self.patch(awake, "hold", lambda: lambda: None)
        self.found = []
        self.patch(maps, "search", lambda text: self.found)
        self.patch(maps, "name_of", lambda *at: "")
        self.folder = helpers.scratch("typed")
        self.addCleanup(lambda: helpers.rmtree(self.folder))
        back = os.getcwd()
        os.chdir(self.folder)
        self.addCleanup(lambda: os.chdir(back))

    def until(self, cond, what="it"):
        for _ in range(1000):
            v = cond()
            if v:
                return v
            time.sleep(0.01)
        self.fail("timed out waiting for " + what)

    def write(self, name, data):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return path

    def runs(self, **answers):
        """A siboot that runs in front and answers so; what it's asked."""
        there = Asked(dict({"api/ping": {"siboot": True, "front": True}, "api/action": {"ok": True}}, **answers))
        self.patch(main.Running, "load", classmethod(lambda cls: there.running))
        return there

    @staticmethod
    def asked(there):
        return [body for path, body in there.log if path == "api/action"]


class Words(Base):
    def test_usage(self):
        self.assertEqual([l for l in main.USAGE.splitlines() if len(l) > main.COLUMNS], [])
        for name in commands.KNOWN:
            self.assertIn("siboot %s" % name, main.USAGE)
            self.assertIn("siboot %s" % name, commands.__doc__)
        for wrong in ("apps all", "install", "install sidestore beta", "places add Home", "places remove", "places all",
                      "route", "route from Home", "route from to Home", "route to", "pairing", "pairing import",
                      "pairing apps now", "devmode on", "loopback on", "route to Home recorded"):
            self.found = [{"at": list(PARIS), "name": "Home", "where": ""}]
            code, said = self.siboot(*wrong.split())
            self.assertEqual((code, said), (2, main.USAGE + "\n"), wrong)

    def test_a_place(self):
        location.Location(None).save_place("Home", LOUVRE)
        place = lambda text: commands.place(text, "Can't go")
        self.assertEqual(place("48.8584 2.2945"), (list(PARIS), ""))
        self.assertEqual(place("48,8584 2,2945"), (list(PARIS), ""), "as Shortcuts writes it in half of Europe")
        self.assertEqual(place(" home "), (list(LOUVRE), "Home"))
        self.found = [{"at": list(SYDNEY), "name": "Opera House", "where": "Sydney, Australia"}, {"at": [1, 2]}]
        self.assertEqual(place("opera house"), (list(SYDNEY), "Opera House, Sydney, Australia"))
        self.found = []
        with self.assertRaisesRegex(commands.Refused, "no saved place called Nowhere, and the map knows none"):
            place("Nowhere")

        def fail(text):
            raise maps.MapError("The map's search didn't answer.")
        self.patch(maps, "search", fail)
        with self.assertRaisesRegex(commands.Refused, "^Can't go: the map's search didn't answer.$"):
            place("Nowhere")

    def test_how_long_a_way_is(self):
        for meters, seconds, said in ((850, 40, "850 m, about 1 min"), (12400, 540, "12.4 km, about 9 min"),
                                      (99950, 3600, "100.0 km, about 1 h"), (250000, 9300, "250 km, about 2 h 35 min")):
            self.assertEqual(routes.in_words(meters, seconds), said)


class Places(Base):
    def test_with_no_siboot_running(self):
        self.assertEqual(self.siboot("places"), (0, ""))
        self.assertEqual(self.siboot("places", "add", "Home", "48.8584, 2.2945"), (0, "Saved Home.\n"))
        self.found = [{"at": list(SYDNEY), "name": "Opera House", "where": "Sydney"}]
        self.assertEqual(self.siboot("places", "add", "Far away", "opera", "house"), (0, "Saved Far away.\n"))
        self.assertEqual(self.siboot("places"), (0, "Home: 48.85840, 2.29450\nFar away: -33.85680, 151.21530\n"))
        self.assertEqual(self.siboot("places", "remove", "far", "away"), (0, "Removed Far away.\n"))
        self.assertEqual(self.siboot("places", "remove", "far", "away"), (1, "There's no saved place called far away.\n"))
        self.assertEqual(self.siboot("places"), (0, "Home: 48.85840, 2.29450\n"))

    def test_the_one_that_runs_keeps_them(self):
        siboot = app_mod.App()
        there = self.runs()
        there.running.ask = lambda path, body=None, timeout=4: web.action(siboot, body, None) if body else \
            {"siboot": True, "front": True}
        self.assertEqual(self.siboot("places", "add", "Home", "48.8584", "2.2945"), (0, "Saved Home.\n"))
        self.assertEqual([p["name"] for p in siboot.location.shown()["places"]], ["Home"])
        self.assertEqual(self.siboot("places", "remove", "home"), (0, "Removed Home.\n"))
        self.assertEqual((siboot.location.shown()["places"], location.saved()), ([], []))

    def test_one_saved_by_a_command_isnt_lost(self):
        """The page of a siboot that couldn't be asked saves another."""
        siboot = app_mod.App()
        self.siboot("places", "add", "Home", "48.8584", "2.2945")
        siboot.location.save_place("Work", LOUVRE)
        self.assertEqual([p["name"] for p in location.saved()], ["Home", "Work"])


class Set(Base):
    def test_where_it_is(self):
        self.assertEqual(self.siboot("location"), (0, "This iPhone is using its own location.\n"))
        self.assertEqual(self.siboot("location", "reset"), (0, "This iPhone is using its own location.\n"))
        location.Location(None).save_place("Home", PARIS)
        self.runs(**{"api/state?command": {"location": {"at": list(PARIS)}}})
        self.assertEqual(self.siboot("location"), (0, "48.85840, 2.29450 (Home)\n"))
        self.runs(**{"api/state?command": {"location": {"at": list(LOUVRE)}}})
        self.assertEqual(self.siboot("location"), (0, "48.86060, 2.33760\n"))
        self.runs(**{"api/state?command": {"location": {"at": None}}})
        self.assertEqual(self.siboot("location"), (0, "This iPhone is using its own location.\n"))

    def test_the_siboot_that_runs_sets_it(self):
        there = self.runs(**{"api/state?command": {"task": {"running": False, "result": "Location set to Home."}}})
        location.Location(None).save_place("Home", PARIS)
        self.assertEqual(self.siboot("location", "Home"), (0, "Location set to Home.\n"))
        self.assertEqual(self.asked(there), [{"action": "location", "do": "set", "at": list(PARIS), "name": "Home"}])
        there = self.runs(**{"api/action": {"ok": True, "message": "Location set to Home."}})
        self.assertEqual(self.siboot("location", "Home"), (0, "Location set to Home.\n"), "moved at once: no task")
        self.assertNotIn("api/state?command", [path for path, _ in there.log])
        self.runs(**{"api/action": {"ok": False, "message": "An install is running."}})
        self.assertEqual(self.siboot("location", "Home"), (1, "Can't set the location: an install is running.\n"))

    def test_execute_command_cant_hold_it(self):
        self.ran_by(ashell.EXTENSION, asked=True)
        self.assertEqual(self.siboot("location", "48.8584", "2.2945"), (
            0, "Can't set the location: siboot has to go on running for it. In the shortcut, set Open the app to execute "
               "the commands? to yes.\n"))
        self.assertEqual(self.phone.places, [])

    def opened(self, *argv, then=("quit",)):
        """A command typed with no siboot running, in the siboot it opens;
        `then`: what's typed there, a function waited for first."""
        self.ran_by(WINDOW)
        for name in ("first_start", "local_network_first"):
            self.patch(main, name, lambda: None)
        for name in ("refresh_catalog", "look_for_update"):
            self.patch(app_mod.App, name, lambda a: None)
        view = View()
        self.patch(bridge.Bridge, "make", classmethod(lambda cls, handed=None: view))
        lines, out = queue.Queue(), io.StringIO()

        def types():
            for one in then:
                if callable(one):
                    self.until(lambda: one(out.getvalue()), "what comes before the next line")
                else:
                    lines.put(one)
        threading.Thread(target=types, daemon=True).start()
        with contextlib.redirect_stdout(out):
            code = main.main(list(argv), kept={"lines": lines})
        return code, out.getvalue(), view

    def test_typed_it_opens_siboot(self):
        self.patch(main, "time", time)
        code, said, view = self.opened("location", "48.8584", "2.2945", then=(
            lambda said: "Location set to 48.85840, 2.29450." in said, "siboot location",
            lambda said: "\n48.85840, 2.29450\n" in said, "location reset",
            lambda said: "Location reset." in said, "nonsense", lambda said: "help lists the rest" in " ".join(said.split()),
            "quit"))
        self.assertEqual(code, 0)
        self.assertTrue(view.log[0][1].endswith("/#tools/location"), view.log)
        self.assertEqual((self.phone.places[0], self.phone.places[-1]), (PARIS, None))
        self.assertTrue(said.endswith("siboot closed. Type siboot to open it again.\n"))

    def test_quitting_gives_it_back(self):
        self.patch(main, "time", time)
        self.opened("location", "48.8584", "2.2945", then=(lambda said: "Location set" in said, "quit"))
        self.assertEqual(self.phone.places[-1], None)
        self.assertTrue(self.phone.closed)

    def test_a_place_that_isnt_there_opens_nothing(self):
        code, said, view = self.opened("location", "Nowhere")
        self.assertEqual((code, view.log), (1, []))
        self.assertIn("no saved place called Nowhere", said)

    def test_after_an_update_siboot_only_opens(self):
        self.patch(main, "serve", lambda saved, restarted, kept, *more: (restarted, more))
        self.assertEqual(main.main(["location", "48.8584", "2.2945"], restarted=True, kept={}), (True, ()))

    def test_held_by_execute_long_command(self):
        """The command goes on until another one resets it, and that one finds
        it at siboot's address."""
        self.patch(main, "time", time)
        self.ran_by(LONG, asked=True)
        self.patch(awake, "on", lambda: True)
        reported, out, ended = [], io.StringIO(), []
        self.patch(ashell, "progress", lambda done, total, text="": reported.append(text) or True)

        def held():
            ended.append(main.main(["location", "48.8584", "2.2945"]))
        t = threading.Thread(target=held, daemon=True)
        with contextlib.redirect_stdout(out):
            t.start()
            self.until(lambda: main.Running.load() and main.Running.load().pid, "its address")

        def another(*argv):
            """A command of its own process, as another a-Shell window's Python is."""
            r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r); from siboot import main; "
                                "sys.exit(main.main(%r))" % (helpers.ROOT, list(argv))], capture_output=True, text=True,
                               timeout=30, env=dict(os.environ))
            return r.returncode, r.stdout + r.stderr
        self.assertEqual(another("location"), (0, "48.85840, 2.29450\n"))
        self.assertEqual(another("location", "48.8606", "2.3376"), (0, "Location set to 48.86060, 2.33760.\n"))
        self.assertTrue(t.is_alive())
        self.assertEqual(another("location", "reset"), (0, "Location reset. This iPhone is using its own again.\n"))
        t.join(10)
        self.assertEqual((ended, out.getvalue()), ([0], "Location set to 48.85840, 2.29450.\n"))
        self.assertIn("Location set to 48.85840, 2.29450", reported)
        self.assertEqual((self.phone.places[0], self.phone.places[-1]), (PARIS, None))
        self.assertIsNone(main.Running.load().pid)
        self.assertEqual(another("location"), (0, "This iPhone is using its own location.\n"))


class Route(Base):
    def test_a_file(self):
        self.write("My walk.gpx", SHORT_WAY)
        there = self.runs(**{"api/state?command": {"task": {"running": False, "result": "Route started."}}})
        self.assertEqual(self.siboot("route", "My", "walk.gpx", "cycle"), (0, "Route started.\n"))
        self.assertEqual(self.asked(there), [{"action": "location", "do": "file", "name": "My walk.gpx", "speed": "cycle",
                                              "data": base64.b64encode(SHORT_WAY.encode()).decode()}])
        self.assertEqual(self.siboot("route", "gone.gpx")[0], 1)
        self.assertIn("There's no file", self.siboot("route", "gone.gpx")[1])

    def test_from_a_place_to_another(self):
        there = self.runs(**{"api/state?command": {"task": {"running": False, "result": "Route started."},
                                                   "location": {"at": None}}})
        location.Location(None).save_place("Home", PARIS)
        self.siboot("route", "from", "Home", "to", "48.8606", "2.3376", "drive")
        self.siboot("route", "from", "48.8606,", "2.3376", "to", "Home")
        self.assertEqual(self.asked(there), [
            {"action": "location", "do": "travel", "at": list(LOUVRE), "name": "", "mode": "drive", "start": list(PARIS),
             "start_name": "Home"},
            {"action": "location", "do": "travel", "at": list(PARIS), "name": "Home", "mode": "walk",
             "start": list(LOUVRE), "start_name": ""}])
        self.assertIn("set a location first, or say where it starts", self.siboot("route", "to", "Home")[1])
        there.answers["api/state?command"]["location"]["at"] = list(LOUVRE)
        self.assertEqual(self.siboot("route", "to", "Home"), (0, "Route started.\n"))
        self.assertNotIn("start", self.asked(there)[-1])

    def test_stop(self):
        self.assertEqual(self.siboot("route", "stop"), (1, "No route is playing.\n"))
        there = self.runs(**{"api/action": {"ok": True, "message": ""}})
        self.assertEqual(self.siboot("route", "stop"), (0, "Route stopped. This iPhone stays where it got to.\n"))
        self.assertEqual(self.asked(there), [{"action": "location", "do": "stop"}])

    def play(self, r):
        """`r` asked of the page's own location, in a task."""
        siboot = app_mod.App()
        self.addCleanup(siboot.location.shut)
        self.assertEqual(web.action(siboot, dict(r, action="location"), None), {"ok": True})
        self.until(lambda: not siboot.busy(), "the task's end")
        return siboot, siboot.snapshot()["task"]

    def test_a_file_plays(self):
        data = base64.b64encode(SHORT_WAY.encode()).decode()
        siboot, t = self.play({"do": "file", "name": "Walk.gpx", "data": data, "speed": "drive"})
        self.assertEqual((t["error"], t["result"]), ("", "Route started: 3.2 km, about 4 min."))
        x = siboot.location.shown()
        self.assertEqual((x["route"]["name"], x["speed"], x["end"], x["playing"]["paused"]),
                         ("Walk", "drive", "stay", False))
        self.assertEqual(self.phone.places[0], PARIS)
        # Another one takes its place, though it's playing. With no times of its own, "recorded" is a walk.
        self.assertEqual(web.action(siboot, {"action": "location", "do": "file", "name": "B.gpx", "data": data,
                                             "speed": "recorded"}, None), {"ok": True})
        self.until(lambda: not siboot.busy(), "the task's end")
        self.assertEqual((siboot.location.shown()["route"]["name"], siboot.location.shown()["speed"]), ("B", "walk"))
        # A file with one place in it is a place.
        spot = base64.b64encode(b"48.8584, 2.2945").decode()
        web.action(siboot, {"action": "location", "do": "file", "name": "Tour Eiffel.txt", "data": spot}, None)
        self.until(lambda: not siboot.busy(), "the task's end")
        self.assertEqual(siboot.snapshot()["task"]["result"], "Location set to Tour Eiffel.")
        self.assertIsNone(siboot.location.shown()["playing"])

    def test_a_plan_plays(self):
        planned = []

        def plan(stops, mode, check):
            planned.append((stops, mode))
            return planner.Planned(mode, list(stops), [planner.Stretch("Rue", None, routes.PACES[mode])],
                                   [0] * (len(stops) - 1))
        self.patch(planner, "plan", plan)
        self.patch(app_mod.mobiledata.Mode, "require_internet", lambda m, need: None)
        siboot, t = self.play({"do": "travel", "at": list(LOUVRE), "name": "Louvre", "start": list(PARIS),
                               "start_name": "Home", "mode": "cycle"})
        self.assertEqual((t["error"], t["result"]), ("", "Route started: 3.2 km, about 10 min."))
        x = siboot.location.shown()
        self.assertEqual(([s["name"] for s in x["stops"]], x["mode"], x["from_here"]), (["Home", "Louvre"], "cycle", False))
        self.assertTrue(x["playing"]["planned"])
        # On from there, with no start said.
        web.action(siboot, {"action": "location", "do": "travel", "at": list(PARIS), "name": "Home", "mode": "walk"}, None)
        self.until(lambda: not siboot.busy(), "the task's end")
        self.assertEqual(siboot.snapshot()["task"]["error"], "")
        self.assertEqual((len(planned[1][0]), planned[1][0][1], planned[1][1]), (2, PARIS, "walk"))
        self.assertLess(routes.distance(planned[1][0][0], PARIS), 200, "from where the first had got to")
        siboot.location.reset()
        web.action(siboot, {"action": "location", "do": "travel", "at": list(PARIS), "mode": "walk"}, None)
        self.until(lambda: not siboot.busy(), "the task's end")
        self.assertIn("Set a location first", siboot.snapshot()["task"]["error"])


class Install(Base):
    def test_what_it_asks_the_siboot_that_runs(self):
        done = {"run": {"running": False, "done": {"title": "SideStore is installed"}},
                "task": {"running": False, "result": "Emu is ready to install."}}
        there = self.runs(**{"api/state?command": done})
        self.assertEqual(self.siboot("install", "SideStore", "nightly"), (0, "SideStore is installed.\n"))
        self.assertEqual(self.siboot("install", "altstore"), (0, "SideStore is installed.\n"))
        self.assertEqual(self.siboot("install", "https://example.com/Emu.ipa"), (0, "SideStore is installed.\n"))
        path = self.write("My app.ipa", b"PK\3\4")
        self.assertEqual(self.siboot("install", "My", "app.ipa"), (0, "SideStore is installed.\n"))
        go = {"action": "install"}
        self.assertEqual(self.asked(there), [
            {"action": "choose", "build": "sidestore", "channel": "nightly"}, go,
            {"action": "choose", "build": "altstore", "channel": "stable"}, go,
            {"action": "custom_link", "url": "https://example.com/Emu.ipa"}, go,
            {"action": "custom_file", "path": os.path.join(os.getcwd(), os.path.basename(path))}, go])

    def test_what_goes_wrong(self):
        self.runs(**{"api/state?command": {"run": {"running": False, "error": "Turn on Loopback."},
                                           "task": {"running": False, "error": "That link isn't an IPA."}}})
        self.assertEqual(self.siboot("install", "madeira", "nightly"), (1, "Can't install Madeira: turn on Loopback.\n"))
        self.assertEqual(self.siboot("install", "https://example.com/x"),
                         (1, "Can't install the IPA: that link isn't an IPA.\n"))
        self.assertEqual(self.siboot("install", "altstore", "nightly"), (1, "AltStore has no nightly builds.\n"))
        self.assertIn("There's no file", self.siboot("install", "nothing.ipa")[1])

    def test_it_needs_the_page(self):
        for context in (LONG, ashell.EXTENSION):
            self.ran_by(context, asked=True)
            self.assertEqual(self.siboot("install", "sidestore"), (0, "Can't install SideStore: siboot's page asks what an "
                             "install needs. In the shortcut, set Open the app to execute the commands? to yes.\n"))

    def test_an_ipa_from_a_file(self):
        siboot = app_mod.App()
        path = self.write("Emu.ipa", b"PK\3\4 and more")
        self.patch(app_mod.App, "set_custom", lambda a, part: open(part, "rb").read() and {"name": "Emu"})
        self.assertEqual(web.action(siboot, {"action": "custom_file", "path": path}, None), {"ok": True})
        self.until(lambda: not siboot.busy(), "the task's end")
        self.assertEqual(siboot.snapshot()["task"]["result"], "Emu is ready to install.")
        self.assertTrue(os.path.isfile(path), "it stays where it is")
        web.action(siboot, {"action": "custom_file", "path": self.write("no.ipa", b"<html>")}, None)
        self.until(lambda: not siboot.busy(), "the task's end")
        self.assertEqual(siboot.snapshot()["task"]["error"], "That file isn't an IPA.")

    def test_every_app_it_names_is_one_siboot_installs(self):
        self.assertEqual(set(commands.APPS.values()) | {catalog.CUSTOM}, set(catalog.ALL))


class TheIPhone(Base):
    def test_apps(self):
        day, now = 86400, time.time()
        listed = [dict(name=n, bundle_id="a." + n, expires=e and now + e * day + 60)
                  for n, e in (("Old", -2), ("Soon", 0.5), ("One", 1), ("Later", 6.4), ("None", 0))]
        said = ("Old: expired (a.Old)\nSoon: less than a day left (a.Soon)\nOne: 1 day left (a.One)\n"
                "Later: 6 days left (a.Later)\nNone: no profile (a.None)\n")
        self.patch(app_mod.App, "load_apps", lambda a: a._keep(apps=listed) or "")
        self.assertEqual(self.siboot("apps"), (0, said))
        there = self.runs(**{"api/state?command": {"task": {"running": False, "result": ""}, "apps": listed}})
        self.assertEqual(self.siboot("apps"), (0, said))
        self.assertEqual(self.asked(there), [{"action": "apps"}])
        self.runs(**{"api/state?command": {"task": {"running": False, "error": "Turn on Loopback."}}})
        self.assertEqual(self.siboot("apps"), (1, "Can't read the apps: turn on Loopback.\n"))

    def test_the_pairing_file(self):
        self.assertEqual(self.siboot("pairing", "save")[0], 1)
        path = self.write("iPhone.mobiledevicepairing", as_file(KEYS.record()))
        code, said = self.siboot("pairing", "import", "iPhone.mobiledevicepairing")
        self.assertEqual(code, 0, said)
        self.assertTrue(said.startswith("Imported iPhone.mobiledevicepairing."), said)
        self.assertEqual(flow.load_record().imported, os.path.basename(path))
        os.makedirs(os.path.join(self.folder, "kept here"))
        code, said = self.siboot("pairing", "save", "kept", "here")
        self.assertEqual(code, 0, said)
        self.assertIn("Whoever has it can install apps on this iPhone", said)
        self.assertEqual(os.listdir(os.path.join(self.folder, "kept here")), ["iPhone.plist"])
        self.assertIn("There's no folder", self.siboot("pairing", "save", "nowhere")[1])
        self.write("x.plist", b"nope")
        self.assertEqual(self.siboot("pairing", "import", "x.plist")[0], 1)

    def test_what_the_siboot_that_runs_is_asked(self):
        there = self.runs(**{"api/state?command": {"task": {"running": False, "result": "Written to SideStore."}}})
        self.write("a.plist", b"x")
        self.siboot("pairing", "apps")
        self.siboot("pairing", "import", "a.plist")
        self.siboot("devmode")
        self.assertEqual(self.asked(there), [
            {"action": "write_pairing"}, {"action": "import_pairing", "name": "a.plist", "data": "eA=="},
            {"action": "developer_mode"}])
        there.answers["api/action"] = {"ok": True, "on": True, "message": ""}
        self.assertEqual(self.siboot("loopback"), (0, "on\n"))
        there.answers["api/action"] = {"ok": True, "on": False, "message": "Loopback isn't on."}
        self.assertEqual(self.siboot("loopback"), (0, "off\n"))

    def test_without_siboot(self):
        self.patch(app_mod.App, "backup_on", lambda a, tries=1: False)
        self.assertEqual(self.siboot("loopback"), (0, "off\n"))
        self.patch(app_mod.App, "developer_mode", lambda a, on: "Developer Mode is already on." if not on else "")
        self.assertEqual(self.siboot("devmode"), (0, "Developer Mode is already on.\n"))
        self.patch(app_mod.App, "write_pairing", lambda a, only=None: "Written to SideStore. Reopen it to use it.")
        self.assertEqual(self.siboot("pairing", "apps"), (0, "Written to SideStore. Reopen it to use it.\n"))


class Behind(Base):
    """A siboot behind another app takes a command while its silent audio
    keeps it running, and no longer."""

    def test_who_takes_it(self):
        for awake_, taken in ((True, True), (False, False), (None, False)):
            there = Asked({"api/ping": {"siboot": True, "front": False, "pid": os.getpid() + 1, "awake": awake_}})
            self.assertEqual(main.task_taker(there.running) is not None, taken, awake_)

    def test_the_page_says_so(self):
        siboot = app_mod.App()
        page = web.Web(siboot, main.free_port(None), "k" * 32, lambda: None)
        page.start()
        self.addCleanup(page.stop)
        running = main.Running(page.port, page.key)
        self.assertIs(running.ask("api/ping")["awake"], False)
        self.patch(awake, "on", lambda: True)
        self.assertIs(running.ask("api/ping")["awake"], True)


if __name__ == "__main__":
    unittest.main()
