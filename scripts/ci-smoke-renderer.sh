#!/usr/bin/env bash
# Build the actual HAOS/Container package with the same restrictive permissions
# as a root-managed archive extraction, then validate the real IPC startup.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "$0")/.." && pwd)"
STAGE="$(mktemp -d)"
CONTAINER="forge-renderer-ci-${GITHUB_RUN_ID:-$$}-${GITHUB_RUN_ATTEMPT:-1}"
IMAGE="forge-renderer-ci:local"
cleanup() {
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  sudo rm -rf -- "$STAGE"
}
trap cleanup EXIT
(umask 077; python3 "$ROOT/scripts/build-haos-renderer.py" "$STAGE/source" --source "$ROOT")
test "$(stat -c '%a' "$STAGE/source/ha_mcp_forge_dashboard_renderer/host_extension.py")" = 600
docker build --pull --no-cache -t "$IMAGE" "$STAGE/source/ha_mcp_forge_dashboard_renderer"
docker run --rm --user 65534:65534 --entrypoint python "$IMAGE" -c 'from pathlib import Path; files=list(Path("/app").glob("*.py")); assert len(files)==8; [p.read_bytes() for p in files]'
sudo install -d -o root -g root -m 0700 "$STAGE/ipc"
docker run -d --name "$CONTAINER" --network none --read-only --security-opt no-new-privileges:true --security-opt "seccomp=$ROOT/host-extension/renderer-seccomp.json" \
  --cap-drop ALL --cap-add CHOWN --cap-add SETUID --cap-add SETGID --cap-add DAC_OVERRIDE \
  --tmpfs /tmp:rw,nosuid,nodev,size=256m,mode=1777 \
  --mount "type=bind,source=$STAGE/ipc,target=/share/ha_mcp_forge_renderer" "$IMAGE" >/dev/null
sudo python3 - "$STAGE/ipc" <<'PYHEALTH'
import http.client,json,socket,stat,sys,time
from pathlib import Path
root=Path(sys.argv[1])
class UnixConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX)
        self.sock.settimeout(2)
        self.sock.connect(str(root/"render.sock"))
for _ in range(50):
    try:
        secret=(root/"key").read_text().strip()
        conn=UnixConnection("renderer.local",timeout=2)
        try:
            conn.request("GET","/v1/health",headers={"Authorization":"Bearer "+secret})
            response=conn.getresponse()
            assert response.status==200
            row=json.loads(response.read(4096))
            assert row["dashboard_rendering_available"] is True and row["dashboard_extended_templates"] is True and row["dashboard_profiles"] is True and row["dashboard_private_relay"] is True and row["dashboard_security_status"]=="isolated"
        finally:conn.close()
        for p in (root,root/"key",root/"render.sock"):
            info=p.lstat()
            assert info.st_uid==65534 and not info.st_mode&0o077
        assert stat.S_ISSOCK((root/"render.sock").lstat().st_mode)
        print("PASS: actual renderer container starts without root application access, authenticated private socket and restricted key confirmed")
        break
    except (OSError,ValueError,KeyError,AssertionError,http.client.HTTPException):
        time.sleep(0.5)
else:raise SystemExit("Renderer did not become available")
PYHEALTH

# Exercise Chromium sandbox in this exact unprivileged networkless image, not only on the CI host.
docker exec -i --user 65534:65534 "$CONTAINER" python - <<'PYBROWSER'
from playwright.sync_api import sync_playwright
with sync_playwright() as pw:
    browser=pw.chromium.launch(executable_path="/usr/bin/chromium",headless=True,chromium_sandbox=True,args=["--disable-dev-shm-usage","--disable-background-networking","--no-proxy-server"],timeout=20000)
    page=browser.new_page();page.set_content("<h1>Sandbox fixture</h1>")
    assert page.locator("h1").inner_text()=="Sandbox fixture"
    from dashboard_renderer import _bounded_dom_probe,RenderError
    cdp=page.context.new_cdp_session(page)
    assert _bounded_dom_probe(cdp,"()=>42",None,1000)==42
    try:_bounded_dom_probe(cdp,"()=>{while(true){}}",None,100)
    except RenderError:pass
    else:raise AssertionError("DOM probe execution budget not enforced")
    assert _bounded_dom_probe(cdp,"()=>43",None,1000)==43
    browser.close()
PYBROWSER
# Networkless container must not reach a synthetic network address.
docker exec --user 65534:65534 "$CONTAINER" python -c 'import socket; s=socket.socket(); s.settimeout(1); assert s.connect_ex(("192.0.2.1",443)) != 0'
# Exercise the exact Unix-to-loopback transport inside the networkless image.
sudo python3 - "$STAGE/ipc" "$CONTAINER" <<'PYRELAY'
import http.server,os,socket,socketserver,subprocess,sys,threading
from pathlib import Path
root=Path(sys.argv[1]);name="relay-"+"c"*32+".sock";path=root/name
class Server(socketserver.UnixStreamServer): pass
class Handle(http.server.BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):
        body=b"private-relay-fixture"
        self.send_response(200);self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
with Server(str(path),Handle) as server:
    os.chown(path,65534,65534);os.chmod(path,0o600)
    worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
    try:
        code='from renderer_loopback import loopback_relay; from urllib.request import build_opener,ProxyHandler; context=loopback_relay("'+name+'"); origin=context.__enter__(); assert build_opener(ProxyHandler({})).open(origin,timeout=5).read()==b"private-relay-fixture"; context.__exit__(None,None,None)'
        subprocess.run(["docker","exec","--user","65534:65534",sys.argv[2],"python","-c",code],check=True)
    finally:server.shutdown();worker.join();path.unlink()
print("PASS: actual networkless container can reach only its private per-capture relay")
PYRELAY
# Verify actual Docker security settings and kernel restrictions, not labels.
docker inspect "$CONTAINER" | python3 -c 'import json,sys; c=json.load(sys.stdin)[0]["HostConfig"]; assert c["NetworkMode"]=="none" and c["ReadonlyRootfs"] and not c["Privileged"] and not c.get("PortBindings"); assert "ALL" in c["CapDrop"]; assert "SYS_ADMIN" not in (c["CapAdd"] or []); assert any("no-new-privileges" in x for x in c["SecurityOpt"])'
docker exec -i --user 65534:65534 "$CONTAINER" python - <<'PYKERNEL'
import socket,errno
for family,kind in ((38,socket.SOCK_SEQPACKET),(40,socket.SOCK_STREAM)):
    try:
        s=socket.socket(family,kind)
    except OSError as e:
        assert e.errno in {errno.EPERM,errno.EACCES,errno.EAFNOSUPPORT,errno.EPROTONOSUPPORT}
    else:
        s.close();raise AssertionError("Unexpected kernel socket family available")
with open("/proc/self/status") as status:
    rows=dict(line.split(":",1) for line in status if ":" in line)
assert int(rows["CapEff"].strip(),16)==0 and rows["NoNewPrivs"].strip()=="1"
print("PASS: effective unprivileged process and restricted kernel socket families")
PYKERNEL
