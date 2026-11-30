#!/usr/bin/env python3
"""Use existing exact vendored T3 lab; add a single loopback-only fixture port."""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"scripts/gha_kvm_truenas_rdte.sh"
s=p.read_text()
def replace(a,b):
    global s
    assert s.count(a)==1,a[:80]
    s=s.replace(a,b)
replace('LITELLM_HOST_PORT=""', '''FOUNDRY_FIXTURE_ISCSI_PORT="$(python3 - <<'PY2'
import socket
s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()
PY2
)"
[[ "$FOUNDRY_FIXTURE_ISCSI_PORT" != "$HTTP_PORT" && "$FOUNDRY_FIXTURE_ISCSI_PORT" != "$HTTPS_PORT" ]] || fail_evidence HARNESS_FAILURE preflight "fixture port collision"
export FOUNDRY_FIXTURE_ISCSI_PORT
LITELLM_HOST_PORT=""''')
replace('-netdev "user,id=net0,hostfwd=tcp:127.0.0.1:$HTTP_PORT-:80,hostfwd=tcp:127.0.0.1:$HTTPS_PORT-:443', '-netdev "user,id=net0,restrict=on,hostfwd=tcp:127.0.0.1:$FOUNDRY_FIXTURE_ISCSI_PORT-:3260,hostfwd=tcp:127.0.0.1:$HTTP_PORT-:80,hostfwd=tcp:127.0.0.1:$HTTPS_PORT-:443')
replace('qualification/native-vm-storage/native-probe.py','qualification/native-iscsi-readonly/probe.py')
p.write_text(s)
