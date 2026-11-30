import hashlib, json, os, pathlib, sys, time
action=sys.argv[1]
root=pathlib.Path(sys.argv[2])
def digest(p):
    with p.open("rb") as f: return hashlib.file_digest(f,"sha256").hexdigest()
if action=="manifest":
    print(json.dumps({str(p.relative_to(root)):digest(p) for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()},sort_keys=True))
else:
    data=hashlib.shake_256(b"public synthetic storage comparison").digest(16*1024*1024)
    start=time.monotonic_ns()
    if action=="write":
        with (root/"payload.bin").open("wb") as f:
            f.write(data); f.flush(); os.fsync(f.fileno())
    elif action!="read":
        raise SystemExit(2)
    assert digest(root/"payload.bin")==hashlib.sha256(data).hexdigest()
    print(time.monotonic_ns()-start)
