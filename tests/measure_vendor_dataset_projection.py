"""Execute selected exact upstream middleware functions on generated inputs.

This is a source contract control, not a running TrueNAS/ZFS/API test.
No private validator/source/fixtures and no storage or network mutation.
"""
import ast
import hashlib
import pathlib
import sys
import types
import unittest

PIN = "8ede398839710e56893d88ce85088139d8fab18e"
FILES = {
    "utils/filter_list.py": "b602108caea4e0fa361e52c6d8ef8a4cb087b036",
    "utils/lang.py": "72b451250cb0d25160b3f4447fb1d7c382fe4276",
    "service_exception.py": "59034fecb93a7af0aa05077f94739fb07c5e2efc",
    "plugins/pool_/dataset_query_utils.py": "530ae50b2ea092041c41df4f63b0881c1ef2e07d",
    "utils/__init__.py": "89e2ec829ee681a466dbb16c5ac6c68a86c154fa",
}
FIELDS = ["id", "name", "pool", "type", "guid.rawvalue"]


def require(ok, label):
    if not ok:
        raise RuntimeError(label)


def original(root, path):
    raw = (root / path).read_bytes()
    blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
    require(blob == FILES[path], "upstream_blob_mismatch:" + path)
    return raw.decode()


def exact_defs(source, names, namespace, label):
    tree = ast.parse(source, filename=label)
    selected = [node for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    require({node.name for node in selected} == set(names), "missing_upstream_def:" + label)
    exec(compile(ast.Module(body=selected, type_ignores=[]), label, "exec"), namespace)


def load(root):
    # Load the actual upstream select/filter implementation without importing
    # unrelated middleware daemon modules. Preserve its real sentinel and
    # undefined classes. No substitution of the functions under test.
    sources = {p: original(root, p) for p in FILES}
    pkg = types.ModuleType("middlewared")
    pkg.__path__ = []
    util = types.ModuleType("middlewared.utils")
    util.__path__ = []
    service = types.ModuleType("middlewared.service_exception")
    exact_defs(sources["service_exception.py"], {"MatchNotFound"}, service.__dict__, "service_exception.py")
    lang = types.ModuleType("middlewared.utils.lang")
    exec(compile(sources["utils/lang.py"], "lang.py", "exec"), lang.__dict__)
    sys.modules.update({"middlewared": pkg, "middlewared.utils": util,
                        "middlewared.service_exception": service,
                        "middlewared.utils.lang": lang})
    filters = types.ModuleType("middlewared.utils.filter_list")
    sys.modules[filters.__name__] = filters
    exec(compile(sources["utils/filter_list.py"], "filter_list.py", "exec"), filters.__dict__)
    # Only the vendor pure normalization and exclusion functions are loaded.
    # source=None generated property records do not invoke pylibzfs enum lookup.
    # No fake native handle or daemon is represented as real native evidence.
    u = ast.parse(sources["utils/__init__.py"])
    boot = next(n for n in u.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "BOOT_POOL_NAME_VALID" for t in n.targets))
    d = ast.parse(sources["plugins/pool_/dataset_query_utils.py"])
    internal = next(n for n in d.body if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "INTERNAL_DATASETS" for t in n.targets))
    ns = {"BOOT_POOL_NAME_VALID": ast.literal_eval(boot.value),
          "INTERNAL_DATASETS": ast.literal_eval(internal.value)}
    exact_defs(sources["plugins/pool_/dataset_query_utils.py"],
               {"zfs_property_names_to_be_renamed", "normalize_zfs_properties",
                "normalize_zfs_type", "normalize_zfs_asdict_result", "is_internal_dataset"},
               ns, "dataset_query_utils.py")
    return filters.filters(), ns


class VendorProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.filter, cls.ns = load(pathlib.Path(sys.argv[1]))

    def project(self, row):
        return self.filter.do_select([row], FIELDS)[0]

    def generated(self, raw):
        handle = types.SimpleNamespace(name="fixture/volume", pool_name="fixture",
                      type=types.SimpleNamespace(name="ZFS_TYPE_VOLUME"))
        return self.ns["normalize_zfs_asdict_result"](
            {"properties": raw, "user_properties": {"synthetic:tag": "excluded"}},
            handle, include_user_properties=False)

    def test_normalization_and_nested_select_preserve_string_raw_guid(self):
        for guid in ("1", "18446744073709551615"):
            row = self.generated({"guid": {"raw": guid, "value": int(guid), "source": None}})
            self.assertEqual({"id": "fixture/volume", "name": "fixture/volume",
                              "pool": "fixture", "type": "VOLUME",
                              "guid": {"rawvalue": guid}}, self.project(row))
            self.assertNotIn("user_properties", row)

    def test_guid_raw_type_is_not_coerced_by_upstream(self):
        for value in (None, 42, True, "00042", "18446744073709551616"):
            with self.subTest(value=value):
                row = self.generated({"guid": {"raw": value, "value": value, "source": None}})
                observed = self.project(row)["guid"]["rawvalue"]
                self.assertIs(type(observed), type(value))
                self.assertEqual(value, observed)

    def test_absence_and_missing_nested_leaf(self):
        base = self.generated(None)
        expected = {"id": "fixture/volume", "name": "fixture/volume",
                    "pool": "fixture", "type": "VOLUME"}
        self.assertEqual(expected, self.project(base))
        self.assertEqual(expected, self.project({**base, "guid": {}}))
        # Upstream select_path terminates on a nonmapping value and retains
        # the parent field, rather than inventing a rawvalue child.
        self.assertEqual({**expected, "guid": None}, self.project({**base, "guid": None}))
        self.assertEqual({**expected, "guid": "42"}, self.project({**base, "guid": "42"}))
        with self.assertRaises(ValueError):
            self.project({**base, "guid": []})

    def test_minimized_selection_and_order(self):
        rows = [self.generated({"guid": {"raw": str(n), "value": n, "source": None}})
                for n in (12, 12, 13)]
        for row in rows:
            row["unrequested"] = {"generated": "do not project"}
        projected = self.filter.do_select(rows, FIELDS)
        self.assertEqual(["12", "12", "13"], [r["guid"]["rawvalue"] for r in projected])
        self.assertTrue(all(set(r) == set(FIELDS[:-1]) | {"guid"} for r in projected))
        self.assertTrue(all("unrequested" in r for r in rows))

    def test_internal_exclusion_is_not_host_inventory(self):
        for name in ("boot-pool", "boot-pool/root", "freenas-boot/x",
                     "fixture/.system", "fixture/ix-applications/a",
                     "fixture/ix-apps/a", "fixture/.ix-virt/a"):
            with self.subTest(name=name):
                self.assertTrue(self.ns["is_internal_dataset"](types.SimpleNamespace(name=name)))
        self.assertFalse(self.ns["is_internal_dataset"](types.SimpleNamespace(name="fixture/volume")))


if __name__ == "__main__":
    require(len(sys.argv) == 2, "usage: vendor_middleware_package_root")
    unittest.main(argv=[sys.argv[0]], verbosity=2)
