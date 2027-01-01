#!/usr/bin/env python3
"""Regression for the real client's short-plan sequence and fail-closed boundaries."""
import hashlib
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
from fastapi import HTTPException
import native_management as nm

def digest(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()

def denied(fn,status):
    try:fn()
    except HTTPException as exc:
        assert exc.status_code==status,(exc.status_code,exc.detail)
    else:raise AssertionError(f"Expected {status}")

class Fixture(nm.Manager):
    def __init__(self,root):
        self.root=Path(root);self.hash=digest;self.redact=lambda d:d
        self.revision=1;self.applied=[]
    def _config_plan(self,domain,p):
        nm.strict(p,{"action"},{"action","config_key","entity_id","config","review_protected_conditions","skip_condition"})
        return {**p,"domain":domain,"file_revision":self.revision}
    def _config_apply(self,plan):
        self.applied.append(plan)
        return {"verified":True}

def plan(mgr,payload,domain="automation"):
    return mgr.execute(domain,"@config_plan",payload,False,True)["result"]

def apply(mgr,payload,domain="automation",confirmed=True,read_only=False):
    return mgr.execute(domain,"@config_apply",payload,confirmed,read_only)

with tempfile.TemporaryDirectory() as work:
    mgr=Fixture(work)
    actor=nm.CONFIG_PLAN_ACTOR.set("first")
    try:
        for domain in nm.CONFIG_DOMAINS:
            for action in ("create","update"):
                args={"action":action,"config_key":"fixture","config":{"alias":"Test"}}
                preview=plan(mgr,args,domain)
                short=preview["compact_apply_payload"]
                assert short=={"plan_hash":preview["plan_hash"]}
                assert preview["apply_payload"]=={**args,**short}
                assert apply(mgr,short,domain)["verified"]
                denied(lambda:apply(mgr,short,domain),409)
                preview=plan(mgr,args,domain)
                assert apply(mgr,preview["apply_payload"],domain)["verified"]
        print("PASS: ordinary hash-only and full create/update for automation, script and scene")
        args={"action":"create","config_key":"fixture","config":{"alias":"Test"}}
        preview=plan(mgr,args);short=preview["compact_apply_payload"]
        count=len(mgr.applied)
        denied(lambda:apply(mgr,short,confirmed=False),403)
        denied(lambda:apply(mgr,short,read_only=True),403)
        denied(lambda:apply(mgr,{**short,"action":"update"}),409)
        denied(lambda:apply(mgr,{**short,"config_key":"other"}),409)
        denied(lambda:apply(mgr,short,"script"),409)
        denied(lambda:apply(Fixture(Path(work)/"other"),short),409)
        other=nm.CONFIG_PLAN_ACTOR.set("second")
        try:denied(lambda:apply(mgr,short),409)
        finally:nm.CONFIG_PLAN_ACTOR.reset(other)
        mgr.revision+=1
        denied(lambda:apply(mgr,short),409)
        assert len(mgr.applied)==count
        preview=plan(mgr,args);short=preview["compact_apply_payload"]
        with patch.object(nm.time,"monotonic",return_value=nm.time.monotonic()+nm._CONFIG_PLAN_TTL+1):
            denied(lambda:apply(mgr,short),409)
        denied(lambda:apply(mgr,{"plan_hash":"wrong"}),422)
        print("PASS: stale, expired, wrong actor/root/domain/target, invalid hash and unconfirmed writes blocked")
        for args in ({"action":"delete","config_key":"fixture"},
                     {"action":"run","config_key":"fixture","skip_condition":True},
                     {"action":"update","config_key":"fixture","config":{"alias":"Test"},"review_protected_conditions":True}):
            preview=plan(mgr,args)
            assert "compact_apply_payload" not in preview
            denied(lambda:apply(mgr,{"plan_hash":preview["plan_hash"]}),409)
            assert apply(mgr,preview["apply_payload"])["verified"]
        print("PASS: critical and run plans cannot use hash-only apply; existing complete contract retained")
        for i in range(nm._CONFIG_PLAN_MAX+2):
            preview=plan(mgr,{"action":"create","config_key":f"fixture{i}","config":{"alias":"Test"}})
            if i==0:old=preview["compact_apply_payload"]
        assert len(nm._CONFIG_PLANS)<=nm._CONFIG_PLAN_MAX
        denied(lambda:apply(mgr,old),409)
        print("PASS: bounded cache evicts oldest plans")
        apply_desc=next(x for x in nm.descriptors("automation") if x["name"]=="@config_apply")
        assert apply_desc["required_fields"]==["plan_hash"] and "action" in apply_desc["optional_fields"] and "compact_apply_payload" in apply_desc["payload_contract"]
        print("PASS: advertised apply parameter contract matches the implementation")
    finally:
        nm.CONFIG_PLAN_ACTOR.reset(actor)
        nm._CONFIG_PLANS.clear()
