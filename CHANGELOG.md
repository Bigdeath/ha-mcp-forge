# Versionsverlauf – HA MCP Forge

## [4.5.6]

**Einfachere Verwaltung, bessere Übersicht und mehr Möglichkeiten bei Freigaben.**

Dieses Update enthält auch die Neuerungen der Versionen 4.5.4 und 4.5.5. Bestehende Zugänge, Einstellungen und Freigaben bleiben erhalten.

### Neue Funktionen

- **Mehrere Geräte für Freigaben:** Wähle mehrere Geräte von Home-Assistant-Administratoren mit der Companion App aus. Jedes ausgewählte Gerät erhält die Möglichkeit, einen Auftrag freizugeben, abzulehnen oder die Details zu öffnen. Die erste gültige Entscheidung gilt für alle. Danach sendet HA MCP Forge einen Löschbefehl für genau diese Meldung an alle beteiligten Geräte. Je nach App und Betriebssystem kann die Entfernung verzögert sein.
- **Mehrere Benachrichtigungsdienste:** Zusätzlich lassen sich mehrere vorhandene Dienste wie Gotify oder Telegram für reine Hinweise auswählen. Sie bieten keine direkte Freigabe. Companion-Geräte werden nicht doppelt in dieser Liste angezeigt.
- **Node-RED-Updates:** Installierte Erweiterungen werden automatisch erkannt und mit ihrer Version angezeigt. Wähle pro Erweiterung, ob du über Updates informiert werden möchtest. Nur ausgewählte Pakete werden bei der öffentlichen Paketquelle geprüft; verfügbare Updates erscheinen in Home Assistant. Es wird nichts automatisch installiert.
- **Monatliche Tokenübersicht:** Die Übersicht zeigt geschätzte Eingabe- und Ausgabetokens seit Beginn der Aufzeichnung sowie für den laufenden Kalendermonat. Die Monatswerte werden anhand der Home-Assistant-Zeitzone ermittelt. Es handelt sich um Schätzwerte des übertragenen Datenvolumens, nicht um die Abrechnung oder das Kontingent deines KI-Anbieters.
- **IP-Prüfung auf einen Blick:** ChatGPT und Claude werden unabhängig vom ausgewählten Assistenten in der Einrichtung angezeigt. Die jeweiligen IP-Bereiche lassen sich aufklappen. Für ChatGPT wird der letzte erfolgreiche automatische Abruf angezeigt; Claude verwendet eine mit der Integration bereitgestellte, geprüfte Liste. Die Anmeldung bleibt zusätzlich erforderlich.

### Verbesserungen der Bedienung

- **Einrichtung und Clients klar getrennt:** Die Einrichtung hilft beim Anlegen und Verbinden neuer KI-Zugänge. Alle bestehenden Zugänge werden unter Clients verwaltet, einschließlich Zugangsdaten, Schreibrechten, Sperren und kritischen Berechtigungen. Zugehörige Anmeldungen und zusätzliche Rechte findest du direkt beim jeweiligen Zugang, statt dieselbe Verbindung an mehreren Stellen suchen zu müssen.
- **Eigener Reiter für optionale Verbindungen:** Die Einrichtung von Node-RED, Matter Hub und go2rtc sowie die Protokollfreigaben und Zigbee2MQTT-Optionen sind jetzt gesammelt in einem eigenen Reiter erreichbar.
- **Verbindungsarten verständlicher beschriftet:** Intern (127.0.0.1) ist für Programme in derselben Home-Assistant-Umgebung vorgesehen. LAN ist für andere Geräte im Heimnetz. HTTPS bleibt die verschlüsselte Verbindungsart. Die Beschreibung und die Auswahl verwenden diese Begriffe einheitlich.
- **Bildfreigaben:** Dashboards und Ansichten stehen oberhalb der Kamera- und Bildentitäten. Die vorhandenen Freigaben bleiben unverändert.
- **Aufgeräumte Einstellungen:** Überflüssige Hinweise entfallen, Abstände und Schaltflächen sind einheitlicher ausgerichtet. Vorhandene und neue Zugänge sind klar voneinander getrennt. Der alternative Installationslink ist eindeutig mit „Über HACS installieren“ beschriftet.

### Ebenfalls enthalten seit 4.5.3

- Individuelle KI-Namen im Home-Assistant-Entitätsverlauf, kompaktere Systemprotokolle, gezielte Freigaben für erreichbare Logdateien und getrennte historische und Live-Protokolle von Zigbee2MQTT.
- Standardmäßige Neustart-Hinweise nach einer manuellen Aktualisierung, verbesserte Rückmeldung beim HTTPS-Verbindungstest und angepasste Ladezustandsprüfung bei umfangreichen Dashboard-Aufnahmen.

