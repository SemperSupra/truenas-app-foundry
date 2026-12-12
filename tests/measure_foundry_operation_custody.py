"""Small paired DOE over exact local journal and anchored custody candidates.

No production data, external network, provider or native host. The owner
adapter is the already-qualified local-file test fixture, not a remote CAS.
The local-only baseline does NOT satisfy independent custody.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import random
import statistics
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]
import foundry_operation_anchor as an
import foundry_operation_events as ev
import foundry_operation_journal as jo
from test_foundry_operation_anchor import FixtureAuthority
from test_foundry_operation_events import ctx


def require(ok, label):
    if not ok:
        raise RuntimeError(label)


class CountingAuthority(FixtureAuthority):
    reads = 0

    def read(self, scope):
        self.reads += 1
        return super().read(scope)


def rows(count):
    result = []
    emitter = ev.Emitter(ctx(), {}, lambda s: result.append(s.encode()))
    emitter.event("started", "runtime_realization")
    for n in range(count - 2):
        emitter.event("progress", "runtime_realization",
                      evidence_sha256=hashlib.sha256(str(n).encode()).hexdigest())
    emitter.event("terminal", "runtime_realization", outcome="completed")
    return result


def percentile(values, p):
    import math
    return sorted(values)[max(0, math.ceil(len(values) * p) - 1)]


def measure(mode, block, count, payload):
    with tempfile.TemporaryDirectory() as local, tempfile.TemporaryDirectory() as independent:
        path = pathlib.Path(local) / "journal.jsonl"
        owner = CountingAuthority(pathlib.Path(independent) / "anchor.json")
        contexts = [ctx()]
        anchored = mode == "anchored"
        options = {"read": owner.read, "publish": owner.publish}
        j = (an.AnchoredJournal.create(path, contexts, **options) if anchored
             else jo.Journal.create(path, contexts))
        ingest_ns = []
        try:
            begin_reads, begin_publishes = owner.reads, owner.calls
            for n, raw in enumerate(payload):
                t = time.perf_counter_ns()
                got = j.ingest(raw, n, delivery="live")
                ingest_ns.append(time.perf_counter_ns() - t)
                require(got["disposition"] == "ACCEPTED", "ingest_disposition")
            append_reads = owner.reads - begin_reads
            append_publishes = owner.calls - begin_publishes
            cursor = j.cursor()
            require(cursor["records"] == count, "record_count")
            read = (lambda **kw: an.read_timeline(path, contexts, read=owner.read, **kw)
                    if anchored else j.timeline(**kw))
            t = time.perf_counter_ns()
            page = read(limit=64)
            first_page_ns = time.perf_counter_ns() - t
            snapshot = page["snapshot_cursor"]
            digests = [r["event_sha256"] for r in page["records"]]
            pages = 1
            t = time.perf_counter_ns()
            while page["has_more"]:
                page = read(after=page["next_cursor"], through=snapshot, limit=64)
                digests.extend(r["event_sha256"] for r in page["records"])
                pages += 1
            remaining_pages_ns = time.perf_counter_ns() - t
            require(digests == [jo.digest(raw) for raw in payload], "page_digest_order")
            require(snapshot == cursor and not page["effects_verified"], "historical_scope")
            require((append_publishes == count if anchored else append_publishes == 0),
                    "publication_count")
            journal_bytes = path.stat().st_size
        finally:
            j.close()
        t = time.perf_counter_ns()
        resumed = (an.AnchoredJournal.resume(path, contexts, **options) if anchored
                   else jo.Journal.resume(path, contexts, cursor))
        try:
            resume_ns = time.perf_counter_ns() - t
            require(resumed.cursor() == cursor, "resume_cursor")
            p = resumed.project(count + 1)["streams"][0]
            require(p["execution_outcome"] == "completed", "terminal_replay")
            require(p["heartbeat_age_ns"] is None, "replay_not_live")
        finally:
            resumed.close()
        return {
            "mode": mode, "block": block, "arrivals": count,
            "append_total_ns": sum(ingest_ns),
            "append_p50_ns": int(statistics.median(ingest_ns)),
            "append_p95_ns": percentile(ingest_ns, .95),
            "append_read_calls": append_reads, "append_publish_calls": append_publishes,
            "journal_bytes": journal_bytes, "first_page_ns": first_page_ns,
            "all_pages_ns": first_page_ns + remaining_pages_ns,
            "page_count": pages, "resume_ns": resume_ns,
        }


def main():
    # Block order randomized deterministically; paired modes share original
    # bytes in each block. This is exploratory local microbenchmark evidence.
    measurements = []
    rng = random.Random(20261212)
    for block in range(3):
        counts = [16, 64, 256]
        rng.shuffle(counts)
        for count in counts:
            payload = rows(count)
            modes = ["local_only", "anchored"]
            rng.shuffle(modes)
            for mode in modes:
                result = measure(mode, block, count, payload)
                measurements.append(result)
                print("CUSTODY_CELL " + json.dumps(result, sort_keys=True), flush=True)
    require(len(measurements) == 18, "cell_count")
    summaries = []
    for count in (16, 64, 256):
        group = [r for r in measurements if r["arrivals"] == count]
        pairs = []
        for block in range(3):
            a = next(r for r in group if r["block"] == block and r["mode"] == "anchored")
            b = next(r for r in group if r["block"] == block and r["mode"] == "local_only")
            pairs.append(a["append_total_ns"] / max(1, b["append_total_ns"]))
        summary = {"arrivals": count, "paired_append_ratio_median": round(statistics.median(pairs), 3)}
        for mode in ("local_only", "anchored"):
            subset = [r for r in group if r["mode"] == mode]
            summary[mode] = {k: int(statistics.median(r[k] for r in subset)) for k in
                             ("append_total_ns", "append_p50_ns", "append_p95_ns",
                              "append_read_calls", "append_publish_calls", "journal_bytes",
                              "first_page_ns", "all_pages_ns", "page_count", "resume_ns")}
        summaries.append(summary)
    print("CUSTODY_SUMMARY " + json.dumps({"scope": "owned_linux_file_fixture_only",
          "repetitions": 3, "cells": 18, "summaries": summaries}, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
