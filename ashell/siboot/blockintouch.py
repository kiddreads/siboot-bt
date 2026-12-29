"""Blockintouch (added by siboot-bt): knows the app when an IPA holds it, and
sets signing up for it.

* Its identifier is kept where what signs it allows that, else it's the
  profile's App ID.
* The memory entitlements and get-task-allow come from the provisioning
  profile: iOS refuses an app claiming more than its profile grants, so
  nothing is added that isn't in it. What's missing is said.
* The 64 MB main-thread stack is in the Mach-O, linked into the app; signing
  leaves it, and it's read here to say so.
* Frameworks/libhorizon_ios.dylib is signed with every other library.
* The blockintouch:// URL scheme stays (put back if it was taken out)."""

import struct

from .sign import codesign, macho

BUNDLE_ID = "com.blockintouch.app"
NAME = "Blockintouch"
SCHEME = "blockintouch"
LIBRARY = "Frameworks/libhorizon_ios.dylib"
STACK = 0x4000000                       # project.yml: -Wl,-stack_size,0x4000000
LC_MAIN = 0x80000028

BANNER = "Blockintouch detected, applying Blockintouch profile"
INCREASED_MEMORY = "com.apple.developer.kernel.increased-memory-limit"
EXTENDED_ADDRESSING = "com.apple.developer.kernel.extended-virtual-addressing"
DEBUGGING = "get-task-allow"
WANTED = ((INCREASED_MEMORY, "Increased Memory Limit"), (EXTENDED_ADDRESSING, "Extended Virtual Addressing"),
          (DEBUGGING, "get-task-allow (debugging and JIT)"))


def is_blockintouch(info):
    """Whether an app's Info.plist is Blockintouch's."""
    return isinstance(info, dict) and (info.get("CFBundleIdentifier") == BUNDLE_ID
                                       or NAME in (info.get("CFBundleName"), info.get("CFBundleDisplayName")))


def identifier(own, original):
    """What it's signed as with a certificate of the user's own (owncert.Pair):
    its identifier where the profile's App ID allows that (a wildcard puts one
    outside it under itself), else the profile's App ID."""
    return own.identifier(original) if own.wildcard else own.pattern


def url_types(info):
    """CFBundleURLTypes with the blockintouch scheme put back, or None when
    it's there already."""
    listed = info.get("CFBundleURLTypes")
    listed = [t for t in listed if isinstance(t, dict)] if isinstance(listed, list) else []
    for t in listed:
        schemes = t.get("CFBundleURLSchemes")
        if isinstance(schemes, list) and SCHEME in schemes:
            return None
    return listed + [{"CFBundleURLName": "com.blockintouch.url", "CFBundleURLSchemes": [SCHEME]}]


def stack_size(data):
    """The main thread's stack a Mach-O asks for (LC_MAIN), from the file or
    its first bytes; 0 when it asks for none or can't be read."""
    try:
        head = codesign.first_slice(data)
    except codesign.SignError:
        return 0
    for cmd, c in macho.commands(head):
        if cmd == LC_MAIN and len(c) >= 24:
            return struct.unpack_from("<Q", c, 16)[0]
    return 0


def summary(original_id, new_id, entitlements, stack, library, scheme_added, signed_with_own):
    """What was set up for it, one line each. `entitlements`: what it's signed
    with; `stack`, `library`: what the app holds."""
    out = [BANNER]
    if new_id == original_id:
        out.append("Identifier: %s, as it is." % new_id)
    else:
        out.append("Identifier: %s becomes %s, to match what signs it." % (original_id, new_id))
    granted = [name for key, name in WANTED if entitlements.get(key) is True]
    missing = [name for key, name in WANTED if entitlements.get(key) is not True]
    if granted:
        out.append("Granted: %s." % ", ".join(granted))
    if missing:
        hint = ""
        if any(entitlements.get(key) is not True for key in (INCREASED_MEMORY, EXTENDED_ADDRESSING)):
            hint = (" To get the memory ones, turn them on for the App ID in your developer account, download the "
                    "profile again and import it." if signed_with_own else
                    " Apple's profile for this Apple ID doesn't include them.")
        out.append("Not granted by the profile: %s.%s" % (", ".join(missing), hint))
    out.append("Main thread stack: %d MB, kept." % (stack >> 20) if stack >= STACK else
               "Warning: this build doesn't ask for the 64 MB main thread stack, so Horizon may crash.")
    out.append("libhorizon_ios.dylib: signed." if library else
               "Warning: this build has no libhorizon_ios.dylib, so Horizon can't run.")
    out.append("URL scheme blockintouch: put back." if scheme_added else "URL scheme blockintouch: kept.")
    return out
