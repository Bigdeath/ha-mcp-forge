# HA MCP Forge – Setup and usage

English · [Deutsch](forge-user-guide-de.md) · [Home](README.en.md)

HA MCP Forge is an independent Home Assistant integration with its own MCP server. Install it once, connect the AI assistants you choose, and manage access and optional services inside Home Assistant.

## Requirements

- Home Assistant OS (including Green) or Home Assistant Container with a compatible HA version.
- Administrator access to Home Assistant.
- HACS or Marketplace for installation and updates.
- An AI assistant with compatible MCP transport and authentication.

[Tested versions and installation types](platform-acceptance.md).

## 1. Install HA MCP Forge

1. Create a Home Assistant backup using its normal backup feature.
2. Open **Marketplace** in Home Assistant and add `https://github.com/Bigdeath/ha-mcp-forge` as an integration repository. If you still use HACS, add the same URL under Custom repositories as an integration. Install **HA MCP Forge**.
3. Restart Home Assistant.
4. Open **Settings → Devices & services → Add integration** and select **HA MCP Forge**.
5. Confirm setup as an administrator. HA MCP Forge appears in your sidebar. Create an AI access only when you need it. Hide it in HA MCP Forge → Settings → Display. Open it again via Settings → Devices & services → HA MCP Forge → Configure or `/ha-mcp-forge`.


## 2. Connect an AI assistant

Open **Setup → AI connections** and create a separate access for each assistant. New connections start read-only. Choose the transport and provider and reveal only its own credential.

Under **Setup → AI connections**, reveal and copy the credential only for the specific connection you are configuring. OAuth credentials and LAN keys are separate from your Home Assistant password.


Choose the [AI assistant guide](clients/index-en.md) and, if needed, a [remote access method](remote-access-en.md).

**External connection (HTTPS/OAuth):**

1. Ensure your AI client can reach the displayed HTTPS address. An externally hosted AI must be able to reach it from its network. A public HA address is not required for purely local use.
2. Deliberately enable external access in HA MCP Forge. It is locked by default.
3. Add the MCP address in your AI assistant as an MCP connection.
4. Sign in with OAuth and the OAuth login password. Check the client shown on the sign-in page.
5. Ask the assistant for a harmless overview or a specific entity state to verify the connection.

Additional OAuth clients may require adding the precise redirect URI supplied by that client under **Clients → Advanced OAuth settings**. Only compatible HTTPS or fixed HTTP loopback redirects are allowed. Removing a redirect revokes affected grants.

**Local connection:** Use authenticated loopback on the same Home Assistant network environment. For other devices on your private network, trusted HTTPS is preferred. If a local client only supports HTTP, explicitly enable the LAN connection with a fixed local address, allowed subnet and separate key. HTTP is unencrypted; never expose it to the Internet. On HA Container, the address must be available on the container network.

If the connection works, do not set it up again after every update. Refresh the client's tool catalog when the MCP tool definitions actually change. When an update actually changes the tool definitions or contract, a Home Assistant notification and a compact HA MCP Forge overview notice appear after restart. Open Setup for the connected client's instructions, refresh the tools in affected clients, then acknowledge the notice. Ordinary updates do not require reauthentication; the first installation only records the comparison baseline.

## 3. Manage HA MCP Forge

| Section | Purpose |
| --- | --- |
| Overview | Request counts, durations, errors and estimated MCP data volume. |
| Activity | Trace requests and actual changes, filter and expand details. New batches show individual commands and structured targets; free text, sensitive parameters and responses are not stored. |
| Approvals | Review exact requests and decide in Home Assistant repair dialogs or optional direct Companion app actions. |
| Knowledge | Search, edit and archive technical notes, decisions and tasks locally. |
| Setup | Connection address, sign-in details and instructions. |
| Settings | Lock external access, revoke clients, rotate keys, configure permissions and optional connections. |

Token estimates are based on MCP data volume, not a provider quota or billing statement. Actual usage depends on the AI model and provider.

### Permissions

Ordinary reads, device control and routine configuration should not require constant extra HA MCP Forge approvals. Technical checks remain active. Set allow, confirm or block independently for:

- Home Assistant restart
- Host restart
- Individual service restart
- Updates to installed components
- Install new components
- Destructive operations, data migrations and restores
- Access and security

Approvals are bound to an exact request. Changed targets or content need fresh review. All seven critical groups require confirmation by default on new installations; existing settings are preserved during upgrades.

Under **Setup → AI connections**, manage access permissions. Under **Clients**, select read-only or read and write and confirm the change. Save the display name and optional exact-entity restrictions separately. Revoked clients must sign in again. Rotating the OAuth password revokes previous OAuth grants. External access can be locked without disabling local administration or Home Assistant.

**Restart after an update:** this separate setting allows only a proven required HA restart after an authorized update of an existing integration. It does not authorize new installations or host restarts.

A HA MCP Forge access device disabled in Home Assistant also blocks its MCP access. Its own access setting remains unchanged. Re-enabling the device removes only the additional Home Assistant block. An access locked in HA MCP Forge remains locked.

### Knowledge and notifications

