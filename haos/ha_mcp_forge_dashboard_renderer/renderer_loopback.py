"""Loopback-only tunnel to the exact private per-capture Unix relay."""
from __future__ import annotations
from contextlib import contextmanager
import os, re, selectors, socket, socketserver, stat, threading
from pathlib import Path
IPC_ROOT = Path("/share/ha_mcp_forge_renderer")

class Tunnel(socketserver.ThreadingTCPServer):
    daemon_threads=True
    allow_reuse_address=False
    def __init__(self,path):
        self.path=path
        self.slots=threading.BoundedSemaphore(24)
        super().__init__(("127.0.0.1",0),Forward)
    def process_request(self,request,address):
        if not self.slots.acquire(False):
            self.shutdown_request(request);return
        try:super().process_request(request,address)
        except BaseException:self.slots.release();raise
    def process_request_thread(self,request,address):
        try:super().process_request_thread(request,address)
        finally:self.slots.release()

class Forward(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as upstream:
                upstream.settimeout(15);upstream.connect(str(self.server.path))
                self.request.settimeout(15)
                with selectors.DefaultSelector() as selector:
                    selector.register(self.request,selectors.EVENT_READ,upstream)
                    selector.register(upstream,selectors.EVENT_READ,self.request)
                    while True:
                        events=selector.select(22)
                        if not events:return
                        for event,_ in events:
                            data=event.fileobj.recv(65536)
                            if not data:return
                            event.data.sendall(data)
        except (OSError,ValueError):return

@contextmanager
def loopback_relay(name):
    if not isinstance(name,str) or not re.fullmatch(r"relay-[a-f0-9]{32}\.sock",name):
        raise ValueError("Invalid private relay reference")
    root=IPC_ROOT
    info=root.lstat();path=root/name;endpoint=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode&0o077 or not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_mode&0o077 or endpoint.st_uid!=os.getuid():
        raise ValueError("Invalid private relay endpoint")
    with Tunnel(path) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:server.shutdown();thread.join(2)
