# core

The shared-services module of the RocketRide engine: it registers the built-in pipeline services (file system source, parser, fingerprinter, word indexer, ZIP target, null endpoint) and the common field libraries that other nodes merge into their own service definitions.

## What it does

`core` is not one node; it is the module that registers RocketRide's family of shared services. Each service is declared in a `services.*.json` file in this directory, and you configure them inside a pipeline rather than dropping one standalone node on the canvas.

The directory holds three kinds of content:

- **Concrete service definitions**: `services.filesys.json`, `services.zip.json`, and `services.null.json` each register one engine service (title, protocol, class type, capabilities, lanes, and config shape).
- **Shared field libraries**: the `services.common*.json` files define reusable field groups (cloud-provider credentials, include/exclude path forms, vector-store settings, LLM access, anonymization, remote processing) that are merged into other service definitions as required.
- **Shared code and assets**: `google_access.py` and `microsoft_access.py` (the access/scope resolvers used by the Google Workspace and Microsoft 365 tool nodes), `signin.py` (the access token of a Google or Microsoft 365 sign-in connection, as a node holds it), `gcp_auth.py` (Google Cloud credentials for GCP nodes, from the service account key the node's Google connection holds), `gemini_http.py` (the google-genai client options of every node that calls the Gemini Developer API: the API by name, both HTTP clients on the operator's outbound setting), and the SVG icons displayed in the UI for connector and processing nodes (Amazon S3, Azure Blob, Google Drive, OneDrive, SharePoint, Gmail, Confluence, Slack, SMB, and others).

---

### Protocol-bearing services

| Service | File | Protocol | Class type | Lanes |
|---------|------|----------|------------|-------|
| Local File System | `services.filesys.json` | `rocketride.filesys://` | `source` | `_source` → `tags` |
| Word indexer | `../indexer/services.json` | `rocketride.indexer://` | (empty, internal, not selectable) | none |
| ZIP Creation | `services.zip.json` | `rocketride.zip://` | `target` (internal) | none |
| Null | `services.null.json` | `rocketride.null://` | (empty, internal) | `source` → `tags` |

### Local File System

A source service that reads data from the local file system, ingesting files and documents from directories for further processing. Capabilities: `filesystem`, `noremote`, `security`, `nosaas`. Supported actions: `export`, `delete`, `download`.

| Field | Type / Default | Description |
|-------|----------------|-------------|
| `include` | array (min 1 item) | Paths included for Scan, Index, Classify, and OCR. Windows: `C:\foldername` or `\\file.core.net\foldername`; Linux: `/file.core.net/foldername`. Each entry carries per-path toggles (`include.permissions`, `include.signing`). |
| `exclude` | array, optional | Paths excluded from processing (same path formats). |
| `excludeExternalDrives` | boolean, default `true` | Skip external drives. |
| `excludeEnableGlobal` | boolean, default `true` | Skip typical OS files and directories. |
| `excludeSymlinks` | boolean, default `true` | Windows: skip links and junctions to folders. No effect on Linux and macOS, where links to folders are always skipped. |
| `estimation` | section, optional | Cost estimations: `estimation.accessDelay`, `estimation.accessRate`, `estimation.storeCost`, `estimation.accessCost` (all numbers, default `0`). |

The service exposes two shape sections: **Source** (full form with estimation) and **Pipe** (the `Pipe.include` / `Pipe.exclude` variants, for example `/Users/usr/Documents/product-images/*`). A development variant of the definition exists as `services.filesys.json.dev`.

### Word indexer

Enables full-text indexing inside the engine. Registered with capability `internal` and an empty `classType`, so it is not user-selectable on the canvas; it has no fields or shape of its own.

### ZIP Creation

An internal target service (protocol `rocketride.zip://`) that streams processed objects into a ZIP archive. Supported actions: `export`, `delete`, `download`. Its target parameters are `storePath` (destination folder, see path formats in the Local File System section) and `url` (read-only, default `https://`).

### Null

An internal no-op endpoint registered as both a source shape and a target shape with empty parameter sections. Lane: `source` → `tags`.

---

## Lanes

| Lane in | Lane out | Description |
|---------|----------|-------------|
| `_source` | `tags` | Local File System emits source tags for downstream processing. |
| `tags` | `tags` | The Fingerprinter preserves the tags lane while adding its deterministic content fingerprint. |
| `source` | `tags` | The internal null endpoint forwards a source lane into tags without an external system. |

The parser also accepts `tags` and emits `text`, `table`, `image`, `video`, and `audio`; its protocol-specific documentation is in the `parser/` subdirectory.

## Configuration

This directory supplies several built-in services as well as shared field definitions used by other nodes. Configure the protocol-bearing service selected in a pipeline; the generated schema below is the field reference. The shared field files do not register a selectable service themselves.

