# Understanding HA MCP Forge: connections and endpoints

English · [Deutsch](connections-de.md) · [Home](README.en.md)

HA MCP Forge is the MCP server. Your AI assistant connects to HA MCP Forge; HA MCP Forge uses Home Assistant's existing internal APIs. The HA Core MCP server is not required.

Each assistant has a separately managed connection, credential, pause control and read/write mode. Shared approval rules continue to apply.

## Which address do I need?

Always copy your actual address from **HA MCP Forge → Setup**. These are illustrative examples only.

| Connection | Example | Purpose |
|---|---|---|
| MCP over Home Assistant HTTPS | `https://ha.example/api/ha_mcp_forge/mcp` | HTTPS-capable AI clients with OAuth. Uses the existing HTTPS route to HA. |
| Local MCP | `http://127.0.0.1:8485/mcp` | On the same Home Assistant network environment, using a separate local bearer key. Configurable port. Never expose to the Internet. |
| Optional private LAN MCP | `http://<local-IP>:<LAN-port>/mcp` | Explicitly enabled for compatible private LAN clients, separate LAN key. Unencrypted; restricted subnet. |
| HA MCP Forge administration | `https://ha.example/ha-mcp-forge` | HA administrator sidebar, not an MCP endpoint. |

Cloud AI clients need a reachable HTTPS endpoint. A purely local connection does not require public access. Private HTTP access requires the configured bind address, subnet and separate key. Do not ignore TLS certificate errors.

On Docker host networking, use the actual reachable host address for explicitly enabled LAN access. In bridge networking, bind to the container's address, publish the chosen port and check the allowed source network as seen by HA. HAOS apps have separate network namespaces. Prefer a reachable HTTPS address; never expose loopback HTTP to the Internet. mDNS does not publish ports.

## OAuth behind the scenes

A compatible client discovers the required OAuth endpoints from the MCP resource. The MCP address is the only address you normally enter.

| Integration endpoint | Purpose |
|---|---|
| `/api/ha_mcp_forge/mcp` | MCP Streamable HTTP, initialization, tools and calls |
| `/.well-known/oauth-protected-resource/api/ha_mcp_forge/mcp` | Protected resource and its authorization server |
| `/.well-known/oauth-authorization-server/api/ha_mcp_forge` | OAuth authorization server metadata |
| `/api/ha_mcp_forge/oauth/register` | Client registration with approved redirect URI |
| `/api/ha_mcp_forge/oauth/authorize` | Browser sign-in for a valid authorization request, not a standalone home page |
| `/api/ha_mcp_forge/oauth/token` | Client token exchange and refresh |

Use the advertised server metadata. Add only exact redirect URIs supplied by additional compatible clients under **HA MCP Forge → Clients → Advanced OAuth settings**.

## Provider-specific source IP protection

The [official ChatGPT connector ranges](https://developers.openai.com/api/docs/guides/ip-addresses) are refreshed automatically. Claude uses its [published connector ranges](https://platform.claude.com/docs/en/api/ip-addresses). The validated callback identifies the provider profile. Registration, token exchange, refresh and MCP calls must come from that profile's source networks. Browser sign-in remains accessible independently. OAuth is always required.

Other AI clients are initially bound to their registration IP. Under **Clients**, administrators can allow exact addresses and CIDR ranges for each client. The local and private LAN connections remain separate. Update the client's networks or register again if its IP changes.

Configure only genuinely trusted reverse proxies in Home Assistant and ensure the original source address is forwarded correctly. Do not retain firewall rules that block other allowed providers. If the OpenAI feed fails, the last valid list is retained for up to seven days. Without a valid list, ChatGPT is blocked. Claude and local access are unaffected.

## Multiple Home Assistant instances: server identity protection

You can choose the server ID during setup or change it in the connection settings. Changing it locks external access and revokes existing OAuth sessions and local keys; reconnect your clients afterward. A server ID identifies a HA MCP Forge instance, not a password or DNS hostname. Every MCP tool call must include that exact value in `target_server`; missing or mismatched IDs are rejected. This helps prevent accidental changes to the wrong server.

Name each AI connection clearly and include the correct ID in the project instructions:

> For every HA task in this project, use only HA MCP Forge with server ID `home`. Set `target_server` exactly to `home` for every tool call. Do not execute against any other server or mismatched ID.

Use a distinct ID for a second instance, e.g. `holiday_home`. The ID is additional mistake protection, not a substitute for OAuth, independent credentials and permissions. Copy the actual instruction from HA MCP Forge → Setup.

- [Setup and usage](forge-user-guide-en.md)
- [Client-specific instructions](clients/index-en.md)
- [External logs and image sources](host-extension-en.md)
