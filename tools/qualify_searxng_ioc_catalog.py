#!/usr/bin/env python3
"""Public, pinned SearXNG catalog IOC preflight. SOURCE evidence, never site admission.

The official app's /etc/searxng mount is stateful and SearXNG engine execution
is configured in settings.yml, NOT by web-port binding or BCE's include_web.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import yaml

from qualify_searxng_native_ingress import APP_IMAGE, check as check_ingress

PINNED_APPS = "77058ecb5b28199f35150912cacb13283a6fb244"
PINNED_CHART_VERSION = "1.4.143"
CONFIG_TARGET = "/etc/searxng"


def validate_engine_off_settings(path: Path) -> dict:
    settings = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(settings, dict):
        raise ValueError("config must be YAML mapping")
    defaults = settings.get("use_default_settings")
    if not isinstance(defaults, dict) or not isinstance(defaults.get("engines"), dict):
        raise ValueError("explicit upstream keep_only required")
    only = defaults["engines"].get("keep_only")
    if type(only) is not list or only:
        raise ValueError("engine allowlist must be explicitly EMPTY")
    user_engines = settings.get("engines", [])
    if type(user_engines) is not list or user_engines:
        raise ValueError("custom engines remain enabled or unknown")
    formats = settings.get("search", {}).get("formats")
    if type(formats) is not list or not set(formats) <= {"html", "json"} or not formats:
        raise ValueError("unrecognized search format configuration")
    if settings.get("server", {}).get("public_instance") is not False:
        raise ValueError("public_instance must be false")
    data = path.read_bytes()
    return {
        "config_sha256": hashlib.sha256(data).hexdigest(),
        "declared_zero_engine_names": True,
        "effective_engine_state": "UNOBSERVED",
        "native_admission": False,
    }


def review_render(compose_path: Path, settings_path: Path, mode: str) -> dict:
    ingress = check_ingress(compose_path, mode)
    compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = compose.get("services", {})
    if set(services) != {"searxng"}:
        raise ValueError("unexpected service composition")
    service = services["searxng"]
    if service.get("image") != APP_IMAGE:
        raise ValueError("source image identity drift")
    if service.get("network_mode") == "host":
        raise ValueError("host network prohibited")
    volumes = service.get("volumes") or []
    config = [v for v in volumes if isinstance(v, dict) and v.get("target") == CONFIG_TARGET]
    if len(config) != 1:
        raise ValueError("must have one native config mount")
    # Chart has a mutable volume; source render cannot seal or read that
    # volume's effective settings. A fixture path is NOT the actual dataset.
    config_sealed = False
    if config[0].get("read_only") is True:
        config_sealed = True
    requested = validate_engine_off_settings(settings_path)
    return {
        "schema": "searxng-ioc-catalog-source-v1",
        "catalog_version": PINNED_CHART_VERSION,
        "source_upstream_commit": PINNED_APPS,
        "image": ingress["image"],
        "source_render_sha256": ingress["compose_sha256"],
        "mode": mode,
        "config_mount_present": True,
        "config_mount_readonly": config_sealed,
        "settings_fixture_sha256": requested["config_sha256"],
        "source_engine_allowlist_empty": True,
        "current_native_effective_engines": "NOT_OBSERVED",
        "native_trueNAS_app_qualified": False,
        "gateway_wire_egress_qualified": False,
        "site_authorized": False,
        "status": "SOURCE_RENDER_ACCEPTED_ENGINE_STATE_H0_HELD",
        "blockers": ["EFFECTIVE_NATIVE_ENGINE_ROSTER_UNOBSERVED",
                     "PHYSICAL_APP_EGRESS_NOT_ATTESTED",
                     "CONFIG_DATASET_STATE_UNVERIFIED"],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("compose", type=Path)
    parser.add_argument("settings", type=Path)
    parser.add_argument("--mode", choices=["exposed", "loopback"], required=True)
    args = parser.parse_args()
    print(json.dumps(review_render(args.compose, args.settings, args.mode),
                     sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