### Shared field libraries

These files define common fields that are merged into a service definition as required. Field names below are exact.

### Basic fields and include/exclude forms (`services.common.json`)

- `storePath`: exact folder path; format varies by backend (Windows, Linux, AWS/S3 `bucketname/foldername`, Azure Blob `containername/foldername`, SharePoint `sitename/drivename/foldername`, OneDrive `account/foldername`).
- `url`: service URL, read-only, default `https://`.
- `include` / `exclude`: path arrays with per-path processing toggles: `include.classify` (default `false`), `include.ocr` (default `false`), `include.signing` (default `true`; enabling it unlocks `include.index` and `include.vectorize`), `include.index` (default `false`), `include.permissions` (default `false`), `include.vectorize` (default `false`).
- `estimation`: cost-estimation section (`estimation.accessCost`, `estimation.accessDelay`, `estimation.accessRate`, `estimation.storeCost`; all default `0`).
- `DTC.*` and `Pipe.*`: simplified include/exclude/feature variants of the same forms (OCR and permissions feature toggles) used by the DTC and Pipe shapes.
- Hidden plumbing fields: `sync` (default `true`), `actions`, `source.mode` (default `"Source"`), `target.mode` (default `"Target"`), `hideForm` (default `true`).

### AWS credentials (`services.common.aws.json`)

The fields of the **AWS** connection (type `aws`, standard name `AWS`), which every Python node that signs AWS requests with an access key (today Amazon Bedrock) lists in its `credentials` block in this order, so one key serves them all. The Region is one of them: it differs from one caller's account to the next, so it is the connection's, never a node's setting.

| Field | Type | Description |
|-------|------|-------------|
| `aws.accessKeyId` | string, required | The access key's ID. It names the key and is not secret. |
| `aws.secretAccessKey` | string, secret, required | The access key's secret. It signs each request and is never sent. |
| `aws.sessionToken` | string, secret, optional | For temporary credentials from AWS STS only: the session token issued with them. |
| `aws.region` | enum, required, default `us-east-1` | The AWS Region the requests go to: every commercial Region of AWS's Regions table (34; no GovCloud (US) or China Region, which an AWS account cannot reach). |

### Google connection (`services.common.google.json`)

The form of the one **Google** connection (type `google`, standard name `Google`). Every node that takes one lists `google.credentialMode` alone in its `credentials` block, so the connection has one form wherever it is declared, and names the modes it takes in its own `credentialModes`: the Google Workspace services (Gmail, Drive, Docs, Calendar, Sheets) take `user` and `serviceAccount`; Firestore, Cloud Storage and Vertex AI Vector Search take `serviceAccount`; the Gemini model nodes take `apiKey`. A connection in a mode its node does not take is refused at validate and at start. The node names the connection in its config and holds no credential of its own, no project and no acting user: those are the connection's. A connection added for a node is named, by default, the standard name (`"connection": "Google"`) for a node that takes several modes, and the standard name then the title of its one mode for a node that takes exactly one (`Google API key` for the Gemini nodes, `Google Service account` for Firestore, Cloud Storage and Vertex AI Vector Search), so a sign-in and a key never claim one name.

| Field | Mode | Type | Description |
|-------|------|------|-------------|
| `google.credentialMode` | all | selector `user` / `serviceAccount` / `apiKey`, default `user` | How the connection reaches Google; stored on the connection. |
| `google.grant` | `user` | sign-in, secret, required | What Google's sign-in returned: the tokens, as JSON. Set by signing in on the connection screen, never typed. |
| `google.serviceAccountKey` | `serviceAccount` | string, multi-line, secret, required | The service account's JSON key file, its whole text as Google downloads it. The project the Google Cloud nodes use is the one it names (`project_id`), unless the Project ID names another. |
| `google.projectId` | `serviceAccount` | string, optional, `"sending": false` | The Google Cloud project Firestore, Cloud Storage and Vertex AI Vector Search work in; empty, the project of the key. Set it when the service account works in another project (a key made in project A with its roles in project B). A value that is not a Google Cloud project ID (6 to 30 lowercase letters, digits and hyphens, starting with a letter, not ending with a hyphen) fails the node's start. It changes nothing of where the key goes, so changing it needs no key again. Other nodes ignore it. |
| `google.actAsUser` | `serviceAccount` | string, optional | The Google Workspace user the Workspace nodes act for through the account's domain-wide delegation; empty, they act as the service account itself. Gmail needs one (a service account has no mailbox). Other nodes ignore it. |
| `google.storageEndpoint` | `serviceAccount` | URL, optional | Cloud Storage's API at another address (a private deployment or an emulator). The key's token is sent there; other nodes ignore it. |
| `google.storageCaCertificate` | `serviceAccount` | PEM, optional | The CA of that endpoint's certificate, trusted beside the usual roots. |
| `google.apikey` | `apiKey` | string, secret, required | A Gemini API key (Google AI Studio). |

