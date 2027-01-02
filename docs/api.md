# HA MCP Forge – Schnittstellen

[Startseite](../README.md) · [Verbindungen und Endpunkte](connections-de.md) · [English](api-en.md)

HA MCP Forge stellt ein eigenes MCP-Interface über Streamable HTTP bereit. Die verfügbaren Werkzeuge, Parameter, Antwortformate und Rechte werden direkt vom laufenden Server ermittelt. Clients sollten die tatsächliche Werkzeugspezifikation verwenden, nicht feste Annahmen über installierte Integrationen.

## Werkzeuge und Verbindung

- Der vollständige MCP-Endpunkt und die Server-ID stehen im Bereich **Einrichtung** der Integration.
- OAuth-Clients verwenden die veröffentlichten Discovery-Endpunkte und den getrennten Anmeldezugang.
- Lokale Clients nutzen ausschließlich den tatsächlich eingerichteten, authentifizierten lokalen Zugang.
- Jeder Werkzeugaufruf ist an die exakte Zielserver-ID gebunden. Schreiboperationen werden anhand der konfigurierten Berechtigungen und ggf. der exakten Freigabe verarbeitet.

Die [Verbindungsübersicht](connections-de.md) erklärt die URLs. Die [KI-Anleitungen](clients/index.md) führen durch Standardeinrichtungen.

## Daten und Änderungen

Leseanfragen unterstützen nach Werkzeug Filter, Zusammenfassungen, Feldauswahl, Stapelverarbeitung und Fortsetzung größerer Ergebnisse. Verwende die tatsächlich angezeigten Cursor und identische Filter. Eine Fortsetzung einer Schreibantwort wiederholt die Änderung nicht.

Bei bestätigungspflichtigen Änderungen zeigen die Werkzeuge einen konkreten Plan. Prüfe Ziel, Inhalt und Auswirkungen. Nach einem Netzwerk- oder Serverfehler darf ein unklarer Schreibauftrag nicht ungeprüft erneut ausgeführt werden. Die zugehörigen Aktivitäten und Freigaben lassen sich in der HA-Verwaltung prüfen.

Bei Fragen zu den Schutzmaßnahmen siehe [Sicherheit](../SECURITY.md).


## Automationen, Skripte und Szenen

1. Über `ha_read_batch` → `integration` → `@config_plan` im jeweiligen Bereich (`automation`, `script`, `scene`) die Änderung mit `action`, `config_key` (oder vorhandener `entity_id`) und bei Anlegen/Ändern der vollständigen `config` planen.
2. Prüfe den Plan. Bei gewöhnlichem Anlegen/Ändern den zurückgegebenen `compact_apply_payload` unverändert als `payload` an `ha_integration` → `@config_apply` übergeben, mit `confirm_write=true` und einer eindeutigen `operation_id`. Das ist nur der Plan-Hash; der temporäre Plan ist an denselben Zugang und Server gebunden.
3. Löschen, Ausführen und explizite Prüfung geschützter Bedingungen benötigen den vollständigen `apply_payload`, einschließlich Aktion, Ziel und gegebenenfalls Prüfkennzeichen; bei redigierten Werten die ursprünglichen Planparameter plus Hash verwenden. Die bestehenden Freigaben gelten weiterhin.
4. Bei HTTP 409 neu planen: der kurze Plan kann abgelaufen, verbraucht oder durch eine andere Änderung veraltet sein. Der vollständige Aufruf bleibt kompatibel. Unklare Schreibergebnisse im Journal prüfen, nicht blind wiederholen.

## Vorhandene Frontend-Module migrieren

`ha_read_batch` → `integration`, `domain=frontend_modules`, `command=@modules` prüft die vorhandene lokale `frontend.extra_module_url`-Liste. `@module_plan` erwartet `old_url` und `new_url`; nur eine bestehende URL darf zu einer bereits installierten lokalen JavaScript-Datei im selben Verzeichnis migriert werden, wenn die alte Datei fehlt oder lediglich der URL-Alias wechselt. Plan einschließlich Datei-Prüfsumme prüfen. `ha_integration` → `@module_apply` mit denselben beiden URLs, `plan_hash`, `confirm_third_party_code=true` und `confirm_write=true` erst nach ausdrücklicher Zustimmung zur Aktivierung des Moduls und geltender Sicherheitsfreigabe. Die Konfigurationsdatei wird vor und nach der Änderung geprüft, gesichert und exakt rückgelesen. HA wird nicht automatisch neu gestartet. Beliebige System-YAML-, Modulinstallation oder URL-Downloads sind ausgeschlossen.

## Dashboard-Aufnahmen

