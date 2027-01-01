"""Read-only sidecar and native client contract; no real user data."""
import json
import os
from pathlib import Path
import tempfile
import sys
from unittest.mock import patch
import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

KEY="a1"*32
os.environ["FORGE_HOST_EXTENSION_KEY"]=KEY
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"host-extension"))
import host_extension as server
import host_extension_client as client
from z2m_logs import Z2MLogRequest
import service_admin

def reject(fn,*args):
    try:fn(*args)
    except (ValueError,HTTPException):return
    raise AssertionError("Unexpected host extension acceptance")

with tempfile.TemporaryDirectory() as work:
    root=Path(work);logs=root/"logs";logs.mkdir()
    folder=logs/"fixture";folder.mkdir()
    (folder/"log.txt").write_text("info: one\nerror: token=private-text\nwarning: third\n")
    backup=root/"backups";backup.mkdir()
    env={**os.environ,"BACKUP_ROOT":str(backup)}
    with patch.object(server,"ROOT",logs), patch.dict(os.environ,env):
        test=TestClient(server.app)
        for path,method in [("/v1/health","GET"),("/v1/z2m/logs","POST")]:
            assert test.request(method,path,**({"json":{}} if method=="POST" else {})).status_code==401
        auth={"Authorization":"Bearer "+KEY}
        assert test.get("/v1/health",headers=auth).json()["z2m_logs_available"]
        assert test.get("/v1/health",headers=[("Authorization","Bearer "+KEY),("Authorization","Bearer "+KEY)]).status_code==401
        bad=test.post("/v1/z2m/logs",content=b"x"*9000,headers={**auth,"Content-Length":"1"})
        assert bad.status_code==413
        denied=test.post("/v1/dashboard/render",json={"access_token":"fixture-secret-marker","dashboard":123},headers=auth)
        assert denied.status_code==422 and "fixture-secret-marker" not in denied.text

        assert test.get("/health",headers=auth).status_code==404
        assert test.get("/docs",headers=auth).status_code==404
        assert test.post("/v1/z2m/logs",headers=auth,json={"app_slug":"forbidden"}).status_code==422
        assert test.post("/v1/z2m/logs",headers=auth,json={"search":"x"*10000}).status_code==413
        raw=test.post("/v1/z2m/logs",headers=auth,json={"lines":2}).json()
        assert raw["returned"]==2 and all("private-text" not in x for x in raw["lines"]) and raw["next_cursor"]
        cfg=client.validate("http://127.0.0.1:8486",KEY)
        assert client._origin(cfg)[0]=="http://127.0.0.1:8486"
        reject(client.validate,"http://host/path",KEY)
        reject(client.validate,"http://host","bad-key")
        reject(client._origin,client.validate("http://8.8.8.8",KEY))
        calls=[]
        def transport(method,path,body=None):
            calls.append((method,path,body))
            response=test.request(method,path,headers=auth,**({"json":body} if body is not None else {}))
            if response.status_code!=200:raise HTTPException(response.status_code,"fixture request rejected")
            return response.json()
        with patch.object(client,"_request",side_effect=lambda cfg,method,path,body=None,**kwargs:transport(method,path,body)):
            assert client.probe(cfg)["z2m_logs_available"]
            fields={"url":cfg["url"],"username":"","password":"","token":KEY,"allow_write":False,"keep_credentials":False}
            saved=service_admin.configure(backup,"host_extension",fields);assert saved["configured"]
            assert (backup.parent/"host-extension.json").stat().st_mode&0o077==0
            assert client.load(backup)==cfg
            deny_write={**fields,"allow_write":True};reject(service_admin.configure,backup,"host_extension",deny_write)
            read=client.read_logs(cfg,Z2MLogRequest(lines=2))
            assert read["source"]=="forge-host-extension" and read["next_cursor"].startswith("host:")
            more=client.read_logs(cfg,Z2MLogRequest(lines=2,cursor=read["next_cursor"]))
            assert more["lines"]==["info: one"] and more["next_cursor"] is None
            inventory=service_admin.inventory(backup,lambda:{"components":[]},lambda _:[])
            assert inventory["connections"]["host_extension"]["configured"] and KEY not in json.dumps(inventory)
            service_admin.disconnect(backup,"host_extension");assert client.load(backup)=={}
        print("PASS: optional host log extension auth, bounded filters, private origins, redaction, paginated reads, local setup and disconnect")

# Browser errors are intentionally sanitized; a CI or real host can diagnose a
# failed stage without the dashboard URL, temporary token or raw Chrome logs.
import dashboard_renderer as renderer
render_body={"dashboard":"fixture","access_token":"fixture-private-access-token","viewport":"desktop"}
with patch.dict(os.environ,{"FORGE_RENDERER_ENABLED":"1","FORGE_RENDER_HA_ORIGIN":"http://127.0.0.1:8123"}):
    with patch.object(renderer,"browser_capture",side_effect=renderer.RenderError("fixture-private-access-token","browser_start")),patch.object(server.logging.getLogger("forge.renderer"),"warning") as warn:
        response=TestClient(server.app).post("/v1/dashboard/render",headers={"Authorization":"Bearer "+KEY},json=render_body)
        assert response.status_code==502 and "fixture-private-access-token" not in response.text
        warn.assert_called_once_with("Dashboard render failed at stage=%s","browser_start")
    with patch.object(renderer,"browser_capture",side_effect=renderer.RenderError("fixture-private-access-token","untrusted-stage")),patch.object(server.logging.getLogger("forge.renderer"),"warning") as warn:
        response=TestClient(server.app).post("/v1/dashboard/render",headers={"Authorization":"Bearer "+KEY},json=render_body)
        assert response.status_code==502
        warn.assert_called_once_with("Dashboard render failed at stage=%s","validation")
assert renderer.LAUNCH_TIMEOUT_MS>=20000 and renderer.CAPTURE_SECONDS<90
print("PASS: bounded browser startup and authenticated sanitized renderer stage diagnostics")
