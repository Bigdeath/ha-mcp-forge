# HA MCP Forge – Interface reference

[Home](README.en.md) · [Connections and endpoints](connections-en.md) · [Deutsch](api.md)

HA MCP Forge provides a separate Streamable HTTP MCP interface. Discover tool names, parameters, permissions and response formats from the running instance rather than assuming integrations are installed.

## Connection and changes

The MCP address and exact server ID appear under **Setup**. OAuth clients discover the endpoints automatically; local clients use their configured authenticated connection. All calls are bound to the exact server ID. Configured permissions and local approvals govern writes.

Read tools support filters, projections, batches and continuation of larger results. Keep filters unchanged when using a cursor. Continuing a write response does not repeat the write. Review precise plans, affected targets and consequences before approving critical operations. Do not retry an uncertain operation blindly; review the local journal. See [Security](security-en.md).

## Automations, scripts and scenes

1. Use `ha_read_batch` → `integration` → `@config_plan` in the relevant domain (`automation`, `script`, `scene`) with `action`, `config_key` (or an existing `entity_id`), and the complete `config` for creation or update.
2. Review the plan. For ordinary creation/update, pass the returned `compact_apply_payload` unchanged as `payload` to `ha_integration` → `@config_apply`, with `confirm_write=true` and a unique `operation_id`. It contains only the plan hash; the temporary plan is scoped to the same authenticated connection and server.
3. Delete, run and protected condition review require the full `apply_payload`, including action, target and review flag where applicable. If values are redacted, repeat original plan parameters plus the hash. Existing approvals still apply.
4. For HTTP 409, preview again: the compact plan may expire, be consumed or become stale. Full calls remain compatible. Inspect the journal for uncertain outcomes instead of blindly retrying.

## Migrate existing frontend module URLs

Use `ha_read_batch` → `integration`, `domain=frontend_modules`, `command=@modules` to inspect the existing local `frontend.extra_module_url` list. `@module_plan` takes `old_url` and `new_url`. Only an existing module URL may migrate to an already installed local JavaScript file in the same directory if the old asset is missing or only its URL alias changes. Review the exact plan including the file checksum. Use `ha_integration` → `@module_apply` with the same URLs, `plan_hash`, `confirm_third_party_code=true` and `confirm_write=true` only after explicit consent to activate the module and the applicable local security approval. Configuration validation, backup, readback and rollback are included. HA is not restarted automatically. This does not allow arbitrary system YAML edits, module installation or downloads.

## Dashboard captures

`ha_image_read` with `operation=inventory` lists locally approved capture targets and user perspectives. `dashboard_render` captures an approved dashboard. Optional fields: `view`, `profile_id`, `width` and `height`, `quality` (`compact`, `standard`, `detail`), `include_sidebar` when separately approved, and `scroll_y`. Request the next image section using `next_scroll_y` when returned. For profiles set to Ask, the first request returns an approval and `capture_request_id`. Retry the identical request with that ID after local approval. Consent is consumed once, even if capture fails. A user perspective is a bounded rendering projection rather than a personal token or general administrator access. If content is still loading at capture time, the result includes `capture_status: partial` and the detected loading indicators. Do not treat it as a complete capture. Pending or failed history requests may include cards outside the visible viewport.

The updated rendering service optionally returns aggregate history diagnostics (`history_requests`, `history_failed`, `history_pending`), blocked command types (`blocked_command_types`), capture duration (`capture_elapsed_ms`) and sampled renderer cgroup memory peaks in MiB (`sampled_peak_current_mib`, `sampled_peak_working_set_mib`, `sampled_peak_anon_mib`). These contain no request contents or credentials and do not guarantee complete graphs. Sampled peaks are lower bounds; card write requests remain blocked.

Additional optional capture diagnostics: `history_upstream_requests` counts dispatched reads before HTTP coalescing, `history_peak_inflight` concurrent initial history reads (three maximum), `history_queued` queued reads, `history_deduplicated` coalesced identical finite requests, including `history_http_coalesced` via the private HTTP relay. `renderer_cpu_time_ms`, `renderer_cpu_avg_millicores` and `renderer_cpu_peak_millicores` refer only to the renderer cgroup, not HA Core or the host (1000 millicores is one CPU core).

