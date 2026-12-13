"""Actual owned loopback HTTP sockets + explicit middleware API-shaped doubles."""
import base64
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import os
import json
import ssl
import threading
import time
import unittest
from unittest.mock import patch

import bce_native_consumer as bce
import bce_native_control_input as control
import bce_native_http_readback as http
import bce_native_observer as observer
import bce_native_provider_readback as native
from test_bce_native_consumer import IMAGE
from test_bce_native_observer import GRAPH
from test_bce_native_provider_readback import NativeFixture


class Fixture:
    def __init__(self, case):
        self.requests = []
        self.rpc_calls = []
        self.jobs = 0
        self.behavior = "normal"
        self.job_state = "SUCCESS"
        self.current = NativeFixture("ABSENT")
        self.servers = []
        self.threads = []
        self.graph_digest, self.graph = observer.graph_expectation(GRAPH)
        self.auth = "Basic " + base64.b64encode(
            ("fixture-user:" + control.SYNTHETIC_PASSWORD).encode()).decode()

        def handler(role):
            owner = self
            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass
                def do_GET(self):
                    owner.requests.append((role, self.path, self.headers.get("Authorization")))
                    if owner.behavior in ("slow_headers", "slow_body"):
                        body = b'{"status":"ok","mode":"read-only-optional"}'
                        try:
                            if owner.behavior == "slow_headers":
                                self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                                for _ in range(12):
                                    time.sleep(0.12)
                                    self.wfile.write(b"X-Fixture: tick\r\n")
                                self.wfile.write(("Content-Length: %d\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n" % len(body)).encode())
                                self.wfile.write(body)
                            else:
                                self.send_response(200)
                                self.send_header("Content-Type","application/json")
                                self.send_header("Content-Length",str(len(body)))
                                self.end_headers()
                                for i in range(0,len(body),3):
                                    time.sleep(0.12)
                                    self.wfile.write(body[i:i+3])
                        except OSError:
                            pass
                        return
                    if owner.behavior == "redirect":
                        self.send_response(302)
                        self.send_header("Location", "http://127.0.0.1:%s/forbidden" % owner.service_port)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    if role == "middleware":
                        body, status, content_type = GRAPH, 200, "application/octet-stream"
                    elif self.path == "/healthz":
                        body, status, content_type = b'{"status":"ok","mode":"read-only-optional"}', 200, "application/json"
                    elif self.headers.get("Authorization") != owner.auth:
                        body, status, content_type = b"denied", 401, "text/plain"
                    elif self.path == "/api/v1/concepts":
                        body = json.dumps(dict(owner.graph, digest="sha256:"+owner.graph_digest,
                                           authority_status="pinned-preview-not-normative")).encode()
                        status, content_type = 200, "application/json"
                    else:
                        body = json.dumps({"concept_graph_configured":True,"execute":False,
                            "searxng_configured":False,"sovereign_inference_configured":False,
                            "cpe_write":False,"mutation":False}).encode()
                        status, content_type = 200, "application/json"
                    if owner.behavior == "duplicate_json":
                        body = b'{"status":"ok","status":"other"}'
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    if owner.behavior == "oversized":
                        self.send_header("Content-Length", str(observer.GRAPH_LIMIT+1))
                        self.end_headers()
                        return
                    self.send_header("Content-Length", str(len(body)))
                    if owner.behavior == "duplicate_length":
                        self.send_header("Content-Length", str(len(body)))
                    if owner.behavior == "encoded":
                        self.send_header("Content-Encoding", "gzip")
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except (OSError, BrokenPipeError):
                        pass
            return Handler

        for role in ("middleware", "product"):
            server = ThreadingHTTPServer(("127.0.0.1",0), handler(role))
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval":0.01}, daemon=True)
            thread.start()
            self.servers.append(server)
            self.threads.append(thread)
        self.middleware_port, self.service_port = [s.server_port for s in self.servers]
        case.addCleanup(self.close)

    def close(self):
        for server, thread in zip(self.servers, self.threads):
            server.shutdown()
            server.server_close()
            thread.join(2)

    def rpc(self, method, params):
        self.rpc_calls.append((method,copy.deepcopy(params)))
        if method == "core.download":
            self.jobs += 1
            return [self.jobs, "/_download/%d?auth_token=fixture-token-%d" % (self.jobs,self.jobs)]
        if method == "core.get_jobs":
            return {"id":self.jobs,"method":"filesystem.get","arguments":[native.GRAPH_PATH],
                    "state":self.job_state}
        return self.current.call(method, params)

    def channel(self, **kw):
        return http.PhaseReadback(rpc=self.rpc, middleware_port=self.middleware_port,
                                  service_port=self.service_port, **kw)

    def phase(self, channel, phase, baseline=None):
        return native.collect_native_phase(channel.call,channel.fetch_download,channel.wait_job,channel.get,
            lambda: {"state":"stable","completed_tokens":[]},phase=phase,image_receipt=IMAGE,
            expected_graph=GRAPH,session_identity="fixture-session",observation_id="fixture-"+phase,
            baseline=baseline)


