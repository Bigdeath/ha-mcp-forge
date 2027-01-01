# Connecting HA MCP Forge: Choose your network address

[Deutsch](remote-access-de.md) · [Home](README.en.md)

Start with your existing Home Assistant setup. Copy the actual MCP URL from **HA MCP Forge → Setup**. All URLs in this guide are examples.

| Your situation | Guide |
| --- | --- |
| My AI runs at home. | [On your home network](#on-your-home-network) |
| I want to expose **only HA MCP Forge**, not Home Assistant. | [Expose only HA MCP Forge](#expose-only-ha-mcp-forge) |
| I use HTTPS through a reverse proxy. | [Nginx Proxy Manager](#nginx-proxy-manager) |
| I have a FRITZ!Box with MyFRITZ or dynamic DNS. | [MyFRITZ and dynamic DNS](#myfritz-and-dynamic-dns) |
| I use Home Assistant Link. | [Home Assistant Link](#home-assistant-link-nabu-casa) |

Cloud AI assistants run outside your home network. Local hostnames and private IP addresses are therefore insufficient. Use a reachable HTTPS endpoint with a valid certificate; do not expose an unencrypted MCP endpoint to the internet.

## On your home network

1. Open HA MCP Forge → Setup and inspect the available address. Prefer trusted HTTPS reachable by your local client.
2. If your local client supports HTTP only, explicitly enable LAN access in Settings, choose the internal bind address and allowed private subnet, and use the separate LAN key for Bearer authentication. Your client must support this authentication.
3. A client on the same Home Assistant network environment may use the displayed authenticated loopback address instead.
4. Ask your AI to read a device or entity state.

Never forward the LAN or loopback port through your router.

## Nginx Proxy Manager

If your Home Assistant HTTPS connection already works through Nginx Proxy Manager (NPM), use it for HA MCP Forge.

For a new setup:

1. Ensure your domain name resolves to your reachable internet connection.
2. Open NPM → Proxy Hosts → Add Proxy Host. Enter the domain name and your actual internal Home Assistant hostname and port (by default 80 on new Home Assistant OS installations since 2026.8, typically 8123 on Home Assistant Container), using the correct HTTP or HTTPS scheme.
3. Enable WebSocket support for Home Assistant. In SSL settings, use a certificate valid for the domain name and redirect HTTP to HTTPS.
4. Configure the external HTTPS URL in Home Assistant under Settings → System → Network. Trust only your actual reverse proxy address, following the [HA HTTP documentation](https://www.home-assistant.io/integrations/http/#reverse-proxies).
5. Preserve the MCP and OAuth paths under `/api/ha_mcp_forge/` and their `/.well-known/` discovery paths. Do not rewrite these paths or add an incompatible HTTP Basic authentication gate.
6. [Verify your MCP URL](#check-the-connection), enable external access in HA MCP Forge, and connect your AI.

A reverse proxy does not replace authentication. For a first remote setup, follow the [Home Assistant remote access guide](https://www.home-assistant.io/docs/configuration/remote/) and limit router exposure to the necessary HTTPS connection.

## Expose only HA MCP Forge

If you want to use ChatGPT or Claude but keep your Home Assistant interface, dashboards and general API private, use a dedicated HTTPS hostname such as `https://forge.example.org`. Forward only the routes HA MCP Forge needs; the proxy denies everything else. Your internal HA address remains unchanged.

### Example with Nginx Proxy Manager (NPM)

1. Create a dedicated subdomain pointing to your reachable connection or reverse proxy. Forward only the necessary HTTPS connection to the proxy, not the HA, LAN or loopback ports.
2. Create a **new Proxy Host** in NPM for this subdomain, pointing to your actual internal Home Assistant hostname and port. Set up a valid certificate, using a **DNS Challenge** or a separately renewed certificate. HTTP challenges can no longer work with the path restriction below. Enable **Force SSL**. Do not configure Custom Locations.
3. Open this proxy host's **Advanced** tab and paste the following exactly:

```nginx
if ($request_uri !~ "^(/api/ha_mcp_forge/(mcp|oauth/(register|authorize|token)|connection-check)|/[.]well-known/oauth-protected-resource/api/ha_mcp_forge/mcp|/[.]well-known/oauth-authorization-server/api/ha_mcp_forge)([?].*)?$") {
    return 404;
}
```

4. Save the settings. Only HA MCP Forge requests, sign-in and the connection check are allowed. The HA home page and normal HA API are not forwarded. Do not add Basic Auth or URL rewriting to this hostname.
5. Make sure Home Assistant trusts only your actual reverse proxy ([Home Assistant: Reverse Proxies](https://www.home-assistant.io/integrations/http/#reverse-proxies)), and that the proxy forwards the real client IP.
6. Open **HA MCP Forge → Setup → Change connection settings** and enter the new HTTPS hostname. The general Home Assistant external URL does not need to change. Reconnect any existing HA MCP Forge access that is moved to the new address. Keep external access locked until you verify the restrictions.

### Verify before enabling access

Use a browser outside your home network, for example your phone with Wi-Fi turned off:

| Example address | Expected result |
| --- | --- |
| `https://forge.example.org/` | 404, no HA login |
| `https://forge.example.org/ha-mcp-forge` | 404, no HA MCP Forge administration |
| `https://forge.example.org/api/states` | 404, no normal HA API |
| `https://forge.example.org/api/websocket` | 404, no normal HA WebSocket |

Then select **Test HTTPS connection** in HA MCP Forge. When every blocked address returns 404 and the HA MCP Forge connection check succeeds, enable external access and connect your AI assistant. If the check fails from within your home network, verify reachability from outside first.

This example uses [NPM configuration](https://nginxproxymanager.com/advanced-config/) and the [NGINX path check](https://nginx.org/en/docs/http/ngx_http_rewrite_module.html). The exact allowed endpoints are listed in the [connection reference](connections-en.md).

## MyFRITZ and dynamic DNS

MyFRITZ or dynamic DNS provides a name for your internet connection. It does not by itself enable or encrypt Home Assistant access.

1. Check that the router has suitable internet reachability (public IPv4 or compatible IPv6). CG-NAT can prevent direct inbound connections.
2. Set up secure HTTPS access to Home Assistant with a certificate valid for the exact MyFRITZ or other dynamic hostname. NPM is one option; an existing secure HTTPS configuration also works if reachable by the AI client.
3. Configure that external HTTPS URL in Home Assistant under Settings → System → Network. Check the resulting MCP address in HA MCP Forge.
4. [Verify the connection](#check-the-connection).

Do not expose the FRITZ!Box administration UI or an unencrypted HA port to your AI. If inbound connections are unavailable, consider a secure remote access option such as Home Assistant Link.

## Home Assistant Link (Nabu Casa)

Home Assistant Link (formerly Home Assistant Cloud) gives Home Assistant an encrypted remote URL. See the [official remote access explanation](https://support.nabucasa.com/hc/en-us/articles/26469707849629-About-Home-Assistant-remote-access).

1. Enable remote access in Home Assistant Link.
2. In Settings → System → Network, check that the external URL uses the Link connection.
3. Open HA MCP Forge → Setup. Check that the displayed HTTPS MCP URL uses this address.
4. Check remote MCP and OAuth discovery and complete sign-in from the AI assistant.

> [!IMPORTANT]
> End-to-end compatibility between HA MCP Forge and the actual Home Assistant Link service has not yet been verified. This is the intended test procedure, not a confirmed compatibility promise. If discovery or sign-in fails, use a verified HTTPS connection rather than weakening security settings.


## Check the connection

- Select **Test HTTPS connection** in Setup. A short-lived challenge verifies the route to this installation while external MCP access remains locked. Split DNS or lack of NAT loopback may prevent the check from HA; also verify from the actual AI client.

- The MCP endpoint should look like `https://ha.example.org/api/ha_mcp_forge/mcp` when using the integration.
- Check that the client reaches the HTTPS host and OAuth metadata. An unauthenticated MCP request may ask you to authenticate. An HTML 404 page, unrelated login page, or invalid certificate indicates a connection problem.
- Copy the complete MCP path from Setup, not the Home Assistant home page or the administration panel address.
- Name each AI connection clearly. Use the server ID to prevent accidental calls to a different instance.

Next: [Connect your AI assistant](clients/index-en.md) · [Connections and endpoints](connections-en.md)
