"""TLS policy regression tests, including a real in-memory TLS handshake."""
import configparser
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import unittest

import homefeed

ROOT = Path(__file__).resolve().parents[1]


class TLSStrictSettingsTests(unittest.TestCase):
    def settings(self, extra=""):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config"
            path.write_text("[mqtt]\nhost=broker.test\ntopics=home/feed\n"
                            "username=homefeed\npassword=demo\n" + extra + "\n[speech]\n")
            return homefeed.Settings(path)

    def test_strict_enabled_by_default_and_example(self):
        for settings in (self.settings(), homefeed.Settings(ROOT / "system/config.example")):
            self.assertTrue(settings.tls_strict)
        context = self.settings().tls_context()
        self.assertTrue(context.verify_flags & ssl.VERIFY_X509_STRICT)

    def test_compatibility_changes_only_strict_flag(self):
        default_flags = ssl.create_default_context().verify_flags
        for transport in ("tcp", "websockets"):
            settings = self.settings(f"transport={transport}\ntls_strict=false")
            with self.assertLogs("homefeed", level="WARNING") as logs:
                context = settings.tls_context()
            self.assertIn("tls_strict=false", logs.output[0])
            self.assertEqual(context.verify_flags, default_flags & ~ssl.VERIFY_X509_STRICT)
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_invalid_setting_rejected(self):
        with self.assertRaises((ValueError, configparser.Error)):
            self.settings("tls_strict=maybe")


@unittest.skipUnless(shutil.which("openssl") and ssl.OPENSSL_VERSION_INFO[0] >= 3,
                     "OpenSSL 3 and openssl CLI required for legacy CA regression")
class LegacyCAHandshakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        # A deliberately incomplete private CA: CA:TRUE but no Key Usage.
        (cls.root / "ca.cnf").write_text(
            "[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=ca_ext\n"
            "[dn]\nCN=Homefeed Test Legacy CA\n"
            "[ca_ext]\nbasicConstraints=critical,CA:TRUE\n"
            "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n")
        (cls.root / "server.ext").write_text(
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n"
            "subjectAltName=DNS:broker.test\n")
        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=cls.root, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                "-config", "ca.cnf", "-keyout", "ca.key", "-out", "ca.pem")
        openssl("req", "-new", "-newkey", "rsa:2048", "-nodes",
                "-subj", "/CN=broker.test", "-keyout", "server.key", "-out", "server.csr")
        openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                "-CAcreateserial", "-days", "2", "-extfile", "server.ext", "-out", "server.crt")
        cls.server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.server.load_cert_chain(cls.root / "server.crt", cls.root / "server.key")

    def context(self, strict, trusted=True):
        settings = homefeed.Settings(ROOT / "system/config.example")
        settings.ca = str(self.root / "ca.pem") if trusted else None
        settings.cert = settings.key = None
        settings.username = "homefeed"
        settings.password = "demo"
        settings.tls_strict = strict
        return settings.tls_context()

    def handshake(self, context, hostname="broker.test"):
        # Exchange actual TLS records, without starting a network listener.
        client_in, client_out = ssl.MemoryBIO(), ssl.MemoryBIO()
        server_in, server_out = ssl.MemoryBIO(), ssl.MemoryBIO()
        client = context.wrap_bio(client_in, client_out, server_hostname=hostname)
        server = self.server.wrap_bio(server_in, server_out, server_side=True)
        client_done = server_done = False
        for _ in range(20):
            if not client_done:
                try:
                    client.do_handshake()
                    client_done = True
                except ssl.SSLWantReadError:
                    pass
            if client_out.pending:
                server_in.write(client_out.read())
            if not server_done:
                try:
                    server.do_handshake()
                    server_done = True
                except ssl.SSLWantReadError:
                    pass
            if server_out.pending:
                client_in.write(server_out.read())
            if client_done and server_done:
                return
        self.fail("TLS handshake did not finish")

    def test_strict_rejects_ca_without_key_usage(self):
        with self.assertRaises(ssl.SSLCertVerificationError) as error:
            self.handshake(self.context(True))
        self.assertIn("key usage", str(error.exception).lower())

    def test_compatibility_accepts_legacy_ca(self):
        self.handshake(self.context(False))

    def test_compatibility_still_rejects_wrong_hostname(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.handshake(self.context(False), "not-broker.test")

    def test_compatibility_still_rejects_untrusted_ca(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.handshake(self.context(False, trusted=False))
