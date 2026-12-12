"""Synthetic API-shape qualification; never contacts native middleware."""
import copy
import unittest

import bce_native_consumer as bce
import bce_native_retention as retention
import bce_native_readback as readback

GRAPH = "b" * 64


def fixture(marker="before"):
    def fs(name, inode, mode, size):
        root = name == ""
        return {"realpath": bce.MOUNT + ("/" + name if name else ""),
                "type": "DIRECTORY" if root else "FILE", "mode": mode,
                "is_mountpoint": root, "is_ctldir": False, "dev": 42,
                "mount_id": 51, "inode": inode, "btime": 1760000000.125,
                "uid": 65532, "acl": False, "size": size, "nlink": 1}
    return {"dataset_rows": [{"id": bce.DATASET, "name": bce.DATASET,
                             "type": "FILESYSTEM", "mountpoint": bce.MOUNT,
                             "user_properties": {readback.OWNER_PROPERTY:
                                                 {"value": bce.OWNER, "source": "LOCAL"}}}],
            "root_stat": fs("", 1, 0o40700, 4),
            "root_statfs": {"fstype": "zfs", "source": bce.DATASET,
                            "dest": bce.MOUNT, "fsid": "1234"},
            "file_stats": {"password": fs("password", 2, 0o100400, 32),
                           "graph.json": fs("graph.json", 3, 0o100400, 120)},
            "graph_sha256": GRAPH, "observed_target": "TrueNAS-" + bce.TARGET,
            "session_identity": "fixture-session", "observation_id": marker}


class ReadbackTests(unittest.TestCase):
    def test_existing_retention_oracle_accepts_mapped_readbacks(self):
        baseline = readback.map_readbacks(**fixture())
        self.assertEqual(baseline["files"]["password"]["mode"], "0400")
        self.assertNotIn("sha256", baseline["files"]["password"])
        self.assertEqual(retention.verify_retained(
            baseline, readback.map_readbacks(**fixture("after")), GRAPH)["native_F2_F6"],
            "NOT_RUN")

    def test_dataset_ownership_and_mount_source(self):
        for key, value in (("id", "foreign"), ("name", "foreign"),
                           ("type", "VOLUME"), ("mountpoint", "/foreign")):
            f = fixture()
            f["dataset_rows"][0][key] = value
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                readback.map_readbacks(**f)
        for value in (None, {}, {"value": bce.OWNER, "source": "INHERITED"},
                      {"value": "foreign", "source": "LOCAL"}):
            f = fixture()
            f["dataset_rows"][0]["user_properties"][readback.OWNER_PROPERTY] = value
            with self.subTest(value=value), self.assertRaises(bce.ContractError):
                readback.map_readbacks(**f)
        for key, value in (("source", "foreign"), ("dest", "/foreign"),
                           ("fstype", "ext4"), ("fsid", "")):
            f = fixture()
            f["root_statfs"][key] = value
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                readback.map_readbacks(**f)

    def test_native_stat_path_type_mode_and_link_guard(self):
        for key, value in (("realpath", "/foreign"), ("type", "SYMLINK"),
                           ("mode", 0o120400), ("mode", 0o100640),
                           ("uid", True), ("acl", True), ("is_ctldir", True),
                           ("is_mountpoint", True), ("nlink", 2),
                           ("mount_id", 99), ("dev", 99), ("inode", 0),
                           ("inode", 3), ("btime", 0), ("btime", float("nan"))):
            f = fixture()
            f["file_stats"]["password"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(bce.ContractError):
                readback.map_readbacks(**f)

    def test_replacement_same_size_is_rejected(self):
        baseline = readback.map_readbacks(**fixture())
        for part, key, value in (("root_stat", "inode", 9),
                                 ("root_statfs", "fsid", "9876")):
            f = fixture("after")
            f[part][key] = value
            with self.subTest(part=part), self.assertRaises(bce.ContractError):
                retention.verify_retained(baseline, readback.map_readbacks(**f), GRAPH)
        for key, value in (("inode", 10), ("btime", 1760000001.125)):
            f = fixture("after")
            f["file_stats"]["password"][key] = value
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                retention.verify_retained(baseline, readback.map_readbacks(**f), GRAPH)

    def test_missing_and_foreign_session_inputs(self):
        for key, value in (("dataset_rows", []), ("observed_target", "25.10.7"),
                           ("observation_id", ""), ("session_identity", None),
                           ("file_stats", {}), ("graph_sha256", None)):
            f = fixture()
            f[key] = value
            with self.subTest(key=key), self.assertRaises(bce.ContractError):
                readback.map_readbacks(**f)


if __name__ == "__main__":
    unittest.main()
