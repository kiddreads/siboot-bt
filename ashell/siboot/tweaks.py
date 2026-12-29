"""Puts tweaks into an app before it's signed (SideInstaller's
`TweakInjector`, after Feather's `TweakHandler`): each library is copied into
the app's Frameworks folder, and the app's executable made to load it.

A tweak comes as a .dylib, as a .deb package, or as a .framework in a .zip (a
page can't be handed a folder; the Files app's Compress makes one). A
package's tweak libraries (`Library/MobileSubstrate/DynamicLibraries`,
rootless or not) are loaded, and its other libraries and frameworks only come
along for them to use.

Tweaks hook with Substrate, which isn't on an iPhone that isn't jailbroken.
ElleKit, which offers the same functions (and libhooker's), is added as
`CydiaSubstrate.framework` for those that need it: SideInstaller's build of it
(scripts/build-ellekit.sh there), `assets/CydiaSubstrate`. The jailbreak paths
tweaks look for it at, and for libraries that came along, are pointed inside
the app."""

import io
import pkgutil
import plistlib
import zipfile

from . import deb
from .sign import bundle, codesign, macho

ELLEKIT = "CydiaSubstrate.framework"
SUBSTRATE = "@rpath/CydiaSubstrate.framework/CydiaSubstrate"
SUBSTRATE_LIBRARIES = ("libsubstrate.dylib", "libellekit.dylib", "libhooker.dylib")
# The paths tweaks load Substrate (or ElleKit, or libhooker) from, on rootful and rootless jailbreaks.
SUBSTRATE_PATHS = {SUBSTRATE} | {"@rpath/" + n for n in SUBSTRATE_LIBRARIES} | {
    root + p for root in ("", "/var/jb") for p in ["/Library/Frameworks/CydiaSubstrate.framework/CydiaSubstrate"] +
    ["/usr/lib/" + n for n in SUBSTRATE_LIBRARIES]}
# Where a package keeps the libraries it has the app load.
TWEAK_FOLDERS = ("Library/MobileSubstrate/DynamicLibraries", "usr/lib/TweakInject")
KINDS = (".deb", ".dylib", ".zip")


class TweakError(bundle.BundleError):
    pass


class Item:
    """A library or a folder a tweak brings: `files` by their path in it, a
    library's own bytes under ""."""

    def __init__(self, name, files):
        self.name, self.files = name, files
        self.binary = "" if "" in files else self._executable()

    def _executable(self):
        """A framework's Mach-O, as its Info.plist names it, or by its own name."""
        try:
            name = plistlib.loads(self.files.get("Info.plist", b"")).get("CFBundleExecutable")
        except Exception:
            name = None
        name = name if isinstance(name, str) else self.name.rsplit(".", 1)[0]
        return name if name in self.files else None

    def path(self):
        """Its Mach-O's path under Frameworks/, as what loads it names it."""
        return None if self.binary is None else self.name + ("/" + self.binary if self.binary else "")


class Contents:
    """`load`: libraries the app is made to load; `libraries`: ones they use,
    copied in but not loaded; `bundles`: resource folders, copied to the
    app's root, where Feather puts them."""

    def __init__(self):
        self.load, self.libraries, self.bundles = [], [], []


def _in(files, folder, kind):
    """What's directly in `folder` and named `*.kind`: an Item each, by name."""
    found, prefix = {}, folder + "/" if folder else ""
    for path, data in files.items():
        if path.startswith(prefix):
            top, _, rest = path[len(prefix):].partition("/")
            if top.lower().endswith("." + kind) and not top.startswith("."):
                found.setdefault(top, {})[rest] = data
    return [Item(name, found[name]) for name in sorted(found)]


def _bundles(files, folder):
    """Every .bundle under `folder`, not looking inside one."""
    found = {}
    for path, data in files.items():
        if path.startswith(folder + "/"):
            parts = path[len(folder) + 1:].split("/")
            at = next((i for i, p in enumerate(parts[:-1]) if p.endswith(".bundle")), None)
            if at is not None:
                found.setdefault(parts[at], {})["/".join(parts[at + 1:])] = data
    return [Item(name, found[name]) for name in sorted(found)]


