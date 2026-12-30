"""The commands for Shortcuts besides `refresh` and `openjit` (main.py): what
SideInstaller's Shortcuts actions do (AppsShortcuts, DeviceShortcuts,
LocationShortcuts.swift).

    siboot apps                     the sideloaded apps, soonest to expire first
    siboot install APP [nightly]    installs one of the Install tab's
    siboot install FILE | LINK      installs an .ipa
    siboot location                 where the location is set
    siboot location PLACE | reset
    siboot places                   the saved places
    siboot places add NAME PLACE
    siboot places remove NAME
    siboot route FILE [SPEED]       moves along the way in a file
    siboot route [from PLACE] to PLACE [walk | cycle | drive]
    siboot route stop
    siboot pairing save [FOLDER] | import FILE | apps
    siboot devmode                  shows Developer Mode in Settings
    siboot loopback                 on or off
    siboot certificate [empty]      exports the certificate as .p12

A PLACE is a saved place's name, coordinates as maps copy them, or anything
the map's search finds. Each command is done by the siboot that runs
(main.task_taker) or else here, without the page, as `refresh` is. Two can't
be: an install stops to ask what only the page shows, and an iPhone keeps a
location only while siboot goes on telling it. With no siboot running, both
open it, as SideInstaller's Install App opens the app. From Execute Long
Command, which has no window, a location is held by the command itself: it
goes on until `siboot location reset`, or until the page says so."""

import base64
import os
import time

from . import catalog, certexport, location, main, maps, routes
from .log import line as log

APPS = {"sideinstaller": catalog.SIDEINSTALLER, "sidestore": catalog.SIDESTORE, "livecontainer": catalog.LIVECONTAINER,
        "madeira": catalog.MADEIRA, "altstore": catalog.ALTSTORE}
OWN = "This iPhone is using its own location."


class Usage(Exception):
    """Not a command siboot knows: its usage is shown."""


class Refused(Exception):
    """Why a command can't be done, before any siboot was asked."""


def run(argv, folder, there):
    """The command's exit status. `folder`: where it was typed, for the files
    it names. `there`: the siboot that takes its task, if one does."""
    try:
        return KNOWN[argv[0]](argv[1:], folder, there)
    except Usage:
        main.say(main.USAGE)
        return 2
    except Refused as why:
        main.say(str(why))
        return 1


def _file(words, folder):
    """The file a command names: from where it was typed, its name in one
    word or, unquoted, in several."""
    path = os.path.join(folder, os.path.expanduser(" ".join(words)))
    if not os.path.isfile(path):
        raise Refused("There's no file %s." % path)
    return path


# ------------------------------------------------------------------- places

def place(text, failing):
    """(coordinates, its name) of what a command calls a place."""
    text = text.strip()
    at = routes.coordinate(text)
    if at:
        return list(at), ""
    for p in location.saved():
        if p["name"].casefold() == text.casefold():
            return p["at"], p["name"]
    try:
        found = maps.search(text)
    except maps.MapError as why:
        raise Refused("%s: %s" % (failing, str(why)[:1].lower() + str(why)[1:]))
    if not found:
        raise Refused("%s: there's no saved place called %s, and the map knows none." % (failing, text))
    return found[0]["at"], ", ".join(filter(None, (found[0]["name"], found[0]["where"])))


def _held(request, failing, there):
    """A location the iPhone has to be told again and again: by the siboot
    that runs, by one opened for it, or by the command itself where a
    Shortcut runs it with no window."""
    request = dict(request, action="location")
    if there:
        return main.run_there(there, request, failing)
    if main.shortcut.brief:
        raise Refused("%s: siboot has to go on running for it. In the shortcut, set %s to yes." % (
            failing, main.OPEN_THE_APP))
    if main.shortcut.away:
        return main.run_here("location", location.TITLE, lambda x: x.location.ask(request), failing, _hold)
    return main.open_with("tools/location", lambda running: main.run_there(running, request, failing))


def _hold(app):
    """Goes on until the iPhone has its own location back. siboot's address
    answers meanwhile, as if its page were open: the next command finds this
    one there, and so does the page when siboot is typed."""
    app.headless = False
    with main.answering(app) as over:
        at = app.location.at
        while at and not over.wait(1):
            main.shortcut.report({"title": "Location set to %s" % routes.shown(at)})
            at = app.location.at
    ended = app.snapshot()["task"]
    if ended and ended["error"]:
        main.say(ended["error"])


