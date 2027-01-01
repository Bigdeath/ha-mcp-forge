# Optional external log and image sources

[Deutsch](host-extension.md) · English · [Home](README.en.md)

HA MCP Forge does not require an additional server application for its normal features. Most diagnostics use Home Assistant, its integrations and directly reachable services.

## Zigbee2MQTT logs

- **Live:** Inspect recent messages for the configured Zigbee2MQTT base topic through Home Assistant's existing MQTT connection.
- **Home Assistant OS:** If the matching app has been verified, its available logs can be read.
- **External installation:** If historical text logs cannot be reached through MQTT or the app interface, share only the intended log directory with Home Assistant as read-only. HA MCP Forge looks under `/config/zigbee2mqtt/log`. No credentials, full host access or Docker socket are required.

## Dashboard captures

After explicitly approving a dashboard, HA MCP Forge can request an image automatically. Install the optional rendering service once. On Home Assistant OS, open **Settings → Apps → Install app → menu (⋮) → Repositories**. Add `https://github.com/Bigdeath/ha-mcp-forge` as an app repository (the same repository as the integration). Install and start **HA MCP Forge Dashboard Renderer**. If it is not shown yet, select Check for updates in the app store. On Home Assistant Container, use a Portainer Git stack with `host-extension/compose-renderer.yaml` and set `FORGE_HA_CONFIG_ROOT` to the actual Home Assistant configuration directory. Connect the detected service in **Image permissions**. Administrator dashboards and individual user views require an explicit profile grant. Profiles with individually restricted entity access are not supported. Cameras and go2rtc do not require the renderer.

The app automatically installs the required browser. The [Google Chrome terms](https://www.google.com/chrome/terms/) apply.

[Setup and usage](forge-user-guide-en.md) · [Interface reference](api-en.md)
