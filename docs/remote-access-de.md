# HA MCP Forge verbinden: Welche Netzwerkadresse brauche ich?

[English](remote-access-en.md) · [Startseite](../README.md)

Du möchtest deine KI verbinden, weißt aber nicht, welche Adresse du eintragen sollst? Beginne mit deiner vorhandenen Home-Assistant-Einrichtung. Die richtige MCP-Adresse findest du immer in **HA MCP Forge → Einrichtung**. Die folgenden Beispiele sind Platzhalter.

| Ausgangslage | Anleitung |
| --- | --- |
| Ich betreibe meine KI zu Hause. | [Nur im eigenen Netz](#nur-im-eigenen-netz) |
| Ich möchte **nur HA MCP Forge** und nicht Home Assistant im Internet erreichbar machen. | [Nur HA MCP Forge freigeben](#nur-ha-mcp-forge-freigeben) |
| Ich habe bereits einen HTTPS-Zugang über einen Reverse-Proxy. | [Nginx Proxy Manager](#nginx-proxy-manager) |
| Ich nutze die FRITZ!Box und MyFRITZ oder DynDNS. | [MyFRITZ und DynDNS](#myfritz-und-dyndns) |
| Ich habe Home Assistant Link. | [Home Assistant Link](#home-assistant-link-nabu-casa) |

ChatGPT und andere cloudbasierte KI-Assistenten laufen außerhalb deines Heimnetzes. Ein lokaler Name wie `homeassistant.local` oder eine private IP-Adresse reicht ihnen nicht. Nutze eine erreichbare HTTPS-Verbindung mit gültigem Zertifikat. Betreibe niemals einen unverschlüsselten MCP-Zugang im Internet.

## Nur im eigenen Netz

1. Öffne HA MCP Forge → Einrichtung und prüfe die angebotene Adresse.
2. Nutze bevorzugt eine vertrauenswürdige HTTPS-Adresse, die dein lokaler KI-Client erreichen kann.
3. Falls dein lokaler Client ausschließlich HTTP unterstützt, aktiviere unter Einstellungen den LAN-Zugang, wähle die interne Bind-Adresse und das berechtigte private Subnetz. Kopiere den LAN-Schlüssel für die Bearer-Anmeldung. Der Client muss diese Anmeldung unterstützen.
4. Eine KI innerhalb derselben Home-Assistant-Netzwerkumgebung kann alternativ den angezeigten authentifizierten Loopback-Zugang verwenden.
5. Frage deine KI nach einem Geräte- oder Entitätszustand.

Leite den LAN- oder Loopback-Port nicht im Router weiter. Für lokale KI-Clients genügt die interne Erreichbarkeit.

## Nginx Proxy Manager

Wenn Home Assistant bereits über Nginx Proxy Manager (NPM) und ein gültiges Zertifikat erreichbar ist, verwende diesen HTTPS-Zugang weiter. Eine zweite öffentliche Adresse ist optional: unter HA MCP Forge → Einrichtung → Verbindungsparameter ändern eine eigene HTTPS-Domain eintragen oder die automatisch erkannte Adresse verwenden.

Bei einer neuen Einrichtung:

1. Stelle sicher, dass ein Domainname auf deinen erreichbaren Anschluss zeigt.
2. Öffne NPM → Proxy Hosts → Add Proxy Host. Gib den Domainnamen ein. Als Ziel wählst du den tatsächlichen internen Home-Assistant-Host und dessen HTTP- oder HTTPS-Port. Neue Home-Assistant-OS-Installationen verwenden seit 2026.8 standardmäßig Port 80, Home Assistant Container in der Regel Port 8123. Verwende das zum Ziel passende Schema.
3. Aktiviere WebSocket-Unterstützung für Home Assistant. Im SSL-Bereich verwende ein gültiges Zertifikat für den Domainnamen und leite HTTP auf HTTPS um.
4. Konfiguriere in Home Assistant die extern erreichbare HTTPS-Adresse unter Einstellungen → System → Netzwerk. Vertraue ausschließlich der tatsächlichen Adresse deines Reverse-Proxys, nicht dem kompletten Internet. Siehe [HA-HTTP-Dokumentation](https://www.home-assistant.io/integrations/http/#reverse-proxies).
5. Die Weiterleitung muss sowohl die vorgesehenen MCP- und OAuth-Pfade unter `/api/ha_mcp_forge/` als auch die zugehörigen `/.well-known/`-Pfade erhalten. Keine URL-Umschreibung und keine zusätzliche vorgeschaltete HTTP-Basic-Anmeldung für diese Endpunkte erzwingen.
6. Prüfe [die tatsächliche MCP-Adresse](#verbindung-prüfen), aktiviere anschließend den externen Zugang in HA MCP Forge und richte deine KI ein.

Ein Reverse-Proxy ist kein Ersatz für die Authentifizierung in Home Assistant und HA MCP Forge. Wenn du noch keinen Fernzugriff betreibst, beachte die [HA-Anleitung für sicheren Fernzugriff](https://www.home-assistant.io/docs/configuration/remote/) und beschränke die Routerfreigaben auf die notwendige HTTPS-Verbindung.

## Nur HA MCP Forge freigeben

Du möchtest ChatGPT oder Claude nutzen, aber deine Home-Assistant-Oberfläche, Dashboards und normale HA-API sollen im Heimnetz bleiben? Erstelle dafür eine eigene HTTPS-Adresse, zum Beispiel `https://forge.example.org`. Nur die für HA MCP Forge benötigten Adressen werden an HA weitergeleitet. Alles andere wird vom Proxy abgewiesen. Deine interne HA-Adresse bleibt unverändert.

### Beispiel mit Nginx Proxy Manager (NPM)

1. Lege eine eigene Subdomain an und lasse sie auf deinen Internetanschluss bzw. Reverse-Proxy zeigen. Öffne am Router nur die notwendige HTTPS-Verbindung zum Proxy, nicht den HA-, LAN- oder Loopback-Port.
2. Richte in NPM einen **neuen Proxy Host** für diese Subdomain ein. Als Ziel gibst du die interne Adresse und den tatsächlichen Port von Home Assistant ein. Richte für die Subdomain ein gültiges Zertifikat ein, über eine **DNS Challenge** oder ein separat erneuertes Zertifikat. HTTP-Challenges können durch die folgende Pfadsperre nicht mehr funktionieren. Aktiviere **Force SSL**. Richte keine Custom Locations ein.
3. Öffne den Reiter **Advanced / Erweitert** dieses Proxy Hosts und füge exakt Folgendes ein:

```nginx
if ($request_uri !~ "^(/api/ha_mcp_forge/(mcp|oauth/(register|authorize|token)|connection-check)|/[.]well-known/oauth-protected-resource/api/ha_mcp_forge/mcp|/[.]well-known/oauth-authorization-server/api/ha_mcp_forge)([?].*)?$") {
    return 404;
}
```

4. Speichere. Die Ausnahme umfasst nur HA MCP Forge-Anfragen, die Anmeldung und den Verbindungstest. Die Startseite und die normale HA-API werden nicht weitergeleitet. Richte auf dieser Subdomain keine zusätzliche Basic-Auth-Anmeldung oder URL-Umschreibung ein.
5. Stelle sicher, dass HA den Reverse-Proxy als vertrauenswürdig kennt ([Home Assistant: Reverse Proxies](https://www.home-assistant.io/integrations/http/#reverse-proxies)). Der Proxy muss die tatsächliche Client-IP weitergeben. Gib niemals pauschal fremde IP-Adressen als vertrauenswürdige Proxys frei.
6. In Home Assistant öffnest du **HA MCP Forge → Einrichtung → Verbindungsparameter ändern** und trägst die neue HTTPS-Adresse ein. Du musst dafür die allgemeine externe Home-Assistant-Adresse nicht ändern. Falls du einen bestehenden HA MCP Forge-Zugang auf die neue Adresse umstellst, muss er neu verbunden werden. Gib den externen Zugang in HA MCP Forge erst frei, nachdem du geprüft hast, dass die Einschränkung funktioniert.

### Vor der Freigabe prüfen

Öffne die Adresse mit einem Browser außerhalb deines Heimnetzes, zum Beispiel am Handy bei ausgeschaltetem WLAN:

| Adresse (Beispiel) | Erwartung |
| --- | --- |
| `https://forge.example.org/` | 404, keine Home-Assistant-Anmeldung |
| `https://forge.example.org/ha-mcp-forge` | 404, keine HA MCP Forge-Verwaltung |
| `https://forge.example.org/api/states` | 404, keine normale HA-API |
| `https://forge.example.org/api/websocket` | 404, kein normaler HA-WebSocket |

Führe anschließend in HA MCP Forge **HTTPS-Verbindung testen** aus. Wenn alle gesperrten Adressen tatsächlich 404 liefern und der HA MCP Forge-Verbindungstest erfolgreich ist, aktiviere den externen Zugang und richte den KI-Assistenten ein. Falls der Test aus dem Heimnetz fehlschlägt, prüfe die Erreichbarkeit von außen, bevor du Änderungen vornimmst.

Das Beispiel verwendet die [NPM-Konfiguration](https://nginxproxymanager.com/advanced-config/) und die [NGINX-Pfadprüfung](https://nginx.org/en/docs/http/ngx_http_rewrite_module.html). Die vollständige Liste der erlaubten HA MCP Forge-Endpunkte findest du [hier](connections-de.md).

## MyFRITZ und DynDNS

MyFRITZ oder DynDNS liefert einen Namen, über den dein Anschluss gefunden werden kann. **Der Name allein verschlüsselt den Zugriff nicht und macht Home Assistant auch noch nicht erreichbar.**

1. Prüfe in deiner FRITZ!Box, ob dein Anschluss aus dem Internet erreichbar ist (öffentliches IPv4 oder passendes IPv6). Ein gemeinsam genutzter Anschluss mit CG-NAT kann eine direkte eingehende Verbindung verhindern.
2. Nutze den MyFRITZ- oder DynDNS-Namen für einen sicheren HTTPS-Zugang zu Home Assistant mit einem für genau diesen Hostnamen gültigen Zertifikat. Dazu kann ein Reverse-Proxy wie NPM dienen; alternativ nutze eine vorhandene sichere HA-HTTPS-Konfiguration. Der HTTPS-Port von HA muss von einem über das Internet betriebenen KI-Client erreichbar sein.
3. Trage die externe HTTPS-Adresse in Home Assistant unter Einstellungen → System → Netzwerk ein und prüfe die angezeigte MCP-Adresse in HA MCP Forge.
4. Führe die [Verbindungsprüfung](#verbindung-prüfen) durch.

Veröffentliche nicht die FRITZ!Box-Verwaltung oder den unverschlüsselten HA-Port für die KI. Falls der Anschluss keine geeignete eingehende Verbindung ermöglicht, wähle eine sichere alternative Fernverbindung, etwa Home Assistant Link. Ein eigener Proxy ist nicht die einzige mögliche Lösung.

## Home Assistant Link (Nabu Casa)

Home Assistant Link (früher Home Assistant Cloud) stellt eine verschlüsselte Remote-Adresse für Home Assistant bereit. [Fernzugriff von Home Assistant Link](https://support.nabucasa.com/hc/en-us/articles/26469707849629-About-Home-Assistant-remote-access).

1. Aktiviere den Fernzugriff in deiner Home-Assistant-Link-Verwaltung.
2. Prüfe unter Einstellungen → System → Netzwerk, dass die externe Adresse der Link-Verbindung genutzt wird.
3. Öffne HA MCP Forge → Einrichtung und kontrolliere, ob die angezeigte HTTPS-MCP-Adresse auf dieser Adresse basiert.
4. Prüfe die MCP-/OAuth-Erkennung von außen und führe eine vollständige Anmeldung im gewählten KI-Assistenten durch.

> [!IMPORTANT]
> Die vollständige Verbindung von HA MCP Forge über den echten Home-Assistant-Link-Dienst ist noch nicht praktisch abgenommen. Diese Schritte beschreiben den vorgesehenen Prüfweg, keine bestätigte Kompatibilitätszusage. Falls die Metadaten oder Anmeldung nicht funktionieren, nutze eine bereits geprüfte HTTPS-Verbindung. Ändere nicht die Sicherheitseinstellungen, um eine fehlende Route zu umgehen.


## Verbindung prüfen

- Unter Einrichtung → **HTTPS-Verbindung testen** lässt sich bei gesperrtem MCP-Zugang eine kurzlebige Probe zur eigenen Installation ausführen. Die Probe ändert die Freigabe nicht. Split-DNS oder fehlendes NAT-Loopback können den Test von HA aus verhindern; prüfe zusätzlich aus Sicht des tatsächlichen KI-Clients.

- Der angezeigte MCP-Endpunkt sollte beispielsweise `https://ha.example.org/api/ha_mcp_forge/mcp` lauten.
- Prüfe mit dem KI-Client, ob der HTTPS-Host und die OAuth-Metadaten erreicht werden. Bei einer nicht angemeldeten MCP-Anfrage ist eine Authentifizierungsaufforderung normal. Eine HTML-404-Seite, ein fremder Anmeldedialog oder ein ungültiges Zertifikat dagegen sind kein erfolgreicher MCP-Zugriff.
- Verwende den vollen MCP-Pfad aus dem Bereich Einrichtung, nicht nur die HA-Startseite und nicht die Adresse des Verwaltungsbereichs.
- Sind mehrere KI-Clients verbunden, benenne sie eindeutig; die Server-ID verhindert versehentliche Aufrufe einer anderen Instanz.

Weiter: [KI-Assistent verbinden](clients/index.md) · [Verbindungen und Endpunkte](connections-de.md)
