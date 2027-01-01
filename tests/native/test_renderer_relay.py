"""Independent renderer relay negative tests against an isolated synthetic HA."""
import asyncio, json, os, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from aiohttp import web, ClientSession, WSMsgType
from aiohttp.test_utils import TestServer
from yarl import URL
from api.renderer_relay import application,allowed_path,permitted_ws
TOKEN="synthetic-read-only-token"
records=[]
redirect_ws=False
async def upstream(request):
    assert "X-Map-Tiles-Token" not in request.headers
    records.append((request.method,request.raw_path,request.headers.get("Authorization")))
    if request.path=="/api/websocket":
        if redirect_ws:return web.HTTPFound("/local/redirect-target")
        ws=web.WebSocketResponse();await ws.prepare(request)
        await ws.send_json({"type":"auth_required"})
        async for message in ws:
            data=json.loads(message.data)
            records.append(("WS",data.get("type"),data.get("url_path"),data.get("template")))
            if data.get("type")=="auth":
                await ws.send_json({"type":"auth_ok" if data.get("access_token")==TOKEN else "auth_invalid"})
            else:await ws.send_json({"id":data.get("id"),"type":"result","success":True,"result":{}})
        return ws
    if request.path.startswith("/api/history/period/"):await asyncio.sleep(.075)
    if request.path=="/local/redirect":return web.HTTPFound("http://example.invalid/")
    return web.Response(text="fixture",headers={"Set-Cookie":"secret=fixture","X-Internal":"never-forward"})
async def run():
    global redirect_ws
    fake=web.Application();fake.router.add_route("*","/{path:.*}",upstream)
    async with TestServer(fake) as source:
        target=str(source.make_url("/")).rstrip("/")
        async with TestServer(application(target,"default",TOKEN,["{{ states('sensor.fixture') }}"])) as relay:
            async with ClientSession() as client:
                async def get(path,**kwargs):return await client.get(URL(str(relay.make_url("/")).rstrip("/")+path,encoded=True),**kwargs)
                async with await get("/lovelace") as result:
                    assert result.status==200 and await result.text()=="fixture" and "Set-Cookie" not in result.headers and "X-Internal" not in result.headers
                for path in ("/api/webhook/fixture","/api/ha_mcp_forge/mcp","/api/config/../webhook/fixture","/local/%2e%2e/config","/local/%252e%252e/config","/local/%5cfixture","/local/redirect","/other-dashboard","//example.invalid/"):
                    async with await get(path,allow_redirects=False) as response:assert response.status in {400,403,404},(path,response.status)
                assert not any("webhook" in str(row) or "other-dashboard" in str(row) for row in records)
                async with client.post(relay.make_url("/api/states/sensor.fixture"),json={"state":"changed"}) as result:assert result.status==403
                async with await get("/api/states",headers={"Authorization":"Bearer wrong"}) as result:assert result.status==401
                async with await get("/api/states",headers={"Authorization":"Bearer "+TOKEN,"Cookie":"fixture=secret","X-Forwarded-Host":"evil"}) as result:assert result.status==200
                assert records[-1]==("GET","/api/states","Bearer "+TOKEN)
                async with await get("/api/map_tiles/vector/1/0/1.mvt?token=untrusted-shared-token",headers={"X-Map-Tiles-Token":"untrusted-shared-token"}) as result:assert result.status==200
                assert records[-1]==("GET","/api/map_tiles/vector/1/0/1.mvt","Bearer "+TOKEN)
                async with await get("/api/map_tiles/vector/1/0/1.mvt",headers={"Authorization":"Bearer wrong"}) as result:assert result.status==401
                async with await get("/local/image.png",headers={"X-Map-Tiles-Token":"untrusted-shared-token"}) as result:assert result.status==200
                assert records[-1]==("GET","/local/image.png",None)
                async with await get("/api/map_tiles/unknown") as result:assert result.status==200
                assert records[-1]==("GET","/api/map_tiles/unknown",None)

                history_path="/api/history/period/2027-01-01?filter_entity_id=sensor.a"
                async def history(path,token=TOKEN):
                    async with await get(path,headers={"Authorization":"Bearer "+token}) as response:
                        return response.status,await response.text(),response.headers.get("X-Forge-History-Coalesced")
                before=len(records)
                results=await asyncio.gather(*(history(history_path) for _ in range(3)))
                assert all(x[:2]==(200,"fixture") for x in results)
                assert [x[2] for x in results].count("1")==2,results
                assert len(records)==before+1,records
                # A completed response is not reused, and distinct query or
                # wrong reader cannot share the in-flight response.
                await history(history_path);assert len(records)==before+2
                results=await asyncio.gather(history(history_path),history(history_path.replace("sensor.a","sensor.b")),history(history_path,"wrong"))
                assert [x[0] for x in results]==[200,200,401] and len(records)==before+4,results
                assert all(x[2] is None for x in results)
                print("PASS: authenticated identical HTTP history reads coalesced only in flight, no cross-query or cross-token reuse")
                async with client.ws_connect(relay.make_url("/api/websocket")) as ws:
                    assert (await ws.receive_json())["type"]=="auth_required"
                    await ws.send_json({"type":"auth","access_token":TOKEN});assert (await ws.receive_json())["type"]=="auth_ok"
                    for i,data in enumerate(({"type":"call_service","domain":"light","service":"turn_on"},{"type":"lovelace/config","url_path":"other-dashboard"},{"type":"render_template","template":"{{ 42 }}"},{"type":"config/auth/refresh_tokens"}),1):
                        await ws.send_json({"id":i,**data});row=await ws.receive_json();assert row["success"] is False
                    await ws.send_json({"id":5,"type":"get_states"});assert (await ws.receive_json())["success"]
                    await ws.send_json({"id":6,"type":"render_template","template":"{{ states('sensor.fixture') }}"});assert (await ws.receive_json())["success"]
                assert all(row[1] not in {"call_service","config/auth/refresh_tokens"} for row in records if row[0]=="WS")
                assert not any(row[0]=="WS" and row[2]=="other-dashboard" for row in records)
                async with client.ws_connect(relay.make_url("/api/websocket")) as ws:
                    await ws.receive_json()
                    await ws.send_json({"type":"auth","access_token":"wrong"})
                    assert (await ws.receive()).type in {WSMsgType.CLOSE,WSMsgType.CLOSED}
                redirect_ws=True
                async with client.ws_connect(relay.make_url("/api/websocket")) as ws:
                    assert (await ws.receive()).type in {WSMsgType.CLOSE,WSMsgType.CLOSED}
                assert not any(row[1]=="/local/redirect-target" for row in records)
                assert not any(row[0]=="POST" for row in records)
    print("PASS: fixed read-only relay, credential/cookie isolation, no redirects, traversal, webhook or MCP access, exact dashboard/template and WS write denial")
asyncio.run(run())