A node reads the connection flat, by short name (`creds.fields['grant']`, `creds.fields['serviceAccountKey']`, `creds.fields['apikey']`), with its mode in `creds.fields['credentialMode']`; it is never handed another mode's fields.

The connection also says which levels of each Workspace service's access setting it allows (`gmailAccess`, `driveAccess`, `sheetsAccess`, `docsAccess`, `calendarAccess`), for example `{ "driveAccess": ["readonly"], "sheetsAccess": ["write"] }`; in the `user` mode, signing in asks Google for exactly those. A node whose level the connection does not allow is refused when the pipeline starts (`not_allowed`), in either mode. In the `user` mode the server keeps the grant fresh and serves a node the access token alone (`signin.py`); the refresh token never reaches the node.

### Microsoft 365 connection (`services.common.microsoft.json`)

The form of the one **Microsoft 365** connection (type `microsoft`, standard name `Microsoft 365`). Every Microsoft 365 service lists `microsoft.credentialMode` alone in its `credentials` block, so the connection has one form wherever it is declared, and names the modes it takes in its own `credentialModes`: OneDrive, Outlook Mail, Outlook Calendar and Word take `user` and `app`; Excel takes `user` alone, since Microsoft Graph refuses app-only Excel access. A connection in a mode its node does not take is refused at validate and at start. The node holds no credential and no acting user of its own: those are the connection's.

| Field | Mode | Type | Description |
|-------|------|------|-------------|
| `microsoft.credentialMode` | all | selector `user` / `app`, default `user` | How the connection reaches Graph; stored on the connection. |
| `microsoft.grant` | `user` | sign-in, secret, required | What Microsoft's sign-in returned: the tokens, as JSON. Set by signing in on the connection screen, never typed. |
| `microsoft.tenantId` | `app` | string, required | The Microsoft Entra tenant the app is registered in: its Directory (tenant) ID, or one of its domains. |
| `microsoft.clientId` | `app` | string, required | The app registration's Application (client) ID. |
| `microsoft.clientSecret` | `app` | string, secret, required | A client secret of the app registration: its Value, not its Secret ID. |
| `microsoft.userPrincipalName` | `app` | string, optional | Act as user: the user principal name the app acts for (`/users/{upn}`), that user's mailbox, calendar and OneDrive. OneDrive, Outlook Mail, Outlook Calendar and Word refuse to start on an app registration that names none. |

A node reads the connection flat, by short name (`creds.fields['grant']`, `creds.fields['clientSecret']`, `creds.fields['userPrincipalName']`), with its mode in `creds.fields['credentialMode']`; it is never handed another mode's fields.

A Microsoft 365 connection says which levels of each service's access setting it allows (`excelAccess`, `wordAccess`, `onedriveAccess`, `outlookMailAccess`, `outlookCalendarAccess`), in either mode; in the `user` mode, signing in asks Microsoft for exactly those. In the `user` mode the server keeps the grant fresh and serves a node the access token alone; in the `app` mode the node trades the client secret for a Graph token itself.

### LLM access (`services.common.llm.json`)

| Field | Type / Default | Description |
|-------|----------------|-------------|
| `llm.local.serverbase` | string, default `http://localhost:11434/v1` | Base URL the model is hosted under. The one field of the Ollama connection, which `llm_ollama` and `llm_vision_ollama` both list in their `credentials` block, so the two forms are the same. |
| `llm.cloud.apikey` | string, secure | API key or token. |
| `llm.cloud.project` | string | LLM project or organization name. |
| `llm.cloud.location` | string | LLM server location. |
| `llm.cloud.modelSource` | string, hidden, optional | Model source. |

### Remote processing (`services.common.remote.json`)

`remote.profile` selects the processing mode: `local` ("Process everything locally", the default) or `remote` ("Process CPU/GPU heavy tasks remotely"). Remote mode exposes `remote.host` (default `pipe.rocketride.ai`), `remote.port` (default `5565`), and `remote.apikey`.

### Vector stores and embeddings (`services.common.vector.json`)

| Field | Type / Default | Description |
|-------|----------------|-------------|
| `vector.host` / `vector.port` | string / number | Vector-store server address and port (with `vector.cloud.*` and `vector.local.*` variants, plus `vector.local.grpc_port`). |
| `vector.collection` | string, default `ROCKETRIDE` | Collection name. |
| `vector.score` | number 0-1, default `0.7` | Minimum retrieval score, from `0.0` "All results" to `1.0` "Almost identical". |
| `vector.top_k` | integer or string 1-1000, optional | Chroma only: overrides the caller's retrieval limit (25 on the data lane) in either direction for semantic and keyword search. Unset keeps the caller's limit. |
| `vector.apikey` | string, secure | API key. |

