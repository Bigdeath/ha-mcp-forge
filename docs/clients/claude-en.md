# Connect Claude to HA MCP Forge

[Deutsch](claude.md) · [AI assistants](index-en.md)

These steps are based on the [official remote MCP connector documentation](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp). End-to-end compatibility between Claude and HA MCP Forge has not yet been confirmed.

1. Under **HA MCP Forge → Setup → Set up a new AI connection**, create a connection with Claude as the provider. Copy the reachable HTTPS MCP address and enable external access.
2. In Claude's connector settings, create a custom remote MCP connector with a clear name and the complete MCP address.
3. Choose OAuth with DCR if offered. If an additional redirect URI is required, allow only its exact documented URL under **HA MCP Forge → Clients → Advanced OAuth settings**.
4. Sign in with the HA MCP Forge password and ask your AI which rooms are configured.

[Prepare your network connection](../remote-access-en.md)
