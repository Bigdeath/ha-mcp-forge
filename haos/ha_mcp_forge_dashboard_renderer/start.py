"""Private same-host renderer socket. No TCP listener, HA admin or Supervisor token."""
import os
from pathlib import Path
import secrets
import socket
import stat
import sys

ROOT=Path("/share/ha_mcp_forge_renderer")
UID=65534
def main():
    # Core and this app share only the fixed IPC directory; refuse symlinks.
    ROOT.mkdir(mode=0o700,parents=False,exist_ok=True)
    st=ROOT.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0,UID) or st.st_mode&0o077:
        raise RuntimeError("Unsafe renderer directory")
    os.chown(ROOT,UID,UID,follow_symlinks=False)
    key=ROOT/"key"
    if not key.exists():
        fd=os.open(key,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"w") as f:
            f.write(secrets.token_hex(32)+"\n");f.flush();os.fchown(f.fileno(),UID,UID)
    fd=os.open(key,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"r") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=UID or info.st_mode&0o077 or info.st_size>80:raise RuntimeError("Unsafe renderer key")
        value=f.read(81).strip()
    if len(value)!=64 or any(c not in "0123456789abcdef" for c in value):raise RuntimeError("Unsafe renderer key")
    endpoint=ROOT/"render.sock"
    if endpoint.exists() or endpoint.is_symlink():
        previous=endpoint.lstat()
        if not stat.S_ISSOCK(previous.st_mode) or previous.st_uid!=UID:raise RuntimeError("Unsafe renderer socket")
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            try:probe.connect(str(endpoint))
            except ConnectionRefusedError:pass
            else:raise RuntimeError("Another dashboard renderer is already running")
        endpoint.unlink()
    # Drop every elevated group/credential before namespace setup. Linux resets
    # dumpability on setuid; a normal exec as the new UID gives /proc/self/*_map
    # its correct owner again. No Supervisor environment survives this exec.
    os.umask(0o077);os.setgroups([]);os.setgid(UID);os.setuid(UID)
    exec_stage("--isolate",value,enabled=False,status="unverified")

def exec_stage(stage,key,*,enabled,status):
    if stage not in ("--isolate","--serve"):raise ValueError("Invalid renderer startup stage")
    clean={"FORGE_HOST_EXTENSION_KEY":key,"FORGE_RENDER_HA_ORIGIN":"http://127.0.0.1",
           "FORGE_RENDERER_ENABLED":"1" if enabled else "0","FORGE_RENDER_LOCAL_IPC":"1",
           "FORGE_RENDER_SECURITY_STATUS":status,"PATH":"/usr/local/forge-venv/bin:/usr/local/bin:/usr/bin:/bin",
           "HOME":"/tmp","LANG":"C.UTF-8","PYTHONUNBUFFERED":"1","PYTHONDONTWRITEBYTECODE":"1",
           "FORGE_CHROMIUM_PATH":"/usr/bin/chromium"}
    os.execve(sys.executable,[sys.executable,"/app/start.py",stage],clean)

def require_unprivileged():
    if (os.getuid(),os.geteuid(),os.getgid(),os.getegid())!=(UID,UID,UID,UID) or os.getgroups():
        raise RuntimeError("Renderer must run unprivileged")
    if any(name in os.environ for name in ("SUPERVISOR_TOKEN","HASSIO_TOKEN","HOMEASSISTANT_TOKEN")):raise RuntimeError("Unexpected inherited credentials")

def isolate_process():
    require_unprivileged()
    key=os.environ["FORGE_HOST_EXTENSION_KEY"]
    if len(key)!=64 or any(c not in "0123456789abcdef" for c in key):raise RuntimeError("Unsafe renderer key")
    from renderer_safety import isolate_network,isolate_shared_files
    enabled=False
    try:isolate_network()
    except (OSError,RuntimeError,AttributeError) as exc:
        status="network_isolation_unavailable"
        print(f"Forge renderer {status}: {type(exc).__name__} errno={getattr(exc,'errno',None)}",flush=True)
    else:
        try:isolate_shared_files(ROOT)
        except (OSError,RuntimeError,AttributeError) as exc:
            status="file_isolation_unavailable"
            print(f"Forge renderer {status}: {type(exc).__name__} errno={getattr(exc,'errno',None)}",flush=True)
        else:status="isolated";enabled=True
    # The namespace and file-security restrictions survive the second exec.
    exec_stage("--serve",key,enabled=enabled,status=status)

def serve():
    require_unprivileged()
    # Prefer Core/Recorder and other household services under CPU contention.
    # This applies to both app and container; no privileges or hard CPU cap.
    try:os.nice(5)
    except OSError:pass
    endpoint=ROOT/"render.sock"
    if os.environ.get("FORGE_RENDERER_ENABLED")=="1":
        from dashboard_renderer import sandbox_self_test
        if not sandbox_self_test():os.environ.update(FORGE_RENDERER_ENABLED="0",FORGE_RENDER_SECURITY_STATUS="sandbox_unavailable")
    import uvicorn
    listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    try:
        listener.bind(str(endpoint));os.chmod(endpoint,0o600,follow_symlinks=False);listener.listen(32)
        uvicorn.Server(uvicorn.Config("host_extension:app",access_log=False)).run(sockets=[listener])
    finally:listener.close()
if __name__=="__main__":
    if sys.argv[1:]==["--serve"]:serve()
    elif sys.argv[1:]==["--isolate"]:isolate_process()
    elif not sys.argv[1:]:main()
    else:raise SystemExit(2)
