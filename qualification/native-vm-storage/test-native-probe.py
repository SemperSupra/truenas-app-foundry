#!/usr/bin/env python3
"""Deterministic transport-boundary regression tests; no native target."""
import importlib.util,os,pathlib,types,unittest
from unittest.mock import Mock,patch
spec=importlib.util.spec_from_file_location("probe",pathlib.Path(__file__).with_name("native-probe.py"))
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
class TransportTests(unittest.TestCase):
    def client(self):
        c=object.__new__(p.Native)
        c.a=types.SimpleNamespace(host="127.0.0.1",port=1,tls=False);c.pw="fixture-only"
        c.seq=0;c.ws=Mock();c.refreshes=[];c.ambiguous_method=None;c.job_failure=None;c.phase="upload_system_v1";c.conversion_observations=[];c.console_observations=[]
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
    def test_console_independent_single_use_issuer(self):
        c=self.client();original=c.ws
        issuer=Mock();issuer.call.return_value="fixture-token"
        shell=Mock();frame=b"FDY_OCI nonce version 01234567-1234-1234-1234-012345678901 RETAINED LOCKED"
        shell._read_exact.side_effect=[bytes([130,len(frame)]),frame,bytes([136,0]),b""]
        with patch.object(p,"Native",return_value=issuer) as create,patch.object(p,"WebSocket",return_value=shell):
            self.assertEqual(c.console(17,"nonce","version"),"01234567-1234-1234-1234-012345678901")
        create.assert_called_once_with(c.a,c.pw)
        issuer.call.assert_called_once_with("auth.generate_token",[300,{},False,True])
        shell.send_json.assert_called_once_with({"token":"fixture-token","options":{"vm_id":17}})
        shell._send_frame.assert_called_once_with(2,b"\x1d")
        self.assertTrue(c.console_observations[0]["server_close_observed"])
        self.assertEqual(c.console_observations[0]["result"],"SUCCESS")
        shell.close.assert_called_once();issuer.ws.close.assert_called_once()
        original.close.assert_not_called()
        self.assertEqual(c.refreshes,["independent-single-use-console-token"])
    def test_console_detach_eof_not_treated_as_success(self):
        c=self.client();issuer=Mock();issuer.call.return_value="fixture-token"
        shell=Mock();frame=b"FDY_OCI nonce version 01234567-1234-1234-1234-012345678901 RETAINED LOCKED"
        shell._read_exact.side_effect=[bytes([130,len(frame)]),frame,EOFError()]
        with patch.object(p,"Native",return_value=issuer) as create,patch.object(p,"WebSocket",return_value=shell):
            with self.assertRaises(EOFError):c.console(17,"nonce","version")
        create.assert_called_once();issuer.call.assert_called_once()
        shell._send_frame.assert_called_once_with(2,b"\x1d")
        self.assertEqual(c.console_observations[0]["category"],"TRANSPORT_LOST_AFTER_DETACH")
        self.assertFalse(c.console_observations[0]["server_close_observed"])
        self.assertEqual(c.console_observations[0]["result"],"FAILED")
    def test_console_busy_refuses_without_force_or_reattach(self):
        c=self.client();issuer=Mock();issuer.call.return_value="fixture-token"
        shell=Mock();frame=b"error: Active console session exists for this domain"
        shell._read_exact.side_effect=[bytes([130,len(frame)]),frame]
        with patch.object(p,"Native",return_value=issuer) as create,patch.object(p,"WebSocket",return_value=shell):
            with self.assertRaisesRegex(ValueError,"already attached"):c.console(17,"nonce","version")
        create.assert_called_once();issuer.call.assert_called_once();shell._send_frame.assert_not_called()
        self.assertEqual(c.console_observations[0]["category"],"VIRSH_CONSOLE_BUSY")
    def test_console_token_eof_never_replayed_or_attached(self):
        c=self.client();issuer=Mock();issuer.call.side_effect=EOFError()
        with patch.object(p,"Native",return_value=issuer) as create,patch.object(p,"WebSocket") as shell:
            with self.assertRaises(EOFError):c.console(17,"nonce","version")
        create.assert_called_once();issuer.call.assert_called_once();shell.assert_not_called()
        issuer.ws.close.assert_called_once();c.ws.close.assert_not_called()
        self.assertEqual(c.ambiguous_method,"auth.generate_token")
    def conversion_fixture(self,choices,source_size=4096):
        c=self.client();c.phase="convert_dataa"
        src="/mnt/rdtepool/fdy123stage/dataa.raw";path="rdtepool/fdy123dataa"
        dest="/dev/zvol/"+path; pending=iter(choices)
        def rpc(method,args):
            if method=="filesystem.stat":return {"type":"FILE","realpath":src,"size":source_size}
            if method=="pool.dataset.query":return [{"id":path,"type":"VOLUME","volsize":{"parsed":4096}}]
            if method=="vm.device.disk_choices":return next(pending)
            if method=="vm.device.convert":return 23
            raise AssertionError(method)
        c.call=Mock(side_effect=rpc);c.job=Mock(return_value=True)
        return c,src,path,dest
    @patch.dict(os.environ,{"GITHUB_RUN_ID":"123"})
    def test_device_publication_lag_waits_without_replaying_mutation(self):
        dest="/dev/zvol/rdtepool/fdy123dataa"
        c,src,path,_=self.conversion_fixture([{}, {}, {dest:"rdtepool/fdy123dataa"}])
        with patch.object(p.time,"sleep") as pause:c.convert_owned(src,path,4096,4096,3)
        self.assertEqual(pause.call_count,2)
        self.assertEqual([x.args for x in c.call.call_args_list if x.args[0]=="vm.device.convert"],[("vm.device.convert",[{"source":src,"destination":dest}])])
        c.job.assert_called_once_with(23,"vm.device.convert")
        self.assertEqual(c.conversion_observations[0]["missing_device_observations"],2)
    @patch.dict(os.environ,{"GITHUB_RUN_ID":"123"})
    def test_missing_device_never_dispatches(self):
        c,src,path,_=self.conversion_fixture([{},{}])
        with patch.object(p.time,"sleep"),self.assertRaisesRegex(TimeoutError,"not observable"):c.convert_owned(src,path,4096,4096,2)
        self.assertFalse(any(x.args[0]=="vm.device.convert" for x in c.call.call_args_list))
        c.job.assert_not_called()
    @patch.dict(os.environ,{"GITHUB_RUN_ID":"123"})
    def test_wrong_device_refuses_without_mutation(self):
        c,src,path,_=self.conversion_fixture([{"/dev/zvol/rdtepool/fdy123dataa":"rdtepool/foreign"}])
        with self.assertRaisesRegex(ValueError,"device identity"):c.convert_owned(src,path,4096,4096,1)
        c.job.assert_not_called()
    @patch.dict(os.environ,{"GITHUB_RUN_ID":"123"})
    def test_wrong_source_size_and_cross_slot_refused(self):
        c,src,path,_=self.conversion_fixture([],source_size=1024)
        with self.assertRaisesRegex(ValueError,"staged source identity"):c.convert_owned(src,path,4096,4096,1)
        with self.assertRaisesRegex(ValueError,"owned conversion source"):c.convert_owned(src.replace("dataa","datab"),path,4096,4096,1)
        c.job.assert_not_called()
    @patch.dict(os.environ,{"GITHUB_RUN_ID":"123"})
    def test_failed_conversion_never_replayed(self):
        c,src,path,dest=self.conversion_fixture([{"/dev/zvol/rdtepool/fdy123dataa":"rdtepool/fdy123dataa"}])
        c.job.side_effect=ValueError("native asynchronous job failed")
        with self.assertRaises(ValueError):c.convert_owned(src,path,4096,4096,3)
        self.assertEqual(sum(x.args[0]=="vm.device.convert" for x in c.call.call_args_list),1)
        self.assertEqual(c.conversion_observations[0]["dispatches"],1)
if __name__=="__main__":unittest.main(verbosity=2)
