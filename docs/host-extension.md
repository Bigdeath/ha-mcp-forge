# Optionale externe Log- und Bildquellen

Deutsch · [English](host-extension-en.md) · [Startseite](../README.md)

HA MCP Forge liest verfügbare Protokolle über Home Assistant und seine direkt erreichbaren Dienste.

## Protokolle zur Fehlersuche

Du kannst deine KI bitten, Fehler in Zigbee2MQTT und Node-RED zu untersuchen. Welche Meldungen sie lesen kann, hängt von der jeweiligen Installation ab.

### Zigbee2MQTT

- **Aktuelle Meldungen:** HA MCP Forge nutzt die vorhandene MQTT-Verbindung von Home Assistant. Prüfe unter **Einstellungen → Optionale Verbindungen** das Zigbee2MQTT-Basis-Topic (normalerweise `zigbee2mqtt`). Die KI kann nur Meldungen lesen, die tatsächlich über MQTT empfangen wurden.
- **Home Assistant OS:** Ist die passende Zigbee2MQTT-App erkannt und erreichbar, können deren verfügbare Protokolle gelesen werden.
- **Home Assistant Container:** Wenn du ältere Meldungen benötigst, kannst du den tatsächlichen Zigbee2MQTT-Logordner schreibgeschützt in den Home-Assistant-Container einbinden. Verwende als Ziel den Ordner `/config/zigbee2mqtt/log` (bei einer abweichenden HA-Konfiguration den entsprechenden Unterordner). Der Quellpfad auf deinem Host kann beliebig sein. Zigbee2MQTT muss dort Dateien namens `log.log` oder `log.txt` schreiben; Unterordner werden berücksichtigt.
  Beispiel für die zusätzliche Volume-Zuordnung in deinem vorhandenen Home-Assistant-Stack:

  ```yaml
  volumes:
    - /dein/zigbee2mqtt/log:/config/zigbee2mqtt/log:ro
  ```

  Ersetze den Beispiel-Quellpfad durch deinen tatsächlichen Logordner. Belasse deine vorhandenen Volumes unverändert. Erstelle den Home-Assistant-Container aus dem aktualisierten Stack neu, damit die Zuordnung übernommen wird. Prüfe anschließend die erkannte Quelle unter **Optionale Verbindungen** und bitte deine KI, die letzten Zigbee2MQTT-Logmeldungen zu lesen.

### Node-RED

Für eine erkannte und erreichbare Node-RED-App unter Home Assistant OS können aktuelle Protokolle gelesen werden. Bei einer externen Installation kann eine Textlogdatei schreibgeschützt unter `nodered/log/node-red.log` im Home-Assistant-Konfigurationsordner bereitgestellt werden. Node-RED muss diese Datei tatsächlich schreiben. Ohne Freigabe der Protokollinhalte werden nur Zeit- und Meldungsstufen ausgegeben.

HA MCP Forge 4.5.3 erkennt keine beliebigen weiteren Logdateien automatisch. Gib deshalb nur die für diese Funktionen benötigten Logquellen frei, nicht etwa den gesamten Host.

## Dashboard-Aufnahmen

HA MCP Forge kann nach ausdrücklicher Freigabe ein Dashboard auf Anfrage automatisch als Bild abrufen. Dafür wird einmalig der optionale Aufnahmedienst benötigt. Die Einrichtung und Freigaben erfolgen unter **Bildfreigaben**.

- **Home Assistant OS:** Öffne **Einstellungen → Apps → App installieren → Menü (⋮) → Repositories**. Füge `https://github.com/Bigdeath/ha-mcp-forge` als App-Repository hinzu (das gleiche Repository wie für die Integration). Installiere **HA MCP Forge Dashboard Renderer** und starte die App. Falls sie noch nicht sichtbar ist, wähle im App-Store **Nach Updates suchen**. Verbinde anschließend den erkannten Dienst in HA MCP Forge unter **Bildfreigaben**.
- **Home Assistant Container:** Nutze in Portainer einen Git-Stack mit `host-extension/compose-renderer.yaml` aus dem zugehörigen Repository. Setze das tatsächliche Home-Assistant-Konfigurationsverzeichnis (`FORGE_HA_CONFIG_ROOT`). Nach dem Start erscheint der Dienst unter **Bildfreigaben**.

Die App installiert automatisch den benötigten Browser. Es gelten die [Nutzungsbedingungen für Google Chrome](https://www.google.com/chrome/terms/).

Administrator-Dashboards und benutzerspezifische Ansichten können für ein ausgewähltes Profil freigegeben werden. Individuell eingeschränkte Entitätsrechte werden dabei nicht unterstützt. Kamerastandbilder und go2rtc benötigen keinen separaten Aufnahmedienst.

Öffne private Protokoll- und Aufnahmedienste niemals zum Internet.

[Einrichtung und Bedienung](forge-user-guide-de.md) · [Schnittstellenreferenz](api.md)
