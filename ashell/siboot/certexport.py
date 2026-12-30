"""Tools › Certificates › Export certificate (.p12), and `siboot certificate`:
the Apple ID team's signing certificate and key for another signer
(LiveContainer, AltSign, Blockintouch, siboot's own Settings › Signing),
written where the Files app shows it:

    siboot-certificate.p12    the certificate, its key and Apple's chain
    siboot.mobileprovision    an App ID's profile, when the team has one
    siboot-certificate.txt    the password and team ID
    siboot-certificate.zip    those files in one, as owncert.py takes them

The password is in the .txt and on screen, never in the log."""

import io
import os
import secrets
import zipfile

from . import der, install, state
from .apple import portal as portal_mod
from .log import line as log
from .sign import bundle, p12

P12, PROFILE = "siboot-certificate.p12", "siboot.mobileprovision"
NOTES, ZIP = "siboot-certificate.txt", "siboot-certificate.zip"
WARNING = ("On a free account, what this certificate signs lasts 7 days. Keep these files private: anyone with them "
           "can sign apps as you.")

# 256 short words: four of them and two digits are about 39 bits, and typed with no shift key.
WORDS = """acorn alley amber anchor apple apron arrow aspen atlas attic badge bagel baker bamboo banjo barn basil basket
beach beard berry bike birch bird biscuit blanket bloom board boat bonus book boot bottle branch brass bread
breeze brick bridge broom brush bucket bugle bulb bunny butter button cabin cable cactus cake camel camp canal
candle canoe canvas canyon carpet carrot cart castle cedar cello chalk chart cheese cherry chess chime cider
cinder circle city clam clay cliff clock cloud clover coast cobalt cocoa coconut coin comet compass copper
coral cork corn cotton couch cove crab crane crater crayon creek cricket crown cube cup curtain daisy dance
dawn deer delta denim desert diary dock dolphin donkey door dove dragon drum duck dune eagle earth easel echo
elbow elm ember engine fable falcon farm fawn feather fence fern ferry fiddle field fig finch fire fish flag
flame flask flint flute foam fog forest fork fossil fox frame frog frost fruit galaxy garden garlic gate gecko
gem ginger giraffe glacier glass globe glove goat gold goose grain grape grass gravel grove guitar gull hammer
harbor harp hat hawk hazel hedge helmet heron hill honey hood hook horn horse hotel house iris island ivory
ivy jacket jade jam jar jelly jewel jungle kayak kettle key kite kitten kiwi koala ladder lake lamb lamp
lantern lark leaf lemon lever light lilac lily lime linen lion lizard llama lobster lodge log lotus magnet
mango maple marble meadow melon mesa meteor mint mitten moon moose moss muffin nest nickel north nutmeg oak
oasis""".split()


def password():
    return "-".join(secrets.choice(WORDS) for _ in range(4)) + "-%02d" % secrets.randbelow(100)


def profile(portal, team, cert):
    """A profile that lists `cert`: a wildcard App ID's when the team has one,
    else its newest App ID's. None when it has no App ID, or Apple won't."""
    try:
        apps = sorted(portal.app_ids(team), key=lambda a: (not a.identifier.endswith("*"), -a.expires))
        for app in apps[:3]:
            data = portal.profile(team, app)
            if cert.der in (bundle.profile_plist(data).get("DeveloperCertificates") or []):
                return data
    except (portal_mod.PortalError, bundle.BundleError) as e:
        log("certs: no provisioning profile for the export: %s" % e)
    return None


def _notes(team, secret, expires, has_profile):
    files = [P12] + ([PROFILE] if has_profile else [])
    said = ["siboot certificate",
            "",
            "Team ID: %s" % team,
            "Password: %s" % secret if secret else "No password: leave the field empty.",
            "Files: %s" % ", ".join(files)]
    if expires:
        said.append("The certificate itself is valid until %s." % install.date(expires))
    if not has_profile:
        said.append("No provisioning profile: install an app with siboot, then export again.")
    return "\n".join(said + ["", WARNING, ""])


def write(team, cert, data, empty=False):
    """Writes the files for `cert` (portal.DevCert) of the team `team`, with
    the profile `data` (or None). The password, "" with `empty`."""
    secret = "" if empty else password()
    archive = p12.pkcs12(cert.der, cert.key, secret, "siboot", install.chain(cert.der))
    try:
        expires = der.cert_info(cert.der).not_after
    except ValueError:
        expires = 0
    files = [(P12, archive)] + ([(PROFILE, data)] if data else [])
    files.append((NOTES, _notes(team, secret, expires, bool(data)).encode()))
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files:
            z.writestr(name, content)
    folder = state.exports()
    if not data:
        # An earlier export's profile may be another team's, or list another certificate.
        try:
            os.remove(os.path.join(folder, PROFILE))
        except OSError:
            pass
    for name, content in files + [(ZIP, zipped.getvalue())]:
        state.write_private(os.path.join(folder, name), content)
    log("certs: exported the certificate (…%s) for team %s, %s a provisioning profile" % (
        cert.serial[-6:], team, "with" if data else "without"))
    return secret


def password_line():
    """What the last export's notes say of its password, for the terminal."""
    try:
        with open(os.path.join(state.exports(), NOTES), encoding="utf-8") as f:
            return next((l.rstrip("\n") for l in f if l.startswith(("Password: ", "No password"))), "")
    except OSError:
        return ""
