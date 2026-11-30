#!/usr/bin/env python3
"""Deterministic transport-boundary regression tests; no native target."""
import importlib.util,pathlib,types,unittest
from unittest.mock import Mock,patch
spec=importlib.util.spec_from_file_location("probe",pathlib.Path(__file__).with_name("native-probe.py"))
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
class TransportTests(unittest.TestCase):
    def client(self):
        c=object.__new__(p.Native)
        c.a=types.SimpleNamespace(host="127.0.0.1",port=1,tls=False);c.pw="fixture-only"
        c.seq=0;c.ws=Mock();c.refreshes=[];c.ambiguous_method=None;c.job_failure=None;c.phase="upload_system_v1"
        return c
    def test_read_only_eof_reconnects_once(self):
        c=self.client();c.refresh=Mock()
        with patch.object(p,"ddp_call",side_effect=[EOFError(),{"state":"RUNNING"}]) as rpc:
            self.assertEqual(c.call("vm.status",[17]),{"state":"RUNNING"})
            c.refresh.assert_called_once_with("read-only:vm.status")
            self.assertEqual([x.args[2:] for x in rpc.call_args_list],[("vm.status",[17]),("vm.status",[17])])
            self.assertIsNone(c.ambiguous_method)
    def test_mutation_never_replayed(self):
        c=self.client();c.refresh=Mock()
        with patch.object(p,"ddp_call",side_effect=EOFError()) as rpc:
            with self.assertRaises(EOFError):c.call("vm.stop",[17])
            rpc.assert_called_once();c.refresh.assert_not_called()
            self.assertEqual(c.ambiguous_method,"vm.stop")
    def test_unknown_method_never_replayed(self):
        c=self.client();c.refresh=Mock()
        with patch.object(p,"ddp_call",side_effect=TimeoutError()) as rpc:
            with self.assertRaises(TimeoutError):c.call("vm.unknown",[])
            rpc.assert_called_once();c.refresh.assert_not_called()
    def test_second_read_failure_is_terminal(self):
        c=self.client();c.refresh=Mock()
        with patch.object(p,"ddp_call",side_effect=[EOFError(),EOFError()]) as rpc:
            with self.assertRaises(EOFError):c.call("vm.status",[17])
            self.assertEqual(rpc.call_count,2);c.refresh.assert_called_once()
    def test_semantic_error_is_not_transport_retry(self):
        c=self.client();c.refresh=Mock()
        with patch.object(p,"ddp_call",side_effect=RuntimeError("denied")) as rpc:
            with self.assertRaises(RuntimeError):c.call("vm.status",[17])
            rpc.assert_called_once();c.refresh.assert_not_called()
    def test_failed_job_reports_only_bounded_class(self):
        c=self.client();c.call=Mock(return_value={"id":27,"method":"filesystem.put","state":"FAILED","error":"No space left on device /secret/path","exception":"sensitive traceback"})
        with self.assertRaisesRegex(ValueError,"native asynchronous job failed"):c.job(27,"filesystem.put")
        self.assertEqual(c.job_failure,{"id":27,"method":"filesystem.put","state":"FAILED","category":"ENOSPC","phase":"upload_system_v1"})
    def test_wrong_job_identity_fails_closed(self):
        c=self.client();c.call=Mock(return_value={"id":28,"method":"filesystem.put","state":"SUCCESS"})
        with self.assertRaisesRegex(ValueError,"job identity mismatch"):c.job(27,"filesystem.put")
    def test_refresh_requires_target_match(self):
        c=self.client();old=c.ws
        new=Mock()
        with patch.object(p,"WebSocket",return_value=new),patch.object(p,"wait_for",return_value={"msg":"connected"}),patch.object(p,"ddp_call",side_effect=[{"response_type":"SUCCESS"},"TrueNAS-25.10.8"]):
            with self.assertRaisesRegex(ValueError,"exact release"):c.refresh("after-console")
        old.close.assert_called_once()
        self.assertEqual(c.refreshes,[])
if __name__=="__main__":unittest.main(verbosity=2)
