# HA MCP Forge – Einrichtung und Bedienung

Deutsch · [English](forge-user-guide-en.md) · [Startseite](../README.md)

Installiere HA MCP Forge in Home Assistant und verbinde die gewünschten KI-Assistenten. Alle Zugänge und Berechtigungen verwaltest du dort.

## Voraussetzungen

- Home Assistant OS oder Home Assistant Container ab Home Assistant Core 2026.10.2. Beachte die getesteten Installationsvarianten.
- Administratorzugang zu Home Assistant.
- HACS oder Marketplace zur Installation und Aktualisierung der Integration.
- Ein KI-Assistent mit kompatiblem MCP-Transport und Anmeldung.

[Getestete Versionen und Installationsvarianten](platform-acceptance.md).

## 1. Installieren

1. Erstelle eine Sicherung von Home Assistant über dessen normale Sicherungsfunktion.
2. Öffne **Marketplace** in Home Assistant und füge `https://github.com/Bigdeath/ha-mcp-forge` als Integrationsrepository hinzu. Wenn du noch HACS verwendest, füge die gleiche Adresse dort unter Benutzerdefinierte Repositories als Integration hinzu. Installiere **HA MCP Forge**.
3. Starte Home Assistant neu.
4. Öffne **Einstellungen → Geräte & Dienste → Integration hinzufügen** und wähle **HA MCP Forge**.
5. Bestätige die Einrichtung als Administrator. HA MCP Forge erscheint in der Seitenleiste. Lege erst einen KI-Zugang an, wenn du ihn wirklich verwenden möchtest. Du kannst den Eintrag unter HA MCP Forge → Einstellungen → Anzeige ausblenden. Der direkte Weg bleibt Einstellungen → Geräte & Dienste → HA MCP Forge → Konfigurieren oder `/ha-mcp-forge`.


## 2. Einen KI-Assistenten verbinden

Öffne **HA MCP Forge → Einrichtung → Neuen KI-Zugang einrichten**. Lege für jeden Assistenten einen eigenen Zugang an. Wähle eine Verbindungsart und bei OAuth den Anbieter. Kopiere die angezeigte MCP-Adresse und das individuelle Anmeldepasswort bzw. den Schlüssel. Neue Zugänge dürfen zunächst nur lesen. Du kannst Schreibzugriff bei Bedarf erlauben. Wenn ein Zugang ein Gerät schaltet, erscheint sein gewählter Name im Home-Assistant-Entitätsverlauf. Bereits vorhandene Verlaufseinträge werden nicht nachträglich umgeschrieben.


Wähle die [KI-Anleitung](clients/index.md) und bei Bedarf den passenden [Fernzugriff](remote-access-de.md).

**Externe Verbindung (HTTPS/OAuth):**

1. Stelle sicher, dass der KI-Client die in HA MCP Forge angezeigte HTTPS-Adresse erreichen kann. Bei einer extern betriebenen KI muss sie aus dessen Netzwerk erreichbar sein. Eine öffentliche HA-Adresse ist keine Voraussetzung für eine rein lokale Nutzung.
2. Aktiviere den externen Zugang in HA MCP Forge bewusst. Standardmäßig ist er gesperrt.
3. Füge die MCP-Adresse in deinem KI-Assistenten als MCP-Verbindung hinzu.
4. Verwende die OAuth-Anmeldung und das OAuth-Anmeldepasswort. Prüfe den Client in der angezeigten Anmeldeseite.
5. Bitte die KI anschließend um eine harmlose Übersicht oder einen konkreten Entitätszustand.

