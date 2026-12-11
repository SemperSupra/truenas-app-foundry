"""Conservative source-only observation contract for the disposable GARM oracle.

Wire fields are pinned to the legacy DDP server of TrueNAS 25.04.2.6.
Never serialize server-supplied exception reasons, traces, or extra fields.
"""
import errno
import hashlib
import json
import re

TARGET = "25.04.2.6"
FOUNDRY_REF = "6c75264ec6bf13bf42fc2b377fa990c28f7b7cfa"
CONTROL_SHA256 = "45612dcb24ff2a1a0724eb0fd14cc9940f960f081068bcd07f3aabac0ebae344"
COMPOSE_SHA256 = "006b589da0cd2e9268ad895308a70eb8e196b0a1dc891d6bb4da93bfd8450601"
DEPLOYMENT_SHA256 = "64dc083edaacf48c9982878eb61cb0f8fd3f4c4dafde930ebc45b7efe07e50c2"
EXPORT_ZIP_SHA256 = "236c5727df26c44d89f1022b845d0b3774f7c9746628aad61f6afadeaa250375"
MATERIALIZATION_ID = "sha256:" + COMPOSE_SHA256
CONTROL_FILES = {
    "control.json": CONTROL_SHA256,
    "compose.json": "6f2ef290d5c22d0085fce272e92e2c210264df5f8b670d5274a448e113139d0f",
    "deployment.json": "6360e71407693f12400d57f9c464d3f14bc868c24d3fee7357a720f6401e5c90",
}
SYSTEM_VERSION = "TrueNAS-25.04.2.6"
MIDDLEWARE = "244b717370fe35fb9eefc3096acfbc25f12b57b6"
PROFILE = ".foundry/truenas-compatibility/25.04.2.6-materialization.json"
PROFILE_BLOB = "631467044411c96a0fe6d361688b99a794f07c80"
APP = "rdte-t6-garm"
DATASET = "rdtepool/garm-t6"
ROOT = "/mnt/rdtepool/garm-t6"
IMAGE = "ghcr.io/sempersupra/garm-appliance@sha256:422d1e14ca7477dc043d0e40d2bdf3bddde8041eadee88d8fa7526632d74ae95"
CONTROLLER = "59eeda11e81eb6247c75751521dec7a61db17f4b"
PROVIDER = "9b42592fdf9b1d9b9b9a4f153805b0dfea5bbb90"
MUTATING_METHODS = frozenset({
    "app.create", "app.update", "app.redeploy", "app.start", "app.stop",
    "app.delete", "pool.dataset.create", "pool.dataset.delete", "filesystem.mkdir",
})


class ObservationError(RuntimeError):
    """Constant-code exception, with no native error payload."""


class RemoteError(ObservationError):
    def __init__(self, method, code, name):
        super().__init__("REMOTE_METHOD_ERROR")
        self.method, self.code, self.name = method, code, name


def decode_reply(message, request_id, method):
    if (type(message) is not dict or message.get("msg") != "result"
            or message.get("id") != request_id
            or ("result" in message) == ("error" in message)):
        raise ObservationError("MALFORMED_DDP_REPLY")
    if "error" in message:
        error = message["error"]
        if (type(error) is not dict or type(error.get("error")) is not int
                or type(error.get("errname")) is not str):
            raise ObservationError("MALFORMED_DDP_ERROR")
        raise RemoteError(method, error["error"], error["errname"])
    return message["result"]


def exact_optional(values, identity):
    if type(values) is not list:
        raise ObservationError("MALFORMED_QUERY")
    if not values:
        return None
    if len(values) != 1 or type(values[0]) is not dict or values[0].get("id") != identity:
        raise ObservationError("QUERY_IDENTITY_OR_CARDINALITY")
    return values[0]


def confirmed_mount_absent(call):
    try:
        result = call("filesystem.stat", [ROOT])
    except RemoteError as error:
        if (error.method == "filesystem.stat" and error.code == errno.ENOENT
                and error.name == "ENOENT"):
            return True
        raise ObservationError("MOUNT_ABSENCE_UNVERIFIED") from None
    if type(result) is not dict:
        raise ObservationError("MALFORMED_STAT")
    return False