def where(words, folder, there):
    failing = "Can't set the location"
    if not words:
        held = (_state(there, failing)["location"] if there else {}).get("at")
        named = next((p["name"] for p in location.saved() if held and tuple(p["at"]) == tuple(held)), "")
        main.say(OWN if not held else routes.shown(tuple(held)) + (" (%s)" % named if named else ""))
        return 0
    if words == ["reset"]:
        if there:
            return main.run_there(there, {"action": "location", "do": "reset"}, "Can't reset the location")
        main.say(OWN)
        return 0
    at, name = place(" ".join(words), failing)
    return _held({"do": "set", "at": at, "name": name}, failing, there)


def places(words, folder, there):
    failing = "Can't save the place"
    # The one that runs keeps its own list on the page.
    kept = None if there else location.Location(None)
    if not words:
        for p in location.saved():
            main.say("%s: %s" % (p["name"], routes.shown(tuple(p["at"]))))
        return 0
    if words[0] == "add" and len(words) > 2:
        at, _ = place(" ".join(words[2:]), failing)
        if there:
            return main.run_there(there, {"action": "location", "do": "place_save", "name": words[1], "at": at}, failing,
                                  "Saved %s." % words[1])
        kept.save_place(words[1], at)
        main.say("Saved %s." % words[1])
        return 0
    if words[0] == "remove" and len(words) > 1:
        name = " ".join(words[1:])
        found = next((p for p in location.saved() if p["name"].casefold() == name.casefold()), None)
        if found is None:
            raise Refused("There's no saved place called %s." % name)
        if there:
            return main.run_there(there, {"action": "location", "do": "place_delete", "id": found["id"]},
                                  "Can't remove the place", "Removed %s." % found["name"])
        kept.delete_place(found["id"])
        main.say("Removed %s." % found["name"])
        return 0
    raise Usage


def route(words, folder, there):
    failing = "Can't play the route"
    if not words:
        raise Usage
    if words == ["stop"]:
        if there:
            return main.run_there(there, {"action": "location", "do": "stop"}, "Can't stop the route",
                                  "Route stopped. This iPhone stays where it got to.")
        raise Refused("No route is playing.")
    pace = words[-1].lower() if len(words) > 1 and words[-1].lower() in (*routes.PACES, routes.RECORDED) else ""
    words = words[:-1] if pace else words
    if words[0] in ("from", "to"):
        if "to" not in words[:-1] or pace == routes.RECORDED:
            raise Usage
        i = words.index("to")
        to, name = place(" ".join(words[i + 1:]), failing)
        request = {"do": "travel", "at": to, "name": name, "mode": pace or routes.WALK}
        if i:
            if i == 1:
                raise Usage
            request["start"], request["start_name"] = place(" ".join(words[1:i]), failing)
        elif not (there and _state(there, failing)["location"]["at"]):
            raise Refused("%s: set a location first, or say where it starts: siboot route from PLACE to PLACE." % failing)
        return _held(request, failing, there)
    path = _file(words, folder)
    with open(path, "rb") as f:
        data = f.read()
    return _held({"do": "file", "name": os.path.basename(path), "data": base64.b64encode(data).decode(), "speed": pace},
                 failing, there)


# --------------------------------------------------------------------- apps

def _state(there, failing):
    s = there.ask("api/state?command", timeout=8)
    if s is None:
        raise Refused("%s: siboot didn't answer." % failing)
    return s


def listed(s):
    """The apps as siboot read them, one a line."""
    now = time.time()
    lines = []
    for a in s.get("apps") or []:
        left = (a["expires"] - now) / 86400
        days = "no profile" if not a["expires"] else "expired" if left <= 0 else \
            "less than a day left" if left < 1 else "%d day%s left" % (left, "" if int(left) == 1 else "s")
        lines.append("%s: %s (%s)" % (a["name"], days, a["bundle_id"]))
    return "\n".join(lines) or "No sideloaded apps."


def apps(words, folder, there):
    failing = "Can't read the apps"
    if words:
        raise Usage
    if there:
        return main.run_there(there, {"action": "apps"}, failing, listed)
    return main.run_here("apps", "Reading the iPhone", lambda x: x.load_apps(), failing, said=listed)


