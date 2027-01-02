"""Renderer cgroup-v2 measurements – no host or real service access."""
import importlib.util
import logging
from pathlib import Path
import tempfile
import time
spec=importlib.util.spec_from_file_location("renderer",Path(__file__).resolve().parents[2]/"host-extension/dashboard_renderer.py")
mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
with tempfile.TemporaryDirectory() as d:
 p=Path(d);probe=mod.CaptureResources(p,interval=.01)
 assert probe.read() is None
 def set_mem(current,anon,file,inactive):
  (p/"memory.current").write_text(str(current))
  (p/"memory.stat").write_text(f"anon {anon}\nfile {file}\ninactive_file {inactive}\nother 100\n")
 mib=1048576
 set_mem(250*mib,20*mib,200*mib,190*mib)
 (p/"cpu.stat").write_text("usage_usec 1000\n")
 probe.begin()
 assert probe.first["working_set"]==60*mib
 set_mem(900*mib,650*mib,230*mib,210*mib)
 (p/"cpu.stat").write_text("usage_usec 12000\n")
 probe.sample() # deterministic peak even on a busy CI runner
 set_mem(250*mib,20*mib,200*mib,190*mib)
 report=probe.finish()
 assert report["cpu"]["time_ms"]==11 and report["cpu"]["avg_millicores"]>0
 assert probe.samples>=3 and probe.peak["current"]==900*mib and probe.peak["working_set"]==690*mib
 assert probe.last["working_set"]==60*mib and not probe.thread.is_alive()
 (p/"memory.current").write_text("bad");assert probe.read() is None
 set_mem(100,50,0,200);assert probe.read()["working_set"]==0
print("PASS: cgroup memory, working set, sampled peak, missing/malformed data and cleanup")

# Count only bounded request identifiers, not URLs or data.
reads=mod.CaptureReadStats();reads.begin((1,1));reads.begin((1,1));reads.begin((1,2));reads.end((1,1));reads.end((1,2),True);reads.end((1,2),True)
assert reads.report()=={"history_requests":2,"history_failed":1,"history_pending":0}
for i in range(600):reads.begin((2,i))
assert len(reads.pending)==512 and reads.report()["history_pending"]==600
print("PASS: bounded history read counts, failures and pending requests")

# A 77-request burst matches the reported complex dashboard workload. The
# bounded FIFO keeps only three backend jobs active, including across routes.
gate=mod.CaptureHistoryGate(maximum=3,queue_limit=256);dispatch=[];rejected=[]
for i in range(77):
    gate.submit(i,lambda i=i:dispatch.append(i),lambda i=i:rejected.append(i))
assert dispatch==[0,1,2] and len(gate.waiting)==74 and gate.peak==3
for i in range(77):
    assert i in gate.active
    gate.done(i)
assert dispatch==list(range(77)) and not rejected and gate.report()=={"history_upstream_requests":77,"history_peak_inflight":3,"history_queued":0}
gate=mod.CaptureHistoryGate(maximum=1,queue_limit=1);seen=[]
gate.submit("a",lambda:seen.append("a"),lambda:seen.append("reject-a"))
gate.submit("b",lambda:seen.append("b"),lambda:seen.append("reject-b"))
assert not gate.submit("c",lambda:seen.append("c"),lambda:seen.append("reject-c"))
assert gate.cancel_waiting("b") and not gate.cancel_waiting("a")
gate.submit("d",lambda:seen.append("d"),lambda:seen.append("reject-d"))
gate.stop();gate.done("a")
assert seen==["a","reject-c"] and gate.report()["history_queued"]==1
gate.close();assert seen==["a","reject-c","reject-d"] and gate.report()["history_queued"]==0
gate=mod.CaptureHistoryGate(maximum=1);seen=[]
def broken():raise OSError("fixture")
gate.submit("a",broken,lambda:seen.append("rejected"));gate.submit("b",lambda:seen.append("b"),lambda:None)
assert seen==["rejected","b"] and gate.peak==1
print("PASS: 77-request burst bounded to three active reads, FIFO, cancellation, overflow, stop and dispatch errors")

# A later WebSocket burst must not wait behind every already queued HTTP
# request. FIFO is retained per transport and the global cap stays at three.
gate=mod.CaptureHistoryGate(maximum=3);order=[]
for i in range(66):gate.submit(("http",i),lambda i=i:order.append(("http",i)),lambda:None,lane="http")
for i in range(11):gate.submit(("ws",i),lambda i=i:order.append(("ws",i)),lambda:None,lane="ws")
assert order==[("http",i) for i in range(3)]
for i in range(77):
    assert order[i] in gate.active
    gate.done(order[i])
