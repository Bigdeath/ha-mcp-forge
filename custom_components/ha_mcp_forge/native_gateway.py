"""Fixed native MCP/OAuth route gateway and independent loopback server."""
from __future__ import annotations
import asyncio,json,os,secrets,stat,tempfile,threading,time,ipaddress
from contextlib import asynccontextmanager
from pathlib import Path
import httpx
from aiohttp import web

PREFIX="/api/ha_mcp_forge"
ROUTES={"/.well-known/oauth-protected-resource"+PREFIX+"/mcp":{"GET"},
        "/.well-known/oauth-authorization-server"+PREFIX:{"GET"},
        PREFIX+"/oauth/register":{"POST"},PREFIX+"/oauth/authorize":{"GET","POST"},
        PREFIX+"/oauth/token":{"POST"},PREFIX+"/mcp":{"POST","GET","DELETE"}}
MAX_BODY=MAX_REPLY=4*1024*1024
READ_DEADLINE=12
MAX_WORKER_REQUESTS=24

REQUEST_HEADERS={"authorization","cookie","content-type","accept","accept-language","origin","mcp-protocol-version","mcp-method","mcp-name"}
REPLY_HEADERS={"content-type","www-authenticate","location","set-cookie","cache-control","content-security-policy","x-frame-options","referrer-policy","content-language","vary","x-content-type-options","allow","retry-after"}

class Admission:
    """Bound active AND waiting work. Disconnects cannot create unbounded jobs."""
    def __init__(self,active=8,queued=16):
        self.permits=asyncio.Semaphore(active)
        self.maximum=active+queued
        self.inflight=0

    @asynccontextmanager
    async def slot(self):
        if self.inflight>=self.maximum:
            raise web.HTTPTooManyRequests(text='{"error":"request_capacity_exceeded"}',content_type="application/json",headers={"Retry-After":"2"})
        self.inflight+=1
        try:
            try:await asyncio.wait_for(self.permits.acquire(),10)
            except TimeoutError:raise web.HTTPTooManyRequests(text='{"error":"request_capacity_exceeded"}',content_type="application/json",headers={"Retry-After":"2"}) from None
            try:yield
            finally:self.permits.release()
        finally:self.inflight-=1

class TrafficBudget:
    """Bound memory and request rates, without logging or retaining credentials."""
    def __init__(self,rate,burst,*,max_peers=2048,clock=time.monotonic):
        self.rate,self.burst,self.max_peers,self.clock=rate,burst,max_peers,clock
        self.peers={}
        self.last_prune=clock()
    def allow(self,address):
        if isinstance(address,ipaddress.IPv6Address):address=ipaddress.ip_network((address,64),strict=False)
        now=self.clock()
        if now-self.last_prune>=60:
            self.peers={p:v for p,v in self.peers.items() if now-v[1]<120}
            self.last_prune=now
        if address not in self.peers:
            if len(self.peers)>=self.max_peers:return False
            self.peers[address]=(self.burst,now)
        count,updated=self.peers[address]
        count=min(self.burst,count+max(0,now-updated)*self.rate)
        allowed=count>=1
        self.peers[address]=(count-1 if allowed else count,now)
        return allowed

async def bounded_body(request):
    try:body=await asyncio.wait_for(request.read(),READ_DEADLINE)
    except TimeoutError:raise web.HTTPRequestTimeout(text="Request body timeout") from None
    if len(body)>MAX_BODY:raise web.HTTPRequestEntityTooLarge(max_size=MAX_BODY,actual_size=len(body))
    return body

def throttle(budget,address):
    if not budget.allow(address):raise web.HTTPTooManyRequests(text='{"error":"request_rate_exceeded"}',content_type="application/json",headers={"Retry-After":"2"})

