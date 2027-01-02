<p align="center">
  <img src="docs/brand/forge-banner.png" alt="HA MCP Forge" width="660">
</p>

<h1 align="center">HA MCP Forge – Home Assistant mit KI</h1>

<p align="center">
  <a href="CHANGELOG.md"><img src="docs/brand/badge-version.svg" alt="Version"></a>
  <a href="docs/platform-acceptance.md"><img src="docs/brand/badge-ha.svg" alt="Home Assistant"></a>
  <a href="docs/platform-acceptance.md"><img src="docs/brand/badge-ci.svg" alt="Getestet mit Home Assistant"></a>
  <a href="https://github.com/Bigdeath/ha-mcp-forge/blob/main/LICENSE"><img src="docs/brand/badge-license.svg" alt="MIT license"></a>
</p>

<p align="center"><strong>Dein Smart Home. Deine KI. Deine Kontrolle.</strong><br>
Verwalte mehrere KI-Zugänge, nutze gespeichertes Wissen, finde Fehler auch in verbundenen Diensten und bestimme, welche Änderungen deine KI durchführen darf.</p>

<p align="center"><a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration" target="_blank" rel="noopener noreferrer"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="HA MCP Forge in Home Assistant öffnen und installieren" width="285"></a></p>

<p align="center"><a href="docs/forge-user-guide-de.md"><strong>Schritt-für-Schritt-Anleitung</strong></a> · <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration" target="_blank" rel="noopener noreferrer">Über HACS installieren</a></p>

<p align="center"><a href="#warum-ha-mcp-forge">Vorteile</a> · <a href="#ha-mcp-forge-im-vergleich">Vergleich</a> · <a href="#installation">Installation</a> · <a href="#was-kann-ha-mcp-forge">Funktionen</a> · <a href="#ki-verbinden">KI verbinden</a> · <a href="docs/remote-access-de.md">Fernzugriff</a> · <a href="docs/README.en.md">English</a></p>

> [!NOTE]
> **Ein paar Worte zum Projekt:** Im August 2026 habe ich mit der Entwicklung von HA MCP Forge begonnen. Nach mehreren Monaten Arbeit und Tests habe ich mich entschieden, das Projekt öffentlich zu machen – in einem neuen, aufgeräumten Repository ohne die alten Entwicklungsschritte, aber mit der bisherigen Versionsnummer.
>
> — Bigdeath
>
> <img src="docs/brand/forge-development-releases.png" width="240" alt="145 Releases im Entwicklungsrepository am 2. Januar 2027, aktuelle Version 4.5.6"><br>
> <sub>145 Releases im Entwicklungsrepository · Stand 02.01.2027</sub>

## Warum HA MCP Forge?

Für alle, die ihr Smart Home mit KI nicht nur bedienen, sondern dauerhaft verwalten und weiterentwickeln möchten.

<table class="forge-benefits"><tbody>
<tr><td width="50%" valign="top"><strong>🧠 Wissen, das bleibt</strong><br>Speichere Entscheidungen, gelöste Probleme und offene Aufgaben direkt in Home Assistant. Das Wissen bleibt auch für andere verbundene KI-Assistenten abrufbar.</td><td width="50%" valign="top"><strong>🛡️ Jede KI einzeln im Griff</strong><br>Eigene Anmeldedaten und Rechte je KI-Zugang. Sperre einzelne Verbindungen jederzeit oder bestätige kritische Änderungen direkt in Home Assistant bzw. der App.</td></tr>
<tr><td width="50%" valign="top"><strong>⚡ Weniger unnötige Tokens</strong><br>Finde beispielsweise alle Geräte mit weniger als 20 % Batterie. Filter und gebündelte Abfragen liefern gezielte Ergebnisse statt kompletter Datenlisten.</td><td width="50%" valign="top"><strong>🔍 Fehlersuche über Home Assistant hinaus</strong><br>Untersuche Node-RED-Flows, Zigbee2MQTT-Protokolle, Matter-Hub-Zuordnungen und go2rtc-Standbilder. Gib zusätzlich eigene Protokolldateien gezielt frei.</td></tr>
<tr><td width="50%" valign="top"><strong>📊 Aktivitäten und Nutzung im Blick</strong><br>Sieh, welcher KI-Zugang welche Anfragen und Änderungen ausgelöst hat – auch direkt im Entitätsverlauf. Verfolge Antwortzeiten und den geschätzten Tokenbedarf.</td><td width="50%" valign="top"><strong>👁️ Gezielte Bildfreigaben</strong><br>Gib einzelne Kameras, Dashboards oder Ansichten frei. Mit der optionalen Aufnahmefunktion sieht deine KI das tatsächlich angezeigte Dashboard.</td></tr>
</tbody></table>

