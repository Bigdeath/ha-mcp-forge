# HA MCP Forge release notes

## 4.5.6

**Simpler management, clearer statistics and more flexible approvals.**

This update also includes all changes from versions 4.5.4 and 4.5.5. Existing connections, settings and permissions are preserved.

### New features

- **Multiple approval devices:** Select multiple Home Assistant administrators’ devices running the Companion app. Each receives Approve, Decline and Details actions. The first valid decision applies to all devices. HA MCP Forge then sends a command to clear that exact notification on every involved device; app and operating system limitations may delay removal.
- **Multiple notification services:** Select several configured services such as Gotify and Telegram for informational alerts. They do not provide direct approval actions. Companion devices are not listed again in this group.
- **Node-RED update notices:** Installed palette extensions and their versions are discovered automatically. Choose which extensions you want to monitor. Only selected package names are checked against the public package registry; available updates appear in Home Assistant. Nothing is installed automatically.
- **Monthly token estimates:** The overview displays estimated input and output tokens since recording began and for the current calendar month using Home Assistant’s time zone. These are estimates of transferred data, not provider billing or quota figures.
- **Provider IP checks:** ChatGPT and Claude are both shown in Setup regardless of the selected assistant. Expand either list to view its IP ranges. ChatGPT shows its last successful automatic refresh; the verified Claude list ships with the integration. Authentication remains required.

### Usability improvements

- **Separate Setup and Clients:** Setup guides you through creating and connecting a new AI connection. All existing connections are managed in Clients, including credentials, write access, restrictions and critical permissions. Associated sign-ins and additional permissions appear with the relevant connection rather than being listed separately.
- **Dedicated Optional connections tab:** Configure Node-RED, Matter Hub, go2rtc, log permissions and Zigbee2MQTT options in one dedicated tab.
- **Clearer connection types:** Internal (127.0.0.1) is for programs in the same Home Assistant environment. LAN is for other devices on your home network. HTTPS remains the encrypted connection method. Labels and help distinguish these consistently.
- **Image permissions:** Dashboard and view permissions appear above cameras and image entities. Existing permissions are unchanged.
- **Cleaner controls:** Removed redundant labels, aligned buttons and fields, separated new and existing connections, and clearly labeled the alternative installation link “Install via HACS”.

### Also included since 4.5.3

- Individual AI connection names in Home Assistant entity activity, more compact system logs, targeted log file permissions, and separate historical and live Zigbee2MQTT log controls.
- Native restart reminders after manual updates, immediate HTTPS test feedback, and improved load-state checks for complex dashboard captures.

[Step-by-step guide](../forge-user-guide-en.md) · [Deutsche Versionshinweise](../../CHANGELOG.md)

## 4.5.5

### New features

- **Find accessible logs:** Search for log files available to Home Assistant, choose a file and give it a recognizable name. Only explicitly approved files are readable by AI connections. You can also enter the file path inside Home Assistant yourself.
- **Control individual log permissions:** Block and allow a configured log without losing its name or path. Removing permission does not delete the file.
- **Zigbee2MQTT:** Manage stored and live MQTT messages in one card. Allow or block each source independently without changing devices or automations.

### Improvements

- Clearer instructions for making external logs accessible on Home Assistant OS and Home Assistant Container, with a read-only example.
- Consistent controls, aligned forms and separate sections for existing and new logs.
- The HTTPS connection test indicates success or failure on the button as well as in a notification.
- External access is clearly marked as active or locked.

## 4.5.4

### New features

- **See who made changes:** Actions from AI connections are attributed to the chosen connection name in Home Assistant activity. For supported actions, the entity’s activity shows which AI changed a device, and separately named connections remain distinguishable.
- **Individual log sources:** Explicitly approve specific log files reachable from Home Assistant for read-only access. AI connections can search for relevant messages without reading every log. Permissions can be withdrawn.
- **More compact system logs:** System messages are returned in a more compact form by default, reducing transferred data. Detailed output remains available when needed.

### Improvements and fixes

- Manually installed updates once again create a standard Home Assistant repair notice when a restart is required. No unsolicited restart is performed.
- **Dashboard capture service 0.1.15:** Adjusted load-state checks for complex dashboards. Selected views and image sizes stay unchanged; no dashboard configuration is modified.

## 4.5.3 · First public release

- Connect a compatible AI assistant on your own network or over HTTPS.
- Explore devices, history and statistics. Manage automations, scripts, scenes, helpers, dashboards and calendars.
- Check logs, errors and updates and prepare supported backup and restore operations.
- Set permissions per connection, approve sensitive changes and review activity and response times. Save local knowledge for future conversations.
- Optionally connect Node-RED, Zigbee2MQTT, Matter Hub or go2rtc.
- View approved dashboard captures with the optional app for Home Assistant OS or the capture service for Home Assistant Container.
- Follow setup instructions in English or German.

Available features depend on your installation and permissions. [Get started](../forge-user-guide-en.md)
