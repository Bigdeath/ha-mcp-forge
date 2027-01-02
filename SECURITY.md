# Sicherheit – HA MCP Forge

[English](docs/security-en.md) · [Startseite](README.md)

Du entscheidest, welche KI auf Home Assistant zugreifen darf und was sie verändern kann. HA MCP Forge stellt Werkzeuge und kontrollierte Zugriffe bereit; es ist keine Sicherheitszertifizierung und ersetzt keine regelmäßigen Sicherungen sowie sichere Systempflege.


Jeder benannte KI-Zugang besitzt eigene Zugangsdaten, eine sofort wirksame Sperre und die Wahl zwischen Lesen und Schreiben. Lokale Administratoren können kritische Aktionsgruppen pro Zugang zusätzlich einschränken; die strengere Regel gilt. Neue OAuth-Registrierungen benötigen das passende individuelle Passwort und den geprüften Anbieter. Ein widerrufener oder gesperrter Zugang kann keine vorhandenen Sitzungen oder Schlüssel weiterverwenden. Schlüssel und Passwörter erscheinen nicht in Diagnoseentitäten oder Statistiken. Die lokale Aktivitätsstatistik speichert für neue Anfragen nur begrenzte, freigegebene strukturierte Befehlsmerkmale und Ziele; Freitext, Zugangsdaten und Antwortinhalte bleiben ausgeschlossen. Details sind nur für menschliche HA-Administratoren abrufbar. Die lokale Werkzeugänderungsanzeige speichert ausschließlich Versionsnummern, Werkzeugnamen und Prüfsummen der veröffentlichten Definitionen; keine Zugangsdaten, Anfragen oder Antworten. Nur menschliche HA-Administratoren können den Hinweis bestätigen. Eine Bestätigung ändert keine Berechtigungen.

## Zugriff und Anmeldung

Für Änderungen in Home Assistant verwendet HA MCP Forge je KI-Verbindung eine eigene lokale Systemidentität mit dem gewählten Verbindungsnamen. Dafür ist kein persönliches Benutzerkonto erforderlich. Die kurzlebigen internen Zugangsdaten werden nicht an KI-Clients ausgegeben. Ein entfernter KI-Zugang kann nicht mehr schreiben; historische Einträge bleiben zuordenbar. Lesende interne Aufgaben verwenden weiterhin die lokale Systemidentität von HA MCP Forge.

- Der externe Zugang ist standardmäßig gesperrt. Aktiviere ihn nur für gewünschte KI-Verbindungen und verwende eine gültige HTTPS-Adresse. Unverschlüsselte LAN-Verbindungen bleiben auf bewusst freigegebene private Netze beschränkt.
- Die OAuth-Anmeldung verwendet einen getrennten Zugang, einmalige Autorisierungscodes, PKCE S256, rotierende Refresh-Tokens und serverseitig kontrollierte Rückrufadressen. Die Server-ID schützt zusätzlich vor versehentlich falsch adressierten Anfragen; sie ist kein Passwort.
- Generierte Anmeldedaten, Codes und Client-Kennungen werden serverseitig auf Länge und Zeichensatz geprüft. Datenbankwerte werden als getrennte SQL-Parameter gebunden. Doppelte Parameter, ungültige URL-Kodierung und übergroße Anfragen werden abgewiesen.
- Die OAuth-Anmeldung verwendet einmalige browsergebundene Anmeldevorgänge und begrenzte Anmeldeversuche. Die lokale API liefert bei unerwarteten Batch-Fehlern keine internen Ausnahmeinformationen.
- Zugänge können widerrufen oder auf Lesen beziehungsweise bestimmte Entitäten beschränkt werden. Kritische Änderungen folgen den lokal gewählten Freigaberegeln.
- Bildzugriffe und optionale externe Dienste werden einzeln konfiguriert. Verbinde ausschließlich vertraute Dienste und KI-Anbieter und berücksichtige deren Datenverarbeitung.

Kurze Konfigurationspläne für gewöhnliches Anlegen/Ändern von Automationen, Skripten und Szenen sind höchstens zehn Minuten gültig und werden nur in einem begrenzten Arbeitsspeicher-Cache bereitgehalten, pro authentifiziertem Zugang und Server getrennt. Vor der Ausführung werden Plan, Konfiguration und Dateirevision erneut geprüft. Löschen, Ausführen und geschützte Bedingungsänderungen sind nicht über den Kurzaufruf verfügbar. Bestehende Schreibrechte, Freigaben und Journalprüfungen bleiben wirksam.

## Sicherheitsmodell