<p class="forge-instance"><strong>Mehrere Smart Homes?</strong> Eine eindeutige Server-ID schützt zusätzlich vor versehentlich falsch adressierten Anfragen an deine Home-Assistant-Installationen.</p>

## HA MCP Forge im Vergleich

Der eingebaute MCP-Server von Home Assistant ermöglicht bereits viele nützliche KI-Funktionen. HA MCP Forge ergänzt diese Möglichkeiten, wenn du dein Smart Home mit KI umfassend verwalten, Wissen speichern und KI-Zugänge individuell kontrollieren möchtest.

<table class="forge-comparison"><thead><tr><th>Funktion</th><th>Eingebauter MCP-Server</th><th>HA MCP Forge</th></tr></thead><tbody>
<tr><th scope="row">Geräte steuern und Zustände lesen</th><td align="center">✅</td><td align="center">✅</td></tr>
<tr><th scope="row">Automationen, Skripte und Szenen erstellen / ändern</th><td>Lesen und ausführen</td><td align="center">✅</td></tr>
<tr><th scope="row">Dashboards erstellen und bearbeiten</th><td>Energie-Einstellungen</td><td align="center">✅</td></tr>
<tr><th scope="row">Kamerabilder und Dashboard-Aufnahmen</th><td>—</td><td><strong>Kamerabilder; optionale Dashboard-Aufnahmen</strong></td></tr>
<tr><th scope="row">Individuelle KI-Zugänge und Rechte</th><td>HA-Benutzer und Freigaben</td><td><strong>Eigene KI-Zugänge, Rechte und Sperren</strong></td></tr>
<tr><th scope="row">Kritische Änderungen bestätigen</th><td>Im KI-Assistenten, falls unterstützt</td><td><strong>Je KI-Zugang; Freigabe in HA oder App</strong></td></tr>
<tr><th scope="row">Lokaler KI-Wissensspeicher für Entscheidungen und Aufgaben</th><td>—</td><td align="center">✅</td></tr>
<tr><th scope="row">Anfragen, Antwortzeiten und Token-Schätzung</th><td>—</td><td align="center">✅</td></tr>
<tr><th scope="row">Kompakte Abfragen</th><td>Zustände und Statistiken</td><td><strong>Filter, Sammelabfragen, Aggregationen</strong></td></tr>
<tr><th scope="row">Gezielte Anbindung externer Dienste</th><td>Abhängig von HA-Integrationen</td><td><strong>Node-RED, Zigbee2MQTT, Matter Hub und go2rtc</strong></td></tr>
<tr><th scope="row">Schutz vor Verwechslung mehrerer HA-Systeme</th><td>—</td><td><strong>Eindeutige Server-ID je Anfrage</strong></td></tr>
</tbody></table>

Stand: 02.01.2027, Home Assistant 2026.12 und HA MCP Forge 4.5.6. ✅ = verfügbar; — = nicht als eigenständige Funktion dokumentiert. Optionale Funktionen erfordern die jeweilige Einrichtung.

