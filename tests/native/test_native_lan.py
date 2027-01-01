"""Private LAN listener: exact bind, subnet, credentials and explicit opt-in."""
import asyncio,importlib.util
from pathlib import Path
from multidict import CIMultiDict
from aiohttp import web
path=Path(__file__).resolve().parents[2]/"custom_components"/"ha_mcp_forge"/"native_gateway.py"
spec=importlib.util.spec_from_file_location("gateway_fixture",path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

for args in [("0.0.0.0","0.0.0.0/0",8495),("127.0.0.1","127.0.0.0/24",8495),("203.0.113.1","203.0.113.0/24",8495),("203.0.113.1","192.168.1.0/24",8495),("192.168.1.1","203.0.113.0/24",8495),("192.168.1.1","fd12:3456::/64",8495),("10.0.1.1","10.0.0.0/8",8495),("192.168.1.1","192.168.1.1/24",8495),("192.168.1.1","192.168.1.0/24",80)]:
    try:m.lan_settings(*args)
    except ValueError:pass
    else:raise AssertionError(args)
settings=m.lan_settings("192.168.1.20","192.168.1.0/24",8495)
single=m.lan_settings("192.168.1.20","192.168.1.40/32",8495)
assert single=={"address":"192.168.1.20","network":"192.168.1.40/32","port":8495}
assert m.lan_settings("fd12:3456::1","fd12:3456::2/128",8495)["network"]=="fd12:3456::2/128"
assert m.lan_settings("fd12:3456::1","fd12:3456::/64",8495)["address"]=="fd12:3456::1"
# Auto detected host examples never preauthorize another device.
adapters=[{"enabled":True,"default":True,"ipv4":[{"address":"192.168.42.177","network_prefix":24}],"ipv6":[]},{"enabled":False,"ipv4":[{"address":"192.168.9.9","network_prefix":24}],"ipv6":[]}]
assert m.lan_interface_suggestions(adapters)==[{"address":"192.168.42.177","network":"192.168.42.0/24","peer_example":"192.168.42.40","default":True}]
assert not m.lan_interface_suggestions([{"enabled":True,"ipv4":[{"address":"203.0.113.20","network_prefix":24}],"ipv6":[]}])
class Worker:
    calls=[]
    async def call(self,method,path,headers,body):
        self.calls.append((method,path));return 200,[],b"ok"
class Transport:
    def __init__(self,address):self.address=address
    def get_extra_info(self,k):return (self.address,12345)
class Request:
    def __init__(self,peer="192.168.1.33",host="192.168.1.20:8495",headers=None,path="/mcp"):
        self.transport=Transport(peer);self.host=host;self.raw_path=path
        self.headers=CIMultiDict(headers if headers is not None else {"Authorization":"Bearer "+"a"*64})
    async def read(self):return b"{}"
async def run():
    worker=Worker();lan=m.LanMCP(worker,"a"*64,settings)
    for req,status in [
        (Request(peer="192.168.2.3"),403),(Request(peer="8.8.8.8"),403),
        (Request(host="evil.invalid"),403),(Request(path="/mcp?x=1"),403),
        (Request(headers={"Authorization":"Bearer "+"a"*64,"X-Forwarded-For":"192.168.1.2"}),403),
        (Request(headers={"Authorization":"Bearer "+"a"*64,"Origin":"http://192.168.1.20:8495"}),403),
        (Request(headers={"Authorization":"Bearer "+"b"*64}),401),
        (Request(headers=[("Authorization","Bearer "+"a"*64),("Authorization","Bearer "+"a"*64)]),401),
    ]:
        try:await lan.dispatch(req)
        except web.HTTPException as e:assert e.status==status,(e.status,status)
        else:raise AssertionError("Rejected LAN request dispatched")
    assert not worker.calls
    response=await lan.dispatch(Request());assert response.status==200 and worker.calls==[("POST","/__forge-lan/mcp")]
    worker.calls.clear()
    only=m.LanMCP(worker,"a"*64,single)
    for peer in ("192.168.1.20","192.168.1.41","192.168.1.39","8.8.8.8"):
        try:await only.dispatch(Request(peer=peer,host="192.168.1.20:8495"))
        except web.HTTPForbidden:pass
        else:raise AssertionError("Non-allowlisted client dispatched")
    assert not worker.calls
    response=await only.dispatch(Request(peer="192.168.1.40",host="192.168.1.20:8495"))
    assert response.status==200 and worker.calls==[("POST","/__forge-lan/mcp")]
    print("PASS: exact private IPv4/IPv6 bind validation, peer restriction, unique key, Host/Origin/proxy/query rejection; actual LAN bind requires target hardware")
    # Deterministic token bucket, IPv6 prefix rotation, bounded peer memory.
    now=[0.0]
    budget=m.TrafficBudget(2,3,max_peers=2,clock=lambda:now[0])
    a=m.ipaddress.ip_address("fd12:3456::1");b=m.ipaddress.ip_address("fd12:3456::2")
    assert budget.allow(a) and budget.allow(b) and budget.allow(a) and not budget.allow(b)
    now[0]+=0.5;assert budget.allow(a) and not budget.allow(b)
    assert budget.allow(m.ipaddress.ip_address("192.168.1.1"))
    assert not budget.allow(m.ipaddress.ip_address("192.168.1.2"))
    now[0]+=121;assert budget.allow(m.ipaddress.ip_address("192.168.1.2"))
    gate=m.Admission(active=1,queued=1);held=asyncio.Event();release=asyncio.Event()
    async def hold():
        async with gate.slot():held.set();await release.wait()
    first=asyncio.create_task(hold());await held.wait()
    waiting=asyncio.create_task(hold());await asyncio.sleep(0)
    try:
        async with gate.slot():raise AssertionError("unbounded queue")
    except web.HTTPTooManyRequests as e:assert e.headers["Retry-After"]=="2"
    waiting.cancel()
    try:await waiting
    except asyncio.CancelledError:pass
    release.set();await first
    assert gate.inflight==0
    class Slow:
        async def read(self):await asyncio.sleep(1)
    timeout=m.READ_DEADLINE;m.READ_DEADLINE=0.01
    try:
        try:await m.bounded_body(Slow())
        except web.HTTPRequestTimeout:pass
        else:raise AssertionError("Slow request remained active")
    finally:m.READ_DEADLINE=timeout
    print("PASS: bounded rate, IPv6 rotation, peer memory, overload queue, cancellation and upload deadline")
    from types import SimpleNamespace
    from hass_nabucasa import remote
    assert not m.secure_transport(SimpleNamespace(secure=False,headers={"X-Forwarded-Proto":"https"}))
    assert m.secure_transport(SimpleNamespace(secure=True))
    with remote.is_cloud_request.set(True):
        assert m.secure_transport(SimpleNamespace(secure=False))
    print("PASS: external HTTPS determined by actual HA transport or verified cloud context, not arbitrary headers")
asyncio.run(run())