| Schutzbereich | Was HA MCP Forge durchsetzt |
| --- | --- |
| Verbindung | OAuth-Autorisierung, getrennte lokale Schlüssel, verschlüsselte externe Verbindung, Prüfung erlaubter Rückrufadressen |
| Zielsystem | Jede Werkzeuganfrage wird mit der exakten Instanz-ID abgeglichen; kein implizites Umschalten zwischen verbundenen HA-Instanzen |
| Berechtigungen | Lese- und Schreibprofile pro Zugang; optional exakt ausgewählte Entitäten; getrennte Regeln für sieben kritische Aktionsgruppen |
| Autorisierung | Sicherheitsrelevante Freigaben stammen aus der lokalen HA-Administration; eine veränderte oder abgelaufene Anfrage benötigt eine neue Entscheidung |
| Wiederholungen | Dauerhaftes Schreibjournal, gebundene Auftragsidentität und Ergebnisprüfung; unbekannte Schreibausgänge werden nicht erneut ausgelöst |
| Konfiguration | Zugriff nur auf vorgesehene Schnittstellen und zulässige Pfade; Schutz vor Pfadtraversierung, Symlinks und Zugriff auf Zugangsdaten |
| Externe Dienste | Gezielt konfigurierter Dienst und Unterstützungsumfang; keine beliebige Shell, freie Codeausführung oder generischer Docker-Socket |
| Bilder und Historie | Explizite Freigaben für Bildquellen, begrenzte Eingaben und Antworten, zeitlich begrenzte Lesevorgänge und abgesicherte Statistikänderungen |

### Vertrauensgrenzen

Home Assistant, seine Administratoren, der Host und die lokal installierten Integrationen sind Teil der vertrauenswürdigen Basis. Eine KI ist keine vertrauenswürdige Quelle für die Bestätigung eigener kritischer Aufträge. Von Geräten, Webseiten oder Diensten übernommene Texte können irreführende Anweisungen enthalten; die erlaubten Werkzeuge und lokalen Berechtigungen gelten ungeachtet dieser Texte.

Wer einen autorisierten Zugang besitzt, kann innerhalb seiner erteilten Rechte Aktionen auslösen. Beschränke daher Schreibrechte und Bildzugriffe auf den tatsächlichen Bedarf. Ein übernommener KI-Account oder ein kompromittierter lokaler Administrator lässt sich nicht durch eine zusätzliche Passwortabfrage vollständig absichern.

## Isolierte Dashboard-Aufnahmen

Der lokale Aufnahmedienst stellt keinen Netzwerkport bereit. Für jede freigegebene Aufnahme wird eine befristete private Verbindung mit einer eigenen Leseberechtigung aufgebaut. Auch dort werden unerlaubte HTTP-Pfade, Schreibmethoden, fremde Weiterleitungen und nicht erlaubte WebSocket-Befehle abgewiesen. Die Browser-Sandbox bleibt eingeschaltet. Wenn die erforderliche Netzwerk- oder Dateisystemisolierung nicht hergestellt werden kann, sind Aufnahmen gesperrt.

Externe OAuth- und MCP-Endpunkte akzeptieren ausschließlich eine von Home Assistant bestätigte HTTPS-Verbindung oder den von Home Assistant verifizierten Cloud-Tunnel. Der private LAN-Zugang ist hiervon unabhängig. Anfragen mit zu hoher Rate, zu vielen gleichzeitigen Aufträgen oder zu langsamer Übertragung werden begrenzt.

## Änderungen und Sicherungen

Änderungen werden anhand des konkreten Auftrags geprüft. Für kritische Operationen gelten revisionsgebundene Pläne, explizite Freigaben, Sicherungen und Ergebnisprüfung, soweit die jeweilige Schnittstelle dies unterstützt. Unklare Schreibzustände werden im Journal festgehalten und dürfen nicht blind wiederholt werden. Die Archivliste enthält nur begrenzte Zusammenfassungen; vollständige freigegebene Zielangaben sind separat und ausschließlich lokal für menschliche Administratoren abrufbar. Nach einem Recorder-Löschtimeout sind nur exakte lesende Existenzprüfungen zulässig; der ursprüngliche Timeout bleibt im Audit erhalten. Nicht jede Aktion eines fremden Geräts oder Dienstes lässt sich automatisch rückgängig machen.

Die Integration grenzt Datei- und Datenzugriffe ein; Zugangsdaten, beliebige Programmausführung und nicht freigegebene Verwaltungswege werden nicht als generische KI-Werkzeuge angeboten. Administratoren des HA-Systems und des Hosts bleiben vertrauenswürdig.

## Überprüfbare Schutzmaßnahmen

[Automatischer Sicherheitsprüfkatalog](docs/security-tests.md)

Die Freigabeprüfungen umfassen unter anderem falsche Server-IDs, ungültige OAuth-Codes, fremde Rückrufadressen, unberechtigte Admin-Anfragen, manipulierte Freigabepläne und die Wiederholung bereits verarbeiteter Operationen. Dateizugriffe werden mit ungültigen Pfaden, Symlinks und geschützten Zielen getestet. Laufende Installationen, echte externe Dienste und alle unterstützten Installationsarten werden darüber hinaus gesondert abgenommen.

Nicht alle Fehler externer Integrationen lassen sich durch HA MCP Forge verhindern. Wenn eine externe Schnittstelle nach einer Änderung nicht antwortet, kann der Ausgang trotz Sicherungs- und Auditmechanismen unklar sein. Freigaben sind kein Versprechen, dass jede Aktion folgenlos oder vollständig rückgängig zu machen ist.

