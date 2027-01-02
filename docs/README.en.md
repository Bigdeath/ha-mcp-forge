<p align="center">
  <img src="brand/forge-banner.png" alt="HA MCP Forge" width="660">
</p>

<h1 align="center">HA MCP Forge – Home Assistant with AI</h1>

<p align="center">
  <a href="../CHANGELOG.md"><img src="brand/badge-version.svg" alt="Version"></a>
  <a href="platform-acceptance.md"><img src="brand/badge-ha.svg" alt="Home Assistant"></a>
  <a href="platform-acceptance.md"><img src="brand/badge-ci.svg" alt="Tested with Home Assistant"></a>
  <a href="https://github.com/Bigdeath/ha-mcp-forge/blob/main/LICENSE"><img src="brand/badge-license.svg" alt="MIT license"></a>
</p>

<p align="center"><strong>Your smart home. Your AI. Your control.</strong><br>
Manage multiple AI connections, retrieve saved knowledge, investigate connected services and decide what changes your AI may make.</p>

<p align="center"><a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration" target="_blank" rel="noopener noreferrer"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="Open HA MCP Forge in Home Assistant and install" width="285"></a></p>

<p align="center"><a href="forge-user-guide-en.md"><strong>Step-by-step guide</strong></a> · <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration" target="_blank" rel="noopener noreferrer">Install via HACS</a></p>

<p align="center"><a href="#why-ha-mcp-forge">Benefits</a> · <a href="#how-ha-mcp-forge-compares">Comparison</a> · <a href="#installation">Installation</a> · <a href="#what-can-ha-mcp-forge-do">Features</a> · <a href="#connect-your-ai">Connect your AI</a> · <a href="remote-access-en.md">Remote access</a> · <a href="../README.md">Deutsch</a></p>

> [!NOTE]
> **A note about the project:** I started developing HA MCP Forge in August 2026. After several months of work and testing, I decided to share it publicly in a new, clean repository, keeping the existing version number without carrying over the old development history.
>
> — Bigdeath
>
> <img src="brand/forge-development-releases.png" width="240" alt="145 releases in the development repository on 2 January 2027, current version 4.5.6"><br>
> <sub>145 releases in the development repository · 2 January 2027</sub>

## Why HA MCP Forge?

For anyone who wants to use AI to manage and improve their smart home over time, not just control their devices.

<table class="forge-benefits"><tbody>
<tr><td width="50%" valign="top"><strong>🧠 Knowledge that stays</strong><br>Save decisions, resolved problems and outstanding tasks directly in Home Assistant. Other connected AI assistants can retrieve that knowledge, too.</td><td width="50%" valign="top"><strong>🛡️ Control each AI connection</strong><br>Separate credentials and access rights for each AI connection. Disable one connection or approve critical changes in Home Assistant or its app.</td></tr>
<tr><td width="50%" valign="top"><strong>⚡ Fewer unnecessary tokens</strong><br>For instance, find all devices with less than 20% battery. Filters and grouped queries return targeted results instead of complete data lists.</td><td width="50%" valign="top"><strong>🔍 Troubleshoot beyond Home Assistant</strong><br>Investigate Node-RED flows, Zigbee2MQTT logs, Matter Hub mappings and go2rtc still images. Approve individual custom log files as well.</td></tr>
<tr><td width="50%" valign="top"><strong>📊 Keep track of activity and usage</strong><br>See which AI connection triggered requests and changes, including in the entity activity. Track response times and estimated token usage.</td><td width="50%" valign="top"><strong>👁️ Selective image access</strong><br>Approve individual cameras, dashboards or views. With the optional capture service, your AI can see the actual rendered dashboard.</td></tr>
</tbody></table>

<p class="forge-instance"><strong>More than one smart home?</strong> A unique server ID adds protection against accidentally directing requests to the wrong Home Assistant installation.</p>

## How HA MCP Forge compares

Home Assistant’s built-in MCP server already provides many useful AI features. HA MCP Forge extends those possibilities for managing your smart home, saving knowledge and controlling individual AI connections.