assert order[3:7]==[("ws",0),("http",3),("ws",1),("http",4)],order[:7]
assert [i for lane,i in order if lane=="http"]==list(range(66))
assert [i for lane,i in order if lane=="ws"]==list(range(11))
assert gate.peak==3 and gate.lane_dispatches=={"http":66,"ws":11}
assert reads.timings["ws"]["started"]==602 and reads.timings["ws"]["completed"]==2
print("PASS: mixed transport lane fairness, per-lane FIFO, unchanged total concurrency and bounded aggregate timing")

# A late visible graph can become ready after the old 30-second cutoff,
# without increasing the 42-second hard capture deadline.
from unittest.mock import patch
class FakePage:
    now=0
    def wait_for_timeout(self,ms):self.now+=ms/1000
    def evaluate(self,*args):return {"pending":int(self.now<33),"maps":0}
fake=FakePage();fake.now=12;diag={}
with patch.object(mod.time,"monotonic",lambda:fake.now):
    result=mod._settle_visible_cards(fake,42,[],diagnostics=diag)
assert result["pending"]==0 and 33<=fake.now<36 and diag["exit"]=="visible_ready", (fake.now,diag)
fake.now=12;diag={}
fake.evaluate=lambda *args:{"pending":1,"maps":0}
with patch.object(mod.time,"monotonic",lambda:fake.now):
    result=mod._settle_visible_cards(fake,42,[],diagnostics=diag)
assert result["pending"]==1 and 35.99<=fake.now<=36.01 and diag["exit"]=="budget" and diag["probes"]<=18,(fake.now,diag)
print("PASS: late visible graph gets time within unchanged 42s deadline; persistent spinner remains partial")

# Exact finite requests can share in-flight results only within one socket.
co=mod.FiniteHistoryCoalescer()
request={"id":1,"type":"history/history_during_period","entity_ids":["sensor.a"],"start_time":"2027-01-01T00:00:00"}
assert not co.register(request)
for i in range(2,12):assert co.register({**request,"id":i})
assert not co.register({**request,"id":12,"entity_ids":["sensor.b"]})
assert not co.register({**request,"id":13,"type":"history/stream"})
assert co.finish(1)==list(range(2,12)) and co.finish(12)==[]
assert not co.register({**request,"id":21}) # never a completed-response cache
assert co.matched==10
wire=mod.WireIds()
assert wire.allocate(1)==1 and wire.allocate(4)==4
assert wire.allocate(2)==5 and wire.allocate(3)==6
assert wire.browser_to_upstream[2]==5 and wire.upstream_to_browser[6]==3
try:wire.allocate(2)
except ValueError:pass
else:raise AssertionError("Reused browser ID accepted")
print("PASS: exact finite coalescing, disjoint payloads/streams, no stale cache, strict HA upstream IDs and subscription remapping")

