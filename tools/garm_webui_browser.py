"""Run the fixed WebUI observation with the existing isolated-browser MCP image."""

import json
import os
from pathlib import Path
import re
import secrets
import select
import subprocess
import time


BROWSER_IMAGE = "mcr.microsoft.com/playwright/mcp@sha256:2dfc17e08e8db54678ec965ce9ffb4100be0aa68135774d761bac9035ceb6668"
ORIGIN = "https://127.0.0.1:8080"


def docker(*args):
    result = subprocess.run(["docker", *args], check=True, capture_output=True, text=True, timeout=15)
    return result.stdout.strip()


def state(name):
    return json.loads(docker("inspect", "--type", "container", name))[0]


def container_absent(container_id):
    if not re.fullmatch(r"[a-f0-9]{64}", container_id):
        raise ValueError("Invalid owned container identity")
    return not docker("container", "ls", "--all", "--quiet", "--no-trunc", "--filter", f"id={container_id}")


def browser_observation(controller_id, marker):
    name = marker + "-browser"
    command = [
        "docker", "run", "--interactive", "--init", "--name", name,
        "--network", f"container:{controller_id}", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--shm-size", "256m", BROWSER_IMAGE,
        "--headless", "--browser", "chromium", "--no-sandbox", "--isolated",
        "--ignore-https-errors", "--allowed-origins", ORIGIN,
    ]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    buffer = bytearray()

    def rpc(method, params=None, request_id=None, timeout=40):
        packet = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            packet["params"] = params
        if request_id is not None:
            packet["id"] = request_id
        process.stdin.write(json.dumps(packet).encode() + b"\n")
        process.stdin.flush()
        if request_id is None:
            return None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if b"\n" in buffer:
                line, _, remaining = buffer.partition(b"\n")
                buffer[:] = remaining
                response = json.loads(line)
                if response.get("id") == request_id:
                    if "error" in response:
                        raise ValueError(f"Isolated browser MCP {method} returned an error")
                    return response["result"]
                continue
            ready, _, _ = select.select([process.stdout], [], [], max(0, deadline - time.monotonic()))
            if not ready:
                break
            data = os.read(process.stdout.fileno(), 4096)
            if not data or len(buffer) + len(data) > 65536:
                break
            buffer.extend(data)
        raise ValueError(f"Isolated browser MCP {method} ended without a bounded response")

    browser_id = None
    try:
        rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "foundry-garm-rendered-witness", "version": "1"}}, 1)
        rpc("notifications/initialized")
        tools = {item["name"] for item in rpc("tools/list", request_id=2)["tools"]}
        runner = "browser_run_code_unsafe" if "browser_run_code_unsafe" in tools else "browser_run_code"
        if runner not in tools or "browser_snapshot" not in tools:
            raise ValueError("Pinned isolated browser is missing the fixed observation tools")
        snapshot = rpc("tools/call", {"name": "browser_snapshot", "arguments": {}}, 3)
        if snapshot.get("isError"):
            raise ValueError("Could not observe the initial isolated browser")
        browser = state(name)
        browser_id = browser["Id"]
        if browser["HostConfig"]["NetworkMode"] != f"container:{controller_id}":
            raise ValueError("Browser did not share the exact disposable controller network")
        source = Path(__file__).with_suffix(".js").read_text(encoding="utf-8")
        reply = rpc("tools/call", {"name": runner, "arguments": {"code": source.replace("__GARM_WITNESS__", marker)}}, 4, timeout=75)
        text = "\n".join(item["text"] for item in reply["content"] if item["type"] == "text")
        if reply.get("isError"):
            raise ValueError(f"Fixed browser observation failed: {text.splitlines()[0][:200]}")
        _, separator, result = text.partition("### Result")
        if not separator:
            raise ValueError("Isolated browser did not return a result")
        evidence, _ = json.JSONDecoder().raw_decode(result.lstrip())
        if evidence.get("schema") != "foundry.garm-rendered-webui.v1":
            raise ValueError("Invalid browser evidence schema")
    finally:
        removal = subprocess.run(["docker", "rm", "-f", browser_id or name], check=False,
                                 capture_output=True, timeout=15)
        process.wait(timeout=10)
        if browser_id and not container_absent(browser_id):
            raise ValueError("Owned isolated browser container remains after cleanup")
    evidence["browser_container_id"] = browser_id
    evidence["browser_container_absent"] = True
    evidence["browser_container_remove_exit"] = removal.returncode
    evidence["browser_image"] = BROWSER_IMAGE
    return evidence