def namespace_observation(call):
    """Three separate readbacks; never infer absence from an acknowledgement."""
    app = exact_optional(call("app.query", [[["id", "=", APP]]]), APP)
    dataset = exact_optional(call("pool.dataset.query", [[["id", "=", DATASET]]]), DATASET)
    return {
        "app_absent": app is None,
        "fixture_dataset_absent": dataset is None,
        "fixture_mountpoint_absent": confirmed_mount_absent(call),
    }


def all_absent(witness):
    return type(witness) is dict and set(witness) == {
        "app_absent", "fixture_dataset_absent", "fixture_mountpoint_absent",
    } and all(v is True for v in witness.values())


def failure_cleanup(attempted):
    # A lost response, nonterminal job or malformed read is NOT a clean failure.
    # No automatic destructive retry; exclusive disposable guest owner reconciles.
    return {
        "mutation_attempted": attempted is True,
        "owned_namespace_absent": False,
        "zero_residue": False,
        "cleanup_status": "RECONCILIATION_REQUIRED" if attempted is True else "UNVERIFIED",
        "automatic_retry_allowed": False,
        "platform_health_verified": False,
    }


def load_pinned_control_file(path):
    if path.name not in CONTROL_FILES or path.is_symlink() or not path.is_file():
        raise ObservationError("CONTROL_FILE_IDENTITY_UNVERIFIED")
    with path.open("rb") as source:
        data = source.read(65537)
    if len(data) > 65536 or hashlib.sha256(data).hexdigest() != CONTROL_FILES[path.name]:
        raise ObservationError("CONTROL_FILE_DIGEST_UNVERIFIED")
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError):
        raise ObservationError("CONTROL_FILE_UNVERIFIED") from None
    if type(value) is not dict:
        raise ObservationError("CONTROL_FILE_UNVERIFIED")
    return value


def exact_target(args):
    return (
        args.host == "127.0.0.1" and args.target_version == TARGET
        and args.expected_system_version == SYSTEM_VERSION
        and args.expected_middleware_commit == MIDDLEWARE
        and args.expected_profile_path == PROFILE
        and args.expected_profile_blob == PROFILE_BLOB
        and args.foundry_commit == FOUNDRY_REF
    )


def positive_state(value):
    return type(value) is dict and all(value.get(k) is True for k in (
        "config_toml_size_positive", "garm_db_size_positive",
    ))


def ui_status(value):
    return type(value) is int and 200 <= value < 400


def phase_evidence(receipt):
    if not all(type(receipt.get("f" + str(i))) is dict for i in range(1, 6)):
        return False
    f1, f2, f3, f4, f5 = (receipt["f" + str(i)] for i in range(1, 6))
    return (
        f1.get("control_file_sha256") == CONTROL_SHA256
        and f1.get("retained_compose_sha256") == COMPOSE_SHA256
        and f1.get("deployment_artifact_sha256") == DEPLOYMENT_SHA256
        and f1.get("materialization_identity") == MATERIALIZATION_ID
        and all(f2.get(k) is True for k in ("app_running", "compose_readback_exact"))
        and positive_state(f2.get("persistent_state"))
        and ui_status(f2.get("https_ui_status"))
        and all(f3.get(k) is True for k in ("stop_start_pass", "update_redeploy_pass", "compose_identity_preserved"))
        and positive_state(f3.get("restart_persistent_state"))
        and positive_state(f3.get("redeploy_persistent_state"))
        and ui_status(f3.get("https_ui_status"))
        and f4.get("second_plan_action") == "NOOP"
        and f4.get("inflight_policy") == "WAIT"
        and f4.get("ambiguous_policy") == "FAIL_CLOSED"
        and f5.get("external_dataset_retained_across_app_delete") is True
        and positive_state(f5.get("persistent_state_after_reinstall"))
        and ui_status(f5.get("https_ui_status"))
        and f5.get("post_reinstall_action") == "NOOP"
    )