<table class="forge-comparison"><thead><tr><th>Feature</th><th>Built-in MCP Server</th><th>HA MCP Forge</th></tr></thead><tbody>
<tr><th scope="row">Control devices and read states</th><td align="center">✅</td><td align="center">✅</td></tr>
<tr><th scope="row">Create / edit automations, scripts and scenes</th><td>Read and run</td><td align="center">✅</td></tr>
<tr><th scope="row">Create and edit dashboards</th><td>Energy settings</td><td align="center">✅</td></tr>
<tr><th scope="row">Camera images and dashboard captures</th><td>—</td><td><strong>Camera images; optional dashboard captures</strong></td></tr>
<tr><th scope="row">Individual AI connections and permissions</th><td>HA users and exposed entities</td><td><strong>Independent AI credentials, permissions and pause controls</strong></td></tr>
<tr><th scope="row">Approve critical changes</th><td>In the AI assistant, if supported</td><td><strong>Per AI connection; approval in HA or its app</strong></td></tr>
<tr><th scope="row">Local AI knowledge store for decisions and tasks</th><td>—</td><td align="center">✅</td></tr>
<tr><th scope="row">Requests, response times and token estimates</th><td>—</td><td align="center">✅</td></tr>
<tr><th scope="row">Compact queries</th><td>States and statistics</td><td><strong>Filters, batch queries, aggregations</strong></td></tr>
<tr><th scope="row">Dedicated external service connections</th><td>Depends on HA integrations</td><td><strong>Node-RED, Zigbee2MQTT, Matter Hub and go2rtc</strong></td></tr>
<tr><th scope="row">Protection against mixing up HA instances</th><td>—</td><td><strong>Unique server ID on each request</strong></td></tr>
</tbody></table>

As of 2 January 2027: Home Assistant 2026.12 and HA MCP Forge 4.5.6. ✅ = available; — = not documented as a dedicated feature. Optional features require their respective setup.