def observe_controller(controller_id, controller_source):
    before = state(controller_id)
    if before["Id"] != controller_id or not before["State"]["Running"]:
        raise ValueError("The exact started GARM controller must be running before observation")
    ports = before["NetworkSettings"]["Ports"] or {}
    if before["HostConfig"]["NetworkMode"] != "none" or any(ports.values()):
        raise ValueError("Disposable controller must be network-none without published ports")
    label = before["Config"]["Labels"].get("io.sempersupra.garm.source-revision")
    if label != controller_source:
        raise ValueError("Running controller source label differs from the exact published source pin")
    marker = "foundry-garm-" + secrets.token_hex(8)
    evidence = browser_observation(controller_id, marker)
    after = state(controller_id)
    if not after["State"]["Running"]:
        raise ValueError("The exact GARM controller stopped during observation")
    if (after["Id"], after["Image"], after["State"]["Pid"], after["State"]["StartedAt"], after["RestartCount"]) != (
            controller_id, before["Image"], before["State"]["Pid"], before["State"]["StartedAt"], before["RestartCount"]):
        raise ValueError("Controller identity changed across the browser observation")
    logs = subprocess.run(["docker", "logs", "--tail", "250", controller_id], check=True,
                          capture_output=True, text=True, timeout=10)
    observed = {}
    for line in (logs.stdout + logs.stderr).splitlines():
        if line.lstrip().startswith("{"):
            record = json.loads(line)
        else:
            record = dict(re.findall(r'(\w+)=("[^"]*"|\S+)', line))
            record = {key: value.strip('"') for key, value in record.items()}
        agent = record.get("user_agent", "")
        if record.get("msg") == "access_log" and agent in {marker + "-normal", marker + "-fault", marker + "-auth"}:
            observed.setdefault((agent, record.get("uri")), []).append((record.get("method"), int(record["code"])))
    actual_status = evidence["normal"]["initialization_route_status"]
    expected = {(marker + "-normal", "/ui/"): [("GET", 200)],
                (marker + "-normal", "/api/v1/login"): [("GET", actual_status)],
                (marker + "-normal", "/api/v1/controller"): [("GET", 409)],
                (marker + "-fault", "/ui/"): [("GET", 200)]}
    if any(observed.get(key) != value for key, value in expected.items()):
        raise ValueError("Controller access witnesses did not match the same-instance browser requests")
    if any(agent == marker + "-fault" and path.startswith("/api/") for agent, path in observed):
        raise ValueError("Controller observed an API request from the failed-bootstrap browser")
    authenticated = evidence["authenticated"]
    agent = marker + "-auth"
    routes = {
        "first_run_status": ("POST", "/api/v1/first-run"),
        "unauthenticated_read_status": ("GET", "/api/v1/controller?foundry_observation=before-login"),
        "browser_login_status": ("POST", "/api/v1/auth/login"),
        "authenticated_read_status": ("GET", "/api/v1/controller?foundry_observation=after-login"),
    }
    authenticated["native_witness_fields"] = [field for field, (method, path) in routes.items()
        if field in authenticated and observed.get((agent, path)) == [(method, authenticated[field])]]
    non_read_routes = sorted(path for (sender, path), events in observed.items()
                             for method, _ in events if sender == agent and method != "GET")
    authenticated["native_mutations_match_fixture_prefix"] = non_read_routes == ["/api/v1/auth/login", "/api/v1/first-run"]
    if evidence["authentication"] == "AUTHENTICATED_READ_ONLY_OBSERVED" and (
            len(authenticated["native_witness_fields"]) != len(routes) or
            not authenticated["native_mutations_match_fixture_prefix"]):
        evidence["authentication"] = "AUTHENTICATED_READ_ONLY_NOT_CORRELATED"
    evidence.update(controller_id=controller_id, controller_image_config=before["Image"],
                    controller_source=label, controller_stable=True, native_access_witnesses=len(expected),
                    browser_initialization_request_logged=True)
    return evidence
