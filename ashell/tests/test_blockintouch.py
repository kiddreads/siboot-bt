"""Blockintouch: recognised in an IPA and set up when it's signed."""

import plistlib
import struct
import unittest

import helpers  # noqa: F401  (a scratch home, before siboot is imported)
import test_owncert as oc
from helpers import macho
from test_tools import Case
from siboot import blockintouch
from siboot.sign import codesign

LIB = blockintouch.LIBRARY


def with_stack(size):
    """The test Mach-O with an LC_MAIN that asks for `size` bytes of stack."""
    d = bytearray(macho(0x8000))
    struct.pack_into("<II", d, 16, 3, 152 + 72 + 24)
    struct.pack_into("<IIQQ", d, 32 + 152 + 72, blockintouch.LC_MAIN, 24, 0x1000, size)
    return bytes(d)


def files(stack=blockintouch.STACK, library=True, identifier=blockintouch.BUNDLE_ID):
    info = plistlib.dumps({"CFBundleIdentifier": identifier, "CFBundleExecutable": "B",
                           "CFBundleName": blockintouch.NAME, "CFBundleShortVersionString": "1.0"})
    out = [("Payload/A.app/Info.plist", info, 0o644), ("Payload/A.app/B", with_stack(stack), 0o755)]
    if library:
        out.append(("Payload/A.app/" + LIB, macho(0x8000), 0o755))
    return out


def with_entitlements(wanted):
    """The test Mach-O with a signature at its end that asks for `wanted`, as
    Blockintouch's build signs it ad hoc."""
    xml = codesign._blob(codesign.CSMAGIC_ENTITLEMENTS, plistlib.dumps(wanted))
    blob = codesign.superblob([(codesign.SLOT_ENTITLEMENTS, xml)])
    d = bytearray(with_stack(blockintouch.STACK))
    at = len(d)
    struct.pack_into("<II", d, 16, 4, 152 + 72 + 24 + 16)
    struct.pack_into("<IIII", d, 32 + 152 + 72 + 24, codesign.LC_CODE_SIGNATURE, 16, at, len(blob))
    struct.pack_into("<Q", d, 184 + 48, at + len(blob) - 0x8000)      # __LINKEDIT runs to the end
    return bytes(d) + blob


class Signed(Case):
    sign = oc.Signing.sign

    def rights(self, data):
        return oc.Signing.rights(data)

    def test_a_wildcard_keeps_it_under_the_profiles_prefix(self):
        done, out = self.sign(oc.pair(), files())
        self.assertEqual(done.bundle_id, blockintouch.BUNDLE_ID)
        self.assertEqual(done.blockintouch[0], blockintouch.BANNER)
        schemes = plistlib.loads(out["Info.plist"])["CFBundleURLTypes"][0]["CFBundleURLSchemes"]
        self.assertEqual(schemes, [blockintouch.SCHEME])
        self.assertIn("Main thread stack: 64 MB, kept.", done.blockintouch)
        self.assertIn("libhorizon_ios.dylib: signed.", done.blockintouch)
        self.assertNotIn(blockintouch.INCREASED_MEMORY, self.rights(out["B"]), "nothing the profile lacks")

    def test_one_app_id_takes_it(self):
        granted = {blockintouch.INCREASED_MEMORY: True, "get-task-allow": True}
        done, out = self.sign(oc.pair(app_id="PREFIX1234.com.ann.one", entitlements=granted), files())
        self.assertEqual(done.bundle_id, "com.ann.one")
        self.assertEqual(plistlib.loads(out["Info.plist"])["CFBundleIdentifier"], "com.ann.one")
        self.assertIs(self.rights(out["B"])[blockintouch.INCREASED_MEMORY], True)
        self.assertIn("Granted: Increased Memory Limit, get-task-allow (debugging and JIT).", done.blockintouch)

    def test_says_what_the_build_lacks(self):
        done, _ = self.sign(oc.pair(), files(stack=0, library=False))
        warnings = [t for t in done.blockintouch if t.startswith("Warning:")]
        self.assertEqual(len(warnings), 2)

    def test_its_keychain_groups_get_the_team(self):
        groups = ["BLOCKINTCH.com.blockintouch.launcher", "BLOCKINTCH.com.blockintouch.minecraft.1", "OTHERTEAM1.x"]
        built = with_entitlements({"keychain-access-groups": groups})
        ipa = [(n, built if n == "Payload/A.app/B" else d, m) for n, d, m in files()]
        for allowed in (["PREFIX1234.*"], ["PREFIX1234.com.ann.one"]):
            with self.subTest(allowed):
                pair = oc.pair(app_id="PREFIX1234.*", entitlements={"keychain-access-groups": allowed})
                _, out = self.sign(pair, ipa)
                self.assertEqual(self.rights(out["B"])["keychain-access-groups"],
                                 ["PREFIX1234.com.blockintouch.launcher", "PREFIX1234.com.blockintouch.minecraft.1"]
                                 if allowed == ["PREFIX1234.*"] else allowed)

    def test_another_app_is_left_alone(self):
        other = [(n, d.replace(b"Blockintouch", b"Somethingelse"), m)
                 for n, d, m in files(identifier="com.example.other")]
        done, out = self.sign(oc.pair(), other)
        self.assertEqual(done.blockintouch, [])
        self.assertNotIn("CFBundleURLTypes", plistlib.loads(out["Info.plist"]))


if __name__ == "__main__":
    unittest.main()