# Optional actual Chromium transport fixture is mandatory in the release CI.
# No production HA, network destinations, credentials or hardware are used.
import os,sys,asyncio,json
from aiohttp import web
from aiohttp.test_utils import TestServer
renderer_python=os.environ.get("FORGE_RENDERER_FIXTURE_PYTHON")
chrome=os.environ.get("FORGE_RENDERER_FIXTURE_CHROMIUM")
if os.environ.get("FORGE_REQUIRE_REAL_IPC")=="1":assert renderer_python and chrome
if renderer_python and chrome:
    APP_HTML=r"""<!doctype html><html><style>body{margin:0}home-assistant,hui-root{display:block;width:780px;height:480px}</style>
    <home-assistant></home-assistant><script>
    const host=document.querySelector('home-assistant');host.hass={};const shell=host.attachShadow({mode:'open'});
    shell.innerHTML='<hui-root style="display:block;width:780px;height:480px"><span id="status">Wird geladen...</span></hui-root>';
    const status=shell.querySelector('#status');const ws=new WebSocket(location.origin.replace('http','ws')+'/api/websocket');
    let next=1,done=new Set(),expected=new Map(),streams=new Set(),unsub=new Set();
    function send(obj){let id=next++;ws.send(JSON.stringify({id,...obj}));return id}
    function finish(id){done.add(id);if(done.size===77&&unsub.size===10)status.textContent='77 completed'}
    ws.onmessage=e=>{for(const r of [].concat(JSON.parse(e.data))){
      if(r.type==='auth_required'){ws.send(JSON.stringify({type:'auth',access_token:'synthetic-reader'}));continue}
      if(r.type==='auth_ok'){send({type:'auth/current_user'});continue}
      if(r.id===1){host.hass={user:r.result};for(let k=0;k<77;k++){
        const stream=k>=67;const name='sensor.fixture_'+(stream?k:k%9);
        if(window.MIXED&&k<30){
          const id='http'+k;
          fetch('/api/history/period/2027-01-01T00:00:00?filter_entity_id='+name,{headers:{Authorization:'Bearer synthetic-reader'}}).then(r=>r.json()).then(r=>{
            if(r.name!==name){status.textContent='wrong HTTP result';return}finish(id)
          });continue
        }
        const id=send({type:stream?'history/stream':'history/history_during_period',entity_ids:[name],start_time:'2027-01-01T00:00:00'});
        expected.set(id,name);if(stream)streams.add(id)
      }
      send({type:'get_config'});continue}
      if(expected.has(r.id)){
        if(r.success===false){status.textContent='unexpected failure '+r.id;continue}
        if(streams.has(r.id)){if(r.type==='event'&&!done.has(r.id)){
          if(!(expected.get(r.id) in r.event.states)){status.textContent='wrong stream';continue}
          finish(r.id);unsub.add(send({type:'unsubscribe_events',subscription:r.id}))
        }}else if(r.type==='result'){
          if(r.result.name!==expected.get(r.id)){status.textContent='wrong finite result';continue}
          finish(r.id)
        }
      }else if(unsub.has(r.id)&&r.success!==true){status.textContent='wrong unsubscribe'}
      if(done.size===77&&unsub.size===10)status.textContent='77 completed'
    }};
    </script></html>"""
    async def actual_browser(unique=False,mixed=False):
        seen=[];pending=[];active=0;peak=0;completed_unsub=0;streams=set()
        async def handler(request):
            nonlocal active,peak,completed_unsub
            if request.path.startswith("/api/history/period/"):
                assert request.headers.get("Authorization")=="Bearer synthetic-reader"
                active+=1;peak=max(peak,active)
                await asyncio.sleep(.025);active-=1
                return web.json_response({"name":request.query["filter_entity_id"]})
            if request.path!="/api/websocket":
                html=APP_HTML.replace("stream?k:k%9","k") if unique else APP_HTML
                if mixed:html=html.replace("const host=", "window.MIXED=true;const host=")
                return web.Response(text=html,content_type="text/html")
            ws=web.WebSocketResponse();await ws.prepare(request);await ws.send_json({"type":"auth_required"});last=0
            async def history(data):
                nonlocal active,peak
                active+=1;peak=max(peak,active)
                await asyncio.sleep(.025)
                if data["type"]=="history/stream":
                    streams.add(data["id"])
                    await ws.send_json({"id":data["id"],"type":"result","success":True,"result":None})
                    active-=1
                    await ws.send_json({"id":data["id"],"type":"event","event":{"states":{data["entity_ids"][0]:[]}}})
                else:
                    active-=1
                    await ws.send_json({"id":data["id"],"type":"result","success":True,"result":{"name":data["entity_ids"][0]}})
            async for msg in ws:
                data=json.loads(msg.data);kind=data["type"]
                if kind=="auth":
                    assert data["access_token"]=="synthetic-reader";await ws.send_json({"type":"auth_ok","ha_version":"2026.12.3"});continue
                ident=data["id"];assert ident>last,(ident,last);last=ident;seen.append(kind)
                if kind.startswith("history/"):
                    pending.append(asyncio.create_task(history(data)));continue
                if kind=="unsubscribe_events":
                    assert data["subscription"] in streams;streams.remove(data["subscription"]);completed_unsub+=1
                await ws.send_json({"id":ident,"type":"result","success":True,"result":{"is_admin":False,"id":"fixture"} if kind=="auth/current_user" else {}})
            await asyncio.gather(*pending,return_exceptions=True)
            return ws
        app=web.Application();app.router.add_route("*","/{path:.*}",handler)
        async with TestServer(app) as upstream:
            opts={"ha_origin":str(upstream.make_url("/")).rstrip("/"),"dashboard":"default","access_token":"synthetic-reader","chromium_path":chrome,"width":800,"height":500}
            code="import json,sys; from dashboard_renderer import browser_capture; opts=json.load(sys.stdin); meta={}; raw=browser_capture(**opts,capture_meta=meta); assert len(raw)>1000; print(json.dumps(meta))"
            env={**os.environ,"PYTHONPATH":str(Path(__file__).resolve().parents[2]/"host-extension")}
            p=await asyncio.create_subprocess_exec(renderer_python,"-c",code,env=env,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
            out,err=await asyncio.wait_for(p.communicate(json.dumps(opts).encode()),55)
            assert p.returncode==0,err.decode(errors="replace")[-2000:]
            meta=json.loads(out)
            assert meta["history_requests"]==77 and meta["history_failed"]==0 and meta["history_pending"]==0,meta
            assert meta["history_deduplicated"]==(0 if unique else 58) and meta["history_upstream_requests"]==(77 if unique else 19),meta
            assert 1<=peak<=3 and meta["history_peak_inflight"]<=3,(peak,meta)
            assert completed_unsub==10 and not streams and seen.count("get_config")==1,seen
            print(f"PASS: actual Chromium 77 {'mixed HTTP/WS' if mixed else 'WS'} requests, {meta['history_upstream_requests']} upstream, peak <=3, {meta['history_deduplicated']} duplicates, all stream IDs/unsubscribes correct")
    asyncio.run(actual_browser())
    asyncio.run(actual_browser(unique=True))
    asyncio.run(actual_browser(unique=True,mixed=True))

# Actual browser execution deadline and a graph-heavy DOM. A nested SVG may
# contain tens of thousands of drawing nodes, but must not hide a subsequent
# visible loading indicator or consume the entire capture budget.
if renderer_python and chrome:
    import subprocess
    code=r'''
import sys,time
from playwright.sync_api import sync_playwright
from dashboard_renderer import _bounded_dom_probe,_VISIBLE_READINESS,RenderError
with sync_playwright() as pw:
    b=pw.chromium.launch(executable_path=sys.argv[1],headless=True,chromium_sandbox=True,args=["--disable-dev-shm-usage","--disable-background-networking","--no-proxy-server"])
    try:
        p=b.new_page(viewport={"width":800,"height":500})
        p.set_content('<home-assistant style="display:block;width:800px;height:500px"></home-assistant>')
        p.evaluate("""()=>{const shell=document.querySelector('home-assistant').attachShadow({mode:'open'});shell.innerHTML='<hui-root style="display:block;margin-left:100px;width:700px;height:500px"></hui-root>';const root=shell.querySelector('hui-root').attachShadow({mode:'open'});root.innerHTML='<div class="header" style="height:40px">Other view tabs</div><div id="view" style="height:450px;overflow:auto"><ha-spinner style="display:block;width:20px;height:20px"></ha-spinner><svg width="600" height="250">'+('<path d="M0 0 L2 2"/>'.repeat(35000))+'</svg></div>';}""")
        c=p.context.new_cdp_session(p)
        opts={"scoped":True,"sidebar":False,"budget_ms":180}
        r=_bounded_dom_probe(c,_VISIBLE_READINESS,opts,2500)
        assert r['pending']==1 and r['clip']['x']>=100 and r['clip']['y']>=40,r
        p.evaluate("()=>document.querySelector('home-assistant').shadowRoot.querySelector('hui-root').shadowRoot.querySelector('ha-spinner').remove()")
        r=_bounded_dom_probe(c,_VISIBLE_READINESS,opts,2500)
        assert r['pending']==0,r
        r=_bounded_dom_probe(c,_VISIBLE_READINESS,{**opts,"geometry_only":True},2500)
        assert r['pending']==1 and r['clip']['width']<=700,r
        start=time.monotonic()
        try:_bounded_dom_probe(c,"()=>{while(true){}}",None,100)
        except RenderError as exc:assert 'budget' in str(exc),exc
        else:raise AssertionError('Runaway probe not terminated')
        assert time.monotonic()-start<3
        assert _bounded_dom_probe(c,"()=>42",None,1000)==42
        print('PASS: 35,000 SVG nodes, visible spinner, exact scoped clip and actual bounded Chromium evaluation')
    finally:b.close()
'''
    env={**os.environ,"PYTHONPATH":str(Path(__file__).resolve().parents[2]/"host-extension")}
    subprocess.run([renderer_python,"-c",code,chrome],env=env,check=True,timeout=40)
