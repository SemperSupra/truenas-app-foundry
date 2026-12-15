#!/usr/bin/env python3
"""Exercise a local OCI image and two isolated KVM overlays on disposable Linux."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


def run(*args, timeout=30):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, timeout=timeout).stdout


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(layout, digest):
    def blob(key):
        algo, value = key.split(":")
        if algo != "sha256" or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError("invalid digest")
        path = layout / "blobs" / algo / value
        if sha(path) != value:
            raise ValueError("digest mismatch")
        return path
    index = json.loads((layout / "index.json").read_bytes())
    if [m["digest"] for m in index["manifests"]] != [digest]:
        raise ValueError("unexpected manifest")
    manifest = json.loads(blob(digest).read_bytes())
    for item in [manifest["config"], *manifest["layers"]]:
        if blob(item["digest"]).stat().st_size != item["size"]:
            raise ValueError("size mismatch")


def observe(tool, disk, endpoint):
    with subprocess.Popen(["qemu-system-x86_64", "-machine", "q35,accel=kvm",
                           "-smp", "1", "-m", "256M", "-nodefaults", "-S",
                           "-display", "none", "-monitor", "none", "-nic", "none",
                           "-drive", f"file={disk},format=qcow2,if=virtio",
                           "-qmp", f"unix:{endpoint},server=on,wait=off"]) as child:
        try:
            for _ in range(100):
                if endpoint.is_socket() or child.poll() is not None:
                    break
                time.sleep(.05)
            result = json.loads(run(tool, "-socket", endpoint, "-timeout", "8s", timeout=12))
            if result["running"] is not False or result["status"] not in ("prelaunch", "paused"):
                raise RuntimeError("unexpected state")
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
                raise
        if child.returncode != 0:
            raise RuntimeError("QEMU exit")
    endpoint.unlink(missing_ok=True)


def qualify(root, binary):
    layout = root / "oci"
    image = str(layout) + ":candidate"
    run("umoci", "init", "--layout", layout)
    run("umoci", "new", "--image", image)
    build = root / "build"
    run("umoci", "unpack", "--image", image, build)
    payload = build / "rootfs"
    shutil.copy2(binary, payload / "observer")
    run("qemu-img", "create", "-f", "qcow2", payload / "base", "64M")
    baseline = sha(payload / "base")
    run("umoci", "repack", "--image", image, build)
    digest = json.loads((layout / "index.json").read_bytes())["manifests"][0]["digest"]
    verify(layout, digest)
    try:
        verify(layout, "sha256:" + "0"*64)
    except ValueError:
        pass
    else:
        raise RuntimeError("wrong digest accepted")
    shutil.rmtree(build)
    print("verified OCI", digest, "wrong pin refused", flush=True)
    restored = root / "restored"
    run("umoci", "unpack", "--image", image, restored)
    tool, base = restored / "rootfs/observer", restored / "rootfs/base"
    if sha(tool) != sha(binary) or sha(base) != baseline:
        raise RuntimeError("restore mismatch")
    base.chmod(0o444)
    disks = [root / "a", root / "b"]
    for disk in disks:
        run("qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", base, disk)
    run("qemu-io", "-f", "qcow2", "-c", "write -P 0x61 0 4096", disks[0])
    for disk, pattern in zip(disks, ("0x61", "0x00")):
        run("qemu-io", "-f", "qcow2", "-c", f"read -P {pattern} 0 4096", disk)
        observe(tool, disk, root / "qmp.sock")
        print("verified overlay", disk.name, "CRE paused KVM and exit", flush=True)
    if sha(base) != baseline:
        raise RuntimeError("baseline changed")
    print("allocated bytes", sum(p.stat().st_blocks*512 for p in disks), "base unchanged")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="oci-cre-") as directory:
        qualify(Path(directory), Path(sys.argv[1]).resolve(strict=True))
    if Path(directory).exists():
        raise RuntimeError("residue")
    print("workspace retired")
