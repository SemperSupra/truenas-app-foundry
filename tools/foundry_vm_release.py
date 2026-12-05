#!/usr/bin/env python3
"""Target-neutral VM release identity and target-specific envelope projection.

Offline only: no registry credentials, host API, deployment, or support claim.
The caller must independently verify registry bytes, conversion and runtime.
"""
from __future__ import annotations
import re
from typing import Any
from tools.foundry_workload_artifact import (
    ADAPTERS, WorkloadContractError, canonical_digest, closed, digest, identifier,
    inspect_artifact,
)
from tools.foundry_retained_state import state_contract, inspect_layout

SCHEMA="foundry-portable-vm-release/v1"
PROFILE="foundry-vm-target-profile/v1"
REGISTRY_REF=re.compile(r"ghcr\.io/[a-z0-9][a-z0-9_.-]*(?:/[a-z0-9][a-z0-9_.-]*)+@sha256:[0-9a-f]{64}")
BUSES={
    "truenas-native-vm":{"virtio"},
    "qemu-vm":{"virtio","virtio-scsi"},
    "libvirt-vm":{"virtio","virtio-scsi"},
    "proxmox-vm":{"virtio","virtio-scsi"},
    "hyperv-vm":{"scsi"},
}
def require(ok: Any, label: str):
    if not ok: raise WorkloadContractError(label)

def inspect_release(value: Any, retained: Any) -> dict[str,Any]:
    r=closed(value,{"schema","product_id","build_sha256","source_revision","registry_ref",
                    "architecture","firmware","secure_boot","locked_start","system","data"},"portable release")
    require(r["schema"]==SCHEMA,"portable release schema")
    identifier(r["product_id"],"product")
    digest(r["build_sha256"],"common build")
    require(isinstance(r["source_revision"],str) and re.fullmatch(r"[a-f0-9]{40}",r["source_revision"]),"exact source revision")
    require(isinstance(r["registry_ref"],str) and REGISTRY_REF.fullmatch(r["registry_ref"]),"immutable GHCR manifest reference required")
    require(r["architecture"] in ("amd64","arm64") and r["firmware"]=="uefi","architecture/firmware")
    # Identity-stage contract does not silently select a firmware security policy.
    require(r["secure_boot"] in ("required","unqualified"),"explicit secure boot requirement")
    require(r["locked_start"] is True,"locked start required")
    system=closed(r["system"],{"format","sha256","virtual_bytes","packages_sha256"},"SYSTEM")
    require(system["format"] in ("raw","qcow2"),"canonical standalone disk format")
    digest(system["sha256"],"source disk")
    digest(system["packages_sha256"],"package inventory")
    require(type(system["virtual_bytes"]) is int and system["virtual_bytes"]>0 and system["virtual_bytes"]%512==0,"virtual disk size")
    data=closed(r["data"],{"policy","contract_sha256"},"retained data")
    require(data["policy"]=="retain-data","retained state policy")
    layout=state_contract(retained)
    require(data["contract_sha256"]==canonical_digest(layout),"retained contract binding")
    return {"schema":"foundry-portable-vm-release-inspection/v1",
            "release_identity":canonical_digest(r),
            "build_identity":canonical_digest({"product_id":r["product_id"],"kind":"vm",
                  "build_sha256":r["build_sha256"],"data_contract_sha256":data["contract_sha256"]}),
            "status":"IDENTITY_ONLY","apply_authorized":False,"runtime_qualified":False,
            "storage_delete_authorized":False}

def project_target(release: Any, retained: Any, profile: Any, disk: Any) -> dict[str,Any]:
    identity=inspect_release(release,retained)
    p=closed(profile,{"schema","adapter","platform","version","architecture","firmware",
                      "secure_boot","disk_bus","disk_format"},"target profile")
    require(p["schema"]==PROFILE,"target profile schema")
    adapter=identifier(p["adapter"],"adapter")
    spec=ADAPTERS.get(adapter)
    require(adapter in BUSES and spec is not None and spec[0]=="vm" and spec[1]==p["platform"],"VM target family")
    require(p["architecture"]==release["architecture"] and p["firmware"]==release["firmware"],"architecture/firmware mismatch")
    require(p["secure_boot"]==release["secure_boot"],"security requirement drift")
    require(p["disk_bus"] in BUSES[adapter] and p["disk_format"] in spec[2],"target disk mapping")
    d=closed(disk,{"format","sha256","virtual_bytes"},"target disk")
    require(d["format"]==p["disk_format"] and d["virtual_bytes"]==release["system"]["virtual_bytes"],"target disk shape")
    digest(d["sha256"],"target disk")
    e={"schema":"foundry-workload-artifact/v1","product_id":release["product_id"],"kind":"vm",
       "build_sha256":release["build_sha256"],
       "target":{"adapter":adapter,"platform":p["platform"],"version":p["version"],"profile_sha256":canonical_digest(p)},
       "artifact":{"format":d["format"],"sha256":d["sha256"]},"data":release["data"]}
    i=inspect_artifact(e)
    require(i["build_identity"]==identity["build_identity"],"common build drift")
    inspect_layout(e,retained)
    return {"schema":"foundry-vm-target-projection/v1","status":"IDENTITY_ONLY",
            "release_identity":identity["release_identity"],"build_identity":i["build_identity"],
            "materialization_identity":i["materialization_identity"],"envelope":e,
            "target_profile":p,"apply_authorized":False,"runtime_qualified":False,
            "storage_delete_authorized":False}
