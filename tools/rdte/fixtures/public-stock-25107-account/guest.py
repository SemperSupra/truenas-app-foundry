#!/usr/bin/env python3
"""Public stock TrueNAS 25.10.7 account HIL; disposable synthetic guest only."""
# R81 native opt-in: one disposable stock 25.10.7 account lifecycle qualification.
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import secrets
import stat
import time

SCHEMA = "public.stock-25107-account-native/v1"

def require(receipt, name, accepted):
    receipt["checks"][name] = "PASS" if accepted else "FAIL"
    if not accepted:
        receipt["first_failure"] = receipt.get("first_failure") or name
        raise RuntimeError("native oracle did not match")

def ddp_module():
    path = Path(__file__).resolve().parents[2] / "vendor/truenas-kvm/scripts/truenas_middleware_ddp_probe.py"
    spec = importlib.util.spec_from_file_location("public_stock25107_ddp", path)
    if not path.is_file() or spec is None or spec.loader is None:
        raise RuntimeError("public DDP adapter unavailable")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

class Client:
    def __init__(self, mod, port, tls, timeout):
        self.mod, self.ws, self.seq = mod, mod.WebSocket("127.0.0.1", port, timeout=timeout, tls=tls), 0
        self.ws.send_json({"msg":"connect","version":"1","support":["1"]})
        reply = mod.wait_for(self.ws, lambda m:m.get("msg") in ("connected","failed"))
        if reply.get("msg")!="connected":
            self.close()
            raise RuntimeError("middleware connection refused")
    def call(self, method, *args):
        self.seq += 1
        return self.mod.ddp_call(self.ws,str(self.seq),method,list(args))
    def close(self):
        if self.ws is not None:
            self.ws.close()
            self.ws = None

def login(session, user, password):
    return session.call("auth.login_ex", {"mechanism":"PASSWORD_PLAIN","username":user,
                          "password":password,"login_options":{"user_info":True}})

def strict_user(value, name, primary_gid):
    if not isinstance(value,dict):
        return None
    privilege=value.get("privilege")
    if not isinstance(privilege,dict) or set(privilege)!={"roles","allowlist","web_shell","webui_access"}:
        return None
    roles=privilege.get("roles")
    if isinstance(roles,dict):
        roles=roles.get("$set") if set(roles)=={"$set"} else None
    uid=value.get("pw_uid")
    if (type(uid) is not int or uid<1 or type(value.get("pw_gid")) is not int
            or value.get("pw_gid")!=primary_gid or value.get("pw_name")!=name
            or value.get("source")!="LOCAL" or value.get("local") is not True
            or value.get("account_attributes")!=["LOCAL"] or roles!=[]
            or privilege.get("allowlist")!=[] or privilege.get("web_shell") is not False
            or privilege.get("webui_access") is not False):
        return None
    return uid

