"""Linux process containment for the optional, unprivileged renderer.

Container installs use Docker's network=none and a single private bind mount.
On an app-managed network, enter a private user/network namespace without
requesting host privileges. A broad /share mount additionally needs verified
Landlock or the enforced app-specific AppArmor allowlist.
Failure disables capture; it never falls back to unrestricted networking.
"""
from __future__ import annotations
import ctypes, fcntl, os, platform, re, socket, struct
from pathlib import Path

def interfaces():
    return {line.split(":",1)[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:] if ":" in line}

def has_broad_share():
    try:return any(line.split()[4]=="/share" for line in Path("/proc/self/mountinfo").read_text().splitlines())
    except (OSError,IndexError):return True

def _drop_namespace_caps():
    class Header(ctypes.Structure):
        _fields_=[("version",ctypes.c_uint32),("pid",ctypes.c_int)]
    class Data(ctypes.Structure):
        _fields_=[("effective",ctypes.c_uint32),("permitted",ctypes.c_uint32),("inheritable",ctypes.c_uint32)]
    libc=ctypes.CDLL(None,use_errno=True)
    if libc.capset(ctypes.byref(Header(0x20080522,0)),ctypes.byref((Data*2)()))!=0:raise OSError(ctypes.get_errno(),"Cannot drop local namespace capabilities")
    if libc.prctl(38,1,0,0,0)!=0:raise OSError(ctypes.get_errno(),"Cannot set no-new-privileges")

def isolate_network():
    if interfaces()!={"lo"}:
        uid,gid=os.getuid(),os.getgid()
        # The namespace grants only namespaced capabilities, never host caps.
        os.unshare(os.CLONE_NEWUSER)
        Path("/proc/self/setgroups").write_text("deny")
        Path("/proc/self/uid_map").write_text(f"{uid} {uid} 1\n")
        Path("/proc/self/gid_map").write_text(f"{gid} {gid} 1\n")
        os.unshare(os.CLONE_NEWNET)
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as fd:
            flags=struct.unpack("16sh",fcntl.ioctl(fd,0x8913,struct.pack("16sh",b"lo",0))[:18])[1]
            fcntl.ioctl(fd,0x8914,struct.pack("16sh",b"lo",flags|1))
        _drop_namespace_caps()
    if interfaces()!={"lo"}:raise RuntimeError("Renderer network isolation unavailable")
    # Verify loopback within the actual namespace is usable, no network probe.
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as test:test.bind(("127.0.0.1",0))

def apparmor_share_isolated(ipc):
    """Verify the shipped HAOS profile is enforcing the private share boundary."""
    ipc=Path(ipc)
    if ipc!=Path("/share/ha_mcp_forge_renderer"):return False
    try:
        profile=Path("/proc/self/attr/current").read_text().strip()
        if not re.fullmatch(r"(?:local|[0-9a-f]{8})_ha_mcp_forge_dashboard_renderer \(enforce\)",profile):return False
        try:list(ipc.parent.iterdir())
        except PermissionError:pass
        else:return False
        # Optional harmless sibling canary for real HAOS acceptance tests.
        try:
            with (ipc.parent/"forge-renderer-deny-test").open("rb"):pass
        except (PermissionError,FileNotFoundError):pass
        else:return False
        list(ipc.iterdir())  # Positive proof that the approved directory works.
        return True
    except (OSError,ValueError):return False

def isolate_shared_files(ipc):
    if not has_broad_share():return
    # HAOS may not load Landlock. Its own enforced AppArmor profile provides
    # an independent kernel-level allowlist for the same private IPC boundary.
    if apparmor_share_isolated(ipc):
        print("Forge renderer shared directory isolated via enforced AppArmor profile",flush=True)
        return
    if platform.machine() not in {"x86_64","aarch64"}:raise RuntimeError("Unsupported Landlock architecture")
    libc=ctypes.CDLL(None,use_errno=True);syscall=libc.syscall;syscall.restype=ctypes.c_long
    abi=syscall(444,None,0,1)
    if abi<3:raise RuntimeError("Private shared-files isolation unavailable")
    # ABI 3 includes refer and truncate controls. ABI 5 adds device ioctl control.
    EXEC=1;WRITE=2;READ=4;LIST=8
    REMOVE_DIR=16;REMOVE_FILE=32;MAKE_DIR=128;MAKE_REG=256;MAKE_SOCK=512;MAKE_FIFO=1024;MAKE_SYM=4096;REFER=8192;TRUNCATE=16384;IOCTL_DEV=32768
    handled=(1<<15)-1
    if abi>=5:handled|=IOCTL_DEV
    class Ruleset(ctypes.Structure):_fields_=[("handled_access_fs",ctypes.c_uint64)]
    class PathRule(ctypes.Structure):_pack_=1;_fields_=[("allowed_access",ctypes.c_uint64),("parent_fd",ctypes.c_int32)]
    rs=Ruleset(handled);fd=syscall(444,ctypes.byref(rs),ctypes.sizeof(rs),0)
    if fd<0:raise OSError(ctypes.get_errno(),"Cannot create file ruleset")
    try:
        read=EXEC|READ|LIST
        rw=read|WRITE|REMOVE_DIR|REMOVE_FILE|MAKE_DIR|MAKE_REG|MAKE_SOCK|MAKE_FIFO|MAKE_SYM|REFER|TRUNCATE
        # No rule for /share or /config as a whole; only the private IPC child.
        rules={str(ipc):rw,"/tmp":rw,"/dev/shm":rw,"/app":read,"/usr":read,"/opt/google/chrome":read,"/lib":read,"/lib64":read,"/bin":read,"/sbin":read,"/etc":read,"/proc":read,"/sys":read,"/var":read,"/dev":LIST,"/dev/null":READ|WRITE,"/dev/zero":READ|WRITE,"/dev/random":READ,"/dev/urandom":READ}
        for path,mask in rules.items():
            if not Path(path).exists():continue
            parent=os.open(path,os.O_PATH|os.O_CLOEXEC)
            try:
                rule=PathRule(mask,parent)
                if syscall(445,fd,1,ctypes.byref(rule),0)<0:raise OSError(ctypes.get_errno(),"Cannot add file ruleset")
            finally:os.close(parent)
        if libc.prctl(38,1,0,0,0)!=0 or syscall(446,fd,0)<0:raise OSError(ctypes.get_errno(),"Cannot enforce private file ruleset")
    finally:os.close(fd)
    # The parent directory must not be listable after applying rules.
    try:list(Path("/share").iterdir())
    except PermissionError:return
    raise RuntimeError("Broad share still accessible")
