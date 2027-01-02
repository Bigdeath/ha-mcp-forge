"""Client-bound network checks for the public MCP and token routes.

Only HA's trusted-proxy middleware may determine the peer. The network policy
is additional to OAuth, never an identity credential.
"""
import asyncio
import ipaddress
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

URL="https://openai.com/chatgpt-connectors.json"
MAX_BYTES=1024*1024
MAX_AGE=7*86400
REFRESH=6*3600
CLAUDE_VERIFIED_DATE="2027-01-02"  # Official connector-specific ranges, platform.claude.com/docs/en/api/ip-addresses
CLAUDE=tuple(ipaddress.ip_network(v) for v in ("160.79.104.0/21","153.61.216.0/21"))
_LOG=logging.getLogger(__name__)


def peer(value):
    try:
        addr=ipaddress.ip_address(value)
        if getattr(addr,"scope_id",None) or addr.is_unspecified or addr.is_multicast:return None
        return getattr(addr,"ipv4_mapped",None) or addr
    except (ValueError,TypeError):return None


def parse_feed(raw):
    obj=json.loads(raw)
    if not isinstance(obj,dict) or not isinstance(obj.get("creationTime"),str):raise ValueError("Invalid feed")
    records=obj.get("prefixes")
    if not isinstance(records,list) or not 1<=len(records)<=4096:raise ValueError("Invalid prefixes")
    result=set()
    for item in records:
        if not isinstance(item,dict):raise ValueError("Invalid prefix")
        fields=[k for k in ("ipv4Prefix","ipv6Prefix") if k in item]
        if len(fields)!=1 or not isinstance(item[fields[0]],str):raise ValueError("Invalid prefix")
        net=ipaddress.ip_network(item[fields[0]],strict=True)
        if net.version!=(4 if fields[0]=="ipv4Prefix" else 6) or not net.is_global or net.is_multicast or net.is_reserved or net.prefixlen<(8 if net.version==4 else 16):raise ValueError("Unsafe prefix")
        result.add(net)
    return tuple(result)


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        p=urlsplit(newurl)
        if p.scheme!="https" or p.netloc not in {"openai.com","www.openai.com"} or p.path!="/chatgpt-connectors.json" or p.query or p.fragment:raise ValueError("Unexpected feed redirect")
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def fetch():
    with build_opener(ProxyHandler({}),_Redirect()).open(URL,timeout=12) as result:
        raw=result.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:raise ValueError("Feed too large")
    return raw


class ClientNetworks:
    def __init__(self,path):
        self.path=Path(path)
        self.snapshot=((),0.0)
        self.task=None

    def _load(self):
        try:
            if self.path.is_symlink() or self.path.stat().st_size>MAX_BYTES*2:return
            obj=json.loads(self.path.read_bytes())
            saved=obj["checked"]
            if type(saved) not in (int,float) or not 0<=time.time()-saved<=MAX_AGE:return
            self.snapshot=(parse_feed(json.dumps(obj["feed"])),saved)
        except (OSError,ValueError,TypeError,KeyError):pass

    def _update(self):
        raw=fetch();nets=parse_feed(raw);checked=time.time()
        fd,tmp=tempfile.mkstemp(prefix=".forge-ip-",dir=self.path.parent)
        try:
            with os.fdopen(fd,"w") as out:
                json.dump({"checked":checked,"feed":json.loads(raw)},out)
                out.flush();os.fsync(out.fileno())
            os.replace(tmp,self.path)
        finally:Path(tmp).unlink(missing_ok=True)
        self.snapshot=(nets,checked)

    async def start(self):
        await asyncio.to_thread(self._load)
        self.task=asyncio.create_task(self._loop())

    async def _loop(self):
        while True:
            try:await asyncio.to_thread(self._update)
            except (OSError,ValueError,TypeError):
                _LOG.warning("HA MCP Forge: ChatGPT network list refresh failed. Cached valid list retained.")
                await asyncio.sleep(300)
            else:await asyncio.sleep(REFRESH)

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task,return_exceptions=True)
            self.task=None

    def allowed(self,provider,value):
        addr=peer(value)
        if addr is None:return False
        if provider=="chatgpt":
            nets,checked=self.snapshot
            if not 0<=time.time()-checked<=MAX_AGE:return False
        elif provider=="claude":nets=CLAUDE
        else:return False
        return any(addr.version==net.version and addr in net for net in nets)

    def status(self):
        nets,checked=self.snapshot
        return {"chatgpt_ready":bool(nets) and 0<=time.time()-checked<=MAX_AGE,"chatgpt_checked":int(checked),
                "chatgpt_count":len(nets),"claude_ready":True,"claude_count":len(CLAUDE),"claude_verified_date":CLAUDE_VERIFIED_DATE}

    def list_networks(self,provider):
        if provider not in {"chatgpt","claude"}:raise ValueError("Unknown provider")
        nets,checked=self.snapshot
        values=nets if provider=="chatgpt" else CLAUDE
        return {"provider":provider,"networks":[str(n) for n in sorted(values,key=lambda n:(n.version,int(n.network_address),n.prefixlen))],
                "ready":bool(nets) and 0<=time.time()-checked<=MAX_AGE if provider=="chatgpt" else True,
                "checked":int(checked) if provider=="chatgpt" else None,"verified_date":CLAUDE_VERIFIED_DATE if provider=="claude" else None}