def install(words, folder, there):
    if not words:
        raise Usage
    build = APPS.get(words[0].lower())
    if build:
        if len(words) > 2 or words[1:] not in ([], ["nightly"], ["stable"]):
            raise Usage
        nightly = words[1:] == ["nightly"]
        if nightly and catalog.NIGHTLY not in catalog.channels(build):
            raise Refused("%s has no nightly builds." % catalog.NAMES[build])
        failing = "Can't install %s" % catalog.NAMES[build]
        first = {"action": "choose", "build": build, "channel": catalog.NIGHTLY if nightly else catalog.STABLE}
    elif words[0].lower().startswith(("https://", "http://")) and len(words) == 1:
        failing, first = "Can't install the IPA", {"action": "custom_link", "url": words[0]}
    else:
        failing, first = "Can't install the IPA", {"action": "custom_file", "path": _file(words, folder)}

    def steps(running):
        """What a tap on Install does, once what it installs is there."""
        if build:
            reply = running.ask("api/action", first, timeout=8) or {}
            if reply.get("ok") is not True:
                raise Refused("%s: %s" % (failing, main.one_line(reply.get("message") or "siboot didn't answer.")))
        elif main.run_there(running, first, failing, "") != 0:
            return 1
        return main.run_there(running, {"action": "install"}, failing, what=main.the_install)

    if there:
        return steps(there)
    if main.shortcut.away:
        raise Refused("%s: siboot's page asks what an install needs. In the shortcut, set %s to yes." % (
            failing, main.OPEN_THE_APP))
    return main.open_with("install", steps)


# --------------------------------------------------------------- the iPhone

def _at_once(job, failing):
    """What takes no connection to the iPhone, with no siboot running."""
    from . import app as app_mod
    try:
        main.say(job(app_mod.App()))
    except (app_mod.Failure, OSError) as why:
        raise Refused("%s: %s" % (failing, app_mod.words(why)))
    return 0


def pairing(words, folder, there):
    if words[:1] == ["apps"] and len(words) == 1:
        failing = "Can't write the pairing file into your apps"
        if there:
            return main.run_there(there, {"action": "write_pairing"}, failing)
        return main.run_here("pairing", "Writing the pairing", lambda x: x.write_pairing(), failing)
    if words[:1] == ["save"]:
        to = os.path.join(folder, os.path.expanduser(" ".join(words[1:]) or "."))
        if not os.path.isdir(to):
            raise Refused("There's no folder %s." % to)

        def save(app):
            file = app.export_pairing()
            with open(os.path.join(to, file["name"]), "wb") as f:
                f.write(base64.b64decode(file["data"]))
            log("pairing: saved by a command as %s" % file["name"])
            return ("Saved %s. Whoever has it can install apps on this iPhone and read their data: delete it once "
                    "you've used it." % file["name"])

        return _at_once(save, "Can't save the pairing file")
    if words[:1] == ["import"] and len(words) > 1:
        path = _file(words[1:], folder)
        with open(path, "rb") as f:
            request = {"action": "import_pairing", "name": os.path.basename(path),
                       "data": base64.b64encode(f.read()).decode()}
        failing = "Can't import the pairing file"
        if there:
            return main.run_there(there, request, failing)
        return _at_once(lambda app: app.import_pairing(request["name"], request["data"]), failing)
    raise Usage


def devmode(words, folder, there):
    if words:
        raise Usage
    failing = "Can't show Developer Mode"
    if there:
        return main.run_there(there, {"action": "developer_mode"}, failing)
    return main.run_here("pairing", "Developer Mode", lambda x: x.developer_mode(False), failing)


def loopback(words, folder, there):
    if words:
        raise Usage
    failing = "Can't tell"
    if there:
        # Answered at once, with no task to follow.
        reply = there.ask("api/action", {"action": "check", "now": True}, timeout=8) or {}
        main.say("on" if reply.get("on") is True else "off")
        return 0
    return main.run_here("pairing", "Loopback", lambda x: "on" if x.backup_on(tries=3) else "off", failing)


def certificate(words, folder, there):
    if words not in ([], ["empty"]):
        raise Usage
    failing, empty = "Can't export the certificate", bool(words)
    if there:
        code = main.run_there(there, {"action": "export_bundle", "empty": empty}, failing)
    else:
        code = main.run_here("certs", "Export certificate", lambda x: x.export_bundle(empty), failing)
    if code == 0:
        # Said here, not in the task's answer, which the log keeps.
        main.say(certexport.password_line())
        main.say(certexport.WARNING)
    return code


KNOWN = {"certificate": certificate, "apps": apps, "install": install, "location": where, "places": places, "route": route, "pairing": pairing,
         "devmode": devmode, "loopback": loopback}
