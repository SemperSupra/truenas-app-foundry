"""Real owned TLS loopback graph-download transport; synthetic RPC only."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import time
import unittest

import bce_native_consumer as bce
import bce_native_http_readback as http
import bce_native_provider_readback as native
from test_bce_native_http_readback import Fixture
from test_bce_native_observer import GRAPH


def make_cert(root, name, san):
    cert, key = root / (name+".pem"), root / (name+".key")
    subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes",
                    "-days","1","-subj","/CN="+name,"-addext","subjectAltName="+san,
                    "-keyout",str(key),"-out",str(cert)],check=True,timeout=15,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    return cert, key


def pin(cert):
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()


class TLSFixture:
    def __init__(self, case, cert, key, *, slow=False):
        self.requests = []
        self.slow = slow
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_GET(self):
                owner.requests.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type","application/octet-stream")
                self.send_header("Content-Length",str(len(GRAPH)))
                self.end_headers()
                try:
                    if owner.slow:
                        for i in range(0,len(GRAPH),4):
                            time.sleep(.12)
                            self.wfile.write(GRAPH[i:i+4])
                    else:
                        self.wfile.write(GRAPH)
                except OSError:
                    pass
        self.server = ThreadingHTTPServer(("127.0.0.1",0), Handler)
        self.server.daemon_threads = True
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert,key)
        self.server.socket = context.wrap_socket(self.server.socket,server_side=True)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval":.01},daemon=True)
        self.thread.start()
        case.addCleanup(self.close)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)


class TLSReadbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="bce-r093-tls-")
        cls.addClassCleanup(directory.cleanup)
        root = Path(directory.name)
        cls.cert, cls.key = make_cert(root,"owned","IP:127.0.0.1")
        cls.other, cls.other_key = make_cert(root,"other","IP:127.0.0.1")
        cls.wrong_name, cls.wrong_key = make_cert(root,"wrong","DNS:wrong.invalid")

    def channel(self, tls, context, peer, *, timeout=5):
        f = Fixture(self)
        c = http.PhaseReadback(rpc=f.rpc,middleware_port=tls.port,
                               service_port=f.service_port,middleware_tls_context=context,
                               middleware_peer_sha256=peer,timeout_seconds=timeout)
        return f,c

    def test_verified_peer_graph_download_actual_tls(self):
        tls = TLSFixture(self,self.cert,self.key)
        f,c = self.channel(tls,ssl.create_default_context(cafile=str(self.cert)),pin(self.cert))
        self.assertEqual(native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1024),GRAPH)
        self.assertEqual(len(tls.requests),1)
        self.assertTrue(tls.requests[0].startswith("/_download/1?auth_token="))
        self.assertEqual(f.jobs,1)
        self.assertEqual(f.requests,[])

    def test_trusted_but_wrong_peer_refused_before_token(self):
        tls = TLSFixture(self,self.other,self.other_key)
        context = ssl.create_default_context(cafile=str(self.other))
        f,c = self.channel(tls,context,pin(self.cert))
        with self.assertRaises(bce.ContractError) as e:
            native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1024)
        self.assertNotIn("fixture-token",str(e.exception))
        self.assertEqual(tls.requests,[])
        with self.assertRaises(bce.ContractError):
            native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1024)
        self.assertEqual(f.jobs,1)

    def test_untrusted_or_wrong_name_never_sends_token(self):
        for cert,key,cafile in ((self.other,self.other_key,self.cert),
                                (self.wrong_name,self.wrong_key,self.wrong_name)):
            tls = TLSFixture(self,cert,key)
            f,c = self.channel(tls,ssl.create_default_context(cafile=str(cafile)),pin(cert))
            with self.assertRaises(bce.ContractError):
                native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1024)
            self.assertEqual(tls.requests,[])
            self.assertEqual(f.jobs,1)

    def test_weakening_context_after_channel_creation_refused(self):
        tls = TLSFixture(self,self.cert,self.key)
        context = ssl.create_default_context(cafile=str(self.cert))
        f,c = self.channel(tls,context,pin(self.cert))
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with self.assertRaises(bce.ContractError):
            native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1024)
        self.assertEqual(tls.requests,[])
        self.assertEqual(f.jobs,1)
        with self.assertRaises(bce.ContractError):
            c.call("system.version",[])

    def test_pin_scope_and_types_refused_before_network(self):
        tls = TLSFixture(self,self.cert,self.key)
        context = ssl.create_default_context(cafile=str(self.cert))
        for value in (None,True,"","0"*64,"a"*63,"A"*64):
            with self.subTest(value=value),self.assertRaises(bce.ContractError):
                self.channel(tls,context,value)
        with self.assertRaises(bce.ContractError):
            self.channel(tls,None,pin(self.cert))
        self.assertEqual(tls.requests,[])

    def test_slow_tls_body_absolute_deadline_and_no_retry(self):
        tls = TLSFixture(self,self.cert,self.key,slow=True)
        f,c = self.channel(tls,ssl.create_default_context(cafile=str(self.cert)),pin(self.cert),timeout=1)
        started = time.monotonic()
        with self.assertRaises(bce.ContractError):
            native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1024)
        self.assertLess(time.monotonic()-started,2.5)
        self.assertEqual(len(tls.requests),1)
        with self.assertRaises(bce.ContractError):
            native.graph_reader(c.call,c.fetch_download,c.wait_job)(native.GRAPH_PATH,1024)
        self.assertEqual(len(tls.requests),1)
        self.assertEqual(f.jobs,1)

    def test_exact_predecessor_mutable_context_and_wrong_peer(self):
        source = os.environ.get("BCE_R093_TLS_PREDECESSOR_FILE")
        if not source:
            self.skipTest("exact predecessor module required")
        spec = importlib.util.spec_from_file_location("r093_prepeer",source)
        old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(old)
        for weaken in (False,True):
            tls = TLSFixture(self,self.other,self.other_key)
            f = Fixture(self)
            context = ssl.create_default_context(cafile=str(self.other))
            channel = old.PhaseReadback(rpc=f.rpc,middleware_port=tls.port,
                 service_port=f.service_port,middleware_tls_context=context)
            if weaken:
                context.check_hostname=False
                context.verify_mode=ssl.CERT_NONE
            self.assertEqual(native.graph_reader(channel.call,channel.fetch_download,channel.wait_job)
                             (native.GRAPH_PATH,1024),GRAPH)
            self.assertEqual(len(tls.requests),1)
            f2,c2 = self.channel(tls,ssl.create_default_context(cafile=str(self.other)),pin(self.cert))
            if weaken:
                c2._tls.check_hostname=False
                c2._tls.verify_mode=ssl.CERT_NONE
            with self.assertRaises(bce.ContractError):
                native.graph_reader(c2.call,c2.fetch_download,c2.wait_job)(native.GRAPH_PATH,1024)
            self.assertEqual(len(tls.requests),1)
        print("R093 actual TLS differential: predecessor transmitted token to wrong trusted peer and weakened context; corrected arms refuse before HTTP")


if __name__=="__main__":
    unittest.main()
