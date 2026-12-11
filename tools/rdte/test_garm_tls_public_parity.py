"""Real loopback TLS and synthetic certificate identity mismatch qualification."""
from __future__ import annotations

import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
from pathlib import Path
import unittest

from tools.rdte.garm_tls_public_parity import (
    PARITY, DRIFT, UNKNOWN, classify, der_sha256, verified_peer_leaf,
)


def openssl(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=30)


class PublicTLSParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("openssl"):
            raise unittest.SkipTest("OpenSSL command required for native loopback tests")
        cls.temp = tempfile.TemporaryDirectory(prefix="public-garm-tls-")
        cls.root = Path(cls.temp.name)
        cls.ca = cls.root / "ca.pem"
        cls.ca_key = cls.root / "ca.key"
        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=Public-CA-Only", "-addext",
                "basicConstraints=critical,CA:TRUE", "-keyout", str(cls.ca_key),
                "-out", str(cls.ca))
        cls.cert_a, cls.key_a = cls.issue("a", "localhost")
        cls.cert_b, cls.key_b = cls.issue("b", "localhost")
        cls.cert_wrong_name, cls.key_wrong_name = cls.issue("wrong", "foreign.invalid")
        cls.other_ca = cls.root / "untrusted-ca.pem"
        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", "/CN=Untrusted-Public-CA", "-addext",
                "basicConstraints=critical,CA:TRUE", "-keyout",
                str(cls.root / "other-ca.key"), "-out", str(cls.other_ca))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def issue(cls, name: str, san: str):
        cert = cls.root / (name + ".crt")
        key = cls.root / (name + ".key")
        csr = cls.root / (name + ".csr")
        ext = cls.root / (name + ".ext")
        ext.write_text("subjectAltName=DNS:" + san + "\nextendedKeyUsage=serverAuth\n")
        openssl("req", "-newkey", "rsa:2048", "-nodes",
                "-subj", "/CN=" + san, "-keyout", str(key), "-out", str(csr))
        openssl("x509", "-req", "-in", str(csr), "-CA", str(cls.ca),
                "-CAkey", str(cls.ca_key), "-CAcreateserial",
                "-out", str(cert), "-days", "1", "-sha256",
                "-extfile", str(ext))
        return cert, key

    def serve(self, cert: Path, key: Path, trusted: Path | None = None):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.settimeout(4)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))

        def accept_one():
            with listener:
                try:
                    sock, _ = listener.accept()
                    with sock:
                        with ctx.wrap_socket(sock, server_side=True) as secure:
                            secure.sendall(b"x")
                except (OSError, ssl.SSLError):
                    pass

        thread = threading.Thread(target=accept_one, daemon=True)
        thread.start()
        ca = trusted if trusted is not None else self.ca
        leaf = verified_peer_leaf("127.0.0.1", port, ca)
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive(), "loopback TLS server did not retire")
        return leaf

    def test_selected_app_and_trusted_served_equal(self):
        leaf = self.serve(self.cert_a, self.key_a)
        self.assertIsNotNone(leaf)
        pem = self.cert_a.read_bytes()
        self.assertEqual(classify(pem, pem, leaf), PARITY)

    def test_stale_selected_certificate_rejected(self):
        leaf = self.serve(self.cert_a, self.key_a)
        self.assertEqual(classify(self.cert_b.read_bytes(), self.cert_a.read_bytes(), leaf), DRIFT)

    def test_stale_app_config_rejected(self):
        leaf = self.serve(self.cert_a, self.key_a)
        self.assertEqual(classify(self.cert_a.read_bytes(), self.cert_b.read_bytes(), leaf), DRIFT)

    def test_stale_served_certificate_rejected(self):
        leaf = self.serve(self.cert_b, self.key_b)
        self.assertEqual(classify(self.cert_a.read_bytes(), self.cert_a.read_bytes(), leaf), DRIFT)

    def test_untrusted_root_rejected(self):
        leaf = self.serve(self.cert_a, self.key_a, trusted=self.other_ca)
        self.assertIsNone(leaf)
        self.assertEqual(classify(self.cert_a.read_bytes(), self.cert_a.read_bytes(), leaf), UNKNOWN)

    def test_wrong_san_fails_verified_handshake(self):
        leaf = self.serve(self.cert_wrong_name, self.key_wrong_name)
        self.assertIsNone(leaf)

    def test_foreign_host_rejected_without_connection(self):
        self.assertIsNone(verified_peer_leaf("192.0.2.8", 443, self.ca))

    def test_invalid_port_rejected(self):
        self.assertIsNone(verified_peer_leaf("127.0.0.1", 0, self.ca))

    def test_missing_selected_certificate_rejected(self):
        self.assertEqual(classify(b"", self.cert_a.read_bytes(), b"\x30\x01"), UNKNOWN)

    def test_multi_cert_bundle_rejected(self):
        both = self.cert_a.read_bytes() + self.cert_b.read_bytes()
        self.assertIsNone(der_sha256(both))

    def test_invalid_pem_rejected(self):
        self.assertIsNone(der_sha256(b"SYNTHETIC_SECRET_MUST_NOT_LEAK"))
        self.assertEqual(classify(b"SYNTHETIC_SECRET_MUST_NOT_LEAK",
                                  self.cert_a.read_bytes(), b"\x30\x01"), UNKNOWN)

    def test_certificate_with_non_whitespace_prefix_rejected(self):
        self.assertIsNone(der_sha256(b"SYNTHETIC_GARBAGE" + self.cert_a.read_bytes()))

    def test_valid_certificate_hash_is_der_not_pem(self):
        raw = self.cert_a.read_bytes()
        self.assertEqual(len(der_sha256(raw)), 64)
        self.assertEqual(der_sha256(raw), der_sha256(b"\n" + raw))

    def test_distinct_leafs_have_distinct_der_identity(self):
        self.assertNotEqual(der_sha256(self.cert_a.read_bytes()),
                            der_sha256(self.cert_b.read_bytes()))


if __name__ == "__main__":
    unittest.main()
