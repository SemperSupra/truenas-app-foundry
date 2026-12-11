#!/usr/bin/env python3
"""Read-only native SearXNG engine-off probe INSIDE disposable Docker fixture.

NOT a physical TrueNAS observation, native site admission or H1 egress witness.
"""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request


BASE = "http://127.0.0.1:8180"


def retrieve(path, *, timeout=4):
    request = urllib.request.Request(BASE + path)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(2 << 20)
    except urllib.error.HTTPError as error:
        return error.code, error.read(2 << 20)


def wait_ready():
    for _ in range(35):
        try:
            code, _ = retrieve("/healthz")
            if code == 200:
                print("SEARXNG_NATIVE_FIXTURE_HEALTH_PASS", flush=True)
                return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(1)
    raise RuntimeError("native SearXNG fixture failed readiness; do not promote")


def verify_effective_engine_roster():
    code, body = retrieve("/config")
    if code != 200:
        raise RuntimeError("native effective engine config unavailable")
    try:
        document = json.loads(body)
    except (ValueError, UnicodeDecodeError) as err:
        raise RuntimeError("native effective engine config not JSON") from err
    names = document.get("engines") if isinstance(document, dict) else None
    if type(names) is not list:
        raise RuntimeError("native engine roster missing or ambiguous")
    if names:
        # Do not expose engine names, URLs or settings from a future site.
        raise RuntimeError("native engine roster nonempty; engine-off admission denied")
    print("SEARXNG_NATIVE_FIXTURE_ZERO_EFFECTIVE_ENGINES_PASS", flush=True)


def verify_direct_search_off():
    path = "/search?" + urllib.parse.urlencode({"q": "fictional-engine-off", "format": "json"})
    code, body = retrieve(path)
    if code == 200:
        try:
            result = json.loads(body)
        except (ValueError, UnicodeDecodeError) as err:
            raise RuntimeError("search-success response not valid JSON") from err
        if not isinstance(result, dict) or result.get("results") != []:
            raise RuntimeError("native engine-off search produced nonempty/ambiguous results")
    elif code not in (400, 403, 422, 503):
        raise RuntimeError("engine-off search response unexpected; no result proof")
    print("SEARXNG_NATIVE_FIXTURE_SEARCH_NO_RESULTS_PASS", flush=True)


def verify_no_external_socket():
    try:
        sock = socket.create_connection(("1.1.1.1", 443), timeout=1.5)
    except (OSError, TimeoutError):
        print("SEARXNG_INTERNAL_DOCKER_NO_PUBLIC_TCP_PASS", flush=True)
        return
    else:
        sock.close()
        raise RuntimeError("public TCP escaped Docker-internal network")


def main():
    wait_ready()
    verify_effective_engine_roster()
    verify_direct_search_off()
    verify_no_external_socket()
    print("SEARXNG_PINNED_CATALOG_IMAGE_ENGINE_OFF_REFERENCE_PASS H0_NOT_RUN H1_NOT_RUN")


if __name__ == "__main__":
    main()
