import hashlib,json,os,pathlib,sys,time
mode=sys.argv[1];root=pathlib.Path(sys.argv[2])
data=hashlib.shake_256(b"public synthetic durable commit").digest(8*1024*1024)
pending=hashlib.shake_256(b"public synthetic unacknowledged").digest(16*1024*1024)
def say(s):print("FDY_POWER "+s,flush=True)
def emit(x):say("METRIC "+json.dumps(x,separators=(",",":")))
if mode=="prepare":
    with (root/"committed").open("xb") as f:
        f.write(data);f.flush();os.fsync(f.fileno())
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)
    assert hashlib.sha256((root/"committed").read_bytes()).digest()==hashlib.sha256(data).digest()
    say("PASS committed-fsync")
    with (root/"pending").open("xb",buffering=0) as f:
        assert f.write(pending[:1024*1024])==1024*1024
        say("READY pending-unflushed-write")
        for i in range(1,16):
            time.sleep(.25);f.write(pending[i*1024*1024:(i+1)*1024*1024])
        # Do not acknowledge or fsync the pending write.
        time.sleep(90)
    sys.exit(91)
elif mode=="recover":
    assert hashlib.sha256((root/"committed").read_bytes()).digest()==hashlib.sha256(data).digest()
    say("PASS committed-integrity")
    p=root/"pending"
    if p.exists():
        observed=p.read_bytes()
        outcome="complete" if observed==pending else "partial-prefix" if observed==pending[:len(observed)] else "nonmatching"
        emit({"scenario":"unacknowledged-write","outcome":outcome,"bytes":len(observed),"intended_bytes":len(pending)})
    else:emit({"scenario":"unacknowledged-write","outcome":"absent","bytes":0,"intended_bytes":len(pending)})
else:raise SystemExit(2)