class ExternalGate:
    def __init__(self,path):
        self.path=Path(path);self.enabled=False;self.generation=0;self.active=0;self.change=asyncio.Lock()
    async def load(self):
        def read():
            try:
                fd=os.open(self.path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                with os.fdopen(fd,"rb") as f:
                    info=os.fstat(f.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077 or info.st_size>128:return False
                    state=json.load(f)
                    return isinstance(state,dict) and set(state)=={"external_enabled"} and state["external_enabled"] is True
            except (OSError,ValueError):return False
        self.enabled=await asyncio.to_thread(read)
    async def set(self,enabled):
        if type(enabled) is not bool:raise ValueError("Boolean required")
        async with self.change:
            self.enabled=False;self.generation+=1
            def write():
                self.path.parent.mkdir(parents=True,exist_ok=True)
                fd,tmp=tempfile.mkstemp(prefix=".forge-",dir=self.path.parent)
                try:
                    with os.fdopen(fd,"w") as f:json.dump({"external_enabled":enabled},f);f.flush();os.fsync(f.fileno())
                    os.replace(tmp,self.path)
                    fd=os.open(self.path.parent,os.O_DIRECTORY)
                    try:os.fsync(fd)
                    finally:os.close(fd)
                finally:Path(tmp).unlink(missing_ok=True)
            await asyncio.to_thread(write);self.enabled=enabled

class Worker:
    def __init__(self,app,origin):
        self.app,self.origin=app,origin;self.thread=None;self.loop=None;self.ready=threading.Event()
        self.error=None;self.accepting=False;self.requests=set()
    async def start(self):
        if self.thread:raise RuntimeError("Already started")
        self.thread=threading.Thread(target=self._run,name="forge-native",daemon=True);self.thread.start()
        if not await asyncio.to_thread(self.ready.wait,15) or self.error:raise RuntimeError("Forge worker startup failed")
        self.accepting=True
    def _run(self):
        try:asyncio.run(self._main())
        except BaseException as e:self.error=e;self.ready.set()
    async def _main(self):
        self.loop=asyncio.get_running_loop();self.stop_event=asyncio.Event()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url=self.origin,follow_redirects=False,trust_env=False) as client:
            self.client=client
            async with self.app.router.lifespan_context(self.app):
                self.ready.set();await self.stop_event.wait()
    async def call(self,method,path,headers,body):
        if not self.accepting:raise RuntimeError("Forge worker unavailable")
        if len(self.requests)>=MAX_WORKER_REQUESTS:raise web.HTTPTooManyRequests(text='{"error":"request_capacity_exceeded"}',content_type="application/json",headers={"Retry-After":"2"})
        async def run():
            response=await self.client.request(method,path,headers=headers,content=body)
            if len(response.content)>MAX_REPLY:raise ValueError("Reply exceeds limit")
            return response.status_code,response.headers.multi_items(),response.content
        future=asyncio.wrap_future(asyncio.run_coroutine_threadsafe(run(),self.loop))
        self.requests.add(future);future.add_done_callback(self.requests.discard)
        return await asyncio.shield(future)
    async def stop(self):
        self.accepting=False
        if self.requests:
            done,pending=await asyncio.wait(tuple(self.requests),timeout=15)
            if pending:raise TimeoutError("Forge requests still active")
            for future in done:
                if not future.cancelled():future.exception()
        if self.loop and self.thread and self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.stop_event.set)
            await asyncio.to_thread(self.thread.join,15)
            if self.thread.is_alive():raise RuntimeError("Forge worker did not stop")
        self.thread=None

def reply(status,headers,content):
    response=web.Response(status=status,body=content)
    for k,v in headers:
        if k.lower() in REPLY_HEADERS:
            if k.lower()=="content-type":response.headers[k]=v
            else:response.headers.add(k,v)
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; base-uri 'none'")
    return response

def request_headers(request):
    headers=[(k,v) for k,v in request.headers.items() if k.lower() in REQUEST_HEADERS]
    if len({k.lower() for k,v in headers})!=len(headers):raise web.HTTPBadRequest(text="Duplicate header")
    return headers

def secure_transport(request):
    if request.secure:return True
    # HA's own authenticated cloud-tunnel context, never a request-supplied header.
    try:
        from hass_nabucasa import remote
        return remote.is_cloud_request.get() is True
    except (ImportError,AttributeError):return False

