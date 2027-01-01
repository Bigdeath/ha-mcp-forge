# Optionale externe Log- und Bildquellen

Deutsch · [English](host-extension-en.md) · [Startseite](../README.md)

HA MCP Forge liest verfügbare Protokolle über Home Assistant und seine direkt erreichbaren Dienste.

## Zigbee2MQTT-Protokolle

- **Live:** Über die in Home Assistant eingerichtete MQTT-Verbindung lassen sich aktuelle Meldungen des konfigurierten Zigbee2MQTT-Basis-Topics prüfen.
- **Home Assistant OS:** Wenn die passende App verifiziert erkannt wird, können deren verfügbare Protokolle gelesen werden.
- **Externe Installation:** Wenn historische Textprotokolle nicht per MQTT oder App-Schnittstelle erreichbar sind, gib ausschließlich das vorgesehene Logverzeichnis schreibgeschützt für Home Assistant frei. HA MCP Forge sucht unter `/config/zigbee2mqtt/log`. Keine Zugangsdaten, kein Zugriff auf den gesamten Host und kein Docker-Socket.

## Dashboard-Aufnahmen

HA MCP Forge kann nach ausdrücklicher Freigabe ein Dashboard auf Anfrage automatisch als Bild abrufen. Dafür wird einmalig der optionale Aufnahmedienst benötigt. Die Einrichtung und Freigaben erfolgen unter **Bildfreigaben**.

- **Home Assistant OS:** Öffne **Einstellungen → Apps → App installieren → Menü (⋮) → Repositories**. Füge `https://github.com/Bigdeath/ha-mcp-forge` als App-Repository hinzu (das gleiche Repository wie für die Integration). Installiere **HA MCP Forge Dashboard Renderer** und starte die App. Falls sie noch nicht sichtbar ist, wähle im App-Store **Nach Updates suchen**. Verbinde anschließend den erkannten Dienst in HA MCP Forge unter **Bildfreigaben**.
- **Home Assistant Container:** Nutze in Portainer einen Git-Stack mit `host-extension/compose-renderer.yaml` aus dem zugehörigen Repository. Setze das tatsächliche Home-Assistant-Konfigurationsverzeichnis (`FORGE_HA_CONFIG_ROOT`). Nach dem Start erscheint der Dienst unter **Bildfreigaben**.

Die App installiert automatisch den benötigten Browser. Es gelten die [Nutzungsbedingungen für Google Chrome](https://www.google.com/chrome/terms/).

Administrator-Dashboards und benutzerspezifische Ansichten können für ein ausgewähltes Profil freigegeben werden. Individuell eingeschränkte Entitätsrechte werden dabei nicht unterstützt. Kamerastandbilder und go2rtc benötigen keinen separaten Aufnahmedienst.

Öffne private Protokoll- und Aufnahmedienste niemals zum Internet.

[Einrichtung und Bedienung](forge-user-guide-de.md) · [Schnittstellenreferenz](api.md)
