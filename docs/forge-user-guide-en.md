# HA MCP Forge – Setup and usage

English · [Deutsch](forge-user-guide-de.md) · [Home](README.en.md)

Install HA MCP Forge in Home Assistant and connect the AI assistants you choose. Manage all connections and permissions there.

## Requirements

- Home Assistant OS or Home Assistant Container running Home Assistant Core 2026.10.2 or later. See the tested installation types.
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

Open **HA MCP Forge → Setup → Set up a new AI connection** and create a separate connection for each assistant. Choose the connection type and provider. Copy the displayed MCP address and the individual sign-in password or key. New connections start read-only. Enable write access if needed. When a connection controls a device, its chosen name appears in the Home Assistant entity activity. Existing activity entries are not rewritten. These credentials are separate from your Home Assistant password.


Choose the [AI assistant guide](clients/index-en.md) and, if needed, a [remote access method](remote-access-en.md).

**External connection (HTTPS/OAuth):**

1. Ensure your AI client can reach the displayed HTTPS address. An externally hosted AI must be able to reach it from its network. A public HA address is not required for purely local use.
2. Deliberately enable external access in HA MCP Forge. It is locked by default.
3. Add the MCP address in your AI assistant as an MCP connection.
4. Sign in with OAuth and the OAuth login password. Check the client shown on the sign-in page.
5. Ask the assistant for a harmless overview or a specific entity state to verify the connection.

