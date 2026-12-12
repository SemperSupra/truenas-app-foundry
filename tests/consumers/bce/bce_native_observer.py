"""BCE read-only observer for the existing disposable Foundry harness.

The outer admitted harness supplies its authenticated call interface, a bounded
reader of the public synthetic graph only, and the fixture HTTP client. This
module cannot connect, authenticate, seed, apply, register, claim, or launch a
guest. It never reads password bytes. It does not assert realized mounts from
app.config, or that a successful callback is independently authorized.
"""
from __future__ import annotations

import hashlib
import json

import bce_native_consumer as bce
import bce_native_readback as readback
import bce_native_retention as retention

GRAPH_LIMIT = 2 * 1024 * 1024
PHASES = {
    "seeded": ("ABSENT", 1),
    "created": ("RUNNING", 1),
    "stopped": ("STOPPED", 1),
    "started": ("RUNNING", 1),
    "updated": ("RUNNING", 2),
    "rolled_back": ("RUNNING", 1),
    "deleted": ("ABSENT", 1),
    "reinstalled": ("RUNNING", 1),
}


def json_identity(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def graph_expectation(raw):
    bce.require(type(raw) is bytes and 0 < len(raw) <= GRAPH_LIMIT,
                "missing or oversized expected synthetic graph")
    try:
        doc = json.loads(raw)
    except (UnicodeError, ValueError) as exc:
        raise bce.ContractError("invalid expected synthetic graph") from exc
    bce.require(isinstance(doc, dict) and doc.get("schema_version") == "bce-graph-preview-v1" and
                isinstance(doc.get("snapshot_id"), str) and doc["snapshot_id"] and
                isinstance(doc.get("concepts"), list) and doc["concepts"],
                "unexpected synthetic graph shape")
    return hashlib.sha256(raw).hexdigest(), doc


def storage_sample(call):
    # Fixed, product-scoped calls only. No private file_receive or mutation.
    return {
        "observed_target": call("system.version", []),
        "dataset_rows": call("pool.dataset.query", [[[ "id", "=", bce.DATASET ]],
            {"extra": {"retrieve_children": False, "retrieve_user_props": True}}]),
        "root_stat": call("filesystem.stat", [bce.MOUNT]),
        "root_statfs": call("filesystem.statfs", [bce.MOUNT]),
        "file_stats": {name: call("filesystem.stat", [bce.MOUNT + "/" + name])
                       for name in ("password", "graph.json")},
    }


def collect_storage(call, read_graph, *, expected_graph, session_identity, observation_id):
    graph_sha, _ = graph_expectation(expected_graph)
    # Verify both observations around a bounded actual byte read. Comparing the
    # expected digest alone would be circular. Password bytes are never read.
    before = storage_sample(call)
    # First validate scope and owned file metadata without reading any bytes.
    # The expected digest is only a placeholder for this precheck.
    precheck = readback.map_readbacks(**before, graph_sha256=graph_sha,
                 session_identity=session_identity, observation_id=observation_id)
    bce.require(precheck["files"]["graph.json"]["size"] == len(expected_graph),
                "graph stat size mismatch before read")
    raw = read_graph(bce.MOUNT + "/graph.json", GRAPH_LIMIT)
    bce.require(type(raw) is bytes and 0 < len(raw) <= GRAPH_LIMIT and raw == expected_graph,
                "observed synthetic graph bytes drift")
    observed_sha = hashlib.sha256(raw).hexdigest()
    after = storage_sample(call)
    mapped = [readback.map_readbacks(**sample, graph_sha256=observed_sha,
              session_identity=session_identity, observation_id=observation_id)
              for sample in (before, after)]
    bce.require(retention.normalized_state(mapped[0], graph_sha) ==
                retention.normalized_state(mapped[1], graph_sha),
                "retained metadata changed during graph read")
    bce.require(mapped[1]["files"]["graph.json"]["size"] == len(raw),
                "graph stat size mismatch after read")
    return mapped[1]


def query_app(call, expected_state):
    rows = call("app.query", [[[ "id", "=", bce.APP ]]])
    bce.require(isinstance(rows, list) and len(rows) <= 1, "ambiguous app readback")
    if expected_state == "ABSENT":
        bce.require(not rows, "unexpected app present")
        return {"present": False, "state": "ABSENT"}
    bce.require(len(rows) == 1 and isinstance(rows[0], dict), "expected app missing")
    row = rows[0]
    bce.require(row.get("id") == bce.APP and row.get("state") == expected_state,
                "native app identity/state drift")
    workloads = row.get("active_workloads")
    bce.require(isinstance(workloads, dict), "missing active workloads")
    count = workloads.get("containers")
    bce.require(type(count) is int and
                (count >= 1 if expected_state == "RUNNING" else count == 0),
                "active workload mismatch")
    return {"present": True, "state": expected_state, "active_workloads": count}


def get_json(get, path, audience, status):
    result = get(path, audience)
    bce.require(isinstance(result, tuple) and len(result) == 2, "malformed HTTP observation")
    code, doc = result
    bce.require(type(code) is int and code == status, "unexpected HTTP status: " + path)
    if status == 200:
        bce.require(isinstance(doc, dict), "missing HTTP response object")
    return doc


def collect_api(get, expected_graph):
    graph_sha, graph = graph_expectation(expected_graph)
    health = get_json(get, "/healthz", "anonymous", 200)
    bce.require(health.get("status") == "ok" and health.get("mode") == "read-only-optional",
                "unexpected health contract")
    get_json(get, "/api/v1/concepts", "anonymous", 401)
    get_json(get, "/api/v1/concepts", "wrong_fixture", 401)
    catalog = get_json(get, "/api/v1/concepts", "fixture", 200)
    bce.require(catalog.get("schema_version") == graph["schema_version"] and
                catalog.get("snapshot_id") == graph["snapshot_id"] and
                catalog.get("digest") == "sha256:" + graph_sha and
                catalog.get("authority_status") == "pinned-preview-not-normative",
                "graph identity or authority drift")
    bce.require(json_identity(catalog.get("concepts")) == json_identity(graph["concepts"]),
                "graph response content drift")
    caps = get_json(get, "/api/v1/capabilities", "fixture", 200)
    bce.require(caps.get("concept_graph_configured") is True, "graph configuration absent")
    for key in ("execute", "searxng_configured", "sovereign_inference_configured",
                "cpe_write", "mutation"):
        bce.require(caps.get(key) is False, "unexpected capability: " + key)
    return {"classification": "API_OBSERVATION_MATCH",
            "graph_sha256": graph_sha,
            "graph_identity": hashlib.sha256(json_identity(graph["concepts"]).encode()).hexdigest(),
            "authentication": "FIXTURE_POSITIVE_AND_NEGATIVE_MATCH",
            "external_integrations_configured": False,
            "realized_mounts": "NOT_OBSERVED"}


def collect_phase(call, read_graph, get, *, phase, image_receipt, expected_graph,
                  session_identity, observation_id, baseline=None):
    """Observe one phase; never execute/advance the lifecycle or assert native PASS."""
    bce.require(phase in PHASES, "unsupported observation phase")
    expected_state, generation = PHASES[phase]
    graph_sha, _ = graph_expectation(expected_graph)
    compose = bce.guest_fixture(image_receipt, graph_sha, generation)
    first = query_app(call, expected_state)
    config_identity = None
    if first["present"]:
        config_identity = bce.observed_config_matches(compose, call("app.config", [bce.APP]))
    storage = collect_storage(call, read_graph, expected_graph=expected_graph,
                              session_identity=session_identity, observation_id=observation_id)
    if phase == "seeded":
        bce.require(baseline is None, "seed observation must establish a new baseline")
    else:
        bce.require(isinstance(baseline, dict), "missing retained baseline")
        retention.verify_retained(baseline, storage, graph_sha)
    api = collect_api(get, expected_graph) if expected_state == "RUNNING" else None
    bce.require(query_app(call, expected_state) == first, "app state changed during observation")
    if first["present"]:
        bce.require(bce.observed_config_matches(compose, call("app.config", [bce.APP])) ==
                    config_identity, "app config changed during observation")
    return {"classification": "PHASE_OBSERVATION_CONTRACT_MATCH",
            "phase": phase, "state": first, "configured_materialization": config_identity,
            "retained": storage, "api": api,
            "native_F2_F6": "NOT_RUN", "runtime_realization": "NOT_OBSERVED",
            "apply_authorized": False}
