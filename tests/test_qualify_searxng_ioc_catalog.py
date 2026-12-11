#!/usr/bin/env python3
"""Public generated-only tests for source/native engine-state separation."""
import copy
from pathlib import Path
import tempfile
import sys
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import qualify_searxng_ioc_catalog as subject
from qualify_searxng_native_ingress import APP_IMAGE


def original():
    return yaml.safe_load(
        (ROOT / "tests" / "fixtures" / "searxng-ioc-engine-off.yml").read_text(
            encoding="utf-8"
        )
    )


def generated_compose():
    return {
        "services": {
            "searxng": {
                "image": APP_IMAGE,
                "cap_add": ["SETGID", "SETUID"],
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "healthcheck": {"test": ["CMD", "wget", "--spider", "/healthz"]},
                "environment": {"GRANIAN_PORT": "8180"},
                "volumes": [
                    {
                        "type": "bind",
                        "source": "/fictional/config-owned",
                        "target": "/etc/searxng",
                    }
                ],
                "expose": ["8180/tcp"],
            }
        }
    }


class NativeSourceBoundary(unittest.TestCase):
    def save(self, directory, name, data):
        file = Path(directory) / name
        file.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        return file

    def test_explicit_zero_engine_definition_is_only_requested_state(self):
        with tempfile.TemporaryDirectory() as td:
            fixture = self.save(td, "engine-off.yml", original())
            record = subject.validate_engine_off_settings(fixture)
            self.assertTrue(record["declared_zero_engine_names"])
            self.assertEqual("UNOBSERVED", record["effective_engine_state"])
            self.assertFalse(record["native_admission"])

    def test_source_render_not_runtime_admission(self):
        with tempfile.TemporaryDirectory() as td:
            source = self.save(td, "source.yml", generated_compose())
            cfg = self.save(td, "settings.yml", original())
            result = subject.review_render(source, cfg, "exposed")
            self.assertEqual("SOURCE_RENDER_ACCEPTED_ENGINE_STATE_H0_HELD", result["status"])
            self.assertFalse(result["site_authorized"])
            self.assertFalse(result["native_trueNAS_app_qualified"])
            self.assertFalse(result["gateway_wire_egress_qualified"])
            self.assertFalse(result["config_mount_readonly"])
            self.assertIn("CONFIG_DATASET_STATE_UNVERIFIED", result["blockers"])
            self.assertEqual("NOT_OBSERVED", result["current_native_effective_engines"])

    def test_incomplete_or_positive_engine_profiles_are_refused(self):
        for changed in (
            {"use_default_settings": True},
            {"use_default_settings": {"engines": {"keep_only": ["google"]}}},
            {"use_default_settings": {"engines": {"keep_only": []}}, "engines": [{"name": "external"}]},
            {"use_default_settings": {"engines": {"keep_only": []}}, "search": {"formats": ["bogus"]}},
            {"use_default_settings": {"engines": {"keep_only": []}}, "server": {"public_instance": True}},
        ):
            with self.subTest(changed=changed):
                with tempfile.TemporaryDirectory() as td:
                    fixture = self.save(td, "invalid.yml", changed)
                    with self.assertRaises(ValueError):
                        subject.validate_engine_off_settings(fixture)

    def test_cannot_omit_native_config_mount(self):
        with tempfile.TemporaryDirectory() as td:
            source = generated_compose()
            source["services"]["searxng"]["volumes"] = []
            f = self.save(td, "source.yml", source)
            s = self.save(td, "settings.yml", original())
            with self.assertRaises((ValueError, AssertionError)):
                subject.review_render(f, s, "exposed")

    def test_wildcard_host_port_or_unpinned_image_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self.save(td, "settings.yml", original())
            source = generated_compose()
            source["services"]["searxng"]["ports"] = [{
                "target": 8180, "published": 8180, "host_ip": "0.0.0.0"
            }]
            with self.assertRaises((ValueError, AssertionError)):
                subject.review_render(self.save(td, "unsafe.yml", source), cfg, "exposed")
            other = generated_compose()
            other["services"]["searxng"]["image"] = "searxng:latest"
            with self.assertRaises((ValueError, AssertionError)):
                subject.review_render(self.save(td, "unfrozen.yml", other), cfg, "exposed")


if __name__ == "__main__":
    unittest.main()
