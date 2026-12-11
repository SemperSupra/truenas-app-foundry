"""Full-module differential for independent CRE historical-receipt finding.
All generated data, no actual runtime, credentials, or authority.
"""
from __future__ import annotations

import copy
import importlib.util
import itertools
import os
import unittest

import bce_native_consumer as bce
import bce_native_runtime_evidence as evidence

PHASE_STATES = {
    "seeded": "ABSENT", "created": "RUNNING", "stopped": "STOPPED",
    "started": "RUNNING", "updated": "RUNNING", "rolled_back": "RUNNING",
    "deleted": "ABSENT", "reinstalled": "RUNNING",
}
MISSING = "INDEPENDENT_RUNTIME_WITNESS_REQUIRED"
JOINED = "PARTIAL_EVIDENCE_CONSISTENT_NOT_ADMITTED"
FLAGS = ("source_custody_attested", "native_execution_proven",
         "resource_admission_inferred", "native_launch_authorized",
         "mutation_authorized", "release_admitted")


def row(phase, state, classification, properties, witness):
    return {"schema": "bce-runtime-observation-projection/v1",
            "classification": classification, "phase": phase, "workload_state": state,
            "attempt_sha256": "1"*64, "observation_id": "fixture",
            "product_payload_sha256": "2"*64, "runtime_witness_payload_sha256": witness,
            "runtime_properties": properties, "workload_retirement": "UNKNOWN",
            "native_F2_F6": "NOT_RUN", **dict.fromkeys(FLAGS, False)}


def matrix():
    for phase,state,classification,properties,witness in itertools.product(
            (*PHASE_STATES, "unexpected"), ("ABSENT","STOPPED","RUNNING","OTHER"),
            (MISSING,JOINED,"UNKNOWN"),
            ("UNKNOWN","MATCHED_MINIMIZED_WITNESS","NO_RUNNING_WORKLOAD_REPORTED","OTHER"),
            (None,"3"*64,"2"*64,"bad")):
        expected = phase in PHASE_STATES and PHASE_STATES[phase] == state and (
            (classification == MISSING and properties == "UNKNOWN" and witness is None)
            or (classification == JOINED and witness == "3"*64 and
                properties == ("MATCHED_MINIMIZED_WITNESS" if state == "RUNNING"
                               else "NO_RUNNING_WORKLOAD_REPORTED")))
        yield row(phase,state,classification,properties,witness), expected


def legal():
    return [doc for doc,ok in matrix() if ok]


def mutations(doc):
    for key in doc:
        changed = copy.deepcopy(doc)
        del changed[key]
        yield changed
    for key in FLAGS:
        yield dict(doc, **{key:True})
    for key,value in (("workload_retirement","RETIRED"),("native_F2_F6","PASS"),
                      ("observation_id",""),("attempt_sha256","bad"),
                      ("product_payload_sha256","0"*64),("extra","unexpected")):
        yield dict(doc, **{key:value})
    yield None
    yield []


def outcome(project, doc):
    try:
        return "accept", project(doc)
    except bce.ContractError:
        return "refuse", None
    except Exception:
        return "uncontrolled_exception", None


class ProjectionTests(unittest.TestCase):
    def test_complete_phase_state_matrix(self):
        accepted = refused = 0
        for doc,expected in matrix():
            status,views = outcome(evidence.project_views,doc)
            self.assertEqual(status,"accept" if expected else "refuse",doc)
            if expected:
                accepted += 1
                self.assertEqual(views["automation"],doc)
                self.assertEqual(views["human"]["runtime"],views["agent"]["runtime"])
                self.assertEqual(views["human"]["retirement"],"UNKNOWN")
                self.assertEqual(views["agent"]["allowed_effects"],[])
            else:
                refused += 1
        self.assertEqual((accepted,refused),(16,1712))
        print("R086_MATRIX",accepted,refused)

    def test_malformed_historical_receipt_refused(self):
        count=0
        for doc in legal():
            for changed in mutations(doc):
                self.assertEqual(outcome(evidence.project_views,changed)[0],"refuse")
                count+=1
        self.assertEqual(count,496)
        print("R086_MUTATIONS_REFUSED",count)

    def test_other_json_types_and_whitespace(self):
        base=legal()[0]
        for key,value in (("phase",[]),("classification",{}),("workload_state",[]),
                          ("observation_id"," "),("observation_id","x"*129),
                          ("source_custody_attested",0),("runtime_properties",{}),
                          ("runtime_witness_payload_sha256",[])):
            self.assertEqual(outcome(evidence.project_views,dict(base,**{key:value}))[0],"refuse")

    @unittest.skipUnless(os.environ.get("BCE_PREDECESSOR_FILE"),"exact predecessor provided in CI")
    def test_exact_predecessor_differential(self):
        spec=importlib.util.spec_from_file_location("r085_predecessor",os.environ["BCE_PREDECESSOR_FILE"])
        old=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        matrix_bad=mutation_bad=exceptions=positive=0
        for doc,ok in matrix():
            before,old_views=outcome(old.project_views,doc)
            after,new_views=outcome(evidence.project_views,doc)
            if ok:
                self.assertEqual((before,after),("accept","accept"))
                self.assertEqual(old_views,new_views)
                positive+=1
            else:
                self.assertEqual(after,"refuse")
                matrix_bad+=before=="accept"
                exceptions+=before=="uncontrolled_exception"
        for doc in legal():
            for changed in mutations(doc):
                before,_=outcome(old.project_views,changed)
                self.assertEqual(outcome(evidence.project_views,changed)[0],"refuse")
                mutation_bad+=before=="accept"
                exceptions+=before=="uncontrolled_exception"
        self.assertEqual((positive,matrix_bad,mutation_bad,exceptions),(16,1712,240,144))
        print("R086_PREDECESSOR_DIFFERENTIAL",positive,matrix_bad,mutation_bad,exceptions)


if __name__=="__main__":
    unittest.main()
