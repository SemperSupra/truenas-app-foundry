"""BCE product-scoped native readback binding for the existing Foundry harness.

Pinned TrueNAS middleware 244b717370fe35fb9eefc3096acfbc25f12b57b6:
app.query active_workloads and app.image.query fields, core.download job
contract, and filesystem.get. No credentials, connection bootstrap, general
file reader, native mutation, provider registration, or guest launch.
Only the outer reviewed harness may supply admitted guest callbacks.
The native API exposes Config.Image, mount Mode and image inventory; these
do not establish the running container's actual Image ID or rootfs/UID.
"""
from __future__ import annotations

import re
import bce_native_consumer as bce
import bce_native_observer as observer
import bce_native_job_readback as job_readback

GRAPH_PATH = bce.MOUNT + "/graph.json"
MIDDLEWARE = "244b717370fe35fb9eefc3096acfbc25f12b57b6"
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
DOWNLOAD_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,256}")


def graph_reader(call, fetch_download, wait_job):
    """Bind the existing same-origin download and job wait to one synthetic file.

    fetch_download must use the already owned middleware origin, never follow
    redirects, cap streaming reads, and redact URL/token from errors/logs.
    wait_job must independently observe the submitted job's terminal state.
    No token or raw graph content enters the returned phase receipt.
    """
    def read(path, limit):
        bce.require(path == GRAPH_PATH and type(limit) is int and
                    0 < limit <= observer.GRAPH_LIMIT, "graph-only download scope")
        try:
            result = call("core.download", ["filesystem.get", [GRAPH_PATH],
                                           "bce-synthetic-graph.json", False])
            bce.require(isinstance(result, (list, tuple)) and len(result) == 2,
                        "malformed download job")
            job_id, relative = result
            bce.require(type(job_id) is int and job_id > 0 and isinstance(relative, str),
                        "malformed download job identity")
            prefix = "/_download/" + str(job_id) + "?auth_token="
            bce.require(relative.startswith(prefix) and
                        DOWNLOAD_TOKEN.fullmatch(relative[len(prefix):]),
                        "unexpected download URL")
            before = call("core.get_jobs", [[["id", "=", job_id]], {"get": True}])
            job_readback.verify_graph_job(before, job_id, terminal=False)
            status, data = fetch_download(relative, limit)
            bce.require(type(status) is int and status == 200 and
                        type(data) is bytes and 0 < len(data) <= limit,
                        "bounded graph download failed")
            row = wait_job(job_id)
            job_readback.verify_graph_job(row, job_id, terminal=True)
            return data
        except Exception:
            # Callback errors can contain the single-use token; never propagate.
            raise bce.ContractError("graph-only download not independently verified") from None
    return read


def realized_workload(call, expected_state, guest_ref):
    """Observe actual API-shaped inventory; do not infer missing runtime fields."""
    bce.require(expected_state in {"ABSENT", "STOPPED", "RUNNING"}, "unknown app state")
    bce.require(isinstance(guest_ref, str) and bce.GUEST_REF.fullmatch(guest_ref),
                "immutable guest reference required")
    rows = call("app.query", [[[ "id", "=", bce.APP ]]])
    bce.require(isinstance(rows, list) and len(rows) <= 1, "ambiguous native app")
    if expected_state == "ABSENT":
        bce.require(not rows, "app unexpectedly present")
        return {"present": False, "state": "ABSENT", "active_workloads": 0}
    bce.require(len(rows) == 1 and isinstance(rows[0], dict), "native app missing")
    row = rows[0]
    bce.require(row.get("id") == row.get("name") == bce.APP and
                row.get("custom_app") is True and row.get("state") == expected_state,
                "native app origin/state drift")
    work = row.get("active_workloads")
    bce.require(isinstance(work, dict) and type(work.get("containers")) is int,
                "native workload shape missing")
    details = work.get("container_details")
    if expected_state == "STOPPED":
        bce.require(work["containers"] == 0 and details == [] and work.get("volumes") == [] and
                    work.get("used_ports") == [] and work.get("images") == [],
                    "stopped workload not empty")
        return {"present": True, "state": "STOPPED", "active_workloads": 0,
                "custom_app": True}
    bce.require(work["containers"] == 1 and isinstance(details, list) and len(details) == 1 and
                isinstance(details[0], dict), "expected exactly one native container")
    container = details[0]
    container_id = container.get("id")
    bce.require(isinstance(container_id, str) and CONTAINER_ID.fullmatch(container_id) and
                container.get("service_name") == bce.SERVICE and
                container.get("state") == "running" and container.get("image") == guest_ref and
                work.get("images") == [guest_ref], "running service/reference drift")
    expected = [
        {"source": bce.MOUNT + "/password", "destination": bce.AUTH_FILE,
         "mode": "ro", "type": "bind"},
        {"source": bce.MOUNT + "/graph.json", "destination": bce.GRAPH_FILE,
         "mode": "ro", "type": "bind"},
    ]
    for mounts in (container.get("volume_mounts"), work.get("volumes")):
        bce.require(isinstance(mounts, list) and len(mounts) == 2 and
                    all(isinstance(m, dict) for m in mounts) and
                    all(m in mounts for m in expected), "realized read-only mount drift")
    expected_ports = [{"container_port": 3086, "protocol": "tcp",
                       "host_ports": [{"host_ip": "0.0.0.0", "host_port": 18088}]}]
    bce.require(observer.json_identity(container.get("port_config")) ==
                observer.json_identity(expected_ports) ==
                observer.json_identity(work.get("used_ports")), "guest published port drift")
    images = call("app.image.query", [[[ "id", "=", bce.IMAGE_ID ]]])
    bce.require(isinstance(images, list) and len(images) == 1 and
                isinstance(images[0], dict), "exact native image inventory missing")
    image = images[0]
    digests = image.get("repo_digests")
    bce.require(image.get("id") == bce.IMAGE_ID and isinstance(digests, list) and
                guest_ref in digests, "native image manifest/config binding drift")
    return {"present": True, "state": "RUNNING", "active_workloads": 1,
            "custom_app": True, "container_id": container_id,
            "image_inventory_id": image["id"], "image_reference": guest_ref,
            "mount_modes_observed": "EXACT_RO", "guest_ports_observed": "EXACT_IPV4",
            "running_container_config_id": "NOT_EXPOSED_BY_APP_QUERY",
            "runtime_rootfs_uid": "NOT_EXPOSED_BY_APP_QUERY"}


