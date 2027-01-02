"""Optional local-only real Home Assistant dashboard renderer.

Each capture uses an isolated browser context with a short-lived read-only
HA access token. No login password/refresh token, arbitrary URL or browser
interaction API. The browser only connects to the configured HA origin.
"""
from __future__ import annotations
import ipaddress
import json
import logging
import os
import re
import socket
import time
from urllib.parse import urlsplit,unquote
from threading import BoundedSemaphore, Event, Thread
from pathlib import Path
from contextlib import ExitStack, suppress
from collections import OrderedDict

VIEWPORTS={"desktop":(1920,1080),"tablet":(900,1200),"mobile":(390,844)}
PATH=re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
PRIVATE=tuple(ipaddress.ip_network(v) for v in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","127.0.0.0/8","fc00::/7","::1/128"))
SLOT=BoundedSemaphore(1)
CAPTURE_SECONDS=42
LAUNCH_TIMEOUT_MS=20000
STEP_TIMEOUT_MS=18000
CAPTURE_RESERVE_SECONDS=6
DOM_PROBE_TIMEOUT_MS=2500
STAGES=frozenset({"validation","browser_start","browser_context","page_load","authenticated_user","dashboard_visible","dashboard_selection","capture","cleanup","map_tiles"})
# The additional frontend websocket boundary is independent of HA's actual
# read-only account permissions. Only non-mutating reads/subscriptions needed
# by common views are forwarded; arbitrary service/registry/config calls are not.
READ_TYPES={"auth","auth/current_user","get_config","get_states","get_services","get_panels","subscribe_entities","subscribe_events","unsubscribe_events","ping","supported_features","lovelace/config","lovelace/info","labs/subscribe","persistent_notification/subscribe","lovelace/dashboards/list","lovelace/resources","lovelace/resources/list","frontend/get_themes","frontend/get_translations","frontend/get_user_data","frontend/get_system_data","frontend/subscribe_user_data","frontend/subscribe_system_data","recorder/info","brands/access_token","frontend/get_panels","config/entity_registry/list","config/entity_registry/list_for_display","config/device_registry/list","config/area_registry/list","config/floor_registry/list","config/label_registry/list","config/category_registry/list","config_entries/get","entity/source","entity_registry/list","camera/get_prefs","history/history_during_period","history/stream","recorder/statistics_during_period","energy/get_prefs","energy/info","weather/subscribe_forecast","media_player/browse_media","repairs/list_issues","system_health/info","person/list","zone/list","config/entity_registry/get","image/list","map_tiles/access_token","usage_prediction/common_control"}
class CaptureResources:
    """Best-effort cgroup-v2 measurement; never enforces a memory limit.

    The figures refer to the renderer cgroup, not a sum of process
    RSS (which would double-count shared pages). Sampled peak is a lower
    bound. No device identities, URLs, image data or tokens are logged.
    """
    def __init__(self,root=Path("/sys/fs/cgroup"),interval=.2):
        self.root=Path(root);self.interval=interval;self.stop=Event()
        self.start_time=time.monotonic();self.first=self.last=self.peak=None
        self.samples=0;self.thread=None
        self.cpu_first=self.cpu_last=None;self.cpu_peak=0
    def read(self):
        try:
            current=int((self.root/"memory.current").read_text())
            values={}
            for line in (self.root/"memory.stat").read_text().splitlines():
                key,value=line.split()
                if key in {"anon","file","inactive_file"}:values[key]=int(value)
            if current<0 or set(values)!={"anon","file","inactive_file"} or any(v<0 for v in values.values()):return None
            return {"current":current,"working_set":max(0,current-values["inactive_file"]),**values}
        except (OSError,ValueError):return None
    def sample(self):
        v=self.read()
        if v is None:return
        if self.first is None:self.first=v
        self.last=v
        if self.peak is None:self.peak=dict(v)
        else:
            for k,n in v.items():self.peak[k]=max(self.peak[k],n)
        self.samples+=1
        try:
            usage=next(int(line.split()[1]) for line in (self.root/"cpu.stat").read_text().splitlines() if line.startswith("usage_usec "))
            now=time.monotonic()
            if usage<0:return
            if self.cpu_first is None:self.cpu_first=(now,usage)
            if self.cpu_last is not None:
                seconds=now-self.cpu_last[0];delta=usage-self.cpu_last[1]
                if seconds>0 and delta>=0:self.cpu_peak=max(self.cpu_peak,round(delta/seconds/1000))
            self.cpu_last=(now,usage)
        except (OSError,ValueError,StopIteration,IndexError):pass
    def _run(self):
        while not self.stop.wait(self.interval):self.sample()
    def begin(self):
        self.sample()
        if self.first is not None:
            self.thread=Thread(target=self._run,name="forge-capture-resources",daemon=True)
            self.thread.start()
    def finish(self):
        self.stop.set()
        if self.thread:self.thread.join(timeout=1)
        if self.thread is not None and self.thread.is_alive():return
        self.sample()
        if self.first is None:return
        fields={k:{n:round(v[n]/1048576,1) for n in ("current","working_set","anon","file")} for k,v in (("start",self.first),("sampled_peak",self.peak),("end",self.last))}
        if self.cpu_first and self.cpu_last and self.cpu_last[0]>self.cpu_first[0] and self.cpu_last[1]>=self.cpu_first[1]:
            delta=self.cpu_last[1]-self.cpu_first[1]
            fields["cpu"]={"time_ms":round(delta/1000),"avg_millicores":round(delta/(self.cpu_last[0]-self.cpu_first[0])/1000),"sampled_peak_millicores":self.cpu_peak}
        logging.getLogger("uvicorn.error").info("Forge capture resources (cgroup scope, MiB): elapsed_ms=%d samples=%d %s",int((time.monotonic()-self.start_time)*1000),self.samples,json.dumps(fields,separators=(",",":")))
        return fields

class CaptureReadStats:
    """Bounded aggregate diagnostics only: never request URLs or payloads.

    Observe history/statistics completion independently from visible indicators.
    A rejected or unfinished request must not be reported as loaded data.
    """
    def __init__(self):
        self.pending=set();self.started=self.failed=self.overflow=0
        self.start_time=time.monotonic();self.timings={}
    def _mark(self,key,event):
        lane="ws" if isinstance(key,tuple) else "http"
        stats=self.timings.setdefault(lane,{"started":0,"completed":0})
        ms=round((time.monotonic()-self.start_time)*1000)
        stats[event]=min(9999,stats[event]+1)
        stats.setdefault("first_"+event+"_ms",ms)
        stats["last_"+event+"_ms"]=ms
    def begin(self,key):
        if key in self.pending:return
        self.started=min(9999,self.started+1);self._mark(key,"started")
        if len(self.pending)>=512:self.overflow=min(9999,self.overflow+1);return
        self.pending.add(key)
    def end(self,key,failed=False):
        if key not in self.pending:return
        self.pending.remove(key);self._mark(key,"completed")
        if failed:self.failed=min(9999,self.failed+1)
    def report(self):return {"history_requests":self.started,"history_failed":self.failed,"history_pending":min(9999,len(self.pending)+self.overflow)}

HISTORY_WS=frozenset({"history/history_during_period","history/stream","recorder/statistics_during_period"})

FINITE_HISTORY_WS=HISTORY_WS-{"history/stream"}


class CaptureHistoryGate:
    """Capture-local fair scheduler, shared by HTTP and all WebSockets.

    No response is fabricated. A queued request remains pending; when the
    final photograph begins, stop dispatching additional backend work.
    A burst from one transport cannot starve the other: preserve FIFO within
    each lane and alternate when both have queued work. The global limit
    remains unchanged, even if a single lane has hundreds of pending reads.
    """
    def __init__(self, maximum=3, queue_limit=256):
        self.maximum=maximum;self.queue_limit=queue_limit
        self.active=set();self.waiting=OrderedDict();self.stopped=False
        self.pumping=False;self.peak=0;self.dispatched=0;self.last_lane=None;self.lane_dispatches={}
    def submit(self,key,dispatch,reject,*,lane="ws"):
        if key in self.active or key in self.waiting:raise ValueError("Duplicate history request")
        if self.stopped or len(self.waiting)>=self.queue_limit:
            reject();return False
        self.waiting[key]=(dispatch,reject,lane)
        self.pump()
        return True
    def pump(self):
        if self.pumping:return
        self.pumping=True
        try:
            while not self.stopped and self.waiting and len(self.active)<self.maximum:
                key=next(iter(self.waiting))
                if self.waiting[key][2]==self.last_lane:
                    key=next((k for k,v in self.waiting.items() if v[2]!=self.last_lane),key)
                dispatch,reject,lane=self.waiting.pop(key)
                self.last_lane=lane
                self.lane_dispatches[lane]=self.lane_dispatches.get(lane,0)+1
                self.active.add(key);self.dispatched+=1;self.peak=max(self.peak,len(self.active))
                try:dispatch()
                except Exception:
                    self.active.discard(key)
                    with suppress(Exception):reject()
        finally:self.pumping=False
    def done(self,key):
        self.active.discard(key);self.waiting.pop(key,None)
        self.pump()
    def cancel_waiting(self,key):
        if key not in self.waiting:return False
        self.waiting.pop(key);return True
    def stop(self):self.stopped=True
    def close(self):
        # The image/diagnostics have already been captured. Resolve deferred
        # Playwright route callbacks before closing the context instead of
        # leaving cancelled asynchronous callback exceptions behind.
        self.stop()
        while self.waiting:
            _,(_,reject,_)=self.waiting.popitem(last=False)
            with suppress(Exception):reject()
    def report(self):
        return {"history_upstream_requests":min(9999,self.dispatched),"history_peak_inflight":self.peak,"history_queued":len(self.waiting)}


class WireIds:
    """HA requires strictly increasing IDs on the upstream socket.

    A deferred history read can overtake a later non-history command. Preserve
    the browser protocol by remapping only when dispatch order demands it and
    translate replies and unsubscribe references back to their original IDs.
    """
    def __init__(self):
        self.last=0;self.browser_to_upstream={};self.upstream_to_browser={}
    def allocate(self,ident):
        if type(ident) is not int or ident<1 or ident in self.browser_to_upstream or len(self.browser_to_upstream)>=1024:
            raise ValueError("Invalid history wire ID")
        wire=max(ident,self.last+1);self.last=wire
        self.browser_to_upstream[ident]=wire;self.upstream_to_browser[wire]=ident
        return wire


class FiniteHistoryCoalescer:
    """Deduplicate only identical in-flight, finite commands on one socket.

    Live streams are never combined or substituted. No cache survives a
    response or a capture, and no data crosses a socket/profile boundary.
    """
    def __init__(self):
        self.by_signature={};self.signature_by_leader={};self.followers={}
        self.matched=0
    def register(self,data):
        kind=data.get("type");ident=data.get("id")
        if kind not in FINITE_HISTORY_WS:return False
        signature=json.dumps({k:v for k,v in data.items() if k!="id"},sort_keys=True,separators=(",",":"),ensure_ascii=True)
        if len(signature)>16384:return False
        if signature in self.by_signature:
            leader=self.by_signature[signature]
            self.followers[leader].append(ident);self.matched+=1
            return True
        self.by_signature[signature]=ident;self.signature_by_leader[ident]=signature;self.followers[ident]=[]
        return False
    def finish(self,ident):
        signature=self.signature_by_leader.pop(ident,None)
        if signature is None:return []
        self.by_signature.pop(signature,None)
        return self.followers.pop(ident,[])

class RenderError(RuntimeError):
    def __init__(self,message,stage="validation"):
        super().__init__(message)
        self.stage=stage if stage in STAGES else "validation"

def sandbox_self_test(chromium_path=None):
    """Prove sandbox starts; never retry with sandbox switched off."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=chromium_path or os.environ.get("FORGE_CHROMIUM_PATH","/usr/bin/chromium"),headless=True,chromium_sandbox=True,args=["--disable-dev-shm-usage","--disable-background-networking","--no-proxy-server"],timeout=20000)
            try:
                page=browser.new_page();page.goto("chrome://sandbox")
                status=page.locator("body").inner_text()
                return all(re.search(label+r"\s+Yes",status) for label in ("PID namespaces","Network namespaces","Seccomp-BPF sandbox")) and "You are adequately sandboxed." in status
            finally:browser.close()
    except Exception:return False

def validated_origin(value):
    p=urlsplit(value)
    if p.scheme not in ("http","https") or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ("","/"):raise RenderError("Invalid configured HA origin")
    port=p.port or (443 if p.scheme=="https" else 80)
    try:addresses=[ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(p.hostname,port,type=socket.SOCK_STREAM)]
    except (OSError,ValueError):raise RenderError("Configured HA is not reachable") from None
    if not addresses or any(not any((a.ipv4_mapped if isinstance(a,ipaddress.IPv6Address) and a.ipv4_mapped else a) in n for n in PRIVATE) for a in addresses):raise RenderError("HA must be on a private address")
    if p.scheme=="http":
        try:ipaddress.ip_address(p.hostname)
        except ValueError:raise RenderError("Use a private literal IP for plain HTTP; use verified HTTPS for DNS names") from None
    # Chromium normalizes default HTTP/HTTPS ports out of location.origin and
    # websocket URLs. Use exactly the same canonical spelling for auth injection
    # and routing. A literal :80/:443 must not silently block our own token.
    host=p.hostname
    try:host=str(ipaddress.ip_address(host))
    except ValueError:host=host.encode("idna").decode("ascii").lower()
    if ":" in host:host="["+host+"]"
    default=443 if p.scheme=="https" else 80
    return f"{p.scheme}://{host}"+(f":{port}" if port!=default else "")

def same_origin(url,origin):
    try:
        u=urlsplit(url);o=urlsplit(origin)
        return u.scheme==o.scheme and u.hostname==o.hostname and (u.port or (443 if u.scheme=="https" else 80))==(o.port or (443 if o.scheme=="https" else 80)) and not u.username and not u.password
    except (TypeError,ValueError):return False

def _allowed_http_read(url,origin,dashboard):
    if not same_origin(url,origin):return False
    p=urlsplit(url);path=unquote(p.path)
    if "\\" in path or "%" in path or ".." in path.split("/") or any(ord(c)<32 for c in path):return False
    # Only frontend resources, exact dashboard routes and known image/map reads.
    # A same-origin GET to a webhook/ingress endpoint can have side effects.
    routes={"/lovelace","/home"} if dashboard=="default" else {"/"+dashboard}
    if any(path==r or path.startswith(r+"/") for r in routes):return True
    if path in {"/","/manifest.json","/favicon.ico","/api/config","/api/states"}:return True
    return path.startswith(("/frontend_latest/","/frontend_es5/","/static/","/local/","/hacsfiles/","/api/brands/","/api/map_tiles/","/api/camera_proxy/","/api/image_proxy/","/api/image/serve/","/api/media_player_proxy/","/api/states/","/api/history/period/","/api/logbook/"))

def _safe_greeting(template):
    if not isinstance(template,str) or len(template)>300:return False
    return re.fullmatch(r"[^{}]*\{\{\s*user\s*\}\}[^{}]*",template,re.S) is not None

def _session_script(origin,access_token,language="en"):
    token_data={"hassUrl":origin,"clientId":origin+"/","access_token":access_token,"refresh_token":"","expires_in":90,"expires":int(time.time()*1000)+90_000,"token_type":"Bearer"}
    return "if (location.origin === "+json.dumps(origin)+") {localStorage.setItem('hassTokens',"+json.dumps(json.dumps(token_data))+");localStorage.setItem('selectedLanguage',"+json.dumps(json.dumps(language))+");}"

def _validate_profile(profile,dashboard):
    if profile is None:return None
    if not isinstance(profile,dict) or set(profile)!={"user","dashboard","aliases","dashboard_config","panels","frontend_data"} or profile["dashboard"]!=dashboard:raise RenderError("Invalid approved profile")
    u=profile["user"]
    if not isinstance(u,dict) or set(u)!={"id","name","is_admin"} or not re.fullmatch(r"[a-f0-9]{32}",str(u["id"])) or not isinstance(u["name"],str) or not 1<=len(u["name"])<=80 or type(u["is_admin"]) is not bool:raise RenderError("Invalid approved profile identity")
    if not isinstance(profile["aliases"],list) or dashboard not in profile["aliases"] or any(not isinstance(a,str) or not PATH.fullmatch(a) for a in profile["aliases"]):raise RenderError("Invalid approved dashboard aliases")
    if profile["dashboard_config"] is not None and not isinstance(profile["dashboard_config"],dict):raise RenderError("Invalid approved dashboard configuration")
    if not isinstance(profile["panels"],dict) or not isinstance(profile["frontend_data"],dict) or set(profile["frontend_data"])-{"language","theme","sidebar"}:raise RenderError("Invalid approved profile display data")
    return profile

# This probe is read-only and counts only visible loading indicators and maps.
# It returns counts, never titles, user data or DOM text.
_VISIBLE_READINESS = """(options=null) => {
 const start=performance.now(),budget=options?.budget_ms??180;
 const expired=()=>performance.now()-start>budget;
 const home=document.querySelector('home-assistant')?.shadowRoot;
 const find=[home],roots=[];let n=0;
 while(find.length&&n++<24000){if(n%64===0&&expired())break;const e=find.pop();if(!e||e.namespaceURI==='http://www.w3.org/2000/svg')continue;if(e.localName==='hui-root'){const r=e.getBoundingClientRect();if(r.width>100&&r.height>100&&getComputedStyle(e).visibility!=='hidden')roots.push(e);continue}if(e.shadowRoot)find.push(e.shadowRoot);for(const node of e.children||[])find.push(node)}
 const root=roots.length===1&&!find.length?roots[0]:null;
 const stack=[root],seen=new Set();let pending=0,maps=0,steps=0;
 const styles=new WeakMap(),rects=new WeakMap();
 const style=e=>{if(!styles.has(e))styles.set(e,getComputedStyle(e));return styles.get(e)};
 const rect=e=>{if(!rects.has(e))rects.set(e,e.getBoundingClientRect());return rects.get(e)};
 const visibleRect=e=>{let r=rect(e),l=Math.max(0,r.left),t=Math.max(0,r.top),right=Math.min(innerWidth,r.right),bottom=Math.min(innerHeight,r.bottom);if(right<=l||bottom<=t)return null;if(e.checkVisibility&&!e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true,contentVisibilityAuto:true}))return null;
 for(let a=e;a; a=a.parentElement||a.getRootNode()?.host){const s=style(a);if(a.hidden||s.visibility==='hidden'||s.display==='none'||Number(s.opacity)===0)return null;if(a!==e&&/(hidden|clip|scroll|auto)/.test(s.overflowX+' '+s.overflowY)){const b=rect(a);if(/(hidden|clip|scroll|auto)/.test(s.overflowX)){l=Math.max(l,b.left);right=Math.min(right,b.right)}if(/(hidden|clip|scroll|auto)/.test(s.overflowY)){t=Math.max(t,b.top);bottom=Math.min(bottom,b.bottom)}if(right<=l||bottom<=t)return null}}return {left:l,top:t,right,bottom}};
 const visible=e=>!!visibleRect(e);
 const status={pending:0,maps:0};
 if(options){
   status.clip=null;
   // Read geometry in the same bounded DOM pass. Avoid a second deep
   // Playwright locator query after a complex page has been rendered.
   const target=options.scoped&&!options.sidebar?root?.shadowRoot?.querySelector('#view'):root;
   if(target&&visible(target)){
     const r=options.sidebar?{left:0,top:0,right:innerWidth,bottom:innerHeight}:visibleRect(target);
     const header=options.scoped&&!options.sidebar?root.shadowRoot?.querySelector('.header'):null;
     const h=header&&visible(header)?header.getBoundingClientRect().bottom:0;
     const x=Math.ceil(Math.max(0,r.left)),y=Math.ceil(Math.max(0,r.top,h));
     const right=Math.floor(Math.min(innerWidth,r.right)),bottom=Math.floor(Math.min(innerHeight,r.bottom));
     if(right-x>=100&&bottom-y>=100)status.clip={x,y,width:right-x,height:bottom-y};
   }
 }
 if(options?.geometry_only){status.pending=1;return status}
 // Count the visible map card before its asynchronous map engine is mounted.
 // A map's own hidden engine container is not a reason to ignore its loading.
 while(stack.length&&steps++<24000){
   if(steps%64===0&&expired())break;
   const el=stack.pop();if(!el||seen.has(el))continue;seen.add(el);
   if(el.shadowRoot)stack.push(el.shadowRoot);
   // SVG graph paths/text can number tens of thousands; known loading
   // markers on a graphic are found without enumerating its drawing nodes.
   if(el.namespaceURI==='http://www.w3.org/2000/svg'){if(el.localName==='svg'){for(const busy of el.querySelectorAll('[aria-busy="true"],.apexcharts-loading'))stack.push(busy)}}else for(const child of el.children||[])stack.push(child);
   if(typeof el.matches!=='function')continue;
   if(el.matches('hui-map-card,ha-map,.leaflet-container,.maplibregl-map')&&visible(el)){
     maps++;
     if(el.localName==='hui-map-card'){const map=el.shadowRoot?.querySelector('ha-map');if(!map||!visible(map))pending++;}
     if(el.localName==='ha-map'){
       const engine=el.shadowRoot?.querySelector('#map,.leaflet-container,.maplibregl-map');
       if(!engine||!visible(engine))pending++;
     }
   }
   const indicator=el.matches('ha-circular-progress,ha-spinner,paper-spinner,paper-spinner-lite,mwc-circular-progress,.lds-ring,.apexcharts-loading,[aria-busy="true"]')&&!el.hidden;
   const text=el.childElementCount===0&&!el.shadowRoot&&/^(?:wird geladen|loading)[. …]*$/i.test((el.textContent||'').trim());
   if((indicator||text)&&visible(el))pending++;
 }
 status.pending=Math.min(999,pending+(stack.length||!root?1:0));status.maps=Math.min(999,maps);
 return status;
}"""


def _bounded_dom_probe(cdp,script,options,timeout_ms):
    """The browser, not a Python polling loop, bounds execution of our probe.

    Playwright page.evaluate has no execution timeout. CDP Runtime.evaluate
    terminates the requested evaluation when it exceeds this budget. Only
    fixed internal expressions and JSON arguments are sent here.
    """
    try:
        result=cdp.send("Runtime.evaluate",{"expression":"("+script+")("+json.dumps(options,separators=(",",":"))+")","returnByValue":True,"timeout":max(1,int(timeout_ms))})
    except Exception as exc:
        if "Execution was terminated" in str(exc):raise RenderError("Dashboard DOM probe exceeded its budget","capture") from None
        raise
    if result.get("exceptionDetails") or "value" not in result.get("result",{}):raise RenderError("Dashboard viewport unavailable","capture")
    return result["result"]["value"]


def _settle_visible_cards(page,deadline,map_success,pending_templates=(),*,max_seconds=25,geometry=None,cdp=None,diagnostics=None):
    until=min(deadline-CAPTURE_RESERVE_SECONDS,time.monotonic()+max_seconds)
    def probe():
        if cdp is None:return page.evaluate(_VISIBLE_READINESS,geometry) if geometry is not None else page.evaluate(_VISIBLE_READINESS)
        left=until-time.monotonic()
        if left<=0:raise RenderError("Dashboard DOM probe exceeded its budget","capture")
        options={**(geometry or {}),"budget_ms":180,"geometry_only":False}
        return _bounded_dom_probe(cdp,_VISIBLE_READINESS,options,min(DOM_PROBE_TIMEOUT_MS,left*1000))
    probe_count=probe_ms=0
    def sampled_probe():
        nonlocal probe_count,probe_ms
        before=time.monotonic()
        try:return probe()
        finally:
            probe_count+=1;probe_ms+=round((time.monotonic()-before)*1000)
    status={"pending":1,"maps":0,"clip":None}
    reason="budget"
    interval=600
    while time.monotonic()<until:
        before=time.monotonic()
        try:
            sample=sampled_probe()
        except RenderError as exc:
            if "probe exceeded its budget" not in str(exc):raise
            # A timeout is not evidence that a card is ready. Preserve the
            # last observed geometry; final capture still revalidates it.
            status={**status,"pending":max(1,status["pending"])}
            interval=2000
        else:
            maps_ready=not sample["maps"] or any(re.search(r"/(?:vector|raster)/",path) for path in map_success)
            if not sample["pending"] and maps_ready and not pending_templates and (geometry is None or sample.get("clip")):
                status=sample;reason="visible_ready";break
            # Avoid repeatedly traversing an unchanged, graph-heavy DOM.
            # Reset when the visible loading count improves, back off when
            # no progress occurs or renderer evaluation is expensive.
            slow=time.monotonic()-before>.3
            if slow:interval=2000
            elif sample["pending"]==status["pending"]:interval=min(1800,interval+300)
            else:interval=600
            status=sample
        left=until-time.monotonic()
        if left<=0:break
        page.wait_for_timeout(min(interval,max(1,int(left*1000))))

    if diagnostics is not None:diagnostics.update(probes=probe_count,probe_wall_ms=probe_ms,exit=reason,pending=status["pending"])
    return status


def _freeze_state_updates(message, subscription_ids):
    """Stop only ongoing state/event deltas during the final photograph.
    Preserve command replies, template results, authentication and other reads.
    This affects the temporary browser only, never the running HA instance.
    """
    if not subscription_ids:return message
    if isinstance(message,list):
        return [item for item in message if not (isinstance(item,dict) and item.get("type")=="event" and type(item.get("id")) is int and item["id"] in subscription_ids)]
    if isinstance(message,dict) and message.get("type")=="event" and type(message.get("id")) is int and message["id"] in subscription_ids:return None
    return message


def _approved_template_set(templates):
    if not isinstance(templates,(tuple,list)) or len(templates)>128:
        raise RenderError("Invalid approved template list")
    result=set()
    used=2
    for template in templates:
        if not isinstance(template,str) or len(template.encode())>16*1024:
            raise RenderError("Invalid approved template size")
        used+=len(json.dumps(template,ensure_ascii=True).encode())+(2 if result else 0)
        if used>192*1024:raise RenderError("Approved templates exceed bounded size")
        result.add(template)
    return result


def browser_capture(ha_origin,dashboard,access_token,view=None,viewport="desktop",*,chromium_path=None,language="en",display_name="HA MCP Forge",approved_templates=(),width=None,height=None,quality="standard",scroll_y=0,include_sidebar=False,capture_meta=None,profile=None):
    origin=validated_origin(ha_origin)
    approved_templates=_approved_template_set(approved_templates)
    profile=_validate_profile(profile,dashboard)
    if include_sidebar and profile is None:raise RenderError("Sidebar requires an approved profile")
    if not isinstance(display_name,str) or not 1<=len(display_name)<=80 or any(ord(c)<32 or ord(c)==127 for c in display_name):raise RenderError("Invalid display name")
    if not isinstance(language,str) or not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}",language):raise RenderError("Invalid rendering language")
    if not isinstance(viewport,str) or viewport not in VIEWPORTS:raise RenderError("Invalid viewport")
    viewport_width,viewport_height=VIEWPORTS[viewport]
    if width is not None or height is not None:
        if type(width) is not int or type(height) is not int or not 320<=width<=2560 or not 320<=height<=1440:raise RenderError("Invalid viewport dimensions")
        viewport_width,viewport_height=width,height
    if quality not in {"compact","standard","detail"} or type(scroll_y) is not int or not 0<=scroll_y<=12000 or type(include_sidebar) is not bool:raise RenderError("Invalid image options")
    if not isinstance(dashboard,str) or not PATH.fullmatch(dashboard) or view is not None and (not isinstance(view,str) or not PATH.fullmatch(view)) or not isinstance(access_token,str) or not 1<=len(access_token)<=2048 or any(ord(x)<33 for x in access_token):raise RenderError("Invalid render selection")
    if not SLOT.acquire(blocking=False):raise RenderError("Renderer busy")
    browser=context=None;capture_snapshot=None;capture_timing_snapshot=None
    stage="browser_start"
    gate=CaptureHistoryGate();coalescers=[];http_coalesced=0
    blocked=set(); map_errors={}; map_success=set(); template_calls=0; templates_denied=0; pending_templates=set(); actual_reader_confirmed=False;freeze_state_updates=False;capture_step="prepare";history_stats=CaptureReadStats()
    started=time.monotonic(); deadline=started+CAPTURE_SECONDS
    marks={};readiness_diagnostics={}
    def mark(name):marks[name]=round((time.monotonic()-started)*1000)
    def remaining(cap=STEP_TIMEOUT_MS):
        left=int((deadline-time.monotonic())*1000)
        if left<=0:raise RenderError("Dashboard rendering deadline exceeded",stage)
        return min(left,cap)
    resources=CaptureResources()
    try:
        # Resource diagnostics must not interfere with image availability.
        with suppress(Exception):resources.begin()
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw, ExitStack() as cleanup:
            def close_safely(resource):
                with suppress(Exception):resource.close()
            args=["--disable-dev-shm-usage","--disable-background-networking","--disable-breakpad","--disable-crash-reporter","--no-first-run","--no-proxy-server","--disable-dns-prefetch","--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
            host=urlsplit(origin).hostname
            if re.fullmatch(r"[A-Za-z0-9.-]+",host or ""):args.append("--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE "+host)
            browser=pw.chromium.launch(executable_path=chromium_path or os.environ.get("FORGE_CHROMIUM_PATH","/usr/bin/chromium"),headless=True,chromium_sandbox=True,args=args,timeout=remaining(LAUNCH_TIMEOUT_MS))
            cleanup.callback(close_safely,browser)
            stage="browser_context"
            context=browser.new_context(viewport={"width":viewport_width,"height":viewport_height},device_scale_factor=1,accept_downloads=False,service_workers="block",strict_selectors=True,locale=language,reduced_motion="reduce")
            cleanup.callback(close_safely,context);cleanup.callback(gate.close)
            def history_http(req):
                return same_origin(req.url,origin) and urlsplit(req.url).path.startswith("/api/history/period/")
            def http_route(route):
                req=route.request
                if req.method not in ("GET","HEAD") or not _allowed_http_read(req.url,origin,dashboard):route.abort();return
                if history_http(req):
                    history_stats.begin(req)
                    def reject():
                        history_stats.end(req,True)
                        with suppress(Exception):route.abort("aborted")
                    if gate.stopped:
                        # Keep the new request pending until browser teardown;
                        # an error callback now could trigger card redraws.
                        return
                    gate.submit(req,route.continue_,reject,lane="http")
                else:route.continue_()
            context.route("**/*",http_route)
            ws_origin=origin.replace("https://","wss://",1) if origin.startswith("https://") else origin.replace("http://","ws://",1)
            def websocket(route):
                if route.url!=ws_origin+"/api/websocket" or len(coalescers)>=8:route.close();return
                server=route.connect_to_server()
                user_queries=set();profile_queries={};state_subscriptions=set();seeded_state_subscriptions=set();history_queries={}
                history_streams=set();coalescer=FiniteHistoryCoalescer();coalescers.append(coalescer)
                wire_ids=WireIds();last_browser_id=0
                def result(ident,value=None):route.send(json.dumps({"id":ident,"type":"result","success":True,"result":value}))
                def send_command(data,message=None):
                    ident=data.get("id")
                    if type(ident) is not int:
                        if data.get("type")!="auth":route.close();return
                        server.send(message if message is not None else json.dumps(data));return
                    wire=wire_ids.allocate(ident)
                    changed=wire!=ident
                    payload=data
                    if changed:payload={**data,"id":wire}
                    if data.get("type")=="unsubscribe_events" and type(data.get("subscription")) is int:
                        subscription=wire_ids.browser_to_upstream.get(data["subscription"])
                        if subscription is None:
                            route.send(json.dumps({"id":ident,"type":"result","success":False,"error":{"code":"not_found","message":"Subscription not found"}}));return
                        if subscription!=data["subscription"]:
                            payload={**payload,"subscription":subscription};changed=True
                    server.send(json.dumps(payload) if changed or message is None else message)
                def reject_history(ident):
                    history_queries.pop(ident,None);history_streams.discard(ident)
                    for target in [ident,*coalescer.finish(ident)]:
                        history_stats.end((id(route),target),True)
                        route.send(json.dumps({"id":target,"type":"result","success":False,"error":{"code":"renderer_busy","message":"Dashboard history request could not be dispatched"}}))
                def done_history(ident,failed):
                    history_stats.end((id(route),ident),failed);history_queries.pop(ident,None)
                    gate.done((id(route),ident))
                def incoming(message):
                    nonlocal actual_reader_confirmed,templates_denied
                    try:data=json.loads(message) if isinstance(message,str) else None
                    except (ValueError,TypeError):data=None
                    changed=False
                    for item in (data if isinstance(data,list) else [data]):
                        if isinstance(item,dict) and type(item.get("id")) is int:
                            original=wire_ids.upstream_to_browser.get(item["id"])
                            if original is None:
                                route.close();return
                            if original!=item["id"]:
                                item["id"]=original;changed=True
                    if freeze_state_updates:
                        filtered=_freeze_state_updates(data,seeded_state_subscriptions)
                        if filtered is None and data is not None or isinstance(filtered,list) and not filtered and data: return
                        if filtered!=data:data=filtered;changed=True
                    entries=data if isinstance(data,list) else [data]
                    output=[]
                    for item in entries:
                        if isinstance(item,dict) and type(item.get("id")) is int:
                            ident=item["id"]
                            # When the final image is being taken, leave not-yet-
                            # delivered history marked pending and suppress
                            # subsequent stream deltas in this temporary browser.
                            if freeze_state_updates and (ident in history_queries or ident in history_streams):
                                changed=True;continue
                            if ident in history_queries:
                                kind=history_queries[ident];failed=item.get("type")=="result" and item.get("success") is False
                                if failed or kind!="history/stream" and item.get("type")=="result" or kind=="history/stream" and item.get("type")=="event":
                                    followers=coalescer.finish(ident)
                                    done_history(ident,failed)
                                    if failed:history_streams.discard(ident)
                                    output.append(item)
                                    for follower in followers:
                                        history_stats.end((id(route),follower),failed)
                                        output.append({**item,"id":follower})
                                    if followers:changed=True
                                    continue
                        output.append(item)
                        # Keep the initial state event of every subscription,
                        # including one created by a lazy-loaded card after
                        # the freeze began. Drop subsequent deltas only.
                        if isinstance(item,dict) and item.get("type")=="event" and type(item.get("id")) is int and item["id"] in state_subscriptions:
                            seeded_state_subscriptions.add(item["id"])
                        if isinstance(item,dict) and type(item.get("id")) is int and (id(route),item["id"]) in pending_templates:
                            if item.get("type")=="event":pending_templates.discard((id(route),item["id"]))
                            elif item.get("type")=="result" and item.get("success") is False:
                                pending_templates.discard((id(route),item["id"]));templates_denied+=1
                        if isinstance(item,dict) and type(item.get("id")) is int and item["id"] in user_queries:
                            user_queries.discard(item["id"])
                            u=item.get("result")
                            if not item.get("success") or not isinstance(u,dict) or u.get("is_admin") is not False:route.close();return
                            actual_reader_confirmed=True
                            if profile:item["result"]={**u,**profile["user"],"is_owner":False};changed=True
                        if profile and isinstance(item,dict) and type(item.get("id")) is int and item["id"] in profile_queries:
                            kind,key=profile_queries[item["id"]]
                            if kind=="get_panels" and item.get("type")=="result" and item.get("success") is True:
                                item["result"]=profile["panels"] if include_sidebar else {**(item.get("result") if isinstance(item.get("result"),dict) else {}),**profile["panels"]};profile_queries.pop(item["id"],None);changed=True
                            elif kind in {"frontend/get_user_data","frontend/subscribe_user_data"}:
                                store=profile["frontend_data"];value={"value":store.get(key) if key else store}
                                if kind=="frontend/get_user_data" and item.get("type")=="result" and item.get("success") is True:
                                    item["result"]=value;profile_queries.pop(item["id"],None);changed=True
                                elif kind=="frontend/subscribe_user_data" and item.get("type")=="event":item["event"]=value;changed=True
                    if not output and changed:return
                    if changed:
                        if isinstance(data,list):route.send(json.dumps(output))
                        elif len(output)==1:route.send(json.dumps(output[0]))
                        else:
                            for item in output:route.send(json.dumps(item))
                    else:route.send(message)
                server.on_message(incoming)
                def outgoing(message):
                    nonlocal template_calls,templates_denied,last_browser_id
                    try:data=json.loads(message) if isinstance(message,str) else None
                    except (ValueError,TypeError):data=None
                    kind=data.get("type") if isinstance(data,dict) else None
                    if isinstance(data,dict) and type(data.get("id")) is int:
                        if data["id"]<=last_browser_id:route.close();return
                        last_browser_id=data["id"]
                    if kind=="auth/current_user" and type(data.get("id")) is int:
                        user_queries.add(data["id"]);send_command(data,message)
                    elif profile and isinstance(data,dict) and type(data.get("id")) is int and kind in {"get_panels","frontend/get_user_data","frontend/subscribe_user_data","lovelace/config","lovelace/dashboards/list"}:
                        ident=data["id"]
                        if kind in {"get_panels","frontend/get_user_data","frontend/subscribe_user_data"}:
                            profile_queries[ident]=(kind,data.get("key"));send_command(data,message)
                        elif kind=="lovelace/dashboards/list":result(ident,[{"url_path":profile["dashboard"],"title":next((p.get("title") for k,p in profile["panels"].items() if k in profile["aliases"]),"Dashboard"),"require_admin":False,"show_in_sidebar":True,"mode":"storage"}])
                        else:
                            wanted=data.get("url_path") or "default"
                            if wanted not in profile["aliases"]:route.send(json.dumps({"id":ident,"type":"result","success":False,"error":{"code":"unauthorized","message":"Dashboard not approved"}}))
                            elif profile["dashboard_config"] is not None:result(ident,profile["dashboard_config"])
                            else:send_command(data,message)
                    elif isinstance(kind,str) and kind in READ_TYPES:
                        if kind in HISTORY_WS:
                            ident=data.get("id")
                            if type(ident) is not int or (id(route),ident) in history_stats.pending:
                                route.close();return
                            key=(id(route),ident);history_stats.begin(key)
                            if gate.stopped:return
                            # Bound even the follower/request tables during a
                            # hostile or unusually large custom-card workload.
                            if len(history_stats.pending)>512 or history_stats.overflow or kind=="history/stream" and len(history_streams)>=128:
                                reject_history(ident);return
                            if coalescer.register(data):return
                            history_queries[ident]=kind
                            if kind=="history/stream":history_streams.add(ident)
                            gate.submit(key,lambda:send_command(data,message),lambda:reject_history(ident))
                            return
                        if kind=="unsubscribe_events" and type(data.get("subscription")) is int:
                            ident=data["subscription"]
                            if gate.cancel_waiting((id(route),ident)):
                                reject_history(ident)
                                if type(data.get("id")) is int:result(data["id"])
                                return
                            history_streams.discard(ident)
                        if kind in {"subscribe_entities","subscribe_events"} and type(data.get("id")) is int:state_subscriptions.add(data["id"])
                        if kind=="auth" and data.get("access_token")!=access_token:route.close();return
                        send_command(data,message)
                    elif kind=="render_template" and type(data.get("id")) is int:
                        template=data.get("template")
                        # Only the generated greeting or an exact template from the
                        # approved dashboard/view can execute. No unrestricted template API.
                        if template_calls<128 and len(message.encode())<=65536 and isinstance(template,str) and (template in approved_templates or _safe_greeting(template)):
                            template_calls+=1;data["timeout"]=2;pending_templates.add((id(route),data["id"]))
                            if _safe_greeting(template):data["variables"]={"user":display_name}
                            send_command(data);return
                        if isinstance(template,str) and any(mark in template for mark in ("{{","{%","{#")):templates_denied+=1;blocked.add("render_template")
                        route.send(json.dumps({"id":data["id"],"type":"result","success":False,"error":{"code":"unauthorized","message":"Template not in approved dashboard"}}))
                    elif isinstance(data,dict) and type(data.get("id")) is int:
                        if isinstance(kind,str) and re.fullmatch(r"[a-z0-9_/-]{1,80}",kind) and len(blocked)<48:blocked.add(kind)
                        route.send(json.dumps({"id":data["id"],"type":"result","success":False,"error":{"code":"unauthorized","message":"Read-only dashboard renderer"}}))
                    else:route.close()
                route.on_message(outgoing)
            context.route_web_socket("**/*",websocket)
            context.add_init_script(_session_script(origin,access_token,language))
            page=context.new_page();page.set_default_timeout(STEP_TIMEOUT_MS)
            cdp=context.new_cdp_session(page)
            def request_seen(req):
                if history_http(req):history_stats.begin(req)
            def request_finished(req):
                if history_http(req):history_stats.end(req);gate.done(req)
            def request_failed(req):
                if history_http(req):history_stats.end(req,True);gate.done(req)
            context.on("request",request_seen);context.on("requestfinished",request_finished);context.on("requestfailed",request_failed)
            def response_seen(response):
                nonlocal http_coalesced
                path=urlsplit(response.url).path
                if history_http(response.request):
                    if response.headers.get("x-forge-history-coalesced")=="1":http_coalesced+=1
                    if response.status>=400:history_stats.end(response.request,True)
                if same_origin(response.url,origin) and path.startswith("/api/map_tiles/"):
                    if response.status>=400:map_errors[path]=response.status
                    elif response.status<300 or response.status==304:map_errors.pop(path,None);map_success.add(path)
            context.on("response",response_seen)
            path="/lovelace" if dashboard=="default" else "/"+dashboard
            if view:path+="/"+view
            stage="page_load";mark("browser_ready")
            page.goto(origin+path,wait_until="domcontentloaded",timeout=remaining())
            # Never return a login/error/admin page as the requested dashboard.
            stage="authenticated_user";mark("domcontentloaded")
            page.wait_for_function("(expected) => {const u=document.querySelector('home-assistant')?.hass?.user;return u && u.is_admin===expected.admin && (!expected.id || u.id===expected.id);}",arg={"admin":profile["user"]["is_admin"] if profile else False,"id":profile["user"]["id"] if profile else None},timeout=remaining())
            if profile and not actual_reader_confirmed:raise RenderError("Read-only authentication not confirmed","authenticated_user")
            stage="dashboard_visible";mark("authenticated")
            dashboard_element=page.locator("hui-root")
            dashboard_element.wait_for(state="visible",timeout=remaining())
            stage="dashboard_selection";mark("dashboard_visible")
            def check_route():
                actual=urlsplit(page.url).path.rstrip("/")
                built_in_alias=dashboard=="default" and view is None and actual=="/home/overview"
                matching=actual==path.rstrip("/") or (view is None and actual.startswith(path.rstrip("/")+"/")) or built_in_alias
                if not same_origin(page.url,origin) or not matching:raise RenderError("Dashboard did not load",stage)
            check_route()
            # Give asynchronously rendered entities, templates and map resources
            # time to settle, without leaving an unbounded live browser running.
            visible_at=time.monotonic()
            # HA retains sockets and ongoing requests; network-idle is not
            # a readiness signal. Wait the requested minimum then inspect cards.
            minimum=min(5-(time.monotonic()-visible_at),deadline-time.monotonic()-CAPTURE_RESERVE_SECONDS)
            if minimum>0:page.wait_for_timeout(max(1,int(minimum*1000)))
            # Test cheap scroll geometry before expensive computed styles or
            # bounding boxes. Bound the traversal just like the readiness probe.
            mark("minimum_wait")
            scroll=_bounded_dom_probe(cdp,"""(requested)=>{
                const collect=(node)=>{const out=[],stack=[node];let steps=0;while(stack.length&&steps++<24000){const e=stack.pop();if(!e||e.namespaceURI==='http://www.w3.org/2000/svg')continue;if(e.nodeType===1)out.push(e);for(const n of e.children||[])stack.push(n);if(e.shadowRoot)stack.push(e.shadowRoot)}return out};
                const home=document.querySelector('home-assistant');const dash=collect(home?.shadowRoot).find(e=>e.localName==='hui-root');
                const within=collect(dash?.shadowRoot);for(let n=dash;n;){within.push(n);n=n.parentElement||n.getRootNode()?.host}
                const candidates=within.filter(e=>{if(e.clientHeight<150||e.scrollHeight<=e.clientHeight+8)return false;if(!['auto','scroll'].includes(getComputedStyle(e).overflowY))return false;const r=e.getBoundingClientRect();return r.width>100&&r.height>150});
                const d=document.scrollingElement;if(d&&d.scrollHeight>d.clientHeight+8)candidates.push(d);
                const e=candidates.sort((a,b)=>(b.scrollHeight-b.clientHeight)-(a.scrollHeight-a.clientHeight))[0];
                if(!e)return{y:0,height:0,max:0};e.scrollTop=Math.min(requested,e.scrollHeight-e.clientHeight);return{y:Math.round(e.scrollTop),height:e.clientHeight,max:Math.min(12000,e.scrollHeight-e.clientHeight)}
            }""",scroll_y,min(DOM_PROBE_TIMEOUT_MS,remaining()))
            mark("scroll_ready")
            if capture_meta is not None:
                capture_meta.update(scroll_y=scroll["y"],next_scroll_y=min(scroll["max"],scroll["y"]+max(100,scroll["height"]-64)) if scroll["max"]>scroll["y"] else None,viewport_width=viewport_width,viewport_height=viewport_height)
            if scroll_y:page.wait_for_timeout(min(500,remaining()))
            # Keep HA state deltas live while cards are visibly loading. Some
            # third-party graph cards require successive hass assignments to
            # finish initialization. Freeze only for the final photograph;
            # the fixed settle/deadline limits still bound browser runtime.
            readiness=_settle_visible_cards(page,deadline,map_success,pending_templates,geometry={"scoped":view is not None,"sidebar":include_sidebar},cdp=cdp,diagnostics=readiness_diagnostics)
            mark("readiness_ready")
            if capture_meta is not None:
                if readiness["pending"]:capture_meta["pending_indicators"]=readiness["pending"]
                if readiness["maps"] and not any(re.search(r"/(?:vector|raster)/",p) for p in map_success):capture_meta["map_tiles_incomplete"]=1
                if templates_denied:capture_meta["templates_denied"]=min(templates_denied,999)
                if pending_templates:capture_meta["templates_pending"]=min(len(pending_templates),999)
            stage="capture"
            freeze_state_updates=True;gate.stop()
            check_route()
            if map_errors:logging.getLogger("forge.renderer").warning("Map tile HTTP statuses: %s",sorted(set(map_errors.values())))
            if dashboard=="map" and page.locator("ha-map, .leaflet-container, .maplibregl-map").count() and not any(re.search(r"/(?:vector|raster)/",path) for path in map_success):
                raise RenderError("Map tiles did not load","map_tiles")
            if blocked:
                log=logging.getLogger("forge.renderer")
                if readiness["pending"] or templates_denied or pending_templates or readiness["maps"] and not map_success:log.warning("Limited dashboard capture; blocked command types: %s",sorted(blocked))
                else:log.info("Blocked non-read or unapproved frontend command types: %s",sorted(blocked))
            # Geometry belongs to the last readiness probe of the selected
            # visible dashboard. Never fall back to a whole screenshot when
            # a sidebar or a different view would be exposed.
            capture_step="viewport"
            # Recheck the exact selected viewport after the freeze. Never
            # use stale geometry or broaden the crop if the layout changed.
            geometry=_bounded_dom_probe(cdp,_VISIBLE_READINESS,{"scoped":view is not None,"sidebar":include_sidebar,"geometry_only":True,"budget_ms":180},min(DOM_PROBE_TIMEOUT_MS,remaining()))
            clip=geometry.get("clip")
            if not clip:raise RenderError("Dashboard viewport unavailable",stage)
            capture_step="screenshot";mark("screenshot_start")
            raw=page.screenshot(type="jpeg",quality={"compact":55,"standard":76,"detail":88}[quality],animations="disabled",timeout=remaining(),clip=clip)
            if len(raw)>700*1024:raw=page.screenshot(type="jpeg",quality=55,animations="disabled",timeout=remaining(),clip=clip)
            mark("screenshot_done")
            check_route()
            if len(raw)>700*1024:raise RenderError("Dashboard image exceeded budget",stage)
            capture_snapshot={**history_stats.report(),**gate.report(),"history_deduplicated":min(9999,sum(c.matched for c in coalescers)+http_coalesced),"history_http_coalesced":min(9999,http_coalesced)}
            capture_timing_snapshot={"history":{k:dict(v) for k,v in history_stats.timings.items()},"dispatches":dict(gate.lane_dispatches)}
            stage="cleanup"
            return raw
    except RenderError as exc:
        reason={"Dashboard rendering deadline exceeded":"deadline","Dashboard viewport unavailable":"viewport_unavailable","Dashboard DOM probe exceeded its budget":"probe_timeout","Dashboard image exceeded budget":"image_budget","Dashboard did not load":"route_mismatch","Map tiles did not load":"map_tiles","Read-only authentication not confirmed":"reader_unconfirmed"}.get(str(exc),"validation")
        logging.getLogger("forge.renderer").warning("Dashboard render %s/%s: %s",stage,capture_step,reason)
        raise
    except Exception as exc:
        reason="timeout" if type(exc).__name__=="TimeoutError" else "browser_closed" if type(exc).__name__=="TargetClosedError" else "browser_error"
        logging.getLogger("forge.renderer").warning("Dashboard render %s/%s: %s",stage,capture_step,reason)
        raise RenderError("Dashboard rendering unavailable or timed out",stage) from None
    finally:
        try:
            with suppress(Exception):
                mark("cleanup_done")
                logging.getLogger("uvicorn.error").info("Forge capture phases (elapsed ms): %s",json.dumps(marks,separators=(",",":")))
                logging.getLogger("uvicorn.error").info("Forge capture readiness: %s",json.dumps({**readiness_diagnostics,**(capture_timing_snapshot or {"history":history_stats.timings,"dispatches":gate.lane_dispatches})},separators=(",",":")))
                resource_meta=resources.finish()
                if capture_meta is not None:
                    capture_meta.update(capture_snapshot or {**history_stats.report(),**gate.report(),"history_deduplicated":min(9999,sum(c.matched for c in coalescers)+http_coalesced),"history_http_coalesced":min(9999,http_coalesced)},blocked_command_types=len(blocked),capture_elapsed_ms=min(99999,int((time.monotonic()-resources.start_time)*1000)))
                    if resource_meta:
                        peak=resource_meta["sampled_peak"]
                        capture_meta["sampled_peak_current_mib"]=min(99999,round(peak["current"]))
                        capture_meta["sampled_peak_working_set_mib"]=min(99999,round(peak["working_set"]))
                        capture_meta["sampled_peak_anon_mib"]=min(99999,round(peak["anon"]))
                        if cpu:=resource_meta.get("cpu"):
                            capture_meta["renderer_cpu_time_ms"]=min(99999,cpu["time_ms"])
                            capture_meta["renderer_cpu_avg_millicores"]=min(99999,cpu["avg_millicores"])
                            capture_meta["renderer_cpu_peak_millicores"]=min(99999,cpu["sampled_peak_millicores"])
        finally:SLOT.release()