HA MCP Forge stores technical knowledge locally inside Home Assistant. Compatible AI clients can search relevant entries and retrieve full details only when needed. It is not automatic full chat history. Notes, decisions, tasks and resolved problems are separate categories. Knowledge does not expire automatically. Status badges and page controls are available above and below the list. Under Clean up knowledge, archive completed or all active entries. Archived entries remain restorable; only a separately confirmed action permanently empties the archive. Do not store passwords or credentials.

The overview shows the response time of today’s last ten requests and the current month average. A badge on **Approvals** shows pending requests. Search and filter the history by outcome, client and time range; expand entries for full details. Knowledge defaults to open, active entries. Pending critical approvals appear as Home Assistant repair dialogs. In **Notifications**, turn Home Assistant hints on or off, select an active administrator Home Assistant app phone for direct approvals, and optionally select another configured notification service such as Gotify for informational alerts. Only that device receives Approve, Decline and Details actions. Each decision applies to the exact pending request. The HA web notification drawer itself does not support direct action buttons. No automatic notifications to other devices.

## 4. Optional connections

No optional services are needed for the regular Home Assistant connection.

- **Node-RED:** Test the existing service and provide its username/password or API token if required. Read and write capability depends on its configured permissions.
- **Zigbee2MQTT:** Read recent messages through the existing HA MQTT connection. In Settings → Optional connections, adjust the MQTT base topic (default: `zigbee2mqtt`) or leave it empty to disable live logging. At most 500 entries remain in memory for up to one hour, without Recorder writes. Use available HAOS app logs or a read-only log directory for older or debug messages not published on MQTT. [More about external logs](host-extension-en.md).
- **Node-RED logs:** Recent logs are available for a verified matching HAOS app. An external Node-RED can optionally mount an intended text log read-only into HA at `/config/nodered/log/node-red.log`. No Docker socket access. Without local log-text permission only timestamp/level metadata is returned; precise time filtering requires actual UTC timestamps.
**Additional diagnostics:** inspect MQTT device metadata, Bluetooth scanners, Home Assistant Link and Assist runs. MQTT payloads, voice transcripts and account data are excluded. See the [interface reference](api-en.md).

- **Node-RED package updates:** Select installed public npm packages under Optional connections. Bounded asynchronous version checks run every six hours by default. Updates appear in the normal HA updates list; install consciously using the palette manager or a confirmed HA MCP Forge package plan, never automatically. For the HA WebSocket package, `context_status` reads the existing context store and `context_persistent` can switch to an already configured persistent store after exact revision and confirmation. HA MCP Forge does not edit Node-RED settings.js automatically.
- **Matter Hub:** Configure a reachable service with suitable credentials. HA MCP Forge reads bridges, compatibility warnings, diagnostics, mappings and logs and proposes corrections. It does not directly change the bridge.
- **go2rtc:** Configure the internal address and authentication if needed. Approve the registered stream names the AI may retrieve JPEG stills from.

### Cameras and dashboard captures

Under **Image permissions**, explicitly select eligible cameras, image sources, dashboard views and captures. Devices disabled in Home Assistant are marked “HA disabled”. Detected go2rtc streams must be verified before approval. Select Open to jump directly to a dashboard. A dashboard capture contains visible content, potentially including personal data. Subviews have independent permissions.

Install and start the [optional rendering service](host-extension-en.md#dashboard-captures), then connect it directly in Image permissions. HA MCP Forge can automatically capture approved dashboards on request.

For troubleshooting, select a user perspective. Each dashboard or view can be blocked, ask for approval, or be permanently allowed for that profile. Profiles are blocked by default. The sidebar can be separately approved. The capture uses the selected profile’s language and display preferences. Even an approved administrator view uses temporary read-only access. Profiles with individually restricted entity permissions are not emulated. Features that require real administrator privileges may differ.

The assistant can request desktop, tablet, mobile or a custom resolution between 320 × 320 and 2560 × 1440. Image quality controls JPEG compression; width and height independently set the resolution. Long dashboards are requested in consecutive image sections.

## 5. Updates and removal

Update a HACS or Marketplace managed component through the same installation manager. Home Assistant tells you when a restart is necessary. Wait for any active backup to finish first. Open HA MCP Forge again after the restart. Only if the old version is still displayed, reload without the browser cache.

To uninstall, select whether HA MCP Forge-owned data should be retained under **Settings → Removal**, then remove the integration in Home Assistant. MCP credentials are revoked. Other Home Assistant configuration is unaffected. Remove the component files through your installation manager afterwards.

## Troubleshooting

- Cannot connect? Check the external access lock, endpoint reachability and precise redirect URI.
- Requests arrive but writes are not executed? Check approvals and access permissions.
- Missing an optional service? Configure it under Settings and verify reachability and permissions.
- Uncertain writes are listed in the journal. HA MCP Forge can review conclusive cases against the audit and current state. Acknowledgment neither repeats the operation nor declares unverified success.

[Home](README.en.md) · [Security](../SECURITY.md) · [External logs and image sources](host-extension-en.md)

- [Connections, endpoints and server ID](connections-en.md)