def make_handler(worker,gate):
    permits=Admission()
    mcp_budget=TrafficBudget(15,100);auth_budget=TrafficBudget(3,50);global_budget=TrafficBudget(60,240,max_peers=1)
    def block(request):
        if request.path==PREFIX+"/mcp":worker.app.state.telemetry.blocked()
        raise web.HTTPServiceUnavailable(text="Forge external access disabled")
    async def handle(request):
        if request.path not in ROUTES or request.method not in ROUTES[request.path]:raise web.HTTPNotFound()
        if not gate.enabled:block(request)
        if not secure_transport(request):raise web.HTTPForbidden(text="HTTPS required for external Forge access")
        generation=gate.generation
        from .client_networks import peer
        address=peer(request.remote)
        throttle(global_budget,None)
        throttle(mcp_budget if request.path==PREFIX+"/mcp" else auth_budget,address)
        async with permits.slot():
            if not gate.enabled or generation!=gate.generation:block(request)
            if request.raw_path.split("?",1)[0]!=request.path or "X-Forge-Native-Key" in request.headers or "X-Forge-Verified-Peer" in request.headers:
                raise web.HTTPBadRequest(text="Invalid request path or private header")
            if len(request.rel_url.raw_query_string)>8192:raise web.HTTPBadRequest()
            headers=request_headers(request);body=await bounded_body(request)
            # request.remote is supplied by HA after its trusted-proxy middleware.
            if address is not None:headers.append(("X-Forge-Verified-Peer",str(address)))
            if len(body)>MAX_BODY:raise web.HTTPRequestEntityTooLarge(max_size=MAX_BODY,actual_size=len(body))
            if not gate.enabled or generation!=gate.generation:block(request)
            gate.active+=1
            try:
                path=request.path+("?"+request.rel_url.raw_query_string if request.rel_url.raw_query_string else "")
                status,rheaders,content=await worker.call(request.method,path,headers,body)
                if not gate.enabled or generation!=gate.generation:raise web.HTTPServiceUnavailable(text="External access changed; inspect activity")
                response=reply(status,rheaders,content)
                if secure_transport(request):response.headers["Strict-Transport-Security"]="max-age=31536000"
                return response
            finally:gate.active-=1
    return handle

class LocalMCP:
    def __init__(self,worker,key,port=8485,managed=False):
        self.worker,self.key,self.port=worker,key,port;self.managed=managed;self.runner=None;self.url=None;self.permits=Admission();self.traffic=TrafficBudget(100,512, max_peers=1)
    async def start(self):
        app=web.Application(client_max_size=MAX_BODY);app.router.add_post("/mcp",self.dispatch)
        self.runner=web.AppRunner(app,access_log=None)
        try:
            await self.runner.setup()
            await web.TCPSite(self.runner,"127.0.0.1",self.port).start()
            self.url=f"http://127.0.0.1:{self.port}/mcp"
        except BaseException:await self.close();raise
    async def close(self):
        if self.runner:await self.runner.cleanup();self.runner=None
        self.url=None
    async def dispatch(self,request):
        if (request.raw_path!="/mcp" or request.host!=f"127.0.0.1:{self.port}" or
                any(k.lower() in {"origin","forwarded","x-forwarded-for","x-forwarded-host","x-forwarded-proto","x-real-ip","cookie"} for k in request.headers)):
            raise web.HTTPForbidden()
        auth=request.headers.getall("Authorization",[])
        if len(auth)!=1 or not auth[0].isascii() or (not self.managed and not secrets.compare_digest(auth[0],"Bearer "+self.key)) or (self.managed and (not auth[0].startswith("Bearer ") or len(auth[0])!=71)):raise web.HTTPUnauthorized()
        throttle(self.traffic,None)
        async with self.permits.slot():
            body=await bounded_body(request)
            status,headers,content=await self.worker.call("POST","/__forge-local/mcp",request_headers(request),body)
            return reply(status,headers,content)

