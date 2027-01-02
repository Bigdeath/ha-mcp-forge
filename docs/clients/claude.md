# Claude mit HA MCP Forge verbinden

[English](claude-en.md) · [KI-Assistenten](index.md)

Die folgenden Schritte orientieren sich an der [offiziellen Connector-Dokumentation](https://support.claude.com/de/articles/11175166-erste-schritte-mit-benutzerdefinierten-connectoren-mit-remote-mcp). Eine vollständige reale Verbindung mit Claude ist noch nicht bestätigt.

1. Lege unter **HA MCP Forge → Einrichtung → Neuen KI-Zugang einrichten** einen Zugang mit Anbieter Claude an und kopiere die erreichbare HTTPS-MCP-Adresse und aktiviere den externen Zugang.
2. Öffne in Claude die Connector-Verwaltung und lege einen benutzerdefinierten Remote-MCP-Connector an. Gib einen eindeutigen Namen und die vollständige MCP-Adresse ein.
3. Verwende OAuth mit automatischer Client-Registrierung (DCR), sofern angeboten. Falls eine zusätzliche Rückrufadresse erforderlich ist, lasse genau die vom Client dokumentierte Adresse unter **HA MCP Forge → Clients → Erweiterte OAuth-Einstellungen** zu.
4. Melde dich mit dem Anmeldepasswort von HA MCP Forge an und frage deine KI nach den eingerichteten Räumen.

[Netzwerkverbindung vorbereiten](../remote-access-de.md)