`ha_image_read` mit `operation=inventory` liefert die lokal erlaubten Aufnahmeziele und Benutzersichten. `dashboard_render` nimmt ein freigegebenes Dashboard auf. Optional: `view`, `profile_id`, `width` und `height`, `quality` (`compact`, `standard`, `detail`), `include_sidebar` bei entsprechender Freigabe und `scroll_y`. Wird ein `next_scroll_y` geliefert, fordert die KI den nächsten Abschnitt damit an. Für die Einstellung „Nachfragen“ liefert die erste Anfrage eine Freigabe und eine `capture_request_id`. Nach lokaler Bestätigung wird die identische Anfrage mit dieser ID wiederholt. Die Bestätigung gilt genau einmal, auch wenn die Bildaufnahme fehlschlägt. Die Benutzersicht ist eine begrenzte Darstellungsprojektion, kein persönlicher Zugangstoken oder allgemeiner Admin-Zugriff. Wenn beim Aufnahmezeitpunkt noch Inhalte fehlen, enthält die Antwort `capture_status: partial` und die erkannten Ladehinweise. Die Aufnahme ist dann nicht vollständig. Offene oder fehlgeschlagene Historienabfragen können auch Karten außerhalb des sichtbaren Ausschnitts betreffen.

Der aktualisierte Aufnahmedienst liefert optional Zähler für Historien-Anfragen (`history_requests`, `history_failed`, `history_pending`), blockierte Befehlsarten (`blocked_command_types`), Aufnahmezeit (`capture_elapsed_ms`) und gemessene Peak-Werte des Renderer-Cgroups in MiB (`sampled_peak_current_mib`, `sampled_peak_working_set_mib`, `sampled_peak_anon_mib`). Dies sind reine Diagnosewerte ohne Inhalte oder Zugangsdaten, keine Garantie für vollständige Graphen; die Speicherpeaks sind Stichproben-Untergrenzen. Schreibende Kartenaufrufe bleiben gesperrt.

Zusätzliche optionale Aufnahme-Diagnosen: `history_upstream_requests` zählt gestartete Weiterleitungen vor der HTTP-Deduplizierung, `history_peak_inflight` gleichzeitig gestartete Historienabfragen (maximal drei), `history_queued` noch wartende Abfragen, `history_deduplicated` zusammengefasste identische endliche Anfragen, davon `history_http_coalesced` über die private HTTP-Leseschnittstelle. `renderer_cpu_time_ms`, `renderer_cpu_avg_millicores` und `renderer_cpu_peak_millicores` beziehen sich nur auf den Renderer-Cgroup, nicht auf HA Core oder den gesamten Host (1000 Millicores entsprechen einem CPU-Kern).

## Konfigurations-Untereinträge

Ein HA-Konfigurationseintrag kann mehrere Untereinträge besitzen. Ermittle zuerst seine genaue `entry_id`. Über `ha_read_batch` mit `type=integration`, `domain=config_subentries`, `command=@subentries` und `payload={"entry_id":"…","limit":50,"offset":0}` werden nur ID, Typ und Titel der Untereinträge ausgegeben; Zugangsdaten und interne eindeutige Kennungen bleiben verborgen. Zur Umbenennung verwende `@subentry_plan` mit `entry_id`, `subentry_id` und `title`, dann `ha_integration` mit `@subentry_apply`, demselben Inhalt, dem zurückgegebenen `plan_hash` und `confirm_write=true`. Bei einem geänderten Plan muss neu geprüft werden. Einrichtung, Neukonfiguration und Löschung von Untereinträgen bleiben der HA-Oberfläche vorbehalten.

## Kompakte Analysen

Mit `ha_read_batch` und dem Lesetyp `state_query` kannst du Daten vor der Übertragung filtern, gruppieren und zusammenfassen. Beispiel: Anzahl sowie minimaler und durchschnittlicher Batteriestand pro Raum in einer einzigen Anfrage.

```json
{
  "type": "state_query",
  "domain": "sensor",
  "where": [
    {"field": "attributes.device_class", "op": "eq", "value": "battery"}
  ],
  "aggregates": [
    {"name": "count", "op": "count"},
    {"name": "min", "op": "min", "field": "state"},
    {"name": "average", "op": "avg", "field": "state"}
  ],
  "group_by": "area_name"
}
```

Der Server verarbeitet maximal sechs benannte Kennzahlen pro Abfrage. `count` zählt alle passenden Entitäten, die numerisch nicht auswertbaren Werte werden bei Summe, Minimum, Maximum und Durchschnitt separat ausgewiesen. `aggregate` bleibt für eine einzelne Kennzahl verfügbar; beide Varianten sind nicht gleichzeitig verwendbar. Es wird kein beliebiger Python-Code ausgeführt.

## Diagnosen

Die folgenden lesenden Integrationsbefehle der Gruppe `forge_diagnostics` lassen sich über `ha_read_batch` mit `type=integration`, `domain=forge_diagnostics`, `command` und `payload` aufrufen.

