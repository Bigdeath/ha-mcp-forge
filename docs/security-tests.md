# Sicherheitsprüfungen / Security verification

Die Freigabeprüfungen orientieren sich an [OWASP ASVS 5.0](https://asvs.owasp.org/) und den [OWASP API-Sicherheitsrisiken](https://api-security.owasp.org/editions/2023/en/0x11-t10/). Sie sind keine vollständige ASVS-Zertifizierung.

| Schutzbereich | Automatische Prüfung |
| --- | --- |
| Anmeldung und Sitzung | PKCE, einmalige Codes, OAuth-Widerruf, Refresh-Rotation, fehlerhafte Token, doppelte Parameter und Anmeldeversuche |
| Objekt- und Funktionsrechte | Falsche Instanz, eingeschränkte Entitäten, fremde Client-Identität, Admin-Zugriffe, exakte Freigabe und Wiederholungen |
| Eingaben und Injektion | Gebundene SQL-Werte, ungültige Unicode-/URL-Kodierungen, HTML, JSON, Pfadgrenzen, Symlinks |
| Transport und Überlastung | Bestätigtes HTTPS, getrennte lokale Schlüssel, zeitliche und mengenmäßige Obergrenzen, begrenzte Warteschlange |
| Dashboard-Aufnahmen | Eigenständige Leseschnittstelle, gesperrte Methoden und WebSocket-Schreibbefehle, keine fremden Weiterleitungen, Browser-Sandbox, freigegebene Ansichten |
| Abhängigkeiten | Quelltext auf Zugangsdatenmuster, Python- und npm-Abhängigkeiten, tatsächlich gebautes Container-Image einschließlich Systempaketen |
| Fehler und Wiederherstellung | Begrenzte Fehlerausgabe, Datenbankausfälle, exakter Auftragszustand, Rücksicherung und Funktionsregression |

Kartenkacheln werden im privaten Aufnahmedienst ausschließlich über die festgelegten Home-Assistant-Kartenendpunkte mit dem kurzlebigen Lesezugang abgerufen. Der Dienst übernimmt keine fremden Karten-Zugangsschlüssel. Tests prüfen, dass falsche Autorisierung, Weiterleitungen und sonstige Ressourcen weiterhin abgewiesen beziehungsweise ohne übertragene Zugangsdaten verarbeitet werden.

Ein Softwaretest kann keine vollständige Sicherheit beweisen. Installationsabhängige Maßnahmen müssen in der jeweiligen Umgebung funktionieren. Die Aufnahmefunktion fällt nicht auf einen ungeschützten Modus zurück.

Der Renderer verwendet das [Moby-Standardprofil](https://github.com/moby/profiles/tree/seccomp/v0.2.1/seccomp), ergänzt um unprivilegierte Namensräume für die [Chromium-Sandbox](https://playwright.dev/docs/docker). Die vorhandenen Socket-Beschränkungen bleiben erhalten. Das Image verwendet Ubuntu 24.04 LTS und einen lokal aus dem signierten Herstellerarchiv installierten Browser. Der Paket-Scan wird durch einen unabhängigen Versions- und NVD-Abgleich des Browsers ergänzt. Die installierte Engine, der Kernel und die Plattform müssen diese Schutzmaßnahmen unterstützen.

## English

Release checks follow the OWASP ASVS and API Security risk categories without claiming certification. They cover authentication, session revocation, object and function authorization, injection and path validation, transport and resource limits, read-only rendering, dependency checks and recovery behavior. The exact built image is scanned for OS and library vulnerabilities. High and critical findings, including unfixed findings, block release. Other severities remain visible. Rendering never falls back to an unprotected mode.
