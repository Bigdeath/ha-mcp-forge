"""Private socket discovery/pairing and no network fallback; isolated filesystem."""
import json, tempfile, os, threading, socketserver, http.server
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from unittest.mock import patch
from types import SimpleNamespace
import stat
import httpx
from fastapi import HTTPException
from api import host_extension_client as h, service_admin as service
class Server(socketserver.UnixStreamServer): pass
class Handle(http.server.BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def do_GET(self):
        if self.headers.get("Authorization")!="Bearer "+'a'*64 or self.path!="/v1/health":
            self.send_response(401);self.end_headers();return
        payload=json.dumps({"protocol":"forge-host-logs-1","z2m_logs_available":False,"dashboard_rendering_available":True,"dashboard_view_scope":True,"dashboard_private_relay":True,"dashboard_security_status":"isolated"}).encode()
        self.send_response(200);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(payload)));self.end_headers();self.wfile.write(payload)
with tempfile.TemporaryDirectory() as d:
    root=Path(d);ipc=root/"renderer";ipc.mkdir(mode=0o700)
    key=ipc/"key";key.write_text('a'*64);key.chmod(0o600);sock=ipc/"render.sock"
    server=None;worker=None
    try:
        server=Server(str(sock),Handle);sock.chmod(0o600)
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
    except PermissionError:
        # Managed test environments may forbid AF_UNIX. Exercise the exact
        # validation/pairing logic with a synthetic socket stat and HTTP transport.
        print("LIMITATION: actual Unix socket denied by environment; pairing validation uses simulated transport")
    from contextlib import ExitStack
    with ExitStack() as stack:
        if server is None:
            orig=Path.lstat
            def pretend(path,*args,**kwargs):
                if path==sock:return SimpleNamespace(st_mode=stat.S_IFSOCK|0o600,st_uid=ipc.stat().st_uid)
                return orig(path,*args,**kwargs)
            stack.enter_context(patch.object(Path,"lstat",pretend))
            def handler(req):
                assert req.headers["authorization"]=="Bearer "+"a"*64
                return httpx.Response(200,json={"protocol":"forge-host-logs-1","z2m_logs_available":False,"dashboard_rendering_available":True,"dashboard_view_scope":True,"dashboard_private_relay":True,"dashboard_security_status":"isolated"})
            stack.enter_context(patch.object(h.httpx,"HTTPTransport",lambda **kw:httpx.MockTransport(handler)))
        try:
            backups=root/"backups";backups.mkdir()
            with patch.object(h,"RENDER_SOCKET",sock),patch.object(h,"RENDER_KEY",key):
                assert h.discover_local_renderer()["transport"]=="local_socket"
                assert h.local_renderer_available() and service.renderer_status(backups)["local_renderer_detected"]
                with patch.object(h,"probe",side_effect=HTTPException(503,"Stale socket")):
                    assert h.discover_local_renderer()
                    assert not h.local_renderer_available()
                    assert not service.renderer_status(backups)["local_renderer_detected"]
                result=service.pair_local_renderer(backups);assert result["dashboard_rendering_available"]
                cfg=h.load(backups);assert h.secure_render_transport(cfg) and h.probe(cfg)["dashboard_rendering_available"]
                from contextlib import nullcontext
                stack.enter_context(patch("api.renderer_relay.private_relay",lambda *a,**k:nullcontext("relay-"+"c"*32+".sock")))
                probe_patch=patch.object(h,"probe",return_value={"dashboard_rendering_available":True,"dashboard_private_relay":True,"dashboard_security_status":"isolated"});probe_patch.start()
                def render(req):
                    body=json.loads(req.content);assert body["relay"]=="relay-"+"c"*32+".sock" and "core_port" not in body and body["dashboard"]=="default" and "core_host" not in body
                    return httpx.Response(200,headers={"content-type":"image/jpeg"},stream=httpx.ByteStream(b"jpeg"))
                with patch.object(h,"_client",lambda cfg,timeout:httpx.Client(transport=httpx.MockTransport(render))):
                    assert h.render_dashboard(cfg,"default",None,"fixture-token",ha_origin="http://127.0.0.1:80")==b"jpeg"
                def partial(req):
                    return httpx.Response(200,headers={"content-type":"image/jpeg","X-Forge-pending-indicators":"2","X-Forge-templates-denied":"1","X-Forge-map-tiles-incomplete":"unsafe"},stream=httpx.ByteStream(b"jpeg"))
                with patch.object(h,"_client",lambda cfg,timeout:httpx.Client(transport=httpx.MockTransport(partial))):
                    data,meta=h.render_dashboard(cfg,"default",None,"fixture-token",ha_origin="http://127.0.0.1:80",with_meta=True)
                    assert data==b"jpeg" and meta=={"pending_indicators":2,"templates_denied":1}

                def fail(req):return httpx.Response(502,json={"detail":{"stage":"page_load","secret":"Never return this"}})
                with patch.object(h,"_client",lambda cfg,timeout:httpx.Client(transport=httpx.MockTransport(fail))):
                    try:h.render_dashboard(cfg,"default",None,"fixture-token",ha_origin="http://127.0.0.1:80")
                    except HTTPException as exc:assert exc.detail=="Dashboard renderer failed at page_load"
                    else:raise AssertionError("Expected bounded renderer failure stage")

                try:service.pair_local_renderer(backups)
                except ValueError:pass
                else:raise AssertionError("Should require removal of existing configured service")
                probe_patch.stop()
                key.chmod(0o644);assert not h.discover_local_renderer();assert not h.secure_render_transport(cfg)
                try:h.probe(cfg)
                except HTTPException:pass
                else:raise AssertionError("Insecure key accepted")
                key.chmod(0o600);key.write_text('b'*64)
                try:h.probe(cfg)
                except HTTPException:pass
                else:raise AssertionError("Changed pairing key accepted")
                service.disconnect(backups,"host_extension");assert not h.load(backups)
        finally:
            if server:server.shutdown();server.server_close();worker.join()