Unter **Einrichtung → IP-Prüfung der KI-Anbieter** siehst du die zugelassenen IP-Bereiche für ChatGPT und Claude. Die ChatGPT-Liste wird automatisch aktualisiert. Claude verwendet die mit der Integration bereitgestellten [offiziellen Connector-IP-Bereiche](https://platform.claude.com/docs/en/api/ip-addresses). Die IP-Prüfung ersetzt die Anmeldung nicht.

Bei einem weiteren OAuth-Client kann unter **Clients → Erweiterte OAuth-Einstellungen** die exakte, vom Client angegebene Rückrufadresse hinzugefügt werden. Nur kompatible HTTPS- oder feste HTTP-Loopback-Rückrufadressen werden zugelassen. Entfernen einer Rückrufadresse widerruft die betroffenen Zugänge.

**Interne Verbindung (127.0.0.1):** Nutze den authentifizierten Loopback-Zugang innerhalb derselben Home-Assistant-Netzwerkumgebung. Für andere Geräte im eigenen Netz ist vertrautes HTTPS zu bevorzugen. Falls dein lokaler Client ausschließlich HTTP unterstützen kann, lässt sich die explizite LAN-Verbindung mit genau festgelegter lokaler Adresse, Subnetz und separatem Schlüssel aktivieren. HTTP ist unverschlüsselt; niemals ins Internet freigeben. Bei HA Container muss die gewählte Adresse tatsächlich im Container-Netz verfügbar sein.

Wenn die Verbindung bereits funktioniert, richte sie nicht bei jedem Update erneut ein. Aktualisiere das Funktionsverzeichnis eines Clients bei tatsächlichen MCP-Änderungen. Bei einer tatsächlichen Änderung der Werkzeuge oder des Vertrags nach einem Update erscheint nach dem Home-Assistant-Neustart ein Hinweis in HA und in der HA MCP Forge-Übersicht. Öffne dort die Einrichtungsanleitung, aktualisiere die Werkzeuge in allen betroffenen KI-Clients und markiere den Hinweis als erledigt. Normale Updates ohne Werkzeugänderung erfordern keine erneute Anmeldung. Die erste Installation legt nur den Vergleichsstand fest.

## 3. HA MCP Forge verwalten

| Bereich | Zweck |
| --- | --- |
| Übersicht | Anfragen, Laufzeiten, Fehler und geschätztes MCP-Datenvolumen sehen. |
| Aktivitäten | Anfragen und ausgeführte Änderungen nachvollziehen, filtern und Details aufklappen. Neue Sammelabfragen zeigen ihre einzelnen Befehle und strukturierten Ziele; Freitext, sensible Parameter und Antworten werden nicht gespeichert. |
| Freigaben | Genauen Auftrag prüfen und entscheiden; HA-Reparaturdialoge und optional direkte Aktionen in der Companion App. |
| Wissen | Technische Notizen, Entscheidungen und Aufgaben lokal suchen, bearbeiten und archivieren. |
| Einrichtung | Adresse, Anmeldung und Hinweise zum verbundenen KI-Assistenten. |
| Clients | Registrierte Verbindungen, Anmeldungen und deren Rechte prüfen. |
| Bildfreigaben | Kameras, Bilder und Dashboard-Aufnahmen freigeben. |
| Benachrichtigungen | Hinweise und Freigaben an ausgewählte Dienste konfigurieren. |
| Einstellungen | Externen Zugang, Berechtigungen, Anzeige verwalten. |
| Optionale Verbindungen | Verbundene Dienste und Protokollquellen verwalten. |
| Deinstallation | Datenaufbewahrung und Entfernen der Integration. |

Die Übersicht zeigt geschätzte Eingabe- und Ausgabetokens seit Beginn der Aufzeichnung sowie für den laufenden Kalendermonat in deiner Home-Assistant-Zeitzone. Die Token-Schätzung basiert auf dem über MCP übertragenen Datenvolumen und ist kein Anbieter-Kontingent und keine Abrechnung. Die tatsächliche Nutzung hängt vom KI-Modell und Anbieter ab.

### Berechtigungen

Normale Lesezugriffe, Gerätebedienung und gewöhnliche Konfigurationsarbeiten sollen nicht ständig eine zusätzliche HA MCP Forge-Freigabe benötigen. Technische Prüfungen bleiben aktiv. Für die folgenden Gruppen kannst du jeweils erlauben, bestätigen oder sperren:

- Home Assistant neu starten
- Hostsystem neu starten
- Einzelne Dienste neu starten
- Updates vorhandener Komponenten
- Neue Komponenten installieren
- Destruktive Änderungen, Datenmigrationen und Wiederherstellungen
- Zugänge und Sicherheit

Freigaben sind an den konkreten Auftrag gebunden. Ein geändertes Ziel oder geänderter Inhalt verlangt eine neue Prüfung. Alle sieben kritischen Gruppen verlangen bei einer neuen Installation standardmäßig eine Bestätigung; vorhandene Einstellungen bleiben bei Updates erhalten.

Unter **Clients → KI-Zugänge** kannst du bestehende Verbindungen umbenennen, sperren, ihre Schreibrechte ändern, Zugangsdaten abrufen und kritische Aktionen zusätzlich einschränken. Es gilt die strengere Regel aus den gemeinsamen Einstellungen und dem jeweiligen Zugang. Unter **Anmeldungen und zusätzliche Rechte** findest du die zugehörigen OAuth-Anmeldungen und weitere Einschränkungen auf einzelne Entitäten. Bestätige die gewählte Änderung. Ein widerrufener Zugang verlangt eine neue Anmeldung. Bei einer Passwortrotation wird nur der ausgewählte Zugang erneuert, mit den globalen OAuth-Schaltflächen dagegen alle OAuth-Zugänge. Der externe Zugang lässt sich sperren, ohne die lokale Verwaltung oder Home Assistant abzuschalten.

**Neustart nach einem Update:** Aktiviere diese eigene Regel nur, wenn HA MCP Forge nach einem autorisierten, nachweislich benötigten Integrationsupdate auch den daraus erforderlichen HA-Neustart auslösen darf. Ohne diese Einstellung gilt die normale Neustartregel. Sie erlaubt weder Neuinstallationen noch einen Hostneustart.

Ein in Home Assistant deaktivierter HA MCP Forge-Zugang ist auch für MCP gesperrt. Die eigene Freigabeeinstellung des Zugangs bleibt erhalten. Beim erneuten Aktivieren in Home Assistant wird nur diese zusätzliche Sperre aufgehoben. Ein in HA MCP Forge gesperrter Zugang bleibt gesperrt.

### Wissensspeicher und Benachrichtigungen

Der Wissensspeicher gehört zu HA MCP Forge und wird lokal in Home Assistant gespeichert. Jeder kompatible KI-Client kann technische Einträge gezielt suchen und nur bei Bedarf die vollständigen Inhalte lesen. Er ist keine automatische vollständige Chat-Historie. Wissen, Entscheidungen, Aufgaben und gelöste Probleme werden getrennt dargestellt. Wissen läuft nicht automatisch ab. Oben und unten stehen Seitennavigation und Statuskennzeichen bereit. Unter Wissensspeicher bereinigen kannst du abgeschlossene oder alle aktiven Einträge archivieren. Archivierte Einträge bleiben wiederherstellbar; erst das ausdrücklich bestätigte Leeren des Archivs löscht sie endgültig. Speichere keine Passwörter oder Zugangsdaten darin.

Die Übersicht zeigt die Antwortzeit der letzten zehn Anfragen von heute und den Durchschnitt des laufenden Monats. Ein Zähler neben **Freigaben** zeigt offene Anfragen an. Im Freigabearchiv kannst du nach Ergebnis, Client oder Zeitraum filtern, suchen und Details einzeln öffnen. Im Reiter Wissen werden zunächst offene, aktive Einträge angezeigt. Bei ausstehenden kritischen Freigaben erscheint ein HA-Reparaturdialog. Im Reiter **Benachrichtigungen** kannst du Hinweise in Home Assistant ein- oder ausschalten, mehrere Geräte aktiver Administratoren mit der Home Assistant App für direkte Freigaben und mehrere vorhandene Benachrichtigungsdienste wie Gotify für reine Hinweise auswählen. Nur die ausgewählten App-Geräte erhalten Freigeben, Ablehnen und Details. Die erste gültige Entscheidung gilt für alle Geräte. Die Meldungen werden über die App auf allen beteiligten Geräten entfernt; die tatsächliche Entfernung hängt von der [App und Plattform](https://companion.home-assistant.io/docs/notifications/notifications-basic/#clearing) ab. Andere Benachrichtigungsdienste erhalten nur Hinweise. Die HA-Web-Benachrichtigungsleiste selbst bietet keine direkten Aktionsbuttons. Keine automatische Benachrichtigung anderer Geräte.

## 4. Optionale Verbindungen

- **Node-RED:** Verbindung zum vorhandenen Dienst testen; falls nötig dessen Benutzername/Passwort oder API-Token eingeben. Lesen und Schreiben hängen von den vorhandenen Rechten ab.
- **Zigbee2MQTT:** Aktuelle Meldungen über die vorhandene MQTT-Verbindung lesen. Unter **Optionale Verbindungen** kannst du das Basis-Topic anpassen (Standard: `zigbee2mqtt`). Die letzten höchstens 500 Meldungen bleiben maximal eine Stunde im Speicher. Für ältere Meldungen nutze eine der [unterstützten Protokollquellen](host-extension.md#protokolle-zur-fehlersuche).
- **Eigene Protokolle:** Unter **Optionale Verbindungen → Freigegebene Protokolle → Protokoll hinzufügen** nach erreichbaren Dateien suchen, eine auswählen und die Freigabe bestätigen. Alternativ einen vollständigen Dateipfad innerhalb von Home Assistant eingeben. Die KI kann nur erlaubte Quellen lesen. Sperren behält die Einstellungen, Entfernen löscht nur die Freigabe. [Dateien erreichbar machen](host-extension.md#eigene-protokolle).
- **Node-RED-Protokolle:** Fehler und Meldungen aus einer erreichbaren App oder einer ausdrücklich bereitgestellten Protokolldatei prüfen. [Protokollzugriff einrichten](host-extension.md#node-red).
**Weitere Diagnosen:** MQTT-Geräte, Bluetooth-Scanner, Home Assistant Link und Assist-Ausführungen lassen sich gezielt prüfen. Es werden weder MQTT-Nachrichteninhalte noch Sprachtranskripte oder Kontodaten ausgegeben. Details findest du in der [Schnittstellenreferenz](api.md).

- **Node-RED-Paketupdates:** Öffne unter **Optionale Verbindungen → Node-RED** die Paketupdates. Installierte Erweiterungen werden automatisch angezeigt. Wähle je Erweiterung **Informieren** oder **Nicht informieren**. Nur ausgewählte Paketnamen werden bei der öffentlichen npm-Paketquelle geprüft. Verfügbare Updates erscheinen in der normalen Home-Assistant-Updateübersicht. Installiere sie bewusst, nicht automatisch.
- **Matter Hub:** Verbindung mit passenden Zugangsdaten einrichten. HA MCP Forge liest Brücken, Kompatibilitätswarnungen, Diagnosen, Zuordnungen und Logs und schlägt mögliche Korrekturen vor. Es verändert die Brücke nicht selbst.
- **go2rtc:** Interne Adresse und bei Bedarf passende Anmeldung hinterlegen. Die registrierten Stream-Namen auswählen, deren JPEG-Standbilder der KI zugänglich sein sollen.

### Kameras und Dashboard-Aufnahmen

Unter **Bildfreigaben** wählst du ausdrücklich aus, welche Kameras, Bildquellen, Dashboard-Ansichten und Aufnahmen zugänglich sein dürfen. Erkannte, in Home Assistant deaktivierte Kameras sind mit „HA deaktiviert“ gekennzeichnet. Erkannte go2rtc-Streams können erst nach erfolgreicher Verbindungsprüfung freigegeben werden. Mit „Öffnen“ springst du direkt zum Dashboard. Eine ganze Dashboard-Aufnahme enthält die sichtbaren Inhalte, also gegebenenfalls auch persönliche Daten. Unteransichten haben eigene Freigaben.

Installiere und starte bei Bedarf den [optionalen Aufnahmedienst](host-extension.md#dashboard-aufnahmen). Verbinde ihn direkt in den Bildfreigaben. HA MCP Forge kann die ausgewählten Dashboards auf Anfrage automatisch aufnehmen.

Für einen gezielten Vergleich wähle eine Benutzersicht. Je Dashboard oder Ansicht stehen **Sperren**, **Nachfragen** und **Dauerhaft erlauben** zur Auswahl. Standardmäßig sind Benutzerprofile gesperrt. Die Seitenleiste lässt sich separat freigeben. Die Aufnahme verwendet Sprache und Anzeigeeinstellungen des ausgewählten Profils. Auch bei einer ausdrücklich genehmigten Administratoransicht erhält der Aufnahmedienst nur einen kurzlebigen Nur-Lese-Zugang. Profile mit individuell eingeschränkten Entitätsrechten werden nicht nachgebildet. Funktionen, für die tatsächlich Administratorrechte erforderlich sind, können abweichen.

Die KI kann Desktop, Tablet, Smartphone oder eine eigene Auflösung zwischen 320 × 320 und 2560 × 1440 anfragen. Die Qualitätsstufe verändert die JPEG-Kompression; die Auflösung legst du getrennt über Breite und Höhe fest. Längere Dashboards werden in aufeinanderfolgenden Bildabschnitten angefragt.

## 5. Updates und Entfernen

Aktualisiere eine über HACS oder Marketplace installierte Komponente ausschließlich über den jeweiligen Installationsweg. Home Assistant meldet, wenn ein Neustart erforderlich ist. Warte gegebenenfalls auf laufende Sicherungen. Öffne nach dem Neustart HA MCP Forge erneut. Nur wenn noch die alte Ansicht erscheint, lade die Seite ohne Browser-Cache neu.

Um HA MCP Forge zu entfernen, wähle unter **Deinstallation**, ob HA MCP Forge-eigene Daten erhalten bleiben sollen, und entferne anschließend die Integration in Home Assistant. Zugangsdaten der MCP-Verbindung werden widerrufen. Deine übrige HA-Konfiguration bleibt bestehen. Deinstalliere anschließend die Paketdateien über den verwendeten Installationsmanager.

## Hilfe bei Problemen

- Kein Zugriff? Prüfe den externen Zugang, die Erreichbarkeit der Adresse und die genaue Rückrufadresse.
- Anfragen kommen an, aber Änderungen werden nicht durchgeführt? Sieh unter Freigaben und Zugriffsrechten nach.
- Ein optionaler Dienst fehlt? Verbinde ihn zunächst unter Einstellungen und prüfe Erreichbarkeit und Rechte.
- Uneindeutige Schreiboperationen werden im Journal angezeigt. HA MCP Forge kann eindeutige Fälle anhand von Audit und aktuellem Zustand prüfen. Eine Quittierung wiederholt den Auftrag nicht und behauptet keinen ungeprüften Erfolg.

[Startseite](../README.md) · [Sicherheit](../SECURITY.md) · [Externe Protokolle und Bildquellen](host-extension.md)

- [Verbindungen, Endpunkte und Server-ID](connections-de.md)