class HttpReadbackTests(unittest.TestCase):
    def test_existing_phase_oracle_with_actual_loopback_http(self):
        f = Fixture(self)
        channel = f.channel()
        baseline = f.phase(channel,"seeded")["retained"]
        f.current = NativeFixture()
        result = f.phase(channel,"created",baseline)
        self.assertEqual(result["api"]["authentication"],"FIXTURE_POSITIVE_AND_NEGATIVE_MATCH")
        self.assertEqual(result["native_F2_F6"],"NOT_RUN")
        self.assertFalse(result["apply_authorized"])
        downloads = [x for x in f.requests if x[0]=="middleware"]
        self.assertEqual(len(downloads),2)
        self.assertTrue(all(x[2] is None for x in downloads))
        product = [x for x in f.requests if x[0]=="product"]
        self.assertEqual([x[1] for x in product],
            ["/healthz","/api/v1/concepts","/api/v1/concepts","/api/v1/concepts","/api/v1/capabilities"])
        self.assertIsNone(product[0][2])
        self.assertIsNone(product[1][2])
        self.assertNotEqual(product[2][2],f.auth)
        self.assertEqual(product[3][2],f.auth)
        self.assertEqual(product[4][2],f.auth)
        self.assertEqual(f.jobs,2)

    def test_outside_rpc_and_http_scope_refused_before_network(self):
        f = Fixture(self)
        c = f.channel()
        for method, params in (("app.create",[]),("app.image.pull",[]),
            ("filesystem.stat",["/etc/passwd"]),("app.query",[]),
            ("core.download",["filesystem.get",[bce.MOUNT+"/password"],"file",False]),
            ("core.get_jobs",[[["id","=",1]],{"get":True}])):
            with self.subTest(method=method),self.assertRaises(bce.ContractError):
                c.call(method,params)
        for path,audience in (("http://127.0.0.1/healthz","anonymous"),("/api/v1/search","fixture"),
                               ("/healthz","fixture"),("/api/v1/capabilities","anonymous")):
            with self.subTest(path=path),self.assertRaises(bce.ContractError):
                c.get(path,audience)
        self.assertEqual(f.rpc_calls,[])
        self.assertEqual(f.requests,[])

    def test_single_use_and_graph_job_preflight(self):
        f = Fixture(self)
        c = f.channel()
        jid,path = c.call("core.download",http.GRAPH_PARAMS)
        with self.assertRaises(bce.ContractError):
            c.fetch_download(path,1024)
        c.call("core.get_jobs",[[["id","=",jid]],{"get":True}])
        with self.assertRaises(bce.ContractError):
            c.fetch_download(path+"-other",1024)
        self.assertEqual(c.fetch_download(path,1024),(200,GRAPH))
        with self.assertRaises(bce.ContractError):
            c.fetch_download(path,1024)
        with self.assertRaises(bce.ContractError):
            c.call("core.download",http.GRAPH_PARAMS)
        self.assertEqual(c.wait_job(jid)["state"],"SUCCESS")
        self.assertEqual(len(f.requests),1)
        self.assertEqual(f.jobs,1)

    def test_redirect_not_followed_and_consumed_failure_held(self):
        f = Fixture(self)
        c = f.channel()
        f.behavior = "redirect"
        with self.assertRaises(bce.ContractError) as error:
            native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1024)
        self.assertNotIn("fixture-token",str(error.exception))
        self.assertEqual([x[0] for x in f.requests],["middleware"])
        f.behavior = "normal"
        with self.assertRaises(bce.ContractError):
            native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1024)
        self.assertEqual(f.jobs,1)
        self.assertEqual(len(f.requests),1)

    def test_http_framing_and_duplicate_json_refused(self):
        for behavior in ("redirect","oversized","duplicate_length","encoded","duplicate_json"):
            f = Fixture(self)
            c = f.channel()
            f.behavior = behavior
            with self.subTest(behavior=behavior),self.assertRaises(bce.ContractError):
                c.get("/healthz","anonymous")
            self.assertEqual(len(f.requests),1)
            f.behavior = "normal"
            with self.assertRaises(bce.ContractError):
                c.get("/healthz","anonymous")
            self.assertEqual(len(f.requests),1)

    def test_oversized_download_and_job_failure_do_not_retry(self):
        f = Fixture(self)
        c = f.channel()
        with self.assertRaises(bce.ContractError):
            native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1)
        self.assertEqual(f.jobs,1)
        self.assertEqual(len(f.requests),1)
        f = Fixture(self)
        f.job_state = "FAILED"
        c = f.channel()
        with self.assertRaises(bce.ContractError):
            native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1024)
        self.assertEqual(f.requests,[])
        self.assertEqual(f.jobs,1)

    def test_no_unverified_tls_or_colliding_forward(self):
        f = Fixture(self)
        with self.assertRaises(bce.ContractError):
            f.channel(middleware_tls_context=ssl._create_unverified_context())
        for port in (True,0,443,15431,f.service_port):
            with self.subTest(port=port),self.assertRaises(bce.ContractError):
                http.PhaseReadback(rpc=f.rpc,middleware_port=port,service_port=f.service_port)
        self.assertEqual(f.requests,[])


    def capture_response(self, module, f, *, fails):
        responses = []
        original = http.http.client.HTTPConnection
        class Track(original):
            def getresponse(self):
                response = super().getresponse()
                responses.append(response)
                return response
        # Real socket/readback; retain the returned response to observe closure
        # without waiting for nondeterministic garbage collection.
        with patch.object(http.http.client,"HTTPConnection",Track):
            if fails:
                with self.assertRaises(bce.ContractError):
                    module.read_http(f.service_port,"/healthz",1024,1)
            else:
                status,_,_ = module.read_http(f.service_port,"/healthz",1024,1)
                self.assertEqual(status,200)
        self.assertEqual(len(responses),1)
        self.addCleanup(responses[0].close)
        return responses[0]

    def test_actual_http_response_closed_on_success_and_early_refusal(self):
        for behavior in ("normal","redirect","oversized","duplicate_length","encoded"):
            f = Fixture(self)
            f.behavior = behavior
            row = self.capture_response(http,f,fails=behavior!="normal")
            with self.subTest(behavior=behavior):
                self.assertTrue(row.closed)
                self.assertTrue(row.isclosed())

    def test_exact_predecessor_response_lifetime_differential(self):
        path = os.environ.get("BCE_R089_HTTP_PREDECESSOR_FILE")
        if not path:
            self.skipTest("exact predecessor module required")
        spec = importlib.util.spec_from_file_location("r089_preclose_http",path)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        for behavior in ("redirect","oversized","duplicate_length","encoded"):
            f = Fixture(self)
            f.behavior = behavior
            original = self.capture_response(old,f,fails=True)
            fixed = self.capture_response(http,f,fails=True)
            with self.subTest(behavior=behavior):
                self.assertFalse(original.closed)
                self.assertFalse(original.isclosed())
                self.assertTrue(fixed.closed)
                self.assertTrue(fixed.isclosed())
            original.close()
        print("R089 actual socket differential: 4 refused HTTP responses previously left open, all now explicitly closed")


    def test_slow_drip_header_and_body_absolute_deadline(self):
        for behavior in ("slow_headers","slow_body"):
            f = Fixture(self)
            f.behavior = behavior
            c = f.channel(timeout_seconds=1)
            started = time.monotonic()
            with self.subTest(behavior=behavior),self.assertRaisesRegex(bce.ContractError,"HTTP deadline exceeded"):
                c.get("/healthz","anonymous")
            self.assertLess(time.monotonic()-started,2.5)
            self.assertEqual(len(f.requests),1)
            with self.assertRaises(bce.ContractError):
                c.get("/healthz","anonymous")
            self.assertEqual(len(f.requests),1)

    def test_exact_predecessor_slow_drip_differential(self):
        path = os.environ.get("BCE_R090_PREDECESSOR_FILE")
        if not path:
            self.skipTest("exact predecessor module required")
        spec = importlib.util.spec_from_file_location("r090_predeadline",path)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        for behavior in ("slow_headers","slow_body"):
            f = Fixture(self)
            f.behavior = behavior
            started = time.monotonic()
            status, body, _ = old.read_http(f.service_port,"/healthz",1024,1)
            self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["status"],"ok")
            self.assertGreaterEqual(time.monotonic()-started,1.0)
            started = time.monotonic()
            with self.assertRaisesRegex(bce.ContractError,"HTTP deadline exceeded"):
                http.read_http(f.service_port,"/healthz",1024,1)
            self.assertLess(time.monotonic()-started,2.5)
        print("R090 actual loopback differential: predecessor accepts slow header/body beyond deadline; both corrected arms refuse")

    def test_rpc_late_result_held_not_retried(self):
        f = Fixture(self)
        elapsed = [0.0]
        def rpc(method,params):
            result = f.rpc(method,params)
            elapsed[0] += 1.01
            return result
        c = http.PhaseReadback(rpc=rpc,middleware_port=f.middleware_port,
                               service_port=f.service_port,timeout_seconds=1)
        with patch.object(http.time,"monotonic",lambda:elapsed[0]):
            with self.assertRaisesRegex(bce.ContractError,"middleware readback deadline exceeded"):
                c.call("system.version",[])
            with self.assertRaises(bce.ContractError):
                c.call("system.version",[])
        self.assertEqual(len(f.rpc_calls),1)

    def test_late_terminal_job_not_accepted(self):
        f = Fixture(self)
        c = f.channel(timeout_seconds=5,job_wait_seconds=1)
        jid,path = c.call("core.download",http.GRAPH_PARAMS)
        c.call("core.get_jobs",[[["id","=",jid]],{"get":True}])
        c.fetch_download(path,1024)
        elapsed = [0.0]
        original = c._rpc
        def late(method,params):
            result = original(method,params)
            elapsed[0] += 1.01
            return result
        c._rpc = late
        with patch.object(http.time,"monotonic",lambda:elapsed[0]):
            with self.assertRaisesRegex(bce.ContractError,"terminal state not observed"):
                c.wait_job(jid)
            with self.assertRaises(bce.ContractError):
                c.wait_job(jid)
        self.assertEqual(len(f.rpc_calls),3)
        self.assertEqual(len(f.requests),1)


    def graph_occurrence(self, module, f, initial):
        f.job_state = initial
        channel = module.PhaseReadback(rpc=f.rpc,
                    middleware_port=f.middleware_port, service_port=f.service_port)
        jid, path = channel.call("core.download", module.GRAPH_PARAMS)
        params = [[["id", "=", jid]], {"get": True}]
        self.assertEqual(channel.call("core.get_jobs", params)["state"], initial)
        self.assertEqual(channel.fetch_download(path, 1024), (200, GRAPH))
        return channel, jid, params

    def test_graph_job_repeated_and_forward_state_readbacks(self):
        f = Fixture(self)
        channel, jid, params = self.graph_occurrence(http, f, "WAITING")
        for state in ("WAITING", "RUNNING", "RUNNING", "SUCCESS"):
            f.job_state = state
            self.assertEqual(channel.call("core.get_jobs", params)["state"], state)
        self.assertEqual(channel.wait_job(jid)["state"], "SUCCESS")
        self.assertEqual(f.jobs, 1)
        self.assertEqual(len(f.requests), 1)
        # A distinct subsequent occurrence may start at WAITING.
        f.job_state = "WAITING"
        next_id, path = channel.call("core.download", http.GRAPH_PARAMS)
        self.assertNotEqual(next_id, jid)
        self.assertEqual(channel.call("core.get_jobs",
                         [[["id", "=", next_id]], {"get": True}])["state"], "WAITING")

    def test_job_state_regression_holds_occurrence_and_prevents_replay(self):
        for initial, regressed in (("SUCCESS", "RUNNING"), ("RUNNING", "WAITING"),
                                  ("SUCCESS", "WAITING")):
            with self.subTest(initial=initial, regressed=regressed):
                f = Fixture(self)
                channel, jid, params = self.graph_occurrence(http, f, initial)
                f.job_state = regressed
                with self.assertRaisesRegex(bce.ContractError, "graph job state regressed"):
                    channel.call("core.get_jobs", params)
                calls = len(f.rpc_calls)
                f.job_state = "SUCCESS"
                for action in (lambda: channel.wait_job(jid),
                               lambda: channel.call("core.get_jobs", params),
                               lambda: channel.call("core.download", http.GRAPH_PARAMS)):
                    with self.assertRaises(bce.ContractError):
                        action()
                self.assertEqual(len(f.rpc_calls), calls)
                self.assertEqual(f.jobs, 1)
                self.assertEqual(len(f.requests), 1)

    def test_exact_predecessor_job_state_regression_differential(self):
        path = os.environ.get("BCE_R097_PREDECESSOR_FILE")
        if not path:
            self.skipTest("exact predecessor module required")
        spec = importlib.util.spec_from_file_location("r097_prestate_http", path)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        for initial, regressed in (("SUCCESS", "RUNNING"), ("RUNNING", "WAITING"),
                                  ("SUCCESS", "WAITING")):
            with self.subTest(initial=initial, regressed=regressed):
                f = Fixture(self)
                channel, jid, params = self.graph_occurrence(old, f, initial)
                f.job_state = regressed
                self.assertEqual(channel.call("core.get_jobs", params)["state"], regressed)
                f.job_state = "SUCCESS"
                self.assertEqual(channel.wait_job(jid)["state"], "SUCCESS")
                self.assertEqual(f.jobs, 1)
                self.assertEqual(len(f.requests), 1)
        print("R097 graph job differential: predecessor accepts three contradictory state histories; corrected occurrence holds")


if __name__ == "__main__":
    unittest.main()
