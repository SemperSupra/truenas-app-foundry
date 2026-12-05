#!/usr/bin/env python3
"""Public-only three-request contention witness over the unchanged scoped reference.
The barrier is an experiment instrument, not part of the production service.
"""
import argparse
import threading
import time
import urllib.parse
from http.server import ThreadingHTTPServer
import qualify_download_service_audience_contract as prior

PRINCIPALS={"human","automation","agent"}

class BarrierServer(ThreadingHTTPServer):
    last=None
    def __init__(self,*args,**kwargs):
        self.admission_lock=threading.Lock()
        self.arrivals=[]
        self.resume_times={}
        self.barrier_release_ns=None
        self.barrier=threading.Barrier(3,action=self.release,timeout=15)
        super().__init__(*args,**kwargs)
        BarrierServer.last=self
    def release(self):
        self.barrier_release_ns=time.monotonic_ns()

class BarrierHandler(prior.BrowserHandler):
    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path=="/queues/shared/intents":
            auth=self.headers.get("Authorization","")
            principal=None
            if auth.startswith("Bearer "):
                d=prior.ref.dbopen(self.server.db)
                try:
                    row=d.execute("select id from principals where token_hash=?",
                                  (prior.ref.token_digest(auth[7:]),)).fetchone()
                    if row and prior.ref.grant(d,row["id"],"shared",True):
                        principal=row["id"]
                finally:d.close()
            participates=False
            with self.server.admission_lock:
                if (principal in PRINCIPALS and len(self.server.arrivals)<3
                    and principal not in {x["principal"] for x in self.server.arrivals}):
                    self.server.arrivals.append({"principal":principal,"arrival_ns":time.monotonic_ns()})
                    participates=True
            if participates:
                try:self.server.barrier.wait()
                except threading.BrokenBarrierError:return self.reply(503,{"code":"EXPERIMENT_BARRIER_FAILED"})
                with self.server.admission_lock:
                    self.server.resume_times[principal]=time.monotonic_ns()
        return super().do_POST()

original_trial=prior.trial
def trial(a,work,row,cleanup):
    BarrierServer.last=None
    ok=False
    try:
        ok=original_trial(a,work,row,cleanup)
    finally:
        s=BarrierServer.last
        if s:
            arrivals=list(s.arrivals)
            resumes=dict(s.resume_times)
            release=s.barrier_release_ns
            row["overlap_witness"]={"arrivals":arrivals,"resume_ns":resumes,"release_ns":release,
                                    "instrument":"test-only bounded pre-admission barrier; no mutation before release"}
            row["three_distinct_inflight"]=(
                len(arrivals)==3 and {x["principal"] for x in arrivals}==PRINCIPALS
                and set(resumes)==PRINCIPALS and release is not None
                and max(x["arrival_ns"] for x in arrivals)<=release<=min(resumes.values())
            )
            if row["three_distinct_inflight"]:
                row["common_inflight_window_ms"]=round((min(resumes.values())-max(x["arrival_ns"] for x in arrivals))/1e6,6)
        else:row["three_distinct_inflight"]=False
    return ok and row.get("three_distinct_inflight") is True

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--backend",choices=["gopeed","transmission"],required=True)
    p.add_argument("--asset");p.add_argument("--work",required=True);p.add_argument("--out",required=True);p.add_argument("--axe",required=True)
    a=p.parse_args()
    prior.ThreadingHTTPServer=BarrierServer
    prior.BrowserHandler=BarrierHandler
    prior.trial=trial
    prior.SCHEMA="public-scoped-service-audience-overlap/v1"
    raise SystemExit(prior.main(a))
