#!/usr/bin/env python3
"""Source-pinned one-use public vendor hook; original shared source remains unchanged."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

VENDOR_GIT_BLOB="aee419c4a97829da4d2d7e833aa070d943b2f66e"
MARKER="""if [[ "$RUNG" == "t2" ]]; then
  write_receipt SUPPORTED true installed-middleware "vendor installer completed and installed TrueNAS middleware authenticated and answered health methods"
  exit 0
fi
"""
PATCH="""if [[ "$RUNG" == "t2" ]]; then
  if [[ "$VERSION" != "25.10.7" || "$R81_STOCK_ACCOUNT_PROBE" != "exact-public-25107" ]]; then
    fail_evidence HARNESS_FAILURE native-account "only public exact-stock 25.10.7 fixture is admitted"
  fi
  ACCOUNT_PROBE_OUT="$OUT.account.json"
  R81_TLS=""
  if [[ "$MIDDLEWARE_PORT" == "$HTTPS_PORT" ]]; then
    R81_TLS="--tls"
  fi
  python3 "$SCRIPT_DIR/../../../fixtures/public-stock-25107-account/guest.py" \\
    --host 127.0.0.1 --port "$MIDDLEWARE_PORT" $R81_TLS \\
    --password-file "$PASSWORD_FILE" --target-version "$VERSION" \\
    --out "$ACCOUNT_PROBE_OUT" --timeout 8 || true
  if python3 - "$ACCOUNT_PROBE_OUT" <<'PY_R81'
import json,pathlib,sys
p=pathlib.Path(sys.argv[1])
if not p.exists():
    raise SystemExit(2)
v=json.loads(p.read_text(encoding="utf-8"))
if (v.get("schema")!="public.stock-25107-account-native/v1"
    or v.get("classification")!="SUPPORTED"
    or v.get("native_login_and_logout_evidence") is not True
    or v.get("private_product_tested") is not False
    or not v.get("checks")
    or not all(s=="PASS" for s in v["checks"].values())
    or not v.get("cleanup")
    or not all(s in ("PASS","NOT_CREATED") for s in v["cleanup"].values())):
    raise SystemExit(2)
PY_R81
  then
    :
  else
    fail_evidence ORACLE_FAILURE native-account "native public account lifecycle incomplete"
  fi
  write_receipt SUPPORTED true installed-middleware "public stock 25.10.7 native account lifecycle observed; private product NOT_TESTED"
  exit 0
fi
"""


def git_blob(data: bytes)->str:
    return hashlib.sha1(b"blob "+str(len(data)).encode()+b"\x00"+data).hexdigest()


def apply(source: bytes)->bytes:
    if git_blob(source)!=VENDOR_GIT_BLOB:
        raise ValueError("reviewed vendor source identity mismatch")
    text=source.decode("utf-8")
    if text.count(MARKER)!=1:
        raise ValueError("vendor T2 anchor not unique")
    return text.replace(MARKER,PATCH).encode("utf-8")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--vendor",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    if args.vendor.resolve()==args.out.resolve():
        raise SystemExit("refuse to overwrite reviewed vendor source")
    if args.vendor.parent.resolve()!=args.out.parent.resolve():
        raise SystemExit("derived runner must be beside public vendor modules")
    candidate=apply(args.vendor.read_bytes())
    args.out.write_bytes(candidate)
    args.out.chmod(0o755)
    print("R81_EXACT_PUBLIC_PATCH_SHA256",hashlib.sha256(candidate).hexdigest())


if __name__=="__main__":
    main()