print("PASS: fixed private Unix socket, authenticating local renderer, explicit pairing, no overwrite or insecure key fallback")

# Docker and HAOS use the same private protocol, with a fixed alternate path.
with tempfile.TemporaryDirectory() as d:
    from api.settings import settings
    base=Path(d);haos=base/"haos";docker=base/".storage"/"ha_mcp_forge_renderer"
    for folder in (haos,docker):
        folder.mkdir(parents=True,mode=0o700)
        key=folder/"key";key.write_text("a"*64);key.chmod(0o600)
    fallback=docker/"render.sock";primary=haos/"render.sock"
    real_lstat=Path.lstat
    active={fallback}
    def fake_lstat(p,*a,**kw):
        if p in active:return SimpleNamespace(st_mode=stat.S_IFSOCK|0o600,st_uid=p.parent.stat().st_uid)
        return real_lstat(p,*a,**kw)
    with patch.dict(os.environ,{"CONFIG_ROOT":str(base)}),patch.object(h,"RENDER_SOCKET",primary),patch.object(h,"RENDER_KEY",primary.with_name("key")),patch.object(Path,"lstat",fake_lstat):
        assert h._discover_local()[1]==fallback
        active.add(primary);assert h._discover_local()==({},None)
        active.remove(fallback);assert h._discover_local()[1]==primary
print("PASS: fixed Container socket discovered, ambiguous dual renderer rejected")

# The app's authenticated endpoint can select the Core port on its fixed private
# host only. An ordinary network-connected renderer must reject this override.
import importlib
from fastapi.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"host-extension"))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"api"))
with patch.dict(os.environ,{"FORGE_HOST_EXTENSION_KEY":"a"*64,"FORGE_RENDERER_ENABLED":"1","FORGE_RENDER_HA_ORIGIN":"http://192.0.2.1:8123","FORGE_RENDER_LOCAL_IPC":"1","FORGE_RENDER_SECURITY_STATUS":"isolated"}):
    host=importlib.import_module("host_extension")
    renderer=importlib.import_module("dashboard_renderer")
    request={"dashboard":"default","access_token":"fixture-token","viewport":"desktop","relay":"relay-"+"b"*32+".sock"}
    with patch.object(renderer,"browser_capture",return_value=b"jpeg") as capture,patch("renderer_loopback.loopback_relay",lambda name:nullcontext("http://127.0.0.1:49123")):
        client=TestClient(host.app);headers={"Authorization":"Bearer "+"a"*64}
        r=client.post("/v1/dashboard/render",json=request,headers=headers)
        assert r.status_code==200,r.text
        assert capture.call_args.args[0]=="http://127.0.0.1:49123"
        assert client.post("/v1/dashboard/render",json={**request,"core_host":"example.test"},headers=headers).status_code==422
        assert client.post("/v1/dashboard/render",json={**request,"core_port":80},headers=headers).status_code==422
        assert client.post("/v1/dashboard/render",json={k:v for k,v in request.items() if k!="relay"},headers=headers).status_code==422
        with patch.dict(os.environ,{"FORGE_RENDER_SECURITY_STATUS":"network_isolation_unavailable"}):
            assert client.post("/v1/dashboard/render",json=request,headers=headers).status_code==409
        with patch.dict(os.environ,{"FORGE_RENDER_LOCAL_IPC":"0"}):
            assert client.post("/v1/dashboard/render",json=request,headers=headers).status_code==422
print("PASS: fixed per-capture private relay, direct Core destination denied and no remote relay override")