[Schritt-für-Schritt-Anleitung](docs/forge-user-guide-de.md) · [English release notes](docs/site/changes-en.md)

## [4.5.5]

### Neue Funktionen

- **Erreichbare Protokolldateien finden:** Unter den optionalen Verbindungen kannst du nach verfügbaren Logdateien suchen, sie auswählen und verständlich benennen. Eine Datei wird erst nach deiner ausdrücklichen Freigabe für KI-Verbindungen lesbar. Alternativ kannst du den Dateipfad innerhalb von Home Assistant selbst eingeben.
- **Protokollfreigaben einzeln steuern:** Ein eingerichtetes Protokoll lässt sich sperren und später wieder erlauben, ohne Name oder Pfad neu eintragen zu müssen. Entfernen löscht nur die Freigabe, nicht die Protokolldatei.
- **Zigbee2MQTT:** Gespeicherte Meldungen und Live-Meldungen über MQTT sind in einer gemeinsamen Karte zusammengefasst. Beide Zugriffsarten lassen sich unabhängig voneinander erlauben oder sperren. Die Geräte und ihre Automationen bleiben dabei unverändert.

### Verbesserungen

- Verständliche Anleitung zum Bereitstellen externer Protokolldateien für Home Assistant OS und Home Assistant Container, einschließlich eines schreibgeschützten Beispiels.
- Einheitliche Formulare und Auswahlmöglichkeiten, klar getrennte Bereiche für bestehende und neue Protokolle.
- Der HTTPS-Verbindungstest zeigt neben der Meldung direkt am Button an, ob der Test erfolgreich war oder fehlgeschlagen ist.
- Der Status des externen Zugriffs ist eindeutig als aktiv oder gesperrt gekennzeichnet.

## [4.5.4]

### Neue Funktionen

- **Wer hat etwas geändert?** Änderungen durch eine KI-Verbindung werden mit dem Namen des jeweiligen Zugangs im Home-Assistant-Verlauf zugeordnet. So kannst du bei unterstützten Aktionen direkt an der betroffenen Entität erkennen, welche KI beispielsweise ein Licht geschaltet hat. Unterschiedlich benannte Verbindungen bleiben unterscheidbar.
- **Individuelle Logquellen:** Gib einzelne, in Home Assistant erreichbare Protokolldateien ausdrücklich für lesenden KI-Zugriff frei. Die KI kann gezielt nach Meldungen suchen, ohne sämtliche Protokolle lesen zu müssen. Freigaben lassen sich wieder entziehen.
- **Kompaktere Systemprotokolle:** Systemmeldungen werden standardmäßig übersichtlicher und mit weniger übertragenen Daten zurückgegeben. Bei Bedarf kann die KI weiterhin ausführliche Details abrufen.

### Verbesserungen und Fehlerbehebungen

- Nach einer manuell installierten Aktualisierung wird in Home Assistant wieder ein Reparaturhinweis mit der erforderlichen Neustartoption angezeigt. Home Assistant wird nicht ungefragt neu gestartet.
- **Aufnahmedienst 0.1.15:** Bei aufwendigen Dashboard-Aufnahmen wird der Ladezustand mit angepassten Intervallen geprüft. Die ausgewählte Ansicht und Bildgröße bleiben unverändert; die bestehenden Dashboard-Einstellungen werden nicht verändert.

## [4.5.3]

**Erste öffentliche Version**

- Home Assistant direkt mit kompatiblen KI-Assistenten verbinden: über das eigene Netzwerk oder einen HTTPS-Zugang.
- Geräte, Automationen, Skripte, Szenen, Helfer, Dashboards, Kalender, Historie und Statistiken lesen und verwalten.
- Verfügbare Integrationen, Protokolle, Fehler und Updates prüfen sowie unterstützte Sicherungen und Wiederherstellungen vorbereiten.
- KI-Zugänge individuell verwalten, kritische Änderungen freigeben, Aktivitäten und Antwortzeiten ansehen und Wissen für spätere KI-Assistenten speichern.
- Optionale Verbindungen zu Node-RED, Zigbee2MQTT, Matter Hub und go2rtc.
- Freigegebene Home-Assistant-Dashboards als Bilder betrachten: Der optionale Aufnahmedienst lässt sich unter HAOS direkt aus demselben Repository installieren oder mit Home Assistant Container als Docker-Dienst betreiben.
- Deutsche und englische Bedienoberfläche sowie Schritt-für-Schritt-Anleitungen für Installation und Verbindung.

Die verfügbaren Funktionen hängen von deiner Home-Assistant-Installation, den vorhandenen Integrationen und den gewählten Berechtigungen ab.

[Installation und Funktionen](README.md) · [English documentation](docs/README.en.md)