def receipt_gate(receipt, independent, binding):
    """Non-actuating contract; no source authentication or admission by this function.

    The caller must acquire the independent observations in a separately trusted
    session membrane. Mere booleans in a provider receipt cannot satisfy it.
    """
    required_binding = {
        "session_id", "capsule_id", "foundry_commit", "manifest_sha256",
        "target_version", "appliance", "app_name", "dataset", "guest_service_port", "control_file_sha256",
    }
    if type(binding) is not dict or set(binding) != required_binding:
        return "IDENTITY_UNVERIFIED"
    if (binding["target_version"] != TARGET or binding["appliance"] != IMAGE
            or binding["app_name"] != APP or binding["dataset"] != DATASET
            or type(binding["guest_service_port"]) is not int or binding["guest_service_port"] != 30880
            or any(type(binding[k]) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", binding[k])
                   for k in ("session_id", "capsule_id"))
            or binding["foundry_commit"] != FOUNDRY_REF
            or binding["control_file_sha256"] != CONTROL_SHA256
            or type(binding["manifest_sha256"]) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", binding["manifest_sha256"])):
        return "IDENTITY_UNVERIFIED"
    if type(receipt) is not dict:
        return "PRODUCT_UNVERIFIED"
    expected = {
        "schema": "truenas-garm-controller-f0-f5/v2",
        "classification": "PRODUCT_SUPPORTED_MEMBRANE_REQUIRED",
        "target_version": TARGET, "expected_version": SYSTEM_VERSION,
        "foundry_commit": binding["foundry_commit"], "app_name": APP,
        "appliance": IMAGE, "controller_source": CONTROLLER, "provider_source": PROVIDER,
    }
    if any(receipt.get(k) != v for k, v in expected.items()):
        return "PRODUCT_UNVERIFIED"
    if any(receipt.get(k) is not True for k in ("oracleSatisfied", "f0_f5_complete")):
        return "PRODUCT_UNVERIFIED"
    if any(receipt.get(k) is not False for k in ("github_credentials_present",
            "github_jit_registration_exercised", "physical_truenas_mutation",
            "capacity_promotion", "secret_values_recorded", "ui_tls_identity_verified")):
        return "PRODUCT_UNVERIFIED"
    f0 = receipt.get("f0")
    if type(f0) is not dict or any(f0.get(k) != v for k, v in {
        "system_version": SYSTEM_VERSION, "middleware_commit": MIDDLEWARE,
        "profile_id": "truenas-scale-25.04.2.6-materialization",
        "profile_path": PROFILE, "profile_git_blob_sha": PROFILE_BLOB,
        "foundry_ref": binding["foundry_commit"], "appliance": IMAGE,
    }.items()) or f0.get("required_methods_present") is not True:
        return "PRODUCT_UNVERIFIED"
    if not phase_evidence(receipt) or not all_absent(receipt.get("namespace_before")):
        return "PRODUCT_UNVERIFIED"
    cleanup = receipt.get("cleanup")
    if (type(cleanup) is not dict or cleanup.get("owned_namespace_absent") is not True
            or cleanup.get("platform_health_verified") is not False
            or cleanup.get("zero_residue") is not False
            or not all_absent(cleanup.get("namespace_readback"))):
        return "CLEANUP_UNVERIFIED"
    if type(independent) is not dict or independent.get("binding") != binding:
        return "INDEPENDENT_MEMBRANE_REQUIRED"
    if (not all_absent(independent.get("namespace_readback"))
            or any(independent.get(k) is not True for k in (
                "no_inflight_jobs", "namespace_exclusive", "resource_guardrail_satisfied",
                "platform_healthy", "zero_unintended_residue"))
            or independent.get("source") != "independent-session-membrane"):
        return "INDEPENDENT_MEMBRANE_REQUIRED"
    # This still requires the separate source-custody and coordinator review.
    return "CONSISTENT_READS_NOT_ADMISSION"
