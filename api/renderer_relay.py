"""Private per-capture HA relay. No public listener, arbitrary hosts or writes."""
from __future__ import annotations
import asyncio, json, os, re, secrets, stat, threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote
from aiohttp import ClientSession, ClientTimeout, ClientError, DummyCookieJar, TraceConfig, WSMsgType, web
from yarl import URL

RELAY_NAME = re.compile(r"relay-[a-f0-9]{32}\.sock")
# Same explicit surface as the independent browser guard, with no arbitrary WS.
READ_TYPES = frozenset({"auth/current_user","get_config","get_states","get_services","get_panels","subscribe_entities","subscribe_events","unsubscribe_events","ping","supported_features","lovelace/config","lovelace/info","labs/subscribe","persistent_notification/subscribe","lovelace/dashboards/list","lovelace/resources","lovelace/resources/list","frontend/get_themes","frontend/get_translations","frontend/get_user_data","frontend/get_system_data","frontend/subscribe_user_data","frontend/subscribe_system_data","recorder/info","brands/access_token","frontend/get_panels","config/entity_registry/list","config/entity_registry/list_for_display","config/device_registry/list","config/area_registry/list","config/floor_registry/list","config/label_registry/list","config/category_registry/list","config_entries/get","entity/source","entity_registry/list","camera/get_prefs","history/history_during_period","history/stream","recorder/statistics_during_period","energy/get_prefs","energy/info","weather/subscribe_forecast","media_player/browse_media","repairs/list_issues","system_health/info","person/list","zone/list","config/entity_registry/get","image/list","map_tiles/access_token","usage_prediction/common_control"})
HTTP_PREFIX = ("/frontend_latest/","/frontend_es5/","/static/","/local/","/hacsfiles/","/api/brands/","/api/map_tiles/","/api/camera_proxy/","/api/image_proxy/","/api/image/serve/","/api/media_player_proxy/","/api/states/","/api/history/period/","/api/logbook/")
HTTP_EXACT = frozenset({"/","/manifest.json","/favicon.ico","/api/config","/api/states"})
# No forwarding Authorization headers from the browser; if needed, insert the
# one exact, freshly minted read-only token. Never forward cookie or proxy headers.
HTTP_REQUEST_HEADERS = frozenset({"accept","accept-language","if-none-match","if-modified-since","range"})
HTTP_RESPONSE_HEADERS = frozenset({"content-type","content-length","content-encoding","content-range","accept-ranges","etag","last-modified","cache-control","vary"})
MAX_ASSET = 24 * 1024 * 1024
MAX_WS = 8 * 1024 * 1024

def allowed_path(raw, dashboard):
    if not isinstance(raw,str) or len(raw)>8192 or not raw.startswith("/") or raw.startswith("//"):
        return False
    path=unquote(raw.split("?",1)[0])
    if "\\" in path or "%" in path or "//" in path or any(p in {".",".."} for p in path.split("/")) or any(ord(c)<32 or ord(c)==127 for c in path):
        return False
    routes={"/lovelace","/home"} if dashboard=="default" else {"/"+dashboard}
    return path in HTTP_EXACT or path.startswith(HTTP_PREFIX) or any(path==r or path.startswith(r+"/") for r in routes)

def permitted_ws(data,token,dashboard,aliases,templates,display_name,authenticated):
    if not isinstance(data,dict):return None
    kind=data.get("type")
    if kind=="auth":
        return {"type":"auth","access_token":token} if not authenticated and data.get("access_token")==token else None
    if not authenticated or type(data.get("id")) is not int:return None
    if kind=="render_template":
        template=data.get("template")
        greeting=isinstance(template,str) and len(template)<=300 and re.fullmatch(r"[^{}]*\{\{\s*user\s*\}\}[^{}]*",template,re.S)
        if not isinstance(template,str) or (template not in templates and not greeting):return None
        return {**data,"timeout":2,**({"variables":{"user":display_name}} if greeting else {})}
    if not isinstance(kind,str) or kind not in READ_TYPES:return None
    if kind=="lovelace/config" and (data.get("url_path") or "default") not in aliases:return None
    return data

