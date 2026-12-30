"""Tools › Certificates › Export certificate (.p12): the files written, and the
.p12 opened again with p12.open_all. A generated key and self-signed
certificate; no Apple ID, no device."""

import datetime
import os
import plistlib
import sys
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.hazmat.primitives.serialization import pkcs12  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

import helpers  # noqa: E402,F401  (a scratch SIBOOT_HOME)
from siboot import certexport, crypto, install, log, owncert, state  # noqa: E402
from siboot.apple import portal  # noqa: E402
from siboot.sign import p12  # noqa: E402

TEAM = "ABCDE12345"


def identity():
    made = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Apple Development: Test"),
                      x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, TEAM)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(made.public_key()).serial_number(
        x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(
        now + datetime.timedelta(days=7)).sign(made, hashes.SHA256())
    key = crypto.rsa_from_der(made.private_bytes(serialization.Encoding.DER,
                                                 serialization.PrivateFormat.TraditionalOpenSSL,
                                                 serialization.NoEncryption()))
    return cert.public_bytes(serialization.Encoding.DER), key


CERT, KEY = identity()
ISSUER, _ = identity()


def profile(cert):
    return plistlib.dumps({"Name": "Test", "TeamIdentifier": [TEAM], "DeveloperCertificates": [cert],
                           "ProvisionedDevices": ["00008140-0011223344556677"], "Platform": ["iOS"],
                           "Entitlements": {"application-identifier": TEAM + ".*", "get-task-allow": True},
                           "ExpirationDate": datetime.datetime(2099, 1, 1)})


def read(name):
    with open(os.path.join(state.exports(), name), "rb") as f:
        return f.read()


class Export(unittest.TestCase):
    def test_p12_opens_again_with_its_chain(self):
        for password in ("", certexport.password()):
            with self.subTest(empty=not password):
                data = p12.pkcs12(CERT, KEY, password, "siboot", [ISSUER])
                cert, key, others = p12.open_all(data, password)
                self.assertEqual((cert, others), (CERT, [ISSUER]))
                self.assertEqual(crypto.rsa_to_der(key), crypto.rsa_to_der(KEY))
                their_key, their_cert, their_others = pkcs12.load_key_and_certificates(data, password.encode())
                self.assertEqual(their_cert.public_bytes(serialization.Encoding.DER), CERT)
                self.assertEqual(len(their_others), 1)
                with self.assertRaises(p12.WrongPassword):
                    p12.open_all(data, "wrong")

    def test_the_files(self):
        dev = portal.DevCert(CERT, KEY, "0123456789", "M")
        for empty in (False, True):
            with self.subTest(empty=empty), mock.patch.object(install, "chain", lambda c: [CERT]):
                secret = certexport.write(TEAM, dev, profile(CERT), empty)
                self.assertEqual(secret == "", empty)
                self.assertEqual(p12.open_all(read(certexport.P12), secret)[0], CERT)
                self.assertIn(TEAM, read(certexport.NOTES).decode())
                self.assertEqual(certexport.password_line().startswith("No password"), empty)
                with zipfile.ZipFile(os.path.join(state.exports(), certexport.ZIP)) as z:
                    self.assertEqual(sorted(z.namelist()),
                                     sorted([certexport.P12, certexport.PROFILE, certexport.NOTES]))
                # Settings › Signing takes the zip, finding the password in its .txt.
                archive, prof, passwords = owncert.from_zip(read(certexport.ZIP))
                self.assertEqual(passwords, [secret] if secret else [])
                self.assertEqual(owncert.inspect(archive, passwords + [""], prof).cert, CERT)
                if secret:
                    self.assertNotIn(secret, "\n".join(log.recent()))
        with mock.patch.object(install, "chain", lambda c: []):
            certexport.write(TEAM, dev, None)
        self.assertFalse(os.path.exists(os.path.join(state.exports(), certexport.PROFILE)))

    def test_the_password(self):
        self.assertEqual(len(certexport.WORDS), len(set(certexport.WORDS)))
        self.assertGreaterEqual(len(certexport.WORDS), 256)
        self.assertRegex(certexport.password(), r"^([a-z]+-){4}\d\d$")


if __name__ == "__main__":
    unittest.main()