## Configuration subentries

A HA configuration entry can contain multiple subentries. Discover the exact parent `entry_id` first. Use `ha_read_batch` with `type=integration`, `domain=config_subentries`, `command=@subentries` and `payload={"entry_id":"…","limit":50,"offset":0}` to list only subentry identifiers, types and titles, without credentials or internal unique IDs. To rename one, use `@subentry_plan` with `entry_id`, `subentry_id` and `title`; then call `ha_integration` with `@subentry_apply`, the same fields, the returned `plan_hash` and `confirm_write=true`. Review again if the plan changes. Creation, reconfiguration and deletion remain in the HA interface.

## Compact analyses

Use `ha_read_batch` with `type=state_query` to filter and aggregate data locally. For example, count battery entities, get their minimum and average per room in one query:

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

Up to six named aggregates in one pass. Count includes all matching entities; other metrics report excluded non-numeric values. Use either `aggregate` for one metric or `aggregates` for several, not both. No arbitrary Python execution.

## Diagnostics

Use a `ha_read_batch` integration read with `domain=forge_diagnostics`, the exact command and payload. The following commands are read-only:

| Command | Result |
| --- | --- |
| `@mqtt_device` | Exact HA device ID, message counts and last timestamp/QoS metadata per MQTT entity. `include_topics=true` includes bounded topic names, never payloads. |
| `@bluetooth_scanners` | Active scanner type, scanning mode and connectability inside the HA integration. No advertisement data. |
| `@cloud_status` | Home Assistant Link connection state without account details, domain, certificates or preferences. |
| `@assist_devices` | Assist devices and their pipeline entities. |
| `@assist_runs` | Recent recorded runs for an exact `pipeline_id`. |
| `@assist_run` | Stages and error codes for exact `pipeline_id` and `run_id`, without transcripts or audio. |

Unavailable integrations report their actual status. Lists generally support `limit` and `offset` (default 20, maximum 100). No device control, publication, new recording or subscriptions.

## Optional services

- `ha_z2m_logs`: `source=auto` prefers received MQTT messages; `live` reads recent memory; `history` reads a log file or verified Supervisor app. Live uses reception timestamps, defaults to 25 messages, exposes topic and receive counters, and is not complete history. No messages does not prove a fault.
- `ha_nodered_read`: `operation=list` defaults to 100 nodes; use `query`, exact `flow_id`, `offset`, `limit`. `context_status` reads context storage. `runtime_logs` requires a configured source; `null` timestamp denotes unverified time.
- `ha_nodered_read`: `operation=alexa_devices` requests one asynchronous provider refresh on the first page. Filter by device name or ID with `query`; use `limit` and `offset`. Continue with `next_offset` and `expected_rev=inventory_revision` (same filter), reading the existing cache without another refresh. A changed revision requires a new first page. Devices not assigned to a flow are included; cache freshness is not guaranteed.
- `ha_nodered`: `operation=context_persistent`, exact `context_source`, `context_store` and `expected_rev` from context status with explicit confirmation, configured write rights and the applicable update policy. Only an existing persistent store; no general context-value access or automatic retries.

Command discovery reads registered WebSocket command names and field metadata inside Home Assistant without executing commands. Automatic Zigbee2MQTT log selection checks the history source when the live window contains no entry matching the filters.

Independent Recorder history imports can use `ha_write_batch` after previewing each exact source/target pair. Each child retains its confirmed hash and backup reference. Use reasonably sized batches; approval binds the complete sequence. Duplicate destinations are rejected and an uncertain result stops further writes. A Recorder clear timeout is checked against exact metadata without repeating the deletion.

### Approved logs

Use `ha_read_batch` with `type: integration`, `domain: external_services` and the read command `@log_sources`. `@log_tail` takes the ID of an approved file and optional `lines` (1–200) and `search`. It reads a bounded recent file window; `truncated` indicates additional or shortened data. Only a Home Assistant administrator can approve files. For `type: system_log`, the default returns the message and essential metadata without stack traces; `summary_only: false` returns the complete entries. Blocked custom sources are not listed and cannot be read using their previous IDs. Administrators can independently block saved and live Zigbee2MQTT logs.
