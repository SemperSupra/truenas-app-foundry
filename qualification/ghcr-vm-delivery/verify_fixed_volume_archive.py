#!/usr/bin/env python3
"""Independent STATIC custody verification for one public synthetic VM artifact.

This never executes the guest, mounts a filesystem, changes storage, or asserts
native TrueNAS/provider admission. No secrets or private product bytes.
"""

import argparse
import hashlib
import json
import pathlib
import stat
import struct
import subprocess
import tempfile
import unittest
import zipfile

ARTIFACT_ID = 16514957579
RUN_ID = 48769837694
SOURCE = "55220a1178abd0282c5c0be30372113ced206a3d"
ZIP_SIZE = 303856192
ZIP_SHA256 = "48ab8bddce29cff4298e7d20e80416c7e66befa2e7e4394beb75ec64dd03ece2"
SYSTEM_SHA256 = "e23b09b30c6ca4e798f7d40e544a8cdc260d60e431be0874c19ce6c769232aed"
MATERIALIZATION = "sha256:afddcbe38130f3581ef3f67e95180e6bbe3e1f425a552368226305404e467df2"
VIRTUAL_BYTES = 6 * 1024**3
EXPECTED = {
    "v1/system.qcow2": (236388352, SYSTEM_SHA256),
    "v1/release.json": (2434, "e1d220c71b41996d61efa664dfa8b0f1495c0406d705302b71d60d1a0bef2b13"),
    "v1/packages.tsv": (4970, "e51a5df87066c9dea7dc557e1ad1ffb540a3eef984a9773b921002a5dfb2cd40"),
    "retained/config.raw": (16777216, "3d1f968d2caa694c4ea255a75b6700762ed571d9640fc2527e416acc8c5fbaf3"),
    "retained/dataa.raw": (348160, "b0ca82746bb2cd0c1abd711293e2b3548e371f8311caf1284ee87be650a9c78d"),
    "retained/datab.raw": (50331648, "0fb3b3902b9a8bb8f999cb1a43374af4a7e86efd544e255319a492fe0fb95a62"),
    "retained/spec.json": (365, "ba9d6cd1f76dbe1fecb7c29f4bc929f880381c4e042cc240dfed9b3c5ca0b31e"),
    "retained/spec.tsv": (239, "e50c844901f2e3385621df6016215ce5f81bebd80a01de6d47d48c856f358b87"),
}
RECEIPT_NAME = "build-receipt.json"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def sha256_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def scan_zip(path, expected, receipt_name, qcow_path=None):
    """Strict namespace/size/hash controls; extract QCOW2 only after preflight."""
    names = set(expected) | {receipt_name}
    metadata = {}
    with zipfile.ZipFile(path, "r") as bundle:
        infos = bundle.infolist()
        require(len(infos) == len(names), "ZIP member count")
        require({x.filename for x in infos} == names, "ZIP member names/duplicates")
        for entry in infos:
            require(not entry.is_dir() and entry.filename in names, "nonfile/unknown ZIP member")
            mode = (entry.external_attr >> 16) & 0xFFFF
            require(not stat.S_ISLNK(mode) and not (entry.flag_bits & 1), "symlink/encrypted entry")
            max_size = expected.get(entry.filename, (8192, ""))[0]
            require(0 < entry.file_size <= max_size, "ZIP uncompressed member size")
            require(entry.compress_size <= max_size + 1024, "ZIP expansion bound")
        for entry in infos:
            digest = hashlib.sha256()
            head = bytearray()
            with bundle.open(entry) as stream:
                output = open(qcow_path, "wb") if qcow_path is not None and entry.filename == "v1/system.qcow2" else None
                try:
                    while True:
                        chunk = stream.read(1024 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                        if len(head) < 80:
                            head.extend(chunk[:80-len(head)])
                        if output is not None:
                            output.write(chunk)
                finally:
                    if output is not None:
                        output.close()
            actual = (entry.file_size, digest.hexdigest())
            if entry.filename in expected:
                require(actual == expected[entry.filename], "exact member bytes/digest: " + entry.filename)
            if entry.filename == "v1/system.qcow2":
                require(len(head) >= 36, "short QCOW2 header")
                magic, version, backing_offset, backing_size, cluster_bits, size, crypt_method = struct.unpack(">IIQIIQI", head[:36])
                require(magic == 0x514649FB and version in (2, 3), "QCOW2 header/version")
                require(backing_offset == 0 and backing_size == 0, "QCOW2 backing prohibited")
                require(size == VIRTUAL_BYTES and crypt_method == 0 and 9 <= cluster_bits <= 21, "QCOW2 geometry")
            if entry.filename == receipt_name:
                require(entry.file_size <= 8192, "bounded original receipt")
                metadata[receipt_name] = json.loads(bundle.read(receipt_name))
            elif entry.filename in ("v1/release.json", "retained/spec.json", "v1/packages.tsv"):
                with bundle.open(entry) as stream:
                    contents = stream.read(expected[entry.filename][0] + 1)
                if entry.filename.endswith(".json"):
                    metadata[entry.filename] = json.loads(contents)
                else:
                    metadata[entry.filename] = contents.decode("utf-8")
    return metadata


def validate_metadata(meta):
    build = meta[RECEIPT_NAME]
    release = meta["v1/release.json"]
    spec = meta["retained/spec.json"]
    require(build.get("classification") == "PUBLIC_FIXED_VOLUME_VM_BUILT_NOT_ADMITTED", "build classification")
    require(build.get("source_sha") == SOURCE and release.get("source_sha") == SOURCE, "source binding")
    require(release.get("scope") == "synthetic-only" and release.get("version") == f"0.0.1-rdte.{RUN_ID}.1", "synthetic version")
    require(release.get("materialization_identity") == MATERIALIZATION and build.get("materialization_identity") == MATERIALIZATION, "materialization binding")
    require(release.get("disk_bytes") == EXPECTED["v1/system.qcow2"][0] and release.get("virtual_bytes") == VIRTUAL_BYTES, "disk geometry")
    envelope = release.get("envelope", {})
    require(envelope.get("kind") == "vm" and envelope.get("product_id") == "linux-storage-fixture", "public fixture kind")
    require(envelope.get("artifact", {}).get("sha256") == "sha256:" + SYSTEM_SHA256, "envelope/system binding")
    require(envelope.get("target", {}).get("adapter") == "truenas-native-vm" and envelope.get("target", {}).get("version") == "25.10.7", "target binding")
    expected_filemap = {k: {"bytes": v[0], "sha256": v[1]} for k,v in EXPECTED.items()}
    require(build.get("files") == expected_filemap, "receipt file map")
    require(set(spec) == {"config", "dataa", "datab"}, "retained slots")
    for key in spec:
        require(spec[key] == {"size": EXPECTED[f"retained/{key}.raw"][0], "sha256": EXPECTED[f"retained/{key}.raw"][1]}, "retained identities")
    require(build.get("native_geometry_candidate") == {"dataa":{"volsize":348160,"volblocksize":"4K","native_verified":False}}, "candidate geometry only")
    for flag in ("native_executed", "native_launch_authorized", "read_only_effect_verified", "product_acceptance_inferred"):
        require(build.get(flag) is False, "unqualified scope flag: " + flag)
    names = [line.split("\t",1)[0] for line in meta["v1/packages.tsv"].splitlines()]
    require(len(names) == len(set(names)) and "cryptsetup-bin" in names, "package inventory")
    require(not set(names).intersection({"veracrypt", "veracrypt-console", "openssh-server", "samba-ad-dc"}), "prohibited package")


def inspect_qcow(path):
    info = subprocess.run(["qemu-img", "info", "--output=json", str(path)], capture_output=True, text=True, check=True, timeout=60)
    obj = json.loads(info.stdout)
    require(obj.get("format") == "qcow2" and obj.get("virtual-size") == VIRTUAL_BYTES, "qemu-img info")
    require(not obj.get("backing-filename") and not obj.get("full-backing-filename"), "no external QCOW2 backing")
    check = subprocess.run(["qemu-img", "check", "-f", "qcow2", str(path)], capture_output=True, text=True, timeout=120)
    require(check.returncode == 0, "qemu-img check: " + (check.stderr or check.stdout)[-500:])
    return {"qemu_img_info":"pass", "qemu_img_check":"pass", "no_backing":"pass"}


def verify(path, output):
    path = pathlib.Path(path)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size == ZIP_SIZE, "original archive size")
    require(sha256_file(path) == ZIP_SHA256, "original archive SHA256")
    with tempfile.TemporaryDirectory(prefix="fdy-fixed-control-") as temp:
        qcow = pathlib.Path(temp)/"system.qcow2"
        meta = scan_zip(path, EXPECTED, RECEIPT_NAME, qcow)
        validate_metadata(meta)
        static = inspect_qcow(qcow)
    receipt = {"classification":"PUBLIC_FIXED_VOLUME_ARCHIVE_STATICALLY_VERIFIED_NOT_ADMITTED",
               "archive_id":ARTIFACT_ID, "source_run":RUN_ID, "source_sha":SOURCE,
               "archive_bytes":ZIP_SIZE,"archive_sha256":ZIP_SHA256,
               "file_hashes_checked":len(EXPECTED), "receipt_metadata_checked":True,
               "qcow2_static":static, "native_executed":False,
               "independent_native_effect_witness":False,"native_launch_authorized":False,
               "private_product_qualified":False, "site_or_hil_ready":False}
    pathlib.Path(output).write_text(json.dumps(receipt,sort_keys=True,indent=2)+"\n")
    print(json.dumps(receipt,sort_keys=True))