def _package(files):
    found = Contents()
    # Rootful packages install at /, rootless ones under /var/jb.
    for root in ("", "var/jb/"):
        for folder in TWEAK_FOLDERS:
            found.load += [i for i in _in(files, root + folder, "dylib") if i.binary == ""]
        found.libraries += [i for i in _in(files, root + "Library/Frameworks", "framework") if i.name != ELLEKIT]
        found.libraries += [i for i in _in(files, root + "usr/lib", "dylib")
                            if i.binary == "" and i.name not in SUBSTRATE_LIBRARIES]
        found.bundles += _bundles(files, root + "Library/Application Support")
    if not found.load:      # a package of frameworks alone is loaded as it is
        found.load = [i for i in found.libraries if i.name.lower().endswith(".framework")]
        found.libraries = [i for i in found.libraries if i not in found.load]
    return found


def _archive(data):
    """A .zip's frameworks and libraries, wherever they are in it."""
    files = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                name = info.filename.strip("/")
                if info.is_dir() or ".." in name.split("/") or bundle.macos_leftover(z, info) or \
                        name.rsplit("/", 1)[-1] == ".DS_Store" or info.external_attr >> 16 & 0o170000 == 0o120000:
                    continue
                files[name] = z.read(info)
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, NotImplementedError) as e:
        raise deb.DebError("it can't be read (%s)" % e)
    found = Contents()
    folders = sorted({"/".join(p.split("/")[:-1]) for p in files} | {""}, key=lambda f: (f.count("/"), f))
    for folder in folders + sorted({f.rsplit("/", 1)[0] for f in folders if "/" in f}):
        if any(part.lower().endswith((".framework", ".bundle")) for part in folder.split("/")):
            continue
        for item in _in(files, folder, "framework") + [i for i in _in(files, folder, "dylib") if i.binary == ""]:
            if item.name not in [i.name for i in found.load] and item.name != ELLEKIT:
                found.load.append(item)
        found.bundles += [i for i in _in(files, folder, "bundle") if i.name not in [b.name for b in found.bundles]]
    return found


def contents(name, data):
    """What the tweak file `name` holds, by what it is: a .deb, a .zip, or a
    library."""
    try:
        if data.startswith(deb.MAGIC):
            found = _package(deb.files(data))
        elif data.startswith(b"PK\x03\x04"):
            found = _archive(data)
        elif codesign.is_macho(data):
            found = Contents()
            found.load = [Item(name if name.lower().endswith(".dylib") else name + ".dylib", {"": data})]
        else:
            raise TweakError("%s isn't a .deb, a .dylib or a zipped .framework." % name)
    except deb.DebError as e:
        raise TweakError("Couldn't unpack %s: %s." % (name, e))
    if not [i for i in found.load if i.binary is not None]:
        raise TweakError("%s has no tweak library in it." % name)
    return found


def _jailbreak(path):
    """Whether `path` is one only a jailbroken iPhone has."""
    return path.startswith(("/var/jb/", "/Library/", "/usr/lib/TweakInject/", "/usr/local/"))


def _inside(path):
    """What `path` would be called in Frameworks/: "X.framework/X" for a
    framework, the file's name for a library."""
    parts = path.split("/")
    return "/".join(parts[-2:] if len(parts) > 1 and parts[-2].endswith(".framework") else parts[-1:])


def _arm64(item):
    """An item's Mach-O, its arm64 slice alone."""
    data = macho.arm64(item.files[item.binary])
    if data is None:
        raise TweakError("%s isn't built for this iPhone (arm64)." % item.name)
    return data


def summary(name, data):
    """What a tweak does to an app, for the page: the libraries it has the
    app load, how many more it brings, whether it needs ElleKit, and the
    jailbreak libraries it loads that it doesn't bring."""
    found = contents(name, data)
    items = [i for i in found.load + found.libraries if i.binary is not None]
    brought, needs, missing = {i.path() for i in items}, False, set()
    for item in items:
        for path in macho.dylibs(codesign.head_of(_arm64(item))):
            if path in SUBSTRATE_PATHS:
                needs = True
            elif _jailbreak(path) and _inside(path) not in brought:
                missing.add(path.rsplit("/", 1)[-1])
    return {"loads": [i.name for i in found.load], "libraries": len(found.libraries), "substrate": needs,
            "missing": sorted(missing)}


