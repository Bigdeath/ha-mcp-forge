# HA MCP Forge verstehen: Verbindungen und Endpunkte

Deutsch · [English](connections-en.md) · [Startseite](../README.md)

HA MCP Forge ist der MCP-Server. Dein KI-Assistent verbindet sich mit HA MCP Forge; HA MCP Forge spricht intern mit Home Assistant über dessen vorhandene Schnittstellen. Der HA-Core-MCP-Server ist nicht erforderlich.

## Welche Adresse brauche ich?

Übernimm immer die echte Adresse aus **HA MCP Forge → Einrichtung**. Lege für jede KI einen eigenen Zugang an; jede Verbindung hat ein eigenes Passwort oder einen eigenen Schlüssel, eine eigene Sperre und unabhängige Lese- bzw. Schreibrechte. Pro Zugang können kritische Aktionen außerdem separat eingeschränkt werden. Die strengere gemeinsame oder individuelle Regel gilt. Die folgenden Adressen sind bewusst nur Beispiele. Alle sind voneinander zu unterscheiden.

| Verbindung | Beispiel | Wofür |
|---|---|---|
| MCP-Zugang über HA-HTTPS | `https://ha.example/api/ha_mcp_forge/mcp` | Für externe oder lokale HTTPS-fähige KI-Assistenten, OAuth. Nutzt den bestehenden HTTPS-Zugang zu HA, keine zusätzliche öffentliche Portfreigabe. |
| Lokaler MCP-Zugang | `http://127.0.0.1:8485/mcp` | Nur innerhalb desselben HA-Netzwerkbereichs (bei Docker meist nur im HA-Container). Separater lokaler Bearer-Schlüssel; Port kann geändert werden. Nicht vom Internet aus erreichbar machen. |
| Optionaler privater LAN-Zugang | `http://<lokale-IP>:<LAN-Port>/mcp` | Für ausdrücklich aktivierte, kompatible LAN-Clients mit separatem LAN-Schlüssel. Unverschlüsselt; nur für das konfigurierte private Subnetz. |
| HA MCP Forge-Verwaltung | `https://ha.example/ha-mcp-forge` | In der HA-Seitenleiste für Administratoren, nicht als MCP-URL im KI-Assistenten eintragen. |

[Fernzugriff nach Netzwerksituation](remote-access-de.md).

Bei einem Cloud-KI-Assistenten muss die MCP-HTTPS-Adresse vom Client erreichbar sein. Bei einer rein lokalen KI muss sie nicht öffentlich erreichbar sein. Für privaten HTTP-LAN-Zugriff gelten die in HA MCP Forge festgelegte lokale Bind-Adresse, das Subnetz und der getrennte Schlüssel. TLS-Zertifikate nicht ignorieren.

In Docker-Host-Netzwerken kann der private LAN-Zugang an der tatsächlich erreichbaren Host-IP bereitgestellt werden. In Docker-Bridge-Netzen ist die Container-IP die Bind-Adresse; ein gezieltes Portmapping und das passende aus Sicht des Containers sichtbare Quellnetz sind nötig. HAOS-Apps haben ebenfalls getrennte Netzwerkbereiche. Bevorzuge eine erreichbare HTTPS-Adresse; öffne den Loopback-Port niemals im Internet. mDNS-Namen helfen nur bei der Namensauflösung, nicht beim Freigeben eines Ports.

## OAuth – was passiert im Hintergrund?

Der MCP-Endpunkt ist für KI-Anfragen und Werkzeuge zuständig. OAuth ist die Anmeldung, damit ein Client einen HA MCP Forge-Zugriff erhält. Bei einem kompatiblen Client ist nur die MCP-Adresse einzutragen.

