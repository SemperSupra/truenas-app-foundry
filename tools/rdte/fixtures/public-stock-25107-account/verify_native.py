#!/usr/bin/env python3
"""Sanitize only public TrueNAS 25.10.7 T2 + synthetic account outputs."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re

REQUIRED_NATIVE=("vendor_iso_digest","installer_rpc_readonly",
                 "installer_install_completed","installed_middleware_authenticated")
REQUIRED_PHASES=("supplementary_login","removed_group","restored_group","old_password",
                 "new_password","locked","unlocked","deleted")

# The verifier must demand each actual checked predicate, never just one
# arbitrary green field sharing a phase-name prefix.
REQUIRED_CHECKS=(
    "fresh_disposable_admin", "stock_25_10_7",
    "primary_group_id", "primary_gid", "eligible_group_id", "eligible_gid",
    "distinct_primary_and_eligible", "empty_role_privilege",
    "created_local_user", "supplementary_only_login_group",
    "removed_group_auth_err", "old_password_auth_err",
    "locked_auth_err", "deleted_auth_err", "deleted_user_absent",
)
for _label in ("supplementary_login", "restored_group", "new_password", "unlocked"):
    REQUIRED_CHECKS += tuple(_label+"_"+suffix for suffix in (
        "success", "strict_local_authority", "fresh_me", "logout",
        "post_logout_typed_denial"))
for _label in ("restored_group", "new_password", "unlocked"):
    REQUIRED_CHECKS += (_label+"_same_native_uid",)


def evaluate(native: dict, account: dict, guest_absent: bool, head: str) -> dict:
    version=(native.get("target") or {}).get("version")
    oracles=native.get("oracles") or {}
    checks=account.get("checks") or {}
    cleanup=account.get("cleanup") or {}
    status=(native.get("classification")=="SUPPORTED"
            and native.get("oracleSatisfied") is True
            and version=="25.10.7"
            and (native.get("target") or {}).get("rung")=="T2"
            and all(oracles.get(k) is True for k in REQUIRED_NATIVE)
            and isinstance(native.get("source",{}).get("observed_sha256"),str)
            and bool(re.fullmatch(r"[a-f0-9]{64}",native.get("source",{}).get("observed_sha256","")))
            and native.get("source",{}).get("observed_sha256")
                ==native.get("source",{}).get("expected_sha256")
            and guest_absent
            and account.get("schema")=="public.stock-25107-account-native/v1"
            and account.get("target_version")=="25.10.7"
            and account.get("classification")=="SUPPORTED"
            and account.get("lifecycle")=="EIGHT_STOCK_PHASES_OBSERVED"
            and account.get("native_login_and_logout_evidence") is True
            and account.get("private_product_tested") is False
            and account.get("credentials_in_receipt") is False
            and bool(checks)
            and all(checks.get(k)=="PASS" for k in REQUIRED_CHECKS)
            and all(s=="PASS" for s in checks.values())
            and all(cleanup.get(k)=="PASS" for k in ("user","privilege","groups","admin_logout")))
    # Each lifecycle cell has at least one verified per-phase check.
    phase_checks=all(any(k.startswith(p+"_") for k in checks) for p in REQUIRED_PHASES)
    status=bool(status and phase_checks)
    first=str(account.get("first_failure") or "NONE")
    if not re.fullmatch(r"[a-zA-Z0-9_]{1,64}",first):
        first="REDACTED"
    return {"schema":"public.stock-25107-account-qualification/v1",
            "source_sha":head if re.fullmatch(r"[a-f0-9]{40}",head) else "UNKNOWN",
            "stock_platform_t2":native.get("classification")=="SUPPORTED",
            "version":"25.10.7",
            "classification":"PUBLIC_STOCK_ACCOUNT_PASS" if status else "HOLD_NATIVE_ORACLE",
            "native_account_lifecycle":status,
            "phase_prefixes_observed":sum(any(k.startswith(p+"_") for k in checks) for p in REQUIRED_PHASES),
            "checks_passed":sum(v=="PASS" for v in checks.values()),
            "checks_failed":sum(v!="PASS" for v in checks.values()),
            "cleanup_verified":bool(cleanup) and all(v=="PASS" for v in cleanup.values()),
            "guest_state_absent":guest_absent,
            "first_failure":first,
            "private_product_tested":False,
            "private_source_or_credential_in_runner":False,
            "installed_private_app_tested":False,
            "real_credential_provider_tested":False,
            "deployment_accepted":False}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--native",type=Path,required=True)
    parser.add_argument("--account",type=Path,required=True)
    parser.add_argument("--state-dir",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    def read(path):
        try:return json.loads(path.read_text())
        except (OSError,ValueError):return {}
    result=evaluate(read(args.native),read(args.account),
                    not args.state_dir.exists(),os.getenv("GITHUB_SHA",""))
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(result,sort_keys=True,indent=2)+"\n")
    print(json.dumps({"classification":result["classification"],
                      "native_account_lifecycle":result["native_account_lifecycle"],
                      "guest_state_absent":result["guest_state_absent"]},sort_keys=True))
    return 0 if result["classification"]=="PUBLIC_STOCK_ACCOUNT_PASS" else 1

if __name__=="__main__":
    raise SystemExit(main())