def inject(ipa, main, tweaks, into_extensions):
    """Copies `tweaks` ([(name, bytes)]) into the app `main` of `ipa` and makes
    it load them; its extensions too with `into_extensions`. What it did, for
    the log."""
    if not tweaks:
        return []
    frameworks, done, loads, binaries = main.dir + "/Frameworks/", [], [], []

    def place(item, folder):
        ipa.remove(folder + item.name)
        for path, body in item.files.items():
            its = path == item.binary
            if codesign.is_macho(body):
                body = _arm64(item) if its else macho.arm64(body) or body
            ipa.put(folder + item.name + ("/" + path if path else ""), body, 0o755 if its else 0o644)

    for name, data in tweaks:
        found = contents(name, data)
        for item in found.load + found.libraries:
            place(item, frameworks)
            if item.binary is not None:
                binaries.append(frameworks + item.path())
                if item in found.load:
                    loads.append(item.path())
        for item in found.bundles:
            place(item, main.dir + "/")
        done.append("added tweak %s" % name)

    # Jailbreak paths become paths inside the app.
    needs = []
    for binary in dict.fromkeys(binaries):
        its = binary.rsplit("/", 1)[-1]
        moved = []

        def inside(path):
            if path in SUBSTRATE_PATHS:
                needs.append(path)
                new = SUBSTRATE
            elif _jailbreak(path) or path.startswith(("@rpath/", "/usr/lib/")):
                if frameworks + _inside(path) not in ipa.files:
                    if _jailbreak(path):
                        done.append("%s loads %s, which no tweak added" % (its, path))
                    return None
                new = "@rpath/" + _inside(path)
            else:
                return None
            if new != path:
                moved.append(path)
            return new

        ipa.change_binary(binary, repoint=inside)
        if moved:
            done.append("%s now finds %s inside the app" % (its, ", ".join(moved)))
    if needs:
        if any(p.startswith(frameworks + ELLEKIT + "/") for p in ipa.files):
            done.append("kept the app's own " + ELLEKIT)
        else:
            add_ellekit(ipa, frameworks + ELLEKIT)
            done.append("added ElleKit as " + ELLEKIT)

    # The app loads them, last in its load order.
    loads = ["@rpath/" + p for p in dict.fromkeys(loads)]
    ipa.change_binary(main.dir + "/" + main.executable, rpath="@executable_path/Frameworks", add=loads)
    done.append("%s loads %s" % (main.executable, ", ".join(p[len("@rpath/"):] for p in loads)))
    if into_extensions:
        count = 0
        for b in ipa.bundles():
            if b.kind == bundle.EXTENSION and b.dir.startswith((main.dir + "/PlugIns/", main.dir + "/Extensions/")):
                ipa.change_binary(b.dir + "/" + b.executable, rpath="@executable_path/../../Frameworks", add=loads)
                count += 1
        if count:
            done.append("%d extension%s load%s them too" % (count, "" if count == 1 else "s", "s" if count == 1 else ""))
    return done


def add_ellekit(ipa, folder):
    """ElleKit as a framework at `folder`, its license with it, which asks for
    that."""
    ipa.put(folder + "/CydiaSubstrate", pkgutil.get_data(__package__, "assets/CydiaSubstrate"), 0o755)
    ipa.put(folder + "/LICENSE.txt", pkgutil.get_data(__package__, "assets/ElleKit-LICENSE.txt"))
    ipa.put(folder + "/Info.plist", plistlib.dumps({
        "CFBundleDevelopmentRegion": "en", "CFBundleExecutable": "CydiaSubstrate",
        "CFBundleIdentifier": "com.evelyneee.ellekit", "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "CydiaSubstrate", "CFBundlePackageType": "FMWK", "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1", "MinimumOSVersion": "15.0"}))
