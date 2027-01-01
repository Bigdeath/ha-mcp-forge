"""Bound the process isolation contract without granting host privileges."""
import hashlib,sys,json,importlib.util,os
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"host-extension"))
import renderer_safety as safety
profile=(ROOT/"host-extension/renderer-seccomp.json").read_bytes()
assert hashlib.sha256(profile).hexdigest()=="3e8aa57250b1af689bb04bd377d3d1b512398aebfb482ee77276b45ebd82a4a6"
rules=json.loads(profile)["syscalls"]
assert not any("socket" in rule["names"] and not rule.get("args") and rule["action"]=="SCMP_ACT_ALLOW" for rule in rules)
assert any("socket" in rule["names"] and rule.get("args")==[{"index":0,"value":38,"op":"SCMP_CMP_LT"}] for rule in rules)
with patch.object(safety,"interfaces",return_value={"lo"}),patch.object(safety.os,"unshare",side_effect=AssertionError("Unnecessary unshare")):
    safety.isolate_network()
with patch.object(safety,"interfaces",return_value={"lo","eth0"}),patch.object(safety.os,"unshare",side_effect=PermissionError):
    try:safety.isolate_network()
    except PermissionError:pass
    else:raise AssertionError("Network isolation did not fail closed")
with patch.object(safety,"has_broad_share",return_value=False):
    safety.isolate_shared_files(Path("/private"))
# An AppArmor fallback is accepted only with the exact enforcing app profile,
# denied parent listing and sibling read, and a usable private IPC directory.
ipc=Path("/share/ha_mcp_forge_renderer")
def list_checked(path):
    if path==ipc.parent:raise PermissionError("fixture denied")
    if path==ipc:return iter(())
    raise AssertionError("Unexpected listing")
for profile_name,expected in (("local_ha_mcp_forge_dashboard_renderer (enforce)",True),("abc123ff_ha_mcp_forge_dashboard_renderer (enforce)",True),("docker-default (enforce)",False),("local_ha_mcp_forge_dashboard_renderer (complain)",False),("unconfined",False)):
    with patch.object(Path,"read_text",return_value=profile_name),patch.object(Path,"iterdir",list_checked),patch.object(Path,"open",side_effect=PermissionError):
        assert safety.apparmor_share_isolated(ipc)==expected
        assert not safety.apparmor_share_isolated(Path("/share/other"))
with patch.object(Path,"read_text",return_value="local_ha_mcp_forge_dashboard_renderer (enforce)"),patch.object(Path,"iterdir",return_value=iter(())):
    assert not safety.apparmor_share_isolated(ipc)
with patch.object(Path,"read_text",return_value="local_ha_mcp_forge_dashboard_renderer (enforce)"),patch.object(Path,"iterdir",list_checked),patch.object(Path,"open"):
    assert not safety.apparmor_share_isolated(ipc)  # a readable sibling must fail
with patch.object(safety,"has_broad_share",return_value=True),patch.object(safety,"apparmor_share_isolated",return_value=True),patch.object(safety.ctypes,"CDLL",side_effect=AssertionError("Landlock should not be needed")):
    safety.isolate_shared_files(ipc)
app_profile=(ROOT/"haos/ha_mcp_forge_dashboard_renderer/apparmor.txt").read_text()
assert "profile ha_mcp_forge_dashboard_renderer flags=(attach_disconnected,mediate_deleted)" in app_profile
assert "file," not in app_profile and "complain" not in app_profile and "unconfined" not in app_profile
assert "/share/ha_mcp_forge_renderer/{,**} rwk," in app_profile and "deny /share/ r," in app_profile
assert "/share/**" not in app_profile and "deny /run/{,**} rwklmx," in app_profile and "deny /config/{,**} rwklmx," in app_profile
compose=(ROOT/"host-extension/compose-renderer.yaml").read_text()
assert 'network_mode: "none"' in compose and "no-new-privileges:true" in compose and "seccomp=./renderer-seccomp.json" in compose and "SYS_ADMIN" not in compose
boot_path=ROOT/"haos/ha_mcp_forge_dashboard_renderer/start.py"
boot=boot_path.read_text()
assert boot.index("os.setuid(UID)")<boot.index('exec_stage("--isolate"')
assert "SUPERVISOR_TOKEN" in boot
assert "chromium_sandbox=True" in (ROOT/"host-extension/dashboard_renderer.py").read_text()
spec=importlib.util.spec_from_file_location("renderer_start_fixture",boot_path)
startup=importlib.util.module_from_spec(spec);spec.loader.exec_module(startup)
key="a"*64
with patch.dict(os.environ,{"SUPERVISOR_TOKEN":"synthetic-test-secret","HASSIO_TOKEN":"synthetic-other-secret"},clear=False),patch.object(startup.os,"execve") as reexec:
    startup.exec_stage("--isolate",key,enabled=False,status="unverified")
    argv,env=reexec.call_args.args[1:]
    assert argv[-1]=="--isolate" and env["FORGE_RENDERER_ENABLED"]=="0"
    assert env["FORGE_HOST_EXTENSION_KEY"]==key and not {"SUPERVISOR_TOKEN","HASSIO_TOKEN","HOMEASSISTANT_TOKEN"}&env.keys()
    assert all("synthetic-test-secret" not in v and "synthetic-other-secret" not in v for v in env.values())
    try:startup.exec_stage("--unsafe",key,enabled=True,status="isolated")
    except ValueError:pass
    else:raise AssertionError("Arbitrary stage accepted")
for net_error,file_error,enabled,status in ((None,None,True,"isolated"),(PermissionError(13,"fixture"),None,False,"network_isolation_unavailable"),(None,PermissionError(13,"fixture"),False,"file_isolation_unavailable")):
    with patch.dict(os.environ,{"FORGE_HOST_EXTENSION_KEY":key},clear=True),patch.object(startup,"require_unprivileged"),patch.object(safety,"isolate_network",side_effect=net_error) as net,patch.object(safety,"isolate_shared_files",side_effect=file_error) as fs,patch.object(startup,"exec_stage") as stage:
        startup.isolate_process();net.assert_called_once();stage.assert_called_once_with("--serve",key,enabled=enabled,status=status)
        if net_error:fs.assert_not_called()
        else:fs.assert_called_once_with(startup.ROOT)
with patch.dict(os.environ,{},clear=True),patch.object(os,"getuid",return_value=0):
    try:startup.require_unprivileged()
    except RuntimeError:pass
    else:raise AssertionError("Root startup accepted")
print("PASS: clean unprivileged exec before namespace setup, fail-closed barriers, no secret inheritance, mandatory Chromium sandbox")
