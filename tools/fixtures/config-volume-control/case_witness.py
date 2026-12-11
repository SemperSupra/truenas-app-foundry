"""Pure semantic checks for the seven public configuration-volume cases.
The session coordinator authenticates and binds the independent observations.
This helper neither observes a host nor grants native execution or acceptance.
"""
from __future__ import annotations

UID = 65532
MARKER = "fdaf122ef2111c66bb44c8072fe996175e39f11c3329b6a94e5916664f36c2b8"
IMAGE = "sha256:67defdf6ff45d222ad5ed6373fb8dddf3d32c006f96f04dd0d1a3ddde1d95b73"
HELPER = "sha256:cae7b55f7b2669a9faf19fe0fe6ffbc74246b98e133c13fdc322dd03e78244d6"
# Exact case order, expected verdict, directory before/after, file after,
# effective mount mode, and helper disposition. File absent is explicit None.
CASES = (
    ("owned_read_only", "PASS", "65532:65532:700", "65532:65532:700", "65532:65532:400", True, "SKIPPED_NONEMPTY"),
    ("populated_wrong_directory", "DIRECTORY_METADATA", "0:0:755", "0:0:755", "65532:65532:400", True, "SKIPPED_NONEMPTY"),
    ("foreign_file_owner", "FILE_METADATA", "65532:65532:700", "65532:65532:700", "0:65532:400", True, "SKIPPED_NONEMPTY"),
    ("wrong_file_mode", "FILE_METADATA", "65532:65532:700", "65532:65532:700", "65532:65532:440", True, "SKIPPED_NONEMPTY"),
    ("writable_mount", "MOUNT_WRITABLE", "65532:65532:700", "65532:65532:700", "65532:65532:400", False, "SKIPPED_NONEMPTY"),
    ("empty_directory", "FILE_METADATA", "0:0:755", "65532:65532:700", None, True, "INITIALIZED_EMPTY"),
    ("failed_preparation", "NOT_STARTED", "65532:65532:700", "65532:65532:700", "65532:65532:400", None, "CONTROLLED_FAILURE"),
)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def verify_cases(provider_rows, independent_rows):
    """Check normalized per-case facts, never provider-only PASS booleans.

    Call only after a separately trusted coordinator has established common
    attempt/manifest/guest/namespace identity and observer provenance. A return
    value is semantic consistency, not a claim that observations are genuine.
    Global platform health, resource and retirement checks remain with the
    existing session controller. No secret values or raw host logs are needed.
    """
    require(isinstance(provider_rows, list) and isinstance(independent_rows, list), "case inventory type")
    require(len(provider_rows) == len(independent_rows) == len(CASES), "case inventory size")
    for spec, result, witness in zip(CASES, provider_rows, independent_rows):
        name, verdict, before, after, file_after, mount_ro, helper = spec
        require(isinstance(result, dict) and isinstance(witness, dict), "case row type")
        require(result.get("case") == witness.get("case") == name, "case identity/order")
        require(result.get("observed") == verdict and witness.get("observed") == verdict, "independent verdict mismatch")
        require(witness.get("helper_image_id") == HELPER, "helper identity")
        require(witness.get("helper_disposition") == helper, "helper disposition")
        expected_exit = 17 if helper == "CONTROLLED_FAILURE" else 0
        require(type(witness.get("helper_exit")) is int and witness["helper_exit"] == expected_exit, "helper exit")
        require(witness.get("directory_before") == before and witness.get("directory_after") == after, "directory metadata")
        require("file_after" in witness and witness["file_after"] == file_after, "file metadata")
        expected_marker = None if file_after is None else MARKER
        require("marker_sha256" in witness and witness["marker_sha256"] == expected_marker, "marker integrity or absence")
        require(witness.get("owned_residue_absent") is True, "independent cleanup")
        if verdict == "NOT_STARTED":
            require(witness.get("probe_started") is False and "probe_exit" in witness and witness["probe_exit"] is None, "failed helper start refusal")
            require("mount_read_only" in witness and witness["mount_read_only"] is None, "unstarted probe mount unknown")
            continue
        require(witness.get("probe_started") is True and witness.get("helper_completed_before_probe") is True, "startup order")
        require(witness.get("probe_image_id") == IMAGE, "probe identity")
        expected_probe_exit = 0 if verdict == "PASS" else 2
        require(type(witness.get("probe_exit")) is int and witness["probe_exit"] == expected_probe_exit, "probe exit")
        require(type(witness.get("uid")) is int and type(witness.get("gid")) is int and witness["uid"] == witness["gid"] == UID, "effective identity")
        groups = witness.get("groups")
        require(isinstance(groups,list) and all(type(g) is int for g in groups) and groups == [568,UID], "effective supplementary groups")
        require(witness.get("mount_read_only") is mount_ro, "effective mount")
        if verdict == "PASS":
            require(witness.get("marker_read_verified") is True and witness.get("write_denial") == "EROFS", "read-only effect")
            require(witness.get("unrelated_identity_read_denied") is True and witness.get("effective_acl_observed") is True, "effective ACL witness")
    return {"classification":"CASE_WITNESSES_CONSISTENT", "cases_checked":len(CASES), "native_execution_proven":False, "provider_admitted":False}
