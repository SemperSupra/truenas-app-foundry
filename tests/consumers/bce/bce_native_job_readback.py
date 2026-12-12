"""Exact job/method/target readback for the existing BCE lifecycle binding.

Pinned middleware 244b717370fe35fb9eefc3096acfbc25f12b57b6:
job.py -> main.dump_args -> dump_params(..., expose_secrets=False);
api/v25_04_2/app.py declares Compose fields Secret and types delete flags.
Compose is redacted in job rows. Exact independently observed app.config
and phase/runtime readbacks, not the redaction, prove its content.
No RPC, effects, lease consumption, job submission or authority.
"""
from __future__ import annotations

import copy
import bce_native_consumer as bce
import bce_native_observer as observer

SECRET_VALUE = "********"
ACTIVE = ("WAITING", "RUNNING", "SUCCESS")


def same(actual, expected):
    try:
        return observer.json_identity(actual) == observer.json_identity(expected)
    except (TypeError, ValueError, RecursionError, UnicodeError):
        return False


def verify_row(row, job_id, method, states):
    bce.require(type(job_id) is int and job_id > 0 and type(row) is dict and
                type(row.get("id")) is int and row["id"] == job_id and
                row.get("method") == method and isinstance(row.get("state"), str) and
                row["state"] in states, "native job identity/method/state not reconciled")


def verify_graph_job(row, job_id, *, terminal):
    bce.require(type(terminal) is bool, "explicit graph job state required")
    verify_row(row, job_id, "filesystem.get", ("SUCCESS",) if terminal else ACTIVE)
    bce.require(same(row.get("arguments"), [bce.MOUNT + "/graph.json"]),
                "graph download job path not reconciled")


def verify_lifecycle_job(row, job_id, method, params):
    """Match fixed intent to pinned redacted public job arguments, never raw config."""
    verify_row(row, job_id, method, ("SUCCESS",))
    bce.require(type(params) is list and type(row.get("arguments")) is list,
                "native job argument inventory")
    expected = copy.deepcopy(params)
    actual = copy.deepcopy(row["arguments"])
    if method == "app.create":
        bce.require(len(expected) == 1 and type(expected[0]) is dict and
                    set(expected[0]) == {"app_name", "custom_app", "custom_compose_config"} and
                    expected[0]["app_name"] == bce.APP and expected[0]["custom_app"] is True and
                    type(expected[0]["custom_compose_config"]) is dict,
                    "fixed create intent required")
        index = 0
        defaults = {"values": SECRET_VALUE, "custom_compose_config_string": SECRET_VALUE,
                    "catalog_app": None, "train": "stable", "version": "latest"}
    elif method == "app.update":
        bce.require(len(expected) == 2 and expected[0] == bce.APP and type(expected[1]) is dict and
                    set(expected[1]) == {"custom_compose_config"} and
                    type(expected[1]["custom_compose_config"]) is dict, "fixed update intent required")
        index = 1
        defaults = {"values": SECRET_VALUE, "custom_compose_config_string": SECRET_VALUE}
    else:
        bce.require(method in ("app.start", "app.stop", "app.delete"), "unknown lifecycle job")
        fixed = [bce.APP]
        if method == "app.delete":
            fixed.append({"remove_images": False, "remove_ix_volumes": False,
                          "force_remove_ix_volumes": False, "force_remove_custom_app": False})
        bce.require(same(expected, fixed) and same(actual, fixed),
                    "native lifecycle job target/arguments not reconciled")
        return
    expected[index]["custom_compose_config"] = SECRET_VALUE
    bce.require(len(actual) == len(expected) and type(actual[index]) is dict and
                set(expected[index]) <= set(actual[index]) <= set(expected[index]) | set(defaults),
                "native job argument inventory")
    # accept_params may have populated pinned defaults before the job was stored.
    # Only these exact redacted/default values are accepted if present.
    for key, value in defaults.items():
        if key in actual[index]:
            bce.require(same(actual[index].pop(key), value), "native job default argument drift")
    bce.require(same(actual, expected), "native lifecycle job target/arguments not reconciled")