Under **Setup → AI provider IP checks**, you can view the allowed IP ranges for ChatGPT and Claude. The ChatGPT list refreshes automatically. Claude uses the [official connector IP ranges](https://platform.claude.com/docs/en/api/ip-addresses) shipped with the integration. IP checks do not replace sign-in.

Additional OAuth clients may require adding the precise redirect URI supplied by that client under **Clients → Advanced OAuth settings**. Only compatible HTTPS or fixed HTTP loopback redirects are allowed. Removing a redirect revokes affected grants.

**Internal connection (127.0.0.1):** Use authenticated loopback on the same Home Assistant network environment. For other devices on your private network, trusted HTTPS is preferred. If a local client only supports HTTP, explicitly enable the LAN connection with a fixed local address, allowed subnet and separate key. HTTP is unencrypted; never expose it to the Internet. On HA Container, the address must be available on the container network.

If the connection works, do not set it up again after every update. Refresh the client's tool catalog when the MCP tool definitions actually change. When an update actually changes the tool definitions or contract, a Home Assistant notification and a compact HA MCP Forge overview notice appear after restart. Open Setup for the connected client's instructions, refresh the tools in affected clients, then acknowledge the notice. Ordinary updates do not require reauthentication; the first installation only records the comparison baseline.

## 3. Manage HA MCP Forge

| Section | Purpose |
| --- | --- |
| Overview | Request counts, durations, errors and estimated MCP data volume. |
| Activity | Trace requests and actual changes, filter and expand details. New batches show individual commands and structured targets; free text, sensitive parameters and responses are not stored. |
| Approvals | Review exact requests and decide in Home Assistant repair dialogs or optional direct Companion app actions. |
| Knowledge | Search, edit and archive technical notes, decisions and tasks locally. |
| Setup | Connection address, sign-in details and instructions. |
| Clients | Review registered connections, sign-ins and their permissions. |
| Image permissions | Approve cameras, images and dashboard captures. |
| Notifications | Configure which devices and services receive notices and approval requests. |
| Settings | Manage external access, permissions, display. |
| Optional connections | Manage connected services and log sources. |
| Uninstall | Choose which data to keep when removing the integration. |

The overview shows estimated input and output tokens since recording began and for the current calendar month in your Home Assistant time zone. Token estimates are based on MCP data volume, not a provider quota or billing statement. Actual usage depends on the AI model and provider.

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

Under **Clients → AI connections**, rename or block existing connections, manage their write permissions, retrieve credentials and restrict critical actions. The stricter shared or connection-specific rule applies. Under **Sign-ins and additional permissions**, you can see associated OAuth sign-ins and restrict access to specific entities. Confirm changes. Revoked clients must sign in again. Changing an individual sign-in password revokes only the affected connection. Global OAuth controls apply to all OAuth connections. External access can be locked without disabling local administration or Home Assistant.

**Restart after an update:** this separate setting allows only a proven required HA restart after an authorized update of an existing integration. It does not authorize new installations or host restarts.

A HA MCP Forge access device disabled in Home Assistant also blocks its MCP access. Its own access setting remains unchanged. Re-enabling the device removes only the additional Home Assistant block. An access locked in HA MCP Forge remains locked.

### Knowledge and notifications

HA MCP Forge stores technical knowledge locally inside Home Assistant. Compatible AI clients can search relevant entries and retrieve full details only when needed. It is not automatic full chat history. Notes, decisions, tasks and resolved problems are separate categories. Knowledge does not expire automatically. Status badges and page controls are available above and below the list. Under Clean up knowledge, archive completed or all active entries. Archived entries remain restorable; only a separately confirmed action permanently empties the archive. Do not store passwords or credentials.

The overview shows the response time of today’s last ten requests and the current month average. A badge on **Approvals** shows pending requests. Search and filter the history by outcome, client and time range; expand entries for full details. Knowledge defaults to open, active entries. Pending critical approvals appear as Home Assistant repair dialogs. In **Notifications**, turn Home Assistant hints on or off, select multiple active administrators’ Home Assistant app devices for direct approvals and multiple configured notification services such as Gotify for informational alerts. Only selected app devices receive Approve, Decline and Details actions. The first valid decision applies to all devices. Notifications are cleared through the app on all involved devices; actual removal depends on [app and platform limitations](https://companion.home-assistant.io/docs/notifications/notifications-basic/#clearing). Other notification services receive informational alerts only. The HA web notification drawer itself does not support direct action buttons. No automatic notifications to other devices.

## 4. Optional connections

- **Node-RED:** Test the existing service and provide its username/password or API token if required. Read and write capability depends on its configured permissions.
- **Zigbee2MQTT:** Read recent messages through the existing MQTT connection. Under **Optional connections**, adjust the base topic (normally `zigbee2mqtt`). Up to 500 messages remain in memory for up to one hour. For older messages, use one of the [supported log sources](host-extension-en.md#troubleshooting-with-logs).
- **Custom logs:** Open **Optional connections → Approved logs → Add a log**, find accessible files, select one and confirm access. Alternatively enter its full path inside Home Assistant. AI connections can read only allowed sources. Blocking keeps settings, removing deletes only the approval. [Make files accessible](host-extension-en.md#custom-logs).
- **Node-RED logs:** Inspect errors and messages from a reachable app or an explicitly provided log file. [Set up log access](host-extension-en.md#node-red).
**Additional diagnostics:** inspect MQTT device metadata, Bluetooth scanners, Home Assistant Link and Assist runs. MQTT payloads, voice transcripts and account data are excluded. See the [interface reference](api-en.md).

- **Node-RED package updates:** Open package updates under **Optional connections → Node-RED**. Installed extensions are detected automatically. Select **Notify** or **Do not notify** for each extension. Only selected package names are checked against the public npm registry. Available updates appear in Home Assistant's normal update list. Install updates consciously, not automatically.
- **Matter Hub:** Configure a reachable service with suitable credentials. HA MCP Forge reads bridges, compatibility warnings, diagnostics, mappings and logs and proposes corrections. It does not directly change the bridge.
- **go2rtc:** Configure the internal address and authentication if needed. Approve the registered stream names the AI may retrieve JPEG stills from.

### Cameras and dashboard captures

Under **Image permissions**, explicitly select eligible cameras, image sources, dashboard views and captures. Devices disabled in Home Assistant are marked “HA disabled”. Detected go2rtc streams must be verified before approval. Select Open to jump directly to a dashboard. A dashboard capture contains visible content, potentially including personal data. Subviews have independent permissions.

Install and start the [optional rendering service](host-extension-en.md#dashboard-captures), then connect it directly in Image permissions. HA MCP Forge can automatically capture approved dashboards on request.

For troubleshooting, select a user perspective. Each dashboard or view can be blocked, ask for approval, or be permanently allowed for that profile. Profiles are blocked by default. The sidebar can be separately approved. The capture uses the selected profile’s language and display preferences. Even an approved administrator view uses temporary read-only access. Profiles with individually restricted entity permissions are not emulated. Features that require real administrator privileges may differ.

The assistant can request desktop, tablet, mobile or a custom resolution between 320 × 320 and 2560 × 1440. Image quality controls JPEG compression; width and height independently set the resolution. Long dashboards are requested in consecutive image sections.

## 5. Updates and removal

Update a HACS or Marketplace managed component through the same installation manager. Home Assistant tells you when a restart is necessary. Wait for any active backup to finish first. Open HA MCP Forge again after the restart. Only if the old version is still displayed, reload without the browser cache.

To uninstall, select whether HA MCP Forge-owned data should be retained under **Uninstall**, then remove the integration in Home Assistant. MCP credentials are revoked. Other Home Assistant configuration is unaffected. Remove the component files through your installation manager afterwards.

## Troubleshooting

- Cannot connect? Check the external access lock, endpoint reachability and precise redirect URI.
- Requests arrive but writes are not executed? Check approvals and access permissions.
- Missing an optional service? Configure it under Settings and verify reachability and permissions.
- Uncertain writes are listed in the journal. HA MCP Forge can review conclusive cases against the audit and current state. Acknowledgment neither repeats the operation nor declares unverified success.

[Home](README.en.md) · [Security](../SECURITY.md) · [External logs and image sources](host-extension-en.md)

- [Connections, endpoints and server ID](connections-en.md)
