# Connect ChatGPT to HA MCP Forge

[Deutsch](chatgpt.md) · [AI assistants](index-en.md)

You need a ChatGPT account with custom MCP servers enabled and an HTTPS URL reachable by the ChatGPT service. If your installation is local-only, choose a [remote access method](../remote-access-en.md) first.

## 1. Prepare Home Assistant

Open **HA MCP Forge → Setup → AI connections**. Add a connection (HTTPS · OAuth, ChatGPT provider), copy the complete HTTPS MCP address and reveal its individual sign-in password. Enable external access. Keep the password private.

## 2. Configure ChatGPT

Open [ChatGPT Plugins](https://chatgpt.com/plugins), click the plus button, and select **Add custom MCP server**. Availability and labels can vary by account.

| Field | What to enter or select |
| --- | --- |
| Name | HA MCP Forge – e.g. My Home |
| Description | Manage Home Assistant |
| Connection | Public HTTPS endpoint / Server URL |
| MCP server URL | The complete copied MCP endpoint, e.g. `https://ha.example.org/api/ha_mcp_forge/mcp` |
| Authentication | **OAuth** |
| Advanced OAuth settings → Client registration → Registration method | **Dynamic Client Registration (DCR)** |
| Client ID and client secret | Leave empty if DCR shows these optional fields |

After choosing **OAuth**, expand **Advanced OAuth settings**. The **Client registration** section opens. Check the **Registration method**: it must be **Dynamic Client Registration (DCR)**. Leave the detected OAuth endpoints unchanged. DCR allows ChatGPT to register its own client ID automatically. Do not select CIMD, manually registered client credentials or an API key for this connection. HA MCP Forge supports DCR and PKCE for this flow. OpenAI Secure MCP Tunnel is a separate connection option and has not yet been verified with HA MCP Forge.

Read and accept the connection warning if you trust your server, then select **Create as plugin**. When the sign-in page opens, use the **OAuth login password**, not your Home Assistant password. Review the client you are authorizing.

<p align="center"><img src="../brand/forge-oauth-en.png" alt="HA MCP Forge sign-in" width="600"></p>

## 3. Test your AI assistant

Start a chat, select the plugin (for example via the @ menu), and ask your AI: “Which rooms are configured in my Home Assistant?”

If you have more than one HA system, copy the server ID project instruction from Setup so the assistant can target the correct system.

If you cannot connect, check the URL, external access setting, OAuth choice and custom MCP availability. [Official OpenAI setup guide](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) · [Connection and authentication documentation](https://developers.openai.com/plugins/deploy/connect-chatgpt)

## 4. Refresh tools

When HA MCP Forge gains new MCP tools, open **Plugins → Manage** in ChatGPT, select the connection, and refresh its tool catalogue. Text or performance fixes do not need a new sign-in. A changed MCP address may require creating a new connection; renew its credential first in HA MCP Forge.
