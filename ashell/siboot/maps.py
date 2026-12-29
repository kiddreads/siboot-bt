"""The map of Tools › Location, and finding places on it.

The map's pictures are OpenStreetMap's (tile.openstreetmap.org, whose rules
are at operations.osmfoundation.org/policies/tiles). siboot fetches them for
the page, since they ask an app to say who it is, which a page can't, and to
keep each picture for as long as they say. The page asks only for what it
shows.

Places are found with Photon (photon.komoot.io), over the same map: one
request when the user searches, never while they type, and one for the name of
a stop they add.

Both are free as long as they're used fairly."""

import json
import os
import threading
import time
import urllib.parse

from . import REPOSITORY, VERSION, http, state
from .log import line as log

TILES = "https://tile.openstreetmap.org/%d/%d/%d.png"
PLACES = "https://photon.komoot.io/"
DEEPEST = 19                # the closest the pictures go
WEEK = 7 * 86400            # s a picture is kept when the server doesn't say
KEPT = 40 << 20             # bytes of pictures kept at most
REST = 5                    # s without asking again after the server couldn't be reached

_lock = threading.Lock()
_asking = {}                # a picture that's on its way: its key, and the lock its other askers wait on
_client = None
_unreachable = 0.0          # when the server last couldn't be reached
_written = 0                # pictures kept since the folder was last looked through


class MapError(Exception):
    pass


def client(timeout):
    """A client that says it's siboot, as these servers ask of an app."""
    return http.Client(timeout=timeout, user_agent="siboot/%s (+https://github.com/%s)" % (VERSION, REPOSITORY))


# ------------------------------------------------------------------ pictures

def _folder():
    return state.path("map")


def _read(path):
    """(until when it's good, the server's tag for it, the picture) of one
    that's kept."""
    try:
        with open(path, "rb") as f:
            head = json.loads(f.readline())
            return float(head["until"]), str(head["tag"]), f.read()
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0, "", b""


def _good_for(headers):
    """For how many seconds the server says a picture is good."""
    for part in (headers.get("Cache-Control") or "").split(","):
        name, _, value = part.strip().partition("=")
        if name.lower() == "max-age":
            try:
                return max(int(value) - int(headers.get("Age") or 0), 3600)
            except ValueError:
                break
    return WEEK


def _keep(path, until, tag, picture):
    global _written
    try:
        state.write_private(path, json.dumps({"until": until, "tag": tag}).encode() + b"\n" + picture)
    except OSError as e:
        log("map: a picture wasn't kept: %s" % e)
        return
    with _lock:
        _written += 1
        if _written % 100 != 1:
            return
    # Now and then: the ones not asked for the longest go first.
    listed = []
    for name in os.listdir(_folder()):
        try:
            s = os.stat(os.path.join(_folder(), name))
            listed.append((s.st_mtime, s.st_size, name))
        except OSError:
            pass
    over = sum(size for _, size, _ in listed) - KEPT
    for _, size, name in sorted(listed):
        if over <= 0:
            break
        try:
            os.remove(os.path.join(_folder(), name))
        except OSError:
            pass
        over -= size


def tile(z, x, y):
    """A picture of the map: (its PNG, for how many seconds it's good)."""
    global _client, _unreachable
    if not (0 <= z <= DEEPEST and 0 <= x < 1 << z and 0 <= y < 1 << z):
        raise MapError("there's no such picture")
    key = (z, x, y)
    path = os.path.join(_folder(), "%d-%d-%d" % key)
    with _lock:
        mine = _asking.setdefault(key, threading.Lock())
        _client = _client or client(20)
    try:
        with mine:
            until, tag, picture = _read(path)
            now = time.time()
            if picture and now < until:
                return picture, int(until - now)
            try:
                if time.monotonic() - _unreachable < REST and _unreachable:
                    raise http.HttpError("the map's server couldn't be reached")
                r = _client.get(TILES % key, headers={"If-None-Match": tag} if picture and tag else {})
                body = r.read()
            except http.HttpError as e:
                _unreachable = time.monotonic()
                if picture:
                    return picture, 60          # an old one is better than none
                raise MapError(str(e)) from e
            if r.status == 304 and picture:
                body = picture
            elif not r.ok or not body.startswith(b"\x89PNG"):
                log("map: %d-%d-%d: HTTP %d" % (*key, r.status))
                if picture:
                    return picture, 60
                raise MapError("the map's server answered HTTP %d" % r.status)
            good = _good_for(r.headers)
            _keep(path, now + good, r.headers.get("ETag") or tag, body)
            return body, good
    finally:
        with _lock:
            _asking.pop(key, None)


# -------------------------------------------------------------------- places

def _ask(what, **q):
    try:
        r = client(15).get(PLACES + what + "?" + urllib.parse.urlencode(q))
        if not r.ok:
            raise MapError("The search server is busy. Try again in a minute." if r.status == 429 else
                           "The search server couldn't look that up (HTTP %d)." % r.status)
        answer = r.json()
    except http.HttpError as e:
        raise MapError("siboot couldn't reach the search server (%s)." % e) from e
    found = []
    for one in (answer.get("features") if isinstance(answer, dict) else None) or ():
        try:
            longitude, latitude = one["geometry"]["coordinates"][:2]
            place = _described(one["properties"])
            if place[0]:
                found.append({"at": [float(latitude), float(longitude)], "name": place[0], "where": place[1]})
        except (KeyError, TypeError, ValueError):
            continue
    return found


def _described(p):
    """(name, where it is) of a place: an address is its street and number."""
    street = " ".join(str(p[k]) for k in ("street", "housenumber") if p.get(k))
    parts = [str(x) for x in (p.get("name"), street, p.get("city") or p.get("district") or p.get("county"),
                              p.get("state"), p.get("country")) if x]
    parts = list(dict.fromkeys(parts))          # Berlin's city and state are both Berlin
    return (parts[0], ", ".join(parts[1:])) if parts else ("", "")


def search(text):
    """Up to five places: [{"at", "name", "where"}], the likeliest first."""
    found = []
    for one in _ask("api/", q=text, limit=8, lang="en"):
        # A long street comes in pieces, each with the same words.
        if (one["name"], one["where"]) not in [(o["name"], o["where"]) for o in found]:
            found.append(one)
    return found[:5]


def name_of(latitude, longitude):
    """A short name for what's there, a place or an address; "" when there's
    none."""
    found = _ask("reverse", lat="%.6f" % latitude, lon="%.6f" % longitude, limit=1, lang="en")
    return found[0]["name"] if found else ""
