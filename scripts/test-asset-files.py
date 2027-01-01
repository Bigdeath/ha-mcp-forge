#!/usr/bin/env python3
"""Exact asset revision, private restore, no path traversal or active content bypass."""
import tempfile
from pathlib import Path
from fastapi import HTTPException
from asset_files import Assets,checksum
from risk_policy import classify
def reject(fn,status=None):
    try:fn()
    except HTTPException as e:
        if status is not None:assert e.status_code==status,e
    else:raise AssertionError("Expected refusal")
with tempfile.TemporaryDirectory() as work:
    root=Path(work)/"config";root.mkdir();backup=Path(work)/"backup";backup.mkdir()
    assets=Assets(root,backup,lambda *a,**k:{"event_id":"fixture"},lambda s:s)
    def apply(p):
        plan=assets.plan(p)[0]
        return assets.execute("@asset_apply",{**p,"plan_hash":plan["plan_hash"]},True,False)
    path="www/forge/fixture.txt"
    created=apply({"action":"create","path":path,"content":"first\nsecond\n"})
    assert created["verified"] and assets.list({"path":"www/forge"})["total_count"]==1
    assert assets.get({"path":path,"content":True,"line_start":2})["content"]=="second\n"
    old=created["asset"]["sha256"]
    updated=apply({"action":"update","path":path,"content":"new","expected_hash":old})
    assert updated["verified"] and updated["backup"] and assets.history({"path":path})["total_count"]==1
    reject(lambda:assets.plan({"action":"update","path":path,"content":"stale","expected_hash":old}),409)
    delete={"action":"delete","path":path,"expected_hash":updated["asset"]["sha256"]}
    deleted=apply(delete);assert deleted["verified"] and not (root/path).exists()
    restored=apply({"action":"restore","path":path,"expected_hash":None,"backup_id":updated["backup"]})
    assert restored["verified"] and restored["asset"]["sha256"]==old
    for bad in ["../secret.txt","www/../secret.txt","www/.hidden.txt","www/configuration.yaml","custom_templates/readme.txt","/www/foo.txt"]:
        reject(lambda:assets.plan({"path":bad,"action":"create","content":"bad"}))
    (root/"www"/"link").symlink_to(root/"www"/"forge",target_is_directory=True)
    reject(lambda:assets.get({"path":"www/link/fixture.txt"}),403)
    reject(lambda:assets.plan({"action":"restore","path":"www/other.txt","expected_hash":None,"backup_id":updated["backup"]}),403)
    # The archived standalone requirements are not part of a native-only
    # public snapshot. Test the actual dependency pair in that environment.
    pins=Path(__file__).resolve().parents[1]/"api/requirements.txt"
    if pins.is_file():
        data=pins.read_text().lower();assert "jinja2==" in data and "markupsafe==" in data
    else:
        from importlib.metadata import requires,version
        from packaging.requirements import Requirement
        assert version("Jinja2") and version("MarkupSafe")
        assert any(Requirement(req).name.lower()=="markupsafe" for req in requires("Jinja2") or [])
    template=assets.plan({"action":"create","path":"custom_templates/fixture.jinja","content":"{% set a = [1] %}{{ a[0] }}"})[0]
    assert template["after"]["exists"] and not (root/"custom_templates"/"fixture.jinja").exists()
    reject(lambda:assets.plan({"action":"create","path":"custom_templates/broken.jinja","content":"{% if %}"}),422)
    reject(lambda:assets.plan({"action":"create","path":"www/broken.png","data_base64":"bm90IGltYWdl"}),422)
    # Exercise all supported binary formats through the real asset plan/apply path.
    import base64,io
    from PIL import Image
    for fmt,suffix in (("JPEG","jpg"),("PNG","png"),("GIF","gif"),("WEBP","webp")):
        sample=io.BytesIO();Image.new("RGB",(12,12),"blue").save(sample,format=fmt)
        encoded=base64.b64encode(sample.getvalue()).decode()
        result=apply({"action":"create","path":"www/forge/fixture."+suffix,"data_base64":encoded})
        assert result["verified"] and (root/("www/forge/fixture."+suffix)).read_bytes()==sample.getvalue()
    for action,p,group in [("create","www/script.js","security"),("restore",path,"destructive"),("delete",path,"destructive")]:
        changes=classify("integration",{"domain":"forge_files","command":"@asset_apply","payload":{"action":action,"path":p}})
        assert changes[0]["group"]==group,changes
    print("PASS restricted web asset CRUD, exact revision and rollback, private metadata, blocked symlink/traversal, invalid Jinja/images, active content permissions")