| Befehl | Inhalt |
| --- | --- |
| `@mqtt_device` | Exakte Geräte-ID aus der HA-Geräteliste; Anzahl empfangener/gesendeter Nachrichten und letzte Zeit-/QoS-Metadaten pro MQTT-Entität. `include_topics=true` ergänzt begrenzte Topic-Angaben, keine Nachrichtennutzdaten. |
| `@bluetooth_scanners` | Aktive Scanner, Typ, Scanmodus und Verbindungsfähigkeit in der HA-Integration. Keine Bluetooth-Werbedaten. |
| `@cloud_status` | Anmeldestatus und Verbindungszustand von Home Assistant Link. Keine Kontodaten, Domains, Zertifikate oder Einstellungen. |
| `@assist_devices` | Assist-Geräte und zugehörige Pipeline-Entitäten. |
| `@assist_runs` | Letzte von HA gespeicherte Ausführungen einer ausgewählten `pipeline_id`. |
| `@assist_run` | Ausführungsphasen und Fehlercodes für exakt angegebene `pipeline_id` und `run_id`, keine gesprochenen Texte oder Audioaufnahmen. |

Nicht installierte bzw. nicht geladene Integrationen werden ausdrücklich als solche gemeldet. Die meisten Listen unterstützen `limit` und `offset` (Standard 20, maximal 100). Es werden keine Geräte geschaltet, Daten gesendet oder neuen Aufnahme-/Abonnementvorgänge gestartet.

## Optionale externe Dienste

- `ha_z2m_logs`: `source=auto` bevorzugt empfangene MQTT-Livemeldungen, `source=live` liest den Speicherpuffer, `source=history` das Dateilog oder die passende HAOS-App. Der Livepuffer hat keinen Historiencursor und liefert standardmäßig 25 Meldungen. Empfangszeit, Topic, Verbindungsstatus und Zähler helfen, eine leere Meldungsliste einzuordnen. Kein Empfang ist kein Beweis für einen Fehler oder eine vollständige Historie.
- `ha_nodered_read`: `operation=list` liefert standardmäßig 100 Knoten; optional `query`, exakte `flow_id`, `offset` und `limit` angeben. `operation=context_status` liest den aktuellen Kontextspeicher. `runtime_logs` verwendet konfigurierte Logquellen; `null` bedeutet einen nicht verifizierten Zeitpunkt.
- `ha_nodered_read`: `operation=alexa_devices` startet auf der ersten Seite einen asynchronen Provider-Aktualisierungsversuch. `query` filtert nach Name oder Geräte-ID, `limit` und `offset` begrenzen die Antwort. Weitere Seiten mit `next_offset` und `expected_rev=inventory_revision` abrufen (gleicher Filter); sie lesen den vorhandenen Cache, ohne erneut eine Aktualisierung auszulösen. Abweichende Revisionen erfordern eine neue erste Seite. Auch noch keinem Flow zugeordnete Geräte werden angezeigt; Cache-Aktualität wird nicht garantiert.
- `ha_nodered`: `operation=context_persistent`, `context_source`, `context_store` und `expected_rev` aus der Kontextstatusabfrage mit ausdrücklicher Bestätigung. Nur bereits eingerichtete persistente Speicher, exakter aktueller Stand, eingerichtete Schreibrechte und die geltende Update-Freigabe. Keine automatische Wiederholung und kein allgemeiner Zugriff auf Kontextwerte.

Die Befehlsinventur wird innerhalb von Home Assistant aus den registrierten WebSocket-Befehlen gelesen. Es werden nur Namen und Feldmetadaten ermittelt, keine Befehle ausgeführt. Die automatische Zigbee2MQTT-Logauswahl prüft die historische Quelle, wenn im Livefenster kein zum Filter passender Eintrag vorliegt.

Unabhängige native Recorder-Verlaufsimporte lassen sich nach der Vorschau jedes exakten Quelle-/Ziel-Paars über `ha_write_batch` bündeln. Jeder Teilauftrag behält seinen bestätigten Hash und die Sicherungsreferenz. Nutze überschaubare Teilpakete; die lokale Freigabe bindet die vollständige Reihenfolge. Doppelte Ziele werden abgelehnt, bei unbestätigten Ergebnissen stoppt der Batch. Ein Recorder-Löschtimeout wird anhand der exakten Metadaten nachgeprüft; es wird kein Löschbefehl blind wiederholt.

### Freigegebene Protokolle

Mit `ha_read_batch` ist unter `type: integration`, `domain: external_services` der Lesebefehl `@log_sources` verfügbar. `@log_tail` erwartet die ID einer freigegebenen Datei sowie optional `lines` (1–200) und `search`. Es liest einen begrenzten aktuellen Dateiausschnitt; `truncated` weist auf weitere oder gekürzte Daten hin. Die Freigabe erfolgt ausschließlich durch einen Home-Assistant-Administrator. Bei `type: system_log` werden standardmäßig Meldung und wesentliche Metadaten ohne Stacktrace ausgegeben; `summary_only: false` liefert die vollständigen Einträge. Gesperrte eigene Quellen erscheinen nicht in der Liste und können auch nicht anhand ihrer früheren ID gelesen werden. Gespeicherte und Live-Zigbee2MQTT-Protokolle können getrennt durch den Administrator gesperrt werden.
