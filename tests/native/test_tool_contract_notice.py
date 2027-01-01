"""Contract notices: bounded fingerprint, persisted pending and no restart spam."""
import asyncio
import copy
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
ns=runpy.run_path(str(ROOT/"custom_components/ha_mcp_forge/tool_contract_notice.py"))
snapshot, Notice, ID=ns["snapshot"], ns["ToolContractNotice"], ns["NOTIFICATION_ID"]

def tool(name, server="home", prop="q"):
    return {"name": name, "description": "Fixture", "inputSchema": {"properties": {
        "target_server": {"enum": [server], "type": "string"}, "body": {"properties": {prop: {"type":"string"}}}}},
        "_meta": {"securitySchemes": [{"scopes":["ha:read"]}]}, "annotations": {"readOnlyHint":True}}

class Hass:
    config=SimpleNamespace(language="de")
    async def async_add_executor_job(self,fn,*args):
        return fn(*args)

async def main():
    a=snapshot("4.4.76","4.0.0",{"tools":[tool("ha_one"),tool("ha_two")]})
    assert a["tools"]==snapshot("4.4.77","4.0.0",{"tools":[tool("ha_two","other"),tool("ha_one","other")]})["tools"]
    b={**a,"release":"4.4.77"}
    c=snapshot("4.4.78","4.1.0",{"tools":[tool("ha_one",prop="new"),tool("ha_three")]})
    with tempfile.TemporaryDirectory() as root:
        hass=Hass()
        with patch("homeassistant.components.persistent_notification.async_create") as create,patch("homeassistant.components.persistent_notification.async_dismiss") as dismiss:
            n=Notice(hass,root)
            await n.observe(a);assert not n.pending and n.interface_update is None and create.call_count==0
            await n.observe(a);assert not n.pending and create.call_count==0
            await n.observe(b);assert not n.pending and create.call_count==0
            assert n.interface_update=={"from_release":"4.4.76","to_release":"4.4.77"}
            await n.observe(c);assert n.pending["added"]==["ha_three"] and n.pending["removed"]==["ha_two"] and n.pending["changed"]==["ha_one"]
            assert create.call_count==1 and create.call_args.kwargs["notification_id"]==ID
            raw=(Path(root)/"tool-contract.json").read_text();assert "Fixture" not in raw and "target_server" not in raw
            assert not ((Path(root)/"tool-contract.json").stat().st_mode & 0o077)
            n2=Notice(hass,root);await n2.observe(c)
            assert n2.pending==n.pending and n2.interface_update=={"from_release":"4.4.77","to_release":"4.4.78"} and create.call_count==1
            d={**c,"release":"4.4.79"};await n2.observe(d)
            assert n2.pending==n.pending and create.call_count==1
            try:
                await n2.acknowledge("f"*64)
                raise AssertionError("stale notice acknowledged")
            except ValueError:
                pass
            await n2.acknowledge(n2.pending["id"]);assert n2.pending is None and dismiss.call_count==1
            n3=Notice(hass,root);await n3.observe(d)
            assert not n3.pending and n3.interface_update=={"from_release":"4.4.78","to_release":"4.4.79"} and create.call_count==1
            n3.hass.config.language="en"
            await n3.observe({**d,"release":"4.4.80","contract":"4.2.0"})
            assert n3.pending and create.call_count==2 and create.call_args.kwargs["title"]=="HA MCP Forge: refresh tools"
            # Identity changes and reordered tools leave the fingerprint stable.
            assert snapshot("4.4.80","4.2.0",{"tools":[tool("ha_three","renamed"),tool("ha_one","renamed","new")]})=={**d,"release":"4.4.80","contract":"4.2.0"}
    print("PASS: actual tool definition hashes, first installation, same-schema updates, persisted acknowledgement and no restart spam")

asyncio.run(main())
