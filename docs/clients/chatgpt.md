# ChatGPT mit HA MCP Forge verbinden

[English](chatgpt-en.md) · [KI-Assistenten](index.md)

Du brauchst ein ChatGPT-Konto, für das benutzerdefinierte MCP-Server verfügbar sind, und eine vom ChatGPT-Dienst erreichbare HTTPS-Adresse. Bei fehlender Fernverbindung hilft dir die [Netzwerkanleitung](../remote-access-de.md).

## 1. In Home Assistant vorbereiten

Öffne **HA MCP Forge → Einrichtung → KI-Zugänge**. Lege einen Zugang (HTTPS · OAuth, Anbieter ChatGPT) an. Kopiere die vollständige HTTPS-MCP-Adresse und zeige dessen individuelles Anmeldepasswort an. Aktiviere den externen Zugang. Behandle das Passwort wie ein normales Zugangspasswort.

## 2. In ChatGPT einrichten

Öffne [ChatGPT Plugins](https://chatgpt.com/plugins). Klicke auf das Plus und wähle **Benutzerdefinierten MCP-Server hinzufügen** (Add custom MCP server). Je nach Konto kann das Menü anders aussehen oder nicht angeboten werden.

| Einstellung | Was du einträgst oder auswählst |
| --- | --- |
| Name | HA MCP Forge – z. B. Wohnhaus |
| Beschreibung | Home Assistant verwalten |
| Verbindung | Öffentliche HTTPS-Serveradresse (Public endpoint / Server URL) |
| MCP-Server-URL | Den vollständigen kopierten MCP-Endpunkt, z. B. `https://ha.example.org/api/ha_mcp_forge/mcp` |
| Authentifizierung | **OAuth** |
| Erweiterte OAuth-Einstellungen → Client-Registrierung → Registrierungsmethode | **Dynamische Clientregistrierung (DCR)** |
| Client-ID und Client-Secret | Leer lassen, sofern die DCR-Einrichtung diese optionalen Felder anzeigt |

Nachdem du **OAuth** gewählt hast, klappe **Erweiterte OAuth-Einstellungen** auf. Rechts erscheint der Bereich **Client-Registrierung**. Kontrolliere dort die **Registrierungsmethode**: Sie muss auf **Dynamische Clientregistrierung (DCR)** stehen. Lass automatisch erkannte OAuth-Endpunkte unverändert. DCR bedeutet, dass ChatGPT seine eigene Client-ID automatisch bei HA MCP Forge registriert. Wähle nicht CIMD, manuelle OAuth-Clientdaten oder einen API-Schlüssel für diesen Verbindungsweg. HA MCP Forge bietet für diesen Ablauf DCR und PKCE an. Ein OpenAI Secure MCP Tunnel ist eine separate Verbindungsart und wurde mit HA MCP Forge noch nicht praktisch abgenommen.

Lies und bestätige den Verbindungshinweis, wenn du deinem Server vertraust, und klicke auf **Als Plugin erstellen**. Melde dich auf der nun angezeigten Seite mit dem **Anmeldepasswort von HA MCP Forge** an, nicht mit deinem Home-Assistant-Passwort. Prüfe, welchen Client du autorisierst.

<p align="center"><img src="../brand/forge-oauth.png" alt="Anmeldeseite von HA MCP Forge" width="600"></p>

## 3. Deine KI testen

Öffne einen Chat, wähle das erstellte Plugin (z. B. über das @-Menü) und frage deine KI: „Welche Räume sind in meinem Home Assistant eingerichtet?“

Falls du mehrere HA-Systeme verwaltest, kopiere außerdem die Server-ID-Projektanweisung aus der Einrichtung. Damit kann deine KI das richtige System eindeutig ansprechen.

Wenn die Verbindung scheitert, kontrolliere die HTTPS-Adresse, den externen Zugang und die OAuth-Auswahl. Prüfe auch, ob die Einstellung für benutzerdefinierte MCP-Server verfügbar ist. [Offizielle Anleitung von OpenAI](https://help.openai.com/de-de/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) · [Verbindungsdetails](https://developers.openai.com/plugins/deploy/connect-chatgpt)

## 4. Werkzeuge aktualisieren

Wenn HA MCP Forge neue MCP-Werkzeuge erhält, öffne in ChatGPT **Plugins → Verwalten**, wähle deine Verbindung und aktualisiere das Funktionsverzeichnis (Tools). Bei Geschwindigkeits- oder Textkorrekturen ist keine neue Anmeldung erforderlich. Für eine geänderte MCP-Adresse muss gegebenenfalls eine neue Verbindung angelegt werden; erneuere vorher den betroffenen Zugang in HA MCP Forge.