## Diagnosedaten

MQTT-Gerätediagnosen bleiben auf registrierte MQTT-Geräte begrenzt und liefern keine Nachrichtennutzdaten. Die Assist-Diagnose gibt nur Ausführungsphasen, Zeiten und Fehlercodes aus, keine Transkripte oder Audioaufnahmen. Der Cloud-Status liefert keine Kontodaten, Zertifikate, Domains oder Einstellungen. Es gibt keine allgemeine MQTT-Publish- oder WebSocket-Schnittstelle für diese Befehle.

## Sicherheitsupdates

Die Abhängigkeiten und gebauten Runtime-Pakete werden im Release-Verfahren auf bekannte Sicherheitsprobleme geprüft. Bekannte Sicherheitsprobleme in HA MCP Forge-Abhängigkeiten blockieren die Freigabe. Der Renderer wird zusätzlich als tatsächlich gebautes Container-Image einschließlich der Betriebssystempakete geprüft. Hohe und kritische Befunde, auch ohne verfügbare Korrektur, blockieren die Freigabe. Niedrigere und noch nicht bewertete Befunde bleiben im Prüfbericht sichtbar. Keine pauschale Ausnahme für ungepatchte Pakete. Zusätzlich wird die installierte Browser-Version mit der offiziellen stabilen Version und öffentlich verfügbaren NVD-Befunden verglichen. Dies ergänzt den Systempaket-Scan, ersetzt aber keine vollständige Browser-Sicherheitsprüfung. Der optionale Aufnahmedienst wird aus Quellen lokal gebaut und enthält keine von HA MCP Forge weiterverteilten Browser-Binärdateien. Die Bildverarbeitung verwendet das von Home Assistant bereitgestellte FFmpeg mit festen lokalen Eingabe- und Ausgabegrenzen. Sicherheitsupdates für die Systembibliotheken kommen über Home Assistant bzw. das Betriebssystem. HA MCP Forge benötigt kein Pillow.

## Sicherheitsprobleme melden

Veröffentliche keine Zugangsdaten oder ausführbaren Angriffsnachweise in öffentlichen Tickets. Nutze eine private Sicherheitsmeldung an die Projektverantwortlichen, sofern verfügbar, und beschreibe Version, betroffene Funktion, Auswirkungen und reproduzierbare Bedingungen ohne persönliche Daten.

[Bedienung und Freigaben](docs/forge-user-guide-de.md) · [Sicherer Fernzugriff](docs/remote-access-de.md)


### Begrenzte externe Dienstediagnose

Das MQTT-Protokoll abonniert ausschließlich das konkrete konfigurierte Zigbee2MQTT-Logging-Topic der vorhandenen HA-MQTT-Verbindung; keine Publishes, keine Aufzeichnung im Recorder, begrenzter flüchtiger Speicher, keine retained Nachrichten. Protokollinhalte werden vor Ausgabe auf sensible Daten geprüft. Nachrichten belegen ihren Empfang über den konfigurierten Broker, nicht die Identität eines einzelnen Senders. Node-RED-Paketprüfungen senden ausschließlich ausgewählte, tatsächlich installierte öffentliche Paketnamen an die feste npm-Registry; keine Anmeldedaten oder automatische Paketinstallation. Ein Wechsel des HA-WebSocket-Kontextspeichers ist an den exakten aktuellen Status und eine bestehende persistente Auswahl gebunden. Host-Logdateizugriffe bleiben auf bewusst bereitgestellte Dateien beschränkt.

Die URL-Migration eines vorhandenen Frontend-Moduls ist auf bereits installierte lokale JavaScript-Dateien im selben Verzeichnis und eine eindeutige bestehende Listeneintragung beschränkt. Aktivierung erfordert exakte Datei- und Konfigurationsrevision, Zustimmung zu Drittanbietercode sowie die lokale Sicherheitsregel. Kein allgemeiner System-YAML-Zugriff, kein Download und kein automatischer Neustart.

Für eigene Protokolldateien muss ein lokaler HA-Administrator jede Datei ausdrücklich freigeben. Solche Dateien sind dann für KI-Verbindungen mit allgemeinem Lesezugriff abrufbar. Die Freigabe erlaubt weder Pfadwechsel noch Schreibzugriff. Zugangsdaten sollten grundsätzlich nicht in Protokolldateien stehen; erkannte sensible Zeilen werden ausgeblendet. Die begrenzte Dateiauswahl läuft nur auf lokalen Administratorwunsch, zeigt ausschließlich Pfade und erteilt keine Freigaben. Gesperrte Quellen werden KI-Verbindungen weder aufgelistet noch ausgeliefert. Gespeicherte Zigbee2MQTT-Protokolle und Live-MQTT-Protokolle sind unabhängig sperrbar; bei deaktivierter Live-Quelle endet das Abonnement und der Zwischenspeicher wird geleert.
