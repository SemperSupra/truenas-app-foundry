"""Concrete bounded runner-loopback callbacks for BCE's existing phase observer.

Compose with the separately admitted outer middleware RPC connection. No
connection bootstrap, credential discovery, lifecycle mutation, registry
registration, native authority or generic remote file/HTTP reader. A graph
download creates only the fixed filesystem.get read job. A single consumed
download URL is never retried. Actual guest identity and forwarded origin
must be independently established by the shared outer harness.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import re
import socket
import ssl
import threading
import time

import bce_native_consumer as bce
import bce_native_control_input as control
import bce_native_job_readback as jobs
import bce_native_observer as observer
import bce_native_provider_readback as native

GRAPH_PARAMS = ["filesystem.get", [native.GRAPH_PATH], "bce-synthetic-graph.json", False]
FIXED_READS = (
    ("system.version", []),
    ("core.get_methods", []),
    ("app.query", [[["id", "=", bce.APP]]]),
    ("app.config", [bce.APP]),
    ("app.image.query", [[["id", "=", bce.IMAGE_ID]]]),
    ("pool.dataset.query", [[["id", "=", bce.DATASET]],
        {"extra": {"retrieve_children": False, "retrieve_user_props": True}}]),
    ("filesystem.stat", [bce.MOUNT]),
    ("filesystem.stat", [bce.MOUNT + "/graph.json"]),
    ("filesystem.stat", [bce.MOUNT + "/password"]),
    ("filesystem.statfs", [bce.MOUNT]),
)
AUDIENCES = {
    "/healthz": ("anonymous",),
    "/api/v1/concepts": ("anonymous", "wrong_fixture", "fixture"),
    "/api/v1/capabilities": ("fixture",),
}
MAX_GRAPH_JOBS = 32
GRAPH_JOB_ORDER = {state: rank for rank, state in enumerate(jobs.ACTIVE)}


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            bce.require(key not in result, "duplicate API response key")
            result[key] = value
        return result

    def reject_constant(_):
        raise bce.ContractError("nonfinite API response")

    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=reject_constant)
        json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, UnicodeError, RecursionError):
        raise bce.ContractError("invalid bounded API JSON") from None
    bce.require(type(doc) is dict, "API response object required")
    return doc


def validate_tls_binding(context, peer_sha256):
    if context is None:
        bce.require(peer_sha256 is None, "TLS peer pin without TLS")
        return
    bce.require(isinstance(context, ssl.SSLContext) and
                context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True and
                type(peer_sha256) is str and re.fullmatch(r"[0-9a-f]{64}", peer_sha256)
                and peer_sha256 != "0"*64, "verified TLS context and external peer pin required")


def read_http(port, path, limit, timeout, *, tls_context=None, peer_sha256=None,
              authorization=None, statuses=(200,)):
    """Internal one-shot GET; callers bind endpoint, path and authority.

    An absolute monotonic deadline bounds this owned loopback connection,
    including a slowly arriving header/body. The watchdog interrupts only
    the original connected socket, and is joined before descriptors close.
    The outer harness still owns RPC cancellation and whole-capsule deadlines.
    """
    # The caller owns an independently established peer certificate identity
    # and serialized use of its trust configuration. A pin is not guest proof.
    validate_tls_binding(tls_context, peer_sha256)
    connection = (http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
                  if tls_context is None else
                  http.client.HTTPSConnection("127.0.0.1", port, timeout=timeout, context=tls_context))
    response = None
    owned_socket = None
    watchdog = None
    expired = threading.Event()
    deadline = time.monotonic() + timeout

    def remaining():
        seconds = deadline - time.monotonic()
        bce.require(seconds > 0 and not expired.is_set(), "scoped HTTP deadline exceeded")
        return seconds

    def interrupt():
        expired.set()
        try:
            # Base socket shutdown avoids mutating SSLSocket's TLS state
            # while the reader is active. Never close or look up a numeric fd.
            socket.socket.shutdown(owned_socket, socket.SHUT_RDWR)
        except OSError:
            pass

    try:
        # Fixed numeric IPv4 address, no DNS, proxy or automatic reconnect.
        owned_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        owned_socket.settimeout(remaining())
        owned_socket.connect(("127.0.0.1", port))
        if tls_context is not None:
            owned_socket.settimeout(remaining())
            # Recheck mutable caller-owned context before and after the
            # handshake. Never send the single-use token until the actual
            # peer certificate is bound to the independently supplied pin.
            validate_tls_binding(tls_context, peer_sha256)
            owned_socket = tls_context.wrap_socket(owned_socket, server_hostname="127.0.0.1")
            validate_tls_binding(tls_context, peer_sha256)
            peer = owned_socket.getpeercert(binary_form=True)
            bce.require(type(peer) is bytes and 0 < len(peer) <= 65536 and
                        hmac.compare_digest(hashlib.sha256(peer).hexdigest(), peer_sha256),
                        "TLS peer identity mismatch")
        connection.sock = owned_socket
        owned_socket.settimeout(remaining())
        watchdog = threading.Timer(remaining(), interrupt)
        watchdog.daemon = True
        watchdog.start()
        headers = {"Accept-Encoding": "identity", "Connection": "close"}
        if authorization is not None:
            headers["Authorization"] = authorization
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        bce.require(response.status in statuses, "unexpected scoped HTTP status")
        # No redirect/proxy/cookie behavior. Refuse ambiguous lengths,
        # unsupported encodings and compressed responses.
        values = {}
        for key, value in response.getheaders():
            key = key.lower()
            if key in ("content-length", "transfer-encoding", "content-encoding", "content-type"):
                bce.require(key not in values, "ambiguous scoped HTTP header")
                values[key] = value
        length = values.get("content-length")
        transfer = values.get("transfer-encoding")
        bce.require(values.get("content-encoding", "identity").lower() == "identity" and
                    (transfer is None or transfer.lower() == "chunked") and
                    not (length is not None and transfer is not None), "unsupported scoped HTTP framing")
        if length is not None:
            bce.require(length.isascii() and length.isdecimal() and len(length) <= 10 and
                        int(length) <= limit, "oversized scoped HTTP body")
        body = response.read(limit + 1)
        bce.require(len(body) <= limit and
                    (length is None or len(body) == int(length)), "scoped HTTP body length mismatch")
        remaining()
        result = response.status, body, values.get("content-type", "")
    except Exception:
        # Never propagate URL/token, headers, body or arbitrary callback errors.
        if expired.is_set() or time.monotonic() >= deadline:
            raise bce.ContractError("scoped HTTP deadline exceeded; reconcile") from None
        raise bce.ContractError("scoped HTTP read refused") from None
    finally:
        # No watchdog may survive into another connection or descriptor
        # incarnation. HTTPConnection can relinquish a will-close response.
        if watchdog is not None:
            watchdog.cancel()
            watchdog.join()
        try:
            try:
                try:
                    if response is not None:
                        response.close()
                finally:
                    connection.close()
            finally:
                if owned_socket is not None:
                    owned_socket.close()
        except Exception:
            raise bce.ContractError("scoped HTTP close unavailable; reconcile") from None
    if expired.is_set() or time.monotonic() >= deadline:
        raise bce.ContractError("scoped HTTP deadline exceeded; reconcile")
    return result


class PhaseReadback:
    """Single-capsule, sequential observer callbacks; not an authority grant."""

    def __init__(self, *, rpc, middleware_port, service_port, middleware_tls_context=None,
                 middleware_peer_sha256=None, timeout_seconds=5, job_wait_seconds=15):
        bce.require(callable(rpc) and
                    all(type(p) is int and 1024 <= p <= 65535
                        for p in (middleware_port, service_port)) and
                    len({middleware_port, service_port, 15431}) == 3,
                    "distinct owned runner loopback forwards required")
        bce.require(type(timeout_seconds) is int and 1 <= timeout_seconds <= 10 and
                    type(job_wait_seconds) is int and 1 <= job_wait_seconds <= 30,
                    "bounded readback timeouts required")
        validate_tls_binding(middleware_tls_context, middleware_peer_sha256)
        self._rpc = rpc
        self._middleware_port = middleware_port
        self._service_port = service_port
        self._tls = middleware_tls_context
        self._peer_sha256 = middleware_peer_sha256
        self._timeout = timeout_seconds
        self._job_wait = job_wait_seconds
        self._pending = None
        self._seen = set()
        self._held = False

    def _invoke(self, method, params):
        # A caller-supplied synchronous RPC cannot be forcibly cancelled here.
        # Reject late results without resubmitting; outer executor must bound
        # the transport itself, including its response and cancellation.
        deadline = time.monotonic() + self._timeout
        try:
            result = self._rpc(method, params)
        except Exception:
            self._held = True
            raise bce.ContractError("scoped middleware readback unavailable; reconcile") from None
        if time.monotonic() >= deadline:
            self._held = True
            raise bce.ContractError("scoped middleware readback deadline exceeded; reconcile")
        return result

    def call(self, method, params):
        bce.require(not self._held, "readback occurrence held; reconcile")
        if method == "core.download":
            bce.require(jobs.same(params, GRAPH_PARAMS) and self._pending is None and
                        len(self._seen) < MAX_GRAPH_JOBS, "graph-only download job scope")
            # Consume the attempt before calling; an ambiguous response is held.
            self._held = True
            result = self._invoke(method, params)
            bce.require(isinstance(result, (list, tuple)) and len(result) == 2 and
                        type(result[0]) is int and result[0] > 0 and
                        isinstance(result[1], str), "graph job receipt malformed")
            jid, path = result
            prefix = "/_download/" + str(jid) + "?auth_token="
            bce.require(jid not in self._seen and path.startswith(prefix) and
                        native.DOWNLOAD_TOKEN.fullmatch(path[len(prefix):]),
                        "graph job receipt identity mismatch")
            self._seen.add(jid)
            self._pending = {"id": jid, "path": path, "preflight": False,
                             "consumed": False, "observed_state": None}
            self._held = False
            return result
        if method == "core.get_jobs":
            p = self._pending
            bce.require(p is not None and jobs.same(params, [[["id", "=", p["id"]]], {"get": True}]),
                        "unrelated job query refused")
            row = self._invoke(method, params)
            try:
                jobs.verify_graph_job(row, p["id"], terminal=False)
                state = row["state"]
                previous = p["observed_state"]
                # One job occurrence cannot move backwards through its
                # accepted states. A stale/conflicting readback is not a
                # retry invitation, even if a subsequent row says SUCCESS.
                bce.require(previous is None or
                            GRAPH_JOB_ORDER[state] >= GRAPH_JOB_ORDER[previous],
                            "graph job state regressed; reconcile")
                p["observed_state"] = state
            except bce.ContractError:
                self._held = True
                raise
            if not p["consumed"]:
                p["preflight"] = True
            return row
        bce.require(isinstance(method, str) and any(method == m and jobs.same(params, a)
                    for m, a in FIXED_READS), "middleware method/arguments outside phase read scope")
        return self._invoke(method, params)

    def fetch_download(self, path, limit):
        p = self._pending
        bce.require(not self._held and p is not None and p["preflight"] and not p["consumed"] and
                    path == p["path"] and type(limit) is int and 0 < limit <= observer.GRAPH_LIMIT,
                    "unbound or consumed graph download refused")
        p["consumed"] = True
        self._held = True
        status, body, _ = read_http(self._middleware_port, path, limit, self._timeout,
                                    tls_context=self._tls, peer_sha256=self._peer_sha256)
        self._held = False
        return status, body

    def wait_job(self, job):
        p = self._pending
        bce.require(not self._held and p is not None and p["consumed"] and
                    type(job) is int and job == p["id"], "unbound graph terminal query")
        deadline = time.monotonic() + self._job_wait
        while time.monotonic() < deadline:
            row = self.call("core.get_jobs", [[["id", "=", job]], {"get": True}])
            if time.monotonic() >= deadline:
                break
            if row["state"] == "SUCCESS":
                jobs.verify_graph_job(row, job, terminal=True)
                self._pending = None
                return row
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        self._held = True
        raise bce.ContractError("graph job terminal state not observed; reconcile")

    def get(self, path, audience):
        bce.require(not self._held and isinstance(path, str) and path in AUDIENCES and
                    audience in AUDIENCES[path], "BCE product HTTP path/audience refused")
        authorization = None
        if audience != "anonymous":
            password = (control.SYNTHETIC_PASSWORD if audience == "fixture"
                        else "wrong-" + control.SYNTHETIC_PASSWORD)
            authorization = "Basic " + base64.b64encode(("fixture-user:" + password).encode()).decode()
        try:
            status, body, content_type = read_http(self._service_port, path, observer.GRAPH_LIMIT,
                    self._timeout, authorization=authorization, statuses=(200, 401))
            if status == 401:
                return status, None
            bce.require(content_type.split(";", 1)[0].strip().lower() == "application/json",
                        "unexpected product API media type")
            return status, strict_json(body)
        except bce.ContractError:
            self._held = True
            raise
