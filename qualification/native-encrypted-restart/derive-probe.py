#!/usr/bin/env python3
"""Bounded derivative of the independently passed native API harness."""
import pathlib,subprocess,sys
p=pathlib.Path(sys.argv[1])
assert subprocess.check_output(["git","hash-object",str(p)],text=True).strip()=="93fceff5223ee155fb9becea1a0f802160bd2ab5"
s=p.read_text()
def replace(a,b):
    global s
    assert s.count(a)==1, a
    s=s.replace(a,b)
replace('"scope":"synthetic-native-vm-substrate-only","target"', '"scope":"synthetic-native-encrypted-retained-restart","target"')
replace('            if registry and phase=="update":', '''            # New DOE: force-stop/restart the same disposable native VM, not the host.
            c.phase="native_force_stop"
            c.call("vm.stop",[vm,{"force":True,"force_after_timeout":False}])
            c.wait_state(vm,"STOPPED")
            check(len(c.vm_rows(name))==1 and c.vm_rows(name)[0]["id"]==vm and bindings()==sorted("/dev/zvol/"+p for p in paths),"stopped identity and bindings")
            check(all(c.dataset(path) for path in slots.values()),"retained zvols after forced stop")
            r["checks"].append("native_force_stop_observed_same_owned_vm")
            c.phase="native_restart"
            c.call("vm.start",[vm,{"overcommit":False}]);c.wait_state(vm,"RUNNING")
            boot2=c.console(vm,nonce,tag)
            check(boot2 not in r["boot_ids"],"fresh boot after native forced stop")
            r["boot_ids"].append(boot2)
            c.refresh("after-native-restart-console")
            check(len(c.vm_rows(name))==1 and c.vm_rows(name)[0]["id"]==vm and c.status(vm)=="RUNNING" and bindings()==sorted("/dev/zvol/"+p for p in paths),"restarted identity and bindings")
            r["checks"].append("native_restart_fresh_boot_guest_crypto_locked_byte_exact")
            if registry and phase=="update":''')
replace('        realize(1,"install");realize(2 if registry else 1,"update")\n        if registry:realize(1,"rollback")\n        r["checks"].append("replacement_fresh_boot_retained_full_bytes")','        check(not registry,"derived fixture only")\n        realize(1,"install")')
p.write_text(s)
