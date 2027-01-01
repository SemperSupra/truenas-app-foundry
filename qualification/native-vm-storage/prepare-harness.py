#!/usr/bin/env python3
"""Bind a fixed native consumer into a temporary copy of the existing T3 lab."""
import pathlib,shutil,sys,subprocess
root=pathlib.Path(sys.argv[1]).resolve()
target=pathlib.Path(sys.argv[2]).resolve()
vendor=root/"tools/rdte/vendor/truenas-kvm"
subprocess.run(["python3","-m","unittest","-v","tools/rdte/test_foundry_vendored_truenas_t2.py"],cwd=root,check=True)
shutil.copytree(vendor,target)
script=target/"scripts/gha_kvm_truenas_rdte.sh"
s=script.read_text()
needle='\nif [[ "$RUNG" == "t3" ]]; then\n  if [[ "$COMPUTE_FIXTURE" == "container-c0" ]]; then'
assert s.count(needle)==1
hook=r'''
if [[ "$RUNG" == "t3" && "$COMPUTE_FIXTURE" == "none" ]]; then
  PYTHONPATH="$FOUNDRY_FIXTURE_ROOT:$SCRIPT_DIR" python3 "$FOUNDRY_FIXTURE_ROOT/qualification/native-vm-storage/native-probe.py" \
    --host 127.0.0.1 --port "$MIDDLEWARE_PORT" "${MIDDLEWARE_TLS_ARG[@]}" \
    --password-file "$PASSWORD_FILE" --pool "$DATA_POOL_NAME" \
    --artifact-dir "$FOUNDRY_FIXTURE_ARTIFACT" --out "$FOUNDRY_FIXTURE_RECEIPT" ||
    fail_evidence ORACLE_FAILURE native-vm-storage "native fixture did not satisfy its separate oracle"
  write_receipt SUPPORTED true native-vm-storage "disposable native VM fixture completed separate receipt; not appliance qualification"
  exit 0
fi
'''
s=s.replace(needle,"\n"+hook+needle)
assert s.count('DATA_DISK_SIZE="8G"')==1
s=s.replace('DATA_DISK_SIZE="8G"','DATA_DISK_SIZE="16G"')
script.write_text(s)