Quellen: [Home Assistant MCP](https://www.home-assistant.io/integrations/mcp_server/) · [Home Assistant KI-Werkzeuge](https://www.home-assistant.io/integrations/llm/).

## Was ist HA MCP Forge?

Du hast Home Assistant bereits eingerichtet, aber eine neue Automation ist aufwendig, ein Dashboard fehlt oder ein Gerät macht Probleme? Mit HA MCP Forge kannst du deiner KI einfach in eigenen Worten sagen, was du möchtest.

HA MCP Forge verbindet Home Assistant über MCP (eine standardisierte Schnittstelle für KI-Assistenten) mit beispielsweise ChatGPT, Claude oder einer kompatiblen lokalen KI. Dein Assistent kann damit Informationen aus deinem Zuhause lesen, Zusammenhänge verstehen und auf Wunsch direkt Änderungen vornehmen. Du entscheidest, worauf er zugreifen und was er verändern darf.

<p align="center"><img src="docs/brand/forge-flow.svg" alt="Dein KI-Assistent verbindet sich über HA MCP Forge mit Home Assistant" width="780"></p>

HA MCP Forge ist eine eigenständige Home-Assistant-Integration und kein KI-Modell.

## Was kann HA MCP Forge?

| Deine Anfrage an die KI | Was möglich ist |
| --- | --- |
| „Wenn ich nach Hause komme und es draußen dunkel ist, soll das Licht im Flur angehen.“ | Geräte finden, eine passende Automation anlegen und prüfen. |
| „Warum geht das Licht manchmal nicht aus?“ | Automationen, Ausführungsverläufe und Fehlermeldungen untersuchen. |
| „Erstelle mir ein Dashboard für Stromverbrauch, Solarertrag und Energiekosten.“ | Sensoren finden und passende Karten und Ansichten anlegen. |
| „Welche Geräte haben einen niedrigen Batteriestand?“ | Geräte nach Batteriestand und Raum zusammenfassen. |
| „Meine Zigbee-Geräte reagieren nicht richtig. Was ist los?“ | Verfügbare Protokolle, Gerätezustände und Verbindungen prüfen. |
| „Ich habe eine Steckdose ersetzt. Kann ich die alte Energiehistorie behalten?“ | Historische Statistiken vergleichen und die Übernahme vorbereiten. |

Darüber hinaus stehen viele weitere Funktionen zur Verfügung:

| Bereich | Möglichkeiten |
| --- | --- |
| **Geräte & Entitäten** | Suchen, steuern, umbenennen und Räume, Etagen, Gruppen und Labels verwalten. |
| **Automationen, Szenen & Skripte** | Anlegen, lesen, bearbeiten, prüfen, ausführen und löschen. Auch Helfer und Blueprints verwalten. |
| **Dashboards** | Karten und Ansichten erstellen oder ändern; freigegebene Dashboards und Kamerabilder ansehen. |
| **Fehlersuche & Systempflege** | Fehler, Reparaturmeldungen, Verfügbarkeit, Integrationen, Updates und Protokolle untersuchen. |
| **Historie & Energie** | Messwerte und Statistiken auswerten, Datenmigrationen vorbereiten. |
| **Sicherungen** | Unterstützte Backups erstellen, prüfen und Wiederherstellungen vorbereiten. |
| **Kalender, Vorlagen & Assist** | Kalender, Vorlagen, ausgewählte Webdateien und verfügbare Sprachassistenten verwalten. |
| **Zusätzliche Dienste** | Je nach Installation unter anderem Node-RED, Zigbee2MQTT, Matter Hub und go2rtc einbinden. |

Der genaue Funktionsumfang hängt von deiner Home-Assistant-Installation, den vorhandenen Integrationen und deinen Berechtigungen ab.

<details class="forge-tool-list"><summary><strong>Alle 28 MCP-Werkzeuge anzeigen</strong></summary>

<p>Die 28 Werkzeuge bündeln viele Funktionen. Beispielsweise verwaltet ein Werkzeug Automationen, Skripte, Szenen und weitere Integrationen. Die tatsächlich verfügbaren Funktionen hängen von deinen Berechtigungen ab.</p>

<table><thead><tr><th>Bereich</th><th>Werkzeuge</th></tr></thead><tbody>
<tr><th scope="row">Abfragen &amp; Diagnose</th><td><code>ha_state_get</code>, <code>ha_state_search</code>, <code>ha_read_batch</code>, <code>ha_health</code></td></tr>
<tr><th scope="row">Geräte &amp; Integrationen</th><td><code>ha_service</code>, <code>ha_integration</code></td></tr>
<tr><th scope="row">Geräte, Entitäten &amp; Zuordnungen</th><td><code>ha_registry_read</code>, <code>ha_registry</code>, <code>ha_entity_migration</code>, <code>ha_helper_references</code></td></tr>
<tr><th scope="row">Helfer &amp; Einrichtung</th><td><code>ha_helper_read</code>, <code>ha_helper</code>, <code>ha_config_flow_read</code>, <code>ha_config_flow</code></td></tr>
<tr><th scope="row">Dashboards &amp; Bilder</th><td><code>ha_dashboard_manage</code>, <code>ha_dashboard_patch</code>, <code>ha_image_read</code></td></tr>
<tr><th scope="row">System, Energie &amp; Reparaturen</th><td><code>ha_system_config_read</code>, <code>ha_system_config</code>, <code>ha_repairs_read</code>, <code>ha_repairs</code></td></tr>
<tr><th scope="row">Node-RED &amp; Zigbee2MQTT</th><td><code>ha_nodered_read</code>, <code>ha_nodered</code>, <code>ha_z2m_logs</code></td></tr>
<tr><th scope="row">Dateien</th><td><code>ha_file_patch</code></td></tr>
<tr><th scope="row">Änderungen prüfen &amp; bündeln</th><td><code>ha_write_preflight</code>, <code>ha_write_batch</code></td></tr>
<tr><th scope="row">Assist &amp; Sprache</th><td><code>ha_assist_audio</code></td></tr>
</tbody></table>
</details>

## Installation

<p align="center"><a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration" target="_blank" rel="noopener noreferrer"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="HA MCP Forge in Home Assistant installieren" width="285"></a></p>

**Du brauchst:** Home Assistant, einen Administratorzugang, Marketplace (bzw. HACS bei älteren Installationen) und einen kompatiblen KI-Assistenten. [Kompatibilität prüfen](docs/platform-acceptance.md).

1. Öffne in Home Assistant **Marketplace** und füge das Repository `https://github.com/Bigdeath/ha-mcp-forge` als Integration hinzu. Wenn du noch HACS verwendest, öffne **HACS → Benutzerdefinierte Repositories**, füge dieselbe Adresse hinzu und wähle die Kategorie Integration.
2. Installiere **HA MCP Forge**.
3. Starte Home Assistant neu. Öffne **Einstellungen → Geräte & Dienste → Integration hinzufügen** und wähle **HA MCP Forge**. Bestätige die Einrichtung.
4. In der Home-Assistant-Seitenleiste findest du jetzt **HA MCP Forge**. Dort richtest du im nächsten Schritt den Zugang für deine KI ein.

[Ausführliche Einrichtungsanleitung](docs/forge-user-guide-de.md) · [Kompatibilität](docs/platform-acceptance.md)

## KI verbinden

Öffne **HA MCP Forge → Einrichtung → Neuen KI-Zugang einrichten**. Erstelle für jeden Assistenten einen eigenen Zugang. HA MCP Forge zeigt dir die passende Adresse und das zugehörige Anmeldepasswort bzw. den Zugangsschlüssel an. Das ist **nicht** das Passwort deines Home-Assistant-Kontos.

| KI-Assistent | Schritt-für-Schritt-Anleitung |
| --- | --- |
| **ChatGPT** | [Mit ChatGPT verbinden](docs/clients/chatgpt.md) |
| **Claude** | [Mit Claude verbinden](docs/clients/claude.md) |
| **Lokale oder andere KI** | [Passende Verbindung auswählen](docs/connections-de.md) |

**Nutzt du eine KI im Internet?** Sie muss deinen HA MCP Forge-Zugang über HTTPS erreichen können. Wähle die für dich passende [Fernzugriffsanleitung](docs/remote-access-de.md), beispielsweise für einen eigenen Domainnamen, Reverse-Proxy oder Home Assistant Link. Bei einer rein lokalen KI ist keine öffentliche Internetadresse nötig. **Home Assistant muss nicht komplett ins Internet:** Du kannst [nur HA MCP Forge über eine eigene HTTPS-Adresse freigeben](docs/remote-access-de.md#nur-ha-mcp-forge-freigeben).

<p align="center"><img src="docs/brand/forge-oauth.png" alt="Anmeldung eines KI-Assistenten in HA MCP Forge" width="680"></p>

Teste die Verbindung mit einer einfachen Frage: **„Welche Räume und Geräte findest du in meinem Home Assistant?“**

## Alles im Blick

<p align="center"><img src="docs/brand/forge-overview.png" alt="HA MCP Forge in Home Assistant mit Übersichtsstatistiken" width="100%"></p>
<p align="center"><sub>Beispielansicht mit fiktiven Daten.</sub></p>

- **Übersicht & Aktivitäten:** Sieh, wie häufig deine KI auf Home Assistant zugreift, was sie anfragt und welche Änderungen sie ausgeführt hat. Antwortzeiten und geschätztes Datenvolumen helfen beim Überblick; die Token-Schätzung ist keine Abrechnung deines KI-Anbieters.
- **Freigaben:** Entscheide bei kritischen Aufträgen, ob sie durchgeführt werden sollen. Ausstehende Entscheidungen sind direkt sichtbar; auf Wunsch erhältst du Freigabe und Ablehnung in der Home-Assistant-App.
- **Wissen:** Speichere Aufgaben, Entscheidungen, technische Notizen und gelöste Probleme lokal, damit auch spätere KI-Assistenten darauf zurückgreifen können.
- **KI-Zugänge:** Verwalte einzelne Assistenten, ihre Berechtigungen und Zugänge. Du kannst einen Zugang jederzeit sperren oder widerrufen.
- **Bildfreigaben:** Bestimme, welche Kamerabilder und Dashboards deine KI sehen darf.

## Du behältst die Kontrolle

Neue KI-Zugänge dürfen zunächst nur lesen. Schreibzugriff kannst du pro Zugang erlauben. Für kritische Aktionen wie Neustarts, Updates, Installationen, Löschungen und Wiederherstellungen entscheidest du, ob sie erlaubt, bestätigt oder gesperrt werden sollen. Gewöhnliche Arbeiten benötigen nicht jedes Mal dieselbe Bestätigung.

Der externe Zugang ist nach der Installation gesperrt, bis du ihn freigibst. Du kannst ihn jederzeit abschalten, ohne Home Assistant oder die lokale Verwaltung zu unterbrechen. Daten, die du einem KI-Assistenten zur Verfügung stellst, können von dessen Anbieter verarbeitet werden.

[Mehr zu Berechtigungen und Sicherheit](SECURITY.md)

## Optionale Erweiterungen

Ergänze bei Bedarf weitere Funktionen:

| Dienst | Nutzen |
| --- | --- |
| **HA MCP Forge Dashboard Renderer** | Ermöglicht deiner KI, freigegebene Home-Assistant-Dashboards als Bilder zu betrachten. |
| **Node-RED** | Bestehende Flows prüfen und unterstützte Funktionen verwalten. |
| **Zigbee2MQTT** | Verfügbare Protokolle zur Fehlersuche lesen. |
| **Matter Hub** | Gerätezuordnungen und Kompatibilitätsprobleme prüfen. |
| **go2rtc** | Standbilder freigegebener Kamerastreams abrufen. |

[Optionale Dienste einrichten](docs/host-extension.md)

## Häufige Fragen

<details><summary><strong>Funktioniert HA MCP Forge auch ohne Cloud?</strong></summary>

Ja, mit einem kompatiblen lokalen KI-Assistenten. HA MCP Forge läuft in deinem Home Assistant. Bei einer lokalen Verbindung müssen deine Daten nicht an einen Cloud-KI-Anbieter übermittelt werden. [Lokale Verbindung einrichten](docs/remote-access-de.md#nur-im-eigenen-netz).
</details>

<details><summary><strong>Kann ich HA MCP Forge auf Home Assistant Green verwenden?</strong></summary>

Die Integration ist für Home Assistant OS und Home Assistant Container ausgelegt. Home Assistant Green wurde noch nicht separat auf echter Hardware geprüft. [Getestete Versionen und Installationsvarianten](docs/platform-acceptance.md).
</details>

<details><summary><strong>Ist HA MCP Forge kostenlos?</strong></summary>

Ja. HA MCP Forge ist kostenlos und Open Source unter der MIT-Lizenz. Dein KI-Anbieter oder ein freiwillig genutzter Fernzugriff kann separate Kosten verursachen.
</details>

<details><summary><strong>Wie aktualisiere ich HA MCP Forge?</strong></summary>

Über Marketplace bzw. HACS. Wenn sich die KI-Werkzeuge ändern, informiert dich HA MCP Forge darüber. Normale Updates erfordern keine erneute Anmeldung deines KI-Assistenten.
</details>

## Dokumentation & Hilfe

| | |
| --- | --- |
| 📖 [Einrichtung und Bedienung](docs/forge-user-guide-de.md) | Schritt für Schritt durch Installation und alle Bereiche. |
| 🌐 [Fernzugriff](docs/remote-access-de.md) | Verbindung passend zu deinem Heimnetz einrichten. |
| 🤖 [KI-Assistenten](docs/clients/index.md) | ChatGPT, Claude und weitere Verbindungsarten. |
| 🧩 [Optionale Funktionen](docs/host-extension.md) | Dashboard-Aufnahmen und externe Protokolle. |
| 🛡️ [Sicherheit](SECURITY.md) | Berechtigungen, Zugriff und Datenschutz. |
| 📝 [Änderungen](CHANGELOG.md) | Was sich mit einer neuen Version ändert. |
| 🇬🇧 [English](docs/README.en.md) | English documentation. |

<div align="center">
  <p><strong>Schmiede dein Smart Home. So, wie du es dir vorstellst.</strong></p>
  <p>Ein unabhängiges Open-Source-Projekt für Home Assistant von Bigdeath · <a href="https://github.com/Bigdeath/ha-mcp-forge/blob/main/LICENSE">MIT-Lizenz</a></p>
</div>

<p align="center"><a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=Bigdeath&amp;repository=ha-mcp-forge&amp;category=integration" target="_blank" rel="noopener noreferrer"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="HA MCP Forge in Home Assistant installieren" width="285"></a></p>