class ScannerTests(unittest.TestCase):
    def test_strict_archive_member_names(self):
        with tempfile.TemporaryDirectory() as root:
            archive = pathlib.Path(root)/"fixture.zip"
            with zipfile.ZipFile(archive,"w") as z:
                z.writestr("f.txt", "data")
                z.writestr("extra.txt", "data")
            with self.assertRaisesRegex(ValueError, "member names/duplicates"):
                scan_zip(archive,{"f.txt":(4,hashlib.sha256(b"data").hexdigest())},"receipt.json")

    def test_refuse_duplicate_names(self):
        import warnings
        with tempfile.TemporaryDirectory() as root:
            archive = pathlib.Path(root)/"fixture.zip"
            with warnings.catch_warnings():
                warnings.simplefilter("ignore",UserWarning)
                with zipfile.ZipFile(archive,"w") as z:
                    z.writestr("f.txt", "data")
                    z.writestr("f.txt", "data")
                    z.writestr("receipt.json", "{}")
            with self.assertRaisesRegex(ValueError, "member count"):
                scan_zip(archive,{"f.txt":(4,hashlib.sha256(b"data").hexdigest())},"receipt.json")

    def test_refuse_symlink(self):
        with tempfile.TemporaryDirectory() as root:
            archive = pathlib.Path(root)/"fixture.zip"
            with zipfile.ZipFile(archive,"w") as z:
                info = zipfile.ZipInfo("f.txt"); info.create_system=3;info.external_attr=(stat.S_IFLNK|0o777)<<16
                z.writestr(info,"data")
                z.writestr("receipt.json","{}")
            with self.assertRaisesRegex(ValueError, "symlink"):
                scan_zip(archive,{"f.txt":(4,hashlib.sha256(b"data").hexdigest())},"receipt.json")

    def test_refuse_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as root:
            archive = pathlib.Path(root)/"fixture.zip"
            with zipfile.ZipFile(archive,"w") as z:
                z.writestr("f.txt", "bad!")
                z.writestr("receipt.json", "{}")
            with self.assertRaisesRegex(ValueError, "exact member"):
                scan_zip(archive,{"f.txt":(4,hashlib.sha256(b"data").hexdigest())},"receipt.json")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("archive",nargs="?")
    parser.add_argument("receipt",nargs="?")
    parser.add_argument("--selftest",action="store_true")
    args=parser.parse_args()
    if args.selftest:
        suite=unittest.defaultTestLoader.loadTestsFromTestCase(ScannerTests)
        result=unittest.TextTestRunner(verbosity=2).run(suite)
        raise SystemExit(0 if result.wasSuccessful() else 1)
    parser.error("archive and receipt required") if not args.archive or not args.receipt else None
    verify(args.archive,args.receipt)


if __name__=="__main__":
    main()
