import json,socket,sys,time
path=sys.argv[1]
with socket.socket(socket.AF_UNIX) as s:
    s.settimeout(8);s.connect(path);f=s.makefile("rwb")
    def recv():return json.loads(f.readline())
    assert "QMP" in recv()
    def call(command):
        f.write(json.dumps({"execute":command,"id":command}).encode()+b"\n");f.flush()
        while True:
            x=recv()
            if x.get("id")==command:
                assert "error" not in x
                return x["return"]
    call("qmp_capabilities")
    r=call("query-status");assert r["running"] is True
    t=time.monotonic_ns();call("quit")
    print(json.dumps({"running_before":True,"quit_acknowledged":True,"command_ns":time.monotonic_ns()-t}))
