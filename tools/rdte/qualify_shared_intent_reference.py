#!/usr/bin/env python3
"""Public reference experiment: transactional shared intent, not product authorization."""
import concurrent.futures
import hashlib
import json
import pathlib
import sqlite3
import tempfile
import threading
import time

def canon(x):return json.dumps(x,sort_keys=True,separators=(",",":"))
def digest(x):return hashlib.sha256(canon(x).encode()).hexdigest()
def connect(p):return sqlite3.connect(p,timeout=10,isolation_level=None)
def preview(target,rev,desired):
    return {"target":target,"revision":rev,"desired":desired,"preview_digest":digest([target,rev,desired])}
def apply(p,request,role,gate):
    # Roles are controlled synthetic inputs, NOT authenticated identities.
    gate.wait()
    db=connect(p)
    try:
        db.execute("begin immediate")
        current=db.execute("select revision,desired from state where id=1").fetchone()
        if role not in ("human","automation","agent"):
            result="DENIED"
        elif request["preview_digest"]!=digest([request["target"],request["revision"],request["desired"]]):
            result="INVALID_PREVIEW"
        else:
            prior=db.execute("select request_digest from receipts where intent_id=?",(request["intent_id"],)).fetchone()
            if prior:
                result="REPLAY_NOOP" if prior[0]==digest(request) else "IDEMPOTENCY_CONFLICT"
            elif current[0]!=request["revision"]:
                result="STALE_REVISION"
            elif current[1]==request["desired"]:
                result="ALREADY_CONVERGED"
            else:
                db.execute("update state set revision=revision+1,desired=? where id=1",(request["desired"],))
                db.execute("insert into receipts values(?,?,?)",(request["intent_id"],digest(request),role))
                db.execute("insert into outbox values(?,?)",(request["intent_id"],"PENDING"))
                result="APPLIED"
        db.execute("commit")
        return {"role":role,"result":result}
    finally:db.close()
def race(p,requests,roles):
    gate=threading.Barrier(len(roles))
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(roles)) as pool:
        return [x.result() for x in [pool.submit(apply,p,r,role,gate) for r,role in zip(requests,roles)]]
def main():
    report={"schema":"public-transactional-intent-reference/v1","sqlite":sqlite3.sqlite_version,"authenticated_product":False,"native_actuation":False,"reps":[]}
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(12):
            p=str(pathlib.Path(tmp)/f"{i}.db")
            db=connect(p);db.executescript("create table state(id integer primary key, revision integer, desired text); insert into state values(1,0,'PAUSED'); create table receipts(intent_id text primary key,request_digest text,actor text);create table outbox(intent_id text primary key,status text);");db.close()
            roles=["human","automation","agent"]
            r=dict(preview("synthetic",0,"RUNNING"),intent_id="same-intent")
            same=race(p,[r]*3,roles)
            assert sorted(x["result"] for x in same)==["APPLIED","REPLAY_NOOP","REPLAY_NOOP"]
            db=connect(p);assert db.execute("select revision,desired from state").fetchone()==(1,"RUNNING");assert db.execute("select count(*) from outbox").fetchone()[0]==1;db.close()
            a=dict(preview("synthetic",1,"PAUSED"),intent_id="pause")
            b=dict(preview("synthetic",1,"CANCELLED"),intent_id="cancel")
            conflict=race(p,[a,b],roles[:2])
            assert sorted(x["result"] for x in conflict)==["APPLIED","STALE_REVISION"]
            denied=race(p,[dict(preview("synthetic",2,"RUNNING"),intent_id="deny")],["viewer"])
            assert denied[0]["result"]=="DENIED"
            reused=race(p,[dict(preview("synthetic",2,"RUNNING"),intent_id="same-intent")],["agent"])
            assert reused[0]["result"]=="IDEMPOTENCY_CONFLICT"
            db=connect(p);assert db.execute("select count(*) from outbox").fetchone()[0]==2
            # Reopen after an intentionally uncommitted interrupted transaction.
            db.execute("begin immediate");db.execute("update state set desired='BAD'");db.close()
            db=connect(p);assert db.execute("select revision,desired from state").fetchone()[0]==2;assert db.execute("select desired from state").fetchone()[0] in ("PAUSED","CANCELLED");db.close()
            report["reps"].append({"rep":i+1,"same_intent":same,"conflict":conflict,"unauthorized":denied,"intent_reuse":reused,"interrupted_transaction_recovered":True})
    print(json.dumps(report,indent=2))
if __name__=="__main__":main()