def run_fixture(mod, port, tls, timeout, password, receipt):
    user_password=secrets.token_urlsafe(27)
    rotated_password=secrets.token_urlsafe(27)
    suffix=secrets.token_hex(5)
    username="r81_stock_"+suffix
    admin=None
    groups=[]
    user_id=None
    privilege_id=None

    def open_session():
        return Client(mod,port,tls,timeout)

    def positive(label,passwd,primary_gid,uid=None):
        client=open_session()
        try:
            auth=login(client,username,passwd)
            require(receipt,label+"_success",isinstance(auth,dict)
                    and auth.get("response_type")=="SUCCESS"
                    and auth.get("authenticator")=="LEVEL_1")
            native_id=strict_user(auth.get("user_info"),username,primary_gid)
            require(receipt,label+"_strict_local_authority",native_id is not None)
            current=client.call("auth.me")
            require(receipt,label+"_fresh_me",strict_user(current,username,primary_gid)==native_id)
            if uid is not None:
                require(receipt,label+"_same_native_uid",native_id==uid)
            require(receipt,label+"_logout",client.call("auth.logout") is True)
            denied=False
            try:
                client.call("auth.me")
            except RuntimeError as err:
                category=str(err).upper()
                denied=("ENOTAUTHENTICATED" in category or "NOT_AUTHENTICATED" in category)
            require(receipt,label+"_post_logout_typed_denial",denied)
            return native_id
        finally:
            client.close()

    def negative(label,passwd):
        client=open_session()
        try:
            auth=login(client,username,passwd)
            state=auth.get("response_type") if isinstance(auth,dict) else None
            if state=="SUCCESS":
                client.call("auth.logout")
            require(receipt,label+"_auth_err",state=="AUTH_ERR")
        finally:
            client.close()

    def query(method,identifier):
        return admin.call(method+".query",[["id","=",identifier]])

    try:
        admin=open_session()
        auth=login(admin,"truenas_admin",password)
        require(receipt,"fresh_disposable_admin",isinstance(auth,dict) and auth.get("response_type")=="SUCCESS")
        installed=admin.call("system.version")
        require(receipt,"stock_25_10_7",isinstance(installed,str) and "25.10.7" in installed)

        def create_group(label):
            ident=admin.call("group.create",{"name":"r81_grp_"+suffix+"_"+label,"smb":False})
            require(receipt,label+"_group_id",type(ident) is int)
            groups.append(ident)
            value=admin.call("group.query",[["id","=",ident]],{"get":True})
            gid=value.get("gid") if isinstance(value,dict) else None
            require(receipt,label+"_gid",type(gid) is int and gid>0)
            return ident,gid

        primary_id,primary_gid=create_group("primary")
        eligible_id,eligible_gid=create_group("eligible")
        require(receipt,"distinct_primary_and_eligible",primary_gid!=eligible_gid)
        privilege=admin.call("privilege.create",{
            "name":"R81 public disposable "+suffix,"local_groups":[eligible_gid],
            "ds_groups":[],"roles":[],"web_shell":False,
        })
        privilege_id=privilege.get("id") if isinstance(privilege,dict) else None
        require(receipt,"empty_role_privilege",type(privilege_id) is int
                and privilege.get("roles")==[] and privilege.get("web_shell") is False)
        created=admin.call("user.create",{
            "username":username,"full_name":"R81 disposable user",
            "password":user_password,"group":primary_id,"groups":[eligible_id],"smb":False,
        })
        user_id=created.get("id") if isinstance(created,dict) else None
        require(receipt,"created_local_user",type(user_id) is int)
        fetched=admin.call("user.query",[["id","=",user_id]],{"get":True})
        require(receipt,"supplementary_only_login_group",
                isinstance(fetched,dict) and fetched.get("local") is True
                and isinstance(fetched.get("group"),dict)
                and fetched["group"].get("id")==primary_id
                and eligible_id in fetched.get("groups",[]))
        native_uid=positive("supplementary_login",user_password,primary_gid)
        admin.call("user.update",user_id,{"groups":[]})
        negative("removed_group",user_password)
        admin.call("user.update",user_id,{"groups":[eligible_id]})
        positive("restored_group",user_password,primary_gid,native_uid)
        admin.call("user.update",user_id,{"password":rotated_password})
        negative("old_password",user_password)
        positive("new_password",rotated_password,primary_gid,native_uid)
        admin.call("user.update",user_id,{"locked":True})
        negative("locked",rotated_password)
        admin.call("user.update",user_id,{"locked":False})
        positive("unlocked",rotated_password,primary_gid,native_uid)
        admin.call("user.delete",user_id,{"delete_group":False})
        require(receipt,"deleted_user_absent",query("user",user_id)==[])
        user_id=None
        negative("deleted",rotated_password)
        receipt["lifecycle"]="EIGHT_STOCK_PHASES_OBSERVED"
    finally:
        cleaned=receipt["cleanup"]
        cleaned["user"]="NOT_CREATED" if user_id is None else "UNKNOWN"
        cleaned["privilege"]="NOT_CREATED" if privilege_id is None else "UNKNOWN"
        cleaned["groups"]="NOT_CREATED" if not groups else "UNKNOWN"
        if admin is not None:
            if user_id is not None:
                try:
                    admin.call("user.delete",user_id,{"delete_group":False})
                    cleaned["user"]="PASS" if query("user",user_id)==[] else "FAIL"
                except Exception:
                    cleaned["user"]="UNKNOWN"
            elif receipt["checks"].get("deleted_user_absent")=="PASS":
                cleaned["user"]="PASS"
            if privilege_id is not None:
                try:
                    admin.call("privilege.delete",privilege_id)
                    cleaned["privilege"]="PASS" if query("privilege",privilege_id)==[] else "FAIL"
                except Exception:
                    cleaned["privilege"]="UNKNOWN"
            if groups:
                outcomes=[]
                for ident in reversed(groups):
                    try:
                        admin.call("group.delete",ident,{"delete_users":False})
                        outcomes.append(query("group",ident)==[])
                    except Exception:
                        outcomes.append(False)
                cleaned["groups"]="PASS" if all(outcomes) else "FAIL"
            try:
                cleaned["admin_logout"]="PASS" if admin.call("auth.logout") is True else "FAIL"
            except Exception:
                cleaned["admin_logout"]="UNKNOWN"
            admin.close()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--target-version",required=True)
    parser.add_argument("--host",required=True)
    parser.add_argument("--port",type=int,required=True)
    parser.add_argument("--password-file",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--tls",action="store_true")
    parser.add_argument("--timeout",type=float,default=8)
    args=parser.parse_args()
    receipt={"schema":SCHEMA,"classification":"NOT_RUN","target_version":"25.10.7",
             "private_product_tested":False,"public_vendor_disposable_guest_only":True,
             "credentials_in_receipt":False,"native_login_and_logout_evidence":False,
             "checks":{},"cleanup":{},"lifecycle":"NOT_RUN","first_failure":None}
    start=time.monotonic()
    try:
        if args.target_version!="25.10.7" or args.host!="127.0.0.1" or not 1<=args.port<=65535:
            raise ValueError("unapproved target version/host/port")
        p=args.password_file
        if not p.is_file() or not p.stat().st_mode & stat.S_IRUSR or p.stat().st_mode & 0o077:
            raise ValueError("disposable admin password file must be mode 0600")
        password=p.read_text(encoding="utf-8").strip()
        if not 20<=len(password)<=256:
            raise ValueError("invalid disposable credential length")
        run_fixture(ddp_module(),args.port,args.tls,args.timeout,password,receipt)
        success=(receipt["lifecycle"]=="EIGHT_STOCK_PHASES_OBSERVED"
                 and receipt["checks"]
                 and all(v=="PASS" for v in receipt["checks"].values())
                 and receipt["cleanup"]
                 and all(v in ("PASS","NOT_CREATED") for v in receipt["cleanup"].values()))
        receipt["classification"]="SUPPORTED" if success else "ORACLE_FAILURE"
        receipt["native_login_and_logout_evidence"]=success
    except Exception as err:
        # Never serialize exception text: upstream RPC may contain credential material.
        receipt["classification"]="INCONCLUSIVE"
        receipt["failure_class"]=type(err).__name__
        receipt["first_failure"]=receipt.get("first_failure") or "rpc_or_transport_boundary"
    receipt["duration_seconds"]=round(time.monotonic()-start,3)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(receipt,sort_keys=True,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"schema":receipt["schema"],"classification":receipt["classification"],
                      "first_failure":receipt["first_failure"],
                      "checks_completed":len(receipt["checks"]),
                      "cleanup":receipt["cleanup"]},sort_keys=True))
    return 0 if receipt["classification"]=="SUPPORTED" else 1

if __name__=="__main__":
    raise SystemExit(main())
