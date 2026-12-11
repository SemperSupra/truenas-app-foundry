#!/usr/bin/env python3
"""Public-only GARM TLS certificate parity: tested with disposable loopback TLS.

No TrueNAS, GARM controller API, site certificate, credential or private endpoint
is accessed. A PARITY result is NOT production authentication or release approval.
"""
from __future__ import annotations

import hashlib
import socket
import ssl
from pathlib import Path


PARITY = "TRUSTED_LOOPBACK_PARITY_NOT_TRUENAS"
DRIFT = "OBSERVED_CERTIFICATE_DRIFT"
UNKNOWN = "TLS_TRUST_OR_IDENTITY_UNVERIFIED"


def der_sha256(pem: bytes) -> str | None:
    if not isinstance(pem, bytes) or len(pem) > 65536 or not pem.strip():
        return None
    try:
        # Keep one certificate only; ambiguous bundles do not establish which
        # certificate was selected for the GARM listener.
        text = pem.decode("ascii").strip()
        if not text.startswith("-----BEGIN CERTIFICATE-----") or not text.endswith("-----END CERTIFICATE-----"):
            return None
        if text.count("-----BEGIN CERTIFICATE-----") != 1 or text.count("-----END CERTIFICATE-----") != 1:
            return None
        der = ssl.PEM_cert_to_DER_cert(text)
        if not der or not der.startswith(b"\x30"):
            return None
        return hashlib.sha256(der).hexdigest()
    except (ValueError, UnicodeError, ssl.SSLError):
        return None


def verified_peer_leaf(host: str, port: int, ca_pem: Path, hostname: str = "localhost") -> bytes | None:
    # Loopback-only: cannot be reused as a generic site scanner, private
    # hostname resolver or arbitrary network client.
    if host != "127.0.0.1" or not isinstance(port, int) or not 1 <= port <= 65535:
        return None
    if hostname != "localhost":
        return None
    try:
        context = ssl.create_default_context(cafile=str(ca_pem))
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        with socket.create_connection((host, port), timeout=3) as raw:
            with context.wrap_socket(raw, server_hostname=hostname) as tls:
                return tls.getpeercert(binary_form=True)
    except (OSError, ValueError, ssl.SSLError):
        return None


def classify(selected_pem: bytes, app_pem: bytes, verified_peer_der: bytes | None) -> str:
    selected = der_sha256(selected_pem)
    configured = der_sha256(app_pem)
    if not selected or not configured or not verified_peer_der or not verified_peer_der.startswith(b"\x30"):
        return UNKNOWN
    served = hashlib.sha256(verified_peer_der).hexdigest()
    if selected != configured or configured != served:
        return DRIFT
    return PARITY
