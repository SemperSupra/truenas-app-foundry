#!/usr/bin/env python3
"""Public-only native Docker drift injector against a disposable test container.

Creates its own restricted Alpine container on the GitHub-hosted worker,
stops only that container after image read, and requires the independent
read-only R0 inspector to fail closed. Never contacts TrueNAS.
"""
from __future__ import annotations

import argparse
from unittest import mock
import subprocess
import sys

from tools.rdte import garm_r0_docker_native as observer

DOCKER = "/usr/bin/docker"
PASS = "PUBLIC_HOSTED_CONTAINER_DRIFT_DETECTED_NO_TRUENAS"


class DriftTestError(ValueError):
    """Fixed diagnostic codes only; no native output is forwarded."""


def execute(args: list[str], timeout: int = 20) -> str:
    result = subprocess.run([DOCKER, *args], check=False, capture_output=True, timeout=timeout)
    if result.returncode != 0:
        raise DriftTestError("DISPOSABLE_CONTAINER_OPERATION_FAILED")
    if len(result.stdout) > 1024:
        raise DriftTestError("DISPOSABLE_CONTAINER_RESPONSE_OVERSIZE")
    try:
        return result.stdout.decode("ascii", "strict").strip()
    except UnicodeError:
        raise DriftTestError("DISPOSABLE_CONTAINER_RESPONSE_INVALID") from None


def induce_drift(ref: str) -> str:
    if not observer.PUBLIC_IMAGE.fullmatch(ref):
        raise DriftTestError("PUBLIC_IMMUTABLE_IMAGE_REF_REQUIRED")
    cid = ""
    try:
        cid = execute([
            "run", "--detach", "--pull", "never",
            "--network", "none", "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true",
            "--user", "10001:10001", "--pids-limit", "32",
            "--memory", "128m", "--cpus", "0.5",
            "--entrypoint", "/bin/sh", ref, "-c", "sleep 90",
        ])
        if not observer.CID.fullmatch(cid):
            raise DriftTestError("DISPOSABLE_CONTAINER_ID_INVALID")
        original_dock = observer.dock
        mutated = False

        def observed(*arguments: str) -> str:
            nonlocal mutated
            result = original_dock(*arguments)
            if arguments[:2] == ("image", "inspect"):
                execute(["stop", "-t", "0", cid])
                mutated = True
            return result

        try:
            with mock.patch.object(observer, "dock", side_effect=observed):
                observer.observe(cid, ref)
        except observer.ObservationError as error:
            if not mutated:
                raise DriftTestError("DRIFT_INJECTION_DID_NOT_RUN") from None
            if str(error) != "CONTAINER_CHANGED_DURING_OBSERVATION":
                raise DriftTestError("DRIFT_NOT_CLASSIFIED_AS_CHANGED") from None
            return PASS
        raise DriftTestError("DRIFT_UNSAFELY_ACCEPTED")
    finally:
        if cid and observer.CID.fullmatch(cid):
            # Only the exact disposable container created by this invocation.
            subprocess.run(
                [DOCKER, "rm", "-f", cid],
                check=False, capture_output=True, timeout=20,
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-ref", required=True,
                        help="public Alpine image immutable reference resolved in this hosted job")
    args = parser.parse_args()
    try:
        print(induce_drift(args.expected_ref))
        return 0
    except Exception as error:
        # Never log native Docker stdout, stderr, private paths or exception payloads.
        reason = str(error) if isinstance(error, DriftTestError) else "HOSTED_DRIFT_UNVERIFIED"
        print(f"PUBLIC_DOCKER_DRIFT_HOLD:{reason}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
