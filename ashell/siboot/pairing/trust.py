"""Pairing with someone else's iPhone through its lockdownd, over Wi-Fi (Side
by Side, where that iPhone's address is known): it shows the Trust prompt a
computer gets, and what comes back is the lockdown record a computer would
have (device/lockdown.py opens a tunnel with it). As jkcoxson/idevice's
`LockdownClient::pair` and `ca::generate_certificates` do it (MIT), which
SideInstaller's Side by Side uses: one new key, a certificate of its own for
the host and its root alike, and one for the iPhone's key.

From iOS 27 on lockdownd pairs over USB alone: it resets the connection at the
first request, and the iPhone pairs from its Settings instead
(flow.run_theirs)."""

import base64
import plistlib
import socket
import time
import uuid

from .. import crypto, der, state
from ..device import lockdown
from ..log import line as log
from . import identity

TEN_YEARS = 3650 * 86400
SHA256_WITH_RSA, RSA = "1.2.840.113549.1.1.11", "1.2.840.113549.1.1.1"
COMMON_NAME, BASIC_CONSTRAINTS = "2.5.4.3", "2.5.29.19"
# What lockdownd answers while the pairing waits for its user, asked again
# each second: the prompt is up, or the iPhone is locked and it can't be.
PROMPTED, LOCKED = "PairingDialogResponsePending", "PasswordProtected"


class Declined(lockdown.LockdownError):
    """They tapped Don't Trust."""


def pem(label, content):
    text = base64.b64encode(content).decode()
    return ("-----BEGIN %s-----\n%s\n-----END %s-----\n" % (
        label, "\n".join(text[i:i + 64] for i in range(0, len(text), 64)), label)).encode()


def from_pem(data):
    """(its label, its content)."""
    lines = data.decode("ascii", "replace").strip().splitlines()
    if len(lines) < 3 or not lines[0].startswith("-----BEGIN "):
        raise lockdown.LockdownError("lockdownd gave a key that isn't one")
    return lines[0][11:].rstrip("-"), base64.b64decode("".join(lines[1:-1]))


def public_key(pkcs1):
    """A SubjectPublicKeyInfo around an RSAPublicKey."""
    return der.seq(der.seq(der.oid(RSA), der.null()), der.bits(pkcs1))


def certificate(key, public, common_name=""):
    """A certificate for `public` (a SubjectPublicKeyInfo) signed by `key`,
    as PEM: its own issuer, a CA, serial number 1, good for ten years."""
    name = der.seq(*([der.set_of(der.seq(der.oid(COMMON_NAME), der.utf8(common_name)))] if common_name else []))
    algorithm = der.seq(der.oid(SHA256_WITH_RSA), der.null())
    yes, now = der.tlv(0x01, b"\xff"), time.time()
    tbs = der.seq(der.ctx(0, der.integer(2)), der.integer(1), algorithm, name,
                  der.seq(der.utc_time(now - 60), der.utc_time(now + TEN_YEARS)), name, public,
                  der.ctx(3, der.seq(der.seq(der.oid(BASIC_CONSTRAINTS), yes, der.octets(der.seq(yes))))))
    return pem("CERTIFICATE", der.seq(tbs, algorithm, der.bits(crypto.rsa_sign_sha256(key, tbs))))


def system_buid():
    """The host's SystemBUID, the same in every record siboot makes."""
    kept = state.read_text("system-buid").strip()
    if not kept:
        kept = str(uuid.uuid4()).upper()
        state.write_private(state.path("system-buid"), kept)
    return kept


def pair(way, port, name, waiting, check):
    """A lockdown record of the iPhone `way` (lockdown.Dial) reaches, paired
    as the host `name`; a dictionary. `waiting(PROMPTED or LOCKED)` once
    their iPhone says so; `check()` before each time it's asked again, which
    raises when the user cancelled. Raises Declined, or another
    LockdownError when this lockdownd won't pair over a network.

    Each pairing has a HostID of its own: the record goes on in the app on
    their iPhone, and another under the same one would take its place."""
    conn = lockdown.Conn.dial(way, port)
    try:
        def ask(request):
            try:
                return conn.request(dict(request, Label=lockdown.LABEL))
            except (EOFError, ConnectionError) as e:
                raise lockdown.HungUp("lockdownd hung up (%s)" % (e or type(e).__name__)) from e
            except socket.timeout as e:
                raise lockdown.LockdownError("lockdownd didn't answer") from e

        def value(key, kind):
            reply = ask({"Request": "GetValue", "Key": key})
            if not isinstance(reply.get("Value"), kind):
                raise lockdown.LockdownError("lockdownd gave no %s (%s)" % (key, reply.get("Error")))
            return reply["Value"]

        theirs, mac = value("DevicePublicKey", bytes), value("WiFiAddress", str)
        label, content = from_pem(theirs)
        key = crypto.rsa_generate()
        host = certificate(key, public_key(crypto.rsa_public_pkcs1(key)))
        record = {"DevicePublicKey": theirs, "HostCertificate": host, "RootCertificate": host,
                  "DeviceCertificate": certificate(key, public_key(content) if label.startswith("RSA") else content,
                                                   "Device"),
                  "HostID": str(uuid.uuid4()).upper(), "SystemBUID": system_buid(), "WiFiMACAddress": mac}
        # Without the private keys: the request goes over the network as it is.
        request = {"Request": "Pair", "HostName": name, "PairRecord": dict(record), "ProtocolVersion": "2",
                   "PairingOptions": {"ExtendedPairingErrors": True}}
        said = None
        while True:
            check()
            reply = ask(request)
            error = reply.get("Error")
            if error in (PROMPTED, LOCKED):
                if error != said:
                    log("trust: %s" % ("their iPhone shows its Trust prompt" if error == PROMPTED else
                                       "their iPhone is locked"))
                    waiting(error)
                    said = error
                time.sleep(1)
                continue
            if error == "UserDeniedPairing":
                raise Declined("they tapped Don't Trust")
            if error:
                raise lockdown.LockdownError("lockdownd refused to pair: %s" % error)
            break
        private = pem("PRIVATE KEY", crypto.rsa_to_der(key))
        record.update(HostPrivateKey=private, RootPrivateKey=private)
        if isinstance(reply.get("EscrowBag"), bytes):
            record["EscrowBag"] = reply["EscrowBag"]
        return record
    finally:
        conn.close()


def as_record(record, name):
    """What `pair` gave as the PairingRecord a tunnel opens with, and apps
    are handed as an imported file called `name`."""
    return identity.PairingRecord(None, identity.Peer(), lockdown=record, imported=name,
                                  raw=plistlib.dumps(record, fmt=plistlib.FMT_XML))
