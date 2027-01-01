"""Exercise two real SMB trees using the standard smbclient binary."""
import pathlib, subprocess, sys, time
w, cfg = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
def args(share):
    return ["smbclient", f"//127.0.0.1/{share}", "-p", "1445",
            "-t", "3", "-A", str(w/"reader.auth"), "--client-protection=encrypt", "-m", "SMB3"]
def command(share, cmd):
    return subprocess.run(args(share)+["-c",cmd], capture_output=True, text=True, timeout=15)
def wait_file(path, expected):
    for _ in range(100):
        if path.is_file() and path.read_text()==expected: return
        time.sleep(.1)
    raise AssertionError("positive SMB read did not complete")
def send(p, line):
    p.stdin.write(line+"\n"); p.stdin.flush()
with (w/"session.log").open("w") as log:
    p=subprocess.Popen(args("alpha"), stdin=subprocess.PIPE, stdout=log, stderr=log, text=True)
    try:
        send(p, f"get marker.txt {w/'session-before'}")
        wait_file(w/"session-before", "alpha-marker\n")
        # Deny new tree admission before revoking the existing tree.
        cfg.write_text(cfg.read_text().replace("[alpha]\n","[alpha]\n  available = no\n"))
        subprocess.run(["testparm","-s",str(cfg)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for msg in (["reload-config"],["close-share","alpha"]):
            subprocess.run(["smbcontrol","-s",str(cfg),"smbd"]+msg, check=True, timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(40):
            denied=command("alpha","ls")
            if denied.returncode and ("NT_STATUS_BAD_NETWORK_NAME" in denied.stdout+denied.stderr or
                                       "NT_STATUS_ACCESS_DENIED" in denied.stdout+denied.stderr): break
            time.sleep(.25)
        else: raise AssertionError("new tree admission not denied")
        if p.poll() is None:
            try:
                send(p, f"get marker.txt {w/'session-after'}")
                send(p, "quit")
            except BrokenPipeError: pass
        if p.stdin and not p.stdin.closed:
            p.stdin.close()
        p.wait(timeout=20)
        log.flush()
        transcript = (w/"session.log").read_text(errors="replace")
        assert not (w/"session-after").exists(), "existing tree read succeeded"
        assert p.returncode != 0 or any(code in transcript for code in (
            "NT_STATUS_NETWORK_NAME_DELETED", "NT_STATUS_BAD_NETWORK_NAME",
            "NT_STATUS_ACCESS_DENIED", "NT_STATUS_CONNECTION_DISCONNECTED",
            "NT_STATUS_USER_SESSION_DELETED", "NT_STATUS_INVALID_HANDLE",
            "NT_STATUS_CONNECTION_RESET", "NT_STATUS_CONNECTION_ABORTED",
        )), "existing session did not provide an explicit disconnect/denial"
        assert command("beta",f"get marker.txt {w/'beta-after'}").returncode==0
        assert (w/"beta-after").read_text()=="beta-marker\n"
    finally:
        if p.poll() is None:
            p.terminate()
            try: p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill(); p.wait(timeout=5)