| Protokoll-Endpunkt der Integration | Funktion |
|---|---|
| `/api/ha_mcp_forge/mcp` | MCP Streamable HTTP, Initialisierung, Werkzeuge, Aufrufe |
| `/.well-known/oauth-protected-resource/api/ha_mcp_forge/mcp` | Geschützte Ressource und zuständiger OAuth-Server |
| `/.well-known/oauth-authorization-server/api/ha_mcp_forge` | Metadaten des OAuth-Servers und seine konkreten Endpunkte |
| `/api/ha_mcp_forge/oauth/register` | Client-Registrierung mit erlaubter Rückrufadresse |
| `/api/ha_mcp_forge/oauth/authorize` | Browser-Anmeldung bei einer gültigen Anfrage, keine frei aufrufbare Startseite |
| `/api/ha_mcp_forge/oauth/token` | Token-Austausch/Erneuerung im Client, kein manuelles Passwortfeld |

Die gültigen Endpunkte stehen in den vom tatsächlichen Server gelieferten Metadaten. Weitere kompatible Clients können die exakte Rückrufadresse in den Einstellungen hinzufügen.

## IP-Schutz nach KI-Assistent

Für ChatGPT werden die [offiziellen Connector-Netze](https://developers.openai.com/api/docs/guides/ip-addresses) automatisch aktualisiert. Claude verwendet seine [veröffentlichten Connector-Netze](https://platform.claude.com/docs/en/api/ip-addresses). Die geprüfte Rückrufadresse bestimmt den Anbieter. Bei Registrierung, Token-Austausch, Token-Erneuerung und MCP muss die Quell-IP zum jeweiligen Anbieter passen. Das Anmeldefenster kann vom eigenen Browser geöffnet werden. OAuth bleibt unabhängig von der IP-Prüfung erforderlich.

Andere KI-Assistenten werden zunächst an ihre bei der Registrierung ermittelte IP gebunden. Unter **Clients** können Administratoren für den jeweiligen Client eigene IP-Adressen und CIDR-Netze erlauben. Die bestehenden lokalen und privaten LAN-Zugänge werden getrennt geprüft. Wenn sich die IP eines anderen Clients ändert, passe seine Netze an oder registriere ihn neu.

Ein Reverse-Proxy muss die echte Quell-IP vertrauenswürdig an Home Assistant weitergeben. Konfiguriere ausschließlich tatsächlich vertrauenswürdige Proxy-Adressen in Home Assistant. Eine davorliegende Firewall darf keine anderen freigegebenen KI-Anbieter blockieren. Wenn die OpenAI-Liste vorübergehend nicht abrufbar ist, gilt die letzte gültige Liste maximal sieben Tage. Ohne gültige Liste bleibt ChatGPT gesperrt. Claude und lokale Zugänge werden dadurch nicht gesperrt.

## Mehrere Home-Assistant-Systeme: Schutz durch die Server-ID

Die Server-ID ist bei Einrichtung und später unter Verbindungsparameter ändern frei wählbar. Jede Änderung sperrt die externen Zugriffe, widerruft OAuth-Sitzungen und lokale Schlüssel; die Clients müssen neu verbunden werden. Die Server-ID ist ein eindeutiger technischer Bezeichner deiner HA MCP Forge-Instanz, kein Passwort und kein DNS-Name. Der MCP-Client sieht sie in der Werkzeugspezifikation. Jeder Tool-Aufruf muss den identischen Wert als `target_server` verwenden. Eine abweichende oder fehlende ID wird abgewiesen. So schützt HA MCP Forge davor, versehentlich den falschen verbundenen Server anzusteuern.

Benenne deine KI-Verbindung eindeutig und speichere in den Projektanweisungen jeweils die richtige ID:

> Für sämtliche HA-Aufgaben in diesem Projekt ausschließlich HA MCP Forge mit der Server-ID `wohnhaus` verwenden. Setze `target_server` bei jedem Aufruf exakt auf `wohnhaus`. Bei einem anderen Server oder abweichender ID nicht ausführen.

Für eine zweite Instanz verwende eine andere ID, z. B. `ferienhaus`. Die ID ist ein zusätzlicher Fehlbedienungsschutz, kein Ersatz für OAuth, getrennte Zugangsdaten und Berechtigungen. Die echte Projektanweisung kannst du in HA MCP Forge unter Einrichtung kopieren.

## Weitere Informationen

- [Einrichtung und Bedienung](forge-user-guide-de.md)
- [Anbieterspezifische KI-Anleitungen](clients/index.md)
- [Externe Protokolle und Bildquellen](host-extension.md)