### Anonymization (`services.common.anonymize.json`)

| Field | Type / Default | Description |
|-------|----------------|-------------|
| `anonymize` | boolean, default `false` (hidden) | Master toggle: mask classified/sensitive data in the text. |
| `anonymizeChar` | single character, default `█` | Mask character; `"SSN: 064 70 6733"` becomes `"SSN: ███████████"`. |
| `anonymizeAll` | boolean, default `false` | Collapse masked runs to a fixed length (`"SSN: ***"` instead of `"SSN: ***********"`). |

### Google access helper (`google_access.py`)

A single reader that turns a Google tool node's access setting (`gmailAccess`, `driveAccess`, `sheetsAccess`, `docsAccess`, `calendarAccess`: each spec names its own as `setting`) and capability toggles into one resolved object: the OAuth scopes to request, plus the write/destructive gates the node's tool functions check at invoke time.

`resolve_google_access(config, spec)` resolves a node config against a per-API `AccessSpec` and returns a `GoogleAccess` with the granted tier, scopes, `can_write`, and gate flags. Tool functions then call `require_write(op)` and `require_flag(name, op)`, which raise `GoogleAccessError` when the operation is not enabled.

Behavior to know:

- A blank or omitted access setting falls back to the spec's default tier; any other non-string value raises.
- `can_write` is derived from the granted scopes (a tier is writable if at least one scope does not end in `.readonly`), so it cannot drift from the actual grant.
- Gate flags are strict: only an explicit boolean `true` enables a gated operation. A present non-bool value (`"false"`, `1`, `"no"`) raises rather than coercing, and a missing flag defaults to off.

Bundled specs:

| Spec | Tiers (default in bold) | Gate flags |
|------|--------------------------|------------|
| `GMAIL` | `readonly` / **`modify`** / `send` / `settings` / `settings_sharing` / `full` | `allowHardDelete` (permanent delete also needs `full`, the `https://mail.google.com/` scope; `gmail.modify` only trashes) |
| `DRIVE` | `readonly` / **`write`** | `allowPublicSharing`, `allowHardDelete` |
| `SHEETS` | `readonly` / **`write`** | none |
| `DOCS` | `readonly` / **`write`** | none |
| `CALENDAR` | `readonly` / **`write`** | `allowDelete`, `allowPublicSharing` |
| `SLIDES` | `readonly` / **`write`** | none |
| `PEOPLE` | `readonly` / **`write`** (contacts write + directory read-only) | `allowDelete` |

---

### Running the tests

```bash
pytest nodes/test/core/test_google_access.py -v
```

## Limitations

The Local File System service reads local paths and is marked for filesystem access, security-sensitive use, non-remote execution, and non-SaaS deployment. Run pipelines that use it where the intended files are locally accessible; it is not available in hosted RocketRide deployments and cannot be moved to a remote execution host.

## Notes

The internal Word indexer, ZIP Creation, and null endpoint are protocol-bearing engine services but are not normal user-selectable nodes. The `core` directory also contains reusable JSON field fragments; those fragments are included in the generated schema but do not themselves register pipeline protocols.

---

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

### Local File System (`services.filesys.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `parameters.excludeExternalDrives` | `boolean` | **Exclude external drives** | `true` |
| `parameters.excludeEnableGlobal` | `boolean` | **Exclude typical OS files and directories** | `true` |
| `parameters.excludeSymlinks` | `boolean` | **Exclude symlinks** | `true` |
| `include` | `array` | Example Path: /Users/usr/Documents/product-images/* |  |
| `exclude` | `array` | Example Path: /Users/usr/Documents/product-images/* |  |

### Local File System (`services.null.json`)

_No configuration fields._

### ZIP Creation (`services.zip.json`)

| Field | Type | Description | Default |
|---|---|---|---|
| `parameters.storePath` | `string` | **Store path**<br/>This path defines the exact specific folder in the filesystem.<br/><br/>Format for Windows : C:\foldername (for local filesystem) or \\file.core.net\foldername (for shared folders)<br/><br/>Format for Linux : /file.core.net/foldername<br/><br/>Format for AWS/S3 : bucketname/foldername<br/>Format for Azure blob : containername/foldername<br/>Format for SharePoint: sitename/drivename/foldername<br/>Format for onedrive: account/foldername |  |
| `parameters.url` | `string` | **URL**<br/>URL to connect to the service. E.g: https://[dnsname].com | `"https://"` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/core)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
