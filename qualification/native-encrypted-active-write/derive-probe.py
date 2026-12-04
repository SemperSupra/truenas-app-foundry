#!/usr/bin/env python3
"""Compose the proven restart probe with phase-specific active/recovered serial oracles."""
import pathlib,subprocess,sys
p=pathlib.Path(sys.argv[1])
prior=pathlib.Path(__file__).resolve().parents[1]/"native-encrypted-restart/derive-probe.py"
subprocess.run([sys.executable,str(prior),str(p)],check=True)
s=p.read_text()
def replace(a,b):
    global s
    assert s.count(a)==1,a
    s=s.replace(a,b)
replace('            pattern=re.compile(prefix+rb" ([0-9a-f-]{36}) RETAINED LOCKED")','''            if version:
                pattern=re.compile(prefix+rb" ([0-9a-f-]{36}) RETAINED LOCKED")
            else:
                marker=rb"(WRITER_ACTIVE)" if self.phase=="install_console" else rb"(RECOVERED_(?:ABSENT|PARTIAL|COMPLETE))"
                pattern=re.compile(prefix+rb" ([0-9a-f-]{36}) "+marker+rb"(?:\\r?\\n|$)")''')
replace('                        boot=match.group(1).decode()','''                        boot=match.group(1).decode()
                        if not version:obs["guest_oracle"]=match.group(2).decode()''')
replace('"scope":"synthetic-native-encrypted-retained-restart","target"','"scope":"synthetic-native-encrypted-active-write-recovery","target"')
replace('r["checks"].append("guest_console_locked_retained_full_bytes")','r["checks"].append("guest_writer_active_after_committed_fsync")')
replace('r["checks"].append("native_restart_fresh_boot_guest_crypto_locked_byte_exact")','r["checks"].append("native_restart_fresh_boot_committed_payload_recovered_and_locked")')
p.write_text(s)
