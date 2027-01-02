# Optional external log and image sources

[Deutsch](host-extension.md) · English · [Home](README.en.md)

HA MCP Forge reads available logs through Home Assistant and its directly reachable services.

## Troubleshooting with logs

Ask your AI to investigate errors in Zigbee2MQTT and Node-RED. The available messages depend on your installation.

### Zigbee2MQTT

- **Recent messages:** HA MCP Forge uses Home Assistant's existing MQTT connection. Check the Zigbee2MQTT base topic under **Optional connections** (normally `zigbee2mqtt`). Only messages actually received through MQTT are available.
- **Home Assistant OS:** Logs can be read if the matching Zigbee2MQTT app is detected and reachable.
- **Home Assistant Container:** For older messages, you can mount your actual Zigbee2MQTT log directory read-only into the Home Assistant container at `/config/zigbee2mqtt/log` (or the corresponding folder if HA uses a different config directory). The source path on your host can be anywhere. Zigbee2MQTT must actually write files named `log.log` or `log.txt`; subdirectories are included.

  Example additional volume mapping in your existing Home Assistant stack:

  ```yaml
  volumes:
    - /your/zigbee2mqtt/log:/config/zigbee2mqtt/log:ro
  ```

  Replace the example source path with your real log directory and keep all existing volumes. Recreate the Home Assistant container with the updated mapping. Check the detected source under **Optional connections**, then ask your AI to read the latest Zigbee2MQTT logs.

### Node-RED

Recent logs can be read from a detected and reachable Node-RED app on Home Assistant OS. For external installations, you can make a text log available read-only at `nodered/log/node-red.log` inside the Home Assistant configuration directory. Node-RED must actually write the file. Without permission to read log contents, only timestamps and severity levels are returned.

### Custom logs

Open **Optional connections → Approved logs → Add a log**. Choose **Find accessible files**, then select a file and give it a name. Confirm access separately. The search is limited and never approves files automatically; alternatively enter the full path inside Home Assistant.

- **Home Assistant Container:** If the file is not accessible yet, mount its actual host log directory read-only in the existing Home Assistant stack. Example:

  ```yaml
  volumes:
    - /your/log-directory:/config/forge-logs:ro
  ```

  Replace the source path with your actual log directory, keep existing volumes unchanged and recreate the container from the updated stack. Search for accessible files again. The path used in HA MCP Forge is the target path **inside** Home Assistant, not the host path.
- **Home Assistant OS:** App logs are normally available through their apps. You can also select individual readable files in `/config` or `/share`. Arbitrary host paths are not accessible.

Block, allow or remove configured sources independently without changing the files. In the Zigbee2MQTT card, saved logs and live logs can be allowed or blocked separately. Explicitly approved custom files are managed independently. Never share the entire host.

## Dashboard captures

After explicitly approving a dashboard, HA MCP Forge can request an image automatically. Install the optional rendering service once. On Home Assistant OS, open **Settings → Apps → Install app → menu (⋮) → Repositories**. Add `https://github.com/Bigdeath/ha-mcp-forge` as an app repository (the same repository as the integration). Install and start **HA MCP Forge Dashboard Renderer**. If it is not shown yet, select Check for updates in the app store. On Home Assistant Container, use a Portainer Git stack with `host-extension/compose-renderer.yaml` and set `FORGE_HA_CONFIG_ROOT` to the actual Home Assistant configuration directory. Connect the detected service in **Image permissions**. Administrator dashboards and individual user views require an explicit profile grant. Profiles with individually restricted entity access are not supported. Cameras and go2rtc do not require the renderer.

The app automatically installs the required browser. The [Google Chrome terms](https://www.google.com/chrome/terms/) apply.

[Setup and usage](forge-user-guide-en.md) · [Interface reference](api-en.md)