def application(origin, dashboard, token, approved_templates=(), profile=None, display_name="HA MCP Forge"):
    base=URL(origin)
    if base.scheme not in {"http","https"} or not base.host or base.user or base.password or base.raw_path not in {"","/"} or base.query or base.fragment:
        raise ValueError("Invalid fixed HA origin")
    aliases=frozenset((profile or {}).get("aliases",("default","lovelace","home") if dashboard=="default" else (dashboard,)))
    templates=frozenset(approved_templates)
    app=web.Application(client_max_size=65536)
    # A per-capture in-flight table for identical authenticated history GETs.
    # No completed response is cached, and differing headers, ranges or
    # queries cannot share a backend operation.
    history_inflight={}
    trace=TraceConfig()
    async def no_redirect(*_):raise ClientError("Relay redirects prohibited")
    trace.on_request_redirect.append(no_redirect)
    async def session_context(_):
        async with ClientSession(timeout=ClientTimeout(total=35,connect=5,sock_read=20),trust_env=False,auto_decompress=False,cookie_jar=DummyCookieJar(),trace_configs=[trace]) as session:
            app["session"]=session
            try:yield
            finally:
                tasks=list(history_inflight.values())
                for task in tasks:task.cancel()
                if tasks:await asyncio.gather(*tasks,return_exceptions=True)
                history_inflight.clear()
    app.cleanup_ctx.append(session_context)
    permits=asyncio.Semaphore(20)
    http_count=ws_count=template_count=0
    async def handle(request):
        nonlocal http_count
        http_count+=1
        if http_count>800:raise web.HTTPTooManyRequests()
        if request.method not in {"GET","HEAD"} or request.can_read_body or not allowed_path(request.raw_path,dashboard):
            raise web.HTTPForbidden()
        # Do not let untrusted use of the socket create unlimited HA requests.
        if permits.locked():raise web.HTTPTooManyRequests()
        async with permits:
            target=URL(str(base).rstrip("/")+request.raw_path,encoded=True)
            map_asset=bool(re.fullmatch(r"/api/map_tiles/(?:tilejson\.json|vector/[0-9]{1,9}/[0-9]{1,9}/[0-9]{1,9}\.mvt|raster/[0-9]{1,9}/[0-9]{1,9}/[0-9]{1,9}\.png|fonts/[^/]{1,128}/[^/]{1,32}|sprites/[^/]{1,64}/[^/]{1,64}\.(?:png|json))",request.path))
            if map_asset:target=target.with_query(None)  # fixed HA assets need no browser-supplied query token
            headers={k:v for k,v in request.headers.items() if k.lower() in HTTP_REQUEST_HEADERS}
            auth=request.headers.getall("Authorization",[])
            if auth:
                if len(auth)!=1 or auth[0]!="Bearer "+token:raise web.HTTPUnauthorized()
                headers["Authorization"]="Bearer "+token
            elif map_asset:
                # The frontend supplies a separate map token header, which the
                # relay intentionally does not forward. HA's map endpoints also
                # accept ordinary read-only bearer authentication. Reuse only
                # this capture's short-lived reader, never a shared map token.
                headers["Authorization"]="Bearer "+token
            async def fetch():
                try:
                    async with app["session"].request(request.method,target,headers=headers,allow_redirects=False) as result:
                        # No open redirects, cookies or hop-by-hop header forwarding.
                        if 300<=result.status<400 and result.status!=304:raise web.HTTPForbidden()
                        if result.content_length is not None and result.content_length>MAX_ASSET:raise web.HTTPRequestEntityTooLarge(max_size=MAX_ASSET,actual_size=result.content_length)
                        # Preserve compressed bytes, but impose a hard wire-size limit.
                        body=bytearray()
                        if request.method!="HEAD":
                            async for part in result.content.iter_chunked(65536):
                                if len(body)+len(part)>MAX_ASSET:raise web.HTTPRequestEntityTooLarge(max_size=MAX_ASSET,actual_size=len(body)+len(part))
                                body.extend(part)
                        out={k:v for k,v in result.headers.items() if k.lower() in HTTP_RESPONSE_HEADERS and (request.method=="HEAD" or k.lower()!="content-length")}
                        return result.status,bytes(body),out
                except (OSError,asyncio.TimeoutError,ClientError):raise web.HTTPBadGateway() from None
            reuse=False
            shareable=(request.method=="GET" and request.path.startswith("/api/history/period/") and headers.get("Authorization")=="Bearer "+token
                and not ({"range","if-none-match","if-modified-since"} & {k.lower() for k in headers}))
            if shareable:
                key=(str(target),tuple(sorted((k.lower(),v) for k,v in headers.items())))
                task=history_inflight.get(key)
                if task is not None and not task.done():
                    reuse=True
                elif len(history_inflight)<16:
                    task=asyncio.create_task(fetch());history_inflight[key]=task
                    def forget(completed):
                        if history_inflight.get(key) is completed:history_inflight.pop(key,None)
                        # A disconnected browser may no longer await this
                        # task. Retrieve any error without logging payloads.
                        if not completed.cancelled():completed.exception()
                    task.add_done_callback(forget)
                else:task=None
                status,body,out=await (asyncio.shield(task) if task is not None else fetch())
            else:status,body,out=await fetch()
            if reuse:out={**out,"X-Forge-History-Coalesced":"1"}
            return web.Response(status=status,body=body,headers=out)
    async def websocket(request):
        if request.raw_path!="/api/websocket" or permits.locked():raise web.HTTPForbidden()
        async with permits:
            downstream=web.WebSocketResponse(max_msg_size=65536,autoclose=True,heartbeat=20)
            await downstream.prepare(request)
            try:
                async with app["session"].ws_connect(base.with_scheme("wss" if base.scheme=="https" else "ws").with_path("/api/websocket"),max_msg_size=MAX_WS,compress=0) as upstream:
                    authenticated=False;auth_sent=False
                    async def browser_to_ha():
                        nonlocal auth_sent,template_count,ws_count
                        async for msg in downstream:
                            ws_count+=1
                            if ws_count>1024:break
                            if msg.type!=WSMsgType.TEXT:break
                            try:data=json.loads(msg.data)
                            except (ValueError,TypeError):break
                            safe=permitted_ws(data,token,dashboard,aliases,templates,display_name,authenticated)
                            if safe is not None and safe["type"]=="auth":
                                if auth_sent:break
                                auth_sent=True
                            if safe is not None and safe["type"]=="render_template":
                                template_count+=1
                                if template_count>128:safe=None
                            if safe is None:
                                if isinstance(data,dict) and type(data.get("id")) is int:
                                    await downstream.send_json({"id":data["id"],"type":"result","success":False,"error":{"code":"unauthorized","message":"Read-only relay"}})
                                    continue
                                break
                            await upstream.send_json(safe)
                    async def ha_to_browser():
                        nonlocal authenticated
                        async for msg in upstream:
                            if msg.type==WSMsgType.TEXT:
                                try:row=json.loads(msg.data)
                                except (ValueError,TypeError):break
                                if isinstance(row,dict) and row.get("type")=="auth_ok":authenticated=True
                                await downstream.send_str(msg.data)
                            elif msg.type==WSMsgType.BINARY:await downstream.send_bytes(msg.data)
                            else:break
                    tasks=[asyncio.create_task(browser_to_ha()),asyncio.create_task(ha_to_browser())]
                    try:await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED,timeout=50)
                    finally:
                        for task in tasks:task.cancel()
                        await asyncio.gather(*tasks,return_exceptions=True)
            except (OSError,asyncio.TimeoutError,ClientError):pass
            finally:await downstream.close()
            return downstream
    app.router.add_get("/api/websocket",websocket,allow_head=False)
    app.router.add_route("*","/{path:.*}",handle)
    return app

