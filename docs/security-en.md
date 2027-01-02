# Security – HA MCP Forge

[Deutsch](../SECURITY.md) · [Home](README.en.md)

You control which AI assistant can access Home Assistant and what it may change. These safeguards are not a security certification or a substitute for regular backups and good system maintenance.


Each named AI connection has independent credentials, a pause control and a read-only or read/write setting. Administrators may further restrict critical action groups for a connection; the stricter shared or individual rule applies. A new OAuth registration must use the matching individual password and verified provider. Paused or revoked connections cannot continue using existing sessions or keys. Credentials never appear in diagnostic entities or statistics. For new requests, local activity statistics store only bounded, allowlisted structured command selectors and targets, never free text, credentials or response content. Only human HA administrators can retrieve details.

## Access and authentication

For changes in Home Assistant, HA MCP Forge uses a separate local system identity for each AI connection with its chosen connection name. No personal user account is required. Short-lived internal credentials are never disclosed to AI clients. A removed connection can no longer write; historical entries remain attributable. Internal read tasks still use the local HA MCP Forge system identity.

- External access is locked by default. Enable it deliberately and use trusted HTTPS. Unencrypted LAN access is restricted to explicitly configured private networks.
- OAuth uses a separate sign-in, one-time authorization codes, PKCE S256, rotating refresh tokens, and controlled redirect URLs. The server ID is an additional protection against accidental calls to another instance, not a password.
- Revoke individual connections, restrict read/write permissions or allow read-only access to selected entities. Configure image access and external services explicitly.
- Data shared with AI providers may be processed by those providers. Connect only services you trust.

Generated login credentials, authorization codes and client identifiers are checked server-side for exact permitted formats. SQL data values are bound separately from the query. Duplicate form fields, malformed URL encoding and oversized requests are rejected. Unexpected batch errors do not return internal exception details.

Compact plans for ordinary automation, script and scene creation/update are valid for up to ten minutes and stored only in a bounded in-memory cache, scoped to the authenticated connection and server. Plans, configuration and file revisions are rechecked before execution. Delete, run and protected condition edits are not eligible for compact apply. Existing write permissions, approvals and journal checks remain effective.

## Security model

| Boundary | Safeguard |
| --- | --- |
| Connection | OAuth, separate local keys, encrypted external transport and redirect validation |
| Instance | Every tool request is bound to the exact target server ID |
| Permissions | Per-client read/write profiles, optional explicit entity scope, seven critical-action policy groups |
| Approval | Critical decisions originate in local HA administration; changed or expired requests require renewed review |
| Replays | Durable write journal and request identity; uncertain outcomes are inspected before any further operation |
| Configuration | Scoped interfaces and paths, rejection of traversal, symlinks and protected credential files |
| External services | Explicitly configured services and operations, not unrestricted shell, code execution or Docker socket access |
| Images and history | Explicit image grants, bounded input and responses, time-bounded reads and guarded statistics changes |

Home Assistant, local administrators, the host and its installed integrations are the trusted computing base. An AI assistant is not trusted to approve its own critical requests. Text obtained from devices or external services may contain misleading instructions; tool authorization remains independent of that text.

An authorized connection can act within its granted permissions. Restrict write and image access to what you actually use. A compromised local administrator or AI account cannot be completely contained by an additional password prompt.

## Isolated dashboard captures

The local renderer exposes no network port. Every approved capture uses a temporary private relay with independent read-only authorization. The relay rejects disallowed HTTP paths, mutations, redirects and non-approved WebSocket commands. Chromium's sandbox remains enabled. If network or filesystem isolation cannot be established, captures are blocked.

External OAuth and MCP require HTTPS confirmed by Home Assistant or its verified cloud tunnel. The private LAN connection is separate. Excessive request rates, concurrent work and slow request bodies are bounded.

## Changes and backups

Critical operations follow the selected local permission policy, exact revision-bound plans, approvals, backups when supported and result verification. An uncertain operation must be inspected rather than repeated blindly. Recorder clear timeouts use exact read-only metadata verification and retain the original audit evidence. Local human administrators can access bounded history summaries and separately requested target details. Not every external device operation can be reversed.

The integration limits file and data access; credentials and arbitrary program execution are not offered as generic AI tools. Local system and host administrators remain trusted.

## Verification and limits

[Automated security verification](security-tests.md#english)

Release tests include incorrect target identities, invalid OAuth codes, unapproved redirects, unauthorized admin requests, altered approval plans and replayed operations. File tests include invalid paths, symlinks and protected destinations. Actual installations, external services and supported platforms require separate acceptance testing.

A permitted external operation may still fail or have an uncertain outcome. Backups and audit records do not guarantee that every external side effect is reversible.

## Security updates

Release checks cover dependencies and runtime packages, including the actual locally built optional renderer OS and libraries. High and critical findings block release even without a fix. The installed browser is separately checked against the official stable channel and published NVD findings; this is not exhaustive browser vulnerability coverage. Known findings in HA MCP Forge dependencies block releases. Image processing uses the FFmpeg binary supplied by Home Assistant with fixed local input and output restrictions. Security updates for system libraries are supplied by Home Assistant or the operating system. HA MCP Forge does not require Pillow.

## Report a security issue

Do not publish credentials or operational exploit details in public issues. Use private security reporting to contact the maintainers, where available, including affected version, feature and reproduction conditions without personal data.

[Usage and approvals](forge-user-guide-en.md) · [Remote access](remote-access-en.md)


### Bounded external service diagnostics

MQTT live logging subscribes only to the exact configured Zigbee2MQTT logging topic through HA's existing MQTT connection. No publish, Recorder writes, retained messages or unbounded storage. Returned messages are redacted; receipt from the configured broker does not authenticate the individual sender. Node-RED package checks disclose only selected actually installed public package names to the fixed npm registry, not credentials, and never install packages automatically. A context store change is bound to the exact current status and an existing persistent store. Host log access is limited to intentionally supplied files.


## Diagnostic data

MQTT diagnostics are limited to registered MQTT devices and exclude message payloads. Assist diagnostics contain stages, times and error codes, never transcripts or audio. Cloud status excludes accounts, certificates, domains and preferences. These diagnostic commands do not expose arbitrary MQTT publishing or WebSocket execution.

The local tool-update notice stores release/contract versions, tool names and definition hashes only. It never stores credentials, requests or responses, and acknowledging it does not change any access permission. Only a human Home Assistant administrator can acknowledge the notice.

Existing frontend module URL migration is restricted to an already installed local JavaScript file in the same directory and a single existing list entry. Activation requires an exact file and configuration revision, third-party code consent and the local security policy. No generic system YAML access, downloads or automatic restart.

A local HA administrator must explicitly approve each custom log file. Approved files are available to AI connections with general read access. Approval does not allow path substitution or writes. Credentials should never be stored in log files; detected sensitive lines are withheld. The bounded file chooser runs only at a local administrator’s request, returns paths only and grants no access. Blocked sources are neither listed nor returned to AI connections. Saved Zigbee2MQTT logs and live MQTT logs can be blocked independently; disabling live logs unsubscribes and clears the memory buffer.