# Explicit, private LAN listener; never uses wildcard binding, DNS or proxy
# headers. A separate key lets users revoke HTTP-LAN without affecting local
# or public HTTPS OAuth clients.
import ipaddress
_LAN_NETWORKS=tuple(ipaddress.ip_network(v) for v in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","fc00::/7"))

def lan_settings(address,network,port):
    if not isinstance(address,str) or not isinstance(network,str) or type(port) is not int or not 1024<=port<=65535:
        raise ValueError("Invalid LAN listener")
    addr=ipaddress.ip_address(address);net=ipaddress.ip_network(network,strict=True)
    # The listener IP identifies this HA host; the network restricts remote
    # peers. A single-client /32 or /128 need not contain the listener IP.
    if addr.version!=net.version or addr.is_loopback or addr.is_multicast or getattr(addr,"scope_id",None) or not any(addr in n for n in _LAN_NETWORKS if addr.version==n.version):
        raise ValueError("LAN bind address must be an exact private address of the same IP version")
    if net.prefixlen<(16 if addr.version==4 else 64) or not any(net.subnet_of(n) for n in _LAN_NETWORKS if net.version==n.version):
        raise ValueError("LAN client subnet must be explicitly restricted to a private network")
    return {"address":str(addr),"network":str(net),"port":port}

def lan_interface_suggestions(adapters):
    """Only enabled private addresses and their real interface prefix.

    Examples do not authorize any clients; they are form hints, not settings.
    """
    suggestions={}
    for adapter in adapters:
        if not isinstance(adapter,dict) or not adapter.get("enabled"):continue
        for row in [*adapter.get("ipv4",[]),*adapter.get("ipv6",[])]:
            try:
                if row.get("scope_id"):continue
                interface=ipaddress.ip_interface(f"{row['address']}/{row['network_prefix']}")
                addr,net=interface.ip,interface.network
                if not any(addr in n for n in _LAN_NETWORKS if n.version==addr.version):continue
                admitted=net.prefixlen >= (16 if addr.version==4 else 64) and any(net.subnet_of(n) for n in _LAN_NETWORKS if n.version==net.version)
                first=int(net.network_address)+(1 if net.num_addresses>2 else 0)
                last=int(net.broadcast_address)-(1 if addr.version==4 and net.num_addresses>2 else 0)
                example=next((str(ipaddress.ip_address(x)) for x in (first+39,first,first+1,last) if first<=x<=last and x!=int(addr)),None)
                suggestions[str(addr)]={"address":str(addr),"network":str(net) if admitted else None,"peer_example":example,"default":bool(adapter.get("default"))}
            except (ValueError,TypeError,KeyError,AttributeError):continue
    return sorted(suggestions.values(),key=lambda x:(not x["default"],":" in x["address"],x["address"]))[:32]

class LanMCP:
    def __init__(self,worker,key,settings,managed=False):
        self.worker,self.key=worker,key;self.managed=managed;self.settings=lan_settings(**settings)
        self.net=ipaddress.ip_network(self.settings["network"]);self.runner=None;self.url=None
        addr=ipaddress.ip_address(self.settings["address"])
        self.host=f"[{addr}]" if addr.version==6 else str(addr)
        self.permits=Admission();self.traffic=TrafficBudget(60,300)
    async def start(self):
        app=web.Application(client_max_size=MAX_BODY);app.router.add_post("/mcp",self.dispatch)
        self.runner=web.AppRunner(app,access_log=None)
        try:
            await self.runner.setup()
            await web.TCPSite(self.runner,self.settings["address"],self.settings["port"]).start()
            self.url=f"http://{self.host}:{self.settings['port']}/mcp"
        except BaseException:await self.close();raise
    async def close(self):
        if self.runner:await self.runner.cleanup();self.runner=None
        self.url=None
    async def dispatch(self,request):
        transport=request.transport
        peer=transport.get_extra_info("peername") if transport else None
        try:address=ipaddress.ip_address(peer[0]) if peer else None
        except ValueError:address=None
        if (address is None or address.version!=self.net.version or address not in self.net or request.raw_path!="/mcp"
                or request.host!=f"{self.host}:{self.settings['port']}"
                or any(k.lower() in {"origin","forwarded","x-forwarded-for","x-forwarded-host","x-forwarded-proto","x-real-ip","cookie"} for k in request.headers)):
            raise web.HTTPForbidden()
        auth=request.headers.getall("Authorization",[])
        if len(auth)!=1 or not auth[0].isascii() or (not self.managed and not secrets.compare_digest(auth[0],"Bearer "+self.key)) or (self.managed and (not auth[0].startswith("Bearer ") or len(auth[0])!=71)):raise web.HTTPUnauthorized()
        throttle(self.traffic,address)
        async with self.permits.slot():
            body=await bounded_body(request)
            if len(body)>MAX_BODY:raise web.HTTPRequestEntityTooLarge(max_size=MAX_BODY,actual_size=len(body))
            status,headers,content=await self.worker.call("POST","/__forge-lan/mcp",request_headers(request),body)
            return reply(status,headers,content)