@contextmanager
def private_relay(directory, origin, dashboard,token,approved_templates=(),profile=None,display_name="HA MCP Forge"):
    directory=Path(directory)
    dirfd=os.open(directory,os.O_PATH|os.O_DIRECTORY|os.O_NOFOLLOW)
    info=os.fstat(dirfd)
    if not stat.S_ISDIR(info.st_mode) or info.st_mode&0o077:
        os.close(dirfd);raise ValueError("Unsafe private relay directory")
    name="relay-"+secrets.token_hex(16)+".sock"
    # Anchor path operations to the opened directory, not a mutable pathname
    # belonging to the renderer. Never follow a symlink during root bootstrap.
    path=Path("/proc/self/fd")/str(dirfd)/name
    ready=threading.Event();state={}
    async def serve():
        runner=web.AppRunner(application(origin,dashboard,token,approved_templates,profile,display_name),access_log=None,shutdown_timeout=2)
        try:
            await runner.setup()
            site=web.UnixSite(runner,str(path));await site.start()
            bound=os.stat(name,dir_fd=dirfd,follow_symlinks=False)
            if not stat.S_ISSOCK(bound.st_mode):raise ValueError("Invalid relay socket")
            os.chmod(name,0o600,dir_fd=dirfd,follow_symlinks=False)
            if bound.st_uid!=info.st_uid:os.chown(name,info.st_uid,info.st_gid,dir_fd=dirfd,follow_symlinks=False)
            after=os.stat(name,dir_fd=dirfd,follow_symlinks=False)
            if not stat.S_ISSOCK(after.st_mode) or after.st_ino!=bound.st_ino or after.st_uid!=info.st_uid or after.st_mode&0o077:raise ValueError("Changed relay socket")
            state.update(loop=asyncio.get_running_loop(),stop=asyncio.Event(),inode=after.st_ino)
            ready.set();await state["stop"].wait()
        finally:await runner.cleanup()
    def thread():
        try:asyncio.run(serve())
        except Exception as exc:state["error"]=type(exc).__name__
        finally:ready.set()
    t=threading.Thread(target=thread,daemon=True,name="forge-render-relay");t.start()
    try:
        if not ready.wait(5) or "stop" not in state or "error" in state:raise ValueError("Private relay unavailable")
        yield name
    finally:
        if "stop" in state:state["loop"].call_soon_threadsafe(state["stop"].set)
        t.join(5)
        try:
            if "inode" in state and os.stat(name,dir_fd=dirfd,follow_symlinks=False).st_ino==state["inode"]:os.unlink(name,dir_fd=dirfd)
        except FileNotFoundError:pass
        finally:os.close(dirfd)