Sources: [Home Assistant MCP](https://www.home-assistant.io/integrations/mcp_server/) · [Home Assistant AI tools](https://www.home-assistant.io/integrations/llm/).

## What is HA MCP Forge?

You already have Home Assistant, but creating a new automation takes time, a dashboard is missing, or a device is misbehaving? Describe what you want in your own words to your AI assistant using HA MCP Forge.

HA MCP Forge connects Home Assistant via MCP (a standard way for AI assistants to use tools) to assistants such as ChatGPT, Claude or a compatible local AI. Your assistant can read relevant information about your home, understand relationships and make changes when you ask. You decide what it can access and change.

<p align="center"><img src="brand/forge-flow.svg" alt="Your AI assistant connects to Home Assistant through HA MCP Forge" width="780"></p>

HA MCP Forge is an independent Home Assistant integration, not an AI model.

## What can HA MCP Forge do?

| Ask your AI ... | What is possible |
| --- | --- |
| “When I get home after dark, turn on the hallway lights.” | Find devices, create an automation and check it. |
| “Why do my lights sometimes stay on?” | Investigate automations, traces and error messages. |
| “Build an energy dashboard showing consumption, solar generation and cost.” | Find sensors and create suitable cards and views. |
| “Which devices have low batteries?” | Summarize devices by battery level and room. |
| “My Zigbee devices are not responding properly. What's wrong?” | Check available logs, device states and connections. |
| “I replaced a smart plug. Can I keep the old energy history?” | Compare historical statistics and prepare a migration. |

Many other features are available:

| Area | Capabilities |
| --- | --- |
| **Devices & entities** | Find, control, rename and manage areas, floors, groups and labels. |
| **Automations, scenes & scripts** | Create, read, edit, check, execute and delete. Manage helpers and blueprints as well. |
| **Dashboards** | Create or edit cards and views; look at permitted dashboards and camera images. |
| **Troubleshooting & system care** | Investigate errors, repair notices, availability, integrations, updates and logs. |
| **History & energy** | Analyze measurements and statistics, prepare data migrations. |
| **Backups** | Create and check supported backups and prepare restores. |
| **Calendars, templates & Assist** | Manage calendars, templates, selected web assets and available voice features. |
| **Additional services** | Connect services such as Node-RED, Zigbee2MQTT, Matter Hub and go2rtc as available. |

Available features depend on your Home Assistant installation, available integrations and granted permissions.

<details class="forge-tool-list"><summary><strong>Show all 28 MCP tools</strong></summary>

<p>The 28 tools group many functions. For example, one tool manages automations, scripts, scenes and additional integrations. Availability depends on your permissions.</p>

<table><thead><tr><th>Area</th><th>Tools</th></tr></thead><tbody>
<tr><th scope="row">Queries &amp; diagnostics</th><td><code>ha_state_get</code>, <code>ha_state_search</code>, <code>ha_read_batch</code>, <code>ha_health</code></td></tr>
<tr><th scope="row">Devices &amp; integrations</th><td><code>ha_service</code>, <code>ha_integration</code></td></tr>
<tr><th scope="row">Devices, entities &amp; mappings</th><td><code>ha_registry_read</code>, <code>ha_registry</code>, <code>ha_entity_migration</code>, <code>ha_helper_references</code></td></tr>
<tr><th scope="row">Helpers &amp; setup</th><td><code>ha_helper_read</code>, <code>ha_helper</code>, <code>ha_config_flow_read</code>, <code>ha_config_flow</code></td></tr>
<tr><th scope="row">Dashboards &amp; images</th><td><code>ha_dashboard_manage</code>, <code>ha_dashboard_patch</code>, <code>ha_image_read</code></td></tr>
<tr><th scope="row">System, energy &amp; repairs</th><td><code>ha_system_config_read</code>, <code>ha_system_config</code>, <code>ha_repairs_read</code>, <code>ha_repairs</code></td></tr>
<tr><th scope="row">Node-RED &amp; Zigbee2MQTT</th><td><code>ha_nodered_read</code>, <code>ha_nodered</code>, <code>ha_z2m_logs</code></td></tr>
<tr><th scope="row">Files</th><td><code>ha_file_patch</code></td></tr>
<tr><th scope="row">Review &amp; batch changes</th><td><code>ha_write_preflight</code>, <code>ha_write_batch</code></td></tr>
<tr><th scope="row">Assist &amp; speech</th><td><code>ha_assist_audio</code></td></tr>
</tbody></table>
</details>

## Installation

<p align="center"><a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration" target="_blank" rel="noopener noreferrer"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="Install HA MCP Forge in Home Assistant" width="285"></a></p>

**You need:** Home Assistant, administrator access, Marketplace (or HACS on older installations), and a compatible AI assistant. [Check compatibility](platform-acceptance.md).

1. Open **Marketplace** in Home Assistant and add `https://github.com/Bigdeath/ha-mcp-forge` as an integration repository. If you still use HACS, open **HACS → Custom repositories**, add the same address and select the Integration category.
2. Install **HA MCP Forge**.
3. Restart Home Assistant. Open **Settings → Devices & services → Add integration**, select **HA MCP Forge** and complete setup.
4. Open **HA MCP Forge** from your Home Assistant sidebar to set up access for your assistant.

[Full setup guide](forge-user-guide-en.md) · [Compatibility](platform-acceptance.md)

## Connect your AI

Open **HA MCP Forge → Setup → Set up a new AI connection** and create a separate connection for each assistant. HA MCP Forge shows the address and sign-in password or access key. This is **not** your Home Assistant account password.

| AI assistant | Step-by-step guide |
| --- | --- |
| **ChatGPT** | [Connect ChatGPT](clients/chatgpt-en.md) |
| **Claude** | [Connect Claude](clients/claude-en.md) |
| **Local or other AI** | [Choose a connection](connections-en.md) |

**Using a cloud AI?** It must be able to reach HA MCP Forge over HTTPS. Choose the [remote access guide](remote-access-en.md) appropriate for your network, for example your own domain, a reverse proxy or Home Assistant Link. A purely local AI does not need a public Internet address. **You do not have to expose all of Home Assistant:** you can [make only HA MCP Forge available over HTTPS](remote-access-en.md#expose-only-ha-mcp-forge).

<p align="center"><img src="brand/forge-oauth-en.png" alt="Sign-in for an AI assistant in HA MCP Forge" width="680"></p>

Test the connection with a simple question: **“Which rooms and devices can you see in my Home Assistant?”**

## Your control center

<p align="center"><img src="brand/forge-overview-en.png" alt="HA MCP Forge inside Home Assistant showing overview statistics" width="100%"></p>
<p align="center"><sub>Example interface with fictional data.</sub></p>

- **Overview & activity:** See how often your AI accesses Home Assistant, what it requests and which changes it makes. Response times and estimated data volumes help you understand usage; token estimates are not your AI provider's bill.
- **Approvals:** Decide whether critical requests should go ahead. Pending decisions are visible, and you can optionally approve or decline them from the Home Assistant app.
- **Knowledge:** Store tasks, decisions, technical notes and resolved problems locally for future assistants to use.
- **AI connections:** Manage individual assistants, their permissions and access. Revoke or lock an access connection at any time.
- **Image permissions:** Decide which camera images and dashboards your AI can see.

## Stay in control

New AI connections start read-only. You can enable writes per connection. For critical actions such as restarts, updates, installations, deletions and restores, decide which are allowed, require confirmation or are blocked. Routine changes need not be approved every single time.

External access is locked after installation until you enable it. You can disable it at any time without shutting down Home Assistant or its local administration. Data you make available to a connected AI assistant may be processed by that assistant's provider.

[More about permissions and security](../SECURITY.md)

## Optional extensions

Add more features whenever you need them:

| Service | Purpose |
| --- | --- |
| **HA MCP Forge Dashboard Renderer** | Allows your AI to look at approved Home Assistant dashboards as images. |
| **Node-RED** | Inspect existing flows and manage supported functions. |
| **Zigbee2MQTT** | Read available logs for troubleshooting. |
| **Matter Hub** | Investigate device mappings and compatibility problems. |
| **go2rtc** | Retrieve stills from approved camera streams. |

[Set up optional services](host-extension-en.md)

## Frequently asked questions

<details><summary><strong>Does HA MCP Forge work without the cloud?</strong></summary>

Yes, with a compatible local AI assistant. HA MCP Forge runs in Home Assistant. With a local connection, your data need not be sent to a cloud AI provider. [Local setup](remote-access-en.md#on-your-home-network).
</details>

<details><summary><strong>Can I use HA MCP Forge with Home Assistant Green?</strong></summary>

The integration is designed for Home Assistant OS and Home Assistant Container. Home Assistant Green has not yet been tested separately on physical hardware. [Compatibility](platform-acceptance.md).
</details>

<details><summary><strong>Is HA MCP Forge free?</strong></summary>

Yes. HA MCP Forge is free and open source under the MIT license. Your AI provider or an optional remote access service may charge separately.
</details>

<details><summary><strong>How do I update HA MCP Forge?</strong></summary>

Use Marketplace or HACS. HA MCP Forge tells you if the AI tools have changed. Normal updates do not require signing your AI assistant in again.
</details>

## Documentation & help

| | |
| --- | --- |
| 📖 [Setup and usage](forge-user-guide-en.md) | Step-by-step installation and administration. |
| 🌐 [Remote access](remote-access-en.md) | Connect using your home network configuration. |
| 🤖 [AI assistants](clients/index-en.md) | ChatGPT, Claude and other connections. |
| 🧩 [Optional features](host-extension-en.md) | Dashboard captures and external logs. |
| 🛡️ [Security](security-en.md) | Permissions, access and privacy. |
| 📝 [Changelog](../CHANGELOG.md) | What's changed in each version. |
| 🇩🇪 [Deutsch](../README.md) | Deutsche Dokumentation. |

<div align="center">
  <p><strong>Shape your smart home. Just the way you imagine it.</strong></p>
  <p>An independent open-source Home Assistant project by Bigdeath · <a href="https://github.com/Bigdeath/ha-mcp-forge/blob/main/LICENSE">MIT license</a></p>
</div>

<p align="center"><a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration" target="_blank" rel="noopener noreferrer"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="Install HA MCP Forge in Home Assistant" width="285"></a></p>