def collect_native_phase(call, fetch_download, wait_job, get, operation_observation, *,
                         phase, image_receipt, expected_graph, session_identity,
                         observation_id, baseline=None):
    """Use actual native API bindings at the existing phase-observer boundary.

    The caller still owns exclusive session authority, operation provenance,
    guest-local transport and the final independently observed cleanup.
    """
    bce.require(phase in observer.PHASES, "unsupported observation phase")
    state, _ = observer.PHASES[phase]
    graph_sha, _ = observer.graph_expectation(expected_graph)
    bce.guest_fixture(image_receipt, graph_sha, 1)
    guest_ref = image_receipt["guest_ref"]
    before = realized_workload(call, state, guest_ref)
    result = observer.collect_phase(
        call, graph_reader(call, fetch_download, wait_job), get,
        phase=phase, image_receipt=image_receipt, expected_graph=expected_graph,
        session_identity=session_identity, observation_id=observation_id, baseline=baseline)
    after = realized_workload(call, state, guest_ref)
    bce.require(before == after, "native workload changed during phase observation")
    target = call("system.version", [])
    bce.require(target in (bce.TARGET, "TrueNAS-" + bce.TARGET), "native target drift")
    methods = call("core.get_methods", [])
    bce.require(isinstance(methods, (dict, list)) and all(
        isinstance(m, str) and m for m in methods), "native method inventory missing")
    # core.get_methods is private in pinned source; availability is witnessed by
    # its actual authenticated callback, not fabricated public visibility.
    operation = operation_observation()
    bce.require(isinstance(operation, dict) and operation.get("state") == "stable" and
                isinstance(operation.get("completed_tokens"), list) and
                all(isinstance(t, str) and t for t in operation["completed_tokens"]),
                "operation not independently reconciled")
    app = {k: after[k] for k in ("present", "state", "active_workloads")}
    if app["present"]:
        app.update(name=bce.APP, custom_app=True,
                   materialization_identity=result["configured_materialization"])
    result["native_api_readback"] = after
    result["planner_observation"] = {
        "system": {"version": target, "platform": "linux-amd64"},
        "capabilities": {"methods": sorted(set(methods) | {"core.get_methods"})},
        "app": app,
        # Config label and exact native app shape are necessary but not a
        # substitute for external lease/ownership proof. No planner READY claim.
        "ownership": {"state": "unverified" if app["present"] else "absent"},
        "operation": {"state": operation["state"],
                      "completed_tokens": list(operation["completed_tokens"])},
    }
    result["runtime_realization"] = ("NATIVE_API_MOUNT_REFERENCE_MATCH"
                                     if state == "RUNNING" else "NO_RUNNING_WORKLOAD")
    result["native_F2_F6"] = "NOT_RUN"
    result["apply_authorized"] = False
    return result