# Default port canonicalization must match actual browser location.origin and
# the websocket route. Keep explicit non-default ports.
from dashboard_renderer import validated_origin,same_origin
assert validated_origin("http://127.0.0.1:80")=="http://127.0.0.1"
assert validated_origin("https://127.0.0.1:443")=="https://127.0.0.1"
assert validated_origin("http://127.0.0.1:8123")=="http://127.0.0.1:8123"
assert same_origin("http://127.0.0.1/lovelace",validated_origin("http://127.0.0.1:80"))
print("PASS: canonical browser origins for ports 80, 443 and explicit non-default ports")
from api.image_access import approved_render_templates
from dashboard_renderer import READ_TYPES,_safe_greeting,_session_script
assert {"map_tiles/access_token","usage_prediction/common_control"} <= READ_TYPES
assert "render_template" not in READ_TYPES and "call_service" not in READ_TYPES
assert _safe_greeting("Willkommen {{ user }}") and not _safe_greeting("{{ states('sensor.private') }}") and not _safe_greeting("{{ user }} {% for x in states %}")
doc={"views":[{"path":"one","cards":[{"content":"{{ states('sensor.one') }}"}]},{"path":"two","cards":[{"content":"{{ states('sensor.two') }}"}]}]}
assert approved_render_templates(doc,"one")==["{{ states('sensor.one') }}"]
assert approved_render_templates(doc,"0")==["{{ states('sensor.one') }}"]
assert set(approved_render_templates(doc))=={"{{ states('sensor.one') }}","{{ states('sensor.two') }}"}
assert "selectedLanguage" in _session_script("http://127.0.0.1","fixture","de")
print("PASS: map and suggestions reads, exact view templates only, selected HA language")


# Reproduce archive extraction with umask 077. Explicit Dockerfile modes and
# the unprivileged read check must work regardless of the host extraction mode.
import runpy
with tempfile.TemporaryDirectory() as d:
    old=os.umask(0o077)
    try:
        built=runpy.run_path(str(Path(__file__).resolve().parents[2]/"scripts/build-haos-renderer.py"))["build"](Path(__file__).resolve().parents[2],Path(d)/"staged")
    finally:os.umask(old)
    assert (built/"host_extension.py").stat().st_mode & 0o777==0o600
    docker=(built/"Dockerfile").read_text()
    assert "COPY --chmod=0644 host_extension.py dashboard_renderer.py renderer_loopback.py renderer_safety.py ./" in docker
    assert "COPY --chmod=0644 z2m_logs.py response_paging.py settings.py ./" in docker
    assert "COPY --chmod=0644 start.py ./" in docker
    assert "os.setuid(65534)" in docker and "p.read_bytes()" in docker
    assert "chmod 0644 /app/*.py" in docker and "RUN chmod 0644 /app/start.py" in docker
print("PASS: archive umask 077 cannot make renderer program modules unreadable; private IPC modes unchanged")


# Large exact templates from real world dashboard configurations are not
# silently replaced by Jinja source; keep legacy renderer compatibility.
long="{% set ids = ["+"a"*3800+"] %}{{ 1 }}"
weather="{# "+"x"*2850+" #}{{ 2 }}"
large_doc={"views":[{"path":"one","cards":[{"content":long},{"content":weather},{"content":"{{ 3 }}"}]},{"path":"two","cards":[{"content":"{{ 4 }}"}]}]}
assert long not in approved_render_templates(large_doc)
assert weather not in approved_render_templates(large_doc)
assert approved_render_templates(large_doc,"one",extended=True)==[long,weather,"{{ 3 }}"]
assert approved_render_templates(large_doc,extended=True)==[long,weather,"{{ 3 }}","{{ 4 }}"]
from dashboard_renderer import _approved_template_set,RenderError,_settle_visible_cards
assert _approved_template_set(approved_render_templates(large_doc,"one",extended=True))=={long,weather,"{{ 3 }}"}
for invalid in (["x"*(16*1024+1)],["a"*16000+str(i) for i in range(13)],["{{ 1 }}"]*129):
    try:_approved_template_set(invalid)
    except RenderError:pass
    else:raise AssertionError("Oversized renderer template list accepted")
class LoadingFixture:
    def __init__(self):self.calls=0
    def evaluate(self,script):
        assert "hui-root" in script
        self.calls+=1
        return {"pending":1 if self.calls<3 else 0,"maps":0}
    def wait_for_timeout(self,ms):assert 0<ms<=2000
fixture=LoadingFixture()
import time
assert _settle_visible_cards(fixture,time.monotonic()+20,set())=={"pending":0,"maps":0}
assert fixture.calls==3
print("PASS: extended exact approved templates remain bounded, legacy compatible; readiness waits for visible loading")

# Freeze only ongoing state deltas in the temporary browser at capture time.
from dashboard_renderer import _freeze_state_updates
updates=[{"type":"event","id":1,"event":{"state":"changed"}},{"type":"result","id":1,"success":True},{"type":"event","id":2,"event":{"template":"ready"}}]
assert _freeze_state_updates(updates,{1})==updates[1:]
assert _freeze_state_updates(updates[0],{1}) is None
assert _freeze_state_updates(updates[2],{1})==updates[2]
assert _freeze_state_updates(updates,set())==updates
print("PASS: capture-only state-delta freeze preserves replies and templates")
